"""一次格式化聊天批次，按字符上限分块，并随片段记录来源消息序号。"""

import json
from bisect import bisect_left, bisect_right

from langchain_text_splitters import RecursiveCharacterTextSplitter


# 先保留消息边界，再逐级尝试中英文标点、词间空格；空字符串保证最终能按字符切开。
SEPARATORS = ["\n", "。", "！", "？", ".", "!", "?", "；", ";", "，", ",", "、", " ", ""]


def format_batch(messages):
    """返回批次正文及每条消息的字符区间，格式化结果同时用于长度和来源判断。

    区间为正文内的 [start, end)，包含编码后的角色与内容，不包含消息间 LF。
    JSON 字符串编码保留引号和转义；正文仍不添加末尾换行。
    """
    roles = {"human": "user", "ai": "assistant"}
    lines = []
    message_ranges = []
    offset = 0
    for message in messages:
        role = roles.get(message["message_type"], message["message_type"])
        key = json.dumps(role, ensure_ascii=False)
        value = json.dumps(message["text_content"], ensure_ascii=False)
        line = f"{key}:{value}"
        lines.append(line)
        end = offset + len(line)
        message_ranges.append({"seq": message["seq"], "start": offset, "end": end})
        offset = end + 1
    return "\n".join(lines), message_ranges


def split_oversized_batch(text, max_chars, splitter):
    """优先装入完整消息；只有单行超限才递归拆分，避免行尾挤坏恰好满额的消息。"""
    parts = []
    pending = None
    cursor = 0
    for line_index, line in enumerate(text.split("\n")):
        pieces = splitter.split_text(line) if len(line) > max_chars else [line]
        for piece_index, piece in enumerate(pieces):
            separator = "\n" if line_index > 0 and piece_index == 0 else ""
            segment = separator + piece
            if pending is not None and len(pending["text"]) + len(segment) <= max_chars:
                pending["text"] += segment
                pending["end_char"] += len(segment)
            else:
                if pending is not None:
                    # 优先把边界换行留在前块；前块已满时，尝试放在后块开头。
                    if separator and len(pending["text"]) + len(separator) <= max_chars:
                        pending["text"] += separator
                        pending["end_char"] += len(separator)
                        segment = piece
                    parts.append(pending)
                # 两侧消息都恰好满额时，换行单独计入来源清单，避免输出纯换行文件。
                # separator_before + text 仍可逐字还原 batch，消息正文没有删除或重复。
                omitted = separator if len(segment) > max_chars else ""
                body = piece if omitted else segment
                start = cursor + len(separator) + len(piece) - len(body)
                pending = {
                    "text": body,
                    "separator_before": omitted,
                    "start_char": start,
                    "end_char": start + len(body),
                }
            cursor += len(separator) + len(piece)
    if pending is not None:
        parts.append(pending)
    return parts


def build_chunks(batches, max_chars):
    """返回带 message_seqs 的 chunk、超长批次及超长消息序号。

    正常批次顺序合并，超长批次独立拆分。每条消息仅格式化一次；来源序号
    按正文出现顺序记录，单条长消息跨片时在每个相交片段中分别登记。
    """
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=max_chars,
        chunk_overlap=0,
        length_function=len,
        separators=SEPARATORS,
        keep_separator="end",
        strip_whitespace=False,
        is_separator_regex=False,
    )
    chunks = []
    oversized_batches = []
    split_message_seqs = []
    pending = None

    for batch in batches:
        messages = batch["messages"]
        text, message_ranges = format_batch(messages)
        message_seqs = [item["seq"] for item in message_ranges]
        number = batch["batch_no"]
        source = {
            "batch_no": number,
            # seq 是整个来源 batch 的范围；分片精确位置由下方字符区间表示。
            "batch_start_seq": messages[0]["seq"],
            "batch_end_seq": messages[-1]["seq"],
            "start_char": 0,
            "end_char": len(text),
        }
        if len(text) > max_chars:
            if pending is not None:
                chunks.append(pending)
                pending = None
            oversized_batches.append({"batch_no": number, "char_count": len(text)})
            for item in message_ranges:
                if item["end"] - item["start"] > max_chars:
                    split_message_seqs.append(item["seq"])

            parts = split_oversized_batch(text, max_chars, splitter)
            # 同时验证库的分隔符处理：允许拆开长消息，但不能静默删掉空白或正文。
            if "".join(part["separator_before"] + part["text"] for part in parts) != text:
                raise ValueError(f"batch {number} 分块后内容无法完整还原，停止导出。")
            starts = [item["start"] for item in message_ranges]
            ends = [item["end"] for item in message_ranges]
            for part in parts:
                # 区间按正文位置递增，二分定位相交消息，无需逐片回扫整个批次。
                # end == 片段起点或 start == 片段终点都不相交，分隔 LF 不会误计为来源。
                first = bisect_right(ends, part["start_char"])
                last = bisect_left(starts, part["end_char"])
                chunks.append({
                    "text": part["text"],
                    "separator_before": part["separator_before"],
                    "batch_nos": [number],
                    "sources": [{**source, "start_char": part["start_char"], "end_char": part["end_char"]}],
                    "message_seqs": message_seqs[first:last],
                    "split_batch": True,
                })
            # 超长批次的尾片独立输出，不拿它填充后面的普通 batch。
            continue

        if pending is not None and len(pending["text"]) + 2 + len(text) <= max_chars:
            pending["text"] += "\n\n" + text
            pending["batch_nos"].append(number)
            pending["sources"].append(source)
            pending["message_seqs"].extend(message_seqs)
        else:
            if pending is not None:
                chunks.append(pending)
            pending = {
                "text": text,
                "separator_before": "",
                "batch_nos": [number],
                "sources": [source],
                "message_seqs": message_seqs,
                "split_batch": False,
            }

    if pending is not None:
        chunks.append(pending)
    # 按最终文件正文检查，包含格式前缀、转义和所有分隔符；任何超限都不得发布。
    if any(not chunk["text"] or len(chunk["text"]) > max_chars for chunk in chunks):
        raise ValueError("生成了空 chunk 或超出字符上限的 chunk，停止导出。")
    return chunks, oversized_batches, split_message_seqs
