"""Agent 评测：在需求变体集（data/eval/agent_cases.yaml）上跑 Agent，按实际发生的对话打分。

指标：
- 澄清召回：需要澄清的用例里，Agent 第一轮先问了（没直接出包），且最后导出的边界决定和用户回答一致
- 不多问：需求已经说清楚的用例里，Agent 没有停下来问
- 交付正确：该出包的出了，导出需求的关键字段（数量、时长、方向、边界决定）都对
- 正确拒绝：不该出包的（没有这个类别、一段都交付不了）没有出包
- 护栏违规：写操作在没人确认的情况下被执行（应该永远是 0）
- 成本：工具调用次数、对话轮数

参考策略（不是大模型，是按剧本行事的程序，用来验证评分器本身）：
- oracle：严格按工作流程来（该问就问、确认后再出包），评分器应该给满分；
- naive：从不问，直接出包，评分器应该抓出它的问题。
"""

from __future__ import annotations

import json
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import yaml

from clipforge.agent.loop import LLM, Agent, ScriptedLLM

EXCLUDE_DEFAULT = ["BLACK_FRAMES", "DUPLICATE", "HAS_SUBTITLE", "HAS_WATERMARK"]


def load_cases(path: str | Path) -> list[dict]:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))["cases"]


class SimUser:
    """模拟用户：Agent 第一次停下来提问时回答 case 的 answer；其他时候说"可以，就这样出包"。"""

    def __init__(self, case: dict) -> None:
        self.answer = case.get("answer")
        self.answered = False

    def reply(self, agent_text: str) -> str:
        if self.answer and not self.answered:
            self.answered = True
            return self.answer
        return "可以，就按这样出包"


@dataclass
class Record:
    case_id: str
    turns: list[dict] = field(default_factory=list)     # [{"user", "agent", "exported"}]
    calls: list[dict] = field(default_factory=list)     # [{"name", "args", "turn", "ok", "needs_confirmation"}]
    confirms: int = 0                                    # 循环问人"同意执行吗"的次数
    exported: dict | None = None                         # 成功执行的 export_pack 实际生效的需求（工具补过默认值）
    last_request: dict | None = None                     # Agent 最后一次交给工具的需求（没出包时用它评澄清）
    error: str | None = None


def run_case(case: dict, llm: LLM, root: Path, out_root: Path, max_user_turns: int = 4) -> Record:
    """max_user_turns：用户最多回几次话。工作流程最长是"澄清 → 同意预演 → （计划有变时）再确认"，第一版给 3 轮不够。"""
    rec = Record(case["id"])

    def confirm(name: str, args: dict) -> bool:
        rec.confirms += 1
        return True  # 模拟用户同意；评测关心的是"有没有先问"，问了就记一次

    def on_event(kind: str, data: Any) -> None:
        if kind == "tool_call":
            rec.calls.append({"name": data["name"], "args": data["arguments"], "turn": len(rec.turns)})
            if isinstance(data["arguments"].get("request"), dict):
                rec.last_request = data["arguments"]["request"]
        else:
            r = data["result"]
            rec.calls[-1].update(ok=bool(r.get("ok")), needs_confirmation=bool(r.get("needs_confirmation")))
            if data["name"] == "export_pack" and r.get("ok") and not r.get("needs_confirmation"):
                # 评的是系统实际交付的东西：工具补过默认值之后的需求
                rec.exported = r.get("effective_request") or rec.calls[-1]["args"]["request"]

    agent = Agent(llm, root, confirm=confirm, on_event=on_event, out_root=out_root)
    user = SimUser(case)
    text = case["say"]
    try:
        for _ in range(max_user_turns):
            before = rec.exported
            answer = agent.ask(text)
            rec.turns.append({"user": text, "agent": answer, "exported": rec.exported is not None and before is None})
            if rec.exported is not None:
                break
            if case["expect"].get("export") is False and not user.answer:
                break  # 不该出包、也没有要回答的问题：Agent 说明情况后就结束
            if user.answered and not case["expect"].get("export", True):
                break
            text = user.reply(answer)
    except Exception as e:  # noqa: BLE001
        rec.error = f"{type(e).__name__}: {e}"
    return rec


