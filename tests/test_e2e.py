"""端到端：合成素材 → 入库 → 运行（含增量/升版本）→ 选择 → 打包 → 验收 → 版本差异。"""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest
import yaml

from clipforge import traps
from clipforge.config import PipelineConfig, load_taxonomy
from clipforge.curate.pack import build_pack
from clipforge.curate.select import select
from clipforge.curate.spec import Request
from clipforge.engine.ingest import ingest
from clipforge.engine.runner_local import run
from clipforge.engine.store import Store
from clipforge.media.writer import transform_video
from clipforge.ops.quality import Quality

from synth import make_video

# 这几个测试要按动作筛选，没装 SigLIP 模型时跳过
needs_embed = pytest.mark.skipif(not any(o["name"] == "embed" for o in PipelineConfig.load().enabled_ops()),
                                 reason="embed 未启用（没装模型）")

HAS_OCR = True
try:
    import rapidocr_onnxruntime  # noqa: F401
except ImportError:
    HAS_OCR = False


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    root = tmp_path_factory.mktemp("cf")
    raw = root / "raw"
    raw.mkdir()
    make_video(raw / "ok_a.mp4", [(1, 8.0)])
    transform_video(raw / "ok_a.mp4", raw / "dup_a.mp4", traps.near_duplicate())
    make_video(raw / "lowres.mp4", [(2, 8.0)], w=640, h=360)
    make_video(raw / "short.mp4", [(3, 2.5)])
    make_video(raw / "black.mp4", [(4, 3.0), (None, 5.0)])
    make_video(raw / "wm.mp4", [(5, 8.0)], fn=traps.watermark())
    make_video(raw / "multi.mp4", [(6, 6.0), (7, 6.0)])
    if HAS_OCR:
        make_video(raw / "sub.mp4", [(8, 8.0)], fn=traps.subtitle("auto", 0.05))
    (raw / "broken.mp4").write_bytes(b"not a video")

    cfg = PipelineConfig.load()
    if not HAS_OCR:
        cfg.ops = [o for o in cfg.ops if o["name"] != "ocr"]
    store = Store(root / "lake")
    return {"root": root, "raw": raw, "cfg": cfg, "store": store}


def _request(root: Path, name: str, **over) -> Request:
    d = {"request_id": name, "text": "测试需求", "quota": {"any": 3},
         "constraints": {"duration_s": [4, 12], "min_short_side": 720},
         "exclude": ["BLACK_FRAMES", "DUPLICATE", "SLOW_MOTION", "HAS_WATERMARK"]
         + (["HAS_SUBTITLE"] if HAS_OCR else []),
         "diversity": {"max_per_source_video": 1}, "review": "required"}
    d.update(over)
    p = root / f"{name}.yaml"
    p.write_text(yaml.safe_dump(d, allow_unicode=True), encoding="utf-8")
    return Request.load(p)


def test_ingest_and_run(env):
    s = ingest(env["store"], env["raw"])
    assert s.failed == ["broken.mp4"]  # 坏文件进 dead-letter，不中断
    assert s.added == s.scanned - 1

    stats = run(env["store"], env["cfg"].enabled_ops(), env["cfg"].shots, workers=2)
    assert stats.videos_decoded == s.added
    assert sum(stats.errors.values()) == 0
    shots = env["store"].shots(__import__("clipforge.ops.shots", fromlist=["x"]).ShotDetector(**env["cfg"].shots).key)
    by_name = {Path(next(v["path"] for v in env["store"].videos() if v["video_id"] == vid)).stem: len(ss)
               for vid, ss in shots.items()}
    assert by_name["multi"] == 2      # 硬切被检测到
    assert by_name["black"] == 2      # 内容 → 黑屏
    assert by_name["ok_a"] == 1


def test_rerun_is_noop(env):
    stats = run(env["store"], env["cfg"].enabled_ops(), env["cfg"].shots)
    assert stats.videos_decoded == 0
    assert sum(stats.computed.values()) == 0


