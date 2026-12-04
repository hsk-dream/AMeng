import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.store.sqlite import SqliteStore
from pydantic import BaseModel, Field

from app_log import configure_logging, log_error
from chat.agent import AMeng
from chat.runtime import ChatRuntime, ChatStopping
from chat.user_profile import UserProfile


async def run_wechat_channel(runtime: ChatRuntime) -> None:
    """微信单独退出时记录错误，Web 服务继续接收请求。"""
    try:
        # 在后台任务中加载微信 SDK，登录或适配器初始化失败只影响微信。
        from channels.wechat import run_wechat

        await run_wechat(runtime)
    except Exception as exc:
        log_error(configure_logging("wechat"), "微信入口异常退出", exc)


async def run_qq_channel(runtime: ChatRuntime) -> None:
    """凭证齐全时启动 QQ 监听，并把允许私聊的本人标识交给通道。"""
    app_id = os.getenv("QQ_BOT_APP_ID", "").strip()
    secret = os.getenv("QQ_BOT_APP_SECRET", "").strip()
    if not app_id or not secret:
        if app_id or secret:
            configure_logging("qq").warning("QQ 凭证未填全，请检查 QQ_BOT_APP_ID 和 QQ_BOT_APP_SECRET")
        return
    owner_openid = os.getenv("QQ_OWNER_OPENID", "").strip()
    if not owner_openid:
        # 空标识不会匹配私聊发件人，网关仍然可以显示收信提醒。
        configure_logging("qq").warning("未设置 QQ_OWNER_OPENID，收到私聊或群内 @ 时仅显示提醒")
    try:
        from channels.qq import run_qq

        await run_qq(runtime, app_id, secret, owner_openid)
    except Exception as exc:
        log_error(configure_logging("qq"), "QQ 入口异常退出", exc)


@asynccontextmanager
async def lifespan(app: FastAPI):
    load_dotenv(override=True)
    configure_logging("policy")

    db_dir = Path(os.getenv("AMENG_PROJECT_ROOT")) / os.getenv("AMENG_DB_DIR")
    db_dir.mkdir(parents=True, exist_ok=True)
    checkpoint_path = db_dir / os.getenv("AMENG_CHECKPOINT_DB_NAME")
    memory_path = db_dir / os.getenv("AMENG_MEMORY_DB_NAME")

    # Web、微信和已绑定的本人 QQ 私聊共用一个阿梦实例及同一份聊天历史。
    with (
        SqliteSaver.from_conn_string(str(checkpoint_path)) as checkpointer,
        SqliteStore.from_conn_string(str(memory_path)) as store,
    ):
        store.setup()
        ameng = AMeng(checkpointer=checkpointer, store=store, user_id=os.getenv("USER"))
        runtime = ChatRuntime(ameng)
        app.state.runtime = runtime
        # 两个即时通信通道独立连接，HTTP 接口可以立即接收请求。
        channels = (
            asyncio.create_task(run_wechat_channel(runtime), name="wechat"),
            asyncio.create_task(run_qq_channel(runtime), name="qq"),
        )
        try:
            yield
        finally:
            # 先等在途回复发完，再关闭监听和存储，避免投递过程中取消任务。
            await runtime.close()
            for task in channels:
                task.cancel()
            await asyncio.wait(channels)
            for task in channels:
                if not task.cancelled():
                    task.result()


app = FastAPI(title="AMeng API", lifespan=lifespan)


class ChatRequest(BaseModel):
    """从 JSON 正文接收聊天消息，避免正文进入请求 URL。"""

    # 至少包含一个非空白字符，同时保留有效正文的换行和缩进。
    message: str = Field(pattern=r"\S")


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/chat")
async def chat(body: ChatRequest, request: Request) -> dict[str, list[str]]:
    runtime: ChatRuntime = request.app.state.runtime
    try:
        async with runtime.turn():
            parts = await runtime.reply(body.message, channel="web")
    except ChatStopping as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"parts": parts}


@app.get("/api/profile", response_model=UserProfile, response_model_exclude_none=True)
def get_profile(request: Request) -> dict[str, str]:
    """读取阿梦当前的内存资料，响应中省略尚未填写的字段。"""
    runtime: ChatRuntime = request.app.state.runtime
    return runtime.ameng.get_user_profile()
