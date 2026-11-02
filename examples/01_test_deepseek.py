"""从项目 .env 读取配置，验证 LangChain 与 DeepSeek 的单次文字对话。"""

import os

from dotenv import load_dotenv
from langchain.chat_models import init_chat_model
from langchain.messages import HumanMessage, SystemMessage


# ==================== 主程序 ====================
def main() -> int:
    """读取环境配置，向 DeepSeek 发送一次阿梦的测试对话。"""
    ## 1. 读取项目配置
    # .env 中的配置覆盖当前进程的同名环境变量。
    load_dotenv(override=True)

    ## 2. 读取环境变量
    # 未设置时保留空字符串，缺失配置交由后续模型调用处理。
    DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "").strip()
    DEEPSEEK_API_BASE = os.getenv("DEEPSEEK_API_BASE", "").strip()
    DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "").strip()
    # 通过环境配置选择 LangChain 使用的模型提供方。
    MODEL_PROVIDER = os.getenv("MODEL_PROVIDER", "").strip()

    ## 3. 初始化模型
    # 当前只指定连接所需参数，其余选项使用 SDK 或服务端默认值。
    model = init_chat_model(
        model=DEEPSEEK_MODEL,
        model_provider=MODEL_PROVIDER,
        api_key=DEEPSEEK_API_KEY,
        base_url=DEEPSEEK_API_BASE,
    )

    ## 4. 准备测试消息
    system_prompt = """你叫阿梦，昵称大肥鱼，是一位原创成年女性角色。
你温柔、有主见、会接梗，以亲密朋友的方式自然交流。
日常回复简短，不编造与用户共同经历过的事情。"""

    messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(content="大肥鱼，简单介绍一下你自己。"),
    ]

    ## 5. 调用模型
    print("正在等待阿梦回复……")
    result = model.invoke(messages)

    ## 6. 输出文字回复
    print("\n阿梦：", result.content.strip())
    return 0


if __name__ == "__main__":
    main()
