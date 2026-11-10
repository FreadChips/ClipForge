"""版本差异：先说"需求改了什么"，再说"片段怎么变了"（新增 / 移除 / 窗口变化，以及移除的原因）。"""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from clipforge.curate.select import Selection

REQUEST_FIELDS = {"quota": "数量", "constraints": "约束", "exclude": "排除项", "diversity": "多样性",
                  "taxonomy_overrides": "类别边界"}


def load_manifest(pack_dir: str | Path) -> list[dict]:
    p = Path(pack_dir) / "manifest.jsonl"
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def _fmt(v) -> str:
    return "无" if v in (None, {}, []) else json.dumps(v, ensure_ascii=False)


def request_changes(parent_dir: str | Path, sel: Selection) -> list[str]:
    """对比上一版的 recipe.yaml 和这一版的需求，逐项列出改动。阈值比的是"实际生效值"（全局配置 + 需求覆盖）。"""
    p = Path(parent_dir) / "recipe.yaml"
    if not p.exists():
        return []
    old = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    new = sel.request.raw
    out = []
    for key, zh in REQUEST_FIELDS.items():
        a, b = old.get(key) or {}, new.get(key) or {}
        if isinstance(a, dict) and isinstance(b, dict):
            for k in sorted(set(a) | set(b), key=str):
                if a.get(k) != b.get(k):
                    out.append(f"{zh}.{k}：{_fmt(a.get(k))} → {_fmt(b.get(k))}")
        elif a != b:
            out.append(f"{zh}：{_fmt(a)} → {_fmt(b)}")
    old_th = (old.get("resolved") or {}).get("thresholds") or {}
    for k in sorted(set(old_th) | set(sel.thresholds)):
        if old_th.get(k) != sel.thresholds.get(k):
            out.append(f"阈值.{k}：{_fmt(old_th.get(k))} → {_fmt(sel.thresholds.get(k))}")
    # 团队规则不写在需求里（对所有需求生效），但会改变结果，所以也要列出来
    old_rules = {r["id"]: r for r in (old.get("resolved") or {}).get("team_rules") or []}
    new_rules = {r["id"]: r for r in sel.team_rules}
    for rid in sorted(set(old_rules) | set(new_rules)):
        a, b = old_rules.get(rid), new_rules.get(rid)
        if a is None:
            out.append(f"新增团队规则 {rid}：{b.get('note', '')}（{_fmt(b['when'])}）")
        elif b is None:
            out.append(f"删除团队规则 {rid}")
        elif a != b:
            out.append(f"修改团队规则 {rid}：{_fmt(a['when'])} → {_fmt(b['when'])}")
    old_q = {c.get("q") for c in old.get("clarifications") or []}
    for c in new.get("clarifications") or []:
        if c.get("q") not in old_q:
            out.append(f"新增澄清：{c.get('q')} → {c.get('a')}")
    return out


def preview_rows(sel: Selection) -> list[dict]:
    """预演用：不切片，直接从选择结果拼出差异对比需要的字段（编号按交付顺序）。"""
    return [{"file": f"#{i:02d}（预演）", "shot_id": c.shot_id, "start": c.start, "end": c.end, "action": c.action,
             "source_name": c.source.get("title") or c.source.get("file_name") or c.video_id}
            for i, c in enumerate(sel.selected, 1)]


def diff(parent_dir: str | Path, new_rows: list[dict], sel: Selection) -> dict:
    old = {r["shot_id"]: r for r in load_manifest(parent_dir)}
    new = {r["shot_id"]: r for r in new_rows}
    reasons = {c.shot_id: c.reasons for c in sel.excluded}
    added = [new[s] for s in new if s not in old]
    removed = []
    for s, r in old.items():
        if s not in new:
            why = reasons.get(s) or [("NOT_IN_POOL", "该镜头已不在候选池")]
            removed.append({**r, "reasons": why})
    # 起止点差不到 0.05 秒（帧对齐、浮点取整）不算窗口调整，避免差异报告里出现噪声
    changed = [{"old": old[s], "new": new[s]} for s in new
               if s in old and max(abs(old[s]["start"] - new[s]["start"]), abs(old[s]["end"] - new[s]["end"])) > 0.05]
    kept = [s for s in new if s in old and s not in {c["new"]["shot_id"] for c in changed}]
    return {"parent": str(parent_dir), "request_changes": request_changes(parent_dir, sel),
            "added": added, "removed": removed, "changed": changed, "kept": len(kept)}


def to_markdown(d: dict) -> str:
    lines = [f"# 与上一版的差异\n", f"上一版：`{d['parent']}`\n"]
    if d.get("request_changes"):
        lines.append("## 需求变化\n")
        lines += [f"- {x}" for x in d["request_changes"]]
        lines.append("\n## 片段变化\n")
    lines.append(f"- 保留 {d['kept']} 段，新增 {len(d['added'])} 段，移除 {len(d['removed'])} 段，"
                 f"窗口调整 {len(d['changed'])} 段\n")
    if d["removed"]:
        lines.append("\n## 移除\n\n| 上一版编号 | 来源 | 原因 |\n|---|---|---|")
        for r in d["removed"]:
            why = "; ".join(f"{c}（{e}）" for c, e in r["reasons"])
            lines.append(f"| {r['file']} | {r['source_name']} | {why} |")
    if d["added"]:
        lines.append("\n## 新增\n\n| 编号 | 动作 | 来源 | 区间 |\n|---|---|---|---|")
        for r in d["added"]:
            lines.append(f"| {r['file']} | {r['action']} | {r['source_name']} | {r['start']:.2f}–{r['end']:.2f}s |")
    if d["changed"]:
        lines.append("\n## 窗口调整\n\n| 编号 | 来源 | 旧区间 | 新区间 |\n|---|---|---|---|")
        for c in d["changed"]:
            o, n = c["old"], c["new"]
            lines.append(f"| {n['file']} | {n['source_name']} | {o['start']:.2f}–{o['end']:.2f}s | "
                         f"{n['start']:.2f}–{n['end']:.2f}s |")
    return "\n".join(lines) + "\n"
