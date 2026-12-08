"""选择可以压缩的完整回合，并将先前摘要与原文合并成新的摘要。"""

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage

from chat.context_budget import (
    compact_json, input_token_limit, message_record, message_tokens, summary_output_limit, text_tokens,
)
from chat.prompts import DREAM_SUMMARY_PROMPT, conversation_participants_prompt
from chat.state import ChatState
from chat.user_profile import UserProfile


_OUTBOUND_PREFIX = re.compile(r"^\[\d{4}-\d\d-\d\d \d\d:\d\d\]\[(?:wechat|qq)\]: ")


@dataclass(frozen=True)
class DreamSummary:
    """把锁外摘要绑定到它实际读取的前缀，提交时检查有没有被改写。"""

    previous: str
    through: str
    message_ids: tuple[str, ...]
    text: str


def prepare_dream_summary(model, fixed: ChatState, live: ChatState,
                          confirmed: Mapping[str, int], last_batch: int, *, profile: UserProfile) -> DreamSummary | None:
    """在回合锁外生成待提交的摘要计划，只覆盖固定快照中早于末批且已取得归档确认的完整回合。

    如果在线摘要已推进，就接续最新摘要。没有可压缩前缀时返回 None，实际写回由调用方负责。
    """
    state = fixed
    if live.get("dream_through") != fixed.get("dream_through"):
        confirmed = {m.id: confirmed[m.id] for m in fixed.get("messages", []) if m.id in confirmed}
        state = live

    messages = state.get("messages", [])
    length = confirmed_prefix_length(messages, confirmed, last_batch)
    if not length:
        return None
    previous = state.get("dream_summary", "")
    prefix = messages[:length]
    return DreamSummary(
        previous=previous, through=state.get("dream_through", ""),
        message_ids=tuple(m.id for m in prefix), text=summarize_messages(model, prefix, previous, profile=profile),
    )


def confirmed_turn_ends(
    messages: Sequence[BaseMessage], confirmed: Mapping[str, int], last_batch: int | None,
) -> Iterator[int]:
    """依次产出已确认回合的结束位置，可直接用作消息切片的右边界。最新回合保留在原文中。

    confirmed 将已确认的消息 ID 映射到归档批次。遇到未确认消息、指定的末批及其后续批次，或不完整的
    工具调用链时停止。用户来信和已发出的主动消息都可以标记下一回合的开始。
    """
    pending = set()
    for index, message in enumerate(messages):
        starts_turn = isinstance(message, HumanMessage) or (
            isinstance(message, AIMessage) and not message.tool_calls and _OUTBOUND_PREFIX.match(message.text)
        )
        if index and starts_turn:
            if pending:
                return
            yield index
        batch = confirmed.get(message.id) if message.id else None
        if batch is None or (last_batch is not None and batch >= last_batch):
            return
        if isinstance(message, AIMessage) and message.tool_calls:
            if pending or any(not call.get("id") for call in message.tool_calls):
                return
            pending = {call["id"] for call in message.tool_calls}
        elif isinstance(message, ToolMessage):
            if message.tool_call_id not in pending:
                return
            pending.remove(message.tool_call_id)
        elif pending:
            # 遇到缺失或错位的工具结果后，不能再把后面的回合当作连续确认的前缀。
            return


def confirmed_prefix_length(
    messages: Sequence[BaseMessage], confirmed: Mapping[str, int], last_batch: int,
) -> int:
    """返回持久压缩可移除的消息数，保留完整末批、尚未确认的尾部及整个最新回合。"""
    return max(confirmed_turn_ends(messages, confirmed, last_batch), default=0)


def summarize_messages(
    model, messages: Sequence[BaseMessage], previous_summary: str = "", *, profile: UserProfile,
    max_summary_tokens: int | None = None,
) -> str:
    """按输入窗口分块调用模型，将已有摘要与后续消息滚动合并，返回最终的摘要文本。

    max_summary_tokens 可进一步收紧每块的输出上限。输入放不下或模型返回空白、截断、
    超预算的摘要时抛出异常，调用方据此保留原有历史。
    """
    output_limit = summary_output_limit(model)
    if max_summary_tokens is not None:
        output_limit = min(output_limit, max_summary_tokens)
    input_limit = min(16000, input_token_limit(model, output_tokens=output_limit))
    summary = previous_summary
    lines = []
    if text_tokens(model, summary) > output_limit:
        # 模型或窗口改小后，旧摘要本身也可能放不下。把它当作最早的素材完整分块重整。
        lines.append(compact_json({"旧摘要": summary}))
        summary = ""
    for message in messages:
        record, _ = message_record(message)
        if isinstance(message, HumanMessage) and (image_ids := message.additional_kwargs.get("image_ids")):
            # 结构化编号为摘要保留查图线索，原图由查图工具核对来信后读取。
            record["image_ids"] = image_ids
        lines.append(compact_json(record))
    source = "\n".join(lines)
    # 所有片段共用本次整理开始时的双方称呼，这部分也计入每个片段的输入预算。
    participants = conversation_participants_prompt(profile.saved_fields())
    system = SystemMessage(
        f"{DREAM_SUMMARY_PROMPT}\n{participants}\n尽量控制在 {max(1, output_limit // 2)} 个汉字以内。"
    )
    overhead = 3 + message_tokens(model, system)
    options = {"max_tokens": output_limit}
    if (getattr(model, "model_name", "") or "").startswith("deepseek-"):
        # 有界输出优先留给摘要正文，只覆盖这次整理的思考设置，主聊天沿用原配置。
        options["extra_body"] = {**(getattr(model, "extra_body", None) or {}), "thinking": {"type": "disabled"}}
    offset = 0
    while offset < len(source):
        # 按最终消息的估计 token 数二分选择片段，单条特长工具结果也不会撑破摘要模型。
        prefix = "已有摘要：" + compact_json(summary) + "\n新历史片段：\n"
        low, high = 0, min(len(source) - offset, input_limit * 4)
        while low < high:
            mid = (low + high + 1) // 2
            piece = HumanMessage(prefix + source[offset:offset + mid])
            if overhead + message_tokens(model, piece) <= input_limit:
                low = mid
            else:
                high = mid - 1
        if not low:
            raise ValueError("摘要提示词与已有摘要已占满模型输入窗口")
        request = [system, HumanMessage(prefix + source[offset:offset + low])]
        reply = model.invoke(request, **options)
        summary = reply.text.strip()
        usage = reply.usage_metadata or {}
        generated = usage.get("output_tokens")
        if generated is None:
            generated = text_tokens(model, summary)
        if (not summary or reply.response_metadata.get("finish_reason") == "length"
                or generated > output_limit):
            raise ValueError("模型未返回可在预算内完整使用的摘要")
        offset += low
    return summary
