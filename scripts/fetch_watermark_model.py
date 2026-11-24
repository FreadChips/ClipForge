"""下载水印分类模型（ViT），核对校验值后转成 safetensors，放到 models/watermark_vit/。

原仓库只有 pytorch_model.bin（pickle，加载时有执行代码的可能）。这里固定版本、核对 sha256、
只用 weights_only=True 读一次张量就转存，之后项目只加载 safetensors。

  python scripts/fetch_watermark_model.py      # 需要 .[models]，约 343MB
"""

from __future__ import annotations

import hashlib
import shutil
import sys
import urllib.request
from pathlib import Path

REPO, REVISION = "amrul-hzz/watermark_detector", "6d5ae470f2df770cd0ba15a9a0ae82d34e6fe1d8"
SHA256 = "5e2a8ede3b9568b104dbd4341d0955447fb1260edd8ef18fa1ccc5637db54532"
ROOT = Path(__file__).resolve().parent.parent
RAW, OUT = ROOT / "models" / "watermark_detector", ROOT / "models" / "watermark_vit"


def main() -> None:
    import torch
    from safetensors.torch import save_file

    sys.stdout.reconfigure(encoding="utf-8")
    RAW.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)
    for name in ("config.json", "preprocessor_config.json", "pytorch_model.bin"):
        if not (RAW / name).exists():
            url = f"https://huggingface.co/{REPO}/resolve/{REVISION}/{name}"
            urllib.request.urlretrieve(url, RAW / name)  # noqa: S310  固定的 https 地址
    got = hashlib.sha256((RAW / "pytorch_model.bin").read_bytes()).hexdigest()
    if got != SHA256:
        sys.exit(f"校验值不对，停止：{got}")
    state = torch.load(RAW / "pytorch_model.bin", map_location="cpu", weights_only=True)
    save_file({k: v.contiguous().clone() for k, v in state.items()}, OUT / "model.safetensors", metadata={"format": "pt"})
    for name in ("config.json", "preprocessor_config.json"):
        shutil.copy(RAW / name, OUT / name)
    print(f"已写出 {OUT}（{len(state)} 个张量）")


if __name__ == "__main__":
    main()
