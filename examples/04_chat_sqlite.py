"""使用 LangChain Agent 和 SqliteSaver 保存、恢复大肥鱼的聊天记忆。"""

import os
from pathlib import Path

from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain.chat_models import init_chat_model
from langchain.messages import HumanMessage
from langgraph.checkpoint.sqlite import SqliteSaver


def main() -> None:
    ## 1. 读取环境变量
    # .env 中的配置覆盖当前进程的同名环境变量。
    load_dotenv(override=True)
    DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "").strip()
    DEEPSEEK_API_BASE = os.getenv("DEEPSEEK_API_BASE", "").strip()
    DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "").strip()
    MODEL_PROVIDER = os.getenv("MODEL_PROVIDER", "").strip()

    # 数据库相对目录以 .env 中配置的项目绝对路径为基准。
    PROJECT_ROOT = Path(os.getenv("AMENG_PROJECT_ROOT", ""))
    DB_DIR = (PROJECT_ROOT / os.getenv("AMENG_DB_DIR", "data")).resolve()
    DB_PATH = DB_DIR / "ameng_checkpoints.db"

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

    ## 3. 创建带持久记忆的 Agent
    # 检查点数据库独立保存；创建父目录不会清空已有会话。
    DB_DIR.mkdir(parents=True, exist_ok=True)
    # SqliteSaver 自动保存和恢复会话状态，退出 with 后关闭数据库连接。
    with SqliteSaver.from_conn_string(str(DB_PATH)) as checkpointer:
        agent = create_agent(
            model=model,
            tools=[],
            system_prompt=system_prompt,
            checkpointer=checkpointer,
        )

        # 重启后继续使用同一 thread_id；换一个标识会开始另一段会话。
        config = {"configurable": {"thread_id": "ameng"}}

        print("大肥鱼的聊天已启动，输入 quit 或 exit 退出。")
        print("会话自动保存，重新运行后可以继续聊天。")

        ## 4. 连续聊天
        while True:
            user_input = input("\n你：").strip()
            if user_input.lower() in {"quit", "exit"}:
                break
            if not user_input:
                continue

            # 每次只传本轮输入，Agent 会恢复历史；本示例暂不裁剪历史消息。
            result = agent.invoke(
                {"messages": [HumanMessage(content=user_input)]},
                config=config,
            )

            ## 5. 输出本轮回复
            print("\n大肥鱼：", result["messages"][-1].content)


if __name__ == "__main__":
    main()
