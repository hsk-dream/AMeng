"""记录三端聊天工具实际返回给模型的内容。"""

import json
import logging
from collections.abc import Callable

from langchain.agents.middleware import ToolCallRequest, wrap_tool_call
from langchain.messages import ToolMessage
from langgraph.errors import GraphBubbleUp
from langgraph.types import Command

from app_log import log_error

logger = logging.getLogger("ameng.tools")


def _format_output(message: ToolMessage) -> str:
    """展开搜索、提醒等工具返回的 JSON。多媒体消息只取文字，图片编号已包含在看图回执中。"""
    content = message.content
    if isinstance(content, list):
        if not content:
            return "[]"
        return message.text or "[非文本内容]"
    # LangChain 会把工具返回的字典和列表编码为字符串。普通回执保留原文。
    if content.lstrip().startswith(("{", "[")):
        try:
            return json.dumps(json.loads(content), ensure_ascii=False, indent=2)
        except (ValueError, RecursionError):
            pass
    return content


@wrap_tool_call
def log_tool_output(
    request: ToolCallRequest,
    handler: Callable[[ToolCallRequest], ToolMessage | Command],
) -> ToolMessage | Command:
    """每次实际调用只记一次结果。保留原始返回值和异常，由 Agent 继续处理。"""
    call = request.tool_call
    event = f"通道={request.runtime.context.channel} | 工具={call['name']} | 调用={call['id']}"
    try:
        result = handler(request)
    except GraphBubbleUp:
        # 图暂停时工具尚未返回，交回 LangGraph 以便后续恢复。
        raise
    except Exception as exc:
        log_error(logger, event, exc)
        raise

    if isinstance(result, ToolMessage):
        level = logging.WARNING if result.status == "error" else logging.INFO
        logger.log(level, "%s\n%s", event, _format_output(result))
    else:
        # 图控制指令可能携带会话状态，只记录指令类型。
        logger.info("%s\n%s", event, type(result).__name__)
    return result
