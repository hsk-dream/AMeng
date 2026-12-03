"""根据当前阶段从环境读取配置，由命令入口负责加载 .env。"""

import os
from dataclasses import dataclass
from pathlib import Path

from chat.session import make_checkpoint_thread_id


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
    output_root: Path | None
    checkpoint_thread_id: str
    server_url: str
    bank_id: str
    max_chars: int | None


def _archive_path(project_root: Path) -> Path:
    return (
        project_root / os.getenv("AMENG_CHAT_ARCHIVE_DIR") / os.getenv("AMENG_CHAT_DB_NAME")
    ).resolve()


def _max_chars() -> int:
    # 必须在选择积压任务前检查，不能依赖“有新文本才调用”的分块算法校验。
    value = int(os.getenv("MAX_CHUNK_CHARS"))
    if value <= 0:
        raise ValueError("MAX_CHUNK_CHARS 必须大于 0。")
    return value


def load_archive_config() -> ArchiveConfig:
    """归档阶段只需要原始库、归档库和批次间隔。"""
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
    """导出阶段从归档库读取消息，使用独立的 TXT 输出目录。"""
    project_root = Path(os.getenv("AMENG_PROJECT_ROOT"))
    return ExportConfig(
        archive_path=_archive_path(project_root),
        output_root=(project_root / os.getenv("AMENG_CHAT_EXPORT_DIR")).resolve(),
        checkpoint_thread_id=make_checkpoint_thread_id(os.getenv("USER")),
        max_chars=_max_chars(),
    )


def load_sync_config(*, query_only: bool = False) -> SyncConfig:
    """加载入库目标与所需的本地配置，纯查询时可独立恢复旧任务。"""
    project_root = Path(os.getenv("AMENG_PROJECT_ROOT"))
    output_root = None
    max_chars = None
    if not query_only:
        output_root = (project_root / os.getenv("AMENG_CHAT_EXPORT_DIR")).resolve()
        max_chars = _max_chars()

    server_url = (os.getenv("HINDSIGHT_BASE_URL") or "").strip().rstrip("/")
    bank_id = os.getenv("HINDSIGHT_BANK_ID")
    # 空目标会使 SQL 范围查询得不到任何旧任务，必须报告配置失败而非“没有待办”。
    if not server_url or not bank_id or not bank_id.strip():
        raise ValueError("HINDSIGHT_BASE_URL 和 HINDSIGHT_BANK_ID 必须非空。")

    # 查询只依赖归档里的既有上传记录，导出目录或字符上限配置坏了也能继续。
    return SyncConfig(
        archive_path=_archive_path(project_root),
        output_root=output_root,
        checkpoint_thread_id=make_checkpoint_thread_id(os.getenv("USER")),
        server_url=server_url,
        bank_id=bank_id,
        max_chars=max_chars,
    )
