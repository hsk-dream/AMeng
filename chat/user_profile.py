from datetime import date
from threading import Lock

from langgraph.store.base import BaseStore
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr


class UserProfile(BaseModel):
    """用户标识来自服务端，已填写的资料保存在该用户的 profile 记录中。"""

    # 聊天工具直接修改这份资料，每次给字段赋值时都校验类型。
    model_config = ConfigDict(validate_assignment=True)

    user_id: str
    name: str | None = None
    preferred_name: str | None = None
    gender: str | None = Field(default=None, description="用户对本人性别的表述")
    birthday: date | None = None
    preferences: str | None = Field(default=None, description="用户希望助手在今后对话中遵循的偏好及其适用条件")
    interests: list[str] | None = None
    occupation: str | None = None
    home_city: str | None = None
    _lock = PrivateAttr(default_factory=Lock)

    def get_namespace(self) -> tuple[str, str]:
        """返回服务端指定用户的存储命名空间。"""
        return ("users", self.user_id)

    def load_from_store(self, store: BaseStore) -> None:
        """启动时读取一次整份资料，未创建记录的用户沿用字段默认值。"""
        item = store.get(self.get_namespace(), "profile")
        if item is not None:
            # 只还原资料字段，用户标识始终取自服务端。赋值校验会还原 date 类型。
            for field in UserProfile.model_fields:
                if field != "user_id" and field in item.value:
                    setattr(self, field, item.value[field])

    def saved_fields(self) -> dict[str, str | list[str]]:
        """为聊天和 Web 返回已填写的字段，生日使用 ISO 日期，兴趣保留为有序列表。"""
        with self._lock:
            return self.model_dump(mode="json", exclude={"user_id"}, exclude_none=True)

    def save_changes(self, store: BaseStore, changes: dict[str, str | date | list[str] | None]) -> list[str]:
        """合并本次提交的字段并保存整份资料，返回实际写入的字段名。"""
        # 整份资料共用一个数据库键，持锁合并可避免并发写入覆盖其他字段。
        with self._lock:
            changed = {field: value for field, value in changes.items() if getattr(self, field) != value}
            if not changed:
                return []
            updated = self.model_copy(update=changed)
            record = updated.model_dump(mode="json", exclude={"user_id"}, exclude_none=True)
            store.put(self.get_namespace(), "profile", record)
            # 写库成功才更新聊天和 Web 共用的内存资料。
            for field, value in changed.items():
                setattr(self, field, value)
            return list(changed)
