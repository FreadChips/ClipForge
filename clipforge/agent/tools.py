"""Agent 工具层：普通 Python 函数，返回精简的字典。MCP 服务端和自写的 Agent 循环都调用这里。

设计原则：
- Agent 只能通过工具碰数据，所有调用写审计日志（lake/agent_trace.jsonl）；
- 返回摘要，不返回大数据（列表截断，给出总数）；
- 错误信息要能指导下一步（告诉模型该怎么改）；
- 写操作两步确认：第一次调用只返回"将要做什么 + 确认码"，带确认码再调一次才执行。
"""

from __future__ import annotations

import functools
import hashlib
import json
import time
from collections import Counter
from pathlib import Path
from typing import Any

from clipforge.config import PipelineConfig, load_taxonomy, load_team_rules
from clipforge.core.operator import build_op
from clipforge.curate import diff as diffmod
from clipforge.curate.select import Selection, select
from clipforge.curate.spec import BASELINE_EXCLUDE, EXCLUDE_CODES, ORIENTATIONS, Request, ambiguities, validate
from clipforge.engine.store import Store
from clipforge.ops.shots import ShotDetector

MAX_ITEMS = 30  # 返回给模型的列表最多这么多条，其余只给总数

REQUEST_EXAMPLE = {
    "request_id": "req_xxx",
    "text": "需求原文",
    "quota": {"chop": 10, "stir": 10},
    "taxonomy_overrides": {"stir": {"include": ["whisk"]}, "chop": {"exclude": ["peel"]}},
    "constraints": {"duration_s": [4, 12], "min_short_side": 720, "orientation": "landscape"},
    "exclude": ["BLACK_FRAMES", "DUPLICATE", "HAS_SUBTITLE", "HAS_WATERMARK", "SLOW_MOTION"],
    "allow": [],
    "diversity": {"max_per_source_video": 2},
    "clarifications": [{"q": "打蛋算不算搅拌？", "a": "算"}],
    "threshold_overrides": {},
    "parent_pack": None,
    "review": "required",
}

# 用户没提到的设置用项目默认值补上。每段时长不在这里：它是核心需求，没写就必须问用户。
DEFAULTS = {"exclude": sorted(EXCLUDE_CODES), "min_short_side": 720, "max_per_source_video": 2, "review": "required"}


def with_defaults(request: dict) -> tuple[dict, list[str]]:
    """补上用户没提的设置，返回（生效的需求，补了哪些）。

    真实模型评测里踩过两次：
    1) 模型对用户说"已应用默认排除项"，实际导出的需求里 exclude 是空的；
    2) 用户没提排除项时模型写 exclude: []，用户说"不要字幕水印"时只写这两项、丢了黑屏和重复。
    所以默认值不靠模型记，由工具补，并把补了什么如实返回给模型：
    - 没写 exclude：用全部质检项（底线 + 慢动作）；
    - 写了 exclude（哪怕是空列表）：底线质检 BASELINE_EXCLUDE 始终补上，模型写的只能在此之上追加；
    - 确实要放开底线某一项，用 allow 明确写出（要先和用户确认）。
    """
    import copy

    r, applied = copy.deepcopy(request), []
    allow = set(r.get("allow") or [])
    if r.get("exclude") is None:
        r["exclude"] = [c for c in DEFAULTS["exclude"] if c not in allow]
        applied.append(f"排除项 exclude = {r['exclude']}（用户没提，用全部质检项）")
    else:
        missing = sorted(BASELINE_EXCLUDE - allow - set(r["exclude"]))
        if missing:
            r["exclude"] = list(r["exclude"]) + missing
            applied.append(f"补上底线质检 {missing}（黑屏、重复、字幕、水印对所有需求都生效，不能靠需求关掉）")
    if allow:
        applied.append(f"按 allow 放开了底线质检 {sorted(allow)}")
    cons = dict(r.get("constraints") or {})
    if cons.get("min_short_side") is None:
        cons["min_short_side"] = DEFAULTS["min_short_side"]
        applied.append(f"最短边 min_short_side = {DEFAULTS['min_short_side']}")
    r["constraints"] = cons
    div = dict(r.get("diversity") or {})
    if div.get("max_per_source_video") is None:
        div["max_per_source_video"] = DEFAULTS["max_per_source_video"]
        applied.append(f"同一原视频最多 {DEFAULTS['max_per_source_video']} 段")
    r["diversity"] = div
    if r.get("review") is None:
        r["review"] = DEFAULTS["review"]
        applied.append("需要人工复核")
    return r, applied


