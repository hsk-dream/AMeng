"""用同一归档库记录 Dream 边界、三步起止和夜间调度日期。"""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from memory.database import connect, initialize_archive, now_text


@dataclass(frozen=True)
class DreamRun:
    """固定一次工作的会话、快照和末批；finished_at 表示所选存档步骤已经完成。"""

    id: int
    command: str
    checkpoint_id: str | None
    protected_batch: int | None
    finished_at: str | None
    summary_status: str


@dataclass(frozen=True)
class StageProgress:
    """最近一次尝试的结束时间和错误，处理数量累计同一步骤各次尝试的有效产量。"""

    finished_at: str | None
    error: str | None
    processed: int


class DreamProgress:
    def __init__(self, archive_path: Path, thread_id: str):
        """绑定单个共享会话。实际运行前才创建归档库。"""
        self.path = archive_path
        self.thread = thread_id

    def setup(self):
        """首次启动服务或离线命令时准备数据库和调度记录。"""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with connect(self.path) as db:
            initialize_archive(db)
            db.execute("INSERT OR IGNORE INTO dream_schedule(thread_id) VALUES (?)", (self.thread,))

    def schedule(self):
        """读取最近来信结束时间和已经检查的夜间日期。"""
        with connect(self.path) as db:
            return db.execute("SELECT last_chat_at, completed_day FROM dream_schedule WHERE thread_id=?",
                              (self.thread,)).fetchone()

    def save_activity(self, stamp: datetime):
        """保存用户活动时间；主动消息和摘要写回不调用本方法。"""
        with connect(self.path) as db:
            db.execute("UPDATE dream_schedule SET last_chat_at=? WHERE thread_id=?", (stamp.isoformat(), self.thread))

    def checked_day(self, day: str):
        """登记此次夜间检查，启动时只补最近一次到期检查。"""
        with connect(self.path) as db:
            db.execute("UPDATE dream_schedule SET completed_day=? WHERE thread_id=?", (day, self.thread))

    def archived_checkpoint(self):
        """启动续办已有 TXT 时，只选择已归档的快照，不把新聊天捎入旧轮。"""
        with connect(self.path) as db:
            row = db.execute("SELECT checkpoint_id FROM archive_checkpoint_progress WHERE thread_id=?",
                             (self.thread,)).fetchone()
            return row[0] if row else None

    def unfinished(self):
        """列出待续跑的命令和待在线摘要的完整 Dream，先处理较早的边界。"""
        with connect(self.path) as db:
            return [r[0] for r in db.execute("""
                SELECT id FROM dream_runs WHERE thread_id=? AND (finished_at IS NULL OR summary_status IN ('pending', 'failed'))
                ORDER BY id
            """, (self.thread,))]

    def latest_dream(self) -> tuple[DreamRun | None, dict[str, StageProgress]]:
        """在一个读事务中取本会话最近的完整 Dream 和各步骤进度，独立 CLI 单步记录不参与。"""
        if not self.path.is_file():
            return None, {}
        with connect(self.path) as db:
            db.execute("BEGIN")
            row = db.execute("""
                SELECT id, command, checkpoint_id, protected_batch, finished_at, summary_status
                FROM dream_runs WHERE thread_id=? AND command='dream' ORDER BY id DESC LIMIT 1
            """, (self.thread,)).fetchone()
            if row is None:
                return None, {}
            run = DreamRun(*row)
            stages = {}
            for name, finished, error, count in db.execute("""
                SELECT step, finished_at, error, SUM(processed) OVER (PARTITION BY step ORDER BY id)
                FROM stage_runs WHERE run_id=? ORDER BY id
            """, (run.id,)):
                stages[name] = StageProgress(finished, error, count)
        return run, stages

    def open_run(self, command, checkpoint_id, run_id=None) -> DreamRun:
        """重启按运行编号续跑，普通触发先接续同一命令失败或中断的轮次。"""
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            if run_id is None:
                pending = db.execute("""
                    SELECT id FROM dream_runs WHERE thread_id=? AND command=? AND finished_at IS NULL ORDER BY id LIMIT 1
                """, (self.thread, command)).fetchone()
                if pending:
                    run_id = pending[0]
                else:
                    run_id = db.execute("""
                        INSERT INTO dream_runs(thread_id, command, checkpoint_id, started_at, summary_status)
                        VALUES (?, ?, ?, ?, ?)
                    """, (self.thread, command, checkpoint_id, now_text(),
                          "pending" if command == "dream" and checkpoint_id else "none")).lastrowid
            return self.read_run(db, run_id)

    def read_run(self, db, run_id) -> DreamRun:
        """读取数据库中已提交的运行边界，包括第一步固定的末批。"""
        row = db.execute("""
            SELECT id, command, checkpoint_id, protected_batch, finished_at, summary_status FROM dream_runs
            WHERE thread_id=? AND id=?
        """, (self.thread, run_id)).fetchone()
        if row is None:
            raise ValueError("找不到当前会话的 Dream 记录")
        return DreamRun(*row)

    def begin_step(self, run_id, step):
        """成功步骤返回 None，中途关停复用原记录，明确失败则另记一次尝试。"""
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            last = db.execute("SELECT id, finished_at, error FROM stage_runs WHERE run_id=? AND step=? ORDER BY id DESC LIMIT 1",
                              (run_id, step)).fetchone()
            if last and not last["error"]:
                return None if last["finished_at"] else last["id"]
            return db.execute("INSERT INTO stage_runs(run_id, step, started_at) VALUES (?, ?, ?)",
                              (run_id, step, now_text())).lastrowid

    def end_step(self, step_id, error=None):
        """明确失败时保留已处理数量及错误；成功时关掉当前步骤的计时。"""
        with connect(self.path) as db:
            return db.execute("""
                UPDATE stage_runs SET finished_at=COALESCE(finished_at, ?), error=? WHERE id=? RETURNING processed
            """, (now_text(), error, step_id)).fetchone()[0]

    def finish(self, run_id) -> DreamRun:
        """所选阶段都成功后结束存档计时，在线摘要仍可在重启后继续。"""
        with connect(self.path) as db:
            db.execute("UPDATE dream_runs SET finished_at=COALESCE(finished_at, ?) WHERE id=?", (now_text(), run_id))
            return self.read_run(db, run_id)

    def finish_summary(self, run_id, result):
        """登记摘要结果；失败状态保留为待办，下次 Dream 可继续重试。"""
        with connect(self.path) as db:
            db.execute("UPDATE dream_runs SET summary_status=? WHERE id=?", (result, run_id))

    def protected_message_count(self, run: DreamRun) -> int:
        """统计本轮归档时末批的消息数，排除后续归档追加到同一批的消息。"""
        with connect(self.path) as db:
            return db.execute("""
                SELECT COUNT(*) FROM archive_messages WHERE thread_id=? AND batch_no=? AND seq<=(
                    SELECT end_seq FROM archive_logs WHERE thread_id=? AND checkpoint_id<=?
                    ORDER BY log_id DESC LIMIT 1)
            """, (self.thread, run.protected_batch, self.thread, run.checkpoint_id)).fetchone()[0]
