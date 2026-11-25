"""登记主动消息的发送通道，并按固定优先级查询当前可用的通道。"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass


# 优先级与通道启动顺序无关。没有注册的通道会被自动跳过。
CHANNEL_PRIORITY = ("wechat", "qq", "cli")


class ChannelUnavailable(Exception):
    """通道已确定没有发出本条消息，可以安全尝试下一个通道。"""


@dataclass(eq=False)
class ChannelSender:
    """一个通道提供两个操作：检查能否发送，以及实际发送正文。"""

    can_send: Callable[[], bool]
    send: Callable[[str], Awaitable[None]]


class ChannelRegistry:
    """由 main 创建一个实例，所有入口在同一事件循环中注册和注销。"""

    def __init__(self) -> None:
        """初始没有发送器，各入口就绪后自行注册。"""
        self._senders: dict[str, ChannelSender] = {}

    def register(self, name: str, sender: ChannelSender) -> None:
        """登记当前发送器；同名通道重新连接时可替换旧实例。"""
        self._senders[name] = sender

    def unregister(self, name: str, sender: ChannelSender) -> None:
        """只注销指定实例，避免旧连接收尾时误删刚注册的新连接。"""
        if self._senders.get(name) is sender:
            del self._senders[name]

    def available(self, name: str) -> ChannelSender | None:
        """返回当前可尝试的发送器；可用状态由各通道自己判断。"""
        sender = self._senders.get(name)
        if sender is None or not sender.can_send():
            return None
        return sender

    def has_available(self) -> bool:
        """生成草稿前先看是否有去处，全部不可用时省去模型调用。"""
        return any(self.available(name) is not None for name in CHANNEL_PRIORITY)