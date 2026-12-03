"""Web 和微信共用的会话与回合锁。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from chat.agent import AMeng, ChatChannel


class ChatStopping(Exception):
    """服务开始关闭后，排队的来信应结束等待。"""


class ChatRuntime:
    def __init__(self, ameng: AMeng):
        self.ameng = ameng
        self._closing = False
        self._turn_lock = asyncio.Lock()

    @asynccontextmanager
    async def turn(self) -> AsyncGenerator[None, None]:
        """串行处理整轮来信，包括微信图片准备和最后一个气泡的投递。"""
        async with self._turn_lock:
            if self._closing:
                raise ChatStopping("阿梦正在关闭")
            yield

    async def reply(
        self,
        query: str | list[str | dict],
        *,
        channel: ChatChannel,
    ) -> list[str]:
        """在当前回合内调用同步 Agent，事件循环仍可继续监听微信和 HTTP。"""
        work = asyncio.create_task(asyncio.to_thread(
            self.ameng.chat, query, channel=channel,
        ))
        # 请求取消无法终止工作线程。等它写完检查点后再退出回合、释放锁。
        cancelled = False
        while not work.done():
            try:
                await asyncio.shield(work)
            except asyncio.CancelledError:
                cancelled = True
        if cancelled:
            raise asyncio.CancelledError
        return work.result()

    async def close(self) -> None:
        """停止接收新回合，等当前回合完成后由 FastAPI 关闭微信和数据库。"""
        self._closing = True
        async with self._turn_lock:
            pass
