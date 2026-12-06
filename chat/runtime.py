"""在同一份会话中协调入站聊天、主动投递和服务关停。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

from pydantic import validate_call

from app_log import configure_logging, log_error
from channels.outbound import (
    DeliveryChannel, OutboundChannel, OutboundChannels, OutboundText, Sender, SendResult,
)

if TYPE_CHECKING:
    from channels.images import ImageMessage
    from chat.agent import AMeng, ChatChannel


class ChatStopping(Exception):
    """服务开始关闭后，排队的来信应结束等待。"""


async def finish_in_flight[T](operation: Coroutine[Any, Any, T]) -> T:
    """等待已开始的操作完成，再向调用方传播取消，以便安全释放它占用的资源。"""
    work = asyncio.create_task(operation)
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        # 调用方可能再次被取消。wait 只等待任务结束，不会把取消传给正在使用资源的任务。
        while not work.done():
            try:
                await asyncio.wait((work,))
            except asyncio.CancelledError:
                continue
        if not work.cancelled():
            work.exception()  # 调用方已取消，仍要取回后台任务可能产生的异常。
        raise


class ChatRuntime:
    def __init__(self, ameng: AMeng):
        self.ameng = ameng
        self._closing = False
        self._turn_lock = asyncio.Lock()
        self._outbound = OutboundChannels()

    @asynccontextmanager
    async def turn(self):
        """持锁到本轮投递结束，聊天入口在上下文内用 reply 生成答复并发完气泡。"""
        async with self._turn_lock:
            if self._closing:
                raise ChatStopping("阿梦正在关闭")
            yield self._reply

    async def _reply(
        self,
        query: str | ImageMessage,
        *,
        channel: ChatChannel,
    ) -> list[str]:
        """在线程中执行同步聊天，让事件循环继续接收各通道的消息。"""
        return await finish_in_flight(asyncio.to_thread(self.ameng.chat, query, channel=channel))

    @asynccontextmanager
    async def bind_sender(self, channel: DeliveryChannel, sender: Sender) -> AsyncGenerator[None, None]:
        """在客户端存活期间提供发送方法，退出前等已开始的回合释放客户端。"""
        senders = self._outbound.senders
        senders[channel] = sender
        try:
            yield
        finally:
            if senders.get(channel) is sender:
                del senders[channel]
            await self._wait_until_idle()

    def set_channel_unavailable(self, channel: DeliveryChannel, reason: str) -> None:
        """为未绑定发送方法的通道提供可向本人展示的原因。"""
        self._outbound.unavailable_reasons[channel] = reason

    @validate_call
    async def send_to_owner(
        self, text: OutboundText, *, channel: OutboundChannel = "auto",
        before_send: Callable[[], Awaitable[bool]] | None = None,
    ) -> SendResult:
        """按指定通道给本人发一个气泡，并将确认发出的消息记入共享会话。"""
        async with self.turn():
            # 取消调用方也要等同一个回合中的发送授权、平台回执和历史写入一起收尾。
            return await finish_in_flight(self._send_and_record(text, channel, before_send))

    async def _send_and_record(
        self, text: str, channel: OutboundChannel, before_send: Callable[[], Awaitable[bool]] | None,
    ) -> SendResult:
        # 等聊天让出回合时，用户仍能取消或修改提醒。仅在真正投递前登记发送权。
        if before_send is not None and not await before_send():
            return SendResult(status="not_sent", requested_channel=channel, detail="本次提醒已取消或修改。")
        result = await self._outbound.deliver(text, channel)
        if result.channel is None:
            return result

        # 已确认的投递单独记账，后续任何历史问题都不能触发重发。
        try:
            await asyncio.to_thread(
                self.ameng.record_outbound, text, channel=result.channel,
            )
        except Exception as exc:
            log_error(configure_logging(result.channel), "主动消息已发出，写入共享历史失败", exc)
            result.detail += "写入共享聊天历史失败。"
        else:
            result.history_recorded = True
        return result

    async def close(self) -> None:
        """停止接收新回合，等当前回合完成后由 FastAPI 关闭通道和数据库。"""
        self._closing = True
        await self._wait_until_idle()

    async def _wait_until_idle(self) -> None:
        """关闭共享资源前等待正在使用它的回合退出。"""
        async with self._turn_lock:
            pass
