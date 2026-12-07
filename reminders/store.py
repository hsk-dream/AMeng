"""提醒的 SQLite 规则、单次例外与投递记录。每次操作独立开启连接，可在线程间共享。"""

import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

from .schedule import BEIJING, SCHEDULE_ADAPTER, OnceSchedule, Schedule


@dataclass(frozen=True)
class NextOccurrence:
    """同一发生点的原始标识、当前约定和调度唤醒时间，均为可排序的北京时间字符串。"""

    original_at: str
    scheduled_at: str
    wake_at: str
    text_override: str | None = None
    channel_override: str | None = None


@dataclass(frozen=True)
class Delivery:
    """认领时的投递快照。token 区分同一发生点在编辑或重试前后的工作者。"""

    reminder_id: int
    original_at: datetime
    scheduled_at: datetime
    text: str
    channel: str
    body: str | None
    is_catchup: bool
    attempt: int
    token: str


def _stamp(value: datetime) -> str:
    # 统一时区和小数位，SQLite 文本比较、主键和 Python 的时间先后顺序一致。
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("提醒时间必须带时区")
    return value.astimezone(BEIJING).isoformat(timespec="microseconds")


def _optional_stamp(value: datetime | None) -> str | None:
    return _stamp(value) if value is not None else None


def _validate_message(text, channel):
    if not isinstance(text, str) or not text.strip():
        raise ValueError("提醒内容不能为空")
    if channel not in ("auto", "wechat", "qq"):
        raise ValueError("提醒通道应为 auto、wechat 或 qq")


