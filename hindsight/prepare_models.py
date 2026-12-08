"""为 Windows 或 Docker 准备同一组本地推理文件；从命令行传入模型根目录。"""

import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import huggingface_hub as hub


def prepare_model(folder: Path, repo: str, revision: str, files: dict[str, int]) -> None:
    """按固定版本补齐一个模型。完整文件直接复用，缺失或截断时先读本机缓存，再下载。"""
    for filename, size in files.items():
        target = folder / filename
        if target.is_file() and target.stat().st_size == size:
            continue

        target.parent.mkdir(parents=True, exist_ok=True)
        cached = hub.try_to_load_from_cache(repo, filename, revision=revision)
        if isinstance(cached, str) and Path(cached).stat().st_size == size:
            # 复制真实文件并在同一文件系统上替换，服务启动或重试时只会读到完整副本。
            with TemporaryDirectory(dir=target.parent) as staging:
                copy = Path(staging) / target.name
                shutil.copyfile(cached, copy)
                copy.replace(target)
        else:
            print(f"下载 {repo}/{filename}", flush=True)
            # Hub 在目标目录维护下载进度；已有截断文件时，跳过可能过期的完成标记。
            hub.hf_hub_download(repo, filename, revision=revision, local_dir=folder,
                                force_download=target.exists(), token=False)
            if target.stat().st_size != size:
                raise OSError(f"模型文件大小与固定版本不符：{target}")
    print(f"模型已就绪：{folder}", flush=True)


def prepare_models(root: Path) -> None:
    """准备聊天记忆使用的向量和重排模型。文件大小对应各自提交中的推理文件。"""
    prepare_model(
        root / "embeddings",
        repo="sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
        revision="e8f8c211226b894fcb81acc59f3b34ba3efd5f42",
        files={
            "config.json": 645,
            "model.safetensors": 470641600,
            "tokenizer.json": 9081518,
            "tokenizer_config.json": 526,
            "special_tokens_map.json": 239,
            "sentencepiece.bpe.model": 5069051,
            "unigram.json": 14763234,
            "modules.json": 229,
            "1_Pooling/config.json": 190,
            "sentence_bert_config.json": 53,
            "config_sentence_transformers.json": 122,
        },
    )
    prepare_model(
        root / "reranker",
        repo="hindsight-ai/hs-rerank-1",
        revision="6bc7caf42bfcd5873ed76309cd0785cb1f550f51",
        files={
            "config.json": 1748,
            "model.safetensors": 227593826,
            "tokenizer.json": 34363188,
            "tokenizer_config.json": 524,
            "sentence_bert_config.json": 55,
            "config_sentence_transformers.json": 84,
        },
    )


if __name__ == "__main__":
    prepare_models(Path(sys.argv[1]).resolve())
