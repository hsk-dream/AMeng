"""按共享计划生成并发送主动微信。"""

import asyncio
import random
import time
from datetime import datetime
from logging import Logger

from wechatbot import NoContextError, WeChatBot

from app_log import log_error
from chat_runtime import (
    BEIJING_TIME,
    ChatRuntime,
    ContactPlan,
)


FALLBACK_TEXT = "冒个泡，有点想你啦。"


def contact_threshold(now: float) -> int:
    """按北京时间返回严格小于的点数上界，日间、晚间、夜间分别为 6、8、3。"""
    hour = datetime.fromtimestamp(now, BEIJING_TIME).hour
    # 24:00 属于次日 00:00；使用左闭右开区间，边界不会重叠或遗漏。
    if hour < 8:
        return 3
    if hour < 20:
        return 6
    return 8


class ProactiveScheduler:
    """检查共享联系计划，并将主动消息发送给登录本人。"""

    def __init__(
        self,
        *,
        bot: WeChatBot,
        owner: str,
        runtime: ChatRuntime,
        logger: Logger,
    ):
        """绑定 SDK 的投递身份和共享会话，由收信回调启用主动发送。"""
        self._bot = bot
        self._owner = owner
        self._runtime = runtime
        self._logger = logger
        self._context_ready = False
        self._stopping = False

    def mark_context_ready(self) -> None:
        """收到本人的微信发送上下文后，才允许尝试主动发送。"""
        self._context_ready = True

    def stop(self) -> None:
        """停止新的调度，让已开始的发送和历史写回自行结束。"""
        self._stopping = True
        # 微信入口也能单独关闭，即使全局停止事件尚未设置，也要唤醒等待。
        self._runtime.plan_changed.set()

    def _is_stopping(self) -> bool:
        """在微信入口单独关闭或应用整体退出时返回真。"""
        return self._stopping or self._runtime.stop_event.is_set()

    async def _wait_for_change(self, timeout: float | None) -> None:
        """等待计划变化或应用退出；给定剩余秒数时，到点也会返回。"""
        waiters = (
            asyncio.create_task(self._runtime.plan_changed.wait()),
            asyncio.create_task(self._runtime.stop_event.wait()),
        )
        try:
            await asyncio.wait(waiters, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        finally:
            # 超时、收到通知或调度器被取消时，都要收回这次创建的等待任务。
            for waiter in waiters:
                waiter.cancel()
            await asyncio.gather(*waiters, return_exceptions=True)

    async def run(self) -> None:
        """在计划到期时抽一次点数；等待期间收到计划变更或停止通知就提前唤醒。"""
        while not self._is_stopping():
            # 先清除旧通知再读取状态，中间不让出事件循环；此后到达的通知会保留到等待开始。
            self._runtime.plan_changed.clear()
            current = self._runtime.current_plan
            if current is None or not current.ready:
                # 没有可执行的计划时不设置定时器，由新来信、回合完成或停止通知唤醒。
                await self._wait_for_change(None)
                continue

            now = time.time()

            # 先取出并推进轮次，再抽数和发送，未命中或失败时也不会重试本轮。
            number = current.take_due_round(now)

            if number is None:
                # 只等到已抽定的时间；提前唤醒时回到循环，按最新计划重新计算。
                await self._wait_for_change(current.next_check_at - now)
                continue

            if not self._context_ready:
                # 只有扫码登录还不能主动发送；消费本次机会，防止恢复后积压补发。
                self._logger.info(
                    "主动联系已跳过 | 轮次=%d | 原因=缺少发送上下文 | %s",
                    number,
                    current.next_check_info(),
                )
                continue

            # 点数包含 1 和 10，每轮仅抽一次，生成后仍沿用该点数复核发送时段。
            roll = random.randint(1, 10)
            if not self._should_contact(number, roll, now, current.next_check_info()):
                continue

            await self._send_round(current, number, roll)

    def _should_contact(self, number: int, roll: int, now: float, next_check: str) -> bool:
        """记录本轮分时段判断；严格小于阈值对应日间 50%、晚间 70%、夜间 20%。"""
        threshold = contact_threshold(now)
        hit = roll < threshold

        self._logger.info(
            "主动联系判断 | 轮次=%d | 点数=%d | 条件=点数<%d | 命中=%s | %s",
            number,
            roll,
            threshold,
            hit,
            next_check,
        )
        return hit

    async def _send_round(self, current: ContactPlan, number: int, roll: int) -> None:
        """为命中的轮次生成草稿，确认计划有效后发送，并在成功时写回共享历史。"""
        runtime = self._runtime

        # 草稿生成不占收发锁，新来信可以随时替换当前计划。
        try:
            draft = await asyncio.to_thread(
                runtime.ameng.generate_proactive_message,
                runtime.user_id,
                runtime.thread_id,
            )
        except Exception as exc:
            log_error(
                self._logger,
                "主动草稿生成失败，将使用备用消息",
                exc,
            )
            draft = ""

        # 草稿为空或模型生成失败时使用同一条备用消息，发送前仍要验证计划。
        text = draft.strip() or FALLBACK_TEXT

        # 在同一把收发锁内完成最终检查、发送和写回，确保共享会话顺序与投递一致。
        async with runtime.turn_lock:
            if self._is_stopping() or runtime.current_plan is not current:
                self._logger.info("主动草稿已丢弃 | 原因=停止或新来信")
                return

            # 模型生成和排队可能持续到下一轮；到期后不能再发送本轮的旧草稿。
            now = time.time()
            if now >= current.next_check_at:
                self._logger.info("主动草稿已丢弃 | 原因=超出本轮时间")
                return

            # 草稿可能跨过时段边界，例如 23:59 命中的点数 3 在午夜后不再满足条件。
            # 沿用最初点数复核，不能再抽一次导致实际发送概率被放大。
            threshold = contact_threshold(now)
            if roll >= threshold:
                self._logger.info(
                    "主动草稿已丢弃 | 原因=发送时段已变化 | 点数=%d | 条件=点数<%d",
                    roll,
                    threshold,
                )
                return

            try:
                await self._bot.send(self._owner, text)
            except NoContextError:
                # SDK 重登可能清空发送上下文，等本人下一条微信来信再继续。
                self._context_ready = False
                self._logger.info("主动微信未发送 | 原因=缺少发送上下文")
                return
            except Exception as exc:
                # 结果不明时不重发，避免重复消息。
                log_error(self._logger, "主动微信发送结果未确认", exc)
                return

            # 发送确认后才回填共享历史；停止请求不打断这一步。
            sent_at = datetime.now(BEIJING_TIME)
            self._logger.info(
                "微信发出 | 主动联系 | 轮次=%d\n%s",
                number,
                text,
            )

            try:
                await asyncio.to_thread(
                    runtime.ameng.remember_proactive_message,
                    runtime.user_id,
                    runtime.thread_id,
                    text,
                    sent_at=sent_at,
                )
            except Exception as exc:
                # 微信已确认发送，写库失败只影响本地历史，不能通过重发来补救。
                log_error(
                    self._logger,
                    "主动微信已发送，但历史写回失败",
                    exc,
                )