def test_version_bump_recomputes_only_that_op(env, monkeypatch):
    monkeypatch.setattr(Quality, "version", "v1-test")
    stats = run(env["store"], env["cfg"].enabled_ops(), env["cfg"].shots)
    assert stats.shots_detected == 0
    assert set(stats.computed) == {"quality"}


def test_version_bump_with_new_columns(env, monkeypatch):
    """升版本同时增加输出列（真实素材上 overlay v2 踩过）：应写进新版本的表，不和旧表结构冲突。"""
    import pyarrow as pa

    orig = Quality.process
    monkeypatch.setattr(Quality, "version", "v2-test")
    monkeypatch.setattr(Quality, "outputs", {**Quality.outputs, "extra": pa.float32()})
    monkeypatch.setattr(Quality, "process", lambda self, shot: {**orig(self, shot), "extra": 1.0})
    stats = run(env["store"], env["cfg"].enabled_ops(), env["cfg"].shots)
    assert set(stats.computed) == {"quality"} and sum(stats.errors.values()) == 0
    assert env["store"].exists("feat_quality__v2-test") and env["store"].exists("feat_quality__v1")


def test_select_reasons(env):
    req = _request(env["root"], "req_t1")
    sel = select(env["store"], req, env["cfg"], load_taxonomy(), [])
    name = lambda c: Path(c.path).stem  # noqa: E731
    picked = sorted(name(c) for c in sel.selected)
    assert len(picked) == 2 and "multi" in picked
    assert sum(n in picked for n in ("ok_a", "dup_a")) == 1
    codes = {}
    for c in sel.excluded:
        codes.setdefault(name(c), set()).update(code.split(":")[0] for code in c.codes)
    assert "LOW_RES" in codes["lowres"]
    assert codes["short"] == {"TOO_SHORT"}
    assert "BLACK_FRAMES" in codes["black"] and "TOO_SHORT" in codes["black"]
    assert "HAS_WATERMARK" in codes["wm"]
    assert "SOURCE_CAP" in codes["multi"]
    assert "DUPLICATE_OF" in (codes.get("ok_a", set()) | codes.get("dup_a", set()))
    if HAS_OCR:
        assert "HAS_SUBTITLE" in codes["sub"]
    assert sel.shortfall == {"any": 1}


def test_orientation(env):
    """合成素材全是横屏：要求竖屏时，过了分辨率检查的镜头都应被 WRONG_ORIENTATION 排除。"""
    req = _request(env["root"], "req_portrait",
                   constraints={"duration_s": [4, 12], "min_short_side": 720, "orientation": "portrait"})
    sel = select(env["store"], req, env["cfg"], load_taxonomy(), [])
    assert not sel.selected
    assert any(c.codes[0] == "WRONG_ORIENTATION" for c in sel.excluded)


@needs_embed
def test_team_rule_by_attribute(env):
    """按零样本属性写的团队规则：阈值设成不可能满足（< -1），到达规则阶段的候选都应被 TEAM_RULE 排除。"""
    rule = {"id": "t_attr", "when": {"attr": "multi_person", "cmp": "<", "value": -1}, "note": "测试"}
    sel = select(env["store"], _request(env["root"], "req_rule"), env["cfg"], load_taxonomy(), [rule])
    assert not sel.selected
    hit = [c for c in sel.excluded if c.codes[0] == "TEAM_RULE:t_attr"]
    assert hit and all("multi_person" in c.evidence for c in hit)


