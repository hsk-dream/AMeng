"""供聊天 Agent 调用的北京时间查询和联网搜索工具。"""

from datetime import datetime, timedelta, timezone

from langchain.tools import tool
from langchain_tavily import TavilySearch


@tool
def get_beijing_time() -> str:
    """查询此刻的北京时间（UTC+8），返回当前日期、星期和时分秒。"""
    # 每次调用都读取系统时钟，显式使用 UTC+8，避免受服务器本地时区影响。
    now = datetime.now(timezone(timedelta(hours=8)))
    weekday = "一二三四五六日"[now.weekday()]
    return f"北京时间 {now:%Y-%m-%d %H:%M:%S}，星期{weekday}"


def make_web_search() -> TavilySearch:
    """服务加载配置后创建联网工具，单独调用时间工具无需搜索密钥。"""
    return TavilySearch(
        name="web_search",
        description=(
            "搜索互联网，获取最新信息或核实事实。"
            "适用于近期新闻、产品更新，以及需要外部资料支持的问题。"
            "query 应是明确的搜索问题或关键词。"
            "返回网页标题、来源链接和相关内容，可据此回答并引用来源。"
        ),
        # 返回少量相关摘录和链接，让阿梦自行整理并引用来源。
        max_results=3,
        topic="general",
        search_depth="basic",
        include_answer=False,
        include_raw_content=False,
    )
