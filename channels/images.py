"""微信和 QQ 共用的本地图库与图文来信组装。"""

import asyncio
import base64
import hashlib
import os
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from io import BytesIO
from logging import Logger
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

from PIL import Image

from app_log import log_error


_FORMATS = {
    "JPEG": (".jpg", "image/jpeg"),
    "PNG": (".png", "image/png"),
    "WEBP": (".webp", "image/webp"),
    "GIF": (".gif", "image/gif"),
}
_SUFFIXES = {suffix for suffix, _ in _FORMATS.values()}
_SAVE_LOCK = Lock()


def _gallery() -> Path:
    """图库与聊天数据库共用启动时从 .env 加载的项目根目录。"""
    return Path(os.getenv("AMENG_PROJECT_ROOT")) / "data" / "media" / "images"


def _image_format(data: bytes, *, decode_jpeg: bool = False) -> tuple[str, str]:
    """依据文件内容校验图片，扩展名和发给模型的 MIME 均来自同一次识别。"""
    try:
        with Image.open(BytesIO(data), formats=tuple(_FORMATS)) as picture:
            image_format = _FORMATS[picture.format or ""]
            if decode_jpeg and picture.format == "JPEG":
                # JPEG 的 verify() 可能放过像素数据截断的文件，首次入库时完整解码。
                picture.load()
            else:
                picture.verify()
    except Exception as exc:
        # Pillow 各格式的校验异常不同，对外统一表示为无效图片。
        raise ValueError("图片格式不支持或文件已损坏") from exc
    return image_format


def _digest_from_id(image_id: str) -> str:
    """使用编号构造本地路径前，校验首次收图日期和完整的小写哈希。"""
    if not isinstance(image_id, str):
        raise ValueError("图片编号无效")
    match = re.fullmatch(r"([0-9]{4}-[0-9]{2}-[0-9]{2})_([0-9a-f]{64})", image_id)
    if not match:
        raise ValueError("图片编号无效")
    date.fromisoformat(match[1])
    return match[2]


def save_image(data: bytes) -> str:
    """保存原始字节，返回可跨通道和进程重启复用的图片编号。"""
    digest = hashlib.sha256(data).hexdigest()
    folder = _gallery()
    # 将查重和发布放在一起，即使两个通道跨北京时间午夜同时保存，也沿用第一份文件。
    with _SAVE_LOCK:
        existing = next((p for p in folder.glob(f"????-??-??_{digest}.*") if p.suffix in _SUFFIXES), None)
        # 字节相同的已存图片可以复用首次解码结果；下方仍核对扩展名和文件内容。
        suffix, _ = _image_format(data, decode_jpeg=existing is None)
        if existing is not None:
            _digest_from_id(existing.stem)
            if existing.is_symlink() or existing.suffix != suffix or existing.read_bytes() != data:
                raise ValueError("本地已有文件与图片编号不符")
            return existing.stem

        day = datetime.now(timezone(timedelta(hours=8))).date()
        image_id = f"{day.isoformat()}_{digest}"
        folder.mkdir(parents=True, exist_ok=True)
        destination = folder / f"{image_id}{suffix}"
        # 同目录临时文件写完并关闭后再发布，读者不会看到半张图片。
        temp = NamedTemporaryFile(dir=folder, delete=False)
        try:
            with temp:
                temp.write(data)
                temp.flush()
                os.fsync(temp.fileno())
            os.rename(temp.name, destination)
        except FileExistsError:
            # Windows 上另一个进程可能已发布同日的文件，确认内容相同后复用。
            if destination.is_symlink() or destination.read_bytes() != data:
                raise ValueError("本地已有文件与图片编号不符")
        finally:
            Path(temp.name).unlink(missing_ok=True)
    return image_id


def load_image_block(image_id: str) -> dict:
    """按编号读取并校验原图，供视觉模型请求或独立归档使用。"""
    digest = _digest_from_id(image_id)
    folder = _gallery()
    # 检查点编号就是文件名主干，只在支持的扩展名中定位，不会取错其他日期的文件。
    for suffix, mime in _FORMATS.values():
        path = folder / f"{image_id}{suffix}"
        if path.is_symlink() or not path.is_file():
            continue
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest or _image_format(data)[0] != suffix:
            raise ValueError("本地图片与编号或文件格式不符")
        encoded = base64.b64encode(data).decode("ascii")
        return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}}
    raise FileNotFoundError("本地图库中找不到这张图片")


@dataclass
class ImageMessage:
    """图文来信的正文含每个附件的位置，image_ids 按发送顺序记录已保存的图片。"""

    text: str
    image_ids: list[str]


async def build_image_message[Attachment](
    attachments: Sequence[Attachment],
    caption: str,
    download: Callable[[Attachment], Awaitable[bytes]],
    logger: Logger,
) -> ImageMessage:
    """按平台附件顺序生成来信正文和图库编号，下载方式由收信通道提供。"""
    lines = [f"[用户发来 {len(attachments)} 张图片]\n{caption}".rstrip()]
    image_ids = []
    for number, attachment in enumerate(attachments, start=1):
        try:
            data = await download(attachment)
            # 校验和落盘在线程中执行，成功后才把编号交给会话。
            image_id = await asyncio.to_thread(save_image, data)
        except Exception as exc:
            # 把失败留在附件原位，后续图片沿用用户看到的序号。
            log_error(logger, f"第 {number} 张图片读取失败", exc)
            lines.append(f"[第 {number} 张图片未能读取]")
            continue
        lines.append(f"[第 {number} 张图片，编号 {image_id}]")
        # 每个成功附件占一个位置，同一张图出现两次也保留两次编号。
        image_ids.append(image_id)
    return ImageMessage(text="\n".join(lines), image_ids=image_ids)
