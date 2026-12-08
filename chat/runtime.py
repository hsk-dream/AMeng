"""在同一份会话中协调入站聊天、主动投递和服务关停。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

from pydantic import validate_call

from app_log import configure_logging, log_error
from chat.commands import run_command
from channels.outbound import (
    DeliveryChannel, OutboundChannel, OutboundChannels, OutboundText, Sender, SendResult,
)

if TYPE_CHECKING:
    from channels.images import ImageMessage
    from chat.agent import AMeng, ChatChannel
    from memory.dream.service import DreamService


class ChatStopping(Exception):
    """服务开始关闭后，排队的来信应结束等待。"""


async def finish_in_flight[T](operation: Coroutine[Any, Any, T]) -> T:
    """运行协程并返回它的结果。调用方被取消时，等操作结束后再向外传播取消。

    聊天写库和平台投递都可能已在进行；等它们收尾后释放回合锁，下一轮才能安全接手。
    """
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
    def __init__(self, ameng: AMeng, *, dream: DreamService | None = None):
        """把各通道接到同一个助手实例，共用回合锁和主动发送通道。传入 dream 时向它报告回合进度。"""
        self.ameng = ameng
        self.dream = dream
        self._closing = False
        self._turn_lock = asyncio.Lock()
        self._outbound = OutboundChannels()

    @asynccontextmanager
    async def turn(self, *, inbound: bool = True):
        """依次处理共享会话的回合，进入时交给调用方一个生成回复的异步函数。

        入站通道在这个上下文里生成回复并发完所有气泡。启用 Dream 时，退出前通知它本轮用户活动已结束。
        主动投递和 Dream 写回使用 inbound=False，只占用回合锁。服务关停时，等待中的回合会收到 ChatStopping。
        """
        async with self._turn_lock:
            if self._closing:
                raise ChatStopping("聊天服务正在关闭")
            if self.dream and inbound:
                # 微信和 QQ 的图片下载也在用户回合内，夜间检查应从进入这个块起避让。
                self.dream.inbound_active = True
            try:
                yield self._reply
            finally:
                # 回合锁覆盖最后一个气泡的投递，静默来信同样算一次已结束的聊天。
                if self.dream and inbound:
                    try:
                        await finish_in_flight(self.dream.turn_finished(inbound=True))
                    finally:
                        self.dream.inbound_active = False

    async def _reply(
        self,
        query: str | ImageMessage,
        *,
        channel: ChatChannel,
    ) -> list[str]:
        """已登记的纯文本命令直接返回回执，图文和普通文字交给助手生成回复。"""
        if isinstance(query, str) and query.lstrip().startswith("/"):
            receipt = await finish_in_flight(run_command(query, self.ameng, self.dream))
            if receipt is not None:
                return [receipt]
        return await finish_in_flight(asyncio.to_thread(self.ameng.chat, query, channel=channel))

    @asynccontextmanager
    async def bind_sender(self, channel: DeliveryChannel, sender: Sender) -> AsyncGenerator[None, None]:
        """在通道客户端存活期间注册给本人发信的函数，退出时等占用客户端的回合结束。

        通道重新绑定后，旧客户端退出只清理自己注册的函数，新客户端可以继续接收投递。
        """
        senders = self._outbound.senders
        senders[channel] = sender
        try:
            yield
        finally:
            if senders.get(channel) is sender:
                del senders[channel]
            await self._wait_until_idle()

    def set_channel_unavailable(self, channel: DeliveryChannel, reason: str) -> None:
        """记录通道无法主动发送的原因。投递时若尚无发送函数，就把这个原因写入发送结果。"""
        self._outbound.unavailable_reasons[channel] = reason

    @validate_call
    async def send_to_owner(
        self, text: OutboundText, *, channel: OutboundChannel = "auto",
        before_send: Callable[[], Awaitable[bool]] | None = None,
    ) -> SendResult:
        """取得回合锁后给本人发一个气泡，返回平台投递状态、实际通道和历史写入结果。

        channel 为 auto 时按配置的顺序尝试通道，只有确认未发出才改投。
        定时提醒可传入 before_send，在真正发送前核实提醒是否仍然有效。
        """
        async with self.turn(inbound=False):
            # 取消调用方也要等同一个回合中的发送授权、平台回执和历史写入一起收尾。
            return await finish_in_flight(self._send_and_record(text, channel, before_send))

    async def _send_and_record(
        self, text: str, channel: OutboundChannel, before_send: Callable[[], Awaitable[bool]] | None,
    ) -> SendResult:
        """在持锁期间依次检查发送许可、投递消息，并在平台确认接收后追加共享历史。

        若写历史失败，返回值仍保留平台的发送结果，并在 detail 里说明写入失败，避免调用方重复投递。
        """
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
            if self.dream:
                await self.dream.turn_finished(inbound=False)
        return result

    async def close(self) -> None:
        """标记服务正在关闭，并等持锁的回合退出，让生命周期管理代码可以释放客户端和数据库。"""
        self._closing = True
        await self._wait_until_idle()

    async def _wait_until_idle(self) -> None:
        """取得一次回合锁后立即释放，确保先前持锁的聊天或投递已经退出。"""
        async with self._turn_lock:
            pass
