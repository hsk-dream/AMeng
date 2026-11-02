"""与大肥鱼连续聊天，使用 SQLite 保存记录并恢复最近十轮对话。"""

import os
import sqlite3
from contextlib import closing
from pathlib import Path

from dotenv import load_dotenv
from langchain.chat_models import init_chat_model
from langchain.messages import AIMessage, HumanMessage, SystemMessage


# 第一版只有一个会话，重启后沿用这个标识继续聊天。
SESSION_ID = "ameng"


def init_database(connection: sqlite3.Connection) -> None:
    """首次运行创建消息表，再次启动保留已有记录。"""
    # 时间按 SQLite 默认的 UTC 保存；读取顺序以自增编号为准。
    connection.execute("""
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY,
            session_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    connection.commit()


def load_history(connection: sqlite3.Connection, session_id: str):
    """读取当前会话最近十轮，转换成按时间正序排列的 LangChain 消息。"""
    # 一轮包含 user 和 assistant 两条消息；先取最新二十条，再反转顺序。
    rows = connection.execute(
        """
        SELECT role, content FROM messages
        WHERE session_id = ?
        ORDER BY id DESC
        LIMIT 20
        """,
        (session_id,),
    ).fetchall()

    history = []
    for role, content in reversed(rows):
        if role == "user":
            history.append(HumanMessage(content=content))
        else:
            history.append(AIMessage(content=content))
    return history


def save_turn(
    connection: sqlite3.Connection,
    session_id: str,
    user_text: str,
    assistant_text: str,
) -> None:
    """将一次成功的对话成对保存，避免只留下半轮消息。"""
    # 同一个事务内写入两条消息，成功时提交，任意一条写入失败时整轮回滚。
    # 参数占位符使中文、引号等聊天内容可以原样保存。
    with connection:
        connection.executemany(
            "INSERT INTO messages (session_id, role, content) VALUES (?, ?, ?)",
            [
                (session_id, "user", user_text),
                (session_id, "assistant", assistant_text),
            ],
        )


# ==================== 主程序 ====================
def main() -> None:
    ## 1. 读取环境变量
    # .env 中的配置覆盖当前进程的同名环境变量。
    load_dotenv(override=True)
    DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "").strip()
    DEEPSEEK_API_BASE = os.getenv("DEEPSEEK_API_BASE", "").strip()
    DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "").strip()
    # 通过环境配置选择 LangChain 使用的模型提供方。
    MODEL_PROVIDER = os.getenv("MODEL_PROVIDER", "").strip()

    # 数据库相对目录以 .env 中配置的项目绝对路径为基准。
    PROJECT_ROOT = Path(os.getenv("AMENG_PROJECT_ROOT", ""))
    DB_DIR = (PROJECT_ROOT / os.getenv("AMENG_DB_DIR", "data")).resolve()
    DB_PATH = DB_DIR / "ameng.db"

    ## 2. 初始化模型
    model = init_chat_model(
        model=DEEPSEEK_MODEL,
        model_provider=MODEL_PROVIDER,
        api_key=DEEPSEEK_API_KEY,
        base_url=DEEPSEEK_API_BASE,
    )

    system_prompt = """你叫阿梦，昵称大肥鱼，是一位原创成年女性角色。
你温柔、有主见、会接梗，以亲密朋友的方式自然交流。
日常回复简短，不编造与用户共同经历过的事情。"""

    ## 3. 打开数据库
    # SQLite 会创建数据库文件，但不会创建父目录；已有目录和聊天记录会保留。
    DB_DIR.mkdir(parents=True, exist_ok=True)
    # closing 在退出聊天或调用中断时关闭连接，不改变异常的正常抛出方式。
    with closing(sqlite3.connect(DB_PATH)) as connection:
        init_database(connection)
        print("大肥鱼的聊天已启动，输入 quit 或 exit 退出。")
        print("聊天记录会自动保存，下次启动继续最近的对话。")

        ## 4. 连续聊天
        while True:
            user_input = input("\n你：").strip()
            if user_input.lower() in {"quit", "exit"}:
                break
            if not user_input:
                continue

            # 先读取已保存的历史，再加入本次输入，避免同一条消息重复出现。
            history = load_history(connection, SESSION_ID)
            messages = [
                SystemMessage(content=system_prompt),
                *history,
                HumanMessage(content=user_input),
            ]
            result = model.invoke(messages)
            reply = result.content.strip()

            ## 5. 保存本轮并显示回复
            # 仅在模型成功回复后写入，调用失败不会留下只有用户输入的记录。
            save_turn(connection, SESSION_ID, user_input, reply)
            print("\n大肥鱼：", reply)


if __name__ == "__main__":
    main()
