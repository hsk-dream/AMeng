"""从服务端配置的 Hindsight 记忆库检索本人过往聊天的线索。"""

import asyncio
import json
import re
from dataclasses import dataclass
from itertools import chain

from chat.prompts import MEMORY_REFLECT_PROMPT, conversation_participants_prompt
from chat.user_profile import UserProfile


def _excerpt(text: str, limit: int) -> str:
    """超过 limit 个字符时截取正文前缀，另补最多三个被截掉的完整图片 ID，供模型回看原图。"""
    if len(text) <= limit:
        return text
    excerpt = text[:limit]
    ids = re.findall(r"(?<![0-9])[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9a-f]{64}(?![0-9a-f])", text)
    missing = [image_id for image_id in dict.fromkeys(ids) if image_id not in excerpt]
    return " ".join([excerpt + "…", *missing[:3]])


async def _reflect(server_url: str, bank_id: str, query: str, participants: str):
    """向 Hindsight 提交问题和对话双方的角色说明，用于辨认称呼并检索历史依据。"""
    from hindsight_client import Hindsight

    # 主聊天在线程中同步执行；客户端的创建、请求及关闭共用本次查询的事件循环。
    client = Hindsight(base_url=server_url)
    try:
        return await client.areflect(
            bank_id=bank_id, query=query, include_facts=True, max_tokens=400,
            context=f"{MEMORY_REFLECT_PROMPT}\n{participants}",
        )
    finally:
        await client.aclose()


@dataclass(frozen=True)
class HindsightMemory:
    """启动时绑定查询目标，多个聊天通道均从同一个 bank 回忆往事。"""

    server_url: str
    bank_id: str

    def reflect(self, query: str, profile: UserProfile) -> str:
        """在同步聊天线程中执行回忆查询，供模型通过工具读取摘要和参考摘录。

        有依据时返回 JSON 字符串，最多附三条记忆或心智模型的摘录。
        未配置目标、远端调用失败和缺少依据各自返回对应的中文提示。
        """
        if not self.server_url or not self.bank_id.strip():
            return "长期记忆服务尚未配置，暂时无法查询。"
        try:
            participants = conversation_participants_prompt(profile.saved_fields())
            result = asyncio.run(_reflect(self.server_url, self.bank_id, query, participants))
        except Exception:
            # 网络、超时及 SDK 服务错误都不能作为“没有记忆”的依据；异常正文可能包含请求数据。
            return "长期记忆服务暂时无法完成查询。"

        # 1.3.0 即使没有检索依据也可能返回流畅的生成文本。仅有 directives 同样不能证明往事。
        source = result.based_on
        evidence = []
        if source is not None:
            for item in chain(source.memories or (), source.mental_models or ()):
                if text := item.text.strip():
                    evidence.append(_excerpt(text, 350))
                    if len(evidence) == 3:
                        break
        if not evidence:
            return "长期记忆中没有找到支持这次回忆的依据。"
        # 派生文本以数据字段返回，只提供本轮需要的摘要与少量原文线索。
        return json.dumps({"记忆摘要": _excerpt(result.text.strip(), 1000), "参考摘录": evidence}, ensure_ascii=False)
