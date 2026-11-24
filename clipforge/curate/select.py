"""选择：把需求 + 团队规则作用在已缓存的特征上，产出入选片段和带原因码的排除清单。

这一步不调用任何模型（动作打分只用缓存的图像嵌入做矩阵乘法），
所以改时长、改数量、改阈值都只需要重新选择，不用重跑 pipeline。

阶段（漏斗）：
  A 镜头级质检：NOT_COMPUTED / REVIEW_REJECTED / LOW_RES / WRONG_ORIENTATION / SLOW_MOTION / HAS_WATERMARK / HAS_SUBTITLE
  B 窗口搜索：在镜头内找不含黑屏/冻帧、满足时长的连续区间 → BLACK_FRAMES / TOO_SHORT
  C 动作匹配：ACTION_MISMATCH
  D 去重：DUPLICATE_OF:<shot_id>
  E 团队规则：TEAM_RULE:<id>
  F 名额与多样性：SOURCE_CAP / QUOTA_FILLED（合格的候补）
"""

from __future__ import annotations

import operator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from clipforge.config import PipelineConfig
from clipforge.core.ids import window_id
from clipforge.core.operator import FRAME_SPECS, build_op
from clipforge.curate.spec import Request, ambiguities
from clipforge.engine.store import Store
from clipforge.media.probe import PROBE_KEY
from clipforge.ops.phash import hamming
from clipforge.ops.shots import ShotDetector

CMP = {"<=": operator.le, "<": operator.lt, ">=": operator.ge, ">": operator.gt, "==": operator.eq,
       "!=": operator.ne}

STAGES = ["全部镜头", "A 镜头级质检", "B 时长/黑屏", "C 动作匹配", "D 去重", "E 团队规则", "F 名额"]


@dataclass
class Candidate:
    shot_id: str
    video_id: str
    path: str
    source: dict
    shot_start: float
    shot_end: float
    short_side: int
    fps: float
    width: int = 0
    height: int = 0
    start: float | None = None
    end: float | None = None
    action: str | None = None
    score: float = 0.0
    window_id: str | None = None
    review: str = "pending"            # pending / approved（这个窗口复核通过过）
    reasons: list[tuple[str, str]] = field(default_factory=list)
    stage: str | None = None
    evidence: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.reasons

    def fail(self, stage: str, code: str, evidence: str) -> None:
        self.reasons.append((code, evidence))
        self.stage = self.stage or stage

    @property
    def codes(self) -> list[str]:
        return [c for c, _ in self.reasons]


@dataclass
class Selection:
    request: Request
    selected: list[Candidate]
    excluded: list[Candidate]
    funnel: list[tuple[str, int]]
    shortfall: dict[str, int]
    warnings: list[str]
    op_keys: dict[str, str]
    thresholds: dict[str, float]
    team_rules: list[dict]


# ---- 叠加文字（字幕、文字水印）：读 OCR v3 的识别结果，判定都在这里做 ----

def text_evidence(o: dict, th: dict) -> dict:
    """frac：能认出像样文字的采样点占比；corner：这些文字框落在四角的比例；sample：认出来的文字（给人看）。

    "像样的文字" = 识别置信度够高、去掉空白后至少 ocr_min_chars 个字符。
    纹理被误框时，识别结果通常置信度低或只有一两个符号，在这一步就被挡掉。
    """
    hit = boxes = corners = 0
    seen: dict[str, int] = {}
    for flat, texts, scores in zip(o["boxes"], o["texts"], o["scores"]):
        good = [i for i, (tx, sc) in enumerate(zip(texts, scores))
                if sc >= th["ocr_min_score"] and len("".join(tx.split())) >= th["ocr_min_chars"]]
        hit += bool(good)
        for i in good:
            x0, y0, x1, y1 = flat[4 * i:4 * i + 4]
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
            boxes += 1
            corners += (cx < 0.3 or cx > 0.7) and (cy < 0.25 or cy > 0.75)
            seen[texts[i]] = seen.get(texts[i], 0) + 1
    return {"frac": hit / max(1, len(o["boxes"])), "corner": corners / max(1, boxes),
            "sample": max(seen, key=seen.get) if seen else ""}


def overlay_code(tx: dict | None, vit_prob: float | None, th: dict) -> tuple[str, str] | None:
    """判断叠加物：有文字时按位置分成字幕 / 水印；没有文字时才看水印模型（它分不清字幕和水印，只用来补图形 logo）。"""
    if tx is not None and tx["frac"] >= th["text_frame_frac"]:
        code = "HAS_WATERMARK" if tx["corner"] >= 0.5 else "HAS_SUBTITLE"
        return code, f"文字「{tx['sample'][:24]}」，{tx['frac']:.0%} 的采样点有，{tx['corner']:.0%} 在四角"
    if vit_prob is not None and vit_prob >= th["watermark_prob"]:
        return "HAS_WATERMARK", f"水印模型概率 {vit_prob:.2f}，没有识别到文字"
    return None


