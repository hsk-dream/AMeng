"""维护历史来信的附件位置索引，供聊天按会话和完整图片编号检索。"""

import base64
import hashlib
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from itertools import groupby
from operator import itemgetter
from pathlib import Path
from typing import Any

from langchain.messages import HumanMessage
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

from channels.images import image_digest, image_format


def incoming_image_ids(message) -> list:
    """返回完整用户消息在 image_ids 字段中记录的原始附件列表，其余消息和非列表字段返回空列表。"""
    if not isinstance(message, HumanMessage) or message.type != "human":
        return []
    ids = message.additional_kwargs.get("image_ids")
    return ids if isinstance(ids, list) else []


def index_message_images(conn: sqlite3.Connection, thread_id: str, seq: int, message) -> None:
    """在消息入库的同一事务中，为每个字符串附件编号登记消息序号 seq 和原始下标。

    编号重复或图片文件缺失时仍保留对应位置，读取时可依次尝试同一编号的各份副本。
    """
    if ids := incoming_image_ids(message):
        conn.executemany("""
            INSERT INTO archive_image_refs(thread_id, image_id, seq, position) VALUES (?, ?, ?, ?)
        """, ((thread_id, image_id, seq, position)
              for position, image_id in enumerate(ids) if isinstance(image_id, str)))


def archive_image_positions(
    conn: sqlite3.Connection, thread_id: str, image_id: str,
) -> Iterator[tuple[int, int]]:
    """从当前会话的索引依次读取 (消息序号, 附件下标)，较新的消息优先，同一消息内按附件顺序。"""
    return conn.execute("""
        SELECT seq, position FROM archive_image_refs
        WHERE thread_id=? AND image_id=? ORDER BY seq DESC, position
    """, (thread_id, image_id))


def _verified_image_block(block: Any, digest: str) -> dict | None:
    """校验归档图片块的 Base64、SHA-256 和图片格式。全部匹配时返回模型可用的图片块，否则返回 None。"""
    if not isinstance(block, dict) or block.get("type") != "image_url":
        return None
    image_url = block.get("image_url")
    if not isinstance(image_url, dict) or not isinstance(image_url.get("url"), str):
        return None
    header, _, encoded = image_url["url"].partition(",")
    if not header.startswith("data:image/") or not header.endswith(";base64"):
        return None
    try:
        data = base64.b64decode(encoded, validate=True)
        if hashlib.sha256(data).hexdigest() != digest:
            return None
        _, mime = image_format(data)
    except ValueError:
        return None
    if header == f"data:{mime};base64":
        return {"type": "image_url", "image_url": {"url": image_url["url"]}}
    return None


@dataclass(frozen=True)
class ArchivedImages:
    """仅按启动时绑定的本人会话查图，缺失的归档库按空图库处理。"""

    archive_path: Path
    thread_id: str

    @contextmanager
    def _open(self):
        """为一次查图打开只读 SQLite 连接，退出时关闭，并将 SQLite 异常转为 OSError。"""
        try:
            with closing(sqlite3.connect(self.archive_path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
                yield conn
        except sqlite3.Error as error:
            raise OSError("无法读取历史图片归档") from error

    def contains_image(self, image_id: str) -> bool:
        """检查此会话是否登记过该编号。非法编号抛出 ValueError，归档缺失或查无记录返回 False。

        命中只表示有来信引用过此图，能否还原图片由 load_image 校验。
        """
        image_digest(image_id)
        if not self.archive_path.is_file():
            return False
        with self._open() as conn:
            return next(archive_image_positions(conn, self.thread_id, image_id), None) is not None

    def load_image(self, image_id: str) -> dict | None:
        """按编号从新到旧核对本会话的候选来信，返回第一个通过位置、哈希和格式校验的图片块。

        非法编号抛出 ValueError。归档文件不存在或候选位置均无匹配图片时返回 None。
        """
        digest = image_digest(image_id)
        if not self.archive_path.is_file():
            return None
        with self._open() as conn:
            positions = archive_image_positions(conn, self.thread_id, image_id)
            serde = JsonPlusSerializer()
            # 同一条来信的多个候选位置只需解码一份载荷。一个位置缺图时继续查同条或更早的副本。
            for seq, attachments in groupby(positions, key=itemgetter(0)):
                row = conn.execute("""
                    SELECT message_id, payload_type, payload FROM archive_messages
                    WHERE seq=? AND thread_id=? AND message_type='human'
                """, (seq, self.thread_id)).fetchone()
                if row is None:
                    continue
                message = serde.loads_typed((row[1], row[2]))
                ids = incoming_image_ids(message)
                if not ids or message.id != row[0]:
                    continue
                if not isinstance(message.content, list) or len(message.content) < len(ids):
                    continue
                # 归档将附件逐个追加在正文末尾，倒数第 len(ids) 项是第一个附件，缺图也占一项。
                for _, position in attachments:
                    if 0 <= position < len(ids) and ids[position] == image_id:
                        block = _verified_image_block(message.content[position - len(ids)], digest)
                        if block is not None:
                            return block
        return None
