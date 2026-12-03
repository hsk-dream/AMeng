import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
from traceback import extract_tb


LOG_DIR = Path(__file__).resolve().parent / "data" / "logs"

def configure_logging(component: str) -> logging.Logger:
    """返回组件的 INFO 日志器，首次调用时配置终端输出和滚动文件。

    组件名用于生成日志器名称（如 ameng.policy）和文件名（如 policy.log）。
    """
    logger = logging.getLogger(f"ameng.{component}")
    # 同名日志器会被重复获取，复用处理器可避免一条日志被写入多次。
    if logger.handlers:
        return logger

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger.setLevel(logging.INFO)

    # 由组件自己的处理器输出，避免同一条日志再由父日志器打印。
    logger.propagate = False

    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    console = logging.StreamHandler()
    # 写入前按约 2 MiB 的阈值检查轮转，最多保留 5 份备份，限制长期运行的日志体积。
    file_handler = RotatingFileHandler(
        LOG_DIR / f"{component}.log",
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
    # 只取最后四个栈帧并缩短路径；无 traceback 的异常也能输出可读的占位位置。
    frames = extract_tb(exc.__traceback__)[-4:]
    where = " -> ".join(f"{Path(f.filename).name}:{f.lineno}" for f in frames)
    logger.error("%s | 异常=%s | 位置=%s", event, type(exc).__name__, where or "未知")
