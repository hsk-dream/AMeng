"""共用的运行状态判断与退出码；只计算结果，不读取配置或执行任务。"""

from collections.abc import Iterable


def sync_status(stats: dict) -> str:
    """把本轮动作与剩余任务状态分开，查询暂时失败不等于远端任务失败。"""
    counts = stats["status_counts"]
    if stats.get("phase_failed") or counts.get("failed", 0) or counts.get("cancelled", 0):
        return "failed"
    if counts.get("unknown", 0) or counts.get("submitting", 0):
        return "needs_review"
    if counts.get("prepared", 0) or counts.get("submitted", 0):
        return "pending"
    if any(stats.get(key, 0) for key in ("prepared_count", "submitted_count", "completed_count")):
        return "completed"
    return "idle"


def overall_status(statuses: Iterable[str]) -> str:
    """合并各阶段状态，本地失败不能被旧任务查询成功掩盖。"""
    states = set(statuses)
    # 待核对优先于普通等待；只有 idle/skipped 的阶段不代表本轮完成了新工作。
    return next((state for state in ("failed", "needs_review", "pending", "completed")
                 if state in states), "idle")


def exit_code(status: str) -> int:
    """失败返回 1、待核对返回 2；正常完成、无待办及等待中均返回 0。"""
    # pending 的 0 表示命令正常结束，不表示服务器上的任务已经全部完成。
    return {"failed": 1, "needs_review": 2}.get(status, 0)
