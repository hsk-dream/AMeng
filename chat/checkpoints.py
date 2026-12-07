"""在线会话的 LangGraph 快照访问与摘要提交。"""

from datetime import datetime

from langchain.messages import HumanMessage, RemoveMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import StateSnapshot

from chat.reply_policy import ReplyPolicy
from chat.session import message_timestamp
from chat.state import ChatState
from chat.summary import DreamSummary


class ChatCheckpoints:
    """绑定同一个图和会话配置，读取与写回都作用于本人共享会话。"""

    def __init__(self, graph: CompiledStateGraph, config: RunnableConfig):
        """绑定聊天图和指定用户的会话配置，后续操作都使用这条会话的检查点。"""
        self.graph = graph
        self.config = config

    def _latest_snapshot(self) -> StateSnapshot | None:
        """返回最近实际落盘的快照，尚未保存过检查点时返回 None。快照可能仍有待执行节点。"""
        return next(self.graph.get_state_history(self.config, limit=1), None)

    def last_finished_snapshot(self) -> StateSnapshot | None:
        """读取最近已结束的快照；沿父链跳过中断的工具回合，缺失的父快照视为空。"""
        state = self._latest_snapshot()
        # 重启时只有最新回合中断才需回退。沿父快照找边界，避免枚举整库历史。
        while state is not None and state.next:
            state = self.graph.get_state(state.parent_config) if state.parent_config else None
        # 父快照可能已清理。LangGraph 对缺失 ID 返回无创建时间的空视图。
        return state if state is not None and state.created_at is not None else None

    def last_finished_checkpoint(self) -> tuple[str | None, datetime | None]:
        """启动时恢复最近已结束的快照 ID 和其中最后可解析的来信时间。"""
        state = self.last_finished_snapshot()
        if state is None:
            return None, None
        head = state.config["configurable"].get("checkpoint_id")
        for message in reversed(state.values.get("messages", [])):
            if isinstance(message, HumanMessage):
                stamp = message_timestamp(message.text)
                if stamp:
                    return head, stamp
        return head, None

    def latest_id_if_finished(self) -> str | None:
        """若最新快照已结束，返回其检查点 ID。会话不存在或仍有待执行节点时返回 None。"""
        state = self._latest_snapshot()
        return state.config["configurable"].get("checkpoint_id") if state and not state.next else None

    def summary_states(self, checkpoint_id: str) -> tuple[ChatState, ChatState]:
        """依次返回指定检查点和当前会话的状态，供 Dream 限定消息范围并接续最新摘要。"""
        fixed = {"configurable": {**self.config["configurable"], "checkpoint_id": checkpoint_id}}
        return self.graph.get_state(fixed).values, self.graph.get_state(self.config).values

    def apply_dream_summary(self, plan: DreamSummary) -> bool:
        """调用方持有回合锁时提交摘要并移除它覆盖的原文，成功或此前已提交均返回 True。

        最新快照尚未就绪，或待移除的消息、旧摘要及其进度与计划不符时，返回 False。
        """
        state = self._latest_snapshot()
        if state is None or state.next:
            return False
        messages = state.values.get("messages", [])
        # 摘要已提交但 Dream 进度尚未落盘便重启时，恢复任务可直接确认上次提交。
        if state.values.get("dream_through") == plan.message_ids[-1]:
            return True
        ids = tuple(m.id for m in messages[:len(plan.message_ids)])
        if (ids != plan.message_ids
                or state.values.get("dream_summary", "") != plan.previous
                or state.values.get("dream_through", "") != plan.through):
            return False
        self.graph.update_state(self.config, {
            "dream_summary": plan.text, "dream_through": ids[-1],
            "messages": [RemoveMessage(id=mid) for mid in ids],
        }, as_node=f"{ReplyPolicy.__name__}.after_agent")
        return True
