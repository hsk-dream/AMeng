"""从最新 checkpoint 追加完整聊天，保存消息时间、连续批次与成功归档日志。"""

import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

from channels.images import load_image_block
from .config import ArchiveConfig


def initialize_archive(conn):
    """建立全新归档的两张表"""
    conn.row_factory = sqlite3.Row
    conn.executescript("""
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
            UNIQUE (thread_id, message_id)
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
        -- 定位归档末条消息，避免扫描整个会话再排序。
        CREATE INDEX IF NOT EXISTS idx_archive_messages_thread_seq
            ON archive_messages (thread_id, seq);
        -- 恢复末批参与方时只读该批，不回读所有历史批次。
        CREATE INDEX IF NOT EXISTS idx_archive_messages_thread_batch_seq
            ON archive_messages (thread_id, batch_no, seq);
        CREATE INDEX IF NOT EXISTS idx_archive_logs_thread_log
            ON archive_logs (thread_id, log_id);
    """)


def resolve_message_time(text, previous_time):
    """返回有效时间和来源；无时间继承前一条，初始未知不向后补填。

    只识别项目消息开头的 [年-月-日 时:分[:秒]]，正文中引用的日期不算。
    explicit 表示原消息有时间标记；它可能是处理或确认发送时间，
    不代表已经核实的平台发送时间。继承时间也不代表实际发送时刻。
    """
    match = re.match(r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}(?::\d{2})?)\]", text)
    if match is not None:
        try:
            return datetime.fromisoformat(match.group(1)).replace(
                tzinfo=timezone(timedelta(hours=8))
            ), "explicit"
        except ValueError:
            # 格式匹配但日期不存在时，例如 2 月 30 日，按没有有效时间继承。
            pass
    if previous_time is not None:
        return previous_time, "inherited"
    return None, "unknown"


def message_sender(message):
    """只将用户和有实际文本的非工具调用 AI 计入双方参与情况。"""
    if message.type == "human":
        return "user"
    if message.type == "ai" and not message.tool_calls and str(message.text).strip():
        return "assistant"
    # 工具结果、AI 工具调用、空 AI 文本和系统消息照常归档，但不补齐参与方。
    return None


def load_tail_batch(conn, checkpoint_thread_id, serde):
    """从归档恢复末条有效时间、末批编号与参与方，供本次新增消息衔接。"""
    last = conn.execute("""
        SELECT sent_at, batch_no FROM archive_messages
        WHERE thread_id = ? ORDER BY seq DESC LIMIT 1
    """, (checkpoint_thread_id,)).fetchone()
    if last is None:
        return None, 0, set()

    previous_time = datetime.fromisoformat(last["sent_at"]) if last["sent_at"] else None
    participants = set()
    # 人类消息直接判断类型；AI 需读原始字段，不能把工具调用当作阿梦的回复。
    # 游标逐条读取，确认双方都存在后即可停止，不把末批所有载荷一次加载到内存。
    for row in conn.execute("""
        SELECT message_type, text_content, payload_type, payload
        FROM archive_messages
        WHERE thread_id = ? AND batch_no = ? AND message_type IN ('human', 'ai')
        ORDER BY seq DESC
    """, (checkpoint_thread_id, last["batch_no"])):
        if row["message_type"] == "human":
            participants.add("user")
        elif "assistant" not in participants and row["text_content"].strip():
            message = serde.loads_typed((row["payload_type"], row["payload"]))
            if message_sender(message) == "assistant":
                participants.add("assistant")
        if len(participants) == 2:
            break
    return previous_time, last["batch_no"], participants


