
from contextlib import closing
import os
from pathlib import Path

from langchain_qdrant import QdrantVectorStore
from qdrant_client import QdrantClient

from langchain.embeddings import Embeddings

if __package__:
    # bot 通过 RAG.search 导入时，从同一包中加载模型。
    from .embeddings_model import get_embeddings_model_default
else:
    # 保留直接运行 python bot/RAG/search.py 的用法。
    from embeddings_model import get_embeddings_model_default
    
from dotenv import dotenv_values
file_values = dotenv_values(encoding="utf-8-sig")


def search(question: str, embeddings_model:Embeddings, qdrant_url:str, qdrant_collection:str, top_k:int=3) -> str:
    """返回带来源编号的原文。ask.py 会把同一段文字交给聊天模型。"""
    with closing(QdrantClient(url=qdrant_url)) as client:
        if not client.collection_exists(qdrant_collection):
            raise ValueError(f"找不到{qdrant_collection}集合，请确定当前数据库已保存数据。")
        if client.count(collection_name=qdrant_collection).count == 0:
            return ""

        # 和建库使用相同的 Qwen。similarity_search 会编码问题，再取回最相近的片段。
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
    """
    查询问题，使用默认embeddings模型和数据库集合
    """
    embeddings_model = get_embeddings_model_default()
    return search(question, embeddings_model, file_values["QDRANT_URL"], file_values["QDRANT_COLLECTION"], top_k)

def search_question_with_embeddings_model(question: str, embeddings_model:Embeddings, top_k: int = 3) -> str:
    """
    查询问题，使用默认数据库集合，指定embeddings模型
    """
    return search(question, embeddings_model, file_values["QDRANT_URL"], file_values["QDRANT_COLLECTION"], top_k)

if __name__ == "__main__":
    print(search_question("龙年为什么排第5？"))
