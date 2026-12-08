"""管理三个聊天通道共用的助手昵称，项目根目录的 .env 保存持久配置。"""

import json
import os
from pathlib import Path
from threading import Lock
from typing import Literal

import dotenv


NicknameAction = Literal["set_primary", "add_alias", "remove_alias"]
DEFAULT_NICKNAME = "AI 助手"
_ENV_KEY = "AMENG_AI_NICKNAMES"
_write_lock = Lock()


def _parse_nicknames(raw: str | None) -> list[str]:
    """解析配置中的 JSON 列表，去掉首尾空白和重复项，保持常用昵称在首位。"""
    try:
        names = json.loads((raw or "").strip() or "[]")
    except json.JSONDecodeError as exc:
        raise ValueError(f"{_ENV_KEY} 需要填写 JSON 字符串列表") from exc
    if not isinstance(names, list) or any(not isinstance(name, str) or not name.strip() for name in names):
        raise ValueError(f"{_ENV_KEY} 需要填写由非空字符串组成的列表")
    return list(dict.fromkeys(name.strip() for name in names))


def assistant_nicknames() -> list[str]:
    """每次组装角色说明时读取当前进程的昵称；空列表表示沿用通用称呼。"""
    return _parse_nicknames(os.getenv(_ENV_KEY))


def _updated_nicknames(names: list[str], action: NicknameAction, name: str) -> tuple[list[str], str]:
    """按用户要求调整昵称顺序，并说明变更结果；重复设置或误删常用名时返回原列表。"""
    primary = names[0] if names else DEFAULT_NICKNAME
    if action == "set_primary":
        if name == primary:
            return names, f"没有修改，助手的常用昵称已经是“{name}”。"
        return [name] + [old for old in names if old != name], f"已将助手的常用昵称设为“{name}”。"
    if action == "add_alias":
        if name == primary or name in names:
            return names, f"没有修改，“{name}”已经是助手的昵称。"
        # 用户只要求新增别称时，尚未配置昵称的助手继续以通用称呼为常用名。
        return (names or [primary]) + [name], f"已添加助手别称“{name}”。"
    if action == "remove_alias":
        if name == primary:
            return names, "没有修改，请先设置另一个常用昵称，再移除这个别称。"
        if name not in names:
            return names, f"没有修改，助手没有“{name}”这个别称。"
        return [old for old in names if old != name], f"已移除助手别称“{name}”。"
    return names, "没有修改，无法识别这项昵称操作。"


def change_assistant_nickname(action: NicknameAction, nickname: str) -> str:
    """修改一项昵称。先写项目 .env，再发布给当前进程，返回可直接交给模型的回执。"""
    name = nickname.strip()
    if not name or len(name.splitlines()) != 1 or any(ord(char) < 32 for char in name):
        return "没有修改，请提供一个非空的单行昵称。"

    path = Path(os.environ["AMENG_PROJECT_ROOT"]) / ".env"
    # 一轮可能并行调用多个工具。读取最新列表、调整顺序、写盘和发布需要作为一次修改完成。
    with _write_lock:
        try:
            with path.open(encoding="utf-8") as source:
                raw = dotenv.dotenv_values(stream=source, interpolate=False).get(_ENV_KEY)
            names = _parse_nicknames(raw)
            updated, receipt = _updated_nicknames(names, action, name)
            # dotenv 启动时会展开 ${变量}；用等价的 JSON 转义保存美元符号，让昵称始终按原文读取。
            value = json.dumps(updated, ensure_ascii=False).replace("${", r"\u0024{")
            if updated != names:
                dotenv.set_key(path, _ENV_KEY, value)
        except OSError:
            return "没有修改，无法读写项目 .env，请检查文件和写入权限。"
        except ValueError:
            return f"没有修改，请检查 .env 中 {_ENV_KEY} 的格式。"
        # 文件可能已经手动设为目标值；即使跳过写盘，也让下一次模型调用使用已保存的名字。
        os.environ[_ENV_KEY] = value
        return receipt
