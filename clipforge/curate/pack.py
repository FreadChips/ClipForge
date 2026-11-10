"""打包交付：切片 → 验收 → manifest / 排除清单 / 拼图 / recipe / Data Card / 版本差异。"""

from __future__ import annotations

import csv
import json
import time
from collections import Counter
from pathlib import Path

import cv2
import numpy as np
import yaml

from clipforge.curate import diff as diffmod
from clipforge.curate.acceptance import Acceptance, check
from clipforge.curate.select import Candidate, Selection
from clipforge.media.decode import grab_frame
from clipforge.media.writer import cut


def _source_name(c: Candidate) -> str:
    return c.source.get("title") or c.source.get("file_name") or c.video_id


def contact_sheet(files: list[Path], labels: list[str], dst: Path, cols: int = 4, short: int = 180) -> None:
    tiles = []
    for f, label in zip(files, labels):
        img = grab_frame(f, 1.0, short_side=short)
        if img is None:
            continue
        img = cv2.resize(img, (int(short * 16 / 9), short))
        cv2.rectangle(img, (0, 0), (img.shape[1], 22), (0, 0, 0), -1)
        cv2.putText(img, label, (6, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1, cv2.LINE_AA)
        tiles.append(img)
    if not tiles:
        return
    while len(tiles) % cols:
        tiles.append(np.zeros_like(tiles[0]))
    rows = [np.hstack(tiles[i:i + cols]) for i in range(0, len(tiles), cols)]
    cv2.imwrite(str(dst), cv2.cvtColor(np.vstack(rows), cv2.COLOR_RGB2BGR))


def manifest_rows(sel: Selection, files: list[Path], acc: Acceptance) -> list[dict]:
    rows = []
    for i, (c, f) in enumerate(zip(sel.selected, files), 1):
        m = acc.actual.get(f.name, {})
        rows.append({
            "idx": i, "file": f"clips/{f.name}", "window_id": c.window_id, "shot_id": c.shot_id,
            "video_id": c.video_id, "source_name": _source_name(c),
            "source_url": c.source.get("source_url", ""), "author": c.source.get("author", ""),
            "license": c.source.get("license", ""), "start": c.start, "end": c.end,
            "duration": round(m.get("duration", 0.0), 3), "width": m.get("width"), "height": m.get("height"),
            "fps": m.get("fps"), "action": c.action, "score": round(c.score, 4),
            "review_status": c.review if sel.request.review == "required" else "not_required",
            "evidence": {k: v for k, v in c.evidence.items() if not k.startswith("_")},
            "op_keys": sel.op_keys,
        })
    return rows


REVIEW_COLUMNS = ["idx", "file", "action", "score", "source", "verdict", "reason", "reviewer", "shot_id", "window_id"]


def write_review_sheet(rows: list[dict], dst: Path) -> None:
    """复核表：复核员在 verdict 列填 approve / reject（驳回要写 reason），再用 clipforge review 导入。
    已经复核通过的同一窗口预填 approve，复核员只需要看新的。"""
    with open(dst, "w", newline="", encoding="utf-8-sig") as f:  # utf-8-sig：Excel / WPS 打开不乱码
        w = csv.DictWriter(f, fieldnames=REVIEW_COLUMNS)
        w.writeheader()
        for r in rows:
            done = r["review_status"] == "approved"
            w.writerow({"idx": r["idx"], "file": r["file"], "action": r["action"], "score": r["score"],
                        "source": r["source_name"], "verdict": "approve" if done else "",
                        "reason": "", "reviewer": "", "shot_id": r["shot_id"], "window_id": r["window_id"]})


def write_excluded(sel: Selection, dst: Path) -> None:
    with open(dst, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["shot_id", "source", "shot_span", "window", "stage", "reasons", "evidence"])
        for c in sorted(sel.excluded, key=lambda c: (c.stage or "", _source_name(c), c.shot_start)):
            win = f"{c.start:.2f}-{c.end:.2f}" if c.start is not None else ""
            w.writerow([c.shot_id, _source_name(c), f"{c.shot_start:.2f}-{c.shot_end:.2f}", win, c.stage,
                        "|".join(c.codes), "; ".join(e for _, e in c.reasons)])


def datacard(sel: Selection, acc: Acceptance, rows: list[dict], diff_md: str | None) -> str:
    req = sel.request
    reason_counts = Counter(code.split(":")[0] for c in sel.excluded for code in c.codes)
    by_action = Counter(r["action"] for r in rows)
    durs = [r["duration"] for r in rows] or [0]
    L = [f"# Data Card：{req.request_id}\n", f"状态：**{acc.status}**\n", "## 需求原文\n", f"> {req.text.strip()}\n"]
    if req.clarifications:
        L.append("## 澄清记录\n")
        L += [f"- {q['q']} → {q['a']}" for q in req.clarifications]
        L.append("")
    L.append("## 生效的团队规则\n")
    L += [f"- `{r['id']}`：{r.get('note', '')}" for r in sel.team_rules] or ["- 无"]
    L.append("\n## 验收\n\n| 检查项 | 结果 | 说明 |\n|---|---|---|")
    L += [f"| {c['name']} | {'通过' if c['passed'] else '未通过'} | {c['detail']} |" for c in acc.checks]
    L.append("\n## 数量\n\n| 类别 | 需求 | 交付 |\n|---|---|---|")
    L += [f"| {k} | {n} | {by_action.get(k, 0)} |" for k, n in req.quota.items()]
    L.append("\n## 漏斗\n\n| 阶段 | 剩余 |\n|---|---|")
    L += [f"| {s} | {n} |" for s, n in sel.funnel]
    L.append("\n## 排除原因统计\n\n| 原因码 | 数量 |\n|---|---|")
    L += [f"| {k} | {v} |" for k, v in reason_counts.most_common()]
    L.append(f"\n## 成品统计\n\n- 时长：{min(durs):.1f}–{max(durs):.1f}s，平均 {sum(durs) / len(durs):.1f}s")
    L.append(f"- 来源视频数：{len({r['video_id'] for r in rows})}")
    L.append("\n## 可复现信息\n")
    L += [f"- 算子版本：{json.dumps(sel.op_keys, ensure_ascii=False)}",
          f"- 阈值：{json.dumps(sel.thresholds, ensure_ascii=False)}"]
    if sel.warnings:
        L.append("\n## 提示\n")
        L += [f"- {w}" for w in sel.warnings]
    if diff_md:
        L.append("\n" + diff_md.replace("# 与上一版的差异", "## 与上一版的差异"))
    return "\n".join(L) + "\n"


def build_pack(sel: Selection, out_dir: str | Path, parent_dir: str | Path | None = None,
               short_side: int | None = None, force: bool = False) -> tuple[Acceptance, Path]:
    out = Path(out_dir)
    if out.exists() and any(out.iterdir()) and not force:
        raise FileExistsError(f"{out} 已存在且非空；换一个目录，或加 --force 覆盖")
    clips = out / "clips"
    clips.mkdir(parents=True, exist_ok=True)

    files = []
    for i, c in enumerate(sel.selected, 1):
        f = clips / f"{i:04d}.mp4"
        cut(c.path, f, c.start, c.end, short_side=short_side)
        files.append(f)

    acc = check(sel, files)
    rows = manifest_rows(sel, files, acc)
    with open(out / "manifest.jsonl", "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    write_excluded(sel, out / "excluded.csv")
    if sel.request.review == "required":
        write_review_sheet(rows, out / "review.csv")
    contact_sheet(files, [f"#{r['idx']:02d} {r['action']} {r['score']:.2f}" for r in rows], out / "contact_sheet.jpg")

    recipe = {**sel.request.raw, "resolved": {"thresholds": sel.thresholds, "op_keys": sel.op_keys,
                                              "team_rules": sel.team_rules}}
    (out / "recipe.yaml").write_text(yaml.safe_dump(recipe, allow_unicode=True, sort_keys=False), encoding="utf-8")

    diff_md = None
    if parent_dir:
        d = diffmod.diff(parent_dir, rows, sel)
        diff_md = diffmod.to_markdown(d)
        (out / "diff_from_parent.md").write_text(diff_md, encoding="utf-8")

    (out / "DATACARD.md").write_text(datacard(sel, acc, rows, diff_md), encoding="utf-8")
    meta = {"request_id": sel.request.request_id, "status": acc.status, "n_clips": len(rows),
            "parent": str(parent_dir) if parent_dir else None, "created_at": time.time(),
            "shortfall": sel.shortfall}
    (out / "pack.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return acc, out
