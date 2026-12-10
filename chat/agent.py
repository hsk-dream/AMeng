import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Literal

from langchain.agents import create_agent
from langchain.chat_models import init_chat_model
from langchain.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.store.sqlite import SqliteStore

from channels.images import ImageMessage
from chat.checkpoints import ChatCheckpoints
from chat.context_budget import InputBudget, estimate_input
from chat.context_middleware import guard_dream_context
from chat.images import attach_chat_images
from chat.prompts import (
    REMINDER_MESSAGE_PROMPT,
    build_system_prompt,
    conversation_participants_prompt,
    render_system_prompt,
    with_dream_summary,
)
from chat.reply_policy import ReplyPolicy
from chat.session import make_checkpoint_thread_id
from chat.state import ChatState
from chat.tool_logging import log_tool_output
from chat.user_profile import UserProfile
from tools.assistant_nicknames import update_assistant_nickname
from tools.chat_tools import get_beijing_time, make_web_search
from tools.reminders import cancel_reminders, create_reminder, list_reminders, update_reminder
from tools.user_memory import update_user_profile
from tools.long_term_memory import reflect_memory

if TYPE_CHECKING:
    from reminders.service import ReminderService
    from memory.archive.images import ArchivedImages
    from memory.dream.service import DreamService
    from memory.hindsight.recall import HindsightMemory


# 标记本轮来信的来源，供回复策略和消息分段使用。
ChatChannel = Literal["web", "wechat", "qq"]


@dataclass
class AgentContext:
    """按回合提供来信通道与本人的资料、提醒、历史图片和长期记忆。"""

    channel: ChatChannel
    profile: UserProfile
    reminders: "ReminderService | None" = None
    dream: "DreamService | None" = None
    archived_images: "ArchivedImages | None" = None
    long_term_memory: "HindsightMemory | None" = None


