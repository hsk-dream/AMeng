"""微信主动联系的七轮时间表、计划状态和发送流程。"""

import asyncio
import random
import time
from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from logging import Logger

from wechatbot import WeChatBot

from app_log import log_error


# 测试模式以每分钟一轮为基准，时间同样浮动，命中判断用固定点数。
TEST_MODE = False
TEST_ROLL = 1

HOUR = 3600
WINDOW_SECONDS = 24 * HOUR
LATEST_ROUND_OFFSET = WINDOW_SECONDS - 5 * 60
JITTER_PERCENT = 5
BEIJING_TIME = timezone(timedelta(hours=8))

# 基准时间都从本人最后一条来信起算；实际判断时间在每份计划创建时抽取。
FORMAL_OFFSETS = (
    30 * 60,
    HOUR,
    2 * HOUR,
    4 * HOUR,
    8 * HOUR,
    16 * HOUR,
    LATEST_ROUND_OFFSET,
)
TEST_OFFSETS = tuple(i * 60 for i in range(1, 8))
ROUND_OFFSETS = TEST_OFFSETS if TEST_MODE else FORMAL_OFFSETS
FALLBACK_TEXT = "冒个泡，有点想你啦。"


def draw_round_offsets() -> tuple[int, ...]:
    """在每轮基准时间的 ±5% 范围内，独立均匀抽取整数秒。"""
    offsets = []
    for base in ROUND_OFFSETS:
        margin = base * JITTER_PERCENT // 100
        # 先限定可抽取的范围，保证发送前留足五分钟，也避免偏晚的结果集中在上限。
        latest = min(base + margin, LATEST_ROUND_OFFSET)
        offsets.append(random.randint(base - margin, latest))
    return tuple(offsets)


@dataclass
class ContactPlan:
    """一条本人来信对应一组七轮计划。"""

    received_at: float
    next_round: int = 1
    ready: bool = False
    # 每份计划只抽一次，日志、轮询和发送前的有效期检查都读取同一张时间表。
    round_offsets: tuple[int, ...] = field(default_factory=draw_round_offsets, init=False)

    def latest_due(self, now: float) -> int:
        """返回最近到期的轮次，第一轮尚未到时返回 0。"""
        return bisect_right(self.round_offsets, now - self.received_at)

    def take_due_round(self, now: float) -> int | None:
        """每轮只取一次；休眠期间跨过多个节点时，只处理最近的一轮。"""
        number = self.latest_due(now)
        if number < self.next_round:
            return None
        self.next_round = number + 1
        return number

    def next_check_info(self) -> str:
        """按最后来信推算下一轮判断时间，显示完整的北京日期以区分跨天的计划。"""
        if self.next_round > len(self.round_offsets):
            return "下一轮=无（已到最后一轮）"
        due = self.received_at + self.round_offsets[self.next_round - 1]
        when = datetime.fromtimestamp(due, BEIJING_TIME)
        return f"下一轮={self.next_round}/7 | 预计判断时间（北京时间）={when:%Y-%m-%d %H:%M:%S}"