def effective_summary(req: Request) -> dict:
    """实际生效的设置（给模型向用户复述用）。"""
    return {"quota": req.quota, "duration_s": list(req.duration), "min_short_side": req.min_short_side,
            "orientation": req.orientation, "exclude": req.exclude, "max_per_source_video": req.max_per_source,
            "taxonomy_overrides": req.taxonomy_overrides, "review": req.review}


class ClipForgeTools:
    def __init__(self, root: str | Path = ".", out_root: str | Path | None = None) -> None:
        """root：项目目录（读配置、素材库）。out_root：产物写到哪（数据包、需求存档、审计日志），
        默认就是 root；评测时指向临时目录，不弄乱真实的 packs/。"""
        self.root = Path(root).resolve()
        self.out = Path(out_root).resolve() if out_root else self.root
        self.packs = self.out / "packs"
        self.cfg = PipelineConfig.load(self.root / "configs" / "pipeline.yaml")
        self.store = Store(self.root / self.cfg.lake)
        self.taxonomy = load_taxonomy(self.root / "configs" / "taxonomy.yaml")
        self.trace_path = (self.out / "agent_trace.jsonl") if out_root else (self.root / self.cfg.lake / "agent_trace.jsonl")
        self.trace_path.parent.mkdir(parents=True, exist_ok=True)

    # ---------------- 公共 ----------------
    def _trace(self, tool: str, args: dict, result: Any, ms: float) -> None:
        summary = {k: result[k] for k in ("ok", "error", "deliver", "status", "needs_confirmation") if k in result} \
            if isinstance(result, dict) else {}
        rec = {"ts": time.time(), "tool": tool, "args": args, "result": summary, "ms": round(ms, 1)}
        with open(self.trace_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")

    def _request(self, request: dict) -> tuple[Request | None, dict | None, list[str]]:
        """把模型给的字典补上默认值、变成 Request；返回（需求, 错误, 补了哪些默认值）。"""
        eff, applied = with_defaults(request)
        try:
            req = Request.from_dict(eff)
        except Exception as e:  # noqa: BLE001
            return None, {"ok": False, "error": str(e), "hint": "先调用 describe_catalog 看 request_example 的格式"}, applied
        errs = validate(req, self.taxonomy)
        if errs:
            return None, {"ok": False, "error": "需求校验未通过", "details": errs}, applied
        return req, None, applied

    def _select(self, req: Request) -> Selection:
        return select(self.store, req, self.cfg, self.taxonomy,
                      load_team_rules(self.root / "configs" / "team_rules.yaml"))

    @staticmethod
    def _name(c) -> str:
        return c.source.get("title") or c.source.get("file_name") or c.video_id

    # ---------------- 只读工具 ----------------
    def describe_catalog(self) -> dict:
        """素材库概况 + 语义层：有哪些动作、每个动作的边界子类、属性、团队规则、可用的排除项和需求格式。"""
        shots = self.store.shots(ShotDetector(**self.cfg.shots).key)
        n_shots = sum(len(v) for v in shots.values())
        ops = {}
        for o in self.cfg.enabled_ops():
            op = build_op(o["name"], o.get("params"))
            ops[op.name] = f"{len(self.store.done_units(op.name, op.key))}/{n_shots}"
        actions = {}
        for name, cls in self.taxonomy.get("classes", {}).items():
            subs = cls.get("subtypes", {}) or {}
            actions[name] = {"zh": cls.get("zh"), "definition": cls.get("definition"),
                             "boundary_subtypes": {s: subs[s].get("zh") for s in cls.get("boundary", []) or []},
                             "other_subtypes": {s: v.get("zh") for s, v in subs.items()
                                                if s not in (cls.get("boundary") or [])}}
        return {
            "ok": True,
            "library": {"videos": len(self.store.videos()), "shots": n_shots, "operators_done": ops},
            "actions": actions,
            "negatives": {k: v.get("zh") for k, v in (self.taxonomy.get("negatives") or {}).items()},
            "attributes": {k: v.get("zh") for k, v in (self.taxonomy.get("attributes") or {}).items()},
            "team_rules": [{"id": r["id"], "note": r.get("note"), "when": r["when"]}
                           for r in load_team_rules(self.root / "configs" / "team_rules.yaml")],
            "exclude_codes": sorted(EXCLUDE_CODES),
            "baseline_exclude": sorted(BASELINE_EXCLUDE),
            "rule_for_exclude": "baseline_exclude（黑屏、重复、字幕、水印）是底线质检，对所有需求始终生效，exclude 只能在此之上追加；"
                                "用户没提时慢动作也默认排除。确实要放开底线某一项（例如要带字幕的素材）时写进 allow，并且必须先问用户",
            "orientations": sorted(ORIENTATIONS),
            "packs": sorted(p.name for p in self.packs.glob("*") if (p / "pack.json").exists()),
            "request_example": REQUEST_EXAMPLE,
            "rule_for_clarification": "需求涉及的动作如果有 boundary_subtypes，而需求没说算不算，必须先问用户，"
                                      "把回答写进 taxonomy_overrides（include/exclude）和 clarifications",
        }

    def validate_request(self, request: dict) -> dict:
        """校验结构化需求：格式错误 + 必须先向用户澄清的问题 + 自动补上的默认值。"""
        eff, applied = with_defaults(request)
        try:
            req = Request.from_dict(eff)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e), "hint": "先调用 describe_catalog 看 request_example 的格式"}
        errs = validate(req, self.taxonomy)
        questions = [a["question"] for a in ambiguities(req, self.taxonomy)]
        return {"ok": not errs and not questions, "errors": errs, "need_clarification": questions,
                "applied_defaults": applied,
                "next": "先把 need_clarification 里的问题问用户" if questions else
                        ("修正 errors" if errs else "可以调用 preview_pack 预演")}

    def preview_pack(self, request: dict) -> dict:
        """预演（不切片、不写文件）：能交付多少段、漏斗、缺口、排除原因；带 parent_pack 时附上和上一版的差异。"""
        req, err, applied = self._request(request)
        if err:
            return err
        questions = [a["question"] for a in ambiguities(req, self.taxonomy)]
        sel = self._select(req)
        reasons = Counter(c.codes[0].split(":")[0] for c in sel.excluded)
        out = {
            "ok": True, "deliver": len(sel.selected),
            "effective": effective_summary(req),
            "applied_defaults": applied,
            "by_action": dict(Counter(c.action for c in sel.selected)),
            "shortfall": sel.shortfall,
            "funnel": [f"{s} {n}" for s, n in sel.funnel],
            "excluded_by_reason": dict(reasons.most_common()),
            "selected": [{"idx": i, "action": c.action, "source": self._name(c), "window": [c.start, c.end],
                          "score": round(c.score, 2), "review": c.review}
                         for i, c in enumerate(sel.selected[:MAX_ITEMS], 1)],
            "warnings": sel.warnings + ([f"有 {len(questions)} 个问题没澄清，结果可能不稳定：{questions}"]
                                        if questions else []),
        }
        if req.parent_pack:
            d = diffmod.diff(self.root / req.parent_pack, diffmod.preview_rows(sel), sel)
            out["diff_vs_parent"] = {
                "request_changes": d["request_changes"], "kept": d["kept"],
                "removed": [{"old_file": r["file"], "source": r["source_name"],
                             "reasons": [f"{c}（{e}）" for c, e in r["reasons"]]} for r in d["removed"]],
                "added": [{"source": r["source_name"], "action": r["action"]} for r in d["added"]],
                "window_changed": len(d["changed"]),
            }
        return out

    def explain_exclusion(self, request: dict, query: str) -> dict:
        """解释某段素材在这个需求下的结局。query 可以是视频 ID、标题里的词、shot_id 或文件名片段。"""
        req, err, _ = self._request(request)
        if err:
            return err
        sel = self._select(req)
        q = query.lower()
        selected_idx = {c.shot_id: i for i, c in enumerate(sel.selected, 1)}
        hits = []
        for c in sel.selected + sel.excluded:
            if q in c.shot_id.lower() or q in self._name(c).lower() or q in Path(c.path).name.lower():
                item = {"source": self._name(c), "file": Path(c.path).name, "shot": [c.shot_start, c.shot_end]}
                if c.shot_id in selected_idx:
                    item.update(result=f"入选，第 {selected_idx[c.shot_id]} 段", window=[c.start, c.end])
                else:
                    item.update(result="落选", stage=c.stage,
                                reasons=[f"{code}（{ev}）" for code, ev in c.reasons])
                item["evidence"] = {k: v for k, v in c.evidence.items() if not k.startswith("_")}
                hits.append(item)
        if not hits:
            return {"ok": False, "error": f"没有匹配 {query!r} 的镜头", "hint": "试试视频 ID 或标题里的英文词"}
        return {"ok": True, "matches": len(hits), "shots": hits[:MAX_ITEMS]}

    def diff_packs(self, old_pack: str, new_pack: str) -> dict:
        """对比两个数据包：需求变化 + 片段的保留/新增/移除。"""
        a, b = self.packs / old_pack, self.packs / new_pack
        for p in (a, b):
            if not (p / "manifest.jsonl").exists():
                return {"ok": False, "error": f"数据包 {p.name} 不存在",
                        "hint": f"可用的数据包：{self.describe_catalog()['packs']}"}
        old = {r["shot_id"]: r for r in diffmod.load_manifest(a)}
        new = {r["shot_id"]: r for r in diffmod.load_manifest(b)}
        meta = lambda p: json.loads((p / "pack.json").read_text(encoding="utf-8"))  # noqa: E731
        return {"ok": True,
                "old": {"name": old_pack, **{k: meta(a)[k] for k in ("status", "n_clips")}},
                "new": {"name": new_pack, **{k: meta(b)[k] for k in ("status", "n_clips")}},
                "kept": len(set(old) & set(new)),
                "added": [new[s]["source_name"] for s in new if s not in old],
                "removed": [old[s]["source_name"] for s in old if s not in new],
                "diff_report": (b / "diff_from_parent.md").read_text(encoding="utf-8")[:3000]
                if (b / "diff_from_parent.md").exists() else None}


