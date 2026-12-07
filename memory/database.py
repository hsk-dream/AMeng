"""定义聊天归档 SQLite 的完整表结构，供首次归档和服务启动共用。"""

import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path


BEIJING = timezone(timedelta(hours=8))


def now_text() -> str:
    """以带北京时间偏移的 ISO 时间记录运行与文件发布进度。"""
    return datetime.now(BEIJING).isoformat()


@contextmanager
def connect(path: Path):
    """打开独立的短事务连接，退出时提交或回滚并关闭。"""
    with closing(sqlite3.connect(path)) as db, db:
        db.row_factory = sqlite3.Row
        yield db


def initialize_archive(conn: sqlite3.Connection) -> None:
    """为归档连接启用按列名读取，并在一个写事务中创建缺少的表和索引。

    服务启动和归档入口都可用新连接调用；成功时整套结构一起提交，异常时回滚建表事务。
    """
    conn.row_factory = sqlite3.Row
    with conn:
        conn.executescript("""
            BEGIN IMMEDIATE;
            CREATE TABLE IF NOT EXISTS archive_messages (
                seq INTEGER PRIMARY KEY,
                thread_id TEXT NOT NULL,
                message_id TEXT NOT NULL,
                message_type TEXT NOT NULL,
                text_content TEXT NOT NULL,
                payload_type TEXT NOT NULL,
                payload BLOB NOT NULL,
                sent_at TEXT,
                time_source TEXT NOT NULL CHECK (time_source IN ('explicit', 'inherited', 'unknown')),
                batch_no INTEGER NOT NULL CHECK (batch_no >= 1),
                retain_excluded INTEGER NOT NULL DEFAULT 0,
                UNIQUE (thread_id, message_id)
            );
            CREATE TABLE IF NOT EXISTS archive_checkpoint_progress (
                thread_id TEXT PRIMARY KEY,
                checkpoint_id TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS archive_logs (
                log_id INTEGER PRIMARY KEY,
                thread_id TEXT NOT NULL,
                archived_at TEXT NOT NULL,
                checkpoint_id TEXT NOT NULL,
                start_message_id TEXT NOT NULL,
                end_message_id TEXT NOT NULL,
                start_seq INTEGER NOT NULL,
                end_seq INTEGER NOT NULL,
                start_batch_no INTEGER NOT NULL CHECK (start_batch_no >= 1),
                end_batch_no INTEGER NOT NULL CHECK (end_batch_no >= start_batch_no),
                added_messages INTEGER NOT NULL CHECK (added_messages > 0),
                added_batches INTEGER NOT NULL CHECK (added_batches >= 0 AND added_batches <= added_messages)
            );
            -- 所有会话共用 seq，每个会话内部按 seq 还原归档顺序。
            CREATE INDEX IF NOT EXISTS idx_archive_messages_thread_seq
                ON archive_messages (thread_id, seq);
            -- 恢复末批参与方时只读该批，不回读所有历史批次。
            CREATE INDEX IF NOT EXISTS idx_archive_messages_thread_batch_seq
                ON archive_messages (thread_id, batch_no, seq);
            CREATE INDEX IF NOT EXISTS idx_archive_logs_thread_log
                ON archive_logs (thread_id, log_id);

            CREATE TABLE IF NOT EXISTS archive_image_refs (
                thread_id TEXT NOT NULL,
                image_id TEXT NOT NULL,
                seq INTEGER NOT NULL REFERENCES archive_messages(seq) ON DELETE CASCADE,
                position INTEGER NOT NULL CHECK (position >= 0),
                PRIMARY KEY (thread_id, image_id, seq DESC, position)
            ) WITHOUT ROWID;

            CREATE TABLE IF NOT EXISTS dream_runs (
                id INTEGER PRIMARY KEY,
                thread_id TEXT NOT NULL,
                command TEXT NOT NULL,
                checkpoint_id TEXT,
                protected_batch INTEGER,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                summary_status TEXT NOT NULL,
                export_day TEXT,
                round_no INTEGER,
                max_chars INTEGER,
                UNIQUE(export_day, round_no)
            );
            CREATE TABLE IF NOT EXISTS stage_runs (
                id INTEGER PRIMARY KEY,
                run_id INTEGER NOT NULL REFERENCES dream_runs(id),
                step TEXT NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                processed INTEGER NOT NULL DEFAULT 0,
                error TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_stage_run_step ON stage_runs(run_id, step, id);
            CREATE TABLE IF NOT EXISTS chunk_export_batches (
                thread_id TEXT NOT NULL,
                batch_no INTEGER NOT NULL,
                export_id INTEGER NOT NULL REFERENCES dream_runs(id),
                PRIMARY KEY(thread_id, batch_no)
            );
            CREATE TABLE IF NOT EXISTS chunks (
                id INTEGER PRIMARY KEY,
                export_id INTEGER NOT NULL REFERENCES dream_runs(id),
                path TEXT NOT NULL UNIQUE,
                document_id TEXT NOT NULL UNIQUE,
                batch_nos TEXT NOT NULL,
                last_batch INTEGER NOT NULL,
                message_seqs TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS chunk_uploads (
                chunk_id INTEGER NOT NULL REFERENCES chunks(id),
                server_url TEXT NOT NULL,
                bank_id TEXT NOT NULL,
                operation_id TEXT NOT NULL UNIQUE,
                submitted_at TEXT,
                completed_at TEXT,
                PRIMARY KEY(chunk_id, server_url, bank_id)
            );
            CREATE TABLE IF NOT EXISTS dream_schedule (
                thread_id TEXT PRIMARY KEY,
                last_chat_at TEXT,
                completed_day TEXT
            );
            COMMIT;
        """)
