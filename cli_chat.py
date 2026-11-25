"""在线程中读取终端整行输入，与微信共用事件循环和聊天历史。"""

import asyncio
import sys

from app_log import configure_logging, log_error
from chat_runtime import ChatRuntime


async def run_cli(runtime: ChatRuntime) -> None:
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
