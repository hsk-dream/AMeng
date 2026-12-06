"""将 SQLite 中每条提醒的下一个实际时刻交给 asyncio 调度器。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import datetime
from threading import RLock
from typing import TYPE_CHECKING

from apscheduler.jobstores.base import JobLookupError
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app_log import configure_logging, log_error
from chat.runtime import ChatRuntime, ChatStopping, finish_in_flight
from .schedule import BEIJING

if TYPE_CHECKING:
    from .store import Delivery, ReminderStore


class ReminderScheduler:
    def __init__(self, store: ReminderStore):
        self._store = store
        self._scheduler: AsyncIOScheduler | None = None
        self._registered: dict[int, datetime] = {}
        self._missed: dict[int, datetime] = {}
        self._active: dict[int, asyncio.Task] = {}
        # 工具在工作线程更新调度，定时回调在事件循环运行。锁只覆盖任务登记。
        self._lock = RLock()

    @asynccontextmanager
    async def running(self, runtime: ChatRuntime) -> AsyncGenerator[None, None]:
        self._runtime = runtime
        self._logger = configure_logging("reminders")
        await asyncio.to_thread(self._store.recover_interrupted)
        scheduler = AsyncIOScheduler(timezone=BEIJING)
        scheduler.start(paused=True)
        try:
            with self._lock:
                self._scheduler = scheduler
                wakeups = self._store.wakeups()
                now = datetime.now(BEIJING)
                self._missed = {rid: due for rid, due in wakeups.items() if due <= now}
                self._sync_jobs(wakeups, set(wakeups))
            scheduler.resume()
            yield
        finally:
            with self._lock:
                scheduler.pause()
                self._scheduler = None
                self._registered.clear()
                active = list(self._active.values())
            # 先等已启动的模型生成和平台回执，再由外层关闭微信、QQ 以及聊天库。
            async def drain() -> None:
                if active:
                    await asyncio.gather(*active, return_exceptions=True)
            try:
                await finish_in_flight(drain())
            finally:
                scheduler.shutdown(wait=False)

    def refresh(self, reminder_ids: list[int]) -> None:
        """仅在规则改变或某次执行结束后重新登记受影响的编号。"""
        with self._lock:
            if self._scheduler is not None:
                self._sync_jobs(self._store.wakeups(reminder_ids), set(reminder_ids))

    def _sync_jobs(self, wakeups: dict[int, datetime], affected: set[int]) -> None:
        scheduler = self._scheduler
        assert scheduler is not None
        for rid in affected.intersection(self._registered) - wakeups.keys():
            try:
                scheduler.remove_job(str(rid))
            except JobLookupError:
                pass  # 日期任务可能刚刚提交给事件循环；回调还会核对登记时刻。
            del self._registered[rid]
        for rid, due in wakeups.items():
            if rid in self._active or self._registered.get(rid) == due:
                continue
            # 数据库给出的时刻已计入日历、改期、取消和重试。每条规则只预约最近一次。
            scheduler.add_job(self._wake, "date", run_date=due, args=(rid, due),
                              id=str(rid), replace_existing=True, misfire_grace_time=None)
            self._registered[rid] = due

    async def _wake(self, rid: int, due: datetime) -> None:
        with self._lock:
            if self._scheduler is None or self._registered.get(rid) != due or rid in self._active:
                return
            del self._registered[rid]
            catchup = self._missed.pop(rid, None) == due
            # 让服务持有实际投递任务；关闭 APScheduler 时不会取消已开始的投递。
            self._active[rid] = asyncio.create_task(self._run(rid, catchup), name=f"reminder-{rid}")

    async def _run(self, rid: int, catchup: bool) -> None:
        try:
            delivery = await asyncio.to_thread(self._store.claim_due, rid, datetime.now(BEIJING),
                                               catchup=catchup)
            if delivery is not None:
                await self._deliver(delivery)
        except Exception as exc:
            log_error(self._logger, f"提醒 {rid} 执行失败", exc)
        finally:
            with self._lock:
                self._active.pop(rid, None)
                self.refresh([rid])

    async def _deliver(self, delivery: Delivery) -> None:
        time_label = delivery.scheduled_at.strftime("%Y-%m-%d %H:%M:%S")
        prefix = f"原定北京时间 {time_label} 的提醒\n"
        body = delivery.body
        if delivery.body is None:
            try:
                message = await asyncio.to_thread(self._runtime.ameng.render_reminder,
                                                  delivery.text, delivery.scheduled_at, delivery.is_catchup)
                if not isinstance(message, str) or not message.strip() or len(prefix + message.strip()) > 4000:
                    message = delivery.text
            except Exception as exc:
                log_error(self._logger, "提醒文案生成失败，使用事项原文", exc)
                message = delivery.text
            body = message.strip()
            if not await asyncio.to_thread(self._store.save_body, delivery, body):
                return
        # 正文跨重试复用；若重启时首次确认需要补发，在投递时为同一正文加上原定时间。
        outgoing = prefix + body if delivery.is_catchup else body
        began = False

        async def begin_send() -> bool:
            nonlocal began
            began = await asyncio.to_thread(self._store.begin_send, delivery)
            return began

        try:
            result = await self._runtime.send_to_owner(outgoing, channel=delivery.channel, before_send=begin_send)
        except ChatStopping:
            status, detail, channel = "failed", "正在关闭，平台未收到请求。", None
        except Exception as exc:
            log_error(self._logger, "提醒投递中断", exc)
            status, detail, channel = ("unknown", "平台回执未返回。", None) if began else (
                "failed", "尚未开始平台投递。", None)
        else:
            if not began:
                return  # 等待回合时已有新版本，旧调用没有发送权或写回权限。
            status = "failed" if result.status == "not_sent" else result.status
            detail, channel = result.detail, result.channel
        await asyncio.to_thread(self._store.finish, delivery, status, datetime.now(BEIJING),
                                detail=detail, actual_channel=channel)
        self._logger.info("提醒投递 | 编号=%s | 结果=%s", delivery.reminder_id, status)
