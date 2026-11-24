"""命令行入口：python -m clipforge <命令>

  ingest <目录>              S0 入库（内容哈希 + 元数据）
  run [--ops a,b] [-j N]     只算缺的部分
  status                     各算子覆盖情况与错误
  validate <需求.yaml>       校验需求并列出需要澄清的问题
  pack <需求.yaml> --out DIR [--parent DIR] [--dry-run]
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter

from clipforge.config import PipelineConfig, load_taxonomy, load_team_rules
from clipforge.core.operator import build_op
from clipforge.engine.store import Store


def _store(args, cfg: PipelineConfig) -> Store:
    return Store(args.lake or cfg.lake)


def cmd_ingest(args, cfg):
    from clipforge.engine.ingest import ingest

    s = ingest(_store(args, cfg), args.src)
    print(f"扫描 {s.scanned}，新增 {s.added}，已存在 {s.skipped_known}，失败 {len(s.failed)}")
    for f in s.failed:
        print(f"  [坏文件] {f}")


def cmd_run(args, cfg):
    from clipforge.engine.runner_local import run

    ops = cfg.enabled_ops(args.ops.split(",") if args.ops else None)
    stats = run(_store(args, cfg), ops, cfg.shots, workers=args.workers)
    print(stats.summary())


def cmd_status(args, cfg):
    from clipforge.media.probe import PROBE_KEY
    from clipforge.ops.shots import ShotDetector

    store = _store(args, cfg)
    videos = store.videos()
    det = ShotDetector(**cfg.shots)
    shots = store.shots(det.key)
    n_shots = sum(len(v) for v in shots.values())
    print(f"视频 {len(videos)}（已探测 {len(store.features('probe', PROBE_KEY))}），"
          f"已切镜头的视频 {len(shots)}，镜头 {n_shots}")
    all_ids = {s["shot_id"] for v in shots.values() for s in v}
    for o in cfg.ops:
        op = build_op(o["name"], o.get("params"))
        done = len(store.done_units(op.name, op.key) & all_ids)
        flag = "" if o.get("enabled", True) else "（未启用）"
        print(f"  {op.name:<8} {op.key:<14} {done}/{n_shots}{flag}")
    errs = Counter((e["op"], e["error_type"]) for e in store.errors())
    if errs:
        print("错误：")
        for (op, et), n in errs.most_common():
            print(f"  {op:<8} {et:<20} {n}")


def cmd_validate(args, cfg):
    from clipforge.curate.spec import Request, ambiguities, validate

    req = Request.load(args.request)
    tax = load_taxonomy()
    errs = validate(req, tax)
    for e in errs:
        print(f"[错误] {e}")
    for a in ambiguities(req, tax):
        print(f"[需澄清] {a['question']}")
    if not errs:
        print("需求格式校验通过")
    return 1 if errs else 0


def cmd_pack(args, cfg):
    from clipforge.curate.pack import build_pack
    from clipforge.curate.select import select
    from clipforge.curate.spec import Request, validate

    req = Request.load(args.request)
    tax = load_taxonomy()
    errs = validate(req, tax)
    if errs:
        for e in errs:
            print(f"[错误] {e}")
        return 1
    sel = select(_store(args, cfg), req, cfg, tax, [] if args.no_team_rules else load_team_rules())
    print("漏斗：" + " → ".join(f"{s.split(' ')[-1]} {n}" for s, n in sel.funnel))
    reasons = Counter(c.codes[0].split(":")[0] for c in sel.excluded)
    print("排除：" + (", ".join(f"{k}={v}" for k, v in reasons.most_common()) or "无"))
    if sel.shortfall:
        print("缺口：" + ", ".join(f"{k} 缺 {n} 段" for k, n in sel.shortfall.items()))
    for w in sel.warnings:
        print(f"[提示] {w}")
    if args.dry_run:
        print(f"dry-run：将交付 {len(sel.selected)} 段（未写出任何文件）")
        parent = args.parent or req.parent_pack
        if parent:  # 改需求之前先看影响：和上一版比，会移除哪些、为什么，会新增哪些
            from clipforge.curate import diff as diffmod

            print("\n" + diffmod.to_markdown(diffmod.diff(parent, diffmod.preview_rows(sel), sel)))
        return 0
    acc, out = build_pack(sel, args.out, parent_dir=args.parent or req.parent_pack,
                          short_side=args.short_side or req.export.get("short_side"), force=args.force)
    for c in acc.checks:
        print(f"  [{'通过' if c['passed'] else '未通过'}] {c['name']} {c['detail']}")
    print(f"数据包：{out}（状态 {acc.status}，{len(sel.selected)} 段）")
    return 0 if acc.passed else 1


def cmd_review(args, cfg):
    """把数据包里填好的 review.csv 导入素材库。先检查、再写：有一行不合格就整批不写。"""
    import csv
    from pathlib import Path

    sheet = Path(args.pack) / "review.csv"
    if not sheet.exists():
        print(f"[错误] 找不到 {sheet}（需求里 review: required 时，出包会生成复核表）")
        return 1
    with open(sheet, encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    errors, records, pending = [], [], []
    for r in rows:
        verdict = (r.get("verdict") or "").strip().lower()
        if not verdict:
            pending.append(r["idx"])
            continue
        if verdict not in ("approve", "reject", "withdraw"):
            errors.append(f"第 {r['idx']} 段：verdict 只能填 approve、reject 或 withdraw（撤销），现在是 {verdict!r}")
        elif verdict != "approve" and not (r.get("reason") or "").strip():
            errors.append(f"第 {r['idx']} 段：驳回或撤销必须写 reason（给算法同学和下一轮筛选看）")
        records.append({"shot_id": r["shot_id"], "window_id": r["window_id"], "verdict": verdict,
                        "reason": (r.get("reason") or "").strip(), "reviewer": (r.get("reviewer") or "").strip(),
                        "pack": str(Path(args.pack))})
    if errors:
        print("\n".join(f"[错误] {e}" for e in errors) + "\n没有写入任何复核结果，改好后重新运行。")
        return 1
    _store(args, cfg).add_reviews(records)
    rej = [(r, rec) for r, rec in zip([r for r in rows if (r.get("verdict") or "").strip()], records)
           if rec["verdict"] == "reject"]
    count = {v: sum(x["verdict"] == v for x in records) for v in ("approve", "reject", "withdraw")}
    print(f"已导入 {len(records)} 条：通过 {count['approve']}，驳回 {count['reject']}，撤销 {count['withdraw']}，未复核 {len(pending)}")
    for r, rec in rej:
        print(f"  驳回 第 {r['idx']} 段 {r['source']}：{rec['reason']}")
    if pending:
        print(f"  未复核：第 {', '.join(pending)} 段")
    return 0


def cmd_agent(args, cfg):
    """交互式 Agent：接 OpenAI 兼容接口（环境变量见 clipforge/agent/loop.py），输入 exit 退出。"""
    import json
    from pathlib import Path

    from clipforge.agent.loop import Agent, OpenAICompatLLM

    try:
        llm = OpenAICompatLLM()
    except RuntimeError as e:
        print(f"[错误] {e}")
        return 1

    def confirm(name, a):
        ans = input(f"  ⛔ Agent 要执行写操作 {name}（{json.dumps({k: v for k, v in a.items() if k != 'request'}, ensure_ascii=False)}），"
                    f"同意吗？[y/N] ").strip().lower()
        return ans in ("y", "yes", "是", "同意")

    def on_event(kind, data):
        if kind == "tool_call":
            print(f"  🔧 {data['name']}({', '.join(data['arguments'])})")
        elif not data["result"].get("ok", True):
            print(f"     ← {data['result'].get('error')}")

    agent = Agent(llm, Path.cwd(), max_steps=args.max_steps, confirm=confirm, on_event=on_event)
    print("ClipForge Agent（输入 exit 退出）")
    while True:
        try:
            text = input("\n👤 ").strip()
        except EOFError:
            break
        if text.lower() in ("exit", "quit", "退出"):
            break
        if text:
            print(f"🤖 {agent.ask(text)}")
    return 0


def main(argv: list[str] | None = None) -> None:
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="clipforge")
    ap.add_argument("--config", default=None, help="pipeline.yaml 路径")
    ap.add_argument("--lake", default=None, help="覆盖 pipeline.yaml 里的 lake 目录")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("ingest")
    p.add_argument("src")
    p.set_defaults(fn=cmd_ingest)

    p = sub.add_parser("run")
    p.add_argument("--ops", default=None, help="只跑这些算子，逗号分隔")
    p.add_argument("-j", "--workers", type=int, default=1)
    p.set_defaults(fn=cmd_run)

    sub.add_parser("status").set_defaults(fn=cmd_status)

    p = sub.add_parser("validate")
    p.add_argument("request")
    p.set_defaults(fn=cmd_validate)

    p = sub.add_parser("pack")
    p.add_argument("request")
    p.add_argument("--out", required=False, default=None)
    p.add_argument("--parent", default=None, help="上一版数据包目录，用于生成差异")
    p.add_argument("--short-side", type=int, default=None, help="交付时缩放到的短边")
    p.add_argument("--no-team-rules", action="store_true", help="不套用团队规则（复现规则加入之前的版本）")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--force", action="store_true")
    p.set_defaults(fn=cmd_pack)

    p = sub.add_parser("review", help="导入数据包里填好的 review.csv")
    p.add_argument("pack")
    p.set_defaults(fn=cmd_review)

    p = sub.add_parser("agent", help="交互式 Agent（需要 OpenAI 兼容接口的环境变量）")
    p.add_argument("--max-steps", type=int, default=12, help="一轮对话里最多调用几次模型")
    p.set_defaults(fn=cmd_agent)

    args = ap.parse_args(argv)
    if args.cmd == "pack" and not args.dry_run and not args.out:
        ap.error("pack 需要 --out（或使用 --dry-run）")
    cfg = PipelineConfig.load(args.config) if args.config else PipelineConfig.load()
    sys.exit(args.fn(args, cfg) or 0)


if __name__ == "__main__":
    main()
