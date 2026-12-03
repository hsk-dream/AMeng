import os
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.store.sqlite import SqliteStore

from chat.agent import AMeng
from chat.user_profile import UserProfile


@asynccontextmanager
async def lifespan(app: FastAPI):
    load_dotenv(override=True)

    db_dir = Path(os.getenv("AMENG_PROJECT_ROOT")) / os.getenv("AMENG_DB_DIR")
    db_dir.mkdir(parents=True, exist_ok=True)
    checkpoint_path = db_dir / os.getenv("AMENG_CHECKPOINT_DB_NAME")
    memory_path = db_dir / os.getenv("AMENG_MEMORY_DB_NAME")

    # 连接和阿梦实例在整个服务运行期间供请求共用，退出 with 时关闭连接。
    with (
        SqliteSaver.from_conn_string(str(checkpoint_path)) as checkpointer,
        SqliteStore.from_conn_string(str(memory_path)) as store,
    ):
        store.setup()
        app.state.ameng = AMeng(checkpointer=checkpointer, store=store)
        app.state.user_id = os.getenv("USER")
        yield


app = FastAPI(title="AMeng API", lifespan=lifespan)


@app.get("/api/profile", response_model_exclude_none=True)
def get_profile(request: Request) -> UserProfile:
    """读取当前用户的资料，响应中省略尚未填写的字段。"""
    state = request.app.state
    # 使用服务端配置的用户身份，从聊天工具共用的缓存读取最新资料。
    return state.ameng.get_user_profile(state.user_id)
