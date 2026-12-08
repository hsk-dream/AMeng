import json
import logging
import re

from langchain.agents.middleware import AgentMiddleware, hook_config
from langchain.messages import AIMessage, HumanMessage, RemoveMessage, SystemMessage
from langgraph.runtime import Runtime
from pydantic import BaseModel, Field

from chat.context_budget import dialogue_input_budget, is_context_overflow, message_tokens
from chat.prompts import DECISION_PROMPT, conversation_participants_prompt
from chat.state import ChatState, ReplyMode

logger = logging.getLogger("ameng.policy")

class TurnDecision(BaseModel):
    """微信和本人 QQ 私聊共用的分类结果，记录对当前这条来信的判断。

    根据最近的对话和当前来信，必须选定一个 reply_mode：正常回复用 reply，
    自然收尾用 close，仅记录来信用 silent，办完用户交代的事但不发回复用 silent_task。
    """

    reply_mode: ReplyMode = Field(description="本轮来信的处理方式")


def recent_dialogue(messages, limit: int) -> list[dict[str, str]]:
    """最多取最近 limit 条含正文的双方发言，按聊天顺序返回说话人与内容，跳过工具调用和工具结果。"""
    recent = []
    # 从末尾向前筛选，跳过供 Agent 内部执行的工具调用及工具结果。
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            speaker = "用户"
        elif isinstance(message, AIMessage) and not message.tool_calls:
            speaker = "AI"
        else:
            continue

        if message.text:
            recent.append({"说话人": speaker, "内容": message.text})
        if len(recent) == limit:
            break

    recent.reverse()
    return recent


def _fit_decision_input(model, history: list[dict[str, str]], budget: int) -> HumanMessage | None:
    """把聊天记录拼成预算内的分类器输入，优先保留当前来信，按需舍弃最早的发言。

    如果只剩当前来信仍过长，尽量保留首尾。没有历史或连截短后的消息也放不下时返回 None。
    """
    def encode(entries):
        """将选中的发言序列编码为一条 JSON 格式的用户消息，供估算开销和实际分类共用。"""
        return HumanMessage(json.dumps(entries, ensure_ascii=False))

    for index in range(len(history)):
        candidate = encode(history[index:])
        if message_tokens(model, candidate) <= budget:
            return candidate
    if not history or budget <= 0:
        return None

    # 单条也超窗时只为分类器取首尾，保留末尾“不用回复”等意思；主模型仍读取原文。
    current = history[-1]
    text = current["内容"]
    low, high = 0, min(len(text) // 2, budget * 2)
    selected = None
    while low < high:
        mid = (low + high + 1) // 2
        candidate = encode([{**current, "内容": text[:mid] + "［中间部分已省略］" + text[-mid:]}])
        if message_tokens(model, candidate) <= budget:
            selected = candidate
            low = mid
        else:
            high = mid - 1
    return selected


class ReplyPolicy(AgentMiddleware):
    """决定本轮的回复方式，并清理静默任务产生的最终答复。"""

    def __init__(self, model):
        """初始化可复用的结构化分类器，让模型按约定返回回复方式。"""
        self.model = model
        self.classifier = model.with_structured_output(
            TurnDecision,
            method="function_calling",
            # 沿用模型的额外请求配置，仅为分类调用关闭思考模式。
            extra_body={
                **(model.extra_body or {}),
                "thinking": {"type": "disabled"},
            },
        )

    @hook_config(can_jump_to=["end"])
    def before_agent(self, state: ChatState, runtime: Runtime):
        """在主 Agent 运行前返回回复模式更新。Web 直接回复，微信和 QQ 根据近期聊天分类。

        纯静默时一并返回结束指令。分类输入放不下时，仅将明确要求免回的独立短句视为静默。
        """
        # Web 直接作答。微信和本人 QQ 私聊根据同一份近期对话判断是否回应。
        if runtime.context.channel == "web":
            return {"reply_mode": "reply"}

        # 结合当前来信和近期的对话判断语境，例如双方是否已经道别。
        history = recent_dialogue(state["messages"], limit=8)
        participants = conversation_participants_prompt(runtime.context.profile.saved_fields())
        system = SystemMessage(DECISION_PROMPT.format(participants=participants))
        budget = dialogue_input_budget(self.model, system, [TurnDecision])
        decision = None
        previous = None
        for entries in (history, history[-1:]):
            candidate = _fit_decision_input(self.model, entries, budget)
            if candidate is None or candidate == previous:
                break
            try:
                decision = self.classifier.invoke([system, candidate])
                break
            except Exception as exc:
                if not is_context_overflow(exc):
                    raise
                # 网关实际窗口更小，尽量再用当前来信分类一次，跳过完全相同的重试。
                previous = candidate
        if decision is None:
            # 仍无法分类时把办理/回复交给主模型预算守卫；明确且独立的静默短句仍不打扰用户。
            text = history[-1]["内容"].strip() if history else ""
            quiet = re.fullmatch(
                r"(?:\[\d{4}-\d\d-\d\d \d\d:\d\d\]\[(?:wechat|qq)\]:\s*)?"
                r"(?:这条(?:消息)?|这次)?(?:不用|不需要)(?:回(?:复)?)(?:我)?(?:了)?[。！!\s]*", text,
            )
            decision = TurnDecision(reply_mode="silent" if quiet else "reply")
        # 只记本轮决策，聊天正文不用写入日志。
        logger.info("用户来信判断 | reply_mode=%s", decision.reply_mode)
        update = decision.model_dump()

        # 来信已经进入会话。纯静默可以在这里结束，历史仍保留这条来信。
        if decision.reply_mode == "silent":
            update["jump_to"] = "end"
        return update

    def after_agent(self, state: ChatState, runtime: Runtime):
        """静默办事后返回删除末尾助手答复的状态更新，保留工具记录。无需清理时返回 None。"""
        if state["reply_mode"] == "silent_task":
            last = state["messages"][-1]
            # 只移除末尾没有工具调用的助手消息，保留办事过程和工具结果。
            if isinstance(last, AIMessage) and not last.tool_calls:
                return {"messages": [RemoveMessage(id=last.id)]}
        return None
