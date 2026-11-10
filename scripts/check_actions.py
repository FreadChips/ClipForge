"""动作打分评测：用人工真值（data/demo/action_truth.yaml）衡量零样本动作打分准不准。

每个镜头取所有采样帧概率的平均，最高的类别作为预测，和真值比。
只用缓存的图像向量做矩阵乘法，几秒出结果，改提示词、改打分方式后可以反复跑。

  python scripts/check_actions.py                   # 用 pipeline.yaml 里的设置
  python scripts/check_actions.py --pooling mean    # 临时换一种类别打分方式对比
"""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from clipforge.config import PipelineConfig, load_taxonomy  # noqa: E402
from clipforge.core.operator import build_op  # noqa: E402
from clipforge.curate.actions import ActionScorer  # noqa: E402
from clipforge.curate.spec import Request  # noqa: E402
from clipforge.engine.store import Store  # noqa: E402
from clipforge.ops.shots import ShotDetector  # noqa: E402


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--request", default="configs/requests/req_001.yaml")
    ap.add_argument("--truth", default="data/demo/action_truth.yaml")
    ap.add_argument("--pooling", choices=["mean", "max"], default=None, help="覆盖 pipeline.yaml 的 action_model.pooling")
    ap.add_argument("--quiet", action="store_true", help="只打印汇总")
    args = ap.parse_args()

    truth = yaml.safe_load(Path(args.truth).read_text(encoding="utf-8"))
    cfg = PipelineConfig.load()
    model_cfg = {**cfg.action_model, **({"pooling": args.pooling} if args.pooling else {})}
    st = Store(cfg.lake)
    scorer = ActionScorer(st, Request.load(args.request), load_taxonomy(), model_cfg)
    emb = st.features("embed", build_op("embed", cfg.op_params("embed")).key)
    qual = st.features("quality", build_op("quality").key)
    vids = {v["video_id"]: Path(v["path"]).name for v in st.videos()}

    rows, per_cls = [], defaultdict(lambda: [0, 0])
    for vid, shots in st.shots(ShotDetector(**cfg.shots).key).items():
        pid = vids[vid].split("-")[0].split("_")[0]
        for s in shots:
            if qual[s["shot_id"]]["black_ratio"] > 0.5 or s["shot_id"] not in emb:
                continue  # 黑屏段不判
            gt = truth["shots"].get(f"{pid}@{s['start']:.1f}", truth["videos"].get(pid, "?"))
            p = scorer.probs(emb[s["shot_id"]]["emb"]).mean(axis=0)
            order = np.argsort(p)[::-1]
            pred = scorer.names[order[0]]
            if gt != "?":
                per_cls[gt][0] += pred == gt
                per_cls[gt][1] += 1
            rows.append((gt, pred, p[order[0]], scorer.names[order[1]], p[order[1]], vids[vid], s["start"]))

    print(f"打分方式 pooling={scorer.pooling}，温度 {scorer.temperature:g}，类别 {scorer.names}")
    if not args.quiet:
        rows.sort(key=lambda r: (r[0] == "?", r[0] == r[1], r[0]))
        for gt, pred, p1, sec, p2, name, start in rows:
            mark = "?" if gt == "?" else ("✓" if gt == pred else "✗")
            print(f"  {mark} {name[:34]:<34}{start:5.1f}s  真值 {gt:<16}判为 {pred:<16}{p1:.2f}  第二 {sec} {p2:.2f}")
    ok = sum(v[0] for v in per_cls.values())
    n = sum(v[1] for v in per_cls.values())
    print("按类别：" + "，".join(f"{k} {v[0]}/{v[1]}" for k, v in sorted(per_cls.items())))
    print(f"准确率：{ok}/{n}")


if __name__ == "__main__":
    main()
