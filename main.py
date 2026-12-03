"""从本机启动阿梦的 FastAPI 服务。"""

import uvicorn


def main() -> None:
    # 单进程管理微信登录，让 Web 和微信共用同一份会话及资料缓存。
    uvicorn.run("web_api:app", host="127.0.0.1", port=8000, workers=1)


if __name__ == "__main__":
    main()
