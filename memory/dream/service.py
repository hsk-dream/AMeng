"""协调每日 Dream、聊天窗口触发和共享 checkpoint 的安全压缩。"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path
from typing import Literal

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app_log import log_error
from chat.checkpoints import ChatCheckpoints
from chat.runtime import ChatStopping, finish_in_flight
from chat.summary import DreamSummary, prepare_dream_summary
from chat.user_profile import UserProfile
from .coverage import confirmed_for_checkpoint, confirmed_for_request, has_backlog
from memory.hindsight.upload import DreamPaused
from .pipeline import run_memory
from .progress import DreamProgress, DreamRun, StageProgress

BEIJING = timezone(timedelta(hours=8))


@dataclass(frozen=True)
class DreamStatus:
    """最近完整 Dream 的持久进度，以及当前在线任务是否运行、排队或正为该轮整理摘要。"""

    run: DreamRun | None
    stages: dict[str, StageProgress]
    running: bool
    queued: bool
    summarizing: bool


class DreamService:
    """同一本人会话只运行一个 Dream；同步模型线程通过事件循环通知后台。"""

    def __init__(self, archive_path: Path, thread_id: str, hindsight_target: tuple[str, str],
                 gap_minutes: int, *, clock=None, logger=None):
        """绑定会话的归档库和 Hindsight 目标（服务地址、bank ID），准备调度状态。

        gap_minutes 是夜间检查要求超过的空闲分钟数。clock 可替换默认的北京时间时钟；
        数据库进度的恢复和调度器的启动由 running 负责。
        """
        self.archive_path = archive_path
        self.thread_id = thread_id
        self.hindsight_target = hindsight_target
        self.progress = DreamProgress(archive_path, thread_id)
        self.gap = timedelta(minutes=gap_minutes)
        self.now = clock or (lambda: datetime.now(BEIJING))
        self.logger = logger or logging.getLogger("ameng.dream")
        self.last_chat_at: datetime | None = None
        self.inbound_active = False
        self._loop = None
        self._scheduler = None
        self._latest_finished_checkpoint_id: str | None = None
        self._task: asyncio.Task[bool] | None = None
        self._running_checkpoint_id: str | None = None
        self._local_archive_ready: asyncio.Future[bool] | None = None
        self._queued_checkpoint_id: str | None = None
        self._summary_run_id: int | None = None
        self._activity_write: asyncio.Task[None] | None = None
        self._night_lock = asyncio.Lock()
        self._stop = asyncio.Event()

    def confirmed_for_request(self) -> dict[str, int]:
        """为当前模型请求返回可临时压缩的连续前缀，按消息 ID 查归档批号。

        已归档的末批可用本地原文确认，先前批次仍须逐条具备凭据。
        """
        return confirmed_for_request(self.archive_path, self.thread_id, *self.hindsight_target)

    def _prepare_summary(self, checkpoint_id: str, protected_batch: int) -> DreamSummary | None:
        """在工作线程读取指定快照和当前摘要，用可持久压缩的完整回合生成摘要计划。

        生成计划期间聊天可以继续。没有符合条件的消息前缀时返回 None。
        """
        confirmed, last_batch = confirmed_for_checkpoint(self.archive_path, self.thread_id, *self.hindsight_target,
                                                         protected_batch=protected_batch)
        fixed, live = self.checkpoints.summary_states(checkpoint_id)
        return prepare_dream_summary(self.model, fixed, live, confirmed, last_batch, profile=self.profile)

    async def _flush_activity(self):
        """在工作线程保存最后来信回合的结束时间，写入期间又有来信时继续保存最新值。

        SQLite 写入失败会记入日志并结束本次后台写入，聊天回合可以独立结束。
        """
        while self.last_chat_at is not None:
            stamp = self.last_chat_at
            try:
                await asyncio.to_thread(self.progress.save_activity, stamp)
            except sqlite3.Error as exc:
                log_error(self.logger, "保存 Dream 空闲时间失败", exc)
                return
            if self.last_chat_at == stamp:
                return

    async def turn_finished(self, *, inbound: bool):
        """在调用方释放聊天回合锁前，记录已结束的最新快照，供下次 Dream 使用。

        inbound 为真表示用户来信，同时刷新空闲计时并安排后台写库。主动投递只更新快照。
        """
        if inbound:
            self.last_chat_at = self.now()
            if self._activity_write is None or self._activity_write.done():
                self._activity_write = asyncio.create_task(self._flush_activity(), name="dream-activity")
        try:
            head = await asyncio.to_thread(self.checkpoints.latest_id_if_finished)
            if head:
                self._latest_finished_checkpoint_id = head
        except Exception as exc:
            # 回合或主动投递已经完成，后台记账失败不能令调用方重新发送消息。
            log_error(self.logger, "记录 Dream 聊天边界失败", exc)

    @asynccontextmanager
    async def running(self, *, checkpoints: ChatCheckpoints, model, turn, profile: UserProfile):
        """绑定在线聊天共用的资料并续跑未完成的 Dream；关停时唤醒轮询并等待本地写入结束。"""
        self.profile = profile
        self.checkpoints, self.model, self.turn = checkpoints, model, turn
        await asyncio.to_thread(self.progress.setup)
        stamp, self._day = self.progress.schedule()
        self._latest_finished_checkpoint_id, last_inbound = await asyncio.to_thread(checkpoints.last_finished_checkpoint)
        self.last_chat_at = max(filter(None, (datetime.fromisoformat(stamp) if stamp else None, last_inbound)),
                                default=None)
        self._stop = asyncio.Event()
        self._loop = asyncio.get_running_loop()
        self._scheduler = AsyncIOScheduler(timezone=BEIJING)
        self._scheduler.add_job(self.check_nightly, "cron", hour=3, minute=0, id="nightly",
                                coalesce=True, misfire_grace_time=None)
        self._scheduler.start()
        if self.progress.unfinished() or has_backlog(self.archive_path, self.thread_id, *self.hindsight_target):
            self._begin(self.progress.archived_checkpoint(), force=True, recovery=True)
        startup = asyncio.create_task(self.check_nightly(), name="dream-startup")
        try:
            yield
        finally:
            self._loop = None
            self._scheduler.pause()
            self._stop.set()
            tasks = [task for task in (startup, self._task, self._activity_write) if task is not None]
            try:
                await finish_in_flight(asyncio.wait(tasks))
            finally:
                self._scheduler.shutdown(wait=False)
                self._scheduler = None

    async def check_nightly(self):
        """北京时间凌晨三点归档。用户还在聊天或空闲不足，整整一小时后再检查。"""
        async with self._night_lock:
            if self._loop is None:
                return
            now = self.now()
            day = (now - timedelta(hours=3)).date().isoformat()
            if self._day == day:
                return
            if self.inbound_active or (self.last_chat_at and now - self.last_chat_at <= self.gap):
                self._scheduler.add_job(self.check_nightly, "date", run_date=now + timedelta(hours=1),
                                        id="nightly-retry", replace_existing=True, misfire_grace_time=None)
                return
            head = self._latest_finished_checkpoint_id
            task = self._begin(head, force=True)
            pinned = self._running_checkpoint_id
            succeeded = await asyncio.shield(task)
            if succeeded and pinned != head and not self._stop.is_set():
                # 启动恢复可能正在处理较早的固定边界；本次到期检查还有最新快照要处理。
                await asyncio.shield(self._begin(head, force=True))
            if not self._stop.is_set():
                self.progress.checked_day(day)
                self._day = day

    def request_dream(self):
        """同步模型线程发现输入接近上限或已超窗时，通知服务事件循环安排 Dream 并立即返回。"""
        loop = self._loop
        if loop is not None:
            loop.call_soon_threadsafe(self._request_on_loop)

    def start_manual_dream(self) -> Literal["offline", "empty", "queued", "running", "started"]:
        """在事件循环中受理手动 Dream，立即返回调度结果；后台负责续办、归档和写回摘要。"""
        if self._loop is None:
            return "offline"
        if self._latest_finished_checkpoint_id is None:
            return "empty"
        running = self._task is not None and not self._task.done()
        # 即使快照相同，离线命令也可能刚留下待写回的摘要，手动请求允许再检查一次。
        if self._request_on_loop(force=True) is None:
            return "queued"
        if running:
            return "running"
        return "started"

    async def get_status(self) -> DreamStatus:
        """只读最近完整 Dream 的阶段记录，在线任务状态在本事件循环取样。"""
        run, stages = await asyncio.to_thread(self.progress.latest_dream)
        return DreamStatus(
            run, stages, running=self._task is not None and not self._task.done(),
            queued=self._queued_checkpoint_id is not None,
            summarizing=run is not None and self._summary_run_id == run.id,
        )

    def _request_on_loop(self, *, force: bool = False) -> asyncio.Future[bool] | None:
        """在事件循环上为最近已结束的快照请求 Dream，返回该轮本地归档的完成信号。

        force 允许重新检查已完成的同一快照。在途任务始终复用；边界不同时只排队最新快照。
        排队或服务已停止时返回 None。
        """
        if self._loop is not None:
            active = self._task is not None and not self._task.done()
            if active and self._running_checkpoint_id != self._latest_finished_checkpoint_id:
                # 手动命令和窗口阈值触发共用一个排队位置，当前任务继续完成。
                self._queued_checkpoint_id = self._latest_finished_checkpoint_id
                return
            self._begin(self._latest_finished_checkpoint_id, force=force)
            return self._local_archive_ready

    def _after_dream(self, local_archive_ready: asyncio.Future[bool], finished: asyncio.Task):
        """Dream 任务结束时，给尚未报告本地归档结果的本轮等待者发出 False。

        即使协程在首次执行前取消，等待者也能结束。服务仍运行且 finished 仍为当前任务时，
        接着启动排队的最新快照。
        """
        if not local_archive_ready.done():
            local_archive_ready.set_result(False)
        if self._loop is not None and self._task is finished and self._queued_checkpoint_id:
            head, self._queued_checkpoint_id = self._queued_checkpoint_id, None
            self._begin(head)

    def _begin(self, head, *, force=False, recovery=False):
        """为固定快照 head 启动或复用 Dream，head 为 None 时恢复已归档的积压工作。

        在途任务始终复用；相同快照已结束时，只有 force 为真才重新运行。
        返回的 Task 表示整轮自动恢复结果，本地归档结果由该轮单独的 Future 通知。
        """
        if self._task is not None and not self._task.done():
            return self._task
        if (not force and self._task is not None and self._running_checkpoint_id == head
                and not self._task.cancelled() and self._task.result()):
            return self._task
        self._running_checkpoint_id = head
        self._local_archive_ready = asyncio.get_running_loop().create_future()
        self._task = asyncio.create_task(self._run(head, self._local_archive_ready, recovery), name="dream")
        self._task.add_done_callback(partial(self._after_dream, self._local_archive_ready))
        return self._task

    def wait_for_archive(self) -> bool:
        """同步模型线程至多等五秒，返回最近已结束快照是否取得本地归档确认。

        服务未运行、没有快照、快照正在排队或等待超时均返回 False。后台上传和摘要可继续执行。
        """
        loop = self._loop
        if loop is None:
            return False
        async def wait():
            """在服务事件循环上取得本地归档信号，隔离当前等待者的取消，供其他等待者继续使用。"""
            if self._latest_finished_checkpoint_id is None:
                return False
            ready = self._request_on_loop()
            # 不同快照会排队；旧任务写摘要可能正等当前聊天锁，立即让模型重读现有凭据。
            # 超时只取消当前等待者，其他聊天和后台都仍能收到同一归档结果。
            return await asyncio.shield(ready) if ready is not None else False
        future = asyncio.run_coroutine_threadsafe(wait(), loop)
        try:
            return future.result(timeout=5)
        except TimeoutError:
            future.cancel()
            return False

    async def _run(self, head, ready, recovery):
        """先接续未完成的轮次，再处理新的快照。任一步失败就停止，等下一次触发。"""
        def archive_finished(committed):
            """只通知正在等待本次本地归档结果的聊天，不等待远端。"""
            if not ready.done():
                ready.set_result(committed)

        try:
            pending = self.progress.unfinished()
            processed_head = False
            for run_id in pending:
                if self._stop.is_set():
                    return False
                run = await run_memory(run_id=run_id, checkpoint_id=head, progress=self.progress,
                                       hindsight_target=self.hindsight_target, stop=self._stop, profile=self.profile,
                                       on_archive_finished=archive_finished if not ready.done() else None)
                if run.command == "dream":
                    await self._summarize(run)
                    processed_head |= run.checkpoint_id == head
            if self._stop.is_set():
                return False
            if recovery:
                # 上一次可能仅执行了离线归档或导出。只续办已归档数据，新回合等自己的触发。
                if not has_backlog(self.archive_path, self.thread_id, *self.hindsight_target):
                    return True
                head = self.progress.archived_checkpoint()
            if recovery or not processed_head:
                run = await run_memory(checkpoint_id=head, progress=self.progress, hindsight_target=self.hindsight_target,
                                       stop=self._stop, on_archive_finished=archive_finished, profile=self.profile)
                await self._summarize(run)
            return True
        except (ChatStopping, DreamPaused):
            return False
        except Exception as exc:
            log_error(self.logger, "Dream 已暂停，下一次运行按进度继续", exc)
            return False

    async def _summarize(self, run):
        """入库后跟踪本轮在线摘要，区分正在整理、正常停机和需要下次续办的失败。"""
        if not run.checkpoint_id or run.protected_batch is None or self._stop.is_set():
            return
        self._summary_run_id = run.id
        try:
            plan = await asyncio.to_thread(self._prepare_summary, run.checkpoint_id, run.protected_batch)
            if plan is not None:
                async with self.turn(inbound=False):
                    if not await asyncio.to_thread(self.checkpoints.apply_dream_summary, plan):
                        raise RuntimeError("聊天前缀发生变化，下一次 Dream 重新读取")
                    self._latest_finished_checkpoint_id = await asyncio.to_thread(self.checkpoints.latest_id_if_finished)
        except ChatStopping:
            raise
        except Exception:
            self.progress.finish_summary(run.id, "failed")
            raise
        finally:
            self._summary_run_id = None

        # 日志统计在结果落盘后读取，统计故障不会把已写回的摘要标记为失败。
        if plan is None:
            self.progress.finish_summary(run.id, "unchanged")
            self.logger.info("Dream %s 已完成归档，本次没有可压缩的旧回合。", run.id)
            return
        self.progress.finish_summary(run.id, "applied")
        kept = await asyncio.to_thread(self.progress.protected_message_count, run)
        self.logger.info("Dream %s 摘要已更新，压缩 %d 条消息，第 %d 批保留 %d 条。",
                         run.id, len(plan.message_ids), run.protected_batch, kept)
