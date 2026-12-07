"""在线聊天和离线归档共用的会话标识与消息时间前缀。"""

import json
import re
from datetime import datetime, timedelta, timezone


def make_checkpoint_thread_id(user_id: str) -> str:
    """生成主人在 Web、微信、已绑定 QQ 私聊以及离线归档中共用的会话键。"""
    # JSON 编码保留用户名与会话名的边界，也能正确处理中文、引号等字符。
    return json.dumps([user_id, "private_chat"], ensure_ascii=False)


def message_timestamp(text: str) -> datetime | None:
    """解析消息开头方括号中的北京时间，支持精确到分或秒。缺少前缀或日期时间无效时返回 None。"""
    match = re.match(r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}(?::\d{2})?)\]", text)
    if match is not None:
        try:
            return datetime.fromisoformat(match.group(1)).replace(
                tzinfo=timezone(timedelta(hours=8))
            )
        except ValueError:
            # 格式匹配但日期不存在时，例如 2 月 30 日，交由调用方处理缺失时间。
            pass
    return None
