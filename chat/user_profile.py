from datetime import date

from pydantic import AwareDatetime, BaseModel, ConfigDict


class UserProfile(BaseModel):
    """一位用户的长期资料，写入数据库时省略尚未填写的可选字段。"""

    # 工具在资料副本上逐项赋值，修改字段时也要应用模型的类型校验。
    model_config = ConfigDict(validate_assignment=True)

    user_id: str
    name: str | None = None
    preferred_name: str | None = None
    birthday: date | None = None
    preferences: str | None = None
    updated_at: AwareDatetime | None = None
