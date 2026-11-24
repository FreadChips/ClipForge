"""自写规则 vs Data-Juicer，在 data/compare（make_compare_set.py 造的 A 组）上对比水印和字幕检测。

自写的旧规则已退役，它的结果存在 data/eval/overlay_compare/a_old_rules.json（代码见 git 提交 cf3a754）；
现在用的规则请跑 check_overlay.py。

  ./.venv-tools/Scripts/python.exe scripts/compare_tools.py dj # Data-Juicer（单独环境，模型放在 models/，离线运行）
  ./.conda/python.exe       scripts/compare_tools.py report   # 汇总
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIR = ROOT / "data" / "compare"
RESULTS = ROOT / "data" / "eval" / "overlay_compare"
truth = lambda: json.loads((RESULTS / "a_truth.json").read_text(encoding="utf-8"))  # noqa: E731


def run_dj() -> None:
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", EASYOCR_MODULE_PATH=str(ROOT / "models/easyocr"))
    from data_juicer.ops.filter.video_ocr_area_ratio_filter import VideoOcrAreaRatioFilter
    from data_juicer.ops.filter.video_watermark_filter import VideoWatermarkFilter
    from data_juicer.utils.constant import Fields, StatsKeys

    model = str(ROOT / "models/watermark_detector")
    cfgs = {"wm_default": VideoWatermarkFilter(hf_watermark_model=model),  # 默认：关键帧、取平均、阈值 0.8
            "wm_uni8_avg": VideoWatermarkFilter(hf_watermark_model=model, frame_sampling_method="uniform", frame_num=8),
            "ocr_default": VideoOcrAreaRatioFilter(),                      # 默认：3 帧
            "ocr_8": VideoOcrAreaRatioFilter(frame_sample_num=8)}
    out: dict = {}
    secs = {}
    for name, op in cfgs.items():
        t0 = time.time()
        key = StatsKeys.video_watermark_prob if name.startswith("wm") else StatsKeys.video_ocr_area_ratio
        for t in truth():
            s = op.compute_stats_single({"text": "", "videos": [str(DIR / t["file"])], Fields.stats: {}})
            out.setdefault(t["file"], {})[name] = float(s[Fields.stats][key][0])
        secs[name] = time.time() - t0
        print(name, f"{secs[name]:.0f}s", flush=True)
    (RESULTS / "a_data_juicer.json").write_text(json.dumps({"seconds": secs, "rows": out}, indent=1), encoding="utf-8")


def auc(pos: list[float], neg: list[float]) -> float:
    return sum((p > n) + 0.5 * (p == n) for p in pos for n in neg) / (len(pos) * len(neg))


def report() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    ours, dj = (json.loads((RESULTS / f"{n}.json").read_text(encoding="utf-8")) for n in ("a_old_rules", "a_data_juicer"))
    o, d, tr = ours["rows"], dj["rows"], truth()
    f = lambda kind: [t["file"] for t in tr if t["kind"] == kind]  # noqa: E731
    clean, wm, sub = f("clean"), f("watermark"), f("subtitle")
    n = lambda files, fn: f"{sum(bool(fn(x)) for x in files)}/{len(files)}"  # noqa: E731
    print("== 水印            抓到   干净误报  字幕当水印  AUC(对干净)")
    for name, flag, score in [
        ("自写（像素且文字）", lambda x: o[x]["wm_flag"], lambda x: min(o[x]["wm_pixel"] / .03, o[x]["wm_text"] / .8)),
        ("DJ 默认（关键帧）", lambda x: d[x]["wm_default"] >= .8, lambda x: d[x]["wm_default"]),
        ("DJ 均匀 8 帧", lambda x: d[x]["wm_uni8_avg"] >= .8, lambda x: d[x]["wm_uni8_avg"])]:
        print(f"  {name:<16}{n(wm, flag):>6}{n(clean, flag):>8}{n(sub, flag):>10}{auc([score(x) for x in wm], [score(x) for x in clean]):>10.2f}")
    print("== 字幕            抓到   干净误报  水印当字幕  AUC(对干净)")
    rows = [("自写（阈值 30）", lambda x: o[x]["sub_flag"], lambda x: o[x]["sub_frac"]),
            ("自写（阈值 16）", lambda x: o[x]["sub_flag16"], None)]
    for k in ("ocr_default", "ocr_8"):  # DJ 没有推荐阈值：取"干净组零误报"的阈值，这对 DJ 是偏乐观的
        cut = max(d[x][k] for x in clean)
        rows.append((f"DJ {k}(>{cut:.3f})", lambda x, k=k, c=cut: d[x][k] > c, lambda x, k=k: d[x][k]))
    for name, flag, score in rows:
        a = f"{auc([score(x) for x in sub], [score(x) for x in clean]):.2f}" if score else "—"
        print(f"  {name:<18}{n(sub, flag):>6}{n(clean, flag):>8}{n(wm, flag):>10}{a:>10}")
    print("== 逐个样式（抓到 2 个里的几个）")
    for v in dict.fromkeys(t["variant"] for t in tr if t["kind"] != "clean"):
        fs = [t["file"] for t in tr if t["variant"] == v]
        if v.startswith("wm"):
            print(f"  {v:<18} 自写 {n(fs, lambda x: o[x]['wm_flag'])}  DJ默认 {n(fs, lambda x: d[x]['wm_default'] >= .8)}"
                  f"   概率 {[round(d[x]['wm_default'], 2) for x in fs]}  像素 {[round(o[x]['wm_pixel'], 3) for x in fs]} 文字 {[round(o[x]['wm_text'], 2) for x in fs]}")
        else:
            c = max(d[x]["ocr_8"] for x in clean)
            print(f"  {v:<18} 自写 {n(fs, lambda x: o[x]['sub_flag'])}  DJ 8帧 {n(fs, lambda x: d[x]['ocr_8'] > c)}"
                  f"   面积占比 {[round(d[x]['ocr_8'], 3) for x in fs]}")
    print("干净组 DJ 水印概率（从高到低）:", sorted((round(d[x]["wm_default"], 2) for x in clean), reverse=True)[:12])
    print("用时（秒）: 自写", round(ours["seconds"]), " DJ", {k: round(v) for k, v in dj["seconds"].items()})


if __name__ == "__main__":
    {"dj": run_dj, "report": report}[sys.argv[1]]()
