"""在线程中读取终端整行输入，与微信共用事件循环和聊天历史。"""

import asyncio
import sys

from app_log import configure_logging, log_error
from chat_runtime import ChatRuntime
from proactive_channels import ChannelRegistry, ChannelSender, ChannelUnavailable

async def run_cli(runtime: ChatRuntime, channels: ChannelRegistry) -> None:
    """在交互终端运行期间注册 CLI 发送器，入口结束时撤销注册。"""

    def can_send() -> bool:
        """终端仍在运行，且标准输入和输出都连接交互终端时才允许投递。"""
        return (
            not runtime.stop_event.is_set()
            and sys.stdin is not None
            and not sys.stdin.closed
            and sys.stdin.isatty()
            and sys.stdout is not None
            and not sys.stdout.closed
            and sys.stdout.isatty()
            and sys.stdout.writable()
        )

    async def send(text: str) -> None:
        """将主动消息输出到本地终端，刷新成功后才返回给调度器。"""
        if not can_send():
            raise ChannelUnavailable("CLI 终端不可用")

        # 用户可能正在 input() 中编辑文字，先换行显示主动消息。
        # 原生 input() 不提供重新绘制未提交文字的接口。
        print(f"\n阿梦：{text}", flush=True)

    sender = ChannelSender(can_send=can_send, send=send)
    channels.register("cli", sender)
    try:
        await _run_cli_loop(runtime)
    finally:
        channels.unregister("cli", sender)

async def _run_cli_loop(runtime: ChatRuntime) -> None:
    """循环接收终端输入，在共享会话中直答；退出命令会通知所有通道停止。"""
    if not sys.stdin.isatty():
        # 交互终端负责回显和行内编辑，用户可以移动光标修改尚未提交的内容。
        raise RuntimeError("请在 Windows 交互终端运行 main.py")

    logger = configure_logging("cli")
    print("阿梦已上线，输入 exit 或 退出 结束聊天。", flush=True)

    while not runtime.stop_event.is_set():
        try:
            # 等待回车只阻塞输入线程，微信仍可收信；全局停止事件会在读取返回后生效于本轮。
            line = await asyncio.to_thread(input, "\n你：")
        except EOFError:
            # 终端结束输入时，沿用退出命令的收尾流程。
            line = None

        if line is None or line.strip().lower() in {"exit", "退出"}:
            runtime.stop_event.set()
            return

        query = line.strip()
        if not query or runtime.stop_event.is_set():
            continue

        # 先让旧主动草稿失效，再等待其他通道释放完整轮次的收发锁。
        plan = runtime.begin_turn()

        try:
            async with runtime.turn_lock:
                # 等锁期间可能收到退出请求，此时不再启动新的模型调用。
                if runtime.stop_event.is_set():
                    return

                # 同步模型与数据库操作放到工作线程，避免阻塞微信所在的事件循环。
                result = await asyncio.to_thread(
                    runtime.ameng.chat,
                    query,
                    runtime.user_id,
                    runtime.thread_id,
                    channel="cli",
                    reply_policy="direct",
                )

                for part in result.parts:
                    print("阿梦：", part, flush=True)

        except Exception as exc:
            # 单轮失败只记日志，保留输入循环，让用户可以继续发起下一轮。
            log_error(logger, "命令行回复失败", exc)

        finally:
            # 即使本轮失败也结束等待状态；共享对象会拒绝启用已被新来信替换的计划。
            if runtime.mark_ready(plan):
                logger.info("每小时主动联系计划已启用 | %s", plan.next_check_info())
