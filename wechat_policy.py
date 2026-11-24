
import json
from typing import Literal

from langchain.agents.middleware import AgentMiddleware, AgentState, hook_config
from langchain.messages import AIMessage, HumanMessage, RemoveMessage
from langgraph.runtime import Runtime
from pydantic import BaseModel, Field
import logging

logger = logging.getLogger("ameng.wechat.policy")

# 决定如何处理当前这条微信。
# reply 正常回复，可分多个气泡
# close 只回一个气泡，自然收尾。
# silent 只记录来信
# silent_task 继续处理用户交代的事。两者都不发送气泡。
ReplyMode = Literal["reply", "close", "silent", "silent_task"]


class TurnDecision(BaseModel):
    """只判断当前这条微信应该怎样回应。"""
    reply_mode: ReplyMode = Field(description="本轮微信的处理方式")

class ChatState(AgentState, total=False):
   """保存当前来信的回复方式，供本轮 Agent 使用。"""
   reply_mode: ReplyMode


def recent_dialogue(messages, limit: int) -> list[dict[str, str]]:
    """取最近几条双方可见的发言，按实际聊天顺序返回。"""
    recent = []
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


DECISION_PROMPT = """
你负责判断阿梦如何处理微信来信。下面的对话按时间排列，最后一条是用户刚发来的消息。
只输出 reply_mode。

reply_mode 按对话含义判断：
- reply：对方在提问、求助、分享值得回应的事，或接下了阿梦刚才的提议。
- close：对方要走了或事情说完了，回一句回应或道别很自然。
- silent：对方明确说这条不用回，或双方已经收尾，这条只是礼貌附和，没有待办。
- silent_task：对方明确交代了一件要做的事，同时表示不用回复。
- 对方单独发来图片时，通常是在分享，按 reply 处理；配文明确说“不用回”时，继续按 silent 或 silent_task 的规则判断。
"""


class WeChatReplyPolicy(AgentMiddleware):
    state_schema = ChatState

    def __init__(self, model):
        # 初始化一次，后面每轮只提交最近对话。
        self.classifier = model.with_structured_output(
            TurnDecision,
            method="function_calling",
            extra_body={
                **(model.extra_body or {}),
                "thinking": {"type": "disabled"},
            },
        )

    @hook_config(can_jump_to=["end"])
    def before_agent(self, state: ChatState, runtime: Runtime):
        # 命令行是直接问答，无需花一次模型调用判断要不要回。
        if runtime.context.channel == "cli":
            return {"reply_mode": "reply"}

        history = recent_dialogue(state["messages"], limit=8)
        decision = self.classifier.invoke([
            ("system", DECISION_PROMPT),
            ("human", json.dumps(history, ensure_ascii=False)),
        ])
        # 只记本轮决策，聊天正文不用写入日志。
        logger.info("微信来信判断 | reply_mode=%s", decision.reply_mode)
        update = decision.model_dump()

        # 来信已经进入会话。纯静默可以在这里结束，历史仍保留这条来信。
        if decision.reply_mode == "silent":
            update["jump_to"] = "end"
        return update

    def after_agent(self, state: ChatState, runtime: Runtime):
        # 静默办事时保留工具调用和结果，移除没有实际发给用户的最终答复。
        if state["reply_mode"] == "silent_task":
            last = state["messages"][-1]
            if isinstance(last, AIMessage) and not last.tool_calls:
                return {"messages": [RemoveMessage(id=last.id)]}
        return None