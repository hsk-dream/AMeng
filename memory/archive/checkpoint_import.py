"""从单份已完成的 checkpoint 追加本地聊天，保留首次归档的内容、顺序和批次。"""

import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone

from langchain.messages import ToolMessage
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

from channels.images import load_image_block
from chat.session import message_timestamp
from .images import index_message_images
from memory.config import ArchiveConfig
from memory.database import initialize_archive, now_text


def resolve_message_time(text, previous_time):
    """返回用于分批的北京时间和来源标记。

    消息开头有有效时间戳时返回该时间和 explicit，含义是程序处理来信或确认发送的时间。
    其余消息沿用上一条的有效时间并标为 inherited。此前也没有时间时返回 (None, "unknown")。
    """
    if stamp := message_timestamp(text):
        return stamp, "explicit"
    if previous_time is not None:
        return previous_time, "inherited"
    return None, "unknown"


def message_sender(message):
    """返回分批时计入的参与方：用户为 user，有正文且未调用工具的 AI 为 assistant，其余返回 None。"""
    if message.type == "human":
        return "user"
    if message.type == "ai" and not message.tool_calls and str(message.text).strip():
        return "assistant"
    # 工具结果、AI 工具调用、空 AI 文本和系统消息照常归档，但不补齐参与方。
    return None


