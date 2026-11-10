"""最小的 Agent 循环（function calling），用来讲清原理：

    用户一句话 → 模型 →（要调用工具吗？）→ 执行工具 → 结果喂回模型 → 模型 → … → 文字回答

- 工具的名字、说明和 JSON Schema 直接从 MCP 服务端取，只有一个来源，不重复定义；
- 模型通过 LLM 接口接入：OpenAICompatLLM 接任意 OpenAI 兼容接口，ScriptedLLM 是回放预设调用的假模型（测试用）；
- 护栏：最大步数；模型带确认码调用写工具时，循环自己停下来问人——不依赖模型老实地去问。
"""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol

from clipforge.agent.tools import ClipForgeTools

WRITE_TOOLS = {"export_pack", "submit_review", "set_team_rule"}


@dataclass
class Reply:
    content: str | None
    tool_calls: list[dict] = field(default_factory=list)  # [{"id", "name", "arguments": dict}]


class LLM(Protocol):
    def chat(self, messages: list[dict], tools: list[dict]) -> Reply: ...


class OpenAICompatLLM:
    """任意 OpenAI 兼容接口。配置写在项目根目录的 .env（已在 .gitignore 里，不会提交），模板见 .env.example：
    CLIPFORGE_LLM_BASE_URL、CLIPFORGE_LLM_API_KEY、CLIPFORGE_LLM_MODEL。同名的环境变量优先于 .env。"""

    def __init__(self) -> None:
        from openai import OpenAI

        from clipforge.config import ROOT, load_dotenv

        load_dotenv()
        missing = [k for k in ("CLIPFORGE_LLM_BASE_URL", "CLIPFORGE_LLM_API_KEY", "CLIPFORGE_LLM_MODEL")
                   if not os.environ.get(k)]
        if missing:
            raise RuntimeError(f"缺少 {missing}：在 {ROOT / '.env'} 里填上你用的 OpenAI 兼容服务的地址、Key、模型名"
                               f"（模板见 .env.example）")
        self.client = OpenAI(base_url=os.environ["CLIPFORGE_LLM_BASE_URL"], api_key=os.environ["CLIPFORGE_LLM_API_KEY"])
        self.model = os.environ["CLIPFORGE_LLM_MODEL"]

    def chat(self, messages: list[dict], tools: list[dict]) -> Reply:
        msg = self.client.chat.completions.create(model=self.model, messages=messages, tools=tools).choices[0].message
        calls = [{"id": c.id, "name": c.function.name, "arguments": json.loads(c.function.arguments or "{}")}
                 for c in (msg.tool_calls or [])]
        return Reply(content=msg.content, tool_calls=calls)


class ScriptedLLM:
    """假模型：按顺序回放预设的回复。每一步可以是文字，或一组工具调用；
    工具调用的参数可以是函数，拿到上一步的工具结果再算（比如把确认码填进去）。"""

    def __init__(self, steps: list[Any]) -> None:
        self.steps = list(steps)
        self.seen: list[list[dict]] = []

    def chat(self, messages: list[dict], tools: list[dict]) -> Reply:
        self.seen.append(messages)
        step = self.steps.pop(0)
        if isinstance(step, str):
            return Reply(content=step)
        last = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
        calls = []
        for i, (name, args) in enumerate(step):
            calls.append({"id": f"call_{len(self.seen)}_{i}", "name": name,
                          "arguments": args(last[-1] if last else {}) if callable(args) else args})
        return Reply(content=None, tool_calls=calls)


def tool_schemas() -> tuple[str, list[dict]]:
    """从 MCP 服务端取工作流程说明和工具定义，转成 OpenAI function calling 的格式。"""
    from clipforge.agent.mcp_server import INSTRUCTIONS, server

    out = []
    for t in asyncio.run(server.list_tools()):
        schema = getattr(t, "input_schema", None) or getattr(t, "inputSchema", None)
        out.append({"type": "function", "function": {"name": t.name, "description": t.description or "",
                                                     "parameters": schema}})
    return INSTRUCTIONS, out


class Agent:
    def __init__(self, llm: LLM, root: str | Path = ".", max_steps: int = 12,
                 confirm: Callable[[str, dict], bool] | None = None,
                 on_event: Callable[[str, Any], None] | None = None, out_root: str | Path | None = None) -> None:
        self.llm, self.max_steps = llm, max_steps
        self.tools = ClipForgeTools(root, out_root)
        self.system, self.schemas = tool_schemas()
        self.confirm = confirm or (lambda name, args: False)  # 默认拒绝写操作：没人确认就不执行
        self.on_event = on_event or (lambda kind, data: None)
        self.messages: list[dict] = [{"role": "system", "content": self.system}]

    def _run_tool(self, name: str, args: dict) -> dict:
        if not hasattr(self.tools, name) or name.startswith("_"):
            return {"ok": False, "error": f"没有工具 {name!r}", "hint": f"可用：{[s['function']['name'] for s in self.schemas]}"}
        # 护栏：模型带着确认码调用写工具 = 它要真正执行了，这时由循环直接问人，而不是相信模型已经问过
        if name in WRITE_TOOLS and args.get("confirm_token"):
            if not self.confirm(name, args):
                return {"ok": False, "error": "用户没有同意执行这个写操作", "next": "问用户想怎么调整"}
        try:
            return getattr(self.tools, name)(**args)
        except TypeError as e:  # 参数名写错之类
            return {"ok": False, "error": f"参数不对：{e}"}

    def ask(self, user_text: str) -> str:
        """一轮对话：可能调用多次工具，直到模型给出文字回答（或者到达最大步数）。多轮对话会保留上下文。"""
        self.messages.append({"role": "user", "content": user_text})
        for _ in range(self.max_steps):
            reply = self.llm.chat(self.messages, self.schemas)
            if not reply.tool_calls:
                self.messages.append({"role": "assistant", "content": reply.content or ""})
                return reply.content or ""
            self.messages.append({"role": "assistant", "content": reply.content, "tool_calls": [
                {"id": c["id"], "type": "function",
                 "function": {"name": c["name"], "arguments": json.dumps(c["arguments"], ensure_ascii=False)}}
                for c in reply.tool_calls]})
            for c in reply.tool_calls:
                self.on_event("tool_call", c)
                result = self._run_tool(c["name"], c["arguments"])
                self.on_event("tool_result", {"name": c["name"], "result": result})
                self.messages.append({"role": "tool", "tool_call_id": c["id"],
                                      "content": json.dumps(result, ensure_ascii=False, default=str)})
        return f"（已到最大步数 {self.max_steps}，停下来了。请把需求说得更具体一些，或者分几步来。）"
