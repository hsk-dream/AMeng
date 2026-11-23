import asyncio
from logging import Logger

import qrcode
from wechatbot import IncomingMessage, WeChatBot

from app_log import configure_logging, log_error
from wechat_proactive import TEST_MODE, ProactiveScheduler


PRIVATE_CHAT_THREAD = "private_chat"


def show_login_code(url: str) -> None:
    # 在本机显示微信登录二维码。
    qrcode.make(url).show()


def wechat_memory_id(user_id: str) -> str:
    """将微信原始 ID 转为阿梦已有记忆所使用的用户 ID。"""
    return f"wechat:{user_id.encode('utf-8').hex()}"


async def reply_to_message(
    msg: IncomingMessage, bot: WeChatBot, ameng, turn_lock: asyncio.Lock, logger: Logger
) -> None:
    """记录来信，并在同一个轮次内生成和发送所有回复气泡。"""
    raw_text = msg.text or ""
    logger.info("微信收到 | 类型=%s | 内容=%r", msg.type, raw_text)
    text = raw_text.strip()
    if not text:
        return

    async with turn_lock:
        result = await asyncio.to_thread(
            ameng.chat_wechat, text, wechat_memory_id(msg.user_id), PRIVATE_CHAT_THREAD
        )
        # 静默时列表为空；普通回复的第一个气泡立即发送。
        for index, part in enumerate(result.parts):
            if index:
                await asyncio.sleep(0.8)
            await bot.reply(msg, part)
            logger.info(
                "微信发出 | 普通回复 | 气泡=%d/%d | 内容=%r",
                index + 1, len(result.parts), part,
            )


async def run_wechat(ameng) -> None:
    logger = configure_logging("wechat")
    logger.info("微信入口启动 | 模式=%s", "每分钟测试" if TEST_MODE else "正式")

    # SDK 捕获到收信或消息回调异常时，也写入微信日志。
    bot = WeChatBot(
        on_qr_url=show_login_code,
        on_error=lambda exc: log_error(logger, "微信 SDK 或消息回调异常", exc),
    )
    try:
        owner = (await bot.login()).user_id
    except Exception as exc:
        log_error(logger, "微信登录失败", exc)
        raise

    logger.info("微信登录成功")

    # 两条收发路径共用一把锁，主动消息使用与本人私聊相同的记忆标识。
    turn_lock = asyncio.Lock()
    proactive = ProactiveScheduler(
        bot=bot,
        ameng=ameng,
        owner=owner,
        owner_memory_id=wechat_memory_id(owner),
        thread_id=PRIVATE_CHAT_THREAD,
        turn_lock=turn_lock,
        logger=logger,
    )

    @bot.on_message
    async def on_message(msg: IncomingMessage) -> None:
        if msg.user_id != owner:
            await reply_to_message(msg, bot, ameng, turn_lock, logger)
            return

        # 本人来信先作废旧计划，再等待模型和微信回复。
        plan = proactive.begin(msg.timestamp.timestamp())
        try:
            await reply_to_message(msg, bot, ameng, turn_lock, logger)
        finally:
            # 计时起点是来信时间。即使本轮静默或回复失败，也要启用最新计划。
            proactive.mark_ready(plan)

    worker = asyncio.create_task(proactive.run())
    try:
        await bot.start()
    finally:
        # 允许已经开始的发送或记忆写入结束，再关闭数据库连接。
        proactive.stop()
        await worker


if __name__ == "__main__":
    from AMeng import AMeng, CHECKPOINT_DB_PATH, MEMORY_DB_PATH
    from langgraph.checkpoint.sqlite import SqliteSaver
    from langgraph.store.sqlite import SqliteStore

    # 在整个微信监听期间保持数据库连接打开。
    with (
        SqliteSaver.from_conn_string(str(CHECKPOINT_DB_PATH)) as checkpointer,
        SqliteStore.from_conn_string(str(MEMORY_DB_PATH)) as store,
    ):
        store.setup()
        ameng = AMeng(checkpointer=checkpointer, store=store)
        asyncio.run(run_wechat(ameng))
