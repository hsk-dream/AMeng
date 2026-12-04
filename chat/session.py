"""在线聊天和离线记忆共用的会话标识。"""

import json


def make_checkpoint_thread_id(user_id: str) -> str:
    """生成主人在 Web、微信、已绑定 QQ 私聊以及离线归档中共用的会话键。"""
    # JSON 编码保留用户名与会话名的边界，也能正确处理中文、引号等字符。
    return json.dumps([user_id, "private_chat"], ensure_ascii=False)
