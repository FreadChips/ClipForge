"""本地 runner：按视频分组，只算缺的部分，每个视频最多解码一次。

流程：
1. 对每个视频，检查镜头是否已切、每个算子在哪些镜头上还没有结果（按 op_key 判断）。
2. 什么都不缺的视频直接跳过，不解码。
3. 缺的视频交给 worker：解码一次，得到所有缺失算子需要的帧规格，依次跑完（算子融合）。
4. worker 只计算、不写库；主进程每处理完一批视频就写入一次（这是断点续跑的粒度）。

局限（也是 Ray runner 要解决的）：解码和模型推理在同一个进程里，
带模型的算子会在每个 worker 里各加载一份；CPU 阶段和模型阶段无法分别扩缩。
"""

from __future__ import annotations

import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any

from clipforge.core.operator import FRAME_SPECS, Op, ShotView, build_op
from clipforge.engine.store import ERRORS_SCHEMA, SHOTS_SCHEMA, Store
from clipforge.media.decode import decode
from clipforge.media.probe import PROBE_KEY
from clipforge.ops.shots import ShotDetector


@dataclass
class RunStats:
    videos_total: int = 0
    videos_skipped: int = 0
    videos_decoded: int = 0
    shots_detected: int = 0
    computed: Counter = field(default_factory=Counter)
    errors: Counter = field(default_factory=Counter)
    seconds: float = 0.0

    def summary(self) -> str:
        ops = ", ".join(f"{k}={v}" for k, v in sorted(self.computed.items())) or "无"
        errs = ", ".join(f"{k}={v}" for k, v in sorted(self.errors.items())) or "无"
        return (f"视频 {self.videos_total} 个：跳过 {self.videos_skipped}，解码 {self.videos_decoded}；"
                f"新切镜头 {self.shots_detected}；新计算 [{ops}]；错误 [{errs}]；耗时 {self.seconds:.1f}s")


# ---------------- worker 侧 ----------------

_OPS_CACHE: dict[tuple, Op] = {}


def _get_op(name: str, params: dict) -> Op:
    key = (name, tuple(sorted(params.items())))
    if key not in _OPS_CACHE:
        op = build_op(name, params)
        op.setup()  # 每个进程只加载一次模型
        _OPS_CACHE[key] = op
    return _OPS_CACHE[key]


def _err(unit: str, op: str, op_key: str, e: BaseException) -> dict:
    return {"unit_id": unit, "op": op, "op_key": op_key, "error_type": type(e).__name__,
            "message": str(e)[:500], "ts": time.time()}


def process_video(task: dict[str, Any]) -> dict[str, Any]:
    import cv2

    cv2.setNumThreads(1)
    vid, meta = task["video_id"], task["meta"]
    out: dict[str, Any] = {"video_id": vid, "shots": [], "features": {}, "errors": [], "decoded": False}
    detector = ShotDetector(**task["shot_params"])
    ops = {name: _get_op(name, params) for name, params in task["ops"].items()}

    # 新视频要先切镜头，所有算子都要跑；老视频只跑缺结果的算子
    active = list(ops) if task["detect"] else list(task["op_shots"])
    need_specs = {f for name in active for f in ops[name].frames}
    if task["detect"]:
        need_specs.add("det")
    try:
        bundle = decode(meta["path"], [FRAME_SPECS[s] for s in sorted(need_specs)],
                        meta["width"], meta["height"]) if need_specs else None
        out["decoded"] = bundle is not None
    except Exception as e:  # noqa: BLE001
        out["errors"].append(_err(vid, "decode", "-", e))
        return out

    shots = task["shots"]
    if task["detect"]:
        try:
            shots = detector.detect(bundle.times["det"], bundle.frames["det"], meta["duration"],
                                    meta["fps"], vid)
            out["shots"] = shots
        except Exception as e:  # noqa: BLE001
            out["errors"].append(_err(vid, "shots", detector.key, e))
            return out
        bundle.drop("det")
        # 新切出的镜头：所有算子都要算
        task["op_shots"] = {name: [s["shot_id"] for s in shots] for name in ops}

    by_id = {s["shot_id"]: s for s in shots}
    for name, shot_ids in task["op_shots"].items():
        op = ops[name]
        rows = []
        for sid in shot_ids:
            s = by_id[sid]
            view = ShotView(video_id=vid, shot_id=sid, start=s["start"], end=s["end"], meta=meta)
            if bundle is not None and op.frames:
                part = bundle.slice(s["start"], s["end"])
                view.times, view.frames = part.times, part.frames
            try:
                res = op.process(view)
                missing = set(op.outputs) - set(res)
                if missing:
                    raise ValueError(f"算子输出缺少字段 {sorted(missing)}")
                rows.append({"unit_id": sid, "op_key": op.key, "computed_at": time.time(), **res})
            except Exception as e:  # noqa: BLE001  单个镜头失败不影响其他镜头
                out["errors"].append(_err(sid, name, op.key, e))
        out["features"][name] = rows
    return out


