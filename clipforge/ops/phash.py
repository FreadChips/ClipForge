"""S7 近重复：取镜头 25% / 50% / 75% 位置三帧的感知哈希（DCT pHash，64 位）。"""

from __future__ import annotations

import cv2
import numpy as np
import pyarrow as pa

from clipforge.core.operator import Op, ShotView, register


def phash(img: np.ndarray) -> str:
    g = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY) if img.ndim == 3 else img
    small = cv2.resize(g, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    low = cv2.dct(small)[:8, :8].flatten()
    bits = low > np.median(low[1:])
    return f"{int(''.join('1' if b else '0' for b in bits), 2):016x}"


def hamming(a: str, b: str) -> int:
    return (int(a, 16) ^ int(b, 16)).bit_count()


@register
class PHash(Op):
    name = "phash"
    version = "v1"
    frames = ("sem",)
    outputs = {"hashes": pa.list_(pa.string())}

    def process(self, shot: ShotView) -> dict:
        frames = shot.frames["sem"]
        if not frames:
            return {"hashes": []}
        idx = sorted({int(len(frames) * q) for q in (0.25, 0.5, 0.75)})
        return {"hashes": [phash(frames[min(i, len(frames) - 1)]) for i in idx]}
