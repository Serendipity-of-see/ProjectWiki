"""Optional CPU-only Sentence Transformers adapter for trusted local directories."""

from functools import lru_cache
from pathlib import Path
from threading import Lock

EMBEDDING_API = 1
_LOCK = Lock()


def resolve_model(model):
    path = Path(model)
    if model.replace("\\", "/").startswith("//") or not path.is_dir():
        raise ValueError("请指定已安装的本地向量模型目录。")
    return str(path.resolve(strict=True))


@lru_cache(maxsize=1)
def _load(path, version):
    # Version also keys the in-process cache when a directory is updated in place.
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer(path, device="cpu", local_files_only=True, trust_remote_code=False)


def encode(texts, *, model, version):
    if not version.strip():
        raise ValueError("需要指定本地向量模型版本。")
    with _LOCK:
        encoder = _load(resolve_model(model), version)
        return encoder.encode(texts, show_progress_bar=False, convert_to_numpy=True).tolist()