def import_checkpoints(source_conn, archive_conn, checkpoint_thread_id, gap_minutes=60):
    """只导入主命名空间的最新快照；已有消息只跳过，不覆盖也不删除。

    最近一次有新增消息的日志用于跳过相同 checkpoint，不回溯或验证父链。
    首次也只读取最新快照；为了保留压缩前的原文，调用方应在压缩、
    清理消息前先成功归档。此函数本身不负责触发压缩或调度归档。
    added_messages 仅统计实际插入行，added_batches 仅统计实际新建的批次。
    没有新消息就不写日志；新快照没有新 ID 时，下次可能再次读取和去重。
    历史内容、时间和批次不修改；修改 gap_minutes 也只影响今后新增消息。
    """
    source_conn.row_factory = sqlite3.Row
    stats = {"added_messages": 0, "added_batches": 0}
    serde = JsonPlusSerializer()
    gap = timedelta(minutes=gap_minutes)

    # 源端固定本次读取范围，避免聊天进行中混入不同时间的快照。
    # 目标端先取得写锁，再读取末批和日志，避免并发归档者使用过期状态。
    # 新消息与本次日志同事务提交；任何一步失败都一起回滚。
    with source_conn, archive_conn:
        source_conn.execute("BEGIN")
        archive_conn.execute("BEGIN IMMEDIATE")
        last_log = archive_conn.execute("""
            SELECT checkpoint_id FROM archive_logs
            WHERE thread_id = ? ORDER BY log_id DESC LIMIT 1
        """, (checkpoint_thread_id,)).fetchone()
        row = source_conn.execute("""
            SELECT checkpoint_id
            FROM checkpoints
            WHERE thread_id = ? AND checkpoint_ns = ''
            ORDER BY checkpoint_id DESC
            LIMIT 1
        """, (checkpoint_thread_id,)).fetchone()
        if row is None:
            raise ValueError("原始数据库中没有当前会话的 checkpoint。")

        head = row["checkpoint_id"]
        if last_log is not None and last_log["checkpoint_id"] == head:
            # 快照没有变化时，连消息数据也无需读取和反序列化。
            return stats

        # 固定本次 head，结束时不重取；最新快照中已删除的原文不能从这里恢复。
        row = source_conn.execute("""
            SELECT type, checkpoint FROM checkpoints
            WHERE thread_id = ? AND checkpoint_ns = '' AND checkpoint_id = ?
        """, (checkpoint_thread_id, head)).fetchone()
        checkpoint = serde.loads_typed((row["type"], row["checkpoint"]))
        messages = checkpoint["channel_values"].get("messages", [])
        ids = [message.id for message in messages]
        if any(not key for key in ids) or len(ids) != len(set(ids)):
            raise ValueError("消息 ID 缺失或重复，无法可靠去重；本次导入已回滚。")

        previous_time, batch_no, participants = load_tail_batch(archive_conn, checkpoint_thread_id, serde)
        first_new = None
        for message in messages:
            # 利用会话和消息 ID 的唯一索引逐条查询，不加载整份归档的 ID 清单。
            # 同一 ID 后来即使修改了正文或元数据，也保持首次归档的内容。
            exists = archive_conn.execute("""
                SELECT 1 FROM archive_messages
                WHERE thread_id = ? AND message_id = ?
            """, (checkpoint_thread_id, message.id)).fetchone()
            if exists is not None:
                # 跳过旧 ID 时也不能重置时间或参与方，否则会破坏跨次衔接。
                continue

            text = str(message.text)
            sent_at, time_source = resolve_message_time(text, previous_time)
            # 时间先按原文识别，再把正文中的每个实际换行替换成一个空格。
            # CRLF 按一次换行处理；连续两个 LF 得到两个空格，不合并其他空白或字面 \n。
            text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", " ")
            # 先看当前末批是否已包含双方，再判断新消息。补齐另一方的那条消息
            # 必须留在原批；单方或零参与方的批次持续向后合并，不回写旧批次号。
            starts_batch = batch_no == 0 or (
                len(participants) == 2
                and previous_time is not None
                and sent_at is not None
                and sent_at - previous_time > gap
            )
            if starts_batch:
                batch_no += 1
                participants = set()

            archived_message = message
            if message.type == "human" and (image_ids := message.additional_kwargs.get("image_ids")):
                # 按收图顺序填充归档副本；缺失标记属于附件状态，text_content 仍保留用户原话。
                content = [message.content] if isinstance(message.content, str) else list(message.content)
                for image_id in image_ids:
                    try:
                        block = load_image_block(image_id)
                    except FileNotFoundError:
                        block = {"type": "text", "text": f"[原图缺失：{image_id}]"}
                    content.append(block)
                archived_message = message.model_copy(update={"content": content})
            payload_type, payload = serde.dumps_typed(archived_message)
            cursor = archive_conn.execute("""
                INSERT INTO archive_messages (
                    thread_id, message_id, message_type,
                    text_content, payload_type, payload,
                    sent_at, time_source, batch_no
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                checkpoint_thread_id, message.id, message.type,
                text, payload_type, payload,
                sent_at.isoformat() if sent_at is not None else None, time_source, batch_no,
            ))
            # 只累计实际插入的新消息；事务失败会回滚并抛出异常，不返回成功计数。
            stats["added_messages"] += 1
            if starts_batch:
                stats["added_batches"] += 1
            # 在成功插入时记住消息的实际批次，避免后续新建批次改变首条消息的边界。
            last_new = (message.id, cursor.lastrowid, batch_no)
            if first_new is None:
                first_new = last_new
            sender = message_sender(message)
            if sender is not None:
                participants.add(sender)
            # 时间倒退也保存原值，并作为下一条的基准；不取历史最大值或重排。
            previous_time = sent_at

        if stats["added_messages"] > 0:
            # 起止位置及批次来自真正插入的首末行，不能取快照中已归档的旧消息。
            # 起止批次可以相同；续写已有末批时 added_batches 仍为 0。
            # 归档时间表示本次写日志的时刻，与消息发送/继承时间分开保存。
            archive_conn.execute("""
                INSERT INTO archive_logs (
                    thread_id, archived_at, checkpoint_id,
                    start_message_id, end_message_id, start_seq, end_seq,
                    start_batch_no, end_batch_no,
                    added_messages, added_batches
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                checkpoint_thread_id, datetime.now(timezone(timedelta(hours=8))).isoformat(), head,
                first_new[0], last_new[0], first_new[1], last_new[1],
                first_new[2], last_new[2],
                stats["added_messages"], stats["added_batches"],
            ))

    return stats


