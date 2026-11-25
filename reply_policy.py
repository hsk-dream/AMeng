
import json
from typing import Literal

from langchain.agents.middleware import AgentMiddleware, AgentState, hook_config
from langchain.messages import AIMessage, HumanMessage, RemoveMessage
from langgraph.runtime import Runtime
from pydantic import BaseModel, Field
import logging

logger = logging.getLogger("ameng.policy")

# 决定如何处理当前这条信息。
# reply 正常回复，可分多个气泡
# close 只回一个气泡，自然收尾。
# silent 只记录来信
# silent_task 继续处理用户交代的事。两者都不发送气泡。
ReplyMode = Literal["reply", "close", "silent", "silent_task"]


class TurnDecision(BaseModel):
    """判断当前用户来信应该怎样回应。"""

    reply_mode: ReplyMode = Field(description="本轮来信的处理方式")

class ChatState(AgentState, total=False):
   """保存当前来信的回复方式，供本轮 Agent 使用。"""

   reply_mode: ReplyMode


def recent_dialogue(messages, limit: int) -> list[dict[str, str]]:
    """提取最近几条含正文的双方发言，并按实际聊天顺序返回。"""
    recent = []
    # 从末尾向前筛选，跳过供 Agent 内部执行的工具调用及工具结果。
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            speaker = "用户"
        elif isinstance(message, AIMessage) and not message.tool_calls:
            speaker = "阿梦"
        else:
            continue

        if message.text:
            recent.append({"说话人": speaker, "内容": message.text})
        if len(recent) == limit:
            break

    recent.reverse()
    return recent


# DECISION_PROMPT = """
# 你负责判断阿梦如何处理微信来信。下面的对话按时间排列，最后一条是用户刚发来的消息。
# 只输出 reply_mode。

# reply_mode 按对话含义判断：
# - reply：对方在提问、求助、分享值得回应的事，或接下了阿梦刚才的提议。
# - close：对方要走了或事情说完了，回一句回应或道别很自然。
# - silent：对方明确说这条不用回，或双方已经收尾，这条只是礼貌附和，没有待办。
# - silent_task：对方明确交代了一件要做的事，同时表示不用回复。
# - 对方单独发来图片时，通常是在分享，按 reply 处理；配文明确说“不用回”时，继续按 silent 或 silent_task 的规则判断。
# """
DECISION_PROMPT = """
你负责判断阿梦如何处理用户来信。
下面的对话按时间排列，最后一条是用户刚发来的消息。
消息开头的时间以及 [cli]、[wechat]、[qq] 等标记由程序添加，表示时间和来源。
不同通道来源属于同一位用户，请结合整段对话判断。
只输出 reply_mode。

reply_mode 按对话含义判断：
- reply：对方在提问、求助、分享值得回应的事，或接下了阿梦刚才的提议。
- close：对方要走了或事情说完了，回一句回应或道别很自然。
- silent：对方明确说这条不用回，或双方已经收尾，这条只是礼貌附和，没有待办。
- silent_task：对方明确交代了一件要做的事，同时表示不用回复。
- 对方单独发来图片时，通常是在分享，按 reply 处理；配文明确说“不用回”时，继续按静默规则判断。
"""

class ReplyPolicy(AgentMiddleware):
    """决定本轮的回复方式，并清理静默任务产生的最终答复。"""

    state_schema = ChatState

    def __init__(self, model):
        """初始化可复用的结构化分类器，让模型按约定返回回复方式。"""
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
        """在正式回答前判定本轮的回复方式，纯静默时提前结束。"""
        # 直答策略由入口选择，省去一次分类模型调用。
        if runtime.context.reply_policy == "direct":
            return {"reply_mode": "reply"}

        # 结合当前来信和近期的对话判断语境，例如双方是否已经道别。
        history = recent_dialogue(state["messages"], limit=8)
        decision = self.classifier.invoke([
            ("system", DECISION_PROMPT),
            ("human", json.dumps(history, ensure_ascii=False)),
        ])
        # 只记本轮决策，聊天正文不用写入日志。
        logger.info("用户来信判断 | reply_mode=%s", decision.reply_mode)
        update = decision.model_dump()

        # 来信已经进入会话。纯静默可以在这里结束，历史仍保留这条来信。
        if decision.reply_mode == "silent":
            update["jump_to"] = "end"
        return update

    def after_agent(self, state: ChatState, runtime: Runtime):
        """移除静默任务轮未发送给用户的最终答复。"""
        if state["reply_mode"] == "silent_task":
            last = state["messages"][-1]
            # 只移除末尾没有工具调用的助手消息，保留办事过程和工具结果。
            if isinstance(last, AIMessage) and not last.tool_calls:
                return {"messages": [RemoveMessage(id=last.id)]}
        return None
