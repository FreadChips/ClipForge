"""结构化需求（recipe）的加载、校验与歧义检查。

歧义检查是 Agent 澄清的依据：需求涉及的动作类别里，带 boundary 的子类
如果既没被 include 也没被 exclude，就必须先问清楚。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from clipforge.config import load_yaml

EXCLUDE_CODES = {"BLACK_FRAMES", "DUPLICATE", "SLOW_MOTION", "HAS_SUBTITLE", "HAS_WATERMARK"}
ORIENTATIONS = {"any", "landscape", "portrait"}
# 底线质检：对训练数据始终生效，需求里写的 exclude 只能在此之上追加。
# 确实要放开某一项（例如做 OCR 训练数据恰恰需要带字幕的素材），在需求里用 allow 明确写出，并且要先和用户确认。
# 慢动作不算底线：有的任务就要慢动作素材，它只是"用户没提时默认排除"。
BASELINE_EXCLUDE = {"BLACK_FRAMES", "DUPLICATE", "HAS_SUBTITLE", "HAS_WATERMARK"}


@dataclass
class Request:
    request_id: str
    text: str
    quota: dict[str, int]
    constraints: dict[str, Any]
    exclude: list[str] = field(default_factory=list)
    clarifications: list[dict] = field(default_factory=list)
    taxonomy_overrides: dict[str, dict] = field(default_factory=dict)
    diversity: dict[str, Any] = field(default_factory=dict)
    review: str = "required"
    threshold_overrides: dict[str, float] = field(default_factory=dict)
    parent_pack: str | None = None
    export: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def load(cls, path: str | Path) -> Request:
        return cls.from_dict(load_yaml(path))

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Request:
        """Agent 传进来的是字典（结构化需求），和 yaml 文件里的结构完全一样。"""
        missing = [k for k in ("request_id", "quota") if k not in d]
        if missing:
            raise ValueError(f"需求缺少必填字段 {missing}")
        return cls(
            request_id=d["request_id"], text=d.get("text", ""), quota=d["quota"],
            constraints=d.get("constraints", {}), exclude=d.get("exclude", []),
            clarifications=d.get("clarifications", []),
            taxonomy_overrides=d.get("taxonomy_overrides", {}) or {},
            diversity=d.get("diversity", {}) or {}, review=d.get("review", "required"),
            threshold_overrides=d.get("threshold_overrides", {}) or {},
            parent_pack=d.get("parent_pack"), export=d.get("export", {}) or {}, raw=d,
        )

    @property
    def actions_any(self) -> bool:
        return list(self.quota) == ["any"]

    @property
    def duration(self) -> tuple[float, float]:
        lo, hi = self.constraints.get("duration_s", [0, 1e9])
        return float(lo), float(hi)

    @property
    def min_short_side(self) -> int:
        return int(self.constraints.get("min_short_side", 0))

    @property
    def orientation(self) -> str:
        """画面方向：landscape（横屏）/ portrait（竖屏）/ any（不限，默认）。"""
        return str(self.constraints.get("orientation", "any"))

    @property
    def max_per_source(self) -> int:
        return int(self.diversity.get("max_per_source_video", 10**9))


def validate(req: Request, taxonomy: dict) -> list[str]:
    """返回错误列表（空列表表示通过）。"""
    errs = []
    classes = taxonomy.get("classes", {})
    if not req.quota:
        errs.append(f"quota 不能为空，至少要一个动作类别：{sorted(classes)} 或 any")
    for c, n in req.quota.items():
        if c != "any" and c not in classes:
            errs.append(f"未知动作类别 {c!r}，可用：{sorted(classes)} 或 any")
        if not isinstance(n, int) or n <= 0:
            errs.append(f"{c} 的数量必须是正整数")
    if "any" in req.quota and len(req.quota) > 1:
        errs.append("any 不能和具体类别混用")
    bad = set(req.exclude) - EXCLUDE_CODES
    if bad:
        errs.append(f"未知排除项 {sorted(bad)}，可用：{sorted(EXCLUDE_CODES)}")
    bad_allow = set(req.raw.get("allow") or []) - BASELINE_EXCLUDE
    if bad_allow:
        errs.append(f"allow 只能放开底线质检 {sorted(BASELINE_EXCLUDE)}，{sorted(bad_allow)} 不是底线项"
                    f"（不想排除慢动作，直接不写进 exclude 即可）")
    lo, hi = req.duration
    if "duration_s" not in req.constraints:
        errs.append("没写每段时长（constraints.duration_s），这是核心需求，先问用户每段要多长，例如 [4, 12]")
    elif lo <= 0 or hi < lo:
        errs.append(f"时长范围无效：{req.duration}，需要 [最短秒数, 最长秒数]，且最短 > 0")
    if req.orientation not in ORIENTATIONS:
        errs.append(f"未知画面方向 {req.orientation!r}，可用：{sorted(ORIENTATIONS)}")
    for c, ov in req.taxonomy_overrides.items():
        subs = classes.get(c, {}).get("subtypes", {}) or {}
        for s in (ov.get("include", []) or []) + (ov.get("exclude", []) or []):
            if s not in subs:
                errs.append(f"{c} 没有子类 {s!r}，可用：{sorted(subs)}")
    return errs


def ambiguities(req: Request, taxonomy: dict) -> list[dict]:
    """需要先澄清的问题。"""
    out = []
    classes = taxonomy.get("classes", {})
    for c in req.quota:
        if c == "any":
            continue
        cls = classes.get(c, {})
        ov = req.taxonomy_overrides.get(c, {})
        decided = set(ov.get("include", []) or []) | set(ov.get("exclude", []) or [])
        for s in cls.get("boundary", []) or []:
            if s not in decided:
                sub = cls["subtypes"][s]
                out.append({"class": c, "subtype": s,
                            "question": f"「{sub.get('zh', s)}」算不算「{cls.get('zh', c)}」？"})
    return out