def traced(name: str):
    """给工具方法加审计：记录参数、结果摘要、耗时；异常也记下来并转成能指导下一步的错误。"""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(self: ClipForgeTools, *args, **kwargs):
            t0 = time.time()
            try:
                res = fn(self, *args, **kwargs)
            except Exception as e:  # noqa: BLE001
                res = {"ok": False, "error": f"{type(e).__name__}: {e}"}
            self._trace(name, kwargs or {"args": args}, res, (time.time() - t0) * 1000)
            return res
        return wrapper
    return deco


for _n in ("describe_catalog", "validate_request", "preview_pack", "explain_exclusion", "diff_packs"):
    setattr(ClipForgeTools, _n, traced(_n)(getattr(ClipForgeTools, _n)))


def make_token(tool: str, args: dict) -> str:
    """确认码 = 工具名 + 参数的哈希：参数改了，确认码就失效（防止"确认的是 A、执行的是 B"）。"""
    raw = tool + json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha1(raw.encode()).hexdigest()[:8]


# ---------------- 写操作（两步确认） ----------------
import re  # noqa: E402

import yaml  # noqa: E402

from clipforge.curate.pack import build_pack  # noqa: E402
from clipforge.curate.select import CMP  # noqa: E402

SAFE_NAME = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
TEAM_RULES_HEADER = """# 团队规则：对所有需求自动生效，并写进每个数据包的 Data Card
# 两种写法：
#   when: {op: <算子>, field: <输出字段>, cmp: "<=", value: 2}   直接比算子的测量值
#   when: {attr: <taxonomy 里的属性>, cmp: "<", value: 0.8}      比零样本属性得分（要交付的窗口里判为"是"的帧比例）
# when 是"保留"的条件：不满足就以 TEAM_RULE:<id> 排除
"""


