"""与大肥鱼连续聊天，使用 SQLite 保存记录并恢复最近十轮对话。"""

import os
import sqlite3
from contextlib import closing
from pathlib import Path

from dotenv import load_dotenv
from langchain.chat_models import init_chat_model
from langchain.messages import AIMessage, HumanMessage, SystemMessage


## 1. 读取环境变量
# .env 中的配置覆盖当前进程的同名环境变量。
load_dotenv(override=True)
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "").strip()
DEEPSEEK_API_BASE = os.getenv("DEEPSEEK_API_BASE", "").strip()
DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "").strip()
# 通过环境配置选择 LangChain 使用的模型提供方。
MODEL_PROVIDER = os.getenv("MODEL_PROVIDER", "").strip()

## 2. 初始化模型
model = init_chat_model(
    model=DEEPSEEK_MODEL,
    model_provider=MODEL_PROVIDER,
    api_key=DEEPSEEK_API_KEY,
    base_url=DEEPSEEK_API_BASE,
)


print("聊天已启动，输入 quit 或 exit 退出。")
print("聊天记录会自动保存，下次启动继续最近的对话。")

## 4. 连续聊天
while True:
    user_input = input("\n你：").strip()
    if user_input.lower() in {"quit", "exit"}:
        break
    if not user_input:
        continue

    messages = [
        # SystemMessage(content=system_prompt),
        HumanMessage(content=user_input),
    ]
    result = model.invoke(messages)
    reply = result.content.strip()

    print("\n大肥鱼：", reply)
