"""主键全部由内容派生：同样的输入永远得到同样的 id，重跑天然幂等。"""

from __future__ import annotations

import hashlib
from pathlib import Path


def file_hash(path: str | Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        while block := f.read(chunk):
            h.update(block)
    return h.hexdigest()[:16]


def span_id(prefix: str, video_id: str, start: float, end: float) -> str:
    raw = f"{video_id}:{start:.2f}:{end:.2f}".encode()
    return f"{prefix}_{hashlib.sha1(raw).hexdigest()[:12]}"


def shot_id(video_id: str, start: float, end: float) -> str:
    return span_id("s", video_id, start, end)


def window_id(video_id: str, start: float, end: float) -> str:
    return span_id("w", video_id, start, end)


def params_hash(params: dict) -> str:
    if not params:
        return ""
    raw = repr(sorted(params.items())).encode()
    return hashlib.sha1(raw).hexdigest()[:6]