class AMeng:
    def __init__(self, checkpointer: SqliteSaver, store: SqliteStore, user_id: str,
                 *, reminders: "ReminderService | None" = None, dream: "DreamService | None" = None,
                 archived_images: "ArchivedImages | None" = None, long_term_memory: "HindsightMemory | None" = None):
        """加载当前用户的资料，创建三个聊天通道共用的 Agent，并绑定该用户的检查点。

        提醒和长期记忆服务按是否传入决定可用工具。每次对话都通过同一会话键读写历史。
        """
        self.profile = UserProfile(user_id=user_id)
        self.profile.load_from_store(store)
        self.reminders = reminders
        self.dream = dream
        self.archived_images = archived_images
        self.long_term_memory = long_term_memory
        # 三端来信和已经送出的主动消息都写入本人的同一份检查点。
        self._chat_config: RunnableConfig = {
            "configurable": {"thread_id": make_checkpoint_thread_id(user_id)}
        }

        self.model = init_chat_model(
            model=os.getenv("DEEPSEEK_MODEL", "").strip(),
            model_provider=os.getenv("MODEL_PROVIDER", "").strip(),
            api_key=os.getenv("DEEPSEEK_API_KEY", "").strip(),
            base_url=os.getenv("DEEPSEEK_API_BASE", "").strip(),
            temperature=0,
        )

        chat_tools = [make_web_search(), get_beijing_time, update_user_profile, update_assistant_nickname]
        if long_term_memory is not None:
            chat_tools.append(reflect_memory)
        if reminders is not None:
            chat_tools.extend([create_reminder, list_reminders, update_reminder, cancel_reminders])
        middleware = [ReplyPolicy(self.model), build_system_prompt, attach_chat_images, guard_dream_context,
                      log_tool_output]
        # 与聊天图共用注册来源；中间件提供的历史看图工具也会占用输入预算。
        self._model_tools = [tool for hook in middleware for tool in getattr(hook, "tools", ())] + chat_tools
        self.agent = create_agent(
            model=self.model,
            tools=chat_tools,
            # 回复策略先确定本轮模式；仅在调用主模型时组装动态提示词和所需的原图。
            middleware=middleware,
            state_schema=ChatState,
            context_schema=AgentContext,
            checkpointer=checkpointer,
            store=store,
        )
        # Dream 直接通过这个对象读取和提交快照，三个聊天通道继续共用同一份配置。
        self.checkpoints = ChatCheckpoints(self.agent, self._chat_config)

    def get_user_profile(self) -> dict[str, str | list[str]]:
        """返回用户标识和当前资料，生日为日期字符串，长期兴趣为字符串列表。"""
        return {"user_id": self.profile.user_id, **self.profile.saved_fields()}

    def context_usage(self) -> tuple[InputBudget, bool]:
        """估算下一条普通文字来信之前的共享上下文，返回预算与摘要标记；不会取原图或调用模型。"""
        snapshot = self.checkpoints.last_finished_snapshot()
        state = snapshot.values if snapshot else {}
        summary = state.get("dream_summary", "")
        prompt = render_system_prompt(self.profile, reminders_enabled=self.reminders is not None,
                                      dream_enabled=self.dream is not None)
        system = with_dream_summary(SystemMessage(prompt), summary)
        return estimate_input(self.model, state.get("messages", []), system, self._model_tools), bool(summary)

    def render_reminder(self, text: str, scheduled_at: datetime, overdue: bool) -> str:
        """用提醒事项、原定北京时间、是否逾期和当前用户偏好生成一条待发送的正文。

        直接调用基础模型。生成失败或正文为空时抛出异常，由投递端处理。
        """
        profile = self.profile.saved_fields()
        payload = {
            "text": text,
            "scheduled_at": scheduled_at.astimezone(timezone(timedelta(hours=8))).isoformat(),
            "overdue": overdue,
        }
        # 姓名和称呼已在系统消息中说明，模型从长期对话偏好中选取适用于本次提醒的约定。
        if "preferences" in profile:
            payload["preferences"] = profile["preferences"]
        # 到点时只给文案生成设置较短的单次请求超时，异常由投递端降级为事项原文。
        reply = self.model.invoke([
            ("system", REMINDER_MESSAGE_PROMPT.format(participants=conversation_participants_prompt(profile))),
            ("human", json.dumps(payload, ensure_ascii=False)),
        ], timeout=15)
        content = reply.text.strip()
        if not content:
            raise RuntimeError("模型没有生成提醒正文")
        return content

    def record_outbound(self, text: str, *, channel: Literal["wechat", "qq"]) -> None:
        """由持有回合锁的调用方在平台确认发出后调用，将正文、确认时间和通道追加到共享历史。"""
        confirmed_at = datetime.now(timezone(timedelta(hours=8)))
        message = AIMessage(content=f"[{confirmed_at:%Y-%m-%d %H:%M}][{channel}]: {text}")
        # 以最后一个节点追加助手已经发出的消息，即使上一轮中断也按已结束处理。
        self.agent.update_state(
            self._chat_config, {"messages": [message]}, as_node=f"{ReplyPolicy.__name__}.after_agent"
        )

    def chat(
        self,
        query: str | ImageMessage,
        *,
        channel: ChatChannel,
    ) -> list[str]:
        """将文字或图文来信写入本人共享会话，返回按投递顺序排列的回复文本。

        普通微信和 QQ 回复按空行分条，Web 回复和收尾回复各用一条。静默或正文为空时返回空列表。
        """

        now = datetime.now(timezone(timedelta(hours=8)))
        prefix = f"[{now:%Y-%m-%d %H:%M}][{channel}]: "
        if isinstance(query, ImageMessage):
            # 附件编号来自通道保存结果；用户在普通文字中粘贴的编号仅作为正文。
            message = HumanMessage(content=prefix + query.text, additional_kwargs={"image_ids": query.image_ids})
        else:
            message = HumanMessage(content=prefix + query)

        # 微信和 QQ 已在入口核对身份，三个通道共用本人的私聊历史和资料。
        state = self.agent.invoke(
            {"messages": [message]},
            config=self._chat_config,
            context=AgentContext(channel=channel, profile=self.profile, reminders=self.reminders,
                                 dream=self.dream, archived_images=self.archived_images,
                                 long_term_memory=self.long_term_memory),
        )

        mode = state["reply_mode"]

        # 静默轮末尾可能是用户消息或工具结果，不能将其当作答复发送。
        if mode not in ("reply", "close"):
            return []

        text = state["messages"][-1].text.strip()
        # 微信和 QQ 的普通回复按空行分气泡，单次换行留在同一条消息里。
        if channel in ("wechat", "qq") and mode == "reply":
            paragraphs = re.split(r"\r?\n[ \t]*\r?\n", text)
            return [part.strip() for part in paragraphs if part.strip()]
        return [text] if text else []
