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


# 向量维度必须与配置的嵌入模型一致，批次大小限制单次编码和写入的数据量。
VECTOR_SIZE = 1024
BATCH_SIZE = 64

# 优先在段落和句子边界切分，保留部分相邻上下文；固定规则使相同原文可复用已有片段。
SPLITTER = RecursiveCharacterTextSplitter(
    chunk_size=180,
    chunk_overlap=32,
    keep_separator="end",
    separators=["\n\n", "\n", "。", "！", "？", "；", "，", " ", ""],
)


def get_text_str_from_text(text_path:Path) -> str:
    """读取资料全文供后续切分，兼容带 UTF-8 BOM 的文本文件。"""
    return text_path.read_text(encoding="utf-8-sig")

def split_txt(txt_str:str, source_name:str) -> list[Document]:
    """切分原文，为每个片段附上相对来源路径、从 1 开始的编号和稳定 ID。"""
    chunks = []
    
    passages = SPLITTER.split_text(txt_str)
    print(f"{source_name} → {len(passages)} 个片段")
    for number, text in enumerate(passages, start=1):
        # 用来源路径和编号生成确定性的 UUID，同一位置的正文变化时可覆盖原索引点。
        point_id = str(uuid5(NAMESPACE_URL, f"{source_name}#{number}"))

        chunks.append(Document(
            id=point_id,
            page_content=text,
            metadata={"source": source_name, "chunk": number},
        ))
    return chunks

def check_completed(result: models.UpdateResult, action: str) -> None:
    """确认 Qdrant 已完成指定操作，未确认时抛出异常并中止当前建库。"""
    # 等待超时也可能收到状态响应，须明确完成才允许继续写入或清理。
    if result.status != models.UpdateStatus.COMPLETED:
        raise RuntimeError(
            f"{action}未确认完成（{result.status}），请用同一份原文重跑"
        )
    
def read_old_chunks(client: QdrantClient, collection: str, source: str) -> dict:
    """读取指定来源的旧片段，返回索引点 ID 到（正文、片段编号）的映射。"""
    # 只检查当前文件的记录，避免增量更新时涉及其他来源。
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
        # 使用 Qdrant 返回的游标逐页读取，比对只需要正文和元数据，无需下载向量。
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

def build_index(client: QdrantClient, collection:str, source: str, chunks:list[Document], embeddings_model:Embeddings):
    """用指定嵌入模型更新目标集合中某个来源的片段。

    对比本次切分结果和该来源已有的正文与编号，复用未变片段的向量。
    更新完成后，按顺序返回复用、写入和删除的片段数。
    """
    # 当前索引使用单个默认余弦向量，已有集合不兼容时尽早报错，避免写入无效数据。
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
        # 在写库前确认片段 ID 唯一且属于当前来源，避免混入其他文件的片段。
        if not doc.id or doc.id in current_ids or doc.metadata.get("source") != source:
            raise ValueError(f"片段 ID 重复、缺失或来源不一致：{source}")

        current_ids.add(doc.id)
        # 按 ID 比较已入库的正文和片段编号，只收集新增或变动的片段。
        if old_chunk_state_by_id.get(doc.id) != (doc.page_content, doc.metadata["chunk"]):
            changed.append(doc)

    # 只为新增或变动的片段计算向量。相同的切分结果重跑时无需重复编码。
    for start in range(0, len(changed), BATCH_SIZE):
        batch = changed[start:start + BATCH_SIZE]
        vectors = embeddings_model.embed_documents([doc.page_content for doc in batch])

        # 先确认每个片段恰好持有一个符合维度的向量，再将整批数据提交给数据库。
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

    # 先确认新增和变动的片段均已写入，再清理旧片段，避免中途失败时提前丢失资料。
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

    # 本次入库共享一个客户端，任一文件处理失败时也能关闭连接。
    with closing(QdrantClient(url=os.getenv("QDRANT_URL"))) as client:
        for text_path in paths:
            print(f"================当前数据来源{text_path}====================")
            # 使用统一分隔符的相对路径，避免因机器上的绝对路径不同而生成另一组 ID。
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
