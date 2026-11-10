"""ClipForge MCP 服务端：把 tools.py 里的 8 个工具通过 MCP（stdio）暴露给大模型客户端。

启动：python -m clipforge.agent.mcp_server
Claude Code 通过项目根目录的 .mcp.json 自动启动它。

注意：stdio 模式下 stdout 是协议通道，服务端代码不能往 stdout 打印（clipforge 包里只有 cli.py 会打印）。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from mcp.server import MCPServer
from mcp.types import ToolAnnotations

from clipforge.agent.tools import ClipForgeTools

ROOT = Path(os.environ.get("CLIPFORGE_ROOT") or Path(__file__).resolve().parents[2])

INSTRUCTIONS = """你是 ClipForge 的数据助手，帮算法同学从视频素材库里圈出训练数据并交付数据包。
工作流程（按顺序）：
1. 先调用 describe_catalog，了解有哪些动作类别、每个类别的边界子类、团队规则和需求格式；
2. 把用户的话写成结构化需求（格式见 request_example），调用 validate_request；
3. 如果返回 need_clarification，必须先把这些问题问用户，不要自己替用户决定；
   用户回答后写进 taxonomy_overrides（include / exclude）和 clarifications；
4. 调用 preview_pack 预演，把交付数量、缺口、主要排除原因讲给用户，问要不要出包；
5. 用户同意出包后调用 export_pack：第一次调用只返回计划和 confirm_token。如果计划里的交付数和缺口与刚才的预演一致，
   就在同一轮里用完全相同的参数加上 confirm_token 再调用一次执行，不要让用户再确认一遍；不一致时把差异讲给用户再确认。
   submit_review / set_team_rule 会改变之后所有需求的结果：把计划讲给用户，用户明确同意后再带 confirm_token 执行。
6. 用户没提到的设置（排除项、最短边、同一原视频最多几段）由工具补默认值。向用户描述生效的设置时，
   以工具返回的 effective 和 applied_defaults 为准，不要凭印象说；没写每段时长时要问用户。
7. 黑屏、重复、字幕、水印是底线质检，对所有需求始终生效：用户说"不要字幕水印"时不要只写这两项，
   用户没提排除项时也不要写空列表。只有用户明确要保留某类素材（比如要带字幕的）时，才写进 allow，并先跟用户确认。
用户问"某段为什么没选上"时用 explain_exclusion；对比版本用 diff_packs。"""

READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)

server = MCPServer(name="clipforge", instructions=INSTRUCTIONS)
_tools: ClipForgeTools | None = None


def T() -> ClipForgeTools:
    """第一次调用工具时才加载（读配置、打开素材库），服务端启动更快。"""
    global _tools
    if _tools is None:
        _tools = ClipForgeTools(ROOT)
    return _tools


@server.tool(annotations=READ)
def describe_catalog() -> dict[str, Any]:
    """素材库概况和语义层：有哪些动作类别、每个类别的边界子类（需要澄清的）、属性、团队规则、可用排除项、
    已有数据包，以及结构化需求的格式示例 request_example。开始任何需求之前先调用它。"""
    return T().describe_catalog()


@server.tool(annotations=READ)
def validate_request(request: dict[str, Any]) -> dict[str, Any]:
    """校验结构化需求（字典，格式同 request_example）。返回格式错误 errors，和必须先问用户的问题 need_clarification。"""
    return T().validate_request(request=request)


@server.tool(annotations=READ)
def preview_pack(request: dict[str, Any]) -> dict[str, Any]:
    """预演（不切片、不写文件）：能交付多少段、各类别数量、缺口、筛选漏斗、排除原因统计、入选列表；
    需求里有 parent_pack 时还会返回和上一版的差异。"""
    return T().preview_pack(request=request)


@server.tool(annotations=READ)
def explain_exclusion(request: dict[str, Any], query: str) -> dict[str, Any]:
    """解释某段素材在这个需求下的结局（入选第几段，或在哪个阶段、因为什么被排除，附证据）。
    query 可以是视频 ID、标题里的英文词、shot_id 或文件名片段。"""
    return T().explain_exclusion(request=request, query=query)


@server.tool(annotations=READ)
def diff_packs(old_pack: str, new_pack: str) -> dict[str, Any]:
    """对比两个数据包（packs/ 下的目录名）：状态、段数、保留/新增/移除，以及新包里的差异报告。"""
    return T().diff_packs(old_pack=old_pack, new_pack=new_pack)


@server.tool(annotations=WRITE)
def export_pack(request: dict[str, Any], pack_name: str, confirm_token: str = "") -> dict[str, Any]:
    """真正切片出包，写到 packs/<pack_name>，并把需求存档到 configs/requests/agent/。
    两步确认：不带 confirm_token 时只返回计划和确认码；用户同意后用相同参数加确认码再调用。"""
    return T().export_pack(request=request, pack_name=pack_name, confirm_token=confirm_token)


@server.tool(annotations=WRITE)
def submit_review(pack_name: str, decisions: list[dict[str, Any]], reviewer: str = "",
                  confirm_token: str = "") -> dict[str, Any]:
    """记录用户对数据包里片段的复核意见，decisions 例如 [{"idx": 3, "verdict": "reject", "reason": "有字幕"}]。
    驳回必须写原因；驳回的镜头之后所有需求都会排除。两步确认，同 export_pack。"""
    return T().submit_review(pack_name=pack_name, decisions=decisions, reviewer=reviewer,
                             confirm_token=confirm_token)


@server.tool(annotations=WRITE)
def set_team_rule(rule: dict[str, Any], confirm_token: str = "") -> dict[str, Any]:
    """新增或替换团队规则（对所有需求生效）。rule 例如
    {"id": "no_multi_person", "when": {"attr": "multi_person", "cmp": "<", "value": 0.8}, "note": "..."}。
    确认前会返回对最近一个数据包的影响预估。两步确认，同 export_pack。"""
    return T().set_team_rule(rule=rule, confirm_token=confirm_token)


def main() -> None:
    server.run("stdio")


if __name__ == "__main__":
    main()
