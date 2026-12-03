"""正式命令入口；解析帮助信息不读 .env、不打开数据库或网络连接。"""

import argparse
import asyncio
import math

from .status import exit_code, sync_status


def waiting_seconds(text: str) -> float:
    """排除负数和非有限值，确保轮询预算确实能够结束。"""
    value = float(text)
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError("等待秒数必须为有限的非负数。")
    return value


def export_date(text: str) -> str:
    from datetime import date

    try:
        parsed = date.fromisoformat(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError("日期格式应为 YYYY-MM-DD。") from error
    if parsed.isoformat() != text:
        raise argparse.ArgumentTypeError("日期格式应为 YYYY-MM-DD。")
    return text


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="阿梦：聊天归档、分块导出、Hindsight 同步与手动 Dream")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("archive", help="从最新 checkpoint 追加归档")
    commands.add_parser("export", help="从归档导出受影响批次的 chunk TXT")
    sync = commands.add_parser("sync", help="准备、提交并查询 Hindsight 入库任务")
    sync.add_argument("--date", type=export_date, help="限制导出日期，例如 2026-12-02；默认全部日期")
    dream = commands.add_parser("dream", help="执行一次归档、导出与同步")
    for command in (sync, dream):
        command.add_argument("--wait-seconds", type=waiting_seconds, default=60,
                             help="轮询等待秒数，默认 60；0 仍会提交新请求，然后只查询一轮")
        command.add_argument("--retry-failed", action="store_true",
                             help="显式重试服务器上已失败或取消的原任务")
    return parser


def show_sync(stats, logger) -> None:
    """两个入口共用的最终同步明细；返回的错误只在此处逐条输出。"""
    logger.info("本次新准备请求：%s 个；本次确认提交：%s 个；本次新完成：%s 个",
                stats["prepared_count"], stats["submitted_count"], stats["completed_count"])
    logger.info("当前范围任务状态：%s", stats["status_counts"] or "无任务")
    for error in stats.get("errors", []):
        logger.warning("%s", error)
    logger.info("completed 表示 retain 完成；尚未完成的任务下次继续查询。")


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    # 配置与日志只有实际执行命令时才初始化；各阶段及 SDK 按命令延迟导入。
    from dotenv import load_dotenv
    from app_log import configure_logging, log_error

    load_dotenv(override=True)
    logger = configure_logging("dream")
    try:
        if args.command == "archive":
            from .archive import run_archive
            from .config import load_archive_config

            stats = run_archive(load_archive_config())
            logger.info("本次新增归档消息：%s 条；新增批次：%s 个；累计归档：%s 条",
                        stats["added_messages"], stats["added_batches"], stats["total_messages"])
            logger.info("最近成功归档 checkpoint：%s", stats["last_checkpoint"] or "暂无归档日志")
            logger.info("归档数据库：%s", stats["archive_path"])
            return 0
        if args.command == "export":
            from .chunk_export import run_export
            from .config import load_export_config

            stats = run_export(load_export_config())
            logger.info("本次新增消息：%s 条；读取完整批次：%s 个、%s 条；生成 chunk：%s 个",
                        stats["new_message_count"], stats["exported_batch_count"],
                        stats["exported_message_count"], stats["chunk_count"])
            logger.info("字符上限：%s；最大实际字符数：%s；成功导出日志：%s",
                        stats["max_chunk_chars"], stats["largest_chunk_chars"], stats["export_id"])
            for item in stats["files"]:
                logger.info("%s（%s 字符）", item["path"], item["char_count"])
            if not stats["files"]:
                logger.info("没有新增消息，本次未生成文件或成功导出日志。")
            return 0
        if args.command == "sync":
            from .hindsight_sync import run_sync_from_env

            stats = asyncio.run(run_sync_from_env(
                export_day=args.date, wait_seconds=args.wait_seconds, retry_failed=args.retry_failed,
            ))
            status = sync_status(stats)
            logger.info("同步本轮结果：%s", status)
            show_sync(stats, logger)
            return exit_code(status)

        from .dream import run_dream_once

        result = asyncio.run(run_dream_once(wait_seconds=args.wait_seconds,
                                           retry_failed=args.retry_failed, logger=logger))
        # Dream 已输出阶段进展与异常位置，这里不再逐阶段重放状态和错误。
        logger.info("Dream 本轮结束：%s", result.status)
        logger.info("运行时间：%s 至 %s", result.started_at, result.finished_at)
        if result.stages["sync"].stats:
            show_sync(result.stages["sync"].stats, logger)
        return exit_code(result.status)
    except Exception as error:
        log_error(logger, f"memory {args.command} 执行失败", error)
        logger.error("命令失败；请核对所选阶段的配置、数据库位置及日志中的异常位置。")
        return exit_code("failed")
