"""用当前的算子和筛选规则，在 make_compare_set.py 造的片段上检查叠加文字 / 水印判定（每段当成一个镜头）。

  python scripts/check_overlay.py data/compare       # A 组（选方案用过）
  python scripts/check_overlay.py data/compare_b     # B 组（方案定了以后才造的）
"""

from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from clipforge.config import PipelineConfig  # noqa: E402
from clipforge.core.operator import FRAME_SPECS, ShotView, build_op  # noqa: E402
from clipforge.curate.select import overlay_code, text_evidence  # noqa: E402
from clipforge.media.decode import decode  # noqa: E402
from clipforge.media.probe import probe  # noqa: E402


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    folder = Path(sys.argv[1])
    th = PipelineConfig.load().thresholds
    ocr, vit = build_op("ocr"), build_op("wmvit")
    ocr.setup()
    vit.setup()
    by_variant, rows = defaultdict(list), []
    for t in json.loads((folder / "truth.json").read_text(encoding="utf-8")):
        p = folder / t["file"]
        m = probe(p)
        b = decode(p, [FRAME_SPECS["sem"], FRAME_SPECS["ocr"]], m["width"], m["height"])
        view = ShotView("v", "s", 0, m["duration"], m, times=b.times, frames=b.frames)
        tx, prob = text_evidence(ocr.process(view), th), vit.process(view)["prob"]
        found = overlay_code(tx, prob, th)
        r = {**t, "code": found[0] if found else "", "text": tx["sample"], "frac": tx["frac"], "prob": round(prob, 2)}
        rows.append(r)
        by_variant[(t["kind"], t["variant"])].append(r)
    for kind in dict.fromkeys(r["kind"] for r in rows):
        rs = [r for r in rows if r["kind"] == kind]
        want = {"watermark": "HAS_WATERMARK", "subtitle": "HAS_SUBTITLE"}.get(kind)
        line = f"{kind}：判出 {sum(bool(r['code']) for r in rs)}/{len(rs)}"
        if want:
            line += f"，其中原因码也对的 {sum(r['code'] == want for r in rs)}"
        print(line + f"   {dict(Counter(r['code'] or '放过' for r in rs))}")
    for (kind, v), rs in by_variant.items():
        if kind != "clean" or any(r["code"] for r in rs):
            print(f"  {v:<17}" + "  |  ".join(f"{r['code'] or '放过':<13} 概率{r['prob']:.2f} 有字{r['frac']:.0%} {r['text'][:18]}"
                                              for r in rs if kind != "clean" or r["code"]))
    (folder / "check_overlay.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
