import asyncio
from logging import Logger

import qrcode

from app_log import configure_logging, log_error
from chat.runtime import ChatRuntime
import base64
from io import BytesIO

from PIL import Image
import time

from wechatbot import IncomingMessage, NoContextError, WeChatBot

from proactive_channels import ChannelRegistry, ChannelSender, ChannelUnavailable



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

async def run_wechat(runtime: ChatRuntime, channels: ChannelRegistry) -> None:
    """管理微信登录和收信，并在当前微信会话可用时提供主动发送能力。"""
    logger = configure_logging("wechat")

    bot = WeChatBot(
        on_qr_url=show_login_code,
        on_error=lambda exc: log_error(logger, "微信 SDK 或回调异常", exc),
    )

    closing = False
    owner = ""
    last_context_at: float | None = None
    context_credentials = None
    listen_task: asyncio.Task | None = None

    # 微信独立退出时，等待已经开始的主动发送返回，再停止 SDK。
    # 这把锁只保护微信发送器的生命周期，不替代 runtime.turn_lock。
    send_lock = asyncio.Lock()

    def can_send() -> bool:
        """判断当前微信登录、目标身份和最近有效来信是否允许尝试主动发送。"""
        creds = bot.get_credentials()
        return (
            not closing
            and not runtime.stop_event.is_set()
            and listen_task is not None
            and not listen_task.done()
            and creds is not None
            and creds is context_credentials
            and creds.user_id == owner
            and last_context_at is not None
            and 0 <= time.time() - last_context_at < 24 * 3600
        )

    async def send(text: str) -> None:
        """只向已确认的本人发送；确定没有上下文时允许调度器换通道。"""
        nonlocal last_context_at, context_credentials

        async with send_lock:
            if not can_send():
                raise ChannelUnavailable("微信当前不可主动发送")

            try:
                await bot.send(owner, text)
            except NoContextError as exc:
                # SDK 在没有上下文时会在发出网络请求前报错，可以安全回退。
                last_context_at = None
                context_credentials = None
                raise ChannelUnavailable("微信缺少发送上下文") from exc

            # 其他异常交给调度器按“结果未知”处理，尤其不能在超时后重复投递。

    sender = ChannelSender(can_send=can_send, send=send)
    stop_waiter = asyncio.create_task(runtime.stop_event.wait())
    login_task = asyncio.create_task(bot.login())

    try:
        await asyncio.wait(
            {login_task, stop_waiter},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if runtime.stop_event.is_set():
            return

        owner = login_task.result().user_id
        logger.info("微信登录成功")

        @bot.on_message
        async def on_message(msg: IncomingMessage) -> None:
            """仅接收本人的来信；用微信入站时间更新本通道的主动发送窗口。"""
            nonlocal last_context_at, context_credentials

            creds = bot.get_credentials()
            if (
                closing
                or runtime.stop_event.is_set()
                or creds is None
                or creds.user_id != owner
                or msg.user_id != owner
            ):
                return

            if msg.raw.get("context_token"):
                # 使用消息自带时间，避免重连后取到积压消息时错误地续满 24 小时。
                # 记录凭据对象，SDK 自动重登换了凭据后，需要新来信重新启用。
                last_context_at = msg.timestamp.timestamp()
                context_credentials = creds

            await reply_to_message(msg, bot, runtime, logger)

        async def listen() -> None:
            """启动收信前再次检查关闭状态，避免退出期间重启 SDK。"""
            if not closing and not runtime.stop_event.is_set():
                await bot.start()

        listen_task = asyncio.create_task(listen())
        channels.register("wechat", sender)

        # 微信监听自己结束时，只关闭微信入口，全局主动调度由 main 管理。
        await asyncio.wait(
            {listen_task, stop_waiter},
            return_when=asyncio.FIRST_COMPLETED,
        )

    finally:
        closing = True
        channels.unregister("wechat", sender)

        # 注销后不会再接到新的主动发送；已经进入 SDK 的发送允许正常收尾。
        async with send_lock:
            bot.stop()

        if not login_task.done():
            login_task.cancel()
        stop_waiter.cancel()
        await asyncio.gather(login_task, stop_waiter, return_exceptions=True)

        if listen_task is not None:
            # 将监听异常交给 main 的微信入口包装函数记录。
            await listen_task
