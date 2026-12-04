"""通过 QQ 官方网关处理本人私聊，其他账号的私聊和群内 @ 只作本地提醒。"""

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing

import aiohttp
import httpx
from qqbot_agent_sdk import EventParser, InboundEvent, QQApiClient, QQWebSocket, WSCallbacks
from qqbot_agent_sdk.constants import MAX_MESSAGE_LENGTH

from app_log import configure_logging, log_error
from chat.runtime import ChatRuntime, ChatStopping


async def qq_messages(
    app_id: str, app_secret: str, *, accept_private_message: Callable[[InboundEvent], bool],
) -> AsyncGenerator[tuple[QQApiClient, InboundEvent], None]:
    """监听 QQ 网关，只有调用方选中的私聊文字会进入队列。"""
    logger = configure_logging("qq")
    api = QQApiClient(app_id=app_id, client_secret=app_secret)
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
            # 先识别发件人，其他账号即使只发图片也能触发提醒；只有文字才进入聊天队列。
            if event and event.message_id and accept_private_message(event) and event.content:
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
    async with httpx.AsyncClient() as http, aiohttp.ClientSession(trust_env=True) as socket_client:
        api.setup(http)
        try:
            # 收取网关帧和心跳独立于模型推理，首连失败也能把错误报告给启动入口。
            await gateway.open(await api.get_gateway_url(), socket_client)
            gateway.start_listeners()
            while (event := await inbox.get()) is not None:
                yield api, event
        finally:
            await gateway.stop()


async def _reply_to_owner(runtime: ChatRuntime, api: QQApiClient, owner_openid: str, text: str) -> None:
    """将已核对身份的私聊交给共享会话，回复只发往绑定的 QQ 账号。"""
    logger = configure_logging("qq")
    logger.info("QQ 私聊收到\n%s", text)

    async with runtime.turn():
        parts = await runtime.reply(text, channel="qq")
        # 限制一轮连续发出的气泡数量，超出的段落合并到最后一个气泡。
        limit = 4
        if len(parts) > limit:
            parts = [*parts[:limit - 1], "\n\n".join(parts[limit - 1:])]

        for number, part in enumerate(parts, start=1):
            if number > 1:
                await asyncio.sleep(0.8)
            # 省略 reply_to，让 SDK 按普通消息发送气泡，QQ 客户端不会展示原文引用。
            reply = part[:MAX_MESSAGE_LENGTH]
            await api.send_text("c2c", owner_openid, reply, markdown=False)
            logger.info("QQ 私聊发出 | 气泡=%d/%d\n%s", number, len(parts), reply)


async def run_qq(runtime: ChatRuntime, app_id: str, app_secret: str, owner_openid: str) -> None:
    """只接收绑定账号的私聊；对照 QQ 提供的发件人标识，在记录正文前完成筛选。"""
    logger = configure_logging("qq")

    def accept_owner_message(event: InboundEvent) -> bool:
        if event.user_id == owner_openid:
            return True
        # 访客只触发一次本地提醒，正文和账号标识均不写入日志。
        logger.info("检测到未绑定账号的 QQ 私聊消息，已跳过。")
        return False

    incoming = qq_messages(app_id, app_secret, accept_private_message=accept_owner_message)
    async with aclosing(incoming) as messages:
        async for api, event in messages:
            try:
                await _reply_to_owner(runtime, api, owner_openid, event.content)
            except ChatStopping:
                return
            except Exception as exc:
                log_error(logger, "QQ 消息处理失败", exc)
