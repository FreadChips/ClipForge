"""在演示素材上制造陷阱，并写出真值文件 traps.json。

- 字幕 / 水印 / 黑屏：生成带问题的版本，并把原片移到 originals/（否则原片会和陷阱版互为近重复，
  陷阱版被去重掉，第二轮"小字号字幕漏检"的剧情就演不出来）
- 近重复：保留原片，另存一份二次加工的版本

示例：
  python scripts/make_traps.py --raw data/demo/raw --originals data/demo/originals --truth data/demo/traps.json
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from clipforge import traps  # noqa: E402
from clipforge.media.probe import probe  # noqa: E402
from clipforge.media.writer import transform_video  # noqa: E402

# 每个陷阱指定加在哪个原视频上（按文件名开头的视频 ID 匹配）。
# 陷阱要放在第一轮"本来会被选中"的素材上（切菜、搅拌，以及第二轮要补的倒入液体），
# 筛掉它们才有意义；削皮、多人、长视频这些后面几轮要用的素材保持干净。
PLAN = [
    # (视频 ID, 陷阱类型, 期望结果, 加工函数, 是否替换原片)
    ("10432005", "subtitle_big", "HAS_SUBTITLE", lambda d: traps.subtitle("auto", 0.05), True),        # 切黄瓜
    ("4820932", "subtitle_big", "HAS_SUBTITLE", lambda d: traps.subtitle("auto", 0.05), True),         # 倒牛奶
    ("3797834", "subtitle_small", "HAS_SUBTITLE(小字号，默认阈值会漏检)",
     lambda d: traps.subtitle("auto", 0.018), True),                                                   # 切紫洋葱
    ("7752901", "watermark", "HAS_WATERMARK", lambda d: traps.watermark(corner="top_right"), True),    # 切碎洋葱
    ("15044058", "watermark", "HAS_WATERMARK", lambda d: traps.watermark(corner="bottom_left"), True), # 搅汤
    ("10320573", "black_gap", "BLACK_FRAMES 或镜头被切短",
     lambda d: traps.black_gap(d * 0.35, d * 0.65), True),                                             # 切洋葱
    ("3325983", "black_gap", "BLACK_FRAMES 或镜头被切短",
     lambda d: traps.black_gap(d * 0.4, d * 0.6), True),                                               # 倒面糊
    ("7964845", "near_dup", "DUPLICATE_OF", lambda d: traps.near_duplicate(), False),                  # 切法棍
    ("6890262", "near_dup", "DUPLICATE_OF", lambda d: traps.near_duplicate(), False),                  # 搅咖啡
]


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # Windows 终端默认 GBK，中文会乱码
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", required=True)
    ap.add_argument("--originals", required=True)
    ap.add_argument("--truth", required=True)
    args = ap.parse_args()
    raw, orig = Path(args.raw), Path(args.originals)
    orig.mkdir(parents=True, exist_ok=True)

    if list(raw.glob("*__trap_*.mp4")):
        sys.exit("目录里已经有陷阱素材了，不要重复制造（要重做，先把 originals/ 里的原片移回来并删掉陷阱文件）")
    by_id = {p.name.split("-")[0].split("_")[0]: p for p in raw.glob("*.mp4")}
    missing = [vid for vid, *_ in PLAN if vid not in by_id]
    if missing:
        sys.exit(f"找不到这些视频 ID 对应的文件：{missing}（换了素材的话，改一下 PLAN）")
    truth = []
    for vid, kind, expected, make, replace in PLAN:
        src = by_id[vid]
        dur = probe(src)["duration"]
        dst = raw / f"{src.stem}__trap_{kind}.mp4"
        n = transform_video(src, dst, make(dur), crf=22)
        meta_src = src.with_suffix(".json")
        meta = json.loads(meta_src.read_text(encoding="utf-8")) if meta_src.exists() else {}
        meta["trap"] = {"type": kind, "expected": expected, "derived_from": src.name}
        dst.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        if replace:
            shutil.move(str(src), orig / src.name)
            if meta_src.exists():
                shutil.move(str(meta_src), orig / meta_src.name)
        truth.append({"file": dst.name, "type": kind, "expected": expected, "derived_from": src.name,
                      "original_kept_in_pool": not replace})
        print(f"{kind:<15} {dst.name} ({n} 帧)")
    Path(args.truth).write_text(json.dumps(truth, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"真值写入 {args.truth}")


if __name__ == "__main__":
    main()
