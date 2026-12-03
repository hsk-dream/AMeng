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


@asynccontextmanager
async def lifespan(app: FastAPI):
    load_dotenv(override=True)
    configure_logging("policy")

    db_dir = Path(os.getenv("AMENG_PROJECT_ROOT")) / os.getenv("AMENG_DB_DIR")
    db_dir.mkdir(parents=True, exist_ok=True)
    checkpoint_path = db_dir / os.getenv("AMENG_CHECKPOINT_DB_NAME")
    memory_path = db_dir / os.getenv("AMENG_MEMORY_DB_NAME")

    # 阿梦在启动时读取服务端用户的资料，两个通道共享同一个实例。
    with (
        SqliteSaver.from_conn_string(str(checkpoint_path)) as checkpointer,
        SqliteStore.from_conn_string(str(memory_path)) as store,
    ):
        store.setup()
        ameng = AMeng(checkpointer=checkpointer, store=store, user_id=os.getenv("USER"))
        runtime = ChatRuntime(ameng)
        app.state.runtime = runtime
        # 微信扫码在后台等待，HTTP 接口可以立即接收请求。
        wechat_task = asyncio.create_task(run_wechat_channel(runtime), name="wechat")
        try:
            yield
        finally:
            # 回合锁覆盖微信最后一个气泡。等它释放后再取消扫码或空闲轮询。
            await runtime.close()
            wechat_task.cancel()
            # 等微信清理完 SDK，只接受该任务自身的取消，其他异常仍由调用方处理。
            await asyncio.wait([wechat_task])
            if not wechat_task.cancelled():
                wechat_task.result()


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
