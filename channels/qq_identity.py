"""单独运行 python -m channels.qq_identity，在本机查看自己的 QQ 私聊用户标识。"""

import asyncio
import os
import secrets
from contextlib import aclosing

from dotenv import load_dotenv

from channels.qq import qq_client, qq_messages


async def show_identity(app_id: str, app_secret: str) -> None:
    # 用本次生成的随机口令匹配私聊，避免把其他来信者的标识误认为自己的。
    command = secrets.token_hex(5)
    print(f"等终端显示“QQ 网关已就绪”后，私聊机器人发送 {command}", flush=True)
    # 首次绑定时还没有主人的 OpenID，独立查询命令只接收带本次口令的私聊。
    async with (
        qq_client(app_id, app_secret) as api,
        aclosing(qq_messages(api, accept_private_message=lambda event: event.content == command)) as messages,
    ):
        async for event in messages:
            print(f"user_openid={event.user_id}", flush=True)
            return


if __name__ == "__main__":
    load_dotenv(override=True)
    asyncio.run(show_identity(os.environ["QQ_BOT_APP_ID"], os.environ["QQ_BOT_APP_SECRET"]))
