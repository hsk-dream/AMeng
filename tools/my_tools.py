from langchain.tools import tool
from dotenv import load_dotenv
from langchain_tavily import TavilySearch
from pydantic import BaseModel, Field

from .utils import test_tool
import os
from datetime import date
import requests

from typing import Any, Literal
from langchain.tools import tool, ToolRuntime

from .RAG.search import search_question

from datetime import date, datetime, timedelta, timezone

# 从 .env 加载密钥，TavilySearch 会读取 TAVILY_API_KEY。
load_dotenv(override=True)



@tool
def get_beijing_time() -> str:
    """查询此刻的北京时间（UTC+8），返回当前日期、星期和时分秒。"""
    # 每次调用时读取系统时钟，并按北京时间表示。
    now = datetime.now(timezone(timedelta(hours=8)))
    weekday = "一二三四五六日"[now.weekday()]
    return f"北京时间 {now:%Y-%m-%d %H:%M:%S}，星期{weekday}"

# tavily 互联网搜索工具
web_search = TavilySearch(
    name="web_search",

    # 模型会阅读工具描述，判断什么时候需要调用搜索。
    description=(
        "搜索互联网，获取最新信息或核实事实。"
        "适用于近期新闻、产品更新，以及需要外部资料支持的问题。"
        "query 应是明确的搜索问题或关键词。"
        "返回网页标题、来源链接和相关内容，可据此回答并引用来源。"
    ),

    # 限制单次搜索返回量，控制交给模型阅读的内容长度。
    max_results=3,
    topic="general",
    search_depth="basic",

    # 由对话模型根据搜索材料组织回答，无需 Tavily 额外生成答案。
    include_answer=False,

    # 返回相关内容摘录，不额外附带整篇网页正文。
    include_raw_content=False,
)

@tool(parse_docstring=True)
def get_weather(city: str, if_forecast: bool=False) -> str:
    """生成城市天气的演示数据。

    Args:
        city: 城市名称。
        if_forecast: 是否包含未来三天的天气预报。

    Returns:
        str: 城市天气描述，按需包含天气预报。
    """
    res = f"当前城市{city}的天气是晴朗的。"
    if if_forecast:
        res += "未来三天的天气预报是：第一天晴，第二天多云，第三天小雨。"

    return res


# region 调用外部api,无法使用，要会员

YUANFENJU_URL = "https://api.yuanfenju.com/index.php/v1/Bazi/shengri"

class BirthdayFortuneInput(BaseModel):
    """提供给大模型的工具参数，不包含 API 密钥。"""

    year: int = Field(
        ge=1,
        le=9999,
        description="用户提供的公历出生年份，例如1998",
    )
    month: int = Field(
        ge=1,
        le=12,
        description="公历出生月份",
    )
    day: int = Field(
        ge=1,
        le=31,
        description="公历出生日",
    )


@tool(args_schema=BirthdayFortuneInput)
def birthday_fortune(year: int, month: int, day: int) -> dict:
    """根据公历出生年月日，查询缘份居的娱乐性生日论命结果。

    用户请求生日论命时使用。
    缺少完整出生日期，或用户仅提供农历日期时，应先询问确认。
    不要猜测日期，也不要直接将农历日期当作公历日期提交。
    """
    # 检查真实日历日期，避免提交“2月30日”等非法日期。
    try:
        birthday = date(year, month, day)
    except ValueError:
        return {
            "success": False,
            "error": "出生日期不合法，请确认公历年月日。",
        }

    # 使用更新后的环境变量名，密钥由程序读取。
    api_key = os.getenv("YUANFENJU_API_KEY", "").strip()

    if not api_key:
        return {
            "success": False,
            "error": "尚未配置环境变量 YUANFENJU_API_KEY。",
        }

    try:
        # data 将参数编码成表单，符合接口的 Content-Type 要求。
        response = requests.post(
            YUANFENJU_URL,
            data={
                "api_key": api_key,
                "year": year,
                "month": month,
                "day": day,
                "lang": "zh-cn",
            },
            # 分别设置连接超时和读取超时，单位为秒。
            timeout=(5, 20),
            # 不自动将携带密钥的请求转发到其他地址。
            allow_redirects=False,
        )

        if 300 <= response.status_code < 400:
            return {
                "success": False,
                "error": "生日论命接口返回了未预期的重定向。",
            }

        # 对 HTTP 4xx、5xx 状态抛出异常。
        response.raise_for_status()

    except requests.exceptions.Timeout:
        return {
            "success": False,
            "error": "生日论命接口请求超时，本次未取得结果。",
        }

    except requests.exceptions.HTTPError as exc:
        # 不回传完整请求或响应，避免暴露敏感信息。
        return {
            "success": False,
            "error": f"接口返回 HTTP 错误：{exc.response.status_code}。",
        }

    except requests.exceptions.RequestException:
        return {
            "success": False,
            "error": "无法连接生日论命接口，请检查网络或稍后重试。",
        }

    # 单独处理 JSON 解析错误，避免将其误报为网络连接错误。
    try:
        result = response.json()
    except ValueError:
        return {
            "success": False,
            "error": "接口返回的内容不是有效 JSON。",
        }

    if not isinstance(result, dict) or "errcode" not in result:
        return {
            "success": False,
            "error": "接口返回格式异常，缺少有效状态码。",
        }

    # 兼容接口返回整数 0 或字符串 "0"。
    if str(result["errcode"]) != "0":
        message = str(result.get("errmsg") or "生日论命请求失败。")

        return {
            "success": False,
            "errcode": result["errcode"],
            # 防止接口的错误说明意外包含密钥。
            "error": message.replace(api_key, "[已隐藏]"),
        }

    if not isinstance(result.get("data"), dict):
        return {
            "success": False,
            "error": "接口返回成功状态，但缺少有效的测算数据。",
        }

    # 保留测算内容和接口声明，供模型据此组织回答。
    return {
        "success": True,
        "birthday": birthday.isoformat(),
        "notice": result.get("notice", ""),
        "data": result["data"],
    }
#endregion

@tool
def save_user_memory(
    key: Literal["name", "birthday", "preferences"],
    value: str,
    runtime: ToolRuntime[Any],
) -> str:
    """保存用户明确提供的姓名、生日或回答偏好。

    name 表示姓名，birthday 表示生日，preferences 表示回答偏好。
    同名字段会覆盖旧值；保存 preferences 时应提供完整的偏好描述。
    不保存推测、算命结果或搜索工具返回的信息。
    """
    if runtime.store is None:
        raise RuntimeError("尚未配置长期记忆存储")

    value = value.strip()
    if not value:
        return "没有保存：内容不能为空。"

    # 用户身份由程序上下文提供，模型无需填写 user_id。
    namespace = ("users", runtime.context.user_id)

    # 每个用户分别保存资料；同一字段再次写入时更新原值。
    runtime.store.put(namespace, key, {"value": value})

    return f"已保存用户资料：{key}"

@tool
def search_local_knowledge(question: str) -> str:
    """查询本地知识库中的生肖、五行和本命年习俗，返回相关原文、文件名和片段编号。"""
    passages = search_question(question, top_k=3)
    return passages or "本地知识库为空，暂无可引用的资料。"

if __name__ == "__main__":

    test_tool(birthday_fortune)