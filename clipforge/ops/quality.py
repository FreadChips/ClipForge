"""S3 廉价质检：逐采样点（2fps）记录亮度、是否黑屏、清晰度、是否冻帧。

输出逐点序列而不是一个总分：选择阶段要在镜头内部找"不含黑屏的连续区间"，
需求的时长改了也只需要在这些序列上重新搜索，不用重算。
"""

from __future__ import annotations

import cv2
import numpy as np
import pyarrow as pa

from clipforge.core.operator import Op, ShotView, register


@register
class Quality(Op):
    name = "quality"
    version = "v1"
    frames = ("sem",)
    outputs = {
        "t": pa.list_(pa.float64()),
        "luma": pa.list_(pa.float32()),
        "black": pa.list_(pa.bool_()),
        "sharp": pa.list_(pa.float32()),
        "frozen": pa.list_(pa.bool_()),
        "black_ratio": pa.float32(),
        "sharp_median": pa.float32(),
    }

    def process(self, shot: ShotView) -> dict:
        ts, frames = shot.times["sem"], shot.frames["sem"]
        luma, black, sharp, frozen = [], [], [], []
        prev = None
        for img in frames:
            g = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)
            m, s = float(g.mean()), float(g.std())
            luma.append(m)
            black.append(m < 16 or (m < 24 and s < 6))
            sharp.append(float(cv2.Laplacian(g, cv2.CV_32F).var()))
            frozen.append(prev is not None and float(cv2.absdiff(g, prev).mean()) < 0.3)
            prev = g
        n = max(1, len(frames))
        return {
            "t": ts.tolist(),
            "luma": luma,
            "black": black,
            "sharp": sharp,
            "frozen": frozen,
            "black_ratio": sum(black) / n,
            "sharp_median": float(np.median(sharp)) if sharp else 0.0,
        }
