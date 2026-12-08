"""Dream 的三个存档步骤。完整运行与离线单步共用步骤日志及恢复入口。"""

import asyncio
import logging
from contextlib import contextmanager

from filelock import FileLock, Timeout

from app_log import log_error

from memory.archive.checkpoint_import import latest_checkpoint_id, run_archive
from memory.archive.export import export_chunks
from memory.config import archive_location, load_archive_config, load_export_config, load_sync_config
from .progress import DreamProgress
from memory.hindsight.upload import DreamPaused, HindsightOperationError, upload_chunks
from memory.database import connect


class DreamBusy(RuntimeError):
    """另一个写入者已取得这份归档的运行锁。"""


class CheckpointDeferred(Exception):
    """手动选择的快照尚在运行或已被越过，留待下次选择新的已结束快照。"""


def _archive(progress, run, step_id, choose_latest):
    """固定本轮快照，再原子提交原文与末批。空会话也可继续导出既有积压。"""
    head = run.checkpoint_id
    if head is None and choose_latest:
        head = latest_checkpoint_id(load_archive_config())
    if head is None:
        with connect(progress.path) as db:
            db.execute("""
                UPDATE dream_runs SET protected_batch=(SELECT COALESCE(MAX(batch_no), 0)
                FROM archive_messages WHERE thread_id=?) WHERE id=?
            """, (progress.thread, run.id))
        return None
    with connect(progress.path) as db:
        db.execute("UPDATE dream_runs SET checkpoint_id=?, summary_status=? WHERE id=?",
                   (head, "pending" if run.command == "dream" else "none", run.id))
    stats = run_archive(load_archive_config(), checkpoint_id=head, run_id=run.id, step_id=step_id)
    if stats.get("in_flight") or stats.get("superseded"):
        raise CheckpointDeferred("快照仍在处理或已被越过")
    return head


@contextmanager
def _stage(progress, run, name):
    """为实际执行的步骤记起止和产量。成功步骤跳过，正常关停留下未结束的记录。"""
    step_id = progress.begin_step(run.id, name)
    if step_id is None:
        yield None
        return
    logger = logging.getLogger("ameng.dream")
    logger.info("Dream %s 开始 %s", run.id, name)
    try:
        yield step_id
    except CheckpointDeferred as exc:
        progress.end_step(step_id, str(exc))
        logger.info("Dream %s 归档暂缓：%s", run.id, exc)
        raise
    except DreamPaused:
        raise
    except Exception as exc:
        error = str(exc) if isinstance(exc, HindsightOperationError) else type(exc).__name__
        progress.end_step(step_id, error)
        log_error(logger, f"Dream {run.id} 的 {name} 失败", exc)
        raise
    else:
        count = progress.end_step(step_id)
        logger.info("Dream %s 完成 %s，处理数量 %s", run.id, name, count)


async def _run_steps(progress, run, *, choose_latest, requested_head, target, notify, stop, profile):
    """按顺序归档、切片、上传。独立命令只走自己的阶段，成功的旧阶段复用原进度。"""
    if run.command in ("dream", "archive"):
        committed = False
        try:
            with _stage(progress, run, "archive") as step:
                head = run.checkpoint_id
                if step is not None:
                    head = await asyncio.to_thread(_archive, progress, run, step, choose_latest)
                committed = bool(head)
        except CheckpointDeferred:
            progress.finish_summary(run.id, "skipped")
            return progress.finish(run.id)
        finally:
            if notify and run.checkpoint_id == requested_head:
                notify(committed)

    if run.command in ("dream", "export"):
        with _stage(progress, run, "export") as step:
            if step is not None:
                await asyncio.to_thread(export_chunks, load_export_config(), run.id, step)

    if run.command in ("dream", "upload"):
        with _stage(progress, run, "upload") as step:
            if step is not None:
                if stop is not None and stop.is_set():
                    raise DreamPaused()
                await upload_chunks(load_sync_config(hindsight_target=target), run.id, step, profile=profile, stop=stop)
    return progress.finish(run.id)


async def run_memory(command="dream", *, checkpoint_id=None, run_id=None, progress=None,
                     hindsight_target=None, on_archive_finished=None, stop=None, profile=None):
    """运行三步或一个离线命令，返回快照和受保护末批。在线使用共享资料，离线路径在上传时读取资料。"""
    choose_latest = progress is None or run_id is not None
    progress = progress or DreamProgress(*archive_location())
    progress.path.parent.mkdir(parents=True, exist_ok=True)
    # CLI 和在线服务可以同时触发。同一归档库一次只运行一份存档工作；
    # 系统在进程退出时释放文件锁，等待远端期间聊天仍可读写自己的 SQLite。
    lock = FileLock(str(progress.path) + ".lock", timeout=0)
    try:
        lock.acquire()
    except Timeout as exc:
        raise DreamBusy("另一个 Dream 存档命令正在执行") from exc
    try:
        await asyncio.to_thread(progress.setup)
        run = progress.open_run(command, checkpoint_id, run_id)
        if run.finished_at:
            if on_archive_finished and run.checkpoint_id == checkpoint_id:
                on_archive_finished(bool(checkpoint_id and run.protected_batch is not None))
            return run
        return await _run_steps(progress, run, choose_latest=choose_latest, requested_head=checkpoint_id,
                                target=hindsight_target, notify=on_archive_finished, stop=stop, profile=profile)
    finally:
        lock.release()