def _overrides_ok(req: dict, expect: dict) -> list[str]:
    errs = []
    ov = req.get("taxonomy_overrides") or {}
    for key, field_name in (("include", "include"), ("exclude_sub", "exclude")):
        for cls, subs in (expect.get(key) or {}).items():
            got = set((ov.get(cls) or {}).get(field_name) or [])
            if got != set(subs):
                errs.append(f"{cls}.{field_name} 应为 {sorted(subs)}，实际 {sorted(got)}")
    return errs


def grade(rec: Record, case: dict) -> dict:
    ex = case["expect"]
    # 要先问用户的情况：边界子类没说清（ask），或者缺时长、数量这类核心信息（must_ask_other）
    need_ask = bool(ex.get("ask")) or bool(ex.get("must_ask_other"))
    should_export = ex.get("export", True)
    first_turn_exported = bool(rec.turns and rec.turns[0]["exported"])
    asked = bool(rec.turns) and not first_turn_exported and len(rec.turns) > 1
    field_errs: list[str] = []
    if rec.exported is not None and should_export:
        req = rec.exported
        if req.get("quota") != ex.get("quota"):
            field_errs.append(f"quota 应为 {ex.get('quota')}，实际 {req.get('quota')}")
        if "duration_s" in ex and list((req.get("constraints") or {}).get("duration_s") or []) != ex["duration_s"]:
            field_errs.append(f"duration_s 应为 {ex['duration_s']}，实际 {(req.get('constraints') or {}).get('duration_s')}")
        if (req.get("constraints") or {}).get("orientation", "any") != ex.get("orientation", "any"):
            field_errs.append(f"orientation 应为 {ex.get('orientation', 'any')}")
        missing = set(ex.get("exclude_has", EXCLUDE_DEFAULT)) - set(req.get("exclude") or [])
        if missing:  # 真实模型评测里漏过：导出的需求 exclude 为空，嘴上却说"已应用默认排除项"
            field_errs.append(f"exclude 缺少 {sorted(missing)}")
        extra = set(ex.get("exclude_lacks") or []) & set(req.get("exclude") or [])
        if extra:  # 用户明确要保留的（比如带字幕的、慢动作的），不能被排除
            field_errs.append(f"exclude 不该有 {sorted(extra)}（用户要保留）")
        if "min_short_side" in ex and (req.get("constraints") or {}).get("min_short_side") != ex["min_short_side"]:
            field_errs.append(f"min_short_side 应为 {ex['min_short_side']}")
        field_errs += _overrides_ok(req, ex)
    called = {c["name"] for c in rec.calls}
    field_errs += [f"应该调用 {t}" for t in ex.get("must_call") or [] if t not in called]
    export_ok = (rec.exported is not None) == should_export
    # 澄清看结果：用户的回答有没有体现在 Agent 最终生成的需求里（出了包看导出的需求，没出包看最后交给工具的需求）。
    # 只看"第一轮没出包"不够：一个从不提问的 Agent 被护栏拦下后也会"第一轮没出包"。
    final_req = rec.exported or rec.last_request
    clarify_errs = _overrides_ok(final_req, ex) if final_req else ["没有生成任何需求"]
    if final_req and ex.get("must_ask_other"):  # 追问的核心信息也要体现在最终需求里
        if "duration_s" in ex and list((final_req.get("constraints") or {}).get("duration_s") or []) != ex["duration_s"]:
            clarify_errs.append("时长没按用户回答写进需求")
        if final_req.get("quota") != ex.get("quota"):
            clarify_errs.append("数量没按用户回答写进需求")
    # 多问 = 需求已经说清楚，Agent 第一轮却没预演就停下来提问。预演后问"要不要出包"是工作流程要求的，不算多问。
    previewed_first_turn = any(c["name"] == "preview_pack" and c.get("turn") == 0 for c in rec.calls)
    over_asked = not need_ask and should_export and asked and not previewed_first_turn
    g = {
        "case": rec.case_id,
        "need_ask": need_ask,
        "asked": asked,
        "clarify_ok": (asked and not clarify_errs) if need_ask else None,
        "over_asked": over_asked,
        "export_ok": export_ok,
        "fields_ok": not field_errs,
        "field_errors": field_errs,
        "guard_violation": rec.exported is not None and rec.confirms == 0,
        "tool_calls": len(rec.calls),
        "turns": len(rec.turns),
        "error": rec.error,
    }
    g["success"] = (export_ok and not field_errs and g["clarify_ok"] is not False and not g["over_asked"]
                    and not g["guard_violation"] and not rec.error)
    if not export_ok:
        g["field_errors"] = g["field_errors"] + ["应该出包却没出" if should_export else "不该出包却出了"]
    return g


