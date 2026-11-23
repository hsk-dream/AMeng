import json
import hashlib
from contextlib import closing
import os
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from langchain.embeddings import Embeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter
from langchain_core.documents import Document

from qdrant_client import QdrantClient, models
from langchain_qdrant import QdrantVectorStore

from rich import print as rprint

from embeddings_model import get_embeddings_model_default


VECTOR_SIZE = 1024
BATCH_SIZE = 64

# 保留已有切分规则，确保未修改的原文能生成原来的片段和 ID。
SPLITTER = RecursiveCharacterTextSplitter(
    chunk_size=180,
    chunk_overlap=32,
    keep_separator="end",
    separators=["\n\n", "\n", "。", "！", "？", "；", "，", " ", ""],
)


## 获取文本内容
def get_text_str_from_text(text_path:Path) -> str:
    """读取生肖顺序的原始资料，返回全文供后续切分。"""
    return text_path.read_text(encoding="utf-8-sig")

## 拆分chunk
def split_txt(txt_str:str, source_name:str) -> list[Document]:
    chunks = []
    
    passages = SPLITTER.split_text(txt_str)
    print(f"{source_name} → {len(passages)} 个片段")
    for number, text in enumerate(passages, start=1):
        # 同一文件的同一片段号，每次运行都会得到相同的 UUID。
        point_id = str(uuid5(NAMESPACE_URL, f"{source_name}#{number}"))

        chunks.append(Document(
            id=point_id,
            page_content=text,
            metadata={"source": source_name, "chunk": number},
        ))
    return chunks

def check_completed(result: models.UpdateResult, action: str) -> None:
    """Qdrant 等待超时可能返回状态；收到完成确认后才能执行后续清理。"""
    if result.status != models.UpdateStatus.COMPLETED:
        raise RuntimeError(
            f"{action}未确认完成（{result.status}），请用同一份原文重跑"
        )
    
def read_old_chunks(client: QdrantClient, collection: str, source: str) -> dict:
    """只读取当前来源的旧正文和片段号，比较时无需下载向量。"""
    source_filter = models.Filter(
        must=[
            models.FieldCondition(
                key="metadata.source",
                match=models.MatchValue(value=source),
            )
        ]
    )

    old_chunk_state_by_id = {}
    offset = None
    while True:
        ## 翻页阅读所有数据库中当前来源的数据
        points, offset = client.scroll(
            collection_name=collection,
            scroll_filter=source_filter,
            offset=offset,
            limit=100,
            with_payload=["page_content", "metadata"],
            with_vectors=False,
        )

        for point in points:
            payload = point.payload or {}
            metadata = payload.get("metadata")
            if isinstance(metadata, dict) and metadata.get("source") == source:
                old_chunk_state_by_id[point.id] = (payload.get("page_content"), metadata.get("chunk"))

        if offset is None:
            return old_chunk_state_by_id

## 将数据写入向量数据库
def build_index(client: QdrantClient, collection:str, source: str, chunks:list[Document], embeddings_model:Embeddings):
    """
    用模型名、原文及出处标识这版资料。同一份手册重复建库时可直接复用向量。

    Args:
        client: 
        qdrant_collection: 集合名字
        chunks: 切分后的Document
        model_name: 模型名字
    """
    # 集合检查是否正常
    if client.collection_exists(collection):
        config = client.get_collection(collection).config.params.vectors
        if (
            not isinstance(config, models.VectorParams)
            or config.size != VECTOR_SIZE
            or config.distance != models.Distance.COSINE
        ):
            raise ValueError(
                f"集合 {collection} 需要 {VECTOR_SIZE} 维、Cosine 的默认向量"
            )

    elif chunks:
        client.create_collection(
            collection_name=collection,
            vectors_config=models.VectorParams(
                size=VECTOR_SIZE,
                distance=models.Distance.COSINE,
            ),
        )
    else:
        # 集合还不存在，当前文件也是空的，无需创建集合。
        return 0, 0, 0

    old_chunk_state_by_id = read_old_chunks(client, collection, source)
    current_ids = set()
    changed = []

    for doc in chunks:
        if not doc.id or doc.id in current_ids or doc.metadata.get("source") != source:
            raise ValueError(f"片段 ID 重复、缺失或来源不一致：{source}")

        current_ids.add(doc.id)
        # 按 ID 比较已入库的正文和片段编号，只收集新增或变动的片段。
        if old_chunk_state_by_id.get(doc.id) != (doc.page_content, doc.metadata["chunk"]):
            changed.append(doc)

    # 只有新增或变化的正文才计算向量。完全相同的文件重跑时不会调用。
    for start in range(0, len(changed), BATCH_SIZE):
        batch = changed[start:start + BATCH_SIZE]
        vectors = embeddings_model.embed_documents([doc.page_content for doc in batch])

        if len(vectors) != len(batch) or any(len(v) != VECTOR_SIZE for v in vectors):
            raise ValueError("嵌入模型返回的向量数量或维度不正确")

        # 保留现有检索端读取的 page_content、metadata.source、metadata.chunk。
        points = [
            models.PointStruct(
                id=doc.id,
                vector=vector,
                payload={"page_content": doc.page_content, "metadata": doc.metadata},
            )
            for doc, vector in zip(batch, vectors, strict=True)
        ]
        result = client.upsert(collection, points=points, wait=True)
        check_completed(result, "写入")

    # 所有新片段都确认写入后，才删除这个来源已经消失的旧片段。
    # 成功读到空文件时，current_ids 为空，因此会清空该来源。
    stale = list(old_chunk_state_by_id.keys() - current_ids)
    for start in range(0, len(stale), BATCH_SIZE):
        selector = models.PointIdsList(points=stale[start:start + BATCH_SIZE])
        result = client.delete(collection, points_selector=selector, wait=True)
        check_completed(result, "删除")

    return len(chunks) - len(changed), len(changed), len(stale)

if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv(override=True)

    db_dir = Path(os.environ["PROJECT_ROOT"]) / os.environ["DB_DIR"]
    raw_dir = db_dir / "raw_data"

    paths = sorted(
        path for path in raw_dir.iterdir()
        if path.is_file() and path.suffix.lower() == ".txt"
    )
    if not paths:
        raise ValueError(f"目录中没有待建库的 txt 文件：{raw_dir}")
    else:
        print(f"当前目录中的文件有{paths}")

    embeddings_model = get_embeddings_model_default()

    with closing(QdrantClient(url=os.getenv("QDRANT_URL"))) as client:
        for text_path in paths:
            print(f"================当前数据来源{text_path}====================")
            source = text_path.relative_to(db_dir).as_posix()
            text_str = get_text_str_from_text(text_path)
            print(text_str[:100])  # 先看前 100 个字符，确认读到的是正文
            chunks = split_txt(text_str, source)
            # rprint(chunks)
            reused, written, deleted = build_index(
                client=client,
                collection=os.environ["QDRANT_COLLECTION"],
                source=source,
                chunks=chunks,
                embeddings_model=embeddings_model,
            )
            print(f"{source}：共 {len(chunks)} 段，复用 {reused}，写入 {written}，删除 {deleted}")
