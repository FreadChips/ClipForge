"""交付前验收：针对切好的最终文件逐条检查需求约束，而不是相信选择阶段的时间戳。

状态优先级：FAILED（有片段不满足硬约束，不能交付）> PARTIAL（数量不够）> DRAFT（待复核）> FINAL
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from clipforge.curate.select import Selection
from clipforge.media.decode import grab_frame
from clipforge.media.probe import probe
from clipforge.ops.phash import hamming, phash


@dataclass
class Acceptance:
    status: str
    checks: list[dict] = field(default_factory=list)
    actual: dict[str, dict] = field(default_factory=dict)  # 文件名 -> 实测元数据

    @property
    def passed(self) -> bool:
        return self.status != "FAILED"


def check(sel: Selection, files: list[Path]) -> Acceptance:
    req = sel.request
    dmin, dmax = req.duration
    actual, checks = {}, []
    bad_decode, bad_dur, bad_res = [], [], []
    hashes = {}
    for c, f in zip(sel.selected, files):
        try:
            m = probe(f)
        except Exception as e:  # noqa: BLE001
            bad_decode.append(f"{f.name}: {e}")
            continue
        actual[f.name] = m
        tol = 1.5 / m["fps"]
        if not (dmin - tol <= m["duration"] <= dmax + tol):
            bad_dur.append(f"{f.name}={m['duration']:.2f}s")
        if m["short_side"] < req.min_short_side:
            bad_res.append(f"{f.name}={m['short_side']}")
        img = grab_frame(f, m["duration"] / 2, short_side=256)
        if img is not None:
            hashes[f.name] = phash(img)

    checks.append({"name": "可解码", "passed": not bad_decode, "detail": "; ".join(bad_decode)})
    checks.append({"name": f"时长 {dmin:g}–{dmax:g}s", "passed": not bad_dur, "detail": ", ".join(bad_dur)})
    checks.append({"name": f"短边 ≥ {req.min_short_side}", "passed": not bad_res, "detail": ", ".join(bad_res)})

    if "DUPLICATE" in req.exclude:
        thr = int(sel.thresholds["dup_hamming"])
        names = list(hashes)
        dups = [f"{a}~{b}" for i, a in enumerate(names) for b in names[i + 1:]
                if hamming(hashes[a], hashes[b]) <= thr]
        checks.append({"name": "成品之间无近重复", "passed": not dups, "detail": ", ".join(dups)})

    short = ", ".join(f"{k} 缺 {n} 段" for k, n in sel.shortfall.items())
    checks.append({"name": "数量满足需求", "passed": not sel.shortfall, "detail": short})
    pending = [i for i, c in enumerate(sel.selected, 1) if c.review != "approved"]
    review_pending = req.review == "required" and bool(pending)
    detail = ""
    if review_pending:
        detail = (f"第 {', '.join(map(str, pending))} 段待复核（填写数据包里的 review.csv，"
                  f"再运行 clipforge review <数据包目录>）")
    checks.append({"name": "动作描述已复核", "passed": not review_pending, "detail": detail})

    hard = [c for c in checks if c["name"] in ("可解码", "成品之间无近重复") or c["name"].startswith(("时长", "短边"))]
    if any(not c["passed"] for c in hard):
        status = "FAILED"
    elif sel.shortfall:
        status = "PARTIAL"
    elif review_pending:
        status = "DRAFT"
    else:
        status = "FINAL"
    return Acceptance(status=status, checks=checks, actual=actual)
