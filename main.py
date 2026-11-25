"""创建共享资源，同时运行命令行与微信。"""

import asyncio
import os
import signal
from pathlib import Path

from dotenv import load_dotenv
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.store.sqlite import SqliteStore

from app_log import configure_logging, log_error
from channels.cli import run_cli
from channels.wechat import run_wechat
from chat.agent import AMeng
from chat.runtime import ChatRuntime
from proactive.registry import ChannelRegistry
from proactive.scheduler import ProactiveScheduler


async def run_wechat_channel(
    runtime: ChatRuntime,
    channels: ChannelRegistry,
) -> None:
    """隔离微信入口故障，微信退出后，CLI 和全局主动调度继续运行。"""
    try:
        await run_wechat(runtime, channels)
    except Exception as exc:
        log_error(configure_logging("wechat"), "微信入口异常退出", exc)

async def run_proactive(
    runtime: ChatRuntime,
    channels: ChannelRegistry,
) -> None:
    """运行唯一的主动调度器，后台异常及时记录到主动联系日志。"""
    logger = configure_logging("proactive")
    scheduler = ProactiveScheduler(
        runtime=runtime,
        channels=channels,
        logger=logger,
    )

    try:
        await scheduler.run()
    except Exception as exc:
        log_error(logger, "主动调度异常退出", exc)

        
async def run_channels(ameng: AMeng, user_id: str) -> None:
    """创建共享会话，同时运行微信、CLI 和唯一的主动联系调度器。"""
    runtime = ChatRuntime(ameng, user_id, thread_id="private_chat")
    channels = ChannelRegistry()
    loop = asyncio.get_running_loop()

    def request_stop(signum, frame):
        """让 Ctrl+C 通知事件循环退出，已开始的发送和历史写回继续收尾。"""
        loop.call_soon_threadsafe(runtime.stop_event.set)

    previous_sigint = signal.signal(signal.SIGINT, request_stop)

    # 调度器和微信是两个独立任务。微信未登录或单独退出，调度器都能运行。
    wechat_task = asyncio.create_task(run_wechat_channel(runtime, channels))
    proactive_task = asyncio.create_task(run_proactive(runtime, channels))

    try:
        await run_cli(runtime, channels)
    finally:
        runtime.stop_event.set()

        try:
            # main() 外层将在这里返回后关闭数据库，所以先等发送和写回完成。
            await asyncio.gather(wechat_task, proactive_task)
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
