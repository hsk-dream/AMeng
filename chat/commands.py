"""本人 Web、微信和 QQ 私聊共用的纯文本命令和回执。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from datetime import datetime
from typing import TYPE_CHECKING, Any

from chat.context_budget import DREAM_THRESHOLD_PERCENT

if TYPE_CHECKING:
    from chat.agent import AMeng
    from memory.dream.service import DreamService

type CommandHandler = Callable[[AMeng, DreamService | None], Coroutine[Any, Any, str]]


async def _help(_ameng, _dream) -> str:
    """从实际注册的命令生成帮助，同一条说明也用于新命令。"""
    lines = ["可用命令"]
    for name, (description, _) in COMMANDS.items():
        lines.append(f"{name}  {description}")
    return "\n".join(lines)


async def _dream(_ameng, dream) -> str:
    """在回合锁内提交后台任务，只等待立即可用的受理结果。"""
    if dream is None:
        return "Dream 服务未启用。"
    return {
        "offline": "Dream 服务尚未运行。",
        "empty": "暂无已结束的聊天可整理。",
        "queued": "Dream 正在进行，最新聊天已排队整理。",
        "running": "Dream 正在进行，你可以继续聊天。",
        "started": "已开始整理长期记忆，你可以继续聊天。",
    }[dream.start_manual_dream()]


async def _dream_status(_ameng, dream) -> str:
    """分开展示在线调度和数据库最近一轮进度，未结束的阶段可能还在等待恢复。"""
    if dream is None:
        return "Dream 服务未启用。"
    status = await dream.get_status()
    online = "在线任务运行中" if status.running else "在线任务空闲"
    if status.queued:
        online += "，最新聊天已排队"
    run = status.run
    if run is None:
        return f"{online}\n暂无完整 Dream 的运行记录。"
    lines = [f"最近一次 Dream · 第 {run.id} 轮", online]
    for key, label, unit in (("archive", "归档", "条消息"), ("export", "切片", "份 TXT"), ("upload", "上传", "份已确认入库")):
        stage = status.stages.get(key)
        if stage is None:
            detail = "未开始"
        else:
            if stage.error:
                detail = f"暂缓（{stage.error}）" if run.summary_status == "skipped" else f"失败（{stage.error}）"
            elif stage.finished_at:
                detail = "已完成"
            else:
                detail = "已开始，待完成"
            detail += f"，{stage.processed} {unit}"
        lines.append(f"{label}  {detail}")
    summary = {
        "none": "无需摘要" if run.finished_at else "等待存档完成",
        "pending": "等待写回" if run.finished_at else "等待存档完成",
        "applied": "摘要已更新",
        "unchanged": "没有可压缩的旧回合",
        "failed": "摘要失败，等待重试",
        "skipped": "本轮暂缓",
    }[run.summary_status]
    lines.append("摘要  " + ("正在整理摘要" if status.summarizing else summary))
    return "\n".join(lines)


async def _context(ameng, dream) -> str:
    """展示最新已结束快照的普通文字输入预算，读取在工作线程中完成。"""
    budget, has_summary = await asyncio.to_thread(ameng.context_usage)
    count = budget.message_count
    history = f"当前保留 {count} 条消息" if count else "暂无聊天记录"
    ratio = f"（{budget.used / budget.limit:.1%}）" if budget.limit else "（无可用输入额度）"
    threshold = f"Dream 自动触发阈值 {DREAM_THRESHOLD_PERCENT}%" if dream is not None else "自动 Dream 未启用"
    return (
        f"当前共享会话 · 上下文估算\n"
        f"预计已用 {budget.used:,} / {budget.limit:,} tokens{ratio}\n"
        f"预计剩余 {max(0, budget.limit - budget.used):,} tokens\n"
        f"{threshold}\n"
        f"{history}，{'已有' if has_summary else '暂无'} Dream 摘要。\n"
        "按普通文字回复估算，尚未计入下一条来信。"
    )


async def _summary(ameng, _dream) -> str:
    """读取共享会话最近已结束的快照，原样返回已写回的 Dream 摘要。"""
    snapshot = await asyncio.to_thread(ameng.checkpoints.last_finished_snapshot)
    summary = snapshot.values.get("dream_summary") if snapshot else None
    if summary and summary.strip():
        return summary
    return "当前共享会话暂无 Dream 摘要。"


async def _reminders(ameng, _dream) -> str:
    """按下一次约定的北京时间列出本人有效提醒，采用该次改期后的时间和事项。"""
    if ameng.reminders is None:
        return "提醒服务未启用。"
    reminders = await asyncio.to_thread(ameng.reminders.list_reminders, order_by="next_scheduled_at")
    if not reminders:
        return "暂无有效提醒。"

    lines = ["我的提醒（北京时间）"]
    for reminder in reminders:
        text = reminder["next_text"] or reminder["text"]
        rule = "单次" if reminder["kind"] == "once" else reminder["summary"]
        scheduled = reminder["next_scheduled_at"]
        # 最后一次提醒已被调度器认领时仍属于有效提醒，此时没有下一次约定时间。
        when = datetime.fromisoformat(scheduled).strftime("%Y-%m-%d %H:%M:%S") if scheduled else "正在投递"
        lines.extend([f"#{reminder['id']} {text}", f"  {when} · {rule}"])
    return "\n".join(lines)


async def _profile(ameng, _dream) -> str:
    """显示当前已保存的个人资料，只列出用户填写的字段。"""
    profile = await asyncio.to_thread(ameng.profile.saved_fields)
    if not profile:
        return "暂无已保存的个人资料。"
    lines = ["我的资料"]
    for field, label in (("name", "姓名"), ("preferred_name", "希望的称呼"), ("birthday", "公历生日"),
                         ("occupation", "职业或学习身份"), ("home_city", "常住城市"),
                         ("interests", "长期兴趣"), ("preferences", "回答偏好")):
        if field in profile:
            value = profile[field]
            # 聊天气泡中将兴趣排成一行，Web 接口仍提供原始列表。
            lines.append(f"{label}　{'、'.join(value) if isinstance(value, list) else value}")
    return "\n".join(lines)


COMMANDS: dict[str, tuple[str, CommandHandler]] = {
    "/help": ("列出可用命令", _help),
    "/dream": ("启动一次完整的 Dream", _dream),
    "/dream status": ("查看最近一次 Dream 的存档和摘要进度", _dream_status),
    "/context": ("估算当前共享会话的上下文用量", _context),
    "/summary": ("查看当前共享会话已保存的 Dream 摘要", _summary),
    "/reminders": ("按下一次约定时间查看本人的有效提醒", _reminders),
    "/profile": ("查看本人已保存的个人资料", _profile),
}


def find_command(text: str) -> CommandHandler | None:
    """仅完整匹配已登记的命令，忽略首尾和词间多余空白；其他文本继续聊天。"""
    if text.lstrip().startswith("/"):
        entry = COMMANDS.get(" ".join(text.split()))
        if entry is not None:
            return entry[1]
    return None
