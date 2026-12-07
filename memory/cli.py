"""从项目根目录执行归档、切片、上传或完整 Dream。"""

import argparse
import asyncio



def main(argv=None) -> int:
    """运行一个离线入口。完整 Dream 到所有 TXT 确认入库为止，摘要留给在线服务。"""
    parser = argparse.ArgumentParser(description="阿梦长期记忆")
    parser.add_argument("command", choices=("archive", "export", "sync", "dream"),
                        help="归档消息、生成 TXT、上传 TXT 或按顺序执行三步")
    args = parser.parse_args(argv)
    from dotenv import load_dotenv
    from app_log import configure_logging, log_error

    load_dotenv(override=True)
    logger = configure_logging("dream")
    from memory.dream.pipeline import DreamBusy, run_memory

    try:
        command = "upload" if args.command == "sync" else args.command
        run = asyncio.run(run_memory(command))
        if run.summary_status == "skipped":
            logger.info("运行 %s 已暂缓，快照仍在处理或已被越过，稍后可重新运行。", run.id)
            return 2
        logger.info("运行 %s 完成，固定快照 %s，保护末批 %s", run.id, run.checkpoint_id, run.protected_batch)
    except DreamBusy as exc:
        logger.info("%s", exc)
        return 1
    except Exception as exc:
        log_error(logger, f"memory {args.command} 失败", exc)
        return 1
    return 0
