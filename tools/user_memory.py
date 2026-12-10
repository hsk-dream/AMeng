"""聊天工具更新助手持有的用户资料，并将变更写入长期存储。"""

from datetime import date
from typing import Any

from langchain.tools import ToolRuntime, tool

from chat.user_profile import UserProfile


@tool(parse_docstring=True)
def update_user_profile(
    runtime: ToolRuntime[Any],
    name: str | None = None,
    preferred_name: str | None = None,
    gender: str | None = None,
    birthday: str | None = None,
    preferences: str | None = None,
    interests: list[str] | None = None,
    occupation: str | None = None,
    home_city: str | None = None,
) -> str:
    """一次保存用户在本条来信中明确提供或更正的本人资料。

    合并本条来信的变更，同一字段使用最后确认的值，未提供的字段保持原值。
    只记录用户亲自确认的信息，跳过推测、他人的资料和搜索结果。

    Args:
        name: 用户的姓名，例如“我叫张明”中的“张明”。
        preferred_name: 用户明确希望助手在聊天中使用的称呼。
        gender: 按用户对本人性别的明确表述填写，不从姓名、称呼或头像推断。
        birthday: 用户确认的完整公历出生日期，按 YYYY-MM-DD 填写。
        preferences: 用户明确希望今后沿用的对话偏好。增改时传入合并后的完整描述，保留仍适用的约定和条件。
            “倾诉时先听，等我问再给建议”需保留“倾诉时”这一条件。“这次简单说”等临时要求省略此参数。
        interests: 明确的长期兴趣，每项一个名称。结合已有资料传入增删后的完整列表；
            用户明确要求清空兴趣或移除最后一项时传空列表。
        occupation: 用户确认的职业或学习身份，例如“小学教师”或“在读大学生”。
        home_city: 用户明确给出的常住城市。旅行目的地和临时所在城市不能据此更新常住地。
    """
    supplied = dict(name=name, preferred_name=preferred_name, gender=gender, birthday=birthday,
                    preferences=preferences, occupation=occupation, home_city=home_city)
    changes: dict[str, str | date | list[str] | None] = {
        field: value.strip() for field, value in supplied.items() if value is not None
    }
    if interests is not None:
        # 保留首次出现的顺序。省略参数表示保留兴趣，显式空列表表示从资料中移除该字段。
        names = [item.strip() for item in interests]
        if "" in names:
            return "没有保存，每项兴趣都需要填写名称。"
        changes["interests"] = list(dict.fromkeys(names)) or None
    if not changes:
        return "没有保存，请至少提供一项要更新的资料。"
    if any(value == "" for value in changes.values()):
        return "没有保存，资料内容不能为空。"
    if birthday is not None:
        birthday = birthday.strip()
        try:
            parsed = date.fromisoformat(birthday)
        except ValueError:
            return "没有保存，请确认完整、有效的公历出生日期。"
        # fromisoformat 也接受紧凑日期和周日期，资料工具只接收完整年月日。
        if parsed.isoformat() != birthday:
            return "没有保存，请使用 YYYY-MM-DD 格式提供生日。"
        changes["birthday"] = parsed

    if runtime.store is None:
        raise RuntimeError("尚未配置用户资料存储")
    profile: UserProfile = runtime.context.profile
    saved = profile.save_changes(runtime.store, changes)
    if saved:
        return "已保存用户资料：" + "、".join(saved)
    return "本次无需更新用户资料。"


if __name__ == "__main__":
    import json

    from langchain_core.utils.function_calling import convert_to_openai_tool

    # 仅预览模型可见的工具参数，无需创建聊天助手实例或打开资料库。
    print(json.dumps(convert_to_openai_tool(update_user_profile), indent=2, ensure_ascii=False))
