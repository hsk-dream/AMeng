"""将聊天中的图片引用按回合装入主模型请求。"""

from collections.abc import Callable
from typing import Any

from langchain.agents.middleware import ModelRequest, ModelResponse, wrap_model_call
from langchain.messages import AnyMessage, HumanMessage, ToolMessage
from langchain.tools import ToolRuntime, tool

from channels.images import load_image_block
from memory.archive.images import ArchivedImages, incoming_image_ids


def _archived_images(runtime) -> ArchivedImages | None:
    """从本轮运行上下文取出本人的历史图片归档，未注入归档服务时返回 None。"""
    return getattr(getattr(runtime, "context", None), "archived_images", None)


def _last_user_index(messages: list[AnyMessage]) -> int:
    """返回最后一条用户来信的下标，供区分历史和本轮工具结果。没有用户来信时返回 -1。"""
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
    # 先核对在线历史来信，再查本人归档。第二个返回值供图片中间件读取，无法确认时为 None。
    messages = runtime.state["messages"]
    for message in messages[:_last_user_index(messages)]:
        if image_id in incoming_image_ids(message):
            # 工具结果只持久化文字和已核实的编号，原图由中间件装入下一次模型请求。
            return f"已请求查看图片 {image_id}。", image_id
    try:
        archive = _archived_images(runtime)
        found = archive is not None and archive.contains_image(image_id)
    except ValueError:
        return "历史图片编号无效，请核对图片编号。", None
    except OSError:
        return "历史来信归档暂时无法读取。", None
    if found:
        return f"已请求查看图片 {image_id}。", image_id
    return "历史来信中没有这张图片，请核对图片编号。", None


@wrap_model_call(tools=[view_history_image])
def attach_chat_images(request: ModelRequest, handler: Callable[[ModelRequest], ModelResponse]) -> ModelResponse:
    """本轮新图自动可见，只有本轮工具选中的旧图才再次可见。"""
    # 将原图附到最新来信的临时副本再交给模型，检查点继续只保存编号和正文。
    messages = request.messages
    index = _last_user_index(messages)
    if index < 0:
        return handler(request)

    current = messages[index]
    image_ids = list(incoming_image_ids(current))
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
            # 图库文件可能在归档后丢失或损坏。按本人会话检查归档副本，仅本次推理读入原图。
            try:
                archive = _archived_images(request.runtime)
                image = archive.load_image(image_id) if archive is not None else None
            except (ValueError, OSError):
                image = None
            if image is None:
                content.append({"type": "text", "text": f"[图片 {image_id} 未能读取]"})
                continue
        content.append({"type": "text", "text": f"[图片编号 {image_id}]"})
        content.append(image)

    # 在原位置替换来信，保留消息 ID 和后续工具调用的顺序。
    model_messages = list(messages)
    model_messages[index] = current.model_copy(update={"content": content})
    return handler(request.override(messages=model_messages))
