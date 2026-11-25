
import os

import torch
from langchain_huggingface import HuggingFaceEmbeddings
from functools import lru_cache

def get_embeddings_model(cache_folder:str, model_name:str, prompt:str="Instruct: 根据问题获取算命相关的内容。\nQuery:"):
    """按模型名称和缓存目录创建嵌入模型，供建库和检索共同使用。

    prompt 是查询侧的检索指令。建库和检索需要使用同一模型，向量才能直接比较。
    """
    # 优先使用可用的 CUDA 设备，没有 CUDA 时仍可在 CPU 上编码。
    device = "cuda" if torch.cuda.is_available() else "cpu"
    print(f"正在使用 {device} 加载嵌入模型")
    return HuggingFaceEmbeddings(
        model_name=model_name,
        cache_folder=cache_folder,
        model_kwargs={"device": device},
        # 文档和查询使用相同的归一化设置，保持相似度比较一致。
        encode_kwargs={"normalize_embeddings": True, "batch_size": 4},
        # 只为问题附加任务说明，引导模型查找资料。文档仍按原文编码。
        query_encode_kwargs={
            "normalize_embeddings": True,
            "prompt": prompt,
        },
    )

@lru_cache(maxsize=1)
def get_embeddings_model_default():
    """从 .env 读取默认模型和缓存目录，并在同一进程中复用模型实例。"""
    from dotenv import dotenv_values
    file_values = dotenv_values(encoding="utf-8-sig")

    return get_embeddings_model(file_values["SENTENCE_TRANSFORMERS_HOME"], file_values["EMBEDDING_MODEL"])
    

if __name__ == "__main__":
    # 独立运行时验证配置指定的模型能否加载。
    get_embeddings_model_default()