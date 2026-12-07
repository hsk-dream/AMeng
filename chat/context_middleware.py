"""在主模型调用前附加持久摘要，必要时仅缩短本次请求。"""

import logging
from collections.abc import Callable

from langchain.agents.middleware import ModelRequest, ModelResponse, wrap_model_call
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from chat.context_budget import (
    compact_json, input_token_limit, is_context_overflow, message_tokens, summary_output_limit,
    text_tokens, tool_tokens,
)
from chat.prompts import DREAM_HISTORY_HEADER
from chat.summary import confirmed_turn_ends, summarize_messages


logger = logging.getLogger("ameng.dream.context")


def _with_summary(system: SystemMessage | None, summary: str) -> SystemMessage | None:
    """将历史摘要追加到系统消息的副本，缺少系统消息时新建一条，摘要为空时直接返回原值。"""
    if not summary:
        return system
    appended = DREAM_HISTORY_HEADER + compact_json(summary)
    if system is None:
        return SystemMessage(appended)
    content = system.content
    if isinstance(content, str):
        content += appended
    else:
        content = [*content, {"type": "text", "text": appended}]
    return system.model_copy(update={"content": content})


def _notice(text: str) -> ModelResponse:
    """把上下文超限或整理失败的提示包装为用户可见的模型回复，并加上标记以供识别。"""
    # 这段话是实际要发给用户的回执；派生摘要始终只存在于本次请求的 system_message。
    return ModelResponse(result=[AIMessage(text, additional_kwargs={"dream_context_notice": True})])


def _send(request: ModelRequest, handler: Callable[[ModelRequest], ModelResponse]) -> ModelResponse | None:
    """将请求交给下一层。模型拒绝超长上下文时返回 None 供上层缩短请求，其他异常继续抛出。"""
    try:
        return handler(request)
    except Exception as exc:
        if is_context_overflow(exc):
            return None
        raise


def _temporary_prefix(dream, messages, totals, room_without_cut, target, *, use_all: bool) -> tuple[int, int]:
    """返回可临时替换成摘要的消息数和替换后可用的 token 数。仅选择已归档的完整回合。

    根据累计消息开销 totals 尽量凑足 target，use_all 为真时用最长合格前缀。
    空间不足 16 个 token 或没有合格前缀时，最多等一次归档并重查，仍不足则返回 (0, 0)。
    """
    for attempt in range(2):
        # 末批按设计暂缓上传；本地已有原文的完整回合可临时折叠，checkpoint 保留整批。
        confirmed = dream.confirmed_for_request()
        cut, room = 0, room_without_cut
        for cut in confirmed_turn_ends(messages, confirmed, None):
            room = room_without_cut + totals[cut]
            if room >= target and not use_all:
                break
        if cut and room >= 16:
            return cut, room
        if attempt == 0:
            # 只等归档阶段的有限信号，不等后台持有回合锁写回 checkpoint。
            dream.wait_for_archive()
    return 0, 0


@wrap_model_call
def guard_dream_context(request: ModelRequest, handler: Callable[[ModelRequest], ModelResponse]) -> ModelResponse:
    """每次实际主模型调用前检查最终请求；80% 只唤醒后台，超窗才考虑临时摘要。"""
    # 已提交的摘要随系统消息发送。若需临时压缩，仅覆盖本次模型请求里的历史，保留检查点原文。
    model = request.model
    messages = request.messages
    dream = getattr(request.runtime.context, "dream", None)
    previous = request.state.get("dream_summary", "")
    system = _with_summary(request.system_message, previous)
    output = request.model_settings.get("max_completion_tokens") or request.model_settings.get("max_tokens")
    limit = input_token_limit(model, output_tokens=output)
    # 动态提示词、工具定义、工具结果及本轮原图都计入同一预算；回复引导符也占少量空间。
    fixed = 3 + tool_tokens(model, request.tools)
    totals = [0]
    for msg in messages:
        totals.append(totals[-1] + message_tokens(model, msg))
    used = fixed + totals[-1] + (message_tokens(model, system) if system else 0)
    notified = used * 5 >= limit * 4
    if notified and dream is not None:
        dream.request_dream()
    rejected = False
    if used <= limit:
        response = _send(request.override(system_message=system), handler)
        if response is not None:
            return response
        rejected = True
        if not notified and dream is not None:
            dream.request_dream()

    # 摘要也需要自己的标记和内容。先检查本轮是否单独就装不下，避免空等归档或徒劳调用摘要。
    base = fixed + message_tokens(model, _with_summary(request.system_message, "x"))
    current = next((i for i in range(len(messages) - 1, -1, -1) if isinstance(messages[i], HumanMessage)), 0)
    too_long = "这轮的文字、图片或工具结果超出了模型能读下的长度，请把内容分成几次发给我。"
    if (rejected and current == 0 and not previous) or fixed + totals[-1] - totals[current] + (
        message_tokens(model, request.system_message) if request.system_message else 0
    ) > limit:
        return _notice(too_long)

    # 尽量原样保留更多近期消息。只在现有确认不足时有限等待本轮已请求的后台归档。
    target = summary_output_limit(model)
    room_without_cut = limit - base - totals[-1]
    cut = 0
    room = room_without_cut
    try:
        # 改用较小窗口时，单独重整已持久化的旧摘要可能就够了；无需等待新的确认。
        if not (previous and room >= 16 and text_tokens(model, previous) > min(room, target)):
            if dream is None:
                return _notice("聊天记录暂时放不进模型窗口，等记忆归档服务就绪后请再试一次。")
            cut, room = _temporary_prefix(dream, messages[:current + 1], totals, room_without_cut, target,
                                          use_all=rejected)
            if not cut:
                return _notice("当前聊天窗口已满，较早的完整回合还没有足够的归档确认。请稍后再试，或把本轮内容分短一些。")
        summary = summarize_messages(model, messages[:cut], previous, max_summary_tokens=min(target, room))
        system = _with_summary(request.system_message, summary)
        if fixed + totals[-1] - totals[cut] + message_tokens(model, system) > limit:
            raise ValueError("生成的摘要与近期原文合计超出窗口")
    except Exception as exc:
        # 避免把摘要请求、认证信息或聊天正文带入日志；任何失败都保留检查点中的原消息。
        logger.warning("临时历史摘要失败 | error_type=%s", type(exc).__name__)
        return _notice("这段聊天有点长，这次没能整理好早先的记录。请稍后再试一次。")
    ready = request.override(messages=messages[cut:], system_message=system)
    response = _send(ready, handler)
    return response if response is not None else _notice(too_long)
