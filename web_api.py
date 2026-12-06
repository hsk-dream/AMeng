import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.store.sqlite import SqliteStore
from pydantic import BaseModel, ConfigDict, Field

from app_log import configure_logging
from channels.lifecycle import open_channels
from channels.outbound import OutboundChannel, OutboundText, SendResult
from chat.agent import AMeng
from chat.runtime import ChatRuntime, ChatStopping
from chat.user_profile import UserProfile
from reminders import ReminderService


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    load_dotenv(override=True)
    configure_logging("policy")

    db_dir = Path(os.getenv("AMENG_PROJECT_ROOT")) / os.getenv("AMENG_DB_DIR")
    db_dir.mkdir(parents=True, exist_ok=True)
    checkpoint_path = db_dir / os.getenv("AMENG_CHECKPOINT_DB_NAME")
    memory_path = db_dir / os.getenv("AMENG_MEMORY_DB_NAME")
    reminders_path = db_dir / os.environ["AMENG_REMINDER_DB_NAME"]
    user_id = os.environ["USER"]

    # Web、微信和已绑定的本人 QQ 私聊共用一个阿梦实例及同一份聊天历史。
    with (
        SqliteSaver.from_conn_string(str(checkpoint_path)) as checkpointer,
        SqliteStore.from_conn_string(str(memory_path)) as store,
    ):
        store.setup()
        reminders = ReminderService(reminders_path, user_id)
        ameng = AMeng(checkpointer=checkpointer, store=store, user_id=user_id, reminders=reminders)
        runtime = ChatRuntime(ameng)
        app.state.runtime = runtime
        app.state.reminders = reminders
        # 先开放主动发送通道，退出时先等提醒的回执，再撤下通道。
        async with open_channels(runtime), reminders.running(runtime):
            yield


app = FastAPI(title="AMeng API", lifespan=lifespan)


class ChatRequest(BaseModel):
    """从 JSON 正文接收聊天消息，避免正文进入请求 URL。"""

    # 至少包含一个非空白字符，同时保留有效正文的换行和缩进。
    message: str = Field(pattern=r"\S")


class NotifyRequest(BaseModel):
    """服务端绑定收件人，调用方只指定正文和发送通道。"""

    # 拼错 channel 会误用自动通道，投递前应明确拒绝含未知字段的请求。
    model_config = ConfigDict(extra="forbid")

    text: OutboundText
    channel: OutboundChannel = "auto"


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/chat")
async def chat(body: ChatRequest, request: Request) -> dict[str, list[str]]:
    runtime: ChatRuntime = request.app.state.runtime
    try:
        async with runtime.turn() as reply:
            parts = await reply(body.message, channel="web")
    except ChatStopping as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"parts": parts}


@app.get("/api/profile", response_model=UserProfile, response_model_exclude_none=True)
def get_profile(request: Request) -> dict[str, str]:
    """读取阿梦当前的内存资料，响应中省略尚未填写的字段。"""
    runtime: ChatRuntime = request.app.state.runtime
    return runtime.ameng.get_user_profile()


@app.post("/api/notify")
async def notify(body: NotifyRequest, request: Request) -> SendResult:
    """手动给本人发一条消息，返回平台是否接受以及共享历史写入结果。"""
    try:
        runtime: ChatRuntime = request.app.state.runtime
        return await runtime.send_to_owner(body.text, channel=body.channel)
    except ChatStopping as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
