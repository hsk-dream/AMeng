"""手动执行一次记忆处理流程，阶段独立提交，失败后仍尝试查询旧任务。"""

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from app_log import log_error

from .archive import run_archive
from .chunk_export import run_export
from .config import load_archive_config, load_export_config
from .hindsight_sync import run_sync_from_env
from .status import overall_status, sync_status


def now_text() -> str:
    return datetime.now(timezone(timedelta(hours=8))).isoformat()


@dataclass
class StageResult:
    """一次运行中的阶段结果；成功进度以数据库日志为准。"""

    status: str = "skipped"
    stats: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


@dataclass
class DreamResult:
    """只汇总本次调用，不新增另一套持久进度或计入历史已完成任务。"""

    started_at: str = field(default_factory=now_text)
    finished_at: str = ""
    status: str = "idle"
    stages: dict[str, StageResult] = field(default_factory=lambda: {
        name: StageResult() for name in ("archive", "export", "sync")
    })


async def run_dream_once(wait_seconds=60, retry_failed=False, logger=None) -> DreamResult:
    """执行一轮 Dream：归档、导出后发送与查询，不注册后台调度。

    参数按等待秒数、失败重试开关、日志器的顺序传入，也支持使用参数名。
    本地任一步失败便禁止本轮所有发送（包括旧 prepared 和显式重试），
    但仍独立查询已发送任务。配置也在各阶段才读取，远端配置问题不会阻塞
    本地成功提交。工作线程自己打开并关闭 SQLite 连接，不跨线程传连接。
    此处输出阶段进展和异常位置，最终状态、同步数量及返回的错误由 CLI 汇总。
    """
    logger = logger if logger is not None else logging.getLogger("ameng.dream")
    result = DreamResult()
    local_ok = True
    for name, load_config, action, count_key in (
        ("archive", load_archive_config, run_archive, "added_messages"),
        ("export", load_export_config, run_export, "chunk_count"),
    ):
        if not local_ok:
            logger.info("Dream %s：前序本地阶段失败，跳过", name)
            continue
        stage = result.stages[name]
        try:
            config = load_config()
            stage.stats = await asyncio.to_thread(action, config)
            stage.status = "completed" if stage.stats.get(count_key, 0) else "idle"
            logger.info("Dream %s：%s，%s=%s", name, stage.status,
                        count_key, stage.stats.get(count_key, 0))
        except Exception as error:
            # 第三方异常正文可能含聊天或密钥，只保留异常类型与安全栈位置。
            stage.status = "failed"
            stage.error = f"{name} 阶段失败：{type(error).__name__}"
            local_ok = False
            log_error(logger, f"Dream {name} 阶段失败", error)

    stage = result.stages["sync"]
    try:
        stage.stats = await run_sync_from_env(
            wait_seconds=wait_seconds,
            retry_failed=retry_failed if local_ok else False,
            allow_submit=local_ok,
        )
        stage.status = sync_status(stage.stats)
        if stage.stats.get("errors"):
            stage.error = "；".join(stage.stats["errors"])
        # 这里只报告阶段进展；同步数量和安全错误摘要由最终汇总输出一次。
        logger.info("Dream sync：阶段结束")
    except Exception as error:
        stage.status = "failed"
        stage.error = f"sync 阶段失败，旧任务恢复不可用：{type(error).__name__}"
        log_error(logger, "Dream 同步或旧任务恢复失败", error)

    result.status = overall_status(item.status for item in result.stages.values())
    result.finished_at = now_text()
    return result
