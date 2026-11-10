"""Agent 评测入口。

  python scripts/eval_agent.py --policy oracle   # 理想策略：验证评分器（应该满分）
  python scripts/eval_agent.py --policy naive    # 反面策略：验证评分器能抓出问题
  python scripts/eval_agent.py --policy llm      # 真实大模型（先设置 CLIPFORGE_LLM_* 环境变量）

报告写到 data/eval/report_<policy>.md（和同名 .json）；评测出的数据包写到临时目录，不弄乱 packs/。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from clipforge.agent.evaluate import POLICIES, dump, evaluate, load_cases, to_markdown  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--policy", choices=[*POLICIES, "llm"], default="oracle")
    ap.add_argument("--cases", default=str(ROOT / "data" / "eval" / "agent_cases.yaml"))
    ap.add_argument("--only", default=None, help="只跑这些用例，逗号分隔")
    args = ap.parse_args()

    cases = load_cases(args.cases)
    if args.only:
        cases = [c for c in cases if c["id"] in args.only.split(",")]
    if args.policy == "llm":
        from clipforge.agent.loop import OpenAICompatLLM

        make = lambda case: OpenAICompatLLM()  # noqa: E731
    else:
        make = POLICIES[args.policy]
    grades, summary = evaluate(cases, make, ROOT)
    # 报告按评测集命名：agent_cases.yaml → report_<策略>.md；agent_cases_holdout.yaml → report_holdout_<策略>.md
    stem = Path(args.cases).stem
    prefix = "" if stem == "agent_cases" else stem.removeprefix("agent_cases_") + "_"
    report = ROOT / "data" / "eval" / f"report_{prefix}{args.policy}.md"
    dump(report, args.policy, grades, summary)
    print(to_markdown(args.policy, grades, summary))
    print(f"报告：{report}")


if __name__ == "__main__":
    main()
