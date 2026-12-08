"""根据当前阶段从环境读取配置，由命令入口负责加载 .env。"""

import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from langgraph.store.sqlite import SqliteStore

from chat.session import make_checkpoint_thread_id
from chat.user_profile import UserProfile


@dataclass(frozen=True)
class ArchiveConfig:
    source_path: Path
    archive_path: Path
    checkpoint_thread_id: str
    gap_minutes: int = 60


@dataclass(frozen=True)
class ExportConfig:
    archive_path: Path
    output_root: Path
    checkpoint_thread_id: str
    max_chars: int


@dataclass(frozen=True)
class SyncConfig:
    archive_path: Path
    output_root: Path
    checkpoint_thread_id: str
    server_url: str
    bank_id: str


def _archive_path(project_root: Path) -> Path:
    """用项目根目录、归档子目录和数据库文件名拼出归档 SQLite 的绝对路径。"""
    return (
        project_root / os.getenv("AMENG_CHAT_ARCHIVE_DIR") / os.getenv("AMENG_CHAT_DB_NAME")
    ).resolve()


def _max_chars() -> int:
    """读取 MAX_CHUNK_CHARS，作为 TXT 和入库文本每片的字符上限。值必须是正整数。"""
    # 必须在选择积压任务前检查，不能依赖“有新文本才调用”的分块算法校验。
    value = int(os.getenv("MAX_CHUNK_CHARS"))
    if value <= 0:
        raise ValueError("MAX_CHUNK_CHARS 必须大于 0。")
    return value


def load_archive_config() -> ArchiveConfig:
    """读取聊天快照库、归档库、本人会话 ID 和分批间隔（分钟）。两份库若指向同一文件就报错。"""
    project_root = Path(os.getenv("AMENG_PROJECT_ROOT"))
    source_path = (
        project_root / os.getenv("AMENG_DB_DIR") / os.getenv("AMENG_CHECKPOINT_DB_NAME")
    ).resolve()
    archive_path = _archive_path(project_root)
    if source_path == archive_path:
        raise ValueError("归档数据库不能与原始 checkpoint 数据库相同。")
    return ArchiveConfig(
        source_path=source_path,
        archive_path=archive_path,
        checkpoint_thread_id=make_checkpoint_thread_id(os.getenv("USER")),
        gap_minutes=int(os.getenv("AMENG_CHAT_BATCH_GAP_MINUTES", "60")),
    )


def load_export_config() -> ExportConfig:
    """返回本人会话导出 TXT 所需的归档库、输出目录和每片字符上限。"""
    project_root = Path(os.getenv("AMENG_PROJECT_ROOT"))
    return ExportConfig(
        archive_path=_archive_path(project_root),
        output_root=(project_root / os.getenv("AMENG_CHAT_EXPORT_DIR")).resolve(),
        checkpoint_thread_id=make_checkpoint_thread_id(os.getenv("USER")),
        max_chars=_max_chars(),
    )


def load_hindsight_target() -> tuple[str, str]:
    """按顺序返回 Hindsight 服务地址和记忆库 ID，供服务启动时绑定目标，或供离线命令读取。"""
    server_url = (os.getenv("HINDSIGHT_BASE_URL") or "").strip().rstrip("/")
    return server_url, os.getenv("HINDSIGHT_BANK_ID") or ""


def load_sync_config(*, hindsight_target: tuple[str, str] | None = None) -> SyncConfig:
    """上传直接读 TXT，不再需要分片长度或另一份冻结正文。"""
    root = Path(os.getenv("AMENG_PROJECT_ROOT"))
    server, bank = hindsight_target if hindsight_target is not None else load_hindsight_target()
    return SyncConfig(_archive_path(root), (root / os.getenv("AMENG_CHAT_EXPORT_DIR")).resolve(),
                      make_checkpoint_thread_id(os.getenv("USER")), server.strip().rstrip("/"), bank.strip())


def load_offline_profile() -> UserProfile:
    """离线上传没有在线助手实例，从当前用户的 SQLite 资料库只读加载一次。首次使用时允许资料尚未创建。"""
    profile = UserProfile(user_id=os.environ["USER"])
    if db_name := os.getenv("AMENG_MEMORY_DB_NAME"):
        path = (Path(os.environ["AMENG_PROJECT_ROOT"]) / os.environ["AMENG_DB_DIR"] / db_name).resolve()
        if path.is_file():
            with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
                profile.load_from_store(SqliteStore(db))
    return profile


def archive_location() -> tuple[Path, str]:
    """只读归档位置和会话 ID，离线导出和上传无需加载 checkpoint 配置。"""
    return _archive_path(Path(os.getenv("AMENG_PROJECT_ROOT"))), make_checkpoint_thread_id(os.getenv("USER"))
