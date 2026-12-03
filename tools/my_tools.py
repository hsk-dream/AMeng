from collections.abc import Callable
from threading import Lock

from dotenv import load_dotenv
from langchain_core.tools import BaseTool
from langchain_tavily import TavilySearch
from langgraph.store.base import BaseStore
from pydantic import BaseModel, Field

from chat.user_profile import UserProfile
from .utils import test_tool
import os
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
    # 每次调用都读取系统时钟，显式使用 UTC+8，避免受服务器本地时区影响。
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


# region 调用外部api,无法使用，要会员

YUANFENJU_URL = "https://api.yuanfenju.com/index.php/v1/Bazi/shengri"

class BirthdayFortuneInput(BaseModel):
    """提供给大模型的工具参数，不包含 API 密钥。"""

    # 参数结构先限制年月日的取值范围，具体日期组合由工具再做日历校验。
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

    # 密钥只由程序读取，避免进入模型可填写的工具参数。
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

    # HTTP 请求成功后仍要检查业务状态，避免把接口拒绝当成测算成功。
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

    # 状态成功但没有结构化测算内容时，返回可供模型说明的错误。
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

def make_user_memory(store: BaseStore) -> tuple[Callable[[str], UserProfile], BaseTool]:
    """为一个阿梦实例创建共享资料缓存，返回读取函数和聊天保存工具。"""
    cache: dict[str, UserProfile] = {}
    lock = Lock()

    def load_locked(user_id: str) -> UserProfile:
        """调用方持有资料锁，每位用户首次访问才读取数据库。"""
        if user_id not in cache:
            item = store.get(("users", user_id), "profile")
            if item is None:
                # 缓存空资料，用户首次提供信息时才创建数据库记录。
                cache[user_id] = UserProfile(user_id=user_id)
            else:
                cache[user_id] = UserProfile.model_validate(item.value)
        return cache[user_id]

    def get_profile(user_id: str) -> UserProfile:
        with lock:
            # 读取方得到独立副本，防止意外修改尚未写入数据库的字段。
            return load_locked(user_id).model_copy()

    @tool(parse_docstring=True)
    def save_user_memory(
        key: Literal["name", "preferred_name", "birthday", "preferences"],
        value: str,
        runtime: ToolRuntime[Any],
    ) -> str:
        """用户明确提供或更正本人的资料时调用，每次保存一个字段。

        只记录用户亲自确认的信息，跳过推测、他人的资料、算命结果和搜索结果。

        Args:
            key: 要更新的字段。“我叫张明”使用 name，“以后叫我大梦”使用 preferred_name。
                公历出生日期使用 birthday，对阿梦回答方式的偏好使用 preferences。
            value: 该字段的新内容。生日需经用户确认公历年月日，按 YYYY-MM-DD 填写。
                更新回答偏好时，保留仍然适用的旧偏好，传入合并后的完整描述。
        """
        value = value.strip()
        if not value:
            return "没有保存，资料内容不能为空。"

        field_value: str | date = value
        if key == "birthday":
            try:
                field_value = date.fromisoformat(value)
            except ValueError:
                return "没有保存，请确认完整、有效的公历出生日期。"
            # fromisoformat 还接受紧凑日期和周日期，工具只接收完整的年月日格式。
            if field_value.isoformat() != value:
                return "没有保存，请使用 YYYY-MM-DD 格式提供生日。"

        user_id = runtime.context.user_id
        # 同轮的多个工具调用可能并行，整段更新持锁，避免后一次写入覆盖其他字段。
        with lock:
            current = load_locked(user_id)
            if getattr(current, key) == field_value:
                return f"用户资料 {key} 已经是这个值。"

            updated = current.model_copy()
            setattr(updated, key, field_value)
            updated.updated_at = datetime.now(timezone.utc)

            # 按固定 key 保存完整资料。写库成功后才替换缓存，失败时仍可读到旧版本。
            payload = updated.model_dump(mode="json", exclude_none=True)
            store.put(("users", user_id), "profile", payload)
            cache[user_id] = updated

        return f"已保存用户资料：{key}"

    return get_profile, save_user_memory

@tool
def search_local_knowledge(question: str) -> str:
    """查询本地知识库中的生肖、五行和本命年习俗，返回相关原文、文件名和片段编号。"""
    # 检索层负责整理来源和原文，工具把证据交给 Agent 生成这一轮回答。
    passages = search_question(question, top_k=3)
    # 空集合返回空串，将它转换成模型可直接理解的提示。
    return passages or "本地知识库为空，暂无可引用的资料。"

if __name__ == "__main__":
    from langgraph.store.memory import InMemoryStore

    # 仅查看模型能看到的工具说明和参数，使用临时内存存储即可。
    _, save_user_memory = make_user_memory(InMemoryStore())
    test_tool(save_user_memory)
    # test_tool(birthday_fortune)
