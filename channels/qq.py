"""通过 QQ 官方网关处理本人私聊，其他账号的私聊和群内 @ 只作本地提醒。"""

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing, asynccontextmanager
from contextvars import ContextVar
from logging import Logger

import aiohttp
import httpx
from qqbot_agent_sdk import EventParser, InboundEvent, MessageAttachment, QQApiClient, QQWebSocket, WSCallbacks
from qqbot_agent_sdk.constants import MAX_MESSAGE_LENGTH

from app_log import configure_logging, log_error
from channels.images import image_content_block
from channels.outbound import NotSent
from chat.runtime import ChatRuntime, ChatStopping


# SDK 将 HTTP 错误包装成 RuntimeError，保留本次文本发送的响应以读取结构化错误码。
_send_responses: ContextVar[list[httpx.Response] | None] = ContextVar("qq_send_responses", default=None)
_MAX_IMAGE_BYTES = 8 * 1024 * 1024
_IMAGE_TIMEOUT_SECONDS = 15
# 取自 QQ 开放平台「发送单聊消息」接口的错误码表，正文与收件人标识无需进入诊断信息。
_REFUSALS = {
    40034100: "QQ 主动消息已达到频率限制。",
    40034105: "QQ 机器人缺少主动消息权限。",
    40054004: "绑定账号与 QQ 机器人尚未建立好友关系。",
    40054013: "绑定账号已拒收 QQ 机器人消息。",
}


async def _capture_send_response(response: httpx.Response) -> None:
    responses = _send_responses.get()
    if responses is not None:
        responses.append(response)


@asynccontextmanager
async def qq_client(app_id: str, app_secret: str) -> AsyncGenerator[QQApiClient, None]:
    """主动投递和网关监听共用一个 HTTP 客户端及其鉴权缓存。"""
    api = QQApiClient(app_id=app_id, client_secret=app_secret)
    async with httpx.AsyncClient(event_hooks={"response": [_capture_send_response]}) as http:
        api.setup(http)
        yield api


def _qq_send_refusal(exc: Exception, responses: list[httpx.Response]) -> str | None:
    """只报告能确认未投递的失败；服务端异常、请求超时和冲突的结果仍待确认。"""
    if not responses:
        # SDK 可能多次包装网络异常；连接/连接池失败时正文尚未提交。
        cause: BaseException | None = exc
        while cause is not None:
            if isinstance(cause, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)):
                return "QQ 连接未建立，消息未发出。"
            cause = cause.__cause__
        return None
    response = responses[-1]
    status = response.status_code
    # 499 等中间代理状态只表明连接中断，只有明确的客户端请求错误才报告未发出。
    if status not in {400, 401, 403, 404, 405, 413, 415, 422, 429}:
        return None
    try:
        error = response.json()
    except (ValueError, httpx.ResponseNotRead):
        error = {}
    code = error.get("code") if isinstance(error, dict) else None
    return _REFUSALS.get(code, f"QQ 拒绝本次主动发送（HTTP {status}）。")


async def send_owner_text(api: QQApiClient, owner_openid: str, text: str) -> None:
    """给绑定账号发送一条文本。聊天气泡和主动消息共用单次提交及回执判断。"""
    try:
        await api.ensure_token()
    except Exception as exc:
        # 凭证获取失败发生在消息 POST 之前，此时可以确定正文未提交。
        raise NotSent("QQ 获取访问凭证失败。") from exc

    responses: list[httpx.Response] = []
    token = _send_responses.set(responses)
    try:
        # 读响应超时后 QQ 可能已经收件，SDK 在此只允许尝试一次。
        receipt = await api.send_text("c2c", owner_openid, text, markdown=False, retries=1)
    except Exception as exc:
        reason = _qq_send_refusal(exc, responses)
        if reason:
            raise NotSent(reason) from exc
        raise
    finally:
        _send_responses.reset(token)
    if receipt.get("code") in _REFUSALS:
        raise NotSent(_REFUSALS[receipt["code"]])
    message_id = receipt.get("id")
    if not isinstance(message_id, str) or not message_id.strip():
        raise RuntimeError("QQ 未返回消息 ID，无法确认投递结果。")


