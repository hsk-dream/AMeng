"""估算模型输入、工具和附件的 token 开销，为回复和摘要留出空间。"""

import json
import os
from dataclasses import dataclass

from langchain_core.exceptions import ContextOverflowError
from langchain_core.messages import AIMessage, BaseMessage, SystemMessage, ToolMessage
from langchain_core.utils.function_calling import convert_to_openai_tool
from openai import BadRequestError


DREAM_THRESHOLD_PERCENT = 80


@dataclass(frozen=True)
class InputBudget:
    """一份输入的可用额度与估算用量；消息前缀累计值供超窗时选取压缩边界。"""

    limit: int
    used: int
    fixed_tokens: int
    message_totals: list[int]

    @property
    def message_count(self) -> int:
        """前缀累计表以空前缀开始，其余每项对应一条消息。"""
        return len(self.message_totals) - 1


def estimate_input(model, messages, system, tools, *, output_tokens=None) -> InputBudget:
    """按同一口径计算实际请求或已保存上下文的用量；调用方提供本次可见的提示、工具和消息。"""
    fixed = 3 + tool_tokens(model, tools)
    totals = [0]
    for message in messages:
        totals.append(totals[-1] + message_tokens(model, message))
    used = fixed + totals[-1] + (message_tokens(model, system) if system else 0)
    return InputBudget(input_token_limit(model, output_tokens=output_tokens), used, fixed, totals)


def _profile(model) -> dict:
    """读取模型声明的容量参数。DeepSeek 缺少输入上限时用本地型号表补充，以模型字段为准。"""
    profile = getattr(model, "profile", None) or {}
    name = getattr(model, "model_name", "") or ""
    if not profile.get("max_input_tokens") and name.startswith("deepseek-"):
        # OpenAI 兼容客户端按自己的注册表匹配，可能查不到同名 DeepSeek。使用本机供应商包的静态表。
        from langchain_deepseek.data._profiles import _PROFILES
        return {**_PROFILES.get(name, {}), **profile}
    return profile


def _window(model) -> int:
    """返回用于预算的输入窗口大小（token）。优先使用环境配置，其次用型号上限，未知时取 16384。"""
    # 自建网关可显式限制窗口。未知别名默认估算 16K：项目的完整工具集与提示已超过 8K。
    configured = os.getenv("AMENG_MODEL_INPUT_TOKENS", "").strip()
    if configured:
        value = int(configured)
        if value < 1:
            raise ValueError("AMENG_MODEL_INPUT_TOKENS 必须是正整数")
        return value
    return _profile(model).get("max_input_tokens") or 16384


def input_token_limit(model, *, output_tokens: int | None = None) -> int:
    """从总窗口中预留输出 token，结合输入上限计算本次请求可用的输入量，最低为零。

    省略 output_tokens 时优先采用模型配置的回复长度，否则按窗口大小估算预留量。
    """
    window = _window(model)
    profile = _profile(model)
    if output_tokens is None:
        # 未指定回复长度时，预留窗口的八分之一，常规聊天最多预留 2048 token。
        output_tokens = getattr(model, "max_tokens", None) or min(2048, max(1, window // 8))
    output_tokens = min(output_tokens, profile.get("max_output_tokens") or output_tokens)
    # 有单独的总窗口时同时尊重输入上限；只提供一个窗口的兼容模型按输入输出共享处理。
    total = profile.get("context_window") or window
    return max(0, min(window, total - output_tokens))


def text_tokens(model, text: str) -> int:
    """估算文本的 token 数，优先用模型自定义分词器，否则按 UTF-8 字节数和字符数在本地估算。"""
    tokenizer = getattr(model, "custom_get_token_ids", None)
    if tokenizer:
        return len(tokenizer(text))
    # 兼容网关通常没有离线分词器。ASCII 约四字符一 token，三字节汉字约每字 1.25 token；
    # 不调用可能联网下载词表的 SDK 默认计数器，每次工具调用都可在本地快速估算。
    return (2 * len(text.encode("utf-8")) - len(text) + 3) // 4


def compact_json(value) -> str:
    """将可序列化的值编码成紧凑 JSON，保留中文原文，供摘要和 token 估算使用。"""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def message_record(message: BaseMessage) -> tuple[dict, int]:
    """返回消息的结构化记录和图片预估 token 数，供历史摘要和输入预算共用。

    记录保留角色、正文和工具调用关系，用文字占位符代替原图，图片开销单独返回。
    """
    image_tokens = 0
    content = message.content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") in {"image", "image_url"}:
                image = block.get("image_url")
                detail = image.get("detail") if isinstance(image, dict) else block.get("detail")
                # 低清图按常见 85 token 估算，其他图片保守预留 2048；原图仍由图片中间件发送。
                image_tokens += 85 if detail == "low" else 2048
                parts.append("[图片]")
            else:
                parts.append(block)
        content = parts
    record = {"role": message.type, "content": content}
    if message.name:
        record["name"] = message.name
    if isinstance(message, AIMessage) and message.tool_calls:
        record["tool_calls"] = message.tool_calls
    if isinstance(message, ToolMessage):
        record["tool_call_id"] = message.tool_call_id
    return record, image_tokens


def message_tokens(model, message: BaseMessage) -> int:
    """估算一条消息的总 token 数，包含消息封装、图片，以及工具轮可能回传的推理内容。"""
    record, image_tokens = message_record(message)
    # 某些推理模型在工具轮会回传思考字段。预算计入它，但历史摘要不向后传播这些内部内容。
    if reasoning := message.additional_kwargs.get("reasoning_content"):
        record["reasoning_content"] = reasoning
    return 4 + image_tokens + text_tokens(model, compact_json(record))


def tool_tokens(model, tools) -> int:
    """按模型接收的 OpenAI 工具定义格式估算整组工具的 token 数，未提供工具时返回零。"""
    return text_tokens(model, compact_json([convert_to_openai_tool(t) for t in tools])) if tools else 0


def dialogue_input_budget(model, system: SystemMessage, tools) -> int:
    """返回分类器用于对话记录的 token 余额。扣除回复余量、系统消息、工具和引导符后可能为负。"""
    return input_token_limit(model) - message_tokens(model, system) - tool_tokens(model, tools) - 3


def summary_output_limit(model) -> int:
    """返回一次生成摘要的输出上限，兼顾型号限制和窗口的八分之一，最多预留 768 个 token。"""
    return min(768, _profile(model).get("max_output_tokens") or 768, max(1, _window(model) // 8))


def is_context_overflow(exc: Exception) -> bool:
    """识别 LangChain 已分类的异常和兼容网关的超窗错误，其他模型错误由原调用链处理。"""
    if isinstance(exc, ContextOverflowError):
        return True
    return isinstance(exc, BadRequestError) and (
        exc.code in {"context_length_exceeded", "prompt_too_long", "input_too_long"}
        or any(phrase in str(exc).lower() for phrase in (
            "maximum context length", "context window exceeded", "input length exceeds", "prompt is too long",
        ))
    )
