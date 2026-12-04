"""将聊天通道收到的图片字节转换为模型的图像输入。"""

import base64
from io import BytesIO

from PIL import Image


def image_content_block(data: bytes) -> dict:
    """按文件内容识别图片，将原始字节编码为模型可直接读取的数据 URL。"""
    # 只让支持的格式参与识别，避免依赖附件名或下载响应中声明的类型。
    with Image.open(BytesIO(data), formats=("JPEG", "PNG", "WEBP", "GIF")) as picture:
        mime = Image.MIME[picture.format or ""]
        picture.verify()
    encoded = base64.b64encode(data).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}}
