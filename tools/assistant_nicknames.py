"""让聊天模型按用户的意愿设置助手自己的称呼。"""

from langchain.tools import tool

from chat.assistant_nicknames import NicknameAction, change_assistant_nickname


@tool(parse_docstring=True)
def update_assistant_nickname(action: NicknameAction, nickname: str) -> str:
    """用户为助手指定昵称、授权助手自己取名或接受助手的提议时，保存一个昵称变更。

    Args:
        action: set_primary 设置常用昵称并保留旧名为别称，add_alias 添加别称，remove_alias 移除别称。
        nickname: 此次操作涉及的一个助手昵称。
    """
    return change_assistant_nickname(action, nickname)
