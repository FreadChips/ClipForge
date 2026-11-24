"""陷阱对账：拿 traps.json 里的真值，核对筛选结果有没有抓到每个陷阱。

对每个陷阱素材，列出它所有镜头的结局（第一个原因码，或"入选/通过"），并判断是否命中预期。
DESIGNED_TO_MISS 里的类型是故意设计成漏检的，漏检才算符合预期（小字幕以前在里面，换成识别方案后已移出）。

  python scripts/check_traps.py                      # 默认用 configs/requests/demo_any.yaml 的排除项
  python scripts/check_traps.py configs/requests/req_001.yaml
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from clipforge.config import PipelineConfig, load_taxonomy, load_team_rules  # noqa: E402
from clipforge.curate.select import select  # noqa: E402
from clipforge.curate.spec import Request  # noqa: E402
from clipforge.engine.store import Store  # noqa: E402

# 陷阱类型 → 算命中的原因码
HIT_CODES = {
    "subtitle_big": {"HAS_SUBTITLE"},
    "subtitle_small": {"HAS_SUBTITLE"},
    "watermark": {"HAS_WATERMARK"},
    "black_gap": {"BLACK_FRAMES", "TOO_SHORT"},  # 黑屏被切成独立镜头时，两边会因太短被排除
    "near_dup": {"DUPLICATE_OF"},
}
DESIGNED_TO_MISS: set[str] = set()


def outcome(c, selected_ids: set[str]) -> str:
    if c.shot_id in selected_ids:
        return "入选"
    return c.codes[0].split(":")[0] if c.codes else "通过"


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    req_path = sys.argv[1] if len(sys.argv) > 1 else "configs/requests/demo_any.yaml"
    truth = json.loads(Path("data/demo/traps.json").read_text(encoding="utf-8"))
    cfg = PipelineConfig.load()
    store = Store(cfg.lake)
    sel = select(store, Request.load(req_path), cfg, load_taxonomy(), load_team_rules())

    by_file: dict[str, list] = {}
    for c in sel.selected + sel.excluded:
        by_file.setdefault(Path(c.path).name, []).append(c)
    selected_ids = {c.shot_id for c in sel.selected}

    ok_count = 0
    for t in truth:
        # 近重复：原片和加工版谁被判成重复都算命中（保留哪一个由排序决定）
        files = [t["file"]] + ([t["derived_from"]] if t["type"] == "near_dup" else [])
        shots = [(f, c) for f in files for c in sorted(by_file.get(f, []), key=lambda c: c.shot_start)]
        codes = {c.codes[0].split(":")[0] for _, c in shots if c.codes}
        hit = bool(codes & HIT_CODES[t["type"]])
        if t["type"] in DESIGNED_TO_MISS:
            # 要"干干净净地漏过质检"：被任何质检原因（字幕、水印等误判）排除都不算
            quality_codes = set().union(*HIT_CODES.values())
            as_designed = not (codes & quality_codes)
        else:
            as_designed = hit
        ok_count += as_designed
        mark = "符合预期" if as_designed else "不符合预期"
        print(f"[{mark}] {t['type']:<15} {t['file']}")
        for f, c in shots:
            tag = "  (原片)" if f != t["file"] else ""
            print(f"      {c.shot_start:5.1f}-{c.shot_end:5.1f}s  {outcome(c, selected_ids):<14}{tag}")
    print(f"\n召回：{ok_count}/{len(truth)} 个陷阱的结果符合预期（需求：{req_path}）")

    # 误杀：不是陷阱的干净素材，被质检原因（字幕、水印、黑屏、重复…）排除。
    # 只看陷阱能不能抓到是不够的——把所有镜头都判成有水印，召回也是满分。
    trap_files = {t["file"] for t in truth} | {t["derived_from"] for t in truth if t["type"] == "near_dup"}
    quality_codes = set().union(*HIT_CODES.values())
    clean = [c for f, cs in by_file.items() if f not in trap_files for c in cs]
    wrong = [c for c in clean if c.codes and c.codes[0].split(":")[0] in quality_codes]
    print(f"误杀：{len(wrong)}/{len(clean)} 个干净镜头被质检原因排除")
    for c in wrong:
        print(f"      {Path(c.path).name}  {c.shot_start:.1f}s  {c.codes[0]}  {c.reasons[0][1]}")


if __name__ == "__main__":
    main()