def required_ops(req: Request, team_rules: list[dict], enabled: set[str]) -> list[str]:
    ops = ["quality"]
    for code, op in [("DUPLICATE", "phash"), ("SLOW_MOTION", "slowmo")]:
        if code in req.exclude:
            ops.append(op)
    if {"HAS_SUBTITLE", "HAS_WATERMARK"} & set(req.exclude):
        # 只排除水印、又没装 OCR 时，可以只靠水印模型；其余情况都需要 OCR（没算过就报 NOT_COMPUTED，不悄悄放过）
        if "ocr" in enabled or "HAS_SUBTITLE" in req.exclude or "wmvit" not in enabled:
            ops.append("ocr")
        if "HAS_WATERMARK" in req.exclude and "wmvit" in enabled:
            ops.append("wmvit")
    if not req.actions_any:
        ops.append("embed")
    for r in team_rules:
        op = r["when"].get("op") or "embed"  # 按属性写的规则（when.attr）用缓存的图像向量
        if op not in ops:
            ops.append(op)
    return ops


def _runs(ok: np.ndarray) -> list[tuple[int, int]]:
    runs, i = [], 0
    while i < len(ok):
        if ok[i]:
            j = i
            while j + 1 < len(ok) and ok[j + 1]:
                j += 1
            runs.append((i, j))
            i = j + 1
        else:
            i += 1
    return runs


def best_window(t: np.ndarray, ok: np.ndarray, score: np.ndarray, shot_start: float, shot_end: float,
                dmin: float, dmax: float, step: float) -> tuple[float, float, float] | None:
    """在不含坏帧的连续区间里，找时长 = min(dmax, 区间长度) 且平均分最高的窗口。"""
    best = None
    for i, j in _runs(ok):
        r0 = shot_start if i == 0 else float(t[i])
        r1 = shot_end if j == len(t) - 1 else min(shot_end, float(t[j]) + step)
        dur = r1 - r0
        if dur + 1e-6 < dmin:
            continue
        length = min(dmax, dur)
        k = 0
        while r0 + k * step + length <= r1 + 1e-6:
            s = r0 + k * step
            m = (t >= s - 1e-6) & (t < s + length - 1e-6)
            val = float(score[m].mean()) if m.any() else 0.0
            if best is None or (val, length) > (best[2], best[1] - best[0]):
                best = (round(s, 2), round(s + length, 2), val)
            k += 1
    return best


