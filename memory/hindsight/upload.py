"""按已发表的 TXT 提交 Hindsight 操作，每 30 秒确认入库结果。"""

import asyncio
from importlib import import_module
from uuid import uuid4

from chat.prompts import MEMORY_RETAIN_PROMPT, conversation_participants_prompt
from chat.user_profile import UserProfile
from memory.config import SyncConfig, load_offline_profile
from memory.database import connect, now_text


class HindsightOperationError(RuntimeError):
    """只含操作编号与远端状态，可写入步骤日志供重启后排查。"""


class DreamPaused(Exception):
    """服务正常关闭时退出等待；保留进行中的步骤供下次启动接续。"""


def pending_chunks(config: SyncConfig, boundary=None):
    """读取本人会话在目标库尚未完成的已发布文件，绝不扫描目录或重建正文。"""
    with connect(config.archive_path) as db:
        return db.execute("""
            SELECT c.id, c.path, c.document_id FROM chunks AS c
            JOIN dream_runs r ON r.id=c.export_id
            LEFT JOIN chunk_uploads u ON u.chunk_id=c.id AND u.server_url=? AND u.bank_id=?
            WHERE r.thread_id=? AND u.completed_at IS NULL
                AND (? IS NULL OR c.last_batch < ?)
            ORDER BY c.id
        """, (config.server_url, config.bank_id, config.checkpoint_thread_id, boundary, boundary)).fetchall()


def _operation(config, chunk_id):
    """发送前固定操作编号。重启已分配编号的文件先向远端查询。"""
    with connect(config.archive_path) as db:
        args = (chunk_id, config.server_url, config.bank_id)
        inserted = db.execute("""
            INSERT OR IGNORE INTO chunk_uploads(chunk_id, server_url, bank_id, operation_id) VALUES (?, ?, ?, ?)
        """, (*args, str(uuid4()))).rowcount
        row = db.execute("""
            SELECT operation_id, submitted_at, completed_at FROM chunk_uploads
            WHERE chunk_id=? AND server_url=? AND bank_id=?
        """, args).fetchone()
        return bool(inserted), row


def _completed(config, operation_id, step_id):
    """将单份文件的远端回执和本次成功数量一次提交。"""
    with connect(config.archive_path) as db:
        stamp = now_text()
        changed = db.execute("""
            UPDATE chunk_uploads SET completed_at=?, submitted_at=COALESCE(submitted_at, ?)
            WHERE operation_id=? AND completed_at IS NULL
        """, (stamp, stamp, operation_id)).rowcount
        if changed:
            db.execute("UPDATE stage_runs SET processed=processed+1 WHERE id=?", (step_id,))


async def _submit(client, config, chunk, op, context: str, *, retry=False):
    """首次读取 TXT 原文提交，明确失败的远端操作按原 UUID 重试。"""
    if retry:
        result = await client.operations.retry_operation(bank_id=config.bank_id, operation_id=op)
    else:
        path = config.output_root / chunk["path"]
        content = (await asyncio.to_thread(path.read_bytes)).decode("utf-8")
        result = await client.aretain(bank_id=config.bank_id, document_id=chunk["document_id"],
                                      operation_id=op, retain_async=True, content=content, context=context)
    if not result.success or result.operation_id != op or (not retry and not result.var_async):
        raise HindsightOperationError(f"Hindsight 未确认操作 {op}")
    with connect(config.archive_path) as db:
        db.execute("UPDATE chunk_uploads SET submitted_at=COALESCE(submitted_at, ?) WHERE operation_id=?",
                   (now_text(), op))


async def upload_chunks(config: SyncConfig, run_id: int, step_id: int, *, profile: UserProfile | None, stop=None):
    """关停时同时唤醒轮询和正在等回包的网络调用，收妥客户端后再释放运行锁。"""
    if stop is None:
        return await _upload(config, run_id, step_id, profile)
    if stop.is_set():
        raise DreamPaused()
    work = asyncio.create_task(_upload(config, run_id, step_id, profile))
    closing = asyncio.create_task(stop.wait())
    try:
        await asyncio.wait((work, closing), return_when=asyncio.FIRST_COMPLETED)
        if work.done():
            return await work
        raise DreamPaused()
    finally:
        for task in (work, closing):
            if not task.done():
                task.cancel()
        await asyncio.gather(work, closing, return_exceptions=True)


async def _upload(config, run_id, step_id, profile):
    """按 TXT 提交尚未完成的任务；轮询只覆盖还在排队或处理中的原操作。"""
    with connect(config.archive_path) as db:
        boundary = db.execute("SELECT protected_batch FROM dream_runs WHERE id=?", (run_id,)).fetchone()[0]
    chunks = pending_chunks(config, boundary)
    if not chunks:
        return
    if not config.server_url or not config.bank_id:
        raise ValueError("上传需要配置 Hindsight 地址和 bank ID")
    # 同一轮上传共用一份角色说明。离线命令只在有待处理切片时才打开资料库，TXT 仍按原文发送。
    if profile is None:
        profile = await asyncio.to_thread(load_offline_profile)
    context = f"{MEMORY_RETAIN_PROMPT}\n{conversation_participants_prompt(profile.saved_fields())}"
    sdk = await asyncio.to_thread(import_module, "hindsight_client")
    client = sdk.Hindsight(base_url=config.server_url)
    try:
        try:
            await client.aget_bank_config(bank_id=config.bank_id)
        except Exception as error:
            if getattr(error, "status", None) != 404:
                raise
            await client.acreate_bank(bank_id=config.bank_id)

        due, waiting = [], []
        for chunk in chunks:
            fresh, record = _operation(config, chunk["id"])
            op = record["operation_id"]
            if record["completed_at"]:
                continue
            if not fresh:
                # 掉电可发生在发送前，也可发生在收到回执前，只查询原编号。
                state = (await client.operations.get_operation_status(bank_id=config.bank_id, operation_id=op)).status
                if state == "completed":
                    _completed(config, op, step_id)
                    continue
                if state in ("failed", "cancelled"):
                    await _submit(client, config, chunk, op, context, retry=True)
                elif state == "not_found" and record["submitted_at"] is None:
                    await _submit(client, config, chunk, op, context)
                elif state in ("pending", "processing"):
                    waiting.append(op)
                    continue
                else:
                    raise HindsightOperationError(f"Hindsight 无法核实操作 {op} 的状态 {state}")
            else:
                await _submit(client, config, chunk, op, context)
            due.append(op)

        # 刚提交的操作可立即查询一次；本轮已经查到 processing 的原操作至少等 30 秒。
        while due or waiting:
            for op in due:
                state = (await client.operations.get_operation_status(bank_id=config.bank_id, operation_id=op)).status
                if state == "completed":
                    _completed(config, op, step_id)
                elif state in ("pending", "processing"):
                    waiting.append(op)
                else:
                    raise HindsightOperationError(f"Hindsight 操作 {op} 的状态为 {state}")
            if waiting:
                await asyncio.sleep(30)
            due, waiting = waiting, []
    finally:
        await client.aclose()
