
from contextlib import closing
import os
from pathlib import Path

from langchain_qdrant import QdrantVectorStore
from qdrant_client import QdrantClient

from langchain.embeddings import Embeddings

if __package__:
    # 主程序把本文件作为包模块导入，从同一个包加载嵌入模型。
    from .embeddings_model import get_embeddings_model_default
else:
    # 直接运行脚本时没有包上下文，从脚本所在目录加载嵌入模型。
    from embeddings_model import get_embeddings_model_default
    
from dotenv import dotenv_values
file_values = dotenv_values(encoding="utf-8-sig")


def search(question: str, embeddings_model:Embeddings, qdrant_url:str, qdrant_collection:str, top_k:int=3) -> str:
    """在指定 Qdrant 集合中检索最相近的 top_k 个片段，返回带出处的原文。

    检索使用与建库相同的嵌入模型。集合缺失时抛出异常，已有集合为空时返回空串。
    """
    # 用上下文管理器关闭查询客户端，检索失败时连接也会释放。
    with closing(QdrantClient(url=qdrant_url)) as client:
        if not client.collection_exists(qdrant_collection):
            raise ValueError(f"找不到{qdrant_collection}集合，请确定当前数据库已保存数据。")
        if client.count(collection_name=qdrant_collection).count == 0:
            return ""

        # 检索封装先用嵌入模型将问题编码，再交给 Qdrant 按向量相似度排序。
        store = QdrantVectorStore(
            client=client, collection_name=qdrant_collection, embedding=embeddings_model
        )
        documents = store.similarity_search(question, k=top_k)

    # [1] 是本次检索的排名；片段号来自建库时保存的 metadata。
    passages = []
    for rank, doc in enumerate(documents, start=1):
        source = doc.metadata["source"]
        chunk = doc.metadata["chunk"]
        passages.append(f"[{rank}] {source} · 片段 {chunk}\n{doc.page_content}")
    return "\n\n".join(passages)


def search_question(question: str, top_k: int = 3) -> str:
    """使用默认嵌入模型和配置中的集合检索，为聊天工具返回带出处的原文。"""
    embeddings_model = get_embeddings_model_default()
    return search(question, embeddings_model, file_values["QDRANT_URL"], file_values["QDRANT_COLLECTION"], top_k)

def search_question_with_embeddings_model(question: str, embeddings_model:Embeddings, top_k: int = 3) -> str:
    """使用调用方提供的嵌入模型，在配置中的集合检索并返回带出处的原文。"""
    return search(question, embeddings_model, file_values["QDRANT_URL"], file_values["QDRANT_COLLECTION"], top_k)

if __name__ == "__main__":
    print(search_question("龙年为什么排第5？"))
