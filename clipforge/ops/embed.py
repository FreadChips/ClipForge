"""S6 图像嵌入：每个采样点（2fps）一个 SigLIP 向量。

动作打分不在这里做：这里只缓存图像嵌入，选择阶段再和动作类别的文本嵌入算相似度。
所以新增一个动作类别时，只需要算几句提示词的文本嵌入，不用重新解码视频。

依赖：pip install -e ".[models]"；首次运行会从 Hugging Face 下载模型权重。
"""

from __future__ import annotations

import numpy as np
import pyarrow as pa

from clipforge.core.operator import Op, ShotView, register


def weights_path(model: str, pretrained: str) -> str:
    """下载（或从本地缓存取）safetensors 格式的权重。

    open_clip 默认下载 .bin，那是 pickle 格式，加载时能执行任意代码；safetensors 只有数据，更安全。
    huggingface_hub 会缓存到 ~/.cache/huggingface，第二次起直接用本地文件。
    """
    import open_clip
    from huggingface_hub import hf_hub_download

    repo = open_clip.get_pretrained_cfg(model, pretrained)["hf_hub"].strip("/")
    return hf_hub_download(repo, "open_clip_model.safetensors")


def load_clip(model: str, pretrained: str, threads: int = 2):
    import open_clip
    import torch

    torch.set_num_threads(threads)
    # 传本地文件路径时 open_clip 认不出这是哪套预训练配置，会退回原版 CLIP 的预处理
    # （均值方差不对，还会居中裁成正方形，16:9 画面左右各丢掉 22%），所以把这套权重自己的预处理参数显式传进去
    cfg = open_clip.get_pretrained_cfg(model, pretrained)
    net, _, preprocess = open_clip.create_model_and_transforms(
        model, pretrained=weights_path(model, pretrained),
        image_mean=cfg.get("mean"), image_std=cfg.get("std"),
        image_interpolation=cfg.get("interpolation"), image_resize_mode=cfg.get("resize_mode"))
    net.eval()
    tokenizer = open_clip.get_tokenizer(model)
    return net, preprocess, tokenizer


@register
class Embed(Op):
    name = "embed"
    version = "v1"
    frames = ("sem",)
    requires = "open_clip"
    outputs = {
        "t": pa.list_(pa.float64()),
        "emb": pa.list_(pa.list_(pa.float32())),
    }

    def setup(self) -> None:
        self.net, self.preprocess, _ = load_clip(
            self.params.get("model", "ViT-B-16-SigLIP"),
            self.params.get("pretrained", "webli"),
            int(self.params.get("threads", 2)),
        )

    def process(self, shot: ShotView) -> dict:
        import torch
        from PIL import Image

        ts, frames = shot.times["sem"], shot.frames["sem"]
        if not frames:
            return {"t": [], "emb": []}
        batch = torch.stack([self.preprocess(Image.fromarray(f)) for f in frames])
        with torch.no_grad():
            e = self.net.encode_image(batch)
            e = e / e.norm(dim=-1, keepdim=True)
        return {"t": ts.tolist(), "emb": e.cpu().numpy().astype(np.float32).tolist()}
