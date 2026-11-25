"""供学习脚本和 Notebook 复用的本地工具辅助函数。"""

from langchain_core.tools import BaseTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from rich import print as rprint


def test_tool(target_tool: BaseTool) -> None:
    """打印工具名称、描述和参数结构，便于查看模型接收的定义。

    只转换并展示 OpenAI 格式的工具定义，工具本身不会执行。
    """
    schema = convert_to_openai_tool(target_tool)
    rprint(schema)
