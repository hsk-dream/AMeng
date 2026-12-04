"""将主动消息按调用方选择的通道发给本人。"""

import os
from collections.abc import Awaitable, Callable
from typing import Annotated, Literal, cast

from pydantic import BaseModel, StringConstraints

from app_log import configure_logging, log_error

DeliveryChannel = Literal["wechat", "qq"]
OutboundChannel = Literal["auto", "wechat", "qq"]
# 保证两个平台都能完整发送一个气泡，换行留在正文中。
OutboundText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
Sender = Callable[[str], Awaitable[None]]


class NotSent(Exception):
    """通道已确定本次没有发出消息，异常说明可直接展示给本人。"""


class SendResult(BaseModel):
    """channel 只记录已确认接受消息的平台，历史写入结果独立报告。"""

    status: Literal["sent", "not_sent", "unknown"]
    requested_channel: OutboundChannel
    channel: DeliveryChannel | None = None
    history_recorded: bool = False
    detail: str


class OutboundChannels:
    """保存可用的发送方法，负责通道选择和平台投递结果。"""

    def __init__(self):
        # 在服务启动时读取一次。两个通道各出现一次，确保自动改投不会重复尝试同一账号。
        configured = os.getenv("AMENG_OUTBOUND_CHANNEL_ORDER", "wechat,qq")
        order = tuple(part.strip() for part in configured.split(","))
        if order not in (("wechat", "qq"), ("qq", "wechat")):
            raise ValueError("AMENG_OUTBOUND_CHANNEL_ORDER 应为 wechat,qq 或 qq,wechat")
        self._default_order = cast(tuple[DeliveryChannel, ...], order)
        self.senders: dict[DeliveryChannel, Sender] = {}
        self.unavailable_reasons: dict[DeliveryChannel, str] = {
            "wechat": "微信尚未登录或连接已关闭。",
            "qq": "QQ 发送客户端尚未就绪或连接已关闭。",
        }

    async def deliver(self, text: str, requested: OutboundChannel) -> SendResult:
        """投递一个气泡；只有确定未发出时才继续尝试下一个通道。"""
        channels = self._default_order if requested == "auto" else (requested,)
        details: list[str] = []
        for channel in channels:
            logger = configure_logging(channel)
            name = "微信" if channel == "wechat" else "QQ"
            sender = self.senders.get(channel)
            try:
                if sender is None:
                    raise NotSent(self.unavailable_reasons[channel])
                await sender(text)
            except NotSent as exc:
                logger.info("主动消息未发出 | %s", exc)
                details.append(str(exc))
                continue
            except Exception as exc:
                # 读响应超时等错误可能发生在平台已接收之后，继续投递会造成重复。
                log_error(logger, "主动消息发送结果未知", exc)
                details.append(f"{name}发送结果未知，请先检查会话。")
                return SendResult(status="unknown", requested_channel=requested, detail="".join(details))

            logger.info("%s 主动发出\n%s", name, text)
            details.append(f"{name}已接受消息。")
            return SendResult(
                status="sent", requested_channel=requested, channel=channel,
                detail="".join(details),
            )

        return SendResult(status="not_sent", requested_channel=requested, detail="".join(details))
