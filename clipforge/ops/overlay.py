"""S4 角标水印（像素证据）：找"一直存在、又不随画面变化"的边缘。

水印的特点是边缘位置固定，而画面内容在动。
- static_edge = 该像素在 80% 以上的采样帧里都是边缘（半透明水印的像素值会变，但边缘位置不变）
- v2 分数 = 静态边缘最多的角 - 第二多的角
  v1 用"最多的角 - 中央"，在真实素材上不成立：主体（人、手）在中央一直动，静止的背景、道具在四周，
  于是背景被当成水印。背景纹理通常好几个角都有，水印只在一个角，所以改成和第二强的角比。
- 这只是像素证据；选择阶段还要求同一个角里持续出现 OCR 文字框（文字证据），两路都满足才判水印。
"""

from __future__ import annotations

import cv2
import numpy as np
import pyarrow as pa

from clipforge.core.operator import Op, ShotView, register

CORNERS = {
    "top_left": (slice(0, 25), slice(0, 30)),
    "top_right": (slice(0, 25), slice(70, 100)),
    "bottom_left": (slice(75, 100), slice(0, 30)),
    "bottom_right": (slice(75, 100), slice(70, 100)),
}


def _region(mask: np.ndarray, rows: slice, cols: slice) -> np.ndarray:
    h, w = mask.shape
    return mask[rows.start * h // 100: rows.stop * h // 100, cols.start * w // 100: cols.stop * w // 100]


@register
class Overlay(Op):
    name = "overlay"
    version = "v2"
    frames = ("sem",)
    outputs = {
        "wm_score": pa.float32(),
        "wm_corner": pa.string(),
        "corner_density": pa.float32(),
        "second_density": pa.float32(),  # 第二强的角
        "center_density": pa.float32(),  # 只作参考，v2 不再参与打分
        "scene_motion": pa.float32(),
        "n_samples": pa.int32(),
    }

    def process(self, shot: ShotView) -> dict:
        frames = shot.frames["sem"]
        n = len(frames)
        if n < 4:
            return {"wm_score": 0.0, "wm_corner": "", "corner_density": 0.0, "second_density": 0.0,
                    "center_density": 0.0, "scene_motion": 0.0, "n_samples": n}
        grays = np.stack([cv2.cvtColor(f, cv2.COLOR_RGB2GRAY) for f in frames]).astype(np.float32)
        tstd = grays.std(axis=0)
        efreq = np.mean([cv2.Canny(g.astype(np.uint8), 80, 160) > 0 for g in grays], axis=0)
        # 只看边缘是否持续出现：半透明水印的像素值会随背景变化，不能要求像素不变
        static_edge = efreq >= 0.8
        dens = {k: float(_region(static_edge, r, c).mean()) for k, (r, c) in CORNERS.items()}
        ranked = sorted(dens, key=dens.get, reverse=True)
        corner, second = ranked[0], ranked[1]
        center = float(_region(static_edge, slice(25, 75), slice(25, 75)).mean())
        return {
            "wm_score": dens[corner] - dens[second],
            "wm_corner": corner,
            "corner_density": dens[corner],
            "second_density": dens[second],
            "center_density": center,
            "scene_motion": float(np.median(tstd)),
            "n_samples": n,
        }
