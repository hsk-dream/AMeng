
import os

import torch
from langchain_huggingface import HuggingFaceEmbeddings
from functools import lru_cache

## 获取embedding模型
def get_embeddings_model(cache_folder:str, model_name:str, prompt:str="Instruct: 根据问题获取算命相关的内容。\nQuery:"):
    """建库和检索共用同一个 Qwen 模型，才能比较问题与原文的向量。"""
    device = "cuda" if torch.cuda.is_available() else "cpu"
    print(f"正在使用 {device} 加载嵌入模型")
    return HuggingFaceEmbeddings(
        model_name=model_name,
        cache_folder=cache_folder,
        model_kwargs={"device": device},
        encode_kwargs={"normalize_embeddings": True, "batch_size": 4},
        # 文档按原文编码，问题额外带上检索任务说明。
        query_encode_kwargs={
            "normalize_embeddings": True,
            "prompt": prompt,
        },
    )

@lru_cache(maxsize=1)
def get_embeddings_model_default():
    """
    获取默认embeddings模型
    """
    from dotenv import dotenv_values
    file_values = dotenv_values(encoding="utf-8-sig")

    return get_embeddings_model(file_values["SENTENCE_TRANSFORMERS_HOME"], file_values["EMBEDDING_MODEL"])
    

if __name__ == "__main__":
    get_embeddings_model_default()