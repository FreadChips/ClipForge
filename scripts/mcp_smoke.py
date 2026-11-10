"""MCP 冒烟测试：像 Claude Code 一样以子进程启动 ClipForge MCP 服务端，列出工具并调用几个。

  python scripts/mcp_smoke.py
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent.parent


def g(obj, snake: str, camel: str):
    """mcp 2.x 的字段是 snake_case（server_info），1.x 是 camelCase（serverInfo），两种都认。"""
    return getattr(obj, snake, None) if hasattr(obj, snake) else getattr(obj, camel, None)


def payload(res) -> dict:
    """工具结果：优先取结构化内容，否则解析文本内容。"""
    sc = g(res, "structured_content", "structuredContent")
    if sc:
        return sc.get("result", sc) if isinstance(sc, dict) else sc
    return json.loads(res.content[0].text)


async def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    params = StdioServerParameters(command=sys.executable, args=["-m", "clipforge.agent.mcp_server"],
                                   env={"CLIPFORGE_ROOT": str(ROOT), "PYTHONIOENCODING": "utf-8"})
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as s:
            init = await s.initialize()
            name = g(init, "server_info", "serverInfo").name
            print(f"连上服务端：{name}；instructions 前 40 字：{(init.instructions or '')[:40]}…\n")
            tools = (await s.list_tools()).tools
            print(f"工具 {len(tools)} 个：")
            for t in tools:
                ro = g(t.annotations, "read_only_hint", "readOnlyHint") if t.annotations else None
                print(f"  {'只读' if ro else '写入'}  {t.name:<18} 参数 {list(g(t, 'input_schema', 'inputSchema').get('properties', {}))}")

            cat = payload(await s.call_tool("describe_catalog", {}))
            print(f"\ndescribe_catalog → 视频 {cat['library']['videos']} 个，镜头 {cat['library']['shots']} 个，"
                  f"动作 {list(cat['actions'])}")
            req = {"request_id": "mcp_smoke", "quota": {"stir": 4}, "constraints": {"duration_s": [4, 12]},
                   "exclude": ["BLACK_FRAMES", "DUPLICATE"]}
            v = payload(await s.call_tool("validate_request", {"request": req}))
            print(f"validate_request → ok={v['ok']}，要先问用户：{v['need_clarification']}")
            req["taxonomy_overrides"] = {"stir": {"include": ["whisk", "stir_fry"]}}
            p = payload(await s.call_tool("preview_pack", {"request": req}))
            print(f"preview_pack（澄清后）→ 交付 {p['deliver']} 段，缺口 {p['shortfall'] or '无'}")
            e = payload(await s.call_tool("export_pack", {"request": req, "pack_name": "mcp_smoke"}))
            print(f"export_pack（不带确认码）→ needs_confirmation={e.get('needs_confirmation')}，"
                  f"确认码 {e.get('confirm_token')}（没有真的出包）")


if __name__ == "__main__":
    asyncio.run(main())
