"""通过 python -m memory 调用正式命令入口。"""

from .cli import main


if __name__ == "__main__":
    raise SystemExit(main())
