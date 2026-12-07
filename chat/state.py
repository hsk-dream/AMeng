"""共享会话写入 LangGraph checkpoint 的状态字段。"""

from typing import Literal

from langchain.agents.middleware import AgentState


# 决定如何处理当前这条信息。
# reply 正常回复，可分多个气泡
# close 只回一个气泡，自然收尾。
# silent 只记录来信
# silent_task 继续处理用户交代的事。两者都不发送气泡。
ReplyMode = Literal["reply", "close", "silent", "silent_task"]


class ChatState(AgentState, total=False):
    """在消息历史之外，保存本轮回复模式和已经提交的 Dream 摘要。

    total=False 允许初始状态中缺少 reply_mode。每轮开始时，before_agent()
    都会写入本轮的值。Web 直接使用 reply，微信和本人 QQ 私聊使用 TurnDecision 的分类结果。
    后续步骤读取同一个值来调整提示词、清理静默任务的最终答复，以及决定发送哪些气泡。
    """

    reply_mode: ReplyMode
    # 两个字段和旧消息的移除在同一快照中提交。摘要只进入模型提示，不作为真人发言归档。
    dream_summary: str
    dream_through: str
