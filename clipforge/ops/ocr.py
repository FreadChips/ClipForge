"""S4 文字：OCR 检测 + 识别，原样保存每个采样点的每个文字框、文字和置信度。

v1 在算子里就下判断；v2 存了框但只检测不识别，杯柄、排骨、灶台这些纹理也会被框成"文字"，
只好靠"底部、居中、横长条、字够大"去猜，结果漏掉顶部、左对齐、很短的字幕。
v3 打开识别：能认出像样的字才算字，上面那些位置规则都不需要了（对比见导读第 31 步）。
判定仍在选择阶段做，改规则不用重跑。
"""

from __future__ import annotations

import numpy as np
import pyarrow as pa

from clipforge.core.operator import Op, ShotView, register


@register
class TextOCR(Op):
    name = "ocr"
    version = "v3"
    frames = ("ocr",)
    requires = "rapidocr_onnxruntime"
    outputs = {
        "t": pa.list_(pa.float64()),
        # 每个采样点一个扁平列表：[x0, y0, x1, y1,  x0, y0, x1, y1, ...]，坐标按画面宽高归一化到 0–1
        "boxes": pa.list_(pa.list_(pa.float32())),
        "texts": pa.list_(pa.list_(pa.string())),    # 和 boxes 一一对应的识别结果
        "scores": pa.list_(pa.list_(pa.float32())),  # 识别置信度 0–1
        "frame_w": pa.int32(),
        "frame_h": pa.int32(),
    }

    def setup(self) -> None:
        from rapidocr_onnxruntime import RapidOCR

        self.engine = RapidOCR()

    def process(self, shot: ShotView) -> dict:
        ts, frames = shot.times["ocr"], shot.frames["ocr"]
        h, w = frames[0].shape[:2] if frames else (0, 0)
        boxes, texts, scores = [], [], []
        for img in frames:
            found, _ = self.engine(img)
            flat, tx, sc = [], [], []
            for box, text, score in found or []:
                b = np.asarray(box, dtype=np.float32)
                x0, y0 = b.min(axis=0)
                x1, y1 = b.max(axis=0)
                flat += [float(x0 / w), float(y0 / h), float(x1 / w), float(y1 / h)]
                tx.append(str(text))
                sc.append(float(score))
            boxes.append(flat)
            texts.append(tx)
            scores.append(sc)
        return {"t": ts.tolist(), "boxes": boxes, "texts": texts, "scores": scores,
                "frame_w": int(w), "frame_h": int(h)}