def _image_attachments(event: InboundEvent) -> list[MessageAttachment]:
    """按平台给出的顺序选出图片附件；正文中的链接仍作为普通文字。"""
    # QQ 附件可以标为 image/jpeg 或只标为 image，具体格式由下载后的文件内容决定。
    return [item for item in event.attachments if item.content_type.strip().lower().partition("/")[0] == "image"]


async def _download_image(media: httpx.AsyncClient, attachment: MessageAttachment) -> bytes:
    """只从 QQ 图片 CDN 下载附件，同时限制整次下载的时间和实际读取量。"""
    url = httpx.URL(attachment.resolved_url)
    trusted_host = (
        url.host in {"multimedia.nt.qq.com.cn", "multimedia.nt.qq.com", "qpic.cn", "ugcimg.cn"}
        or url.host.endswith((".qpic.cn", ".ugcimg.cn"))
    )
    if not trusted_host or url.scheme != "https" or url.userinfo or url.port not in (None, 443):
        raise ValueError("无效的 QQ 图片下载地址")
    if attachment.size > _MAX_IMAGE_BYTES:
        raise ValueError("QQ 图片超过大小上限")

    data = bytearray()
    async with asyncio.timeout(_IMAGE_TIMEOUT_SECONDS):
        # 禁止跳转到其他地址。图片已经压缩，要求原始响应以便按实际字节数计量。
        async with media.stream(
            "GET", url, follow_redirects=False, headers={"Accept-Encoding": "identity"},
        ) as response:
            response.raise_for_status()
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise ValueError("QQ 图片响应使用了不支持的传输编码")
            if int(response.headers.get("Content-Length", "0")) > _MAX_IMAGE_BYTES:
                raise ValueError("QQ 图片超过大小上限")
            # CDN 可能没有提供文件长度，逐块检查后再加入缓冲区。
            async for chunk in response.aiter_bytes(64 * 1024):
                if len(data) + len(chunk) > _MAX_IMAGE_BYTES:
                    raise ValueError("QQ 图片超过大小上限")
                data.extend(chunk)
    return bytes(data)


async def _build_image_content(
    media: httpx.AsyncClient, images: list[MessageAttachment], caption: str, logger: Logger,
) -> list[str | dict]:
    """保留配文及每张图片的位置，单个附件失败时让阿梦知道缺的是哪一张。"""
    parts: list[str | dict] = [
        {"type": "text", "text": f"[用户发来 {len(images)} 张图片]\n{caption}".rstrip()}
    ]
    for number, attachment in enumerate(images, start=1):
        try:
            block = image_content_block(await _download_image(media, attachment))
        except Exception as exc:
            # 下载和格式校验都可能失败；日志不包含带签名的媒体地址，后续附件继续处理。
            log_error(logger, f"QQ 第 {number} 张图片读取失败", exc)
            parts.append({"type": "text", "text": f"\n[第 {number} 张图片未能读取]"})
            continue
        parts.append({"type": "text", "text": f"\n[第 {number} 张图片]"})
        parts.append(block)
    return parts


