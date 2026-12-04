"""将聊天中的图片引用按回合装入主模型请求。"""

from collections.abc import Callable
from typing import Any

from langchain.agents.middleware import ModelRequest, ModelResponse, wrap_model_call
from langchain.messages import AnyMessage, HumanMessage, ToolMessage
from langchain.tools import ToolRuntime, tool

from channels.images import load_image_block


def _last_user_index(messages: list[AnyMessage]) -> int:
    """以最后一条用户来信划分回合，同轮的工具调用和工具结果都在它之后。"""
    for index in range(len(messages) - 1, -1, -1):
        if isinstance(messages[index], HumanMessage):
            return index
    return -1


@tool(parse_docstring=True, response_format="content_and_artifact")
def view_history_image(image_id: str, runtime: ToolRuntime[Any]) -> tuple[str, str | None]:
    """按历史来信里的图片编号查看原图，以核实配文和对话中没有的视觉细节。

    Args:
        image_id: 从对应历史来信原样复制的完整编号，格式为 YYYY-MM-DD_<64位小写哈希>。
    """
    messages = runtime.state["messages"]
    for message in messages[:_last_user_index(messages)]:
        if isinstance(message, HumanMessage) and image_id in message.additional_kwargs.get("image_ids", []):
            # 工具结果只持久化文字和已核实的编号，原图由中间件装入下一次模型请求。
            return f"已请求查看图片 {image_id}。", image_id
    return "历史来信中没有这张图片，请核对图片编号。", None


@wrap_model_call(tools=[view_history_image])
def attach_chat_images(request: ModelRequest, handler: Callable[[ModelRequest], ModelResponse]) -> ModelResponse:
    """本轮新图自动可见，只有本轮工具选中的旧图才再次可见。"""
    messages = request.messages
    index = _last_user_index(messages)
    if index < 0:
        return handler(request)

    current = messages[index]
    image_ids = list(current.additional_kwargs.get("image_ids", []))
    # 工具可能并行选多张图，或因另一项任务再次调用模型；每次从本轮结果重建所需图片。
    for message in messages[index + 1:]:
        if isinstance(message, ToolMessage) and message.name == view_history_image.name:
            if message.artifact and message.artifact not in image_ids:
                image_ids.append(message.artifact)
    if not image_ids:
        return handler(request)

    content = [{"type": "text", "text": current.text}]
    for image_id in image_ids:
        try:
            image = load_image_block(image_id)
        except (ValueError, OSError):
            # 文件可能在收图后被移走或损坏，保留其余图片并明确告诉模型缺哪一张。
            content.append({"type": "text", "text": f"[图片 {image_id} 未能读取]"})
            continue
        content.append({"type": "text", "text": f"[图片编号 {image_id}]"})
        content.append(image)

    # 复制来信，保留消息 ID 和工具调用顺序。替换仅对这次推理有效，原图不会回写到图状态。
    model_messages = list(messages)
    model_messages[index] = current.model_copy(update={"content": content})
    return handler(request.override(messages=model_messages))
