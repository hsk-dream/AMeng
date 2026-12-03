"""从归档库增量读取完整 batch，直接导出按天保存、严格限长的 chunk TXT。"""

import json
import logging
import os
import re
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .chunking import build_chunks
from .config import ExportConfig


BEIJING = timezone(timedelta(hours=8))


def initialize_export_logs(conn):
    """建立导出成功日志，每一行同时保存进度与本轮有效文件清单。"""
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS chunk_export_logs (
            export_id INTEGER PRIMARY KEY,
            thread_id TEXT NOT NULL,
            exported_at TEXT NOT NULL,
            export_day TEXT NOT NULL,
            output_dir TEXT NOT NULL,
            round_no INTEGER NOT NULL CHECK (round_no >= 0),
            new_start_seq INTEGER NOT NULL,
            new_end_seq INTEGER NOT NULL CHECK (new_end_seq >= new_start_seq),
            new_message_count INTEGER NOT NULL CHECK (new_message_count > 0),
            exported_message_count INTEGER NOT NULL,
            max_chunk_chars INTEGER NOT NULL CHECK (max_chunk_chars > 0),
            batch_nos TEXT NOT NULL,
            oversized_batches TEXT NOT NULL,
            split_message_seqs TEXT NOT NULL,
            files_json TEXT NOT NULL,
            UNIQUE (output_dir, round_no)
        );
        CREATE INDEX IF NOT EXISTS idx_chunk_export_logs_thread_export
            ON chunk_export_logs (thread_id, export_id);
    """)


def next_export_round(conn, day_dir, export_day):
    """同一归档库按日期共享轮次，切换输出目录也不复用已成功的文档编号。"""
    row = conn.execute(
        "SELECT MAX(round_no) FROM chunk_export_logs WHERE export_day = ?", (export_day,),
    ).fetchone()
    highest = row[0] if row[0] is not None else -1
    pattern = re.compile(rf"{re.escape(export_day)}_(\d{{3,}})_c_\d{{4,}}\.txt", re.IGNORECASE)
    if day_dir.exists():
        for entry in day_dir.iterdir():
            match = pattern.fullmatch(entry.name)
            if match:
                highest = max(highest, int(match.group(1)))
    return highest + 1


def publish_chunk(text, destination):
    """先写同目录临时文件，再无覆盖地发布；不追加任何未计入预算的字符。"""
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=destination.parent,
            prefix=f".{destination.stem}.", suffix=".tmp", delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if os.name == "nt":
            # Windows rename 在目标存在时失败；不能使用会覆盖旧文件的 replace。
            os.rename(temporary_path, destination)
        else:
            os.link(temporary_path, destination)
    finally:
        # 只清理本次临时文件；已发布但未登记的文件留存，重试时跳过其轮次。
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def export_chunks(conn, output_root, checkpoint_thread_id, max_chars, *, now=None):
    """导出新增消息涉及 batch 的完整快照；全部文件和日志成功后才推进游标。

    同一末批可能后续追加，因而不同轮次可能有重复消息，不能直接全目录上传。
    文件发布不属于 SQLite 事务；失败时游标回滚，残留文件不进入成功清单。
    """
    # 即使本次无新增，非法上限也不能被视为一次成功的导出检查。
    if max_chars <= 0:
        raise ValueError("分块字符上限必须大于 0。")
    output_root = Path(output_root).resolve()
    stats = {
        "new_message_count": 0, "exported_message_count": 0, "exported_batch_count": 0,
        "chunk_count": 0, "max_chunk_chars": max_chars, "largest_chunk_chars": 0,
        "oversized_batches": [], "split_message_seqs": [], "files": [], "export_id": None,
    }
    # 选择导出范围前取得写锁，保证归档不会在选取范围与提交进度之间变化。
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        last = conn.execute("""
            SELECT new_end_seq FROM chunk_export_logs
            WHERE thread_id = ? ORDER BY export_id DESC LIMIT 1
        """, (checkpoint_thread_id,)).fetchone()
        last_seq = last[0] if last is not None else 0
        # 在同一事务中一次取出新增批次、数量和范围，避免先单独查询全会话上界。
        changed = conn.execute("""
            SELECT batch_no, MIN(seq) AS first_new_seq, MAX(seq) AS last_new_seq, COUNT(*) AS new_count
            FROM archive_messages WHERE thread_id = ? AND seq > ?
            GROUP BY batch_no ORDER BY batch_no
        """, (checkpoint_thread_id, last_seq)).fetchall()
        if not changed:
            return stats
        upper_seq = max(item["last_new_seq"] for item in changed)

        batches = []
        for item in changed:
            messages = conn.execute("""
                SELECT seq, message_type, text_content FROM archive_messages
                WHERE thread_id = ? AND batch_no = ? AND seq <= ? ORDER BY seq
            """, (checkpoint_thread_id, item["batch_no"], upper_seq)).fetchall()
            batches.append({"batch_no": item["batch_no"], "messages": messages})
        chunks, oversized, split_messages = build_chunks(batches, max_chars)

        # 日期按导出时刻固定一次；一个运行跨过午夜也不会把本轮文件分到两个目录。
        exported_at = (now if now is not None else datetime.now(BEIJING)).astimezone(BEIJING)
        export_day = exported_at.strftime("%Y-%m-%d")
        day_dir = output_root / export_day
        round_no = next_export_round(conn, day_dir, export_day)
        day_dir.mkdir(parents=True, exist_ok=True)
        files = []
        for index, chunk in enumerate(chunks, start=1):
            destination = day_dir / f"{export_day}_{round_no:03d}_c_{index:04d}.txt"
            publish_chunk(chunk["text"], destination)
            files.append({
                "path": str(destination), "char_count": len(chunk["text"]),
                "separator_before": chunk["separator_before"],
                "batch_nos": chunk["batch_nos"], "sources": chunk["sources"],
                "split_batch": chunk["split_batch"],
            })

        new_count = sum(item["new_count"] for item in changed)
        message_count = sum(len(batch["messages"]) for batch in batches)
        cursor = conn.execute("""
            INSERT INTO chunk_export_logs (
                thread_id, exported_at, export_day, output_dir, round_no,
                new_start_seq, new_end_seq, new_message_count, exported_message_count,
                max_chunk_chars, batch_nos, oversized_batches, split_message_seqs, files_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            checkpoint_thread_id, exported_at.isoformat(), export_day, str(day_dir), round_no,
            min(item["first_new_seq"] for item in changed), upper_seq, new_count, message_count,
            max_chars, json.dumps([batch["batch_no"] for batch in batches]),
            json.dumps(oversized), json.dumps(split_messages), json.dumps(files, ensure_ascii=False),
        ))
        stats.update({
            "new_message_count": new_count, "exported_message_count": message_count,
            "exported_batch_count": len(batches), "chunk_count": len(chunks),
            "largest_chunk_chars": max(item["char_count"] for item in files),
            "oversized_batches": oversized, "split_message_seqs": split_messages,
            "files": files, "export_id": cursor.lastrowid,
        })
    # 离开事务并完成提交后，才将成功结果和文件清单交给调用方。
    return stats


def run_export(config: ExportConfig) -> dict:
    """导出完整批次的 TXT 快照，返回新增消息计数和成功文件统计。"""
    # mode=rw 只打开已有的归档库，避免配置错误时生成一个空数据库。
    archive_uri = config.archive_path.resolve().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(archive_uri, uri=True)) as conn:
        initialize_export_logs(conn)
        stats = export_chunks(conn, config.output_root, config.checkpoint_thread_id, config.max_chars)
    # 算法只返回数据；成功发布之后由执行层记录警报，CLI 与 Dream 使用同一出口。
    logger = logging.getLogger("ameng.dream")
    for item in stats["oversized_batches"]:
        logger.warning("超长 batch %s：%s 字符，上限 %s，已按消息边界分块",
                       item["batch_no"], item["char_count"], config.max_chars)
    for seq in stats["split_message_seqs"]:
        logger.warning("超长单条消息 seq=%s：已按上限 %s 递归切分", seq, config.max_chars)
    return stats
