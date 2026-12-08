"""从本机启动聊天助手的 FastAPI 服务。"""

import uvicorn


def main() -> None:
    # 单进程管理聊天通道，避免为同一机器人打开多个网关连接。
    uvicorn.run("web_api:app", host="127.0.0.1", port=8000, workers=1)


if __name__ == "__main__":
    main()