class ProactiveScheduler:
    """管理本人的当前计划，发送成功后把主动微信记回同一段会话。"""

    def __init__(
        self,
        *,
        bot: WeChatBot,
        ameng,
        owner: str,
        owner_memory_id: str,
        thread_id: str,
        turn_lock: asyncio.Lock,
        logger: Logger,
    ) -> None:
        self._bot = bot
        self._ameng = ameng
        self._owner = owner
        self._owner_memory_id = owner_memory_id
        self._thread_id = thread_id
        self._turn_lock = turn_lock
        self._logger = logger
        self._plan: ContactPlan | None = None
        self._stopping = False

    def begin(self, received_at: float) -> ContactPlan:
        """本人一来信就替换计划，使旧计划尚未发出的草稿失效。"""
        self._plan = ContactPlan(received_at=received_at)
        return self._plan

    def mark_ready(self, plan: ContactPlan) -> None:
        """来信处理完才能执行计划，较早的回调不能启用一份已过期的计划。"""
        if self._plan is plan:
            plan.ready = True
            self._logger.info("七轮计划已启用 | %s", plan.next_check_info())

    def stop(self) -> None:
        """停止后续判断，已经开始的发送及写回由后台任务自行完成。"""
        self._stopping = True

    async def run(self) -> None:
        """轮询当前计划，按到期时间和点数决定是否执行本轮发送。"""
        while not self._stopping:
            await asyncio.sleep(1)
            current = self._plan
            if self._stopping or current is None or not current.ready:
                continue

            now = time.time()
            if now >= current.received_at + WINDOW_SECONDS:
                self._logger.info("七轮计划已结束 | 原因=24 小时窗口已到期 | 下一轮=无")
                self._plan = None
                continue

            # 在抽数和生成草稿前推进轮次，跳过或发送失败都不会重复触发。
            first_pending = current.next_round
            number = current.take_due_round(now)
            if number is None:
                continue
            if number > first_pending:
                # 错过的节点不会补抽，日志与本轮实际抽数的结果分开记录。
                self._logger.info(
                    "主动联系未执行 | 错过轮数=%d | 起始轮次=%d/7 | 当前到期轮次=%d/7",
                    number - first_pending, first_pending, number,
                )
            if not self._should_contact(number, current.next_check_info()):
                continue
            await self._send_round(current, number)

            # 第七轮结束时只清理原计划，保留发送期间由本人来信建立的新计划。
            if number == 7 and self._plan is current:
                self._plan = None

    def _should_contact(self, number: int, next_check: str) -> bool:
        """前六轮独立抽数，第七轮直接发送。"""
        if number == 7:
            self._logger.info("主动联系判断 | 轮次=7/7 | 结果=必发，准备发送 | %s", next_check)
            return True

        roll = TEST_ROLL if TEST_MODE else random.randint(1, 6)
        hit = roll <= number
        self._logger.info(
            "主动联系判断 | 轮次=%d/7 | 点数=%d | 结果=%s | %s",
            number, roll, "命中，准备发送" if hit else "未命中，本轮不发送", next_check,
        )
        return hit

    async def _send_round(self, current: ContactPlan, number: int) -> None:
        # 草稿在收发锁外生成，本人来信可以同时作废旧计划。
        try:
            draft = await asyncio.to_thread(
                self._ameng.generate_proactive_message, self._owner_memory_id, self._thread_id
            )
        except Exception as exc:
            log_error(self._logger, f"第 {number} 轮草稿生成失败，将使用备用消息", exc)
            draft = ""

        text = draft.strip() or FALLBACK_TEXT
        async with self._turn_lock:
            now = time.time()
            if self._stopping or self._plan is not current:
                reason = "程序退出" if self._stopping else "新来信已替换旧计划"
                self._logger.info("第 %d 轮草稿已丢弃 | 原因=%s", number, reason)
                return
            # 生成草稿或等锁可能耗时，过了窗口或到了下一轮就放弃这份草稿。
            if now >= current.received_at + WINDOW_SECONDS:
                self._logger.info("第 %d 轮草稿已丢弃 | 原因=24 小时窗口已到期", number)
                return
            latest = current.latest_due(now)
            if latest > number:
                self._logger.info("第 %d 轮草稿已丢弃 | 原因=第 %d 轮已到期", number, latest)
                return

            try:
                await self._bot.send(self._owner, text)
            except Exception as exc:
                # 结果不明时不重发，以免对方收到重复的微信。
                log_error(self._logger, f"第 {number} 轮发送结果未确认", exc)
                return

            # 以微信发送成功返回的时刻为准，避免草稿生成或后续写库的耗时改变历史时间。
            sent_at = datetime.now(BEIJING_TIME)
            self._logger.info("微信发出 | 主动联系 | 轮次=%d/7\n%s", number, text)
            try:
                await asyncio.to_thread(
                    self._ameng.remember_proactive_message,
                    self._owner_memory_id, self._thread_id, text,
                    sent_at=sent_at,
                )
            except Exception as exc:
                # 微信已发出，数据库错误只影响聊天记录。
                log_error(self._logger, f"第 {number} 轮已发送，但写回聊天记录失败", exc)
