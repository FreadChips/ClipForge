"""S5 慢动作。

v0：只看来源标题/链接里的关键词（不需要解码，几乎零成本）。
v1（第 2 周）：对切菜、搅拌这类周期动作，用光流信号的主频判断；升版本后会自动重算这一列。
"""

from __future__ import annotations

import re

import pyarrow as pa

from clipforge.core.operator import Op, ShotView, register

KEYWORDS = re.compile(r"slow[\s\-_]?mo(tion)?|慢动作|升格", re.IGNORECASE)


@register
class SlowMotion(Op):
    name = "slowmo"
    version = "v0"
    frames = ()
    outputs = {"kw_hit": pa.bool_(), "evidence": pa.string()}

    def process(self, shot: ShotView) -> dict:
        src = shot.meta.get("source", {})
        text = " ".join(str(src.get(k, "")) for k in ("title", "source_url", "query"))
        m = KEYWORDS.search(text)
        return {"kw_hit": bool(m), "evidence": m.group(0) if m else ""}