def run_archive(config: ArchiveConfig) -> dict:
    """从只读 checkpoint 追加未归档的消息，返回已提交的归档统计。"""
    source_path = config.source_path.resolve()
    archive_path = config.archive_path.resolve()
    # 直接构造配置的调用方也必须使用独立目标，避免在原库中建归档表。
    if source_path == archive_path:
        raise ValueError("归档数据库不能与原始 checkpoint 数据库相同。")

    archive_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(source_path.as_uri() + "?mode=ro", uri=True)) as source_conn:
        with closing(sqlite3.connect(archive_path)) as archive_conn:
            initialize_archive(archive_conn)
            stats = import_checkpoints(
                source_conn, archive_conn, config.checkpoint_thread_id, gap_minutes=config.gap_minutes,
            )

            # 在同一读取快照中查询累计数和末条成功日志，以免并发归档造成统计错位。
            archive_conn.execute("BEGIN")
            last_log = archive_conn.execute("""
                SELECT checkpoint_id FROM archive_logs
                WHERE thread_id = ? ORDER BY log_id DESC LIMIT 1
            """, (config.checkpoint_thread_id,)).fetchone()
            total_messages = archive_conn.execute(
                "SELECT COUNT(*) FROM archive_messages WHERE thread_id = ?", (config.checkpoint_thread_id,),
            ).fetchone()[0]

    # 首次遇到空快照时没有归档日志，直接返回 None 供入口展示。
    return {
        **stats,
        "total_messages": total_messages,
        "last_checkpoint": last_log["checkpoint_id"] if last_log else None,
        "archive_path": str(archive_path),
    }
