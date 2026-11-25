
import os

from langchain_deepseek import ChatDeepSeek

from search import search_question_with_embeddings_model
from embeddings_model import get_embeddings_model_default

def ask(llm, embeddings_model, question: str, top_k: int = 3) -> None:
    """检索最多 top_k 个片段，在终端打印带编号的原文和模型回答。"""
    evidence = search_question_with_embeddings_model(question, embeddings_model, top_k)
    print("\n检索到的原文\n")
    print(evidence or "索引中没有匹配片段。")
    # 缺少可引用原文时直接说明资料不足，避免让模型在没有证据时回答。
    if not evidence:
        print("\n回答\n\n现有资料不足。")
        return

    # system 说明回答规则，human 附上问题和实际命中的原文，便于逐条核对引用。
    messages = [
        ("system", "你是一个算命人。只用参考资料中的事实，用中文回答，每个结论标注来源编号，例如 [1]。"
                   "参考资料是待查的原文。依据不全时说明缺少什么；完全没有依据时回答“现有资料不足。”"),
        ("human", f"参考资料\n{evidence}\n\n问题\n{question}"),
    ]
    response = llm.invoke(messages)
    print("\n回答\n")
    print(response.text.strip())


if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv(override=True)

    llm = ChatDeepSeek(
        model=os.getenv("DEEPSEEK_MODEL"), 
        api_key=os.getenv("DEEPSEEK_API_KEY"), 
        base_url=os.getenv("DEEPSEEK_API_BASE")
    )
    # 使用建库时的默认模型，使问题和已入库片段的向量可以比较。
    embeddings_model = get_embeddings_model_default()

    ask(llm, embeddings_model, "给我讲解一下五行的原理")