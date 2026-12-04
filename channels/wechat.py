import asyncio
import base64
from functools import partial
from io import BytesIO
from logging import Logger

import qrcode
from aiohttp import ClientConnectorError, ConnectionTimeoutError
from PIL import Image
from wechatbot import ApiError, IncomingMessage, NoContextError, WeChatBot

from app_log import configure_logging, log_error
from channels.outbound import NotSent
from chat.runtime import ChatRuntime, ChatStopping


def show_login_code(url: str) -> None:
    """将 SDK 提供的登录链接生成为二维码，并在本机打开供用户扫码。"""
    qrcode.make(url).show()


async def build_image_content(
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

    try:
        # 一轮从准备图文持续到最后一个气泡发完，Web 来信在同一把会话锁上排队。
        async with runtime.turn():
            query = (
                await build_image_content(msg, bot, text, logger)
                if msg.images
                else text
            )
            parts = await runtime.reply(query, channel="wechat")
            for index, part in enumerate(parts):
                if index:
                    await asyncio.sleep(0.8)

                await bot.reply(msg, part)
                logger.info(
                    "微信发出 | 气泡=%d/%d\n%s",
                    index + 1,
                    len(parts),
                    part,
                )
    except ChatStopping:
        # 本条消息排队期间开始关停，放弃尚未开始的回合。
        return


async def send_owner_text(bot: WeChatBot, owner: str, text: str) -> None:
    """给登录时核验的本人发一条消息，明确未发送时才允许换通道。"""
    # SDK 自动重登可能更换账号，每次发送前重新核对凭据。
    creds = bot.get_credentials()
    if not owner or creds is None or creds.user_id != owner:
        raise NotSent("微信未以原本人账号登录。")

    try:
        await bot.send(owner, text)
    except NoContextError as exc:
        raise NotSent("微信缺少本人会话上下文，请先从本人微信给阿梦发一条消息。") from exc
    except (ClientConnectorError, ConnectionTimeoutError) as exc:
        # 建立连接失败时还没有提交消息，可以改投；读取响应超时由上层标为未知。
        raise NotSent("未能连接微信，消息尚未发送。") from exc
    except ApiError as exc:
        # SDK 同时用 ApiError 表示平台拒绝与网关故障；后者可能发生在平台收信之后。
        if 200 <= exc.http_status < 300 and exc.errcode:
            raise NotSent(f"微信拒绝发送（错误码 {exc.errcode}）。") from exc
        # 未知状态（如代理报告的请求中断）无法证明未投递，只接受明确的客户端拒绝。
        if exc.http_status in {400, 401, 403, 404, 405, 413, 415, 422, 429}:
            raise NotSent(f"微信拒绝发送（HTTP {exc.http_status}）。") from exc
        raise


async def run_wechat(runtime: ChatRuntime) -> None:
    """登录并监听本人的微信来信，退出时释放 SDK。"""
    logger = configure_logging("wechat")

    bot = WeChatBot(
        on_qr_url=show_login_code,
        on_error=lambda exc: log_error(logger, "微信 SDK 或回调异常", exc),
    )

    try:
        owner = (await bot.login()).user_id
        logger.info("微信登录成功")

        @bot.on_message
        async def on_message(msg: IncomingMessage) -> None:
            # 自动重登可能更换账号，处理来信前核对当前凭据、初次登录账号和发件人。
            creds = bot.get_credentials()
            if creds is None or creds.user_id != owner or msg.user_id != owner:
                return
            await reply_to_message(msg, bot, runtime, logger)

        # 启动收信时开放主动发送，退出绑定、等在途发送结束后才释放客户端。
        async with runtime.bind_sender("wechat", partial(send_owner_text, bot, owner)):
            await bot.start()
    finally:
        # FastAPI 负责在当前回合结束后取消任务；登录失败时也在这里清理。
        bot.stop()