class ReminderStore:
    def __init__(self, path, user_id):
        self.path = Path(path)
        self.user_id = user_id
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS rules (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    owner TEXT NOT NULL, text TEXT NOT NULL, channel TEXT NOT NULL,
                    schedule TEXT NOT NULL, created_at TEXT NOT NULL,
                    cursor_at TEXT, consumed INTEGER NOT NULL DEFAULT 0,
                    cancelled INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS rules_owner ON rules(owner, cancelled);
                CREATE TABLE IF NOT EXISTS occurrences (
                    rule_id INTEGER NOT NULL REFERENCES rules(id), original_at TEXT NOT NULL,
                    run_at TEXT NOT NULL, text_override TEXT, channel_override TEXT,
                    state TEXT NOT NULL, attempt INTEGER NOT NULL DEFAULT 0, retry_at TEXT,
                    token TEXT, body TEXT, catchup INTEGER NOT NULL DEFAULT 0,
                    retry_allowed INTEGER NOT NULL DEFAULT 1, refresh_body INTEGER NOT NULL DEFAULT 0,
                    detail TEXT, actual_channel TEXT, finished_at TEXT,
                    PRIMARY KEY(rule_id, original_at)
                );
                CREATE INDEX IF NOT EXISTS occurrence_state ON occurrences(rule_id, state, run_at);
                CREATE TABLE IF NOT EXISTS requests (
                    owner TEXT NOT NULL, operation TEXT NOT NULL, request_id TEXT NOT NULL,
                    result TEXT NOT NULL, PRIMARY KEY(owner, operation, request_id)
                );
            """)

    @contextmanager
    def _connection(self, *, write=False):
        # 认领、推进规则和记录工具调用必须一起提交，避免并发取得同一原定发生点。
        with closing(sqlite3.connect(self.path, isolation_level=None)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            with db:
                yield db

    def _replay(self, db, operation, request_id):
        if not request_id:
            return None
        row = db.execute("SELECT result FROM requests WHERE owner=? AND operation=? AND request_id=?",
                         (self.user_id, operation, request_id)).fetchone()
        return json.loads(row["result"]) if row else None

    def _record(self, db, operation, request_id, result):
        if request_id:
            db.execute("INSERT INTO requests VALUES(?, ?, ?, ?)",
                       (self.user_id, operation, request_id, json.dumps(result, ensure_ascii=False)))
        return result

    def find_request(self, operation, request_id):
        with self._connection() as db:
            return self._replay(db, operation, request_id)

    def find_created(self, request_id):
        return self.find_request("create", request_id)

    def _rule(self, db, reminder_id):
        rule = db.execute("SELECT * FROM rules WHERE id=? AND owner=?",
                          (reminder_id, self.user_id)).fetchone()
        if rule is None:
            raise ValueError(f"找不到提醒 #{reminder_id}")
        return rule

    @staticmethod
    def _remaining(schedule: Schedule, consumed: int):
        # 单次规则消费后自然结束，只有循环规则才有配置的次数上限。
        if isinstance(schedule, OnceSchedule) or schedule.max_count is None:
            return None
        return max(0, schedule.max_count - consumed)

    def _save_cursor(self, db, rid, schedule, cursor, consumed):
        """在当前写事务中推进原计划，直到遇到首个仍需由规则生成的发生点。"""
        while cursor is not None and db.execute(
            "SELECT 1 FROM occurrences WHERE rule_id=? AND original_at=?", (rid, _stamp(cursor))
        ).fetchone():
            # 改期、跳过和已投递的发生点均各占原计划的一次。单次记录自己负责投递和重试。
            _, count, cursor = schedule.due_batch(cursor, cursor, self._remaining(schedule, consumed))
            consumed += count
        db.execute("UPDATE rules SET cursor_at=?, consumed=? WHERE id=?", (_optional_stamp(cursor), consumed, rid))

    def _next(self, db, rule) -> NextOccurrence | None:
        """按唤醒时间选出下一次，同时保留用户约定的时间，供工具展示和改期。"""
        if rule["cancelled"]:
            return None
        special = db.execute("""
            SELECT original_at, run_at AS scheduled_at, COALESCE(retry_at, run_at) AS wake_at,
                   text_override, channel_override
            FROM occurrences WHERE rule_id=? AND state IN ('pending', 'retry')
            ORDER BY wake_at, original_at LIMIT 1
        """, (rule["id"],)).fetchone()
        candidate = NextOccurrence(**special) if special else None
        normal = rule["cursor_at"]
        if normal and (candidate is None or (normal, normal) < (candidate.wake_at, candidate.original_at)):
            return NextOccurrence(original_at=normal, scheduled_at=normal, wake_at=normal)
        return candidate

    @staticmethod
    def _busy(db, rid):
        return db.execute("SELECT 1 FROM occurrences WHERE rule_id=? AND state IN ('preparing', 'sending')",
                          (rid,)).fetchone() is not None

    @staticmethod
    def _sending(db, rid):
        # 每条规则同一时间只会认领一次，管理操作据此告知用户哪一条已无法撤回。
        return db.execute("SELECT original_at FROM occurrences WHERE rule_id=? AND state='sending'",
                          (rid,)).fetchone()

    def _view(self, db, rule, schedule=None):
        schedule = schedule or SCHEDULE_ADAPTER.validate_json(rule["schedule"])
        candidate = self._next(db, rule)
        status = "active" if candidate or self._busy(db, rule["id"]) else "completed"
        return {
            "id": rule["id"], "text": rule["text"], "channel": rule["channel"],
            "kind": "once" if schedule.kind == "once" else "recurring",
            "schedule": schedule.model_dump(mode="json", exclude_none=True), "summary": schedule.summary,
            "created_at": rule["created_at"],
            "status": "cancelled" if rule["cancelled"] else status,
            "next_original_at": candidate.original_at if candidate else None,
            "next_scheduled_at": candidate.scheduled_at if candidate else None,
            "next_wake_at": candidate.wake_at if candidate else None,
            "next_text": (candidate.text_override or rule["text"]) if candidate else None,
            "next_channel": (candidate.channel_override or rule["channel"]) if candidate else None,
        }

    def create(self, text, schedule, channel, now, request_id=None):
        with self._connection(write=True) as db:
            prior = self._replay(db, "create", request_id)
            if prior is not None:
                return prior
            _validate_message(text, channel)
            first = schedule.first_at(now)
            if first is None:
                raise ValueError("规则没有将来的发生时间")
            rid = db.execute("""
                INSERT INTO rules(owner,text,channel,schedule,created_at,cursor_at) VALUES(?,?,?,?,?,?)
            """, (self.user_id, text.strip(), channel, schedule.model_dump_json(exclude_none=True),
                  _stamp(now), _stamp(first))).lastrowid
            result = self._view(db, self._rule(db, rid), schedule)
            return self._record(db, "create", request_id, result)

    def list_reminders(self, kind=None, order_by="next_wake_at", limit=None):
        if kind not in (None, "all", "once", "calendar", "interval", "recurring"):
            raise ValueError("未知的提醒类型")
        if order_by not in ("next_wake_at", "next_scheduled_at", "created_at"):
            raise ValueError("未知的提醒排序方式")
        if limit is not None and (type(limit) is not int or limit <= 0):
            raise ValueError("条数必须是正整数")
        with self._connection() as db:
            results = []
            for rule in self._active_rules(db):
                result = self._view(db, rule)
                if result["status"] != "active":
                    continue
                if kind in ("once", "recurring") and result["kind"] != kind:
                    continue
                if kind in ("calendar", "interval") and result["schedule"]["kind"] != kind:
                    continue
                results.append(result)
            if order_by == "created_at":
                results.sort(key=lambda r: (r["created_at"], r["id"]), reverse=True)
            else:
                # 两种时间均为统一的北京时间戳。正在投递且没有后续发生点的规则排在末尾。
                results.sort(key=lambda r: (r[order_by] is None, r[order_by], r["id"]))
            return results[:limit]

    def _active_rules(self, db, reminder_ids=None):
        # 单次投递结束后只读受影响的编号。启动和查询列表才遍历本人的有效规则。
        sql = """
            SELECT * FROM rules WHERE owner=? AND cancelled=0 AND
                (cursor_at IS NOT NULL OR EXISTS (SELECT 1 FROM occurrences WHERE rule_id=rules.id
                    AND state IN ('pending','retry','preparing','sending')))
        """
        if reminder_ids is None:
            yield from db.execute(sql, (self.user_id,))
        else:
            for rid in dict.fromkeys(reminder_ids):
                yield from db.execute(sql + " AND id=?", (self.user_id, rid))

    def wakeups(self, reminder_ids=None):
        with self._connection() as db:
            wakeups = {}
            for rule in self._active_rules(db, reminder_ids):
                if self._busy(db, rule["id"]):
                    continue
                candidate = self._next(db, rule)
                if candidate:
                    wakeups[rule["id"]] = datetime.fromisoformat(candidate.wake_at)
            return wakeups

    def _occurrence(self, db, rule, original, *, cancelling=False):
        """只允许改动真实且尚可撤回的发生点；延期后的查询仍使用原定时间定位。"""
        key = (rule["id"], _stamp(original))
        row = db.execute("SELECT * FROM occurrences WHERE rule_id=? AND original_at=?", key).fetchone()
        if row:
            if row["state"] in ("pending", "retry", "preparing") or (cancelling and row["state"] == "skipped"):
                return row
            if row["state"] == "sending":
                raise ValueError("该次提醒已进入外部发送，无法撤回或修改")
            raise ValueError("该次提醒已跳过或结束")
        if not rule["cursor_at"] or key[1] < rule["cursor_at"]:
            raise ValueError("该原定时间没有待处理的提醒")
        schedule = SCHEDULE_ADAPTER.validate_json(rule["schedule"])
        latest, _, _ = schedule.due_batch(datetime.fromisoformat(rule["cursor_at"]), original,
                                           self._remaining(schedule, rule["consumed"]))
        if latest != original:
            raise ValueError("该时间不属于这条提醒的原定计划")
        db.execute("INSERT INTO occurrences(rule_id,original_at,run_at,state) VALUES(?,?,?,'pending')",
                   (*key, key[1]))
        # 若单次安排正好接管了游标，立即推进；更远的例外等游标到达时一起消费。
        if key[1] == rule["cursor_at"]:
            self._save_cursor(db, rule["id"], schedule, original, rule["consumed"])
        return db.execute("SELECT * FROM occurrences WHERE rule_id=? AND original_at=?", key).fetchone()

    def update(self, reminder_id, changes, occurrence_at, now, request_id=None):
        with self._connection(write=True) as db:
            prior = self._replay(db, "update", request_id)
            if prior is not None:
                return prior
            rule = self._rule(db, reminder_id)
            if rule["cancelled"]:
                raise ValueError("该提醒已取消")
            allowed = {"text", "channel", "scheduled_at" if occurrence_at is not None else "schedule"}
            if not changes or set(changes) - allowed:
                raise ValueError("更新字段与选定的修改范围不匹配")
            _validate_message(changes.get("text", rule["text"]), changes.get("channel", rule["channel"]))
            text = changes["text"].strip() if "text" in changes else None
            if occurrence_at is not None:
                row = self._occurrence(db, rule, occurrence_at)
                scheduled_at = row["run_at"]
                if "scheduled_at" in changes:
                    scheduled_at = _stamp(changes["scheduled_at"])
                    if scheduled_at <= _stamp(now):
                        raise ValueError("新的投递时间必须在将来")
                # 作废旧认领和已生成正文；同一个原定时间保留之前已生效的单次覆盖。
                db.execute("""
                    UPDATE occurrences SET run_at=?, text_override=COALESCE(?,text_override),
                        channel_override=COALESCE(?,channel_override), state='pending', token=NULL,
                        body=NULL, attempt=0, retry_at=NULL, catchup=0 WHERE rule_id=? AND original_at=?
                """, (scheduled_at, text, changes.get("channel"), reminder_id, row["original_at"]))
            else:
                # 已结束的提醒保留为历史记录，新的约定应使用新编号。工具重放在入口已经返回。
                if self._view(db, rule)["status"] != "active":
                    raise ValueError("该提醒已结束，如需再次提醒请新建。")
                if "schedule" in changes:
                    schedule = changes["schedule"]
                    first = schedule.first_at(now)
                    if first is None:
                        raise ValueError("规则没有将来的发生时间")
                    # 新时间表从现在重新计数；保留可能已发送的记录，防止同一原定时间重复投递。
                    db.execute("""
                        DELETE FROM occurrences WHERE rule_id=? AND state IN ('pending','preparing','retry','skipped')
                    """, (reminder_id,))
                    db.execute("UPDATE occurrences SET retry_allowed=0 WHERE rule_id=? AND state='sending'",
                               (reminder_id,))
                    db.execute("UPDATE rules SET schedule=? WHERE id=?",
                               (schedule.model_dump_json(exclude_none=True), reminder_id))
                    self._save_cursor(db, reminder_id, schedule, first, 0)
                else:
                    db.execute("""
                        UPDATE occurrences SET state='pending', token=NULL, body=NULL, attempt=0, retry_at=NULL
                        WHERE rule_id=? AND state IN ('pending','preparing','retry')
                    """, (reminder_id,))
                    db.execute("UPDATE occurrences SET refresh_body=1 WHERE rule_id=? AND state='sending'",
                               (reminder_id,))
                db.execute("UPDATE rules SET text=COALESCE(?,text),channel=COALESCE(?,channel) WHERE id=?",
                           (text, changes.get("channel"), reminder_id))
            result = self._view(db, self._rule(db, reminder_id))
            if occurrence_at is not None:
                result["occurrence"] = {"original_at": row["original_at"], "scheduled_at": scheduled_at,
                                        "text": text or row["text_override"] or rule["text"],
                                        "channel": changes.get("channel") or row["channel_override"] or rule["channel"]}
            elif sending := self._sending(db, reminder_id):
                result["in_flight_original_at"] = sending["original_at"]
                result["detail"] = "本次提醒已进入发送，仍可能按原安排送达；后续提醒使用新设置。"
            return self._record(db, "update", request_id, result)

    def _cancel_rule(self, db, rule):
        rid = rule["id"]
        result = self._view(db, rule)
        sending = self._sending(db, rid)
        if result["status"] == "cancelled":
            result["outcome"] = "already_cancelled"
        elif result["status"] == "completed":
            result["outcome"] = "already_completed"
        else:
            db.execute("UPDATE rules SET cancelled=1 WHERE id=?", (rid,))
            db.execute("""
                UPDATE occurrences SET state='skipped', token=NULL, retry_at=NULL
                WHERE rule_id=? AND state IN ('pending','retry','preparing')
            """, (rid,))
            result = self._view(db, self._rule(db, rid))
            result["outcome"] = "cancelled_future" if sending else "cancelled"
        # 发送前仍能撤销，向平台提交后保留本次状态；工具需要明确告诉用户这次可能到达。
        if sending:
            result["in_flight_original_at"] = sending["original_at"]
            result["detail"] = "本次提醒已进入发送，无法撤回；后续提醒已取消。"
        return result

    def cancel(self, ids, occurrence_at, now, request_id=None):
        with self._connection(write=True) as db:
            prior = self._replay(db, "cancel", request_id)
            if prior is not None:
                return prior
            if not ids:
                raise ValueError("请指定需要取消的提醒编号")
            results = []
            for rid in dict.fromkeys(ids):
                rule = self._rule(db, rid)
                if occurrence_at is None:
                    result = self._cancel_rule(db, rule)
                else:
                    if rule["cancelled"]:
                        raise ValueError("该提醒已取消")
                    row = self._occurrence(db, rule, occurrence_at, cancelling=True)
                    db.execute("""
                        UPDATE occurrences SET state='skipped', token=NULL, retry_at=NULL
                        WHERE rule_id=? AND original_at=?
                    """, (rid, row["original_at"]))
                    result = self._view(db, self._rule(db, rid))
                    result["outcome"] = "already_skipped" if row["state"] == "skipped" else "skipped"
                    result["occurrence"] = {"original_at": _stamp(occurrence_at), "status": "skipped"}
                results.append(result)
            return self._record(db, "cancel", request_id, results)

    def _advance(self, db, rule, schedule, now):
        """按原计划消费所有到期次数，仅为最后一个没有单次覆盖的发生点准备投递。"""
        first_at = rule["cursor_at"]
        if not first_at or first_at > _stamp(now):
            return
        rid = rule["id"]
        first = datetime.fromisoformat(first_at)
        latest, consumed, following = schedule.due_batch(first, now, self._remaining(schedule, rule["consumed"]))
        self._save_cursor(db, rid, schedule, following, rule["consumed"] + consumed)

        normal = latest
        if db.execute("SELECT 1 FROM occurrences WHERE rule_id=? AND original_at=?",
                      (rid, _stamp(latest))).fetchone():
            # 最后一个发生点有例外时，退回到最近的普通发生点。仅在例外处分段，
            # 避免为长时间离线的高频规则逐条创建记录，也不会把取消的最后一次补发。
            normal = None
            segment = first
            exceptions = db.execute("""
                SELECT original_at FROM occurrences WHERE rule_id=? AND original_at BETWEEN ? AND ?
                ORDER BY original_at
            """, (rid, first_at, _stamp(latest)))
            for row in exceptions:
                original = datetime.fromisoformat(row["original_at"])
                if segment is None or segment > original:
                    continue
                if segment < original:
                    normal, _, _ = schedule.due_batch(segment, original - timedelta(microseconds=1), None)
                segment = schedule.next_after(original)
        if normal:
            stamp = _stamp(normal)
            db.execute("INSERT INTO occurrences(rule_id, original_at, run_at, state) VALUES(?,?,?,'pending')",
                       (rid, stamp, stamp))

    def claim_due(self, reminder_id, now, *, catchup=False):
        stamp = _stamp(now)
        with self._connection(write=True) as db:
            rule = self._rule(db, reminder_id)
            if rule["cancelled"] or self._busy(db, reminder_id):
                return None
            schedule = SCHEDULE_ADAPTER.validate_json(rule["schedule"])
            first_due = self._next(db, rule)
            if first_due is None or first_due.wake_at > stamp:
                return None
            self._advance(db, rule, schedule, now)
            row = db.execute("""
                SELECT * FROM occurrences WHERE rule_id=? AND state IN ('pending','retry')
                    AND COALESCE(retry_at,run_at)<=? ORDER BY run_at DESC, original_at DESC LIMIT 1
            """, (reminder_id, stamp)).fetchone()
            if not row:
                return None
            # 按实际投递时刻判断积压。把 08:10 的事改到 08:20 时，在线的两个
            # 08:20 应分别送达；只有启动补发或有更早的实际时刻被错过才合并同刻事项。
            coalescing = catchup or first_due.wake_at < row["run_at"]
            db.execute("""
                UPDATE occurrences SET state='superseded', retry_at=NULL, finished_at=?
                WHERE rule_id=? AND original_at<>? AND state IN ('pending','retry')
                    AND (run_at<? OR (? AND run_at=?))
            """, (stamp, reminder_id, row["original_at"], row["run_at"], coalescing, row["run_at"]))
            scheduled_at = datetime.fromisoformat(row["run_at"])
            late = bool(row["catchup"] or coalescing or now - scheduled_at >= timedelta(minutes=1))
            token = uuid4().hex
            db.execute("""
                UPDATE occurrences SET state='preparing', token=?, attempt=attempt+1, retry_at=NULL, catchup=?
                WHERE rule_id=? AND original_at=?
            """, (token, late, reminder_id, row["original_at"]))
            return Delivery(reminder_id, datetime.fromisoformat(row["original_at"]), scheduled_at,
                            row["text_override"] or rule["text"], row["channel_override"] or rule["channel"],
                            row["body"], late, row["attempt"] + 1, token)

    def _lease_key(self, delivery):
        return (delivery.reminder_id, _stamp(delivery.original_at), delivery.token, self.user_id)

    def save_body(self, delivery, body):
        with self._connection(write=True) as db:
            return db.execute("""
                UPDATE occurrences SET body=? WHERE rule_id=? AND original_at=? AND token=? AND state='preparing'
                    AND rule_id IN (SELECT id FROM rules WHERE owner=? AND cancelled=0)
            """, (body, *self._lease_key(delivery))).rowcount == 1

    def begin_send(self, delivery):
        # 此状态必须在调用外部通道前落盘；崩溃后只有 sending 可能已经送达。
        with self._connection(write=True) as db:
            return db.execute("""
                UPDATE occurrences SET state='sending'
                WHERE rule_id=? AND original_at=? AND token=? AND state='preparing'
                    AND rule_id IN (SELECT id FROM rules WHERE owner=? AND cancelled=0)
            """, self._lease_key(delivery)).rowcount == 1

    def finish(self, delivery, status, now, detail=None, actual_channel=None):
        if status not in ("sent", "failed", "unknown"):
            raise ValueError("未知的投递结果")
        with self._connection(write=True) as db:
            row = db.execute("""
                SELECT o.*, r.cancelled FROM occurrences AS o JOIN rules AS r ON r.id=o.rule_id
                WHERE o.rule_id=? AND o.original_at=? AND o.token=? AND r.owner=?
                    AND o.state IN ('preparing','sending')
            """, self._lease_key(delivery)).fetchone()
            if row is None:
                return False
            retry_at = None
            if status == "failed" and row["attempt"] < 3 and row["retry_allowed"] and not row["cancelled"]:
                status = "retry"
                retry_at = _stamp(now + timedelta(minutes=1))
            # 发送前生成失败允许在 preparing 直接结束；若已发送，整条规则编辑不能覆盖该回执。
            db.execute("""
                UPDATE occurrences SET state=?,token=NULL,retry_at=?,detail=?,actual_channel=?,finished_at=?,
                    body=CASE WHEN ?='retry' AND refresh_body=1 THEN NULL ELSE body END, refresh_body=0
                WHERE rule_id=? AND original_at=?
            """, (status, retry_at, detail, actual_channel, None if retry_at else _stamp(now),
                  status, delivery.reminder_id, row["original_at"]))
            return True

    def recover_interrupted(self, now=None):
        """主程序启动时调用一次，只恢复当前用户确实尚未跨入外部发送阶段的投递。"""
        stamp = _stamp(now if now is not None else datetime.now(BEIJING))
        with self._connection(write=True) as db:
            db.execute("""
                UPDATE occurrences SET state='unknown',token=NULL,finished_at=?,detail='发送期间程序中断'
                WHERE state='sending' AND rule_id IN (SELECT id FROM rules WHERE owner=?)
            """, (stamp, self.user_id))
            db.execute("""
                UPDATE occurrences SET state='retry',token=NULL,retry_at=?,detail='准备投递期间程序中断'
                WHERE state='preparing' AND attempt<3
                    AND rule_id IN (SELECT id FROM rules WHERE owner=? AND cancelled=0)
            """, (stamp, self.user_id))
            db.execute("""
                UPDATE occurrences SET state='failed',token=NULL,finished_at=?,detail='准备投递中断且重试已结束'
                WHERE state='preparing' AND rule_id IN (SELECT id FROM rules WHERE owner=?)
            """, (stamp, self.user_id))
