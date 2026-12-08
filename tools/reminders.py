"""用本人的提醒服务管理日程。聊天工具只保存或查询约定，到点发送由调度器负责。"""

from typing import Any, Literal

from langchain.messages import AIMessage
from langchain.tools import ToolRuntime, tool

from reminders.schedule import BeijingDateTime, Schedule

Channel = Literal["auto", "wechat", "qq"]


def _request_id(runtime: ToolRuntime[Any]) -> str:
    """重放同一条模型消息时复用操作键，新生成的工具调用可独立生效。"""
    # 有的模型在不同答复中复用 call ID。图中保存的模型消息 ID 可以区分这些答复。
    model_id = next((m.id for m in reversed(runtime.state["messages"]) if isinstance(m, AIMessage)), "")
    if not runtime.tool_call_id:
        raise RuntimeError("提醒操作缺少工具调用编号")
    return f"chat:{model_id}:{runtime.tool_call_id}"


def _run(action, *args, **kwargs):
    """让模型转述服务给出的业务错误。存储或程序故障继续由上层处理。"""
    try:
        return action(*args, **kwargs)
    except ValueError as error:
        return f"操作未完成：{error}"


@tool(parse_docstring=True)
def create_reminder(
    runtime: ToolRuntime[Any], text: str, when: Schedule, channel: Channel = "auto",
) -> dict | str:
    """为本人创建一条单次或循环提醒，每个独立时刻分别调用。

    Args:
        text: 到点时要提醒用户的事项，保留明确要求和重要细节。去掉首尾空白后须为 1 至 3900 个字符。
        when: 按北京时间填写，kind 必填。一次性提醒用 once 和未来时刻 at，按日历重复用 calendar 和钟点，
            按固定间隔重复用 interval 和间隔秒数 seconds。循环时省略 max_count 表示不限次数，省略 end_at 表示没有截止时间。
            两者都省略会一直重复，直到用户取消。两者都填写则以先达到的上限为准。
        channel: 省略时用 auto，按配置顺序尝试投递，只有确定未发出才尝试下一通道。指定 wechat 或 qq 时只走该通道。
    """
    return _run(runtime.context.reminders.create_reminder, text, when, channel=channel,
                request_id=_request_id(runtime))


@tool(parse_docstring=True)
def list_reminders(
    runtime: ToolRuntime[Any],
    kind: Literal["once", "recurring"] | None = None,
    order_by: Literal["next_wake_at", "created_at"] = "next_wake_at",
    limit: int | None = None,
) -> list[dict] | str:
    """查看本人仍有效的提醒，返回的 next_original_at 用于定位，next_scheduled_at 是用户当前约定的时间。

    Args:
        kind: once 查单次提醒，recurring 同时查日历循环和固定间隔循环。省略时返回所有类型的有效提醒。
        order_by: 默认 next_wake_at，按下一次唤醒时间从早到晚排列，含失败后的重试。created_at 按创建时间从新到旧排列。
        limit: 最多返回多少条，填正整数。“下一条提醒”用默认排序和 1，省略条数则返回全部匹配结果。
    """
    return _run(runtime.context.reminders.list_reminders, kind=kind, order_by=order_by, limit=limit)


@tool(parse_docstring=True)
def update_reminder(
    runtime: ToolRuntime[Any], reminder_id: int, text: str | None = None,
    when: Schedule | None = None, channel: Channel | None = None, occurrence_at: BeijingDateTime | None = None,
) -> dict | str:
    """修改本人明确选中的提醒。text、when、channel 至少填写一项。

    Args:
        reminder_id: 与用户所指任务唯一匹配的已存提醒编号。
        text: 新的提醒事项，去掉首尾空白后须为 1 至 3900 个字符。
        when: 整条改期时提交完整的新规则，格式同创建，循环次数重新计算。只调整一次的时间时，填写 once 和新的未来时刻 at。
            相对该次约定推迟或提前时，以 next_scheduled_at 为起点。只改事项或通道时省略 when。
        channel: 要改用的投递通道。auto 按配置顺序尝试，wechat 或 qq 只走指定通道。省略时沿用已有通道。
        occurrence_at: 省略时修改整条提醒。只改某一次时填该次原定的完整北京时间，即使已改过期也用最初的时刻。
            查询结果中的 next_original_at 可用于定位下一次。
    """
    changes = {key: value for key, value in (("text", text), ("when", when), ("channel", channel))
               if value is not None}
    return _run(runtime.context.reminders.update_reminder, reminder_id, changes, occurrence_at=occurrence_at,
                request_id=_request_id(runtime))


@tool(parse_docstring=True)
def cancel_reminders(
    runtime: ToolRuntime[Any], reminder_ids: list[int], occurrence_at: BeijingDateTime | None = None,
) -> list[dict] | str:
    """取消本人明确选中的一条或多条提醒，或只跳过某个循环时刻。

    Args:
        reminder_ids: 从提醒清单核实的编号列表。整条取消可传一个或多个编号，跳过某一次只能传一个编号。
        occurrence_at: 省略时取消所选提醒今后的全部安排。只跳过某一次时填该次原定的完整北京时间，已改期的也用最初的时刻。
    """
    return _run(runtime.context.reminders.cancel_reminders, reminder_ids, occurrence_at=occurrence_at,
                request_id=_request_id(runtime))


if __name__ == "__main__":
    import json

    from langchain_core.utils.function_calling import convert_to_openai_tool
    from rich import print as rprint

    # 仅预览模型可见的工具参数，无需创建聊天助手实例或打开资料库。
    rprint(convert_to_openai_tool(create_reminder))
