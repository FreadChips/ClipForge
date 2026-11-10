"""S4 文字检测：OCR 只做检测（不识别内容），原样保存每个采样点的每个文字框。

v1 在算子里就判断了"中心在下方 30% 才算底部"，并把框压缩成底部面积和中位字高，
框的宽高比、水平位置都丢了。真实素材上发现误判后，新规则恰恰要用这两样，只能重跑。
v2 只存原始测量，字幕规则（底部、横长条、居中、字高）和水印的文字证据（角落里持续出现的文字）
都在选择阶段读这些框来判断：以后改规则、改阈值都不用再重跑 OCR。
"""

from __future__ import annotations

import numpy as np
import pyarrow as pa

from clipforge.core.operator import Op, ShotView, register


@register
class SubtitleOCR(Op):
    name = "ocr"
    version = "v2"
    frames = ("ocr",)
    requires = "rapidocr_onnxruntime"
    outputs = {
        "t": pa.list_(pa.float64()),
        # 每个采样点一个扁平列表：[x0, y0, x1, y1,  x0, y0, x1, y1, ...]，坐标按画面宽高归一化到 0–1
        "boxes": pa.list_(pa.list_(pa.float32())),
        "frame_w": pa.int32(),  # OCR 帧的宽高（像素），用来把归一化坐标还原成真实宽高比和字高
        "frame_h": pa.int32(),
        "n_boxes": pa.list_(pa.int32()),
        "text_area_max": pa.float32(),
    }

    def setup(self) -> None:
        from rapidocr_onnxruntime import RapidOCR

        self.engine = RapidOCR()

    def process(self, shot: ShotView) -> dict:
        ts, frames = shot.times["ocr"], shot.frames["ocr"]
        h, w = frames[0].shape[:2] if frames else (0, 0)
        boxes, n_boxes, areas = [], [], []
        for img in frames:
            found, _ = self.engine(img, use_det=True, use_cls=False, use_rec=False)
            flat, area = [], 0.0
            for b in found or []:
                b = np.asarray(b, dtype=np.float32)
                x0, y0 = b.min(axis=0)
                x1, y1 = b.max(axis=0)
                flat += [x0 / w, y0 / h, x1 / w, y1 / h]
                area += float((x1 - x0) * (y1 - y0)) / (h * w)
            boxes.append([float(v) for v in flat])
            n_boxes.append(len(flat) // 4)
            areas.append(area)
        return {
            "t": ts.tolist(),
            "boxes": boxes,
            "frame_w": int(w),
            "frame_h": int(h),
            "n_boxes": n_boxes,
            "text_area_max": max(areas) if areas else 0.0,
        }
