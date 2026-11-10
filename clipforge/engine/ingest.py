"""S0 入库：内容哈希 + 元数据探测。坏文件写入 errors 表，不中断整批。

同目录下的同名 .json（下载脚本生成）作为来源信息：来源链接、作者、许可证、标题、陷阱信息。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from clipforge.core.ids import file_hash
from clipforge.core.operator import Op
from clipforge.engine.store import ERRORS_SCHEMA, Store
from clipforge.media.probe import PROBE_KEY, PROBE_OUTPUTS, probe

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}


class _ProbeSchema(Op):
    name = "probe"
    version = PROBE_KEY
    outputs = PROBE_OUTPUTS


@dataclass
class IngestStats:
    scanned: int = 0
    added: int = 0
    skipped_known: int = 0
    failed: list[str] = field(default_factory=list)


def ingest(store: Store, src: str | Path) -> IngestStats:
    stats = IngestStats()
    known = {v["video_id"] for v in store.videos()}
    files = sorted(p for p in Path(src).rglob("*") if p.suffix.lower() in VIDEO_EXTS)
    videos, probes, errors = [], [], []
    for p in files:
        stats.scanned += 1
        vid = file_hash(p)
        if vid in known:
            stats.skipped_known += 1
            continue
        try:
            meta = probe(p)
        except Exception as e:  # noqa: BLE001  坏文件进 dead-letter
            errors.append({"unit_id": vid, "op": "probe", "op_key": PROBE_KEY,
                           "error_type": type(e).__name__, "message": f"{p.name}: {e}", "ts": time.time()})
            stats.failed.append(p.name)
            continue
        sidecar = p.with_suffix(".json")
        source = json.loads(sidecar.read_text(encoding="utf-8")) if sidecar.exists() else {}
        source.setdefault("file_name", p.name)
        videos.append({"video_id": vid, "path": str(p.resolve()), "source": source,
                       "size_bytes": p.stat().st_size})
        probes.append({"unit_id": vid, "op_key": PROBE_KEY, "computed_at": time.time(), **meta})
        known.add(vid)
        stats.added += 1
    store.add_videos(videos)
    store.append_features("probe", PROBE_KEY, probes, _ProbeSchema.schema())
    store.append("errors", errors, ERRORS_SCHEMA)
    return stats