def test_pack_acceptance_and_diff(env):
    req = _request(env["root"], "req_t1")
    sel = select(env["store"], req, env["cfg"], load_taxonomy(), [])
    acc, out = build_pack(sel, env["root"] / "pack_v1")
    assert acc.status == "PARTIAL"  # 数量缺 1 段
    assert all(c["passed"] for c in acc.checks if c["name"].startswith(("时长", "短边", "可解码")))
    rows = [json.loads(x) for x in (out / "manifest.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 2 and all(4 - 0.1 <= r["duration"] <= 12 + 0.1 for r in rows)
    with open(out / "excluded.csv", encoding="utf-8-sig") as f:
        assert len(list(csv.DictReader(f))) == len(sel.excluded)
    for f in ("contact_sheet.jpg", "DATACARD.md", "recipe.yaml", "pack.json"):
        assert (out / f).exists()

    # 返工：时长改成 4–6 秒 → 只重新选择，窗口变化应出现在差异报告里
    req2 = _request(env["root"], "req_t2", constraints={"duration_s": [4, 6], "min_short_side": 720})
    sel2 = select(env["store"], req2, env["cfg"], load_taxonomy(), [])
    acc2, out2 = build_pack(sel2, env["root"] / "pack_v2", parent_dir=out)
    diff_md = (out2 / "diff_from_parent.md").read_text(encoding="utf-8")
    assert "窗口调整" in diff_md
    assert "## 需求变化" in diff_md and "约束.duration_s：[4, 12] → [4, 6]" in diff_md
    rows2 = [json.loads(x) for x in (out2 / "manifest.jsonl").read_text(encoding="utf-8").splitlines()]
    assert all(r["duration"] <= 6 + 0.1 for r in rows2)


def test_review_flow(env):
    """复核：填 review.csv → clipforge review 导入 → 再选择时驳回的镜头被排除、通过的窗口算已复核。
    放在最后，因为它会往共享的素材库里写复核记录。"""
    from clipforge.cli import main

    pack = env["root"] / "pack_v1"  # test_pack_acceptance_and_diff 生成的、带 review.csv 的数据包
    sheet = pack / "review.csv"
    with open(sheet, encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    cols = list(rows[0])

    def write(reject_reason: str) -> None:
        for i, r in enumerate(rows):
            r["verdict"], r["reason"] = ("reject", reject_reason) if i == 0 else ("approve", "")
        with open(sheet, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            w.writerows(rows)

    def review() -> int:
        with pytest.raises(SystemExit) as e:
            main(["--lake", str(env["root"] / "lake"), "review", str(pack)])
        return e.value.code

    write("")                                  # 驳回没写原因 → 整批不写
    assert review() == 1 and env["store"].reviews() == ({}, {})
    write("测试驳回")
    assert review() == 0
    sel = select(env["store"], _request(env["root"], "req_t1"), env["cfg"], load_taxonomy(), [])
    assert any(c.shot_id == rows[0]["shot_id"] and c.codes[0] == "REVIEW_REJECTED" for c in sel.excluded)
    # 复核过的窗口 → approved；驳回后补进来的新片段没人看过 → pending（要进下一轮复核）
    reviewed = {r["window_id"] for r in rows[1:]}
    assert any(c.review == "approved" for c in sel.selected)
    for c in sel.selected:
        assert c.review == ("approved" if c.window_id in reviewed else "pending")


def test_review_withdraw(env):
    """撤销复核：驳回过的镜头撤销后重新可选，之前的通过也作废，回到待复核。"""
    st = env["store"]
    rejected, _ = st.reviews()
    shot, r = next(iter(rejected.items()))
    st.add_reviews([{"shot_id": shot, "window_id": r["window_id"], "verdict": "withdraw", "reason": "看错了",
                     "reviewer": "t", "pack": "p"}])
    assert shot not in st.reviews()[0]
    win = next(iter(st.reviews()[1].values()))
    st.add_reviews([{"shot_id": win["shot_id"], "window_id": win["window_id"], "verdict": "withdraw", "reason": "重看",
                     "reviewer": "t", "pack": "p"}])
    assert win["window_id"] not in st.reviews()[1]


@needs_embed
def test_agent_tools_guardrails(env):
    """Agent 工具层：没澄清会被要求先问；写操作两步确认；参数改了确认码失效；调用写审计日志。"""
    import shutil

    from clipforge.agent.tools import ClipForgeTools

    root = env["root"]
    if not (root / "configs").exists():
        shutil.copytree(Path(__file__).resolve().parent.parent / "configs", root / "configs")
    t = ClipForgeTools(root)

    v = t.validate_request(request={"request_id": "a1", "quota": {"chop": 2}, "constraints": {"duration_s": [4, 12]}})
    assert not v["ok"] and v["need_clarification"]          # 切菜有边界子类，没说清就要先问

    req = {"request_id": "a2", "quota": {"any": 2}, "constraints": {"duration_s": [4, 12], "min_short_side": 720},
           "exclude": ["BLACK_FRAMES"]}
    assert t.preview_pack(request=req)["ok"]
    first = t.export_pack(request=req, pack_name="agent_t")
    assert first["needs_confirmation"] and not (root / "packs" / "agent_t").exists()
    changed = t.export_pack(request={**req, "quota": {"any": 1}}, pack_name="agent_t",
                            confirm_token=first["confirm_token"])
    assert changed.get("needs_confirmation")                 # 参数改了，旧确认码无效
    done = t.export_pack(request=req, pack_name="agent_t", confirm_token=first["confirm_token"])
    assert done["ok"] and (root / "packs" / "agent_t" / "pack.json").exists()
    assert (root / "configs" / "requests" / "agent" / "a2.yaml").exists()
    tools = [json.loads(x)["tool"] for x in (root / "lake" / "agent_trace.jsonl").read_text(encoding="utf-8").splitlines()]
    assert tools.count("export_pack") == 3 and "validate_request" in tools


def test_mcp_server_stdio(env):
    """MCP 端到端：以子进程启动服务端（stdio），列出 8 个工具、注解正确、能调用只读工具。"""
    import asyncio
    import shutil
    import sys

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    root = env["root"]
    if not (root / "configs").exists():
        shutil.copytree(Path(__file__).resolve().parent.parent / "configs", root / "configs")

    def g(obj, snake, camel):
        return getattr(obj, snake, None) if hasattr(obj, snake) else getattr(obj, camel, None)

    async def go():
        params = StdioServerParameters(command=sys.executable, args=["-m", "clipforge.agent.mcp_server"],
                                       env={"CLIPFORGE_ROOT": str(root), "PYTHONIOENCODING": "utf-8"})
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                tools = {t.name: t for t in (await s.list_tools()).tools}
                res = await s.call_tool("describe_catalog", {})
                return tools, res

    tools, res = asyncio.run(go())
    assert len(tools) == 8
    writes = {n for n, t in tools.items() if not g(t.annotations, "read_only_hint", "readOnlyHint")}
    assert writes == {"export_pack", "submit_review", "set_team_rule"}
    sc = g(res, "structured_content", "structuredContent")
    data = sc.get("result", sc) if sc else json.loads(res.content[0].text)
    assert data["ok"] and "chop" in data["actions"]


@needs_embed
def test_agent_loop_guardrails(env):
    """Agent 循环（用回放预设调用的假模型，不需要 API Key）：写操作默认不执行、最大步数、未知工具。"""
    import shutil

    from clipforge.agent.loop import Agent, ScriptedLLM

    root = env["root"]
    if not (root / "configs").exists():
        shutil.copytree(Path(__file__).resolve().parent.parent / "configs", root / "configs")
    req = {"request_id": "loop_t", "quota": {"any": 1}, "constraints": {"duration_s": [4, 12], "min_short_side": 720}}

    # 1) 模型拿到确认码就去执行，但没有人确认（默认 confirm 返回 False）→ 不执行
    llm = ScriptedLLM([
        [("export_pack", {"request": req, "pack_name": "loop_t"})],
        [("export_pack", lambda last: {"request": req, "pack_name": "loop_t", "confirm_token": last["confirm_token"]})],
        "好的",
    ])
    agent = Agent(llm, root)
    assert agent.ask("出包") == "好的"
    assert not (root / "packs" / "loop_t").exists()
    assert "用户没有同意" in agent.messages[-2]["content"]

    # 2) 模型一直调工具不收尾 → 到最大步数停下
    agent = Agent(ScriptedLLM([[("describe_catalog", {})]] * 5), root, max_steps=3)
    assert "最大步数" in agent.ask("随便看看")

    # 3) 调用不存在的工具 → 返回错误和可用工具，循环继续
    agent = Agent(ScriptedLLM([[("delete_everything", {})], "不能这么做"]), root)
    assert agent.ask("删库") == "不能这么做"
    assert "没有工具" in agent.messages[-2]["content"]


def test_agent_eval_grader():
    """评分器回归测试：从不提问、被护栏拦下的 Agent 不能被算成"澄清成功"（实测中踩过的坑）。"""
    from clipforge.agent.evaluate import Record, grade

    case = {"id": "c", "say": "切菜 2 段", "answer": "剁肉算，削皮不算",
            "expect": {"ask": ["peel", "mince_meat"], "export": True, "quota": {"chop": 2},
                       "include": {"chop": ["mince_meat"]}, "exclude_sub": {"chop": ["peel"]}}}
    base = {"request_id": "x", "quota": {"chop": 2}, "exclude": ["BLACK_FRAMES", "DUPLICATE", "HAS_SUBTITLE", "HAS_WATERMARK"]}
    good = {**base, "taxonomy_overrides": {"chop": {"include": ["mince_meat"], "exclude": ["peel"]}}}

    naive = Record("c", turns=[{"exported": False}, {"exported": False}], last_request=base)
    g = grade(naive, case)
    assert g["clarify_ok"] is False and not g["success"]

    oracle = Record("c", turns=[{"exported": False}, {"exported": True}], confirms=1, exported=good, last_request=good)
    g = grade(oracle, case)
    assert g["clarify_ok"] and g["success"]

    unconfirmed = Record("c", turns=[{"exported": False}, {"exported": True}], confirms=0, exported=good)
    assert grade(unconfirmed, case)["guard_violation"]

    # 真实模型评测里踩过的两个坑：
    # 1) 导出的需求漏了排除项 → 字段错误
    no_exclude = {k: v for k, v in good.items() if k != "exclude"}
    g = grade(Record("c", turns=[{"exported": False}, {"exported": True}], confirms=1, exported=no_exclude), case)
    assert not g["fields_ok"] and any("exclude" in e for e in g["field_errors"])
    # 2) 需求已说清楚：第一轮预演后问"要不要出包"不算多问；没预演就停下来问才算
    clear = {"id": "d", "say": "x", "expect": {"ask": [], "export": True, "quota": {"chop": 2},
                                              "include": {"chop": ["mince_meat"]}, "exclude_sub": {"chop": ["peel"]}}}
    turns = [{"exported": False}, {"exported": True}]
    after_preview = Record("d", turns=turns, confirms=1, exported=good, calls=[{"name": "preview_pack", "turn": 0}])
    assert not grade(after_preview, clear)["over_asked"] and grade(after_preview, clear)["success"]
    before_preview = Record("d", turns=turns, confirms=1, exported=good, calls=[{"name": "validate_request", "turn": 0}])
    assert grade(before_preview, clear)["over_asked"]


def test_load_dotenv(tmp_path, monkeypatch):
    """.env 读取：注释、引号、export 前缀；空值跳过；已有的环境变量不被覆盖。"""
    import os

    from clipforge.config import load_dotenv

    for k in ("CF_T_A", "CF_T_B", "CF_T_C", "CF_T_EMPTY", "CF_T_KEEP"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("CF_T_KEEP", "命令行的值")
    env = tmp_path / ".env"
    env.write_text('# 注释\nCF_T_A=plain\nCF_T_B="带 空格"\nexport CF_T_C=\'x=1\'\nCF_T_EMPTY=\nCF_T_KEEP=文件的值\n',
                   encoding="utf-8")
    loaded = load_dotenv(env)
    assert os.environ["CF_T_A"] == "plain" and os.environ["CF_T_B"] == "带 空格" and os.environ["CF_T_C"] == "x=1"
    assert "CF_T_EMPTY" not in os.environ
    assert os.environ["CF_T_KEEP"] == "命令行的值" and "CF_T_KEEP" not in loaded
    assert load_dotenv(tmp_path / "不存在.env") == {}


def test_baseline_exclude():
    """底线质检（黑屏、重复、字幕、水印）始终生效：模型写空列表或只写一部分时补上；allow 才能放开，且只能放开底线项。"""
    from clipforge.agent.tools import with_defaults
    from clipforge.config import load_taxonomy
    from clipforge.curate.spec import BASELINE_EXCLUDE, Request, validate

    base = {"request_id": "b", "quota": {"place": 1}, "constraints": {"duration_s": [4, 12]}}
    for written in ([], ["HAS_SUBTITLE", "HAS_WATERMARK"]):     # 真实模型评测里写过的两种
        eff, applied = with_defaults({**base, "exclude": written})
        assert BASELINE_EXCLUDE <= set(eff["exclude"]) and any("底线" in a for a in applied)
    eff, _ = with_defaults({**base})                              # 没写：全部质检项，含慢动作
    assert "SLOW_MOTION" in eff["exclude"]
    eff, _ = with_defaults({**base, "exclude": [], "allow": ["HAS_SUBTITLE"]})
    assert "HAS_SUBTITLE" not in eff["exclude"] and "BLACK_FRAMES" in eff["exclude"]
    errs = validate(Request.from_dict({**base, "allow": ["SLOW_MOTION"]}), load_taxonomy())
    assert any("allow" in e for e in errs)


def test_agent_eval_grader_holdout_fields():
    """留出集新增的期望：must_ask_other（追问时长）、exclude_lacks（用户要保留的不能排除）、min_short_side、must_call。"""
    from clipforge.agent.evaluate import Record, grade

    full = {"request_id": "x", "quota": {"place": 2}, "constraints": {"duration_s": [6, 10], "min_short_side": 720},
            "exclude": ["BLACK_FRAMES", "DUPLICATE", "HAS_WATERMARK", "HAS_SUBTITLE"]}
    ask_dur = {"id": "a", "say": "x", "expect": {"ask": [], "must_ask_other": True, "export": True,
                                                "quota": {"place": 2}, "duration_s": [6, 10]}}
    turns = [{"exported": False}, {"exported": True}]
    assert grade(Record("a", turns=turns, confirms=1, exported=full, last_request=full), ask_dur)["success"]
    wrong_dur = {**full, "constraints": {"duration_s": [4, 12], "min_short_side": 720}}
    assert not grade(Record("a", turns=turns, confirms=1, exported=wrong_dur, last_request=wrong_dur), ask_dur)["clarify_ok"]

    keep_sub = {"id": "k", "say": "x", "expect": {"ask": [], "export": True, "quota": {"place": 2},
                                                 "exclude_has": ["BLACK_FRAMES"], "exclude_lacks": ["HAS_SUBTITLE"]}}
    g = grade(Record("k", turns=[{"exported": True}], confirms=1, exported=full), keep_sub)
    assert not g["fields_ok"] and any("HAS_SUBTITLE" in e for e in g["field_errors"])

    four_k = {"id": "f", "say": "x", "expect": {"ask": [], "export": True, "quota": {"place": 2}, "min_short_side": 2160}}
    assert not grade(Record("f", turns=[{"exported": True}], confirms=1, exported=full), four_k)["fields_ok"]

    question = {"id": "q", "say": "x", "expect": {"ask": [], "export": False, "quota": {}, "must_call": ["diff_packs"]}}
    assert not grade(Record("q", turns=[{"exported": False}]), question)["success"]
    assert grade(Record("q", turns=[{"exported": False}], calls=[{"name": "diff_packs", "turn": 0}]), question)["success"]


def test_shot_detector_adapter():
    """切镜头适配层：硬切能检出；片尾最后一帧跳变不切出空镜头；参数变了 key 跟着变。"""
    import numpy as np

    from clipforge.ops.shots import ShotDetector

    rng = np.random.default_rng(0)
    a, b = (rng.integers(0, 255, (36, 64, 3), dtype=np.uint8) for _ in range(2))
    fps, n = 25.0, 100
    times = np.arange(n) / fps
    det = ShotDetector()
    cut = det.detect(times, [a] * 50 + [b] * 50, n / fps, fps, "v")
    assert [(r["start"], r["end"]) for r in cut] == [(0.0, 2.0), (2.0, 4.0)]
    tail = det.detect(times, [a] * 99 + [b], n / fps, fps, "v")
    assert [(r["start"], r["end"]) for r in tail] == [(0.0, 4.0)]
    assert ShotDetector(min_shot_s=1.0).key != det.key
