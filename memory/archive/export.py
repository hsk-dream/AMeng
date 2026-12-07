"""读取已封闭批次，生成可以直接交给 Hindsight 的 UTF-8 文件。"""

import json
from itertools import groupby
from operator import itemgetter

from .chunking import build_chunks
from memory.config import ExportConfig
from memory.database import connect, now_text


def export_chunks(config: ExportConfig, run_id: int, step_id: int) -> int:
    """在本轮末批之前切片。先固定文件编号，再一起登记全部 TXT 和已处理批次。"""
    thread = config.checkpoint_thread_id
    with connect(config.archive_path) as db:
        db.execute("BEGIN IMMEDIATE")
        # 单独 export 没有前置归档步骤，以它开始时的末批为界。重启沿用原轮次和字符上限。
        day = now_text()[:10]
        db.execute("""
            UPDATE dream_runs SET export_day=?, round_no=(SELECT COALESCE(MAX(round_no), -1)+1
                FROM dream_runs WHERE export_day=?), max_chars=?, protected_batch=COALESCE(protected_batch,
                (SELECT COALESCE(MAX(batch_no), 0) FROM archive_messages WHERE thread_id=?))
            WHERE id=? AND export_day IS NULL
        """, (day, day, config.max_chars, thread, run_id))
        day, round_no, limit, boundary = db.execute("""
            SELECT export_day, round_no, max_chars, protected_batch FROM dream_runs WHERE id=?
        """, (run_id,)).fetchone()

    with connect(config.archive_path) as db:
        db.execute("BEGIN IMMEDIATE")
        rows = db.execute("""
            SELECT batch_no, seq, message_type, text_content, retain_excluded FROM archive_messages AS m
            WHERE thread_id=? AND batch_no<? AND NOT EXISTS (SELECT 1 FROM chunk_export_batches AS b
                WHERE b.thread_id=m.thread_id AND b.batch_no=m.batch_no)
            ORDER BY batch_no, seq
        """, (thread, boundary))
        batches, processed_batches = [], []
        for number, group in groupby(rows, key=itemgetter("batch_no")):
            messages = [row for row in group if not row["retain_excluded"]]
            processed_batches.append((thread, number, run_id))
            if messages:
                batches.append({"batch_no": number, "messages": messages})

        chunks, _, _ = build_chunks(batches, limit)
        for index, chunk in enumerate(chunks, 1):
            document_id = f"{day}_{round_no:03d}_c_{index:04d}"
            relative = f"{day}/{document_id}.txt"
            path = config.output_root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            # 数据库回滚后可用同一编号重写本轮文件；读取方只会见到已经提交的清单。
            temporary = path.with_suffix(".tmp")
            temporary.write_text(chunk["text"], encoding="utf-8", newline="")
            temporary.replace(path)
            db.execute("""
                INSERT INTO chunks(export_id, path, document_id, batch_nos, last_batch, message_seqs)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (run_id, relative, document_id, json.dumps(chunk["batch_nos"]),
                  max(chunk["batch_nos"]), json.dumps(chunk["message_seqs"])))

        # 过滤后为空的批次也登记，只有当前末批留待下次。
        db.executemany("INSERT INTO chunk_export_batches(thread_id, batch_no, export_id) VALUES (?, ?, ?)",
                       processed_batches)
        db.execute("UPDATE stage_runs SET processed=?, finished_at=? WHERE id=?", (len(chunks), now_text(), step_id))
    return len(chunks)
