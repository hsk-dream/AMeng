"""聊天工具和其他调用方共用的本人提醒管理接口。"""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import TypeAdapter

from channels.outbound import OutboundChannel
from .schedule import BEIJING, SCHEDULE_ADAPTER, BeijingDateTime, OnceSchedule, Schedule
from .scheduler import ReminderScheduler
from .store import ReminderStore

if TYPE_CHECKING:
    from chat.runtime import ChatRuntime


# 单次改期和跳过都以原定时刻定位，同创建时使用相同的北京时间格式。
_OCCURRENCE_TIME = TypeAdapter(BeijingDateTime | None)


def _text(value: str) -> str:
    # 主动消息是一个最多 4000 字的气泡，给补发时的原定时间留出空间。
    if not isinstance(value, str) or not (0 < len(value.strip()) <= 3900):
        raise ValueError("提醒事项应为 1 至 3900 个字符。")
    return value.strip()


def _channel(value: OutboundChannel) -> OutboundChannel:
    if value not in ("auto", "wechat", "qq"):
        raise ValueError("发送通道应为 auto、wechat 或 qq。")
    return value


class ReminderService:
    def __init__(self, path: Path, user_id: str):
        self._store = ReminderStore(path, user_id)
        self._scheduler = ReminderScheduler(self._store)

    def running(self, runtime: ChatRuntime) -> AbstractAsyncContextManager[None]:
        """由 FastAPI 在发送通道开放期间启动调度器，退出前等待在途投递。"""
        return self._scheduler.running(runtime)

    def create_reminder(self, text: str, when: Schedule | dict, *,
                        channel: OutboundChannel = "auto", request_id: str | None = None) -> dict:
        """新建一条独立提醒；重放同一次工具调用时返回原记录。"""
        saved = self._store.find_created(request_id) if request_id else None
        if saved is None:
            now = datetime.now(BEIJING)
            # 聊天工具和 Python 调用方共用结构化规则，校验通过才登记到数据库。
            schedule = SCHEDULE_ADAPTER.validate_python(when).for_creation(now)
            saved = self._store.create(_text(text), schedule, _channel(channel), now, request_id)
        self._scheduler.refresh([saved["id"]])
        return saved

    def list_reminders(self, *, kind: str | None = None, order_by: str = "next_wake_at",
                       limit: int | None = None) -> list[dict]:
        """列出本人有效提醒。默认按唤醒时间排序，传 next_scheduled_at 可按用户约定时间排列。"""
        if kind not in (None, "once", "recurring"):
            raise ValueError("类型应为 once 或 recurring。")
        return self._store.list_reminders(kind, order_by, limit)

    def update_reminder(self, reminder_id: int, changes: dict, *,
                        occurrence_at: str | datetime | None = None,
                        request_id: str | None = None) -> dict:
        """按编号改整条规则，或按原定时刻修改某一次的时间、正文、通道。"""
        saved = self._store.find_request("update", request_id) if request_id else None
        if saved is None:
            if not changes or changes.keys() - {"when", "text", "channel"}:
                raise ValueError("请指定要修改的 when、text 或 channel。")
            now = datetime.now(BEIJING)
            patch = {}
            original = _OCCURRENCE_TIME.validate_python(occurrence_at)
            if "when" in changes:
                schedule = SCHEDULE_ADAPTER.validate_python(changes["when"]).for_creation(now)
                if original is None:
                    patch["schedule"] = schedule
                elif isinstance(schedule, OnceSchedule):
                    patch["scheduled_at"] = schedule.at
                else:
                    raise ValueError("只改一次时请提供新的具体日期和时间。")
            if "text" in changes:
                patch["text"] = _text(changes["text"])
            if "channel" in changes:
                patch["channel"] = _channel(changes["channel"])
            saved = self._store.update(reminder_id, patch, original, now, request_id=request_id)
        self._scheduler.refresh([reminder_id])
        return saved

    def cancel_reminders(self, reminder_ids: list[int], *,
                         occurrence_at: str | datetime | None = None,
                         request_id: str | None = None) -> list[dict]:
        """按稳定编号批量取消；跳过单次时指定一条规则和原定时刻。"""
        if not reminder_ids or (occurrence_at is not None and len(reminder_ids) != 1):
            raise ValueError("请指定提醒编号；跳过某一次时只能指定一条规则。")
        original = _OCCURRENCE_TIME.validate_python(occurrence_at)
        result = self._store.cancel(reminder_ids, original, datetime.now(BEIJING), request_id=request_id)
        self._scheduler.refresh(reminder_ids)
        return result
