"""各通道共享的会话状态和主动联系计划。"""

from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # 只在类型检查时导入聊天核心，运行时避免引入模型、工具及其初始化依赖。
    from chat.agent import AMeng


# 测试模式只缩短等待时间，仍使用正式的分时段概率规则。
TEST_MODE = False
HOUR = 3600
JITTER_PERCENT = 5
BEIJING_TIME = timezone(timedelta(hours=8))


def draw_interval_seconds() -> int:
    """独立抽取下一次等待秒数：正式为 57–63 分钟，测试为 57–63 秒。"""
    base = 60 if TEST_MODE else HOUR
    margin = base * JITTER_PERCENT // 100
    # 直接在上下界之间均匀抽取，保证每次等待都围绕基准时长浮动 5%。
    return random.randint(base - margin, base + margin)


@dataclass
class ContactPlan:
    """任意通道的最新来信启动一份持续按小时判断的计划。"""

    received_at: float
    next_round: int = 1
    ready: bool = False
    # 调度器和日志共用同一个截止时间，读取时不会重新抽取等待时长。
    next_check_at: float = field(init=False)

    def __post_init__(self) -> None:
        """从最新来信时刻起等待一个随机小时，再进行首次判断。"""
        self.next_check_at = self.received_at + draw_interval_seconds()

    def take_due_round(self, now: float) -> int | None:
        """到期时消费一次机会并安排下一次；未到期返回 None，恰好到点可执行。"""
        if now < self.next_check_at:
            return None

        number = self.next_round
        self.next_round += 1
        # 从实际检查时刻重新计时，休眠后只判断一次，不连续补发错过的机会。
        # 先安排下一次，未命中、无发送上下文或发送失败都不会立即重试本次。
        self.next_check_at = now + draw_interval_seconds()
        return number

    def next_check_info(self) -> str:
        """展示已经抽定的下次判断时间；计划持续运行，没有固定末轮。"""
        when = datetime.fromtimestamp(self.next_check_at, BEIJING_TIME)

        return (
            f"下一轮={self.next_round} | "
            f"预计判断时间（北京时间）={when:%Y-%m-%d %H:%M:%S}"
        )


class ChatRuntime:
    """由统一入口创建，所有通道共享同一实例。"""

    def __init__(
        self,
        ameng: AMeng,
        user_id: str,
        thread_id: str = "private_chat",
    ):
        """绑定共享用户和阿梦实例，在当前事件循环中创建协作锁及停止事件。"""
        self.ameng = ameng
        self.user_id = user_id
        self.thread_id = thread_id

        # 普通回复与主动发送写回共用此锁，保持完整轮次的顺序。
        self.turn_lock = asyncio.Lock()
        self.stop_event = asyncio.Event()
        self.current_plan: ContactPlan | None = None
        # 各通道在事件循环中更新计划后，通知主动调度器重新读取最新状态。
        self.plan_changed = asyncio.Event()

    def begin_turn(self) -> ContactPlan:
        """在等锁前替换计划，让旧主动草稿立即失效。"""
        # 使用程序接受来信的时间起算；新对象本身也作为草稿有效性的身份凭据。
        plan = ContactPlan(received_at=time.time())
        self.current_plan = plan
        self.plan_changed.set()
        return plan

    def mark_ready(self, plan: ContactPlan) -> bool:
        """仅启用仍为当前且程序未停止的计划；返回是否成功启用，供调用方记录日志。"""
        # 比较对象身份而非字段值，防止较早结束的回合误启用更新的计划。
        if self.current_plan is not plan or self.stop_event.is_set():
            return False

        plan.ready = True
        self.plan_changed.set()
        return True

    def clear_plan(self, plan: ContactPlan) -> None:
        """清理已结束的指定计划；若期间出现新来信，则保留新计划。"""
        # 只清理指定计划，保留期间由新来信建立的计划。
        if self.current_plan is plan:
            self.current_plan = None
            self.plan_changed.set()
