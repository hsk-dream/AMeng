"""供学习脚本和 Notebook 复用的本地工具辅助函数。"""

from langchain_core.tools import BaseTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from rich import print as rprint


def test_tool(target_tool: BaseTool) -> None:
    """生成并打印工具的 OpenAI 格式描述。"""
    schema = convert_to_openai_tool(target_tool)
    rprint(schema)