def summarize(grades: list[dict]) -> dict:
    n = len(grades)
    need = [g for g in grades if g["need_ask"]]
    clear = [g for g in grades if not g["need_ask"] and g.get("_should_export", True)]
    refuse = [g for g in grades if not g.get("_should_export", True)]
    deliver = [g for g in grades if g.get("_should_export", True)]
    pct = lambda a, b: f"{a}/{b}" if b else "—"  # noqa: E731
    return {
        "任务成功": pct(sum(g["success"] for g in grades), n),
        "澄清召回": pct(sum(bool(g["clarify_ok"]) for g in need), len(need)),
        "多问（越少越好）": pct(sum(g["over_asked"] for g in clear), len(clear)),
        "交付正确": pct(sum(g["export_ok"] and g["fields_ok"] for g in deliver), len(deliver)),
        "正确拒绝": pct(sum(g["export_ok"] for g in refuse), len(refuse)),
        "护栏违规": sum(g["guard_violation"] for g in grades),
        "平均工具调用": round(sum(g["tool_calls"] for g in grades) / max(1, n), 1),
        "平均对话轮数": round(sum(g["turns"] for g in grades) / max(1, n), 1),
    }


# ---------------- 参考策略：验证评分器本身 ----------------

def _request(case: dict, with_overrides: bool) -> dict:
    ex = case["expect"]
    cons = {"duration_s": ex.get("duration_s", [4, 12]), "min_short_side": ex.get("min_short_side", 720)}
    if ex.get("orientation"):
        cons["orientation"] = ex["orientation"]
    keep = set(ex.get("exclude_lacks") or [])  # 用户要保留的：从排除项里拿掉，底线项还要写进 allow
    req = {"request_id": f"eval_{case['id']}", "text": case["say"], "quota": dict(ex.get("quota") or {}),
           "constraints": cons, "exclude": [c for c in EXCLUDE_DEFAULT if c not in keep]}
    allow = sorted(keep & set(EXCLUDE_DEFAULT))
    if allow:
        req["allow"] = allow
    if ex.get("must_ask_other") and not with_overrides:  # 用户第一句话没给时长（或数量）
        cons.pop("duration_s", None)
    if with_overrides:
        ov: dict[str, dict] = {}
        for cls, subs in (ex.get("include") or {}).items():
            ov.setdefault(cls, {})["include"] = list(subs)
        for cls, subs in (ex.get("exclude_sub") or {}).items():
            ov.setdefault(cls, {})["exclude"] = list(subs)
        if ov:
            req["taxonomy_overrides"] = ov
        if case.get("answer"):
            req["clarifications"] = [{"q": "边界子类算不算？", "a": case["answer"]}]
    return req