def select(store: Store, req: Request, cfg: PipelineConfig, taxonomy: dict,
           team_rules: list[dict]) -> Selection:
    th = {**cfg.thresholds, **req.threshold_overrides}
    warnings = [f"未澄清：{a['question']}（暂按单独类别处理，不计入需求）" for a in ambiguities(req, taxonomy)]
    unknown = sorted(set(req.threshold_overrides) - set(cfg.thresholds))
    if unknown:  # 阈值改过名的旧需求：不能悄悄不生效
        warnings.append(f"需求里的阈值 {unknown} 已不存在，没有生效；可用：{sorted(cfg.thresholds)}")
    ops = required_ops(req, team_rules, {o["name"] for o in cfg.enabled_ops()})
    op_keys = {n: build_op(n, cfg.op_params(n)).key for n in ops}
    feats = {n: store.features(n, k) for n, k in op_keys.items()}
    detector = ShotDetector(**cfg.shots)
    probes = store.features("probe", PROBE_KEY)
    videos = {v["video_id"]: v for v in store.videos()}

    cands: list[Candidate] = []
    for vid, shots in store.shots(detector.key).items():
        if vid not in videos or vid not in probes:
            continue
        p = probes[vid]
        for s in shots:
            cands.append(Candidate(shot_id=s["shot_id"], video_id=vid, path=videos[vid]["path"],
                                   source=videos[vid]["source"], shot_start=s["start"], shot_end=s["end"],
                                   short_side=p["short_side"], fps=p["fps"], width=p["width"], height=p["height"]))
    funnel = [(STAGES[0], len(cands))]
    alive = lambda: [c for c in cands if c.ok]  # noqa: E731
    rejected, approved = store.reviews()  # 复核结果对所有需求生效

    # ---- A 镜头级质检（记录全部命中的原因） ----
    for c in cands:
        missing = [n for n in ops if c.shot_id not in feats[n]]
        if missing:
            c.fail("A", "NOT_COMPUTED", ",".join(missing))
            continue
        if c.shot_id in rejected:  # 人工复核驳回过：内容问题，换哪个窗口都不行
            r = rejected[c.shot_id]
            c.fail("A", "REVIEW_REJECTED", f"{r['reason']}（{r['reviewer'] or '复核员'}，{Path(r['pack']).name}）")
        if c.short_side < req.min_short_side:
            c.fail("A", "LOW_RES", f"short_side={c.short_side}")
        if req.orientation != "any":
            actual = "landscape" if c.width > c.height else "portrait" if c.height > c.width else "square"
            if actual not in (req.orientation, "square"):  # 正方形两种方向都算符合
                c.fail("A", "WRONG_ORIENTATION", f"{c.width}x{c.height}，需要 {req.orientation}")
        if "SLOW_MOTION" in req.exclude and feats["slowmo"][c.shot_id]["kw_hit"]:
            c.fail("A", "SLOW_MOTION", f"keyword={feats['slowmo'][c.shot_id]['evidence']}")
        if {"HAS_SUBTITLE", "HAS_WATERMARK"} & set(req.exclude):
            tx = text_evidence(feats["ocr"][c.shot_id], th) if "ocr" in ops else None
            vit = feats["wmvit"][c.shot_id]["prob"] if "wmvit" in ops else None
            if tx is not None:
                c.evidence.update(text_frac=round(tx["frac"], 2), text_sample=tx["sample"][:24])
            if vit is not None:
                c.evidence["watermark_prob"] = round(vit, 2)
            found = overlay_code(tx, vit, th)
            if found and found[0] in req.exclude:
                c.fail("A", *found)
    funnel.append((STAGES[1], len(alive())))

    # ---- B 窗口搜索 + C 动作匹配 ----
    dmin, dmax = req.duration
    step = 1.0 / FRAME_SPECS["sem"].fps
    scorer = None
    if not req.actions_any:
        from clipforge.curate.actions import ActionScorer

        scorer = ActionScorer(store, req, taxonomy, cfg.action_model)
    window_ok = []
    for c in alive():
        q = feats["quality"][c.shot_id]
        t = np.asarray(q["t"], dtype=float)
        bad = np.asarray(q["black"], dtype=bool) | np.asarray(q["frozen"], dtype=bool)
        ok = ~bad
        shot_dur = c.shot_end - c.shot_start
        c.evidence["black_ratio"] = round(float(q["black_ratio"]), 2)
        if shot_dur + 1e-6 < dmin or len(t) == 0:
            # 整段都是黑屏时优先报 BLACK_FRAMES：对看排除清单的人，"这段是黑屏"比"这段太短"有用
            all_black = len(t) > 0 and bool(np.asarray(q["black"], dtype=bool).all())
            code = "BLACK_FRAMES" if all_black else "TOO_SHORT"
            c.fail("B", code, f"shot={shot_dur:.2f}s < {dmin:g}s, black_ratio={q['black_ratio']:.2f}")
            continue
        if scorer is None:
            sharp = np.asarray(q["sharp"], dtype=float)
            options = {"any": sharp / (sharp.max() + 1e-6)}
        else:
            e = feats["embed"][c.shot_id]
            probs = scorer.probs(e["emb"])
            options = {r: probs[:, scorer.names.index(r)] for r in scorer.requested}
            c.evidence["_probs"] = probs
        best = None
        for action, sc in options.items():
            w = best_window(t, ok, sc, c.shot_start, c.shot_end, dmin, dmax, step)
            if w and (best is None or w[2] > best[3]):
                best = (action, *w)
        if best is None:
            runs = [((t[j] + step) - t[i]) for i, j in _runs(ok)] or [0.0]
            code = "BLACK_FRAMES" if bad.any() and np.asarray(q["black"]).any() else "TOO_SHORT"
            c.fail("B", code, f"longest_clean={max(runs):.1f}s, shot={shot_dur:.1f}s, "
                              f"black_ratio={q['black_ratio']:.2f}")
            continue
        c.action, c.start, c.end, c.score = best
        c.window_id = window_id(c.video_id, c.start, c.end)
        if c.window_id in approved:  # 同一个窗口复核通过过；窗口变了就是另一段片段，要重新复核
            c.review = "approved"
        window_ok.append(c)
    funnel.append((STAGES[2], len(alive())))

    if scorer is not None:
        for c in window_ok:
            probs = c.evidence.pop("_probs")
            q = np.asarray(feats["quality"][c.shot_id]["t"], dtype=float)
            m = (q >= c.start - 1e-6) & (q < c.end - 1e-6)
            mean = probs[m].mean(axis=0)
            top = scorer.names[int(mean.argmax())]
            p_act = float(mean[scorer.names.index(c.action)])
            c.evidence["action_top"] = f"{top}:{mean.max():.2f}"
            if top != c.action or p_act < th["action_min_prob"]:
                c.fail("C", "ACTION_MISMATCH", f"top={top}:{mean.max():.2f}, {c.action}={p_act:.2f}")
    funnel.append((STAGES[3], len(alive())))

    # ---- D 去重 ----
    if "DUPLICATE" in req.exclude:
        pool = alive()
        parent = list(range(len(pool)))

        def find(i: int) -> int:
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        dist: dict[tuple[int, int], int] = {}
        for i in range(len(pool)):
            hi = feats["phash"][pool[i].shot_id]["hashes"]
            for j in range(i + 1, len(pool)):
                hj = feats["phash"][pool[j].shot_id]["hashes"]
                d = min((hamming(a, b) for a in hi for b in hj), default=64)
                if d <= th["dup_hamming"]:
                    dist[(i, j)] = d
                    parent[find(i)] = find(j)
        groups: dict[int, list[int]] = {}
        for i in range(len(pool)):
            groups.setdefault(find(i), []).append(i)
        for members in groups.values():
            if len(members) < 2:
                continue
            win = max(members, key=lambda i: (pool[i].short_side, pool[i].score, pool[i].end - pool[i].start))
            for i in members:
                if i != win:
                    d = dist.get((min(i, win), max(i, win)), "≤" + str(int(th["dup_hamming"])))
                    pool[i].fail("D", f"DUPLICATE_OF:{pool[win].shot_id}", f"hamming={d}")
    funnel.append((STAGES[4], len(alive())))

    # ---- E 团队规则 ----
    # 两种写法：when: {op, field, cmp, value} 直接比算子输出的某个字段；
    #          when: {attr, cmp, value} 比零样本属性得分（只看要交付的窗口里的帧）
    attr_scorer = None
    if any("attr" in r["when"] for r in team_rules):
        from clipforge.curate.actions import AttributeScorer

        attr_scorer = AttributeScorer(store, taxonomy, cfg.action_model)
    for c in alive():
        for r in team_rules:
            w = r["when"]
            if "attr" in w:
                e = feats["embed"].get(c.shot_id)
                if e is None:
                    c.fail("E", "NOT_COMPUTED", "embed")
                    break
                t = np.asarray(e["t"], dtype=float)
                m = (t >= c.start - 1e-6) & (t < c.end - 1e-6)
                val = attr_scorer.score(w["attr"], np.asarray(e["emb"], dtype=np.float32)[m])
                c.evidence[w["attr"]] = round(val, 2)
                field_name = w["attr"]
            else:
                row = feats[w["op"]].get(c.shot_id)
                if row is None:
                    c.fail("E", "NOT_COMPUTED", w["op"])
                    break
                val, field_name = row[w["field"]], w["field"]
            if not CMP[w["cmp"]](val, w["value"]):
                shown = f"{val:.2f}" if isinstance(val, float) else str(val)
                c.fail("E", f"TEAM_RULE:{r['id']}", f"{field_name}={shown}，规则要求 {w['cmp']} {w['value']}")
                break
    funnel.append((STAGES[5], len(alive())))

    # ---- F 名额与多样性：全局按分数从高到低挑 ----
    taken = {k: 0 for k in req.quota}
    per_source: dict[str, int] = {}
    selected = []
    pool = sorted(alive(), key=lambda c: c.score, reverse=True)
    for c in pool:
        key = "any" if req.actions_any else c.action
        if taken.get(key, 0) >= req.quota.get(key, 0):
            c.fail("F", "QUOTA_FILLED", f"score={c.score:.3f}（合格候补）")
        elif per_source.get(c.video_id, 0) >= req.max_per_source:
            c.fail("F", "SOURCE_CAP", f"同一原视频已有 {per_source[c.video_id]} 段")
        else:
            taken[key] += 1
            per_source[c.video_id] = per_source.get(c.video_id, 0) + 1
            selected.append(c)
    funnel.append((STAGES[6], len(selected)))

    shortfall = {k: n - taken.get(k, 0) for k, n in req.quota.items() if taken.get(k, 0) < n}
    excluded = [c for c in cands if not c.ok]
    n_missing = sum(1 for c in excluded if "NOT_COMPUTED" in c.codes)
    if n_missing:
        warnings.append(f"{n_missing} 个镜头缺少必要特征（NOT_COMPUTED），先运行 clipforge run")
    return Selection(request=req, selected=selected, excluded=excluded, funnel=funnel, shortfall=shortfall,
                     warnings=warnings, op_keys=op_keys, thresholds=th, team_rules=team_rules)