def _needs_confirmation(tool: str, args: dict, plan: dict, next_step: str | None = None) -> dict:
    return {"ok": True, "needs_confirmation": True, "plan": plan, "confirm_token": make_token(tool, args),
            "next": next_step or "把 plan 讲给用户听，用户同意后，用完全相同的参数再调一次，并带上 confirm_token"}


def export_pack(self: ClipForgeTools, request: dict, pack_name: str, confirm_token: str = "") -> dict:
    """真正切片出包（写文件）。第一次调用返回计划和确认码；用户同意后带确认码再调一次才执行。"""
    if not SAFE_NAME.match(pack_name):
        return {"ok": False, "error": "pack_name 只能用字母、数字、下划线、连字符，最长 64 个字符"}
    out = self.packs / pack_name
    if out.exists():
        return {"ok": False, "error": f"数据包 {pack_name} 已存在", "hint": "换一个名字，例如加上 _v2"}
    req, err, applied = self._request(request)
    if err:
        return err
    questions = [a["question"] for a in ambiguities(req, self.taxonomy)]
    if questions:  # 护栏：没澄清的需求不允许出包
        return {"ok": False, "error": "还有边界问题没澄清，不能出包", "need_clarification": questions}
    if not SAFE_NAME.match(req.request_id):
        return {"ok": False, "error": "request_id 只能用字母、数字、下划线、连字符"}
    args = {"request": request, "pack_name": pack_name}
    sel = self._select(req)
    if not sel.selected:  # 护栏：一段都交付不了时不出空包，让模型回去和用户商量怎么放宽
        top = Counter(c.codes[0].split(":")[0] for c in sel.excluded).most_common(3)
        return {"ok": False, "error": "按这个需求一段都交付不了，不出空包",
                "main_reasons": dict(top), "next": "把主要原因告诉用户，问要不要放宽条件（时长、方向、类别等）"}
    if confirm_token != make_token("export_pack", args):
        return _needs_confirmation("export_pack", args, {
            "will_write": [f"packs/{pack_name}/（{len(sel.selected)} 段切片 + manifest + 排除清单 + Data Card）",
                           f"configs/requests/agent/{req.request_id}.yaml（需求存档，离开 Agent 也能复跑）"],
            "deliver": len(sel.selected), "shortfall": sel.shortfall,
            "effective": effective_summary(req), "applied_defaults": applied,
            "parent": req.parent_pack},
            next_step="如果 deliver 和 shortfall 和你刚给用户看的预演一致、用户也已经同意出包，就在这一轮直接用完全相同的参数"
                      "加上 confirm_token 再调一次执行，不用再问一遍；不一致就把差异讲给用户，等用户再确认")
    rdir = self.out / "configs" / "requests" / "agent"
    rdir.mkdir(parents=True, exist_ok=True)
    (rdir / f"{req.request_id}.yaml").write_text(  # 存档的是补上默认值之后、实际生效的需求
        yaml.safe_dump(req.raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
    acc, path = build_pack(sel, out, parent_dir=(self.root / req.parent_pack) if req.parent_pack else None)
    return {"ok": True, "status": acc.status, "pack": f"packs/{pack_name}", "clips": len(sel.selected),
            "effective_request": req.raw, "applied_defaults": applied,
            "checks": [f"{'通过' if c['passed'] else '未通过'} {c['name']} {c['detail']}".strip() for c in acc.checks]}


def submit_review(self: ClipForgeTools, pack_name: str, decisions: list[dict], reviewer: str = "",
                  confirm_token: str = "") -> dict:
    """记录用户对某个数据包里片段的复核意见，例如 [{"idx": 3, "verdict": "reject", "reason": "有字幕"}]。
    驳回按镜头生效（之后所有需求都排除），通过按窗口生效。需要两步确认。"""
    mpath = self.packs / pack_name / "manifest.jsonl"
    if not mpath.exists():
        return {"ok": False, "error": f"数据包 {pack_name} 不存在"}
    rows = {r["idx"]: r for r in diffmod.load_manifest(mpath.parent)}
    errors, records = [], []
    for d in decisions:
        idx, verdict, reason = int(d.get("idx", -1)), str(d.get("verdict", "")).lower(), str(d.get("reason", ""))
        if idx not in rows:
            errors.append(f"第 {idx} 段不存在（这个包有 {len(rows)} 段）")
        elif verdict not in ("approve", "reject", "withdraw"):
            errors.append(f"第 {idx} 段：verdict 只能是 approve、reject 或 withdraw（撤销）")
        elif verdict != "approve" and not reason.strip():
            errors.append(f"第 {idx} 段：驳回或撤销必须写原因")
        else:
            records.append({"shot_id": rows[idx]["shot_id"], "window_id": rows[idx]["window_id"], "verdict": verdict,
                            "reason": reason.strip(), "reviewer": reviewer or "agent", "pack": f"packs/{pack_name}"})
    if errors:
        return {"ok": False, "error": "复核意见不合格，没有写入", "details": errors}
    args = {"pack_name": pack_name, "decisions": decisions, "reviewer": reviewer}
    if confirm_token != make_token("submit_review", args):
        return _needs_confirmation("submit_review", args, {
            "will_record": [f"第 {d['idx']} 段 {rows[int(d['idx'])]['source_name']}：{d['verdict']}"
                            + (f"（{d['reason']}）" if d.get("reason") else "") for d in decisions],
            "effect": "驳回的镜头之后所有需求都会排除；通过的窗口再次交付时算已复核"})
    self.store.add_reviews(records)
    return {"ok": True, "recorded": len(records),
            "next": "重新 preview_pack / export_pack 时，驳回的片段会被排除，空出的名额由候补补上（候补需要再复核）"}


def set_team_rule(self: ClipForgeTools, rule: dict, confirm_token: str = "") -> dict:
    """新增或替换一条团队规则（对所有需求生效）。第一次调用返回规则和对最近一个数据包的影响预估；确认后才写入。"""
    rid, w = str(rule.get("id", "")), rule.get("when") or {}
    errs = []
    if not SAFE_NAME.match(rid):
        errs.append("id 只能用字母、数字、下划线、连字符")
    if w.get("cmp") not in CMP:
        errs.append(f"cmp 只能是 {sorted(CMP)}")
    if not isinstance(w.get("value"), (int, float)):
        errs.append("value 必须是数字")
    attrs = self.taxonomy.get("attributes") or {}
    if "attr" in w and w["attr"] not in attrs:
        errs.append(f"属性 {w['attr']!r} 不存在，可用：{sorted(attrs)}（新属性要先在 taxonomy.yaml 里写描述）")
    if "attr" not in w and not ("op" in w and "field" in w):
        errs.append("when 要么写 {attr, cmp, value}，要么写 {op, field, cmp, value}")
    if errs:
        return {"ok": False, "error": "规则不合格", "details": errs}
    rule = {"id": rid, "added_by": rule.get("added_by", "agent"), "when": w, "note": rule.get("note", "")}
    path = self.root / "configs" / "team_rules.yaml"
    rules = [r for r in load_team_rules(path) if r["id"] != rid]

    # 影响预估：用最近一个数据包的需求，对比"加这条规则前后"会少哪些片段
    impact = None
    packs = sorted((p for p in self.packs.glob("*") if (p / "recipe.yaml").exists()),
                   key=lambda p: p.stat().st_mtime)
    if packs:
        raw = yaml.safe_load((packs[-1] / "recipe.yaml").read_text(encoding="utf-8"))
        raw.pop("resolved", None)
        req = Request.from_dict(raw)
        before = {c.shot_id for c in select(self.store, req, self.cfg, self.taxonomy, rules).selected}
        after = select(self.store, req, self.cfg, self.taxonomy, rules + [rule])
        lost = [c for c in after.excluded if c.shot_id in before and c.codes[0] == f"TEAM_RULE:{rid}"]
        impact = {"pack": packs[-1].name, "would_remove": [f"{self._name(c)}（{c.reasons[0][1]}）" for c in lost]}
    args = {"rule": rule}
    if confirm_token != make_token("set_team_rule", args):
        return _needs_confirmation("set_team_rule", args, {
            "rule": rule, "replaces_existing": rid in {r["id"] for r in load_team_rules(path)},
            "impact_on_latest_pack": impact, "scope": "对之后所有需求生效，并写进 Data Card"})
    path.write_text(TEAM_RULES_HEADER + yaml.safe_dump({"rules": rules + [rule]}, allow_unicode=True,
                                                       sort_keys=False), encoding="utf-8")
    return {"ok": True, "saved": rid, "total_rules": len(rules) + 1}


for _n, _fn in (("export_pack", export_pack), ("submit_review", submit_review), ("set_team_rule", set_team_rule)):
    setattr(ClipForgeTools, _n, traced(_n)(_fn))