async def qq_messages(
    api: QQApiClient, *, accept_private_message: Callable[[InboundEvent], bool],
) -> AsyncGenerator[InboundEvent, None]:
    """监听 QQ 网关，只有调用方选中的私聊文字或图片会进入队列。"""
    logger = configure_logging("qq")
    inbox: asyncio.Queue[InboundEvent | None] = asyncio.Queue()
    session: tuple[str | None, int | None] = (None, None)

    def set_session(session_id: str | None, sequence: int | None) -> None:
        # QQ 用会话 ID 和最后收到的序号恢复本次网关连接，与阿梦的聊天历史无关。
        nonlocal session
        session = (session_id, sequence)

    async def on_message(kind: str, data: dict) -> None:
        # 在网关回调直接提示，群消息无需等待当前私聊结束，也不会进入聊天队列。
        if kind == "GROUP_AT_MESSAGE_CREATE":
            logger.info("检测到 QQ 群聊消息，已跳过。")
        elif kind == "C2C_MESSAGE_CREATE":
            event = EventParser.parse(kind, data)
            # 先识别发件人，确保访客纯图也能触发提醒，且不会下载其附件。
            if event and event.message_id and accept_private_message(event):
                if event.content or _image_attachments(event):
                    inbox.put_nowait(event)

    def on_fatal_error(code: str, _detail: str) -> None:
        logger.error("QQ 网关停止 | 错误码=%s", code)
        inbox.put_nowait(None)

    callbacks = WSCallbacks(
        on_message_event=on_message,
        on_connected=lambda: logger.info("QQ 网关已就绪"),
        on_disconnected=lambda: logger.info("QQ 网关连接中断"),
        on_fatal_error=on_fatal_error,
        get_token=api.ensure_token_sync, clear_token=api.clear_token,
        get_gateway_url=api.get_gateway_url_sync,
        get_session=lambda: session, set_session=set_session,
        # 心跳由 SDK 管理，文字答复通过 HTTP 投递，没有待网关确认的请求。
        set_heartbeat_interval=lambda _seconds: None,
        fail_pending=lambda _reason: None,
    )
    gateway = QQWebSocket(callbacks)
    async with aiohttp.ClientSession(trust_env=True) as socket_client:
        try:
            # 收取网关帧和心跳独立于模型推理，首连失败也能把错误报告给启动入口。
            await gateway.open(await api.get_gateway_url(), socket_client)
            gateway.start_listeners()
            while (event := await inbox.get()) is not None:
                yield event
        finally:
            await gateway.stop()


async def _reply_to_owner(
    runtime: ChatRuntime, api: QQApiClient, owner_openid: str, event: InboundEvent, *, media: httpx.AsyncClient,
) -> None:
    """将已核对身份的私聊交给共享会话，回复只发往绑定的 QQ 账号。"""
    logger = configure_logging("qq")
    images = _image_attachments(event)
    logger.info("QQ 私聊收到 | 图片数=%d\n%s", len(images), event.content)

    async with runtime.turn() as reply:
        query = (
            await _build_image_content(media, images, event.content, logger)
            if images
            else event.content
        )
        parts = await reply(query, channel="qq")
        # 限制一轮连续发出的气泡数量，超出的段落合并到最后一个气泡。
        limit = 4
        if len(parts) > limit:
            parts = [*parts[:limit - 1], "\n\n".join(parts[limit - 1:])]

        for number, part in enumerate(parts, start=1):
            if number > 1:
                await asyncio.sleep(0.8)
            # SDK 的长度限制也适用于日志；只有平台确认这个气泡后才继续下一条。
            bubble = part[:MAX_MESSAGE_LENGTH]
            await send_owner_text(api, owner_openid, bubble)
            logger.info("QQ 私聊发出 | 气泡=%d/%d\n%s", number, len(parts), bubble)


async def listen_qq(runtime: ChatRuntime, api: QQApiClient, owner_openid: str) -> None:
    """监听本人私聊。网关终止只影响收信，HTTP 客户端由服务持有。"""
    logger = configure_logging("qq")

    def accept_owner_message(event: InboundEvent) -> bool:
        if event.user_id == owner_openid:
            return True
        # 访客只触发一次本地提醒，正文和账号标识均不写入日志。
        logger.info("检测到未绑定账号的 QQ 私聊消息，已跳过。")
        return False

    incoming = qq_messages(api, accept_private_message=accept_owner_message)
    try:
        # CDN 请求单独复用连接，避免给图片服务器发送 QQ Bot 的 API 凭证。
        async with httpx.AsyncClient(timeout=_IMAGE_TIMEOUT_SECONDS) as media, aclosing(incoming) as messages:
            async for event in messages:
                try:
                    await _reply_to_owner(runtime, api, owner_openid, event, media=media)
                except ChatStopping:
                    return
                except NotSent as exc:
                    logger.warning("QQ 私聊未发出 | %s", exc)
                except Exception as exc:
                    log_error(logger, "QQ 消息处理失败", exc)
    except Exception as exc:
        log_error(logger, "QQ 网关监听异常退出", exc)