def load_tail_batch(conn, checkpoint_thread_id, serde):
    """按入库序号找到会话的最后一批，返回末条消息的有效时间、批号及该批参与方集合。

    首次归档返回 (None, 0, set())，让追加逻辑从第 1 批开始。
    """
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
        SELECT seq, message_type, text_content
        FROM archive_messages
        WHERE thread_id = ? AND batch_no = ? AND message_type IN ('human', 'ai')
        ORDER BY seq DESC
    """, (checkpoint_thread_id, last["batch_no"])):
        if row["message_type"] == "ai" and "assistant" in participants:
            continue
        if sender := _stored_sender(conn, row, serde):
            participants.add(sender)
        if len(participants) == 2:
            break
    return previous_time, last["batch_no"], participants


def _new_messages(archive, thread, messages):
    """按快照顺序逐条产出本会话尚未归档的消息对象。

    即使消息已归档，仍检查它在该快照中的 ID。ID 缺失或在快照中重复时抛出 ValueError。
    """
    seen = set()
    for message in messages:
        if not message.id or message.id in seen:
            raise ValueError("消息 ID 缺失或重复，无法可靠去重；本次导入已回滚。")
        seen.add(message.id)
        if not archive.execute("""
            SELECT 1 FROM archive_messages WHERE thread_id=? AND message_id=?
        """, (thread, message.id)).fetchone():
            yield message


def _archive_payload(message, serde):
    """返回消息的序列化类型和字节，供归档库以后还原原消息。

    用户来信按附件顺序在副本正文末尾补入本地原图，找不到文件时在同一位置写入缺图提示。
    """
    if message.type == "human" and (image_ids := message.additional_kwargs.get("image_ids")):
        content = [message.content] if isinstance(message.content, str) else list(message.content)
        for image_id in image_ids:
            try:
                block = load_image_block(image_id)
            except FileNotFoundError:
                block = {"type": "text", "text": f"[原图缺失：{image_id}]"}
            content.append(block)
        message = message.model_copy(update={"content": content})
    return serde.dumps_typed(message)


def _stored_sender(conn, row, serde):
    """从归档行恢复分批用的参与方。用户行直接返回 user，有正文的 AI 行需解码以排除工具调用。"""
    if row["message_type"] == "human":
        return "user"
    if row["message_type"] == "ai" and row["text_content"].strip():
        payload_type, payload = conn.execute(
            "SELECT payload_type, payload FROM archive_messages WHERE seq=?", (row["seq"],)
        ).fetchone()
        return message_sender(serde.loads_typed((payload_type, payload)))
    return None


def _append_messages(conn, thread, checkpoint_id, messages, gap, serde):
    """在调用方的事务内追加一组非空、已去重的新消息，并写入图片索引和本次归档日志。

    从已有末批继续。该批已有双方参与且相邻有效时间相差超过 gap 时，当前消息另起一批。
    返回新增消息数与新建批次数，追加到原末批的消息只增加消息数。
    """
    previous_time, batch_no, participants = load_tail_batch(conn, thread, serde)
    initial_batch = batch_no
    first = None
    for message in messages:
        text = str(message.text)
        sent_at, time_source = resolve_message_time(text, previous_time)
        # 当前批次先包含双方，且与上一条有效时间的间隔超过阈值，才从本条开始新批。
        if not batch_no or (len(participants) == 2 and previous_time is not None
                            and sent_at is not None and sent_at - previous_time > gap):
            batch_no += 1
            participants.clear()
        if sender := message_sender(message):
            participants.add(sender)
        previous_time = sent_at

        # 导出正文只折叠实际换行；多行原文与附件保存在首次入库的 payload 中。
        flat_text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", " ")
        payload_type, payload = _archive_payload(message, serde)
        # 回忆工具返回的是既有记忆，保留在聊天归档中，但不能再作为新事实入库。
        exclude = isinstance(message, ToolMessage) and message.type == "tool" and message.name == "reflect_memory"
        cursor = conn.execute("""
            INSERT INTO archive_messages(thread_id, message_id, message_type, text_content, payload_type,
                payload, sent_at, time_source, batch_no, retain_excluded)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (thread, message.id, message.type, flat_text, payload_type, payload,
              sent_at.isoformat() if sent_at else None, time_source, batch_no, exclude))
        seq = cursor.lastrowid
        index_message_images(conn, thread, seq, message)
        if first is None:
            first = (message.id, seq, batch_no)

    added_batches = batch_no - initial_batch
    conn.execute("""
        INSERT INTO archive_logs (
            thread_id, archived_at, checkpoint_id, start_message_id, end_message_id, start_seq, end_seq,
            start_batch_no, end_batch_no, added_messages, added_batches
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (thread, datetime.now(timezone(timedelta(hours=8))).isoformat(), checkpoint_id,
          first[0], message.id, first[1], seq, first[2], batch_no, len(messages), added_batches))
    return {"added_messages": len(messages), "added_batches": added_batches}


def _latest_root_id(source_conn, thread):
    """查询指定会话根命名空间内最新的 checkpoint ID，尚无根快照时返回 None。"""
    row = source_conn.execute("""
        SELECT checkpoint_id FROM checkpoints WHERE thread_id=? AND checkpoint_ns=''
        ORDER BY checkpoint_id DESC LIMIT 1
    """, (thread,)).fetchone()
    return row[0] if row else None


def latest_checkpoint_id(config: ArchiveConfig) -> str | None:
    """只读查询配置指定会话的最新根快照 ID，供 Dream 固定本轮归档边界。

    源文件、快照表或该会话的根快照尚不存在时返回 None，其他数据库错误向调用方抛出。
    """
    source_path = config.source_path.resolve()
    if not source_path.exists():
        return None
    with closing(sqlite3.connect(source_path.as_uri() + "?mode=ro", uri=True)) as source:
        try:
            return _latest_root_id(source, config.checkpoint_thread_id)
        except sqlite3.OperationalError as error:
            # SqliteSaver 首次使用时才建表。新库没有快照，损坏或锁定等错误仍应上报。
            if str(error) == "no such table: checkpoints":
                return None
            raise


def import_checkpoint(source_conn, archive_conn, checkpoint_thread_id, gap_minutes=60, *, checkpoint_id=None,
                      run_id=None, step_id=None):
    """从指定会话导入一个根快照，省略 checkpoint_id 时选最新快照。

    仅追加已结束回合中的新消息，并与归档进度一同提交。返回新增消息数和批次数。
    正在执行的快照标记 in_flight，进度已越过的快照标记 superseded。重复导入当前进度的
    快照返回零计数。找不到指定快照会报错，导入出错时归档事务回滚。
    """
    thread = checkpoint_thread_id
    stats = {"added_messages": 0, "added_batches": 0}
    serde = JsonPlusSerializer()

    with source_conn, archive_conn:
        # 在同一源快照中定位并读取；写锁串行化不同入口的去重、分批、索引和进度。
        source_conn.execute("BEGIN")
        archive_conn.execute("BEGIN IMMEDIATE")
        if checkpoint_id is None:
            head = _latest_root_id(source_conn, thread)
        else:
            boundary = source_conn.execute("""
                SELECT checkpoint_id FROM checkpoints WHERE thread_id=? AND checkpoint_ns='' AND checkpoint_id=?
            """, (thread, checkpoint_id)).fetchone()
            head = boundary[0] if boundary else None
        if head is None:
            raise ValueError("原始数据库中找不到当前会话所需的 checkpoint。")
        progress = archive_conn.execute("""
            SELECT checkpoint_id FROM archive_checkpoint_progress WHERE thread_id=?
        """, (thread,)).fetchone()
        if progress and head <= progress[0]:
            # 只保存最近处理的快照。进度已经越过旧请求时，无法据此确认它也曾成功提交。
            if head < progress[0]:
                return {**stats, "superseded": True}
            _record_boundary(archive_conn, thread, run_id, step_id, 0)
            return stats

        row = source_conn.execute("""
            SELECT type, checkpoint FROM checkpoints WHERE thread_id=? AND checkpoint_ns='' AND checkpoint_id=?
        """, (thread, head)).fetchone()
        checkpoint = serde.loads_typed(tuple(row))
        channels = checkpoint["channel_values"]
        # AMeng 的 StateGraph 将待执行的入口、普通边和 Send 工具分支保存在这些通道。
        # 中间步骤与最终步骤都可能标记为 source=loop。静默办事的中间答复要等收尾节点移除。
        if ("__start__" in channels or any(key.startswith("branch:to:") for key in channels)
                or channels.get("__pregel_tasks")):
            return {**stats, "in_flight": True}

        messages = list(_new_messages(archive_conn, thread, channels.get("messages", ())))
        if messages:
            stats = _append_messages(archive_conn, thread, head, messages, timedelta(minutes=gap_minutes), serde)
        # 空快照和全为已有 ID 的快照同样已处理，延迟任务不能回退进度。
        archive_conn.execute("""
            INSERT INTO archive_checkpoint_progress(thread_id, checkpoint_id) VALUES (?, ?)
            ON CONFLICT(thread_id) DO UPDATE SET checkpoint_id=excluded.checkpoint_id
        """, (thread, head))
        _record_boundary(archive_conn, thread, run_id, step_id, stats["added_messages"])
    return stats


def _record_boundary(db, thread, run_id, step_id, count):
    """在原文写入的同一事务中固定末批和阶段结果，掉电后不会重选范围。"""
    if run_id is not None:
        db.execute("""
            UPDATE dream_runs SET protected_batch=(SELECT COALESCE(MAX(batch_no), 0)
            FROM archive_messages WHERE thread_id=?) WHERE id=?
        """, (thread, run_id))
        db.execute("UPDATE stage_runs SET processed=?, finished_at=? WHERE id=?", (count, now_text(), step_id))


def run_archive(config: ArchiveConfig, *, checkpoint_id=None, run_id=None, step_id=None) -> dict:
    """按配置打开只读快照库和独立的归档库，建好归档表后导入指定或最新的根快照。

    除本次新增数量和导入状态外，结果还包含会话已归档消息总数、最近处理的快照 ID 和归档路径。
    """
    source_path = config.source_path.resolve()
    archive_path = config.archive_path.resolve()
    # 直接构造配置的调用方也必须使用独立目标，避免在原库中建归档表。
    if source_path == archive_path:
        raise ValueError("归档数据库不能与原始 checkpoint 数据库相同。")

    archive_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(source_path.as_uri() + "?mode=ro", uri=True)) as source_conn:
        with closing(sqlite3.connect(archive_path)) as archive_conn:
            initialize_archive(archive_conn)
            stats = import_checkpoint(
                source_conn, archive_conn, config.checkpoint_thread_id, gap_minutes=config.gap_minutes,
                checkpoint_id=checkpoint_id, run_id=run_id, step_id=step_id,
            )

            # 空快照也会推进进度。与消息数在同一读取事务中查询，保证统计对应同一时点。
            archive_conn.execute("BEGIN")
            progress = archive_conn.execute("""
                SELECT checkpoint_id FROM archive_checkpoint_progress WHERE thread_id=?
            """, (config.checkpoint_thread_id,)).fetchone()
            total_messages = archive_conn.execute(
                "SELECT COUNT(*) FROM archive_messages WHERE thread_id = ?", (config.checkpoint_thread_id,),
            ).fetchone()[0]

    return {
        **stats,
        "total_messages": total_messages,
        "last_checkpoint": progress["checkpoint_id"] if progress else None,
        "archive_path": str(archive_path),
    }
