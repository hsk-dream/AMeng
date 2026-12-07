"""用已导出批次和文件回执判断哪些旧回合可以进入摘要。"""

from memory.database import connect


def _confirmed(path, thread, server, bank, *, protected_batch=None, for_request=False):
    """顺序读取本会话原文；首个尚无完整回执的旧批次会截断可压缩前缀。"""
    if not path.is_file():
        return {}, 0
    with connect(path) as db:
        db.execute("BEGIN")
        newest = db.execute("SELECT COALESCE(MAX(batch_no), 0) FROM archive_messages WHERE thread_id=?",
                            (thread,)).fetchone()[0]
        boundary = newest if protected_batch is None else protected_batch
        # 短批次可合并，长批次可跨文件；只要任一所属文件未获回执，就保留整批原文。
        ready = {r[0] for r in db.execute("""
            SELECT b.batch_no FROM chunk_export_batches b WHERE b.thread_id=? AND b.batch_no<? AND NOT EXISTS (
                SELECT 1 FROM chunks c JOIN json_each(c.batch_nos) n
                LEFT JOIN chunk_uploads u ON u.chunk_id=c.id AND u.server_url=? AND u.bank_id=?
                WHERE c.export_id=b.export_id AND n.value=b.batch_no AND u.completed_at IS NULL)
        """, (thread, boundary, server.rstrip("/"), bank))}
        if for_request:
            ready.add(newest)
        result = {}
        for mid, batch in db.execute("SELECT message_id, batch_no FROM archive_messages WHERE thread_id=? ORDER BY seq",
                                     (thread,)):
            if batch not in ready:
                break
            result[mid] = batch
    return result, boundary


def confirmed_for_checkpoint(path, thread, server, bank, *, protected_batch=None):
    """持久摘要使用本轮固定末批，只有全部所属切片已入库的旧批可纳入。"""
    return _confirmed(path, thread, server, bank, protected_batch=protected_batch)


def confirmed_for_request(path, thread, server, bank):
    """一次模型请求还可临时折叠本地有原文的末批；checkpoint 原文继续保留。"""
    return _confirmed(path, thread, server, bank, for_request=True)[0]


def has_backlog(path, thread, server, bank):
    """检查尚未导出的封批或指定 bank 未确认的 TXT，包含单独 CLI 留下的工作。"""
    with connect(path) as db:
        return bool(db.execute("""
            SELECT EXISTS(SELECT 1 FROM archive_messages m WHERE thread_id=?
                AND batch_no<(SELECT MAX(batch_no) FROM archive_messages WHERE thread_id=?)
                AND NOT EXISTS(SELECT 1 FROM chunk_export_batches b WHERE b.thread_id=m.thread_id AND b.batch_no=m.batch_no))
            OR EXISTS(SELECT 1 FROM chunks c JOIN dream_runs r ON r.id=c.export_id
                LEFT JOIN chunk_uploads u ON u.chunk_id=c.id AND u.server_url=? AND u.bank_id=?
                WHERE r.thread_id=? AND u.completed_at IS NULL)
        """, (thread, thread, server.rstrip("/"), bank, thread)).fetchone()[0])
