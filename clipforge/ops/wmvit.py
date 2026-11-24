"""S4 水印：ViT 图像分类模型给出"画面里有水印"的概率。

自写的"角落静态边缘"规则只认得调参用的那种水印，在没见过的 6 种样式上 0/12（导读第 31 步），已退役。
模型也会把字幕判成水印，所以选择阶段只在"没有识别到文字"时用它，补 OCR 抓不到的图形 logo。
"""

from __future__ import annotations

import numpy as np
import pyarrow as pa

from clipforge.config import ROOT
from clipforge.core.operator import Op, ShotView, register

MODEL_DIR = ROOT / "models" / "watermark_vit"
N_FRAMES = 8


@register
class WatermarkViT(Op):
    name = "wmvit"
    version = "v1"
    frames = ("sem",)
    requires = "transformers"
    outputs = {"prob": pa.float32(), "prob_max": pa.float32(), "n_frames": pa.int32()}

    def missing(self) -> str | None:
        if not (MODEL_DIR / "model.safetensors").exists():
            return f"缺少水印模型 {MODEL_DIR}，先运行 python scripts/fetch_watermark_model.py"
        return None

    def setup(self) -> None:
        import torch
        from transformers import AutoImageProcessor, AutoModelForImageClassification

        torch.set_num_threads(2)  # 只影响速度，不进 params（不然改线程数会让缓存失效）
        self.proc = AutoImageProcessor.from_pretrained(MODEL_DIR, local_files_only=True)
        self.model = AutoModelForImageClassification.from_pretrained(MODEL_DIR, local_files_only=True,
                                                                     use_safetensors=True).eval()

    def process(self, shot: ShotView) -> dict:
        import torch

        frames = shot.frames["sem"]
        if not frames:
            return {"prob": 0.0, "prob_max": 0.0, "n_frames": 0}
        idx = np.unique(np.linspace(0, len(frames) - 1, min(N_FRAMES, len(frames))).round().astype(int))
        with torch.no_grad():
            x = self.proc([frames[i] for i in idx], return_tensors="pt")
            p = self.model(**x).logits.softmax(-1)[:, 1].numpy()
        return {"prob": float(p.mean()), "prob_max": float(p.max()), "n_frames": len(idx)}
