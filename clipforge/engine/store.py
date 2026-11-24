"""Lance 存储。

- 每个"算子 + 版本"一张表（相当于列族），如 feat_overlay__v2：
  输出的列由算子版本决定，升版本可能增删列，放进同一张表会结构冲突（真实素材上 overlay v2 加列时踩到过）。
  改参数不改结构，同一版本不同参数共用一张表，靠 op_key 区分。旧版本的表原样保留，可以回头对比。
  新增算子 = 新增一张表，不改写已有数据；查询时用 DuckDB 按 unit_id 拼成宽表。
- 所有写入都由主进程完成（worker 只计算），避免并发提交冲突。
- 表都是追加写；每次写入 Lance 自动生成新版本，可以回到任意历史版本复现。
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import lance
import pyarrow as pa

VIDEOS_SCHEMA = pa.schema([
    pa.field("video_id", pa.string()),
    pa.field("path", pa.string()),
    pa.field("source", pa.string()),  # JSON：来源链接、作者、许可证、标题、陷阱信息
    pa.field("size_bytes", pa.int64()),
    pa.field("ingested_at", pa.float64()),
])

SHOTS_SCHEMA = pa.schema([
    pa.field("video_id", pa.string()),
    pa.field("op_key", pa.string()),
    pa.field("shot_id", pa.string()),
    pa.field("idx", pa.int32()),
    pa.field("start", pa.float64()),
    pa.field("end", pa.float64()),
])

ERRORS_SCHEMA = pa.schema([
    pa.field("unit_id", pa.string()),
    pa.field("op", pa.string()),
    pa.field("op_key", pa.string()),
    pa.field("error_type", pa.string()),
    pa.field("message", pa.string()),
    pa.field("ts", pa.float64()),
])


# 复核结果：驳回按镜头生效（内容问题，换窗口也没用），通过按窗口生效（窗口变了就是另一段片段，要重新复核）
REVIEWS_SCHEMA = pa.schema([
    pa.field("shot_id", pa.string()),
    pa.field("window_id", pa.string()),
    pa.field("verdict", pa.string()),   # approve / reject / withdraw（撤销）
    pa.field("reason", pa.string()),
    pa.field("reviewer", pa.string()),
    pa.field("pack", pa.string()),      # 在哪个数据包上复核的
    pa.field("ts", pa.float64()),
])


def _q(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


class Store:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    # ---- 通用 ----
    def uri(self, name: str) -> str:
        return str(self.root / f"{name}.lance")

    def exists(self, name: str) -> bool:
        return (self.root / f"{name}.lance").exists()

    def read(self, name: str, filter: str | None = None) -> pa.Table | None:
        if not self.exists(name):
            return None
        return lance.dataset(self.uri(name)).to_table(filter=filter)

    def append(self, name: str, rows: list[dict[str, Any]], schema: pa.Schema) -> int:
        if not rows:
            return 0
        table = pa.Table.from_pylist(rows, schema=schema)
        mode = "append" if self.exists(name) else "create"
        lance.write_dataset(table, self.uri(name), schema=schema, mode=mode)
        return len(rows)

    def version(self, name: str) -> int | None:
        return lance.dataset(self.uri(name)).version if self.exists(name) else None

    # ---- 视频 ----
    def videos(self) -> list[dict]:
        t = self.read("videos")
        if t is None:
            return []
        seen: dict[str, dict] = {}
        for r in t.to_pylist():
            r["source"] = json.loads(r["source"] or "{}")
            seen.setdefault(r["video_id"], r)
        return list(seen.values())

    def add_videos(self, rows: list[dict]) -> int:
        for r in rows:
            r["source"] = json.dumps(r.get("source") or {}, ensure_ascii=False)
            r.setdefault("ingested_at", time.time())
        return self.append("videos", rows, VIDEOS_SCHEMA)

    # ---- 镜头 ----
    def shots(self, op_key: str) -> dict[str, list[dict]]:
        t = self.read("shots", filter=f"op_key = {_q(op_key)}")
        out: dict[str, list[dict]] = {}
        if t is None:
            return out
        for r in t.to_pylist():
            out.setdefault(r["video_id"], []).append(r)
        for v in out.values():
            v.sort(key=lambda r: r["idx"])
        return out

    # ---- 特征 ----
    @staticmethod
    def feat_table(op: str, op_key: str) -> str:
        """op_key = 版本号 + 参数哈希（如 v1+3f40de），表名只取版本号：feat_embed__v1。"""
        return f"feat_{op}__{op_key.split('+')[0]}"

    def append_features(self, op: str, op_key: str, rows: list[dict[str, Any]], schema: pa.Schema) -> int:
        return self.append(self.feat_table(op, op_key), rows, schema)

    def features(self, op: str, op_key: str) -> dict[str, dict]:
        t = self.read(self.feat_table(op, op_key), filter=f"op_key = {_q(op_key)}")
        if t is None:
            return {}
        return {r["unit_id"]: r for r in t.to_pylist()}  # 同一单元多次写入时取最后一条

    def done_units(self, op: str, op_key: str) -> set[str]:
        t = self.read(self.feat_table(op, op_key), filter=f"op_key = {_q(op_key)}")
        return set() if t is None else set(t.column("unit_id").to_pylist())

    # ---- 复核 ----
    def add_reviews(self, rows: list[dict]) -> int:
        for r in rows:
            r.setdefault("ts", time.time())
        return self.append("reviews", rows, REVIEWS_SCHEMA)

    def reviews(self) -> tuple[dict[str, dict], dict[str, dict]]:
        """返回 (被驳回的镜头 {shot_id: 记录}, 已通过的窗口 {window_id: 记录})。按时间顺序处理，后发生的覆盖先发生的。

        withdraw = 撤销：复核员看错了，把这个镜头之前的驳回和通过都作废，回到"待复核"。历史记录不删。
        """
        t = self.read("reviews")
        rejected: dict[str, dict] = {}
        approved: dict[str, dict] = {}
        for r in sorted(t.to_pylist() if t is not None else [], key=lambda r: r["ts"]):
            if r["verdict"] in ("reject", "withdraw"):
                approved = {w: a for w, a in approved.items() if a["shot_id"] != r["shot_id"]}
            if r["verdict"] == "reject":
                rejected[r["shot_id"]] = r
            else:
                rejected.pop(r["shot_id"], None)  # 通过或撤销，都解除驳回
            if r["verdict"] == "approve":
                approved[r["window_id"]] = r
        return rejected, approved

    # ---- 错误（dead-letter） ----
    def error_counts(self, op: str, op_key: str) -> dict[str, int]:
        t = self.read("errors", filter=f"op = {_q(op)} AND op_key = {_q(op_key)}")
        counts: dict[str, int] = {}
        if t is not None:
            for u in t.column("unit_id").to_pylist():
                counts[u] = counts.get(u, 0) + 1
        return counts

    def errors(self) -> list[dict]:
        t = self.read("errors")
        return [] if t is None else t.to_pylist()
