"""提醒的北京时间规则。持久化计划参数，下一次触发始终从原定时刻推算。"""

from abc import ABC, abstractmethod
from calendar import monthrange
from datetime import date, datetime, time, timedelta
from functools import cached_property
from typing import Annotated, Literal, Self
from zoneinfo import ZoneInfo

from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from pydantic import (
    AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field,
    TypeAdapter, field_validator, model_validator,
)


BEIJING = ZoneInfo("Asia/Shanghai")
_TICK = timedelta(microseconds=1)


def _local(value: datetime) -> datetime:
    """无偏移输入约定为北京时间；有偏移输入保留原来的绝对时刻。"""
    return value.replace(tzinfo=BEIJING) if value.tzinfo is None else value.astimezone(BEIJING)


def _require_date_and_time(value: object) -> str | datetime:
    # 避免将缺失钟点的日期当作午夜或把纯数字当作 Unix 时间戳；实际日期由 Pydantic 校验。
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and len(value) > 10 and value[10] in ("T", " "):
        return value
    raise ValueError("请填写完整公历日期和钟点，例如 2027-01-02T09:00:00+08:00")


# 规则的起止时间和单次改期的原定时间共用相同的输入约定。
BeijingDateTime = Annotated[datetime, BeforeValidator(_require_date_and_time), AfterValidator(_local)]


