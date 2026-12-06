import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Literal

from langchain.agents import create_agent
from langchain.chat_models import init_chat_model
from langchain.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.store.sqlite import SqliteStore

from channels.images import ImageMessage
from chat.images import attach_chat_images
from chat.prompts import REMINDER_MESSAGE_PROMPT, build_system_prompt
from chat.reply_policy import ReplyPolicy
from chat.session import make_checkpoint_thread_id
from chat.user_profile import UserProfile
from tools.chat_tools import get_beijing_time, make_web_search
from tools.reminders import cancel_reminders, create_reminder, list_reminders, update_reminder
from tools.user_memory import update_user_profile

if TYPE_CHECKING:
    from reminders.service import ReminderService


# 标记本轮来信的来源，供回复策略和消息分段使用。
ChatChannel = Literal["web", "wechat", "qq"]


@dataclass
class AgentContext:
    """同一用户的所有通道共享资料和提醒服务，工具无法自行选择用户。"""

    channel: ChatChannel
    profile: UserProfile
    reminders: "ReminderService | None" = None


class AMeng:
    def __init__(self, checkpointer: SqliteSaver, store: SqliteStore, user_id: str,
                 *, reminders: "ReminderService | None" = None):
        """启动时加载当前用户的资料，整个服务运行期间共用这个实例。"""
        self.profile = UserProfile(user_id=user_id)
        self.profile.load_from_store(store)
        self.reminders = reminders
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

        chat_tools = [make_web_search(), get_beijing_time, update_user_profile]
        if reminders is not None:
            chat_tools.extend([create_reminder, list_reminders, update_reminder, cancel_reminders])
        self.agent = create_agent(
            model=self.model,
            tools=chat_tools,
            # 回复策略先确定本轮模式；仅在调用主模型时组装动态提示词和所需的原图。
            middleware=[ReplyPolicy(self.model), build_system_prompt, attach_chat_images],
            context_schema=AgentContext,
            checkpointer=checkpointer,
            store=store,
        )

    def get_user_profile(self) -> dict[str, str]:
        """返回当前内存资料的 JSON 字段，供 Web 查询；生日使用 YYYY-MM-DD 格式。"""
        return {"user_id": self.profile.user_id, **self.profile.saved_fields()}

    def render_reminder(self, text: str, scheduled_at: datetime, overdue: bool) -> str:
        """按发送时的称呼和偏好撰写一条正文，调用基础模型，不追加历史或执行聊天工具。"""
        profile = self.profile.saved_fields()
        payload = {
            "text": text,
            "scheduled_at": scheduled_at.astimezone(timezone(timedelta(hours=8))).isoformat(),
            "overdue": overdue,
            "profile": {key: profile[key] for key in ("preferred_name", "name", "preferences") if key in profile},
        }
        # 到点时只给文案生成设置较短的单次请求超时，异常由投递端降级为事项原文。
        reply = self.model.invoke([
            ("system", REMINDER_MESSAGE_PROMPT), ("human", json.dumps(payload, ensure_ascii=False)),
        ], timeout=15)
        content = reply.text.strip()
        if not content:
            raise RuntimeError("模型没有生成提醒正文")
        return content

    def record_outbound(self, text: str, *, channel: Literal["wechat", "qq"]) -> None:
        """在回合锁内，将平台已确认发出的正文直接追加到本人的共享历史。"""
        confirmed_at = datetime.now(timezone(timedelta(hours=8)))
        message = AIMessage(content=f"[{confirmed_at:%Y-%m-%d %H:%M}][{channel}]: {text}")
        # 以最后一个节点追加阿梦已经发出的消息，即使上一轮中断也按已结束处理。
        self.agent.update_state(
            self._chat_config, {"messages": [message]}, as_node=f"{ReplyPolicy.__name__}.after_agent"
        )

    def chat(
        self,
        query: str | ImageMessage,
        *,
        channel: ChatChannel,
    ) -> list[str]:
        """按投递顺序返回本轮的回复文本，每项对应一条消息，空列表表示静默。"""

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
            context=AgentContext(channel=channel, profile=self.profile, reminders=self.reminders),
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
