import asyncio
import os
from contextlib import AsyncExitStack, asynccontextmanager
from functools import partial
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.store.sqlite import SqliteStore
from pydantic import BaseModel, ConfigDict, Field

from app_log import configure_logging, log_error
from channels.outbound import OutboundChannel, OutboundText, SendResult
from chat.agent import AMeng
from chat.runtime import ChatRuntime, ChatStopping, finish_in_flight
from chat.user_profile import UserProfile


async def run_wechat_channel(runtime: ChatRuntime) -> None:
    """微信单独退出时记录错误，Web 服务继续接收请求。"""
    try:
        # 在后台任务中加载微信 SDK，登录或适配器初始化失败只影响微信。
        from channels.wechat import run_wechat

        await run_wechat(runtime)
    except Exception as exc:
        log_error(configure_logging("wechat"), "微信入口异常退出", exc)


async def start_qq_channel(runtime: ChatRuntime, resources: AsyncExitStack) -> asyncio.Task[None] | None:
    """将 QQ 发送资源绑定到服务，并单独启动网关收信任务。"""
    app_id = os.getenv("QQ_BOT_APP_ID", "").strip()
    secret = os.getenv("QQ_BOT_APP_SECRET", "").strip()
    if not app_id or not secret:
        runtime.set_channel_unavailable("qq", "QQ 机器人凭证未配置完整。")
        if app_id or secret:
            configure_logging("qq").warning("QQ 凭证未填全，请检查 QQ_BOT_APP_ID 和 QQ_BOT_APP_SECRET")
        return
    owner_openid = os.getenv("QQ_OWNER_OPENID", "").strip()
    if not owner_openid:
        # 空标识不会匹配私聊发件人，网关仍然可以显示收信提醒。
        configure_logging("qq").warning("未设置 QQ_OWNER_OPENID，收到私聊或群内 @ 时仅显示提醒")
        runtime.set_channel_unavailable("qq", "未设置 QQ_OWNER_OPENID，无法向本人发送 QQ 私聊。")
    try:
        from channels.qq import listen_qq, qq_client, send_owner_text

        api = await resources.enter_async_context(qq_client(app_id, secret))
        if owner_openid:
            # 即使网关握手失败，HTTP 发送器仍挂载到服务关停；退出栈先撤下绑定再关闭客户端。
            await resources.enter_async_context(runtime.bind_sender("qq", partial(send_owner_text, api, owner_openid)))
    except Exception as exc:
        runtime.set_channel_unavailable("qq", "QQ 发送客户端初始化失败。")
        log_error(configure_logging("qq"), "QQ 客户端初始化失败", exc)
        return None
    return asyncio.create_task(listen_qq(runtime, api, owner_openid), name="qq")


async def _stop_channels(runtime: ChatRuntime, listeners: tuple[asyncio.Task[None], ...]) -> None:
    """等在途回合发完消息并写完历史，再停止并回收所有网关监听任务。"""
    await runtime.close()
    for task in listeners:
        task.cancel()
    await asyncio.wait(listeners)
    for task in listeners:
        if not task.cancelled():
            task.result()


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
        async with AsyncExitStack() as resources:
            qq = await start_qq_channel(runtime, resources)
            wechat = asyncio.create_task(run_wechat_channel(runtime), name="wechat")
            listeners = (wechat, qq) if qq is not None else (wechat,)
            try:
                # 微信扫码与 QQ 网关握手均在后台进行，HTTP 接口可以立即接收请求。
                yield
            finally:
                # 关停请求自身也可能被取消，须等在途回合和监听均结束后再释放 QQ 客户端及 SQLite。
                await finish_in_flight(_stop_channels(runtime, listeners))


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


@app.post("/api/notify")
async def notify(body: NotifyRequest, request: Request) -> SendResult:
    """手动给本人发一条消息，返回平台是否接受以及共享历史写入结果。"""
    try:
        runtime: ChatRuntime = request.app.state.runtime
        return await runtime.send_to_owner(body.text, channel=body.channel)
    except ChatStopping as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