# ---------------- 主进程侧 ----------------

def plan(store: Store, op_cfgs: list[dict], shot_params: dict, max_attempts: int = 2) -> tuple[list[dict], RunStats]:
    detector = ShotDetector(**shot_params)
    ops = {c["name"]: build_op(c["name"], c.get("params")) for c in op_cfgs}
    for op in ops.values():
        if op.requires:
            try:
                __import__(op.requires)
            except ImportError as e:
                raise RuntimeError(f"算子 {op.name} 需要 {op.requires}，请先安装对应的可选依赖，"
                                   f"或在 pipeline.yaml 里把它设为 enabled: false") from e
        if msg := op.missing():
            raise RuntimeError(f"算子 {op.name}：{msg}，或在 pipeline.yaml 里把它设为 enabled: false")
    probes = store.features("probe", PROBE_KEY)
    shots_by_video = store.shots(detector.key)
    shot_errs = store.error_counts("shots", detector.key)
    done = {n: store.done_units(n, op.key) for n, op in ops.items()}
    errs = {n: store.error_counts(n, op.key) for n, op in ops.items()}

    stats = RunStats()
    tasks = []
    for v in store.videos():
        vid = v["video_id"]
        if vid not in probes:
            continue
        stats.videos_total += 1
        meta = {**probes[vid], "path": v["path"], "source": v["source"]}
        shots = shots_by_video.get(vid)
        task = {"video_id": vid, "meta": meta, "shot_params": shot_params,
                "ops": {n: c.get("params") or {} for n, c in zip(ops, op_cfgs)},
                "detect": False, "shots": shots or [], "op_shots": {}}
        if shots is None:
            if shot_errs.get(vid, 0) >= max_attempts:
                stats.videos_skipped += 1
                continue
            task["detect"] = True
        else:
            for n in ops:
                missing = [s["shot_id"] for s in shots
                           if s["shot_id"] not in done[n] and errs[n].get(s["shot_id"], 0) < max_attempts]
                if missing:
                    task["op_shots"][n] = missing
            if not task["op_shots"]:
                stats.videos_skipped += 1
                continue
        tasks.append(task)
    return tasks, stats


def run(store: Store, op_cfgs: list[dict], shot_params: dict, workers: int = 1,
        flush_every: int = 8, max_attempts: int = 2) -> RunStats:
    t_start = time.time()
    tasks, stats = plan(store, op_cfgs, shot_params, max_attempts)
    built = {c["name"]: build_op(c["name"], c.get("params")) for c in op_cfgs}
    schemas = {n: op.schema() for n, op in built.items()}
    buf: dict[str, list] = {"shots": [], "errors": []}

    def collect(res: dict) -> None:
        stats.videos_decoded += int(res["decoded"])
        stats.shots_detected += len(res["shots"])
        buf["shots"] += res["shots"]
        buf["errors"] += res["errors"]
        for e in res["errors"]:
            stats.errors[e["op"]] += 1
        for name, rows in res["features"].items():
            buf.setdefault(name, []).extend(rows)
            stats.computed[name] += len(rows)

    def flush() -> None:
        store.append("shots", buf.pop("shots"), SHOTS_SCHEMA)
        store.append("errors", buf.pop("errors"), ERRORS_SCHEMA)
        for name in list(buf):
            store.append_features(name, built[name].key, buf.pop(name), schemas[name])
        buf.update({"shots": [], "errors": []})

    if workers <= 1:
        for i, t in enumerate(tasks, 1):
            collect(process_video(t))
            if i % flush_every == 0:
                flush()
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(process_video, t) for t in tasks]
            for i, f in enumerate(as_completed(futures), 1):
                collect(f.result())
                if i % flush_every == 0:
                    flush()
    flush()
    stats.seconds = time.time() - t_start
    return stats
