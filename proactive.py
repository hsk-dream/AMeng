"""按共享计划生成主动消息，并按微信、QQ、CLI 的优先级选择投递通道。"""

import asyncio
import random
import time
from datetime import datetime
from logging import Logger

from app_log import log_error
from chat.runtime import BEIJING_TIME, ChatRuntime, ContactPlan
from proactive_channels import (
    CHANNEL_PRIORITY,
    ChannelRegistry,
    ChannelUnavailable,
)


FALLBACK_TEXT = "冒个泡，有点想你啦。"


def contact_threshold(now: float) -> int:
    """返回北京时间当前时段的发送阈值，点数必须严格小于它。"""
    hour = datetime.fromtimestamp(now, BEIJING_TIME).hour
    if hour < 8:
        return 3
    if hour < 20:
        return 6
    return 8


class ProactiveScheduler:
    """整个程序只创建一个主动调度器，各通道共用同一份计划和点数。"""

    def __init__(
        self,
        *,
        runtime: ChatRuntime,
        channels: ChannelRegistry,
        logger: Logger,
    ) -> None:
        """绑定共享会话、通道注册表和主动联系日志。"""
        self._runtime = runtime
        self._channels = channels
        self._logger = logger

    async def _wait_for_change(self, timeout: float | None) -> None:
        """等待新计划、程序退出或下一次判断时间到达。"""
        waiters = (
            asyncio.create_task(self._runtime.plan_changed.wait()),
            asyncio.create_task(self._runtime.stop_event.wait()),
        )
        try:
            await asyncio.wait(
                waiters,
                timeout=timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            # 每次等待结束后收回辅助任务，避免长期运行后积累等待者。
            for waiter in waiters:
                waiter.cancel()
            await asyncio.gather(*waiters, return_exceptions=True)

    async def run(self) -> None:
        """持续执行小时计划；新来信或全局退出可以提前唤醒等待。"""
        runtime = self._runtime

        while not runtime.stop_event.is_set():
            # 清通知和读取当前状态之间不 await，避免漏掉新计划。
            runtime.plan_changed.clear()
            plan = runtime.current_plan

            if plan is None or not plan.ready:
                await self._wait_for_change(None)
                continue

            now = time.time()
            number = plan.take_due_round(now)

            if number is None:
                await self._wait_for_change(plan.next_check_at - now)
                continue

            # take_due_round 已经安排下一次。即使没有通道，也不会积压补发。
            if not self._channels.has_available():
                self._logger.info(
                    "主动联系跳过 | 轮次=%d | 原因=没有可用通道 | %s",
                    number, plan.next_check_info(),
                )
                continue

            roll = random.randint(1, 10)
            threshold = contact_threshold(now)
            self._logger.info(
                "主动联系判断 | 轮次=%d | 点数=%d | 条件=点数<%d | %s",
                number, roll, threshold, plan.next_check_info(),
            )

            if roll < threshold:
                await self._send_round(plan, number, roll)

    def _can_still_send(self, plan: ContactPlan, roll: int) -> bool:
        """发送前检查草稿是否仍有效，跨时段时沿用本轮原来的点数。"""
        now = time.time()
        return (
            not self._runtime.stop_event.is_set()
            and self._runtime.current_plan is plan
            and now < plan.next_check_at
            and roll < contact_threshold(now)
        )

    async def _send_round(
        self, plan: ContactPlan, number: int, roll: int
    ) -> None:
        """生成一份通用草稿，选择实际通道，成功后按该通道写回一次。"""
        runtime = self._runtime

        # 模型生成期间不占用收发锁，新来信可以先进入并使旧草稿失效。
        try:
            draft = await asyncio.to_thread(
                runtime.ameng.generate_proactive_message,
                runtime.user_id,
                runtime.thread_id,
            )
        except Exception as exc:
            log_error(self._logger, "主动草稿生成失败，将使用备用消息", exc)
            draft = ""

        text = draft.strip() or FALLBACK_TEXT

        # 最终选择、发送和历史写回属于同一轮，避免与普通回复交错。
        async with runtime.turn_lock:
            for name in CHANNEL_PRIORITY:
                # 上一次发送尝试可能 await 过。即使确定没发出，也要先检查
                # 期间是否收到新消息、程序是否退出，再决定能否换通道。
                if not self._can_still_send(plan, roll):
                    self._logger.info("主动草稿已失效 | 轮次=%d", number)
                    return

                sender = self._channels.available(name)
                if sender is None:
                    continue

                try:
                    await sender.send(text)
                except ChannelUnavailable:
                    self._logger.info(
                        "通道确定未发送，尝试下一通道 | 通道=%s", name
                    )
                    continue
                except Exception as exc:
                    # 请求可能已经到达平台，甚至可能已经发出部分内容。
                    # 此时不能跨通道再发一次，也不能把它记成发送成功。
                    log_error(
                        self._logger,
                        f"主动消息发送结果未知 | 通道={name}",
                        exc,
                    )
                    return

                sent_at = datetime.now(BEIJING_TIME)
                self._logger.info(
                    "主动消息已发出 | 通道=%s | 轮次=%d", name, number
                )

                try:
                    await asyncio.to_thread(
                        runtime.ameng.remember_proactive_message,
                        runtime.user_id,
                        runtime.thread_id,
                        text,
                        channel=name,
                        sent_at=sent_at,
                    )
                except Exception as exc:
                    # 消息已经发出。历史写入失败只记日志，不能重新发送。
                    log_error(
                        self._logger,
                        f"主动消息已发出，但历史写回失败 | 通道={name}",
                        exc,
                    )
                return

            self._logger.info("主动联系跳过 | 轮次=%d | 所有通道均不可用", number)
