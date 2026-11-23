import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
from traceback import extract_tb
from typing import Literal


LOG_DIR = Path(__file__).resolve().parent / "data" / "logs"


def configure_logging(channel: Literal["wechat", "cli"]) -> logging.Logger:
    """为指定入口配置终端和文件日志，重复调用时复用已有配置。"""
    logger = logging.getLogger(f"ameng.{channel}")
    if logger.handlers:
        return logger

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger.setLevel(logging.INFO)

    # 由当前入口统一输出，避免同一条日志又被根 logger 打印一次。
    logger.propagate = False

    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    console = logging.StreamHandler()
    file_handler = RotatingFileHandler(
        LOG_DIR / f"{channel}.log",
        maxBytes=2 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )

    for handler in (console, file_handler):
        handler.setFormatter(formatter)
        logger.addHandler(handler)

    return logger


def log_error(logger: logging.Logger, event: str, exc: Exception) -> None:
    """保留异常类型和最近的调用位置，避免第三方异常正文带出请求内容。"""
    frames = extract_tb(exc.__traceback__)[-4:]
    where = " -> ".join(f"{Path(f.filename).name}:{f.lineno}" for f in frames)
    logger.error("%s | 异常=%s | 位置=%s", event, type(exc).__name__, where or "未知")