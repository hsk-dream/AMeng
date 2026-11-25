import asyncio
from logging import Logger

import qrcode
from wechatbot import IncomingMessage, WeChatBot

from app_log import configure_logging, log_error
from chat_runtime import ChatRuntime, TEST_MODE
from wechat_proactive import ProactiveScheduler
import base64
from io import BytesIO

from PIL import Image


def show_login_code(url: str) -> None:
    """将 SDK 提供的登录链接生成为二维码，并在本机打开供用户扫码。"""
    qrcode.make(url).show()


async def image_message(
    msg: IncomingMessage,
    bot: WeChatBot,
    caption: str,
    logger: Logger,
) -> list[str | dict]:
    """按发送顺序组装微信配文和图片，单张读取失败时保留其他内容。"""
    parts: list[str | dict] = [
        {"type": "text", "text": f"[用户发来 {len(msg.images)} 张图片]\n{caption}".rstrip()}
    ]

    for number, img in enumerate(msg.images, start=1):
        try:
            # 原图信息更完整，只有缺少原图引用时才使用缩略图。
            if img.media:
                data = await bot.download_raw(img.media, img.aes_key)
            elif img.thumb_media:
                data = await bot.download_raw(img.thumb_media)
            else:
                raise ValueError("缺少微信媒体引用")

            # 微信返回的是字节，从文件内容识别格式，避免把 PNG 等图片误标为 JPEG。
            with Image.open(BytesIO(data)) as picture:
                mime = Image.MIME.get(picture.format or "")

            if mime not in {"image/jpeg", "image/png", "image/webp", "image/gif"}:
                raise ValueError("不支持的图片格式")

            encoded = base64.b64encode(data).decode("ascii")

        except Exception as exc:
            # 保留配文和其他成功的图片，并告诉模型具体哪一张没有读到。
            log_error(logger, f"微信第 {number} 张图片读取失败", exc)
            parts.append({"type": "text", "text": f"\n[第 {number} 张图片未能读取]"})
            continue

        parts.append({"type": "text", "text": f"\n[第 {number} 张图片]"})
        # 将图片字节内嵌为数据 URL，使模型能读取内容而无需访问微信媒体地址。
        parts.append({
            "type": "image_url",
            "image_url": {"url": f"data:{mime};base64,{encoded}"},
        })

    return parts

async def reply_to_message(
    msg: IncomingMessage,
    bot: WeChatBot,
    runtime: ChatRuntime,
    logger: Logger,
) -> None:
    """把微信来信放进共享会话，回复仍投递到原微信消息。"""

    if msg.images:
        # 从原始消息提取用户配文，避开 SDK 的文本表示里可能混入的图片链接或占位符。
        raw_text = "\n".join(
            item["text_item"]["text"]
            for item in msg.raw.get("item_list", [])
            if (item.get("text_item") or {}).get("text")
        )
    else:
        raw_text = msg.text or ""

    text = raw_text.strip()
    if not text and not msg.images:
        return

    logger.info("微信收到 | 图片数=%d\n%s", len(msg.images), text)

    # 一收到有效来信便作废旧计划，避免等待锁或下载图片时发出过时草稿。
    plan = runtime.begin_turn()

    try:
        # 模型调用和全部气泡发送属于同一轮，避免其他渠道或主动微信插入中间。
        async with runtime.turn_lock:
            # 排队期间可能已经开始关停，拿到锁后再确认是否允许开启新一轮。
            if runtime.stop_event.is_set():
                return

            query = (
                await image_message(msg, bot, text, logger)
                if msg.images
                else text
            )

            # 模型调用是同步的，交给线程执行以便事件循环继续处理其他渠道和停止信号。
            result = await asyncio.to_thread(
                runtime.ameng.chat,
                query,
                runtime.user_id,
                runtime.thread_id,
                channel="wechat",
                reply_policy="conversation",
            )

            for index, part in enumerate(result.parts):
                if index:
                    await asyncio.sleep(0.8)

                await bot.reply(msg, part)
                logger.info(
                    "微信发出 | 气泡=%d/%d\n%s",
                    index + 1,
                    len(result.parts),
                    part,
                )
    finally:
        # 计划从来信时起算，即使本轮静默或失败也到这里；共享状态只启用最新计划。
        if runtime.mark_ready(plan):
                logger.info("每小时主动联系计划已启用 | %s", plan.next_check_info())


async def run_wechat(runtime: ChatRuntime) -> None:
    """管理微信登录、收信和调度；退出时等待已开始的工作完成。"""

    logger = configure_logging("wechat")
    logger.info(
        "微信入口启动 | 模式=%s",
        "每分钟测试" if TEST_MODE else "正式",
    )

    bot = WeChatBot(
        on_qr_url=show_login_code,
        # SDK 自行捕获的轮询或回调异常也写入本渠道的日志，便于定位后台故障。
        on_error=lambda exc: log_error(
            logger,
            "微信 SDK 或回调异常",
            exc,
        ),
    )

    closing = False
    proactive = None
    workers = []

    stop_waiter = asyncio.create_task(runtime.stop_event.wait())
    login_task = asyncio.create_task(bot.login())

    try:
        # 等待扫码期间命令行独立工作，退出也不必等待扫码结束。
        await asyncio.wait(
            {login_task, stop_waiter},
            return_when=asyncio.FIRST_COMPLETED,
        )

        if runtime.stop_event.is_set():
            return

        owner = login_task.result().user_id
        logger.info("微信登录成功")

        proactive = ProactiveScheduler(
            bot=bot,
            owner=owner,
            runtime=runtime,
            logger=logger,
        )

        @bot.on_message
        async def on_message(msg: IncomingMessage) -> None:
            """只接收登录本人的来信，更新主动发送许可后将消息交给共享会话。"""
            # 用平台 ID 校验发件人，避免把单用户的共享会话暴露给其他微信用户。
            if closing or runtime.stop_event.is_set() or msg.user_id != owner:
                return

            # 登录不代表可以主动发信，SDK 还需要本人来信所携带的发送上下文。
            if msg.raw.get("context_token"):
                proactive.mark_context_ready()

            await reply_to_message(msg, bot, runtime, logger)

        async def listen() -> None:
            """在微信入口尚未关闭时启动 SDK 的消息监听。"""
            # 避免退出请求先到，而尚未启动的 SDK 随后重置停止标记。
            if not closing and not runtime.stop_event.is_set():
                await bot.start()

        workers = [
            asyncio.create_task(listen()),
            asyncio.create_task(proactive.run()),
        ]

        # 任一微信后台任务退出或应用请求关停，都由下面的收尾统一处理。
        await asyncio.wait(
            {*workers, stop_waiter},
            return_when=asyncio.FIRST_COMPLETED,
        )
    finally:
        # 先阻止新回调和新调度，再给已经开始的回合留出收尾时间。
        closing = True
        bot.stop()

        if proactive is not None:
            proactive.stop()

        # 登录和停止信号等待不涉及已接收的回合，可以取消而不影响聊天写回。
        if not login_task.done():
            login_task.cancel()

        stop_waiter.cancel()
        await asyncio.gather(
            login_task,
            stop_waiter,
            return_exceptions=True,
        )

        # 不取消正在执行模型或写库的任务，数据库由 main 最后关闭。
        results = await asyncio.gather(
            *workers,
            return_exceptions=True,
        )

        for result in results:
            if isinstance(result, Exception):
                log_error(logger, "微信后台任务退出", result)