class BaseSchedule(BaseModel, ABC):
    """所有提醒规则共用的校验配置和时间计算接口。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # 具体规则用 Literal 限定取值，聊天工具和数据库都按此字段识别规则类型。
    kind: str

    def for_creation(self, now: datetime) -> Self:
        """新建或整体改期时确认还有可触发的时刻；从数据库恢复时跳过此步骤。"""
        if self.first_at(now) is None:
            raise ValueError("没有未来的提醒时刻，请检查日期和截止时间")
        return self

    def first_at(self, now: datetime) -> datetime | None:
        """默认从创建时刻之后寻找首响。循环规则可以显式指定此刻首响。"""
        return self.next_after(now)

    @abstractmethod
    def next_after(self, after: datetime) -> datetime | None:
        """返回严格晚于 after 的下一个原定时刻；规则结束时返回 None。"""

    @abstractmethod
    def due_batch(self, first: datetime, now: datetime, remaining: int | None) -> tuple[datetime, int, datetime | None]:
        """返回最新到期时刻、消费次数和下一原定时刻，供存储层合并逾期提醒。"""

    @property
    @abstractmethod
    def summary(self) -> str:
        """用北京时间描述计划，供聊天工具回显。"""


class OnceSchedule(BaseSchedule):
    """在一个确定的北京时间提醒一次。"""

    kind: Literal["once"]
    at: BeijingDateTime = Field(description="未来的完整公历日期和钟点，如 2027-01-02T09:00:00+08:00。省略时区时按北京时间。")

    def next_after(self, after: datetime) -> datetime | None:
        return self.at if self.at > _local(after) else None

    def due_batch(self, first: datetime, now: datetime, remaining: int | None) -> tuple[datetime, int, datetime | None]:
        first = _local(first)
        if first > _local(now) or (remaining is not None and remaining <= 0):
            raise ValueError("没有可消费的到期提醒")
        return first, 1, None

    @property
    def summary(self) -> str:
        return self.at.strftime("%Y-%m-%d %H:%M:%S")


def _fixed_step_due(first: datetime, limit: datetime, step: timedelta, remaining: int | None) -> tuple[datetime, int]:
    """每小时定点和固定间隔都可按步长直接计算，避免逐次遍历长期积压的提醒。"""
    count = (limit - first) // step + 1
    if remaining is not None:
        count = min(count, remaining)
    return first + (count - 1) * step, count


class _RecurringSchedule(BaseSchedule):
    """日历和间隔规则共享起止时间、总次数以及逾期推进的边界。"""

    start_at: BeijingDateTime | None = Field(
        None, description="从此日期和钟点起安排提醒，含起点。新建或整体改期时，起点须为当前或未来时刻。")
    end_at: BeijingDateTime | None = Field(
        None, description="最后允许的原定时刻，含截止点。省略表示没有截止时间。")
    max_count: Annotated[int, Field(strict=True, gt=0)] | None = Field(
        None, description="计划触发的总次数，填正整数。跳过和停机期间错过的次数也计入。省略表示不限次数。")

    @model_validator(mode="after")
    def check_bounds(self) -> Self:
        if self.start_at and self.end_at and self.start_at > self.end_at:
            raise ValueError("截止时间早于开始时间")
        return self

    def for_creation(self, now: datetime) -> Self:
        if self.start_at and self.start_at < _local(now):
            raise ValueError("开始时间已过，请指定未来的起点")
        return super().for_creation(now)

    def first_at(self, now: datetime) -> datetime | None:
        now = _local(now)
        # 显式起点允许恰好等于 now；只有查首响才包含该时刻，之后一律严格向前推进。
        return self.next_after(now - _TICK if self.start_at == now else now)

    def due_batch(self, first: datetime, now: datetime, remaining: int | None) -> tuple[datetime, int, datetime | None]:
        first, limit = _local(first), _local(now)
        if self.end_at is not None:
            limit = min(limit, self.end_at)
        if first > limit or (remaining is not None and remaining <= 0):
            raise ValueError("没有可消费的到期提醒")
        latest, count = self._due_through(first, limit, remaining)
        return latest, count, None if count == remaining else self.next_after(latest)

    @abstractmethod
    def _due_through(self, first: datetime, limit: datetime, remaining: int | None) -> tuple[datetime, int]:
        """计算闭区间内最后一个可消费的原定时刻和次数。"""

    def _with_limits(self, text: str) -> str:
        """为两种循环计划的说明附上用户指定的有效期和次数。"""
        if self.start_at:
            text += f"，从{self.start_at:%Y-%m-%d %H:%M:%S}起"
        if self.end_at:
            text += f"，截至{self.end_at:%Y-%m-%d %H:%M:%S}"
        if self.max_count is not None:
            text += f"，共{self.max_count}次"
        return text


class CalendarSchedule(_RecurringSchedule):
    """按北京时间的日历和钟点重复，如每小时、每周或每月提醒。"""

    kind: Literal["calendar"]
    month: Annotated[int, Field(strict=True, ge=1, le=12)] | None = Field(None, description="每年提醒的公历月份，须同时填写 day 和 hour。")
    day: Annotated[int, Field(strict=True, ge=1, le=31)] | None = Field(None, description="公历几号。省略 month 时按月重复，遇到没有该日期的月份就跳过。")
    weekdays: tuple[Annotated[int, Field(strict=True, ge=1, le=7)], ...] | None = Field(
        None, description="允许提醒的星期，至少选一天。周一为 1，周日为 7，例如 [1, 3, 5]。与 day 同填时须同时满足。")
    hour: Annotated[int, Field(strict=True, ge=0, le=23)] | None = Field(
        None, description="北京时间 24 小时制钟点。按天、星期或日期提醒时必填。每小时定点提醒时省略 hour，填写 minute。")
    minute: Annotated[int, Field(strict=True, ge=0, le=59)] | None = Field(
        None, description="一小时内的第几分钟。已填 hour 时省略按 0 分执行。每小时整点填 minute=0。")
    second: Annotated[int, Field(strict=True, ge=0, le=59)] | None = Field(None, description="一分钟内的第几秒，省略按 0 秒执行。")

    @model_validator(mode="after")
    def check_calendar(self) -> Self:
        if self.hour is None and (self.minute is None or self.month or self.day or self.weekdays):
            raise ValueError("请指定日历提醒的具体钟点；每小时提醒可只指定 minute")
        # 允许每年 2 月 29 日这类日期；实际触发时由日历跳过没有该日期的年份和月份。
        if self.month and (self.day is None or self.day > monthrange(2000, self.month)[1]):
            raise ValueError("请指定该月存在的日期")
        if self.weekdays == ():
            raise ValueError("至少选择一个星期几")
        return self

    @cached_property
    def _trigger(self) -> CronTrigger:
        # 规则中周一为 1，CronTrigger 中周一为 0；每小时定点使用通配 hour。
        days = ",".join(str(day - 1) for day in self.weekdays) if self.weekdays else None
        return CronTrigger(month=self.month, day=self.day, day_of_week=days,
                           hour=self.hour if self.hour is not None else "*",
                           minute=self.minute or 0, second=self.second or 0,
                           start_date=self.start_at, end_date=self.end_at, timezone=BEIJING)

    def next_after(self, after: datetime) -> datetime | None:
        after = _local(after)
        if self.end_at and after >= self.end_at:
            return None
        return self._trigger.get_next_fire_time(None, after + _TICK)

    def _due_through(self, first: datetime, limit: datetime, remaining: int | None) -> tuple[datetime, int]:
        if self.hour is None:
            return _fixed_step_due(first, limit, timedelta(hours=1), remaining)
        # 按真实日历逐次推进，遇到短月、非闰年或未选中的星期会自然跳过。
        latest, count = first, 1
        while remaining is None or count < remaining:
            candidate = self.next_after(latest)
            if candidate is None or candidate > limit:
                break
            latest, count = candidate, count + 1
        return latest, count

    @property
    def summary(self) -> str:
        if self.month:
            period = f"每年{self.month}月{self.day}日"
        elif self.day:
            period = f"每月{self.day}日"
        else:
            period = "每日" if self.hour is not None else "每小时"
        if self.weekdays:
            days = "、".join("周" + "一二三四五六日"[day - 1] for day in sorted(set(self.weekdays)))
            period = f"{period}（{days}）" if self.day else f"每{days}"
        if self.hour is None:
            clock = f"{self.minute or 0:02}分{self.second or 0:02}秒"
        else:
            clock = f"{self.hour:02}:{self.minute or 0:02}:{self.second or 0:02}"
        return self._with_limits(f"{period} {clock}")


class IntervalSchedule(_RecurringSchedule):
    """按固定秒数重复，可限定每天允许提醒的时间窗口。"""

    kind: Literal["interval"]
    seconds: int = Field(
        strict=True, gt=0, description="相邻提醒的间隔秒数，半小时填 1800。无每日窗口时，指定 start_at 就在该时刻首响，省略则经过一个完整间隔首响。")
    window_start: time | None = Field(
        None, description="每日窗口开始的北京时间，格式 HH:MM 或 HH:MM:SS，须与 window_end 成对填写。每天从此钟点重新按间隔排期。")
    window_end: time | None = Field(
        None, description="同一天的窗口结束钟点，格式同 window_start，须晚于或等于开始钟点。按间隔恰好排到此时也会提醒。")

    @field_validator("window_start", "window_end", mode="before")
    @classmethod
    def require_window_clock(cls, value):
        # 窗口表示每天的当地钟点；拒绝把数值自动换算成当天经过的秒数。
        if value is not None and not isinstance(value, (str, time)):
            raise ValueError("窗口时刻请填写 HH:MM 或 HH:MM:SS")
        return value

    @model_validator(mode="after")
    def check_window(self) -> Self:
        if self.window_start is None and self.window_end is None:
            return self
        if self.window_start is None or self.window_end is None:
            raise ValueError("请同时指定每日窗口的起止时间")
        if any(t.tzinfo or t.microsecond for t in (self.window_start, self.window_end)):
            raise ValueError("窗口时刻请使用北京时间，精确到秒")
        if self.window_start > self.window_end:
            raise ValueError("每日窗口的结束时间应晚于或等于开始时间")
        return self

    def for_creation(self, now: datetime) -> Self:
        if self.start_at is not None or self.window_start is not None:
            return super().for_creation(now)
        # 无起点且无窗口时，经过一个完整间隔才首响。将首响作为锚点入库，重启后继续沿用。
        try:
            first = _local(now) + timedelta(seconds=self.seconds)
        except OverflowError as exc:
            raise ValueError("间隔超出可设置的日期范围") from exc
        # 重新校验补上的起点，拒绝第一次触发前就已截止的规则。
        return type(self).model_validate({**self.model_dump(), "start_at": first})

    @cached_property
    def _trigger(self) -> IntervalTrigger:
        if self.start_at is None:
            raise ValueError("间隔规则需先按创建时间确定起点")
        return IntervalTrigger(seconds=self.seconds, start_date=self.start_at,
                               end_date=self.end_at, timezone=BEIJING)

    def _window_base(self, day: date) -> datetime:
        return datetime.combine(day, self.window_start, BEIJING)

    @cached_property
    def _slots_per_day(self) -> int:
        # 同一天的窗口一直锚定在开窗时刻，即使间隔不能整除窗口长度，次日仍从开窗起算。
        day = date(2000, 1, 1)
        span = datetime.combine(day, self.window_end, BEIJING) - self._window_base(day)
        return int(span.total_seconds()) // self.seconds + 1

    def _window_index(self, when: datetime) -> int:
        """给每个窗口内的响铃连续编号，返回不晚于 when 的最后一个编号。"""
        offset = when - self._window_base(when.date())
        slot = min(offset // timedelta(seconds=self.seconds), self._slots_per_day - 1)
        return when.toordinal() * self._slots_per_day + max(-1, slot)

    def _window_time(self, index: int) -> datetime:
        day, slot = divmod(index, self._slots_per_day)
        return self._window_base(date.fromordinal(day)) + timedelta(seconds=slot * self.seconds)

    def next_after(self, after: datetime) -> datetime | None:
        after = _local(after)
        if self.end_at and after >= self.end_at:
            return None
        if self.window_start is None:
            return self._trigger.get_next_fire_time(None, after + _TICK)
        if self.start_at is not None and after < self.start_at:
            after = self.start_at - _TICK
        candidate = self._window_time(self._window_index(after) + 1)
        return candidate if self.end_at is None or candidate <= self.end_at else None

    def _due_through(self, first: datetime, limit: datetime, remaining: int | None) -> tuple[datetime, int]:
        if self.window_start is None:
            return _fixed_step_due(first, limit, timedelta(seconds=self.seconds), remaining)
        # 窗口内的响铃编号跨天连续，可以直接扣除关窗期间的时间。
        first_index = self._window_index(first)
        count = self._window_index(limit) - first_index + 1
        if remaining is not None:
            count = min(count, remaining)
        return self._window_time(first_index + count - 1), count

    @property
    def summary(self) -> str:
        for unit, label in ((604800, "周"), (86400, "天"), (3600, "小时"), (60, "分钟"), (1, "秒")):
            if self.seconds % unit == 0:
                text = f"每隔{self.seconds // unit}{label}"
                break
        if self.window_start is not None:
            text = f"每日{self.window_start}至{self.window_end}，{text}"
        return self._with_limits(text)


def _omit_discriminator_from_schema(schema: dict) -> None:
    # LangChain 会将分支内联并移除 $defs。模型依据各分支必填的 kind 选型，
    # 因此导出时省去指向 $defs 的映射；Python 校验仍直接按 kind 分派。
    schema.pop("discriminator", None)


type Schedule = Annotated[
    OnceSchedule | CalendarSchedule | IntervalSchedule,
    Field(discriminator="kind", json_schema_extra=_omit_discriminator_from_schema),
]
SCHEDULE_ADAPTER = TypeAdapter(Schedule)