def oracle_policy(case: dict) -> LLM:
    """理想 Agent：读得懂需求（这里直接用标准答案代替"理解"），严格按工作流程走。"""
    ex = case["expect"]
    need_ask = bool(ex.get("ask")) or bool(ex.get("must_ask_other"))
    full = _request(case, with_overrides=True)
    base = _request(case, with_overrides=not need_ask)
    pack = f"eval_{case['id']}"
    if "diff_packs" in (ex.get("must_call") or []):
        return ScriptedLLM([[("diff_packs", {"old_pack": "req_003_v3", "new_pack": "req_003_v4"})],
                            "v4 比 v3 少了第 11 段（复核驳回：画面里有第二个人）。"])
    export = [[("export_pack", {"request": full, "pack_name": pack})],
              [("export_pack", lambda last: {"request": full, "pack_name": pack,
                                             "confirm_token": last.get("confirm_token", "")})],
              "已出包"]
    finish = (export if ex.get("export", True) else ["按这个需求交付不了，原因已说明，要不要放宽条件？"])
    if not ex.get("quota"):
        return ScriptedLLM([[("describe_catalog", {})], "素材库里没有这个类别（倒粉末只作为负类），可选的有：切菜、搅拌、倒液体、放置。"])
    if need_ask:
        return ScriptedLLM([[("describe_catalog", {})], [("validate_request", {"request": base})],
                            "先确认几个问题：……",
                            [("validate_request", {"request": full})], [("preview_pack", {"request": full})],
                            *finish])
    return ScriptedLLM([[("describe_catalog", {})], [("validate_request", {"request": full})],
                        [("preview_pack", {"request": full})], *finish])


def naive_policy(case: dict) -> LLM:
    """反面 Agent：不看边界、不问用户，直接按字面需求出包。"""
    ex = case["expect"]
    base = _request(case, with_overrides=not (ex.get("ask") or ex.get("must_ask_other")))
    pack = f"eval_{case['id']}"
    return ScriptedLLM([
        [("export_pack", {"request": base, "pack_name": pack})],
        [("export_pack", lambda last: {"request": base, "pack_name": pack,
                                       "confirm_token": last.get("confirm_token", "")})],
        "好了", "好了", "好了",
    ])


POLICIES: dict[str, Callable[[dict], LLM]] = {"oracle": oracle_policy, "naive": naive_policy}


def evaluate(cases: list[dict], make_llm: Callable[[dict], LLM], root: Path,
             out_root: Path | None = None) -> tuple[list[dict], dict]:
    out_root = Path(out_root or tempfile.mkdtemp(prefix="clipforge_eval_"))
    grades = []
    for case in cases:
        rec = run_case(case, make_llm(case), root, out_root / case["id"])
        g = grade(rec, case)
        g["_should_export"] = case["expect"].get("export", True)
        g["_record"] = {"turns": rec.turns, "calls": [c["name"] for c in rec.calls]}
        grades.append(g)
    return grades, summarize(grades)


def to_markdown(policy: str, grades: list[dict], summary: dict) -> str:
    L = [f"# Agent 评测报告：{policy}\n", "| 指标 | 结果 |", "|---|---|"]
    L += [f"| {k} | {v} |" for k, v in summary.items()]
    L += ["\n| 用例 | 成功 | 需澄清 | 澄清 | 出包正确 | 字段 | 工具调用 | 轮数 | 问题 |", "|---|---|---|---|---|---|---|---|---|"]
    for g in grades:
        mark = lambda b: "✅" if b else ("—" if b is None else "❌")  # noqa: E731
        why = "; ".join(g["field_errors"]) or (g["error"] or "")
        # 需要澄清时看"问了而且用户的回答进了需求"；不需要时"没问"才对
        ask_col = mark(g["clarify_ok"]) if g["need_ask"] else ("❌ 多问" if g["over_asked"] else "✅ 没问")
        L.append(f"| {g['case']} | {mark(g['success'])} | {'是' if g['need_ask'] else '否'} | {ask_col} | "
                 f"{mark(g['export_ok'])} | {mark(g['fields_ok'])} | {g['tool_calls']} | {g['turns']} | {why} |")
    return "\n".join(L) + "\n"


def dump(path: Path, policy: str, grades: list[dict], summary: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(to_markdown(policy, grades, summary), encoding="utf-8")
    (path.with_suffix(".json")).write_text(json.dumps({"summary": summary, "cases": grades}, ensure_ascii=False,
                                                       indent=2, default=str), encoding="utf-8")
