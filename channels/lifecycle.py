"""在服务启动时开放聊天通道，关停时等待在途回合并释放平台连接。"""

import asyncio
import os
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager
from functools import partial

from app_log import configure_logging, log_error
from chat.runtime import ChatRuntime, finish_in_flight


async def _run_wechat_channel(runtime: ChatRuntime) -> None:
    """微信单独退出时记录错误，Web 服务继续接收请求。"""
    try:
        # 在后台任务中加载微信 SDK，登录或适配器初始化失败只影响微信。
        from channels.wechat import run_wechat

        await run_wechat(runtime)
    except Exception as exc:
        log_error(configure_logging("wechat"), "微信入口异常退出", exc)


async def _start_qq_channel(runtime: ChatRuntime, resources: AsyncExitStack) -> asyncio.Task[None] | None:
    """将 QQ 发送资源绑定到服务，并单独启动网关收信任务。"""
    app_id = os.getenv("QQ_BOT_APP_ID", "").strip()
    secret = os.getenv("QQ_BOT_APP_SECRET", "").strip()
    if not app_id or not secret:
        runtime.set_channel_unavailable("qq", "QQ 机器人凭证未配置完整。")
        if app_id or secret:
            configure_logging("qq").warning("QQ 凭证未填全，请检查 QQ_BOT_APP_ID 和 QQ_BOT_APP_SECRET")
        return
    owner_openid = os.getenv("QQ_OWNER_OPENID", "").strip()
    if not owner_openid:
        # 空标识不会匹配私聊发件人，网关仍然可以显示收信提醒。
        configure_logging("qq").warning("未设置 QQ_OWNER_OPENID，收到私聊或群内 @ 时仅显示提醒")
        runtime.set_channel_unavailable("qq", "未设置 QQ_OWNER_OPENID，无法向本人发送 QQ 私聊。")
    try:
        from channels.qq import listen_qq, qq_client, send_owner_text

        api = await resources.enter_async_context(qq_client(app_id, secret))
        if owner_openid:
            # 即使网关握手失败，HTTP 发送器仍挂载到服务关停；退出栈先撤下绑定再关闭客户端。
            await resources.enter_async_context(runtime.bind_sender("qq", partial(send_owner_text, api, owner_openid)))
    except Exception as exc:
        runtime.set_channel_unavailable("qq", "QQ 发送客户端初始化失败。")
        log_error(configure_logging("qq"), "QQ 客户端初始化失败", exc)
        return None
    return asyncio.create_task(listen_qq(runtime, api, owner_openid), name="qq")


async def _stop_channels(runtime: ChatRuntime, listeners: list[asyncio.Task[None]]) -> None:
    """等在途回合发完消息并写完历史，再停止并回收所有网关监听任务。"""
    await runtime.close()
    for task in listeners:
        task.cancel()
    await asyncio.gather(*listeners, return_exceptions=True)
    for task in listeners:
        if not task.cancelled():
            task.result()


@asynccontextmanager
async def open_channels(runtime: ChatRuntime) -> AsyncGenerator[None, None]:
    """在同一运行时开放微信和 QQ，QQ HTTP 客户端可独立于收信任务存活。"""
    resources = AsyncExitStack()
    listeners: list[asyncio.Task[None]] = []
    try:
        qq = await _start_qq_channel(runtime, resources)
        if qq is not None:
            listeners.append(qq)
        # 微信扫码和 QQ 网关握手都在后台进行，HTTP 服务可以立即接收请求。
        listeners.append(asyncio.create_task(_run_wechat_channel(runtime), name="wechat"))
        yield
    finally:
        # 退出栈逆序清理：先等回合、停监听，再撤下发送器并关闭 QQ HTTP。
        # 即使启动中途退出或关停被取消，也等整个清理过程完成后才交还数据库。
        resources.push_async_callback(_stop_channels, runtime, listeners)
        await finish_in_flight(resources.aclose())
