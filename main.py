"""创建共享资源，同时运行命令行与微信。"""

import asyncio
import os
import signal
from pathlib import Path

from dotenv import load_dotenv
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.store.sqlite import SqliteStore

from AMeng import AMeng
from app_log import configure_logging, log_error
from chat_runtime import ChatRuntime
from cli_chat import run_cli
from wechat_chat import run_wechat


async def run_wechat_channel(runtime: ChatRuntime) -> None:
    """运行微信入口并记录普通异常，使微信故障不会结束命令行会话。"""
    # 通道内部负责回收登录、监听和主动联系任务；这里负责隔离入口异常。
    try:
        await run_wechat(runtime)
    except Exception as exc:
        log_error(
            configure_logging("wechat"),
            "微信入口异常退出",
            exc,
        )


async def run_channels(ameng: AMeng, user_id: str) -> None:
    """创建共享会话并启动两个入口，在退出时等待微信完成收尾。"""
    # 两个入口共享用户、会话、收发锁和停止事件，通道名称不参与身份隔离。
    runtime = ChatRuntime(
        ameng,
        user_id,
        thread_id="private_chat",
    )
    loop = asyncio.get_running_loop()

    def request_stop(signum, frame):
        """将系统中断转换为事件循环中的停止通知，不直接取消业务任务。"""
        # Ctrl+C 只请求退出，让已开始的模型调用、发送和写回自然结束。
        loop.call_soon_threadsafe(runtime.stop_event.set)

    # 暂时替换当前 SIGINT 处理器，退出本轮运行后恢复原来的处理方式。
    previous_sigint = signal.signal(signal.SIGINT, request_stop)
    wechat_task = asyncio.create_task(run_wechat_channel(runtime))

    try:
        # 微信在后台任务中登录和收信，命令行不需要等待扫码完成。
        await run_cli(runtime)
    finally:
        # 命令行正常退出或发生异常都走相同的收尾路径，避免提前关闭数据库。
        runtime.stop_event.set()

        try:
            await wechat_task
        finally:
            signal.signal(signal.SIGINT, previous_sigint)


def main() -> None:
    """读取配置、初始化两类 SQLite 存储，并运行唯一的阿梦实例。"""
    # .env 覆盖进程中的同名变量，所有通道使用这里读到的 USER。
    load_dotenv(override=True)

    user_id = os.getenv("USER")
    db_dir = (
        Path(os.getenv("AMENG_PROJECT_ROOT"))
        / os.getenv("AMENG_DB_DIR")
    )
    checkpoint_path = db_dir / os.getenv("AMENG_CHECKPOINT_DB_NAME")
    memory_path = db_dir / os.getenv("AMENG_MEMORY_DB_NAME")
    # SQLite 可以创建文件，但不会自动创建父目录。
    db_dir.mkdir(parents=True, exist_ok=True)

    # 通用回复策略不再隶属微信日志，单独配置后供会话策略记录分类结果。
    configure_logging("policy")

    # asyncio.run 等待通道和工作线程收尾，之后才关闭数据库连接。
    # checkpointer 保存会话消息及状态，store 保存跨轮复用的用户资料。
    with (
        SqliteSaver.from_conn_string(str(checkpoint_path)) as checkpointer,
        SqliteStore.from_conn_string(str(memory_path)) as store,
    ):
        # 长期资料存储在首次使用前需要初始化表结构。
        store.setup()

        ameng = AMeng(
            checkpointer=checkpointer,
            store=store,
        )

        asyncio.run(run_channels(ameng, user_id))


if __name__ == "__main__":
    main()
