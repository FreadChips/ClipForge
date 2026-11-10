"""解码一次，同时产出多种规格的帧。

时间统一用"相对视频流起点"的秒数（减去 stream.start_time），切片时用同一约定。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import av
import numpy as np

from clipforge.core.operator import FrameSpec


def target_size(width: int, height: int, short_side: int) -> tuple[int, int]:
    """等比缩放到短边不超过 short_side，宽高取偶数。"""
    scale = min(1.0, short_side / min(width, height))
    w = max(2, int(round(width * scale / 2)) * 2)
    h = max(2, int(round(height * scale / 2)) * 2)
    return w, h


@dataclass
class FrameBundle:
    times: dict[str, np.ndarray] = field(default_factory=dict)
    frames: dict[str, list[np.ndarray]] = field(default_factory=dict)

    def slice(self, start: float, end: float) -> FrameBundle:
        out = FrameBundle()
        for name, ts in self.times.items():
            idx = np.nonzero((ts >= start - 1e-6) & (ts < end - 1e-6))[0]
            out.times[name] = ts[idx]
            out.frames[name] = [self.frames[name][i] for i in idx]
        return out

    def drop(self, name: str) -> None:
        self.times.pop(name, None)
        self.frames.pop(name, None)


def stream_t0(stream) -> float:
    if stream.start_time is not None and stream.time_base is not None:
        return float(stream.start_time * stream.time_base)
    return 0.0


def decode(path: str | Path, specs: list[FrameSpec], width: int, height: int) -> FrameBundle:
    bundle = FrameBundle()
    if not specs:
        return bundle
    sizes = {s.name: target_size(width, height, s.short_side) for s in specs}
    next_t = {s.name: 0.0 for s in specs}
    times: dict[str, list[float]] = {s.name: [] for s in specs}
    frames: dict[str, list[np.ndarray]] = {s.name: [] for s in specs}

    with av.open(str(path)) as c:
        st = c.streams.video[0]
        st.thread_type = "AUTO"
        t0 = stream_t0(st)
        fps = float(st.average_rate or 25)
        for i, frame in enumerate(c.decode(st)):
            t = (frame.time - t0) if frame.time is not None else i / fps
            for s in specs:
                if s.fps is not None and t + 1e-6 < next_t[s.name]:
                    continue
                w, h = sizes[s.name]
                fmt = "gray" if s.gray else "rgb24"
                frames[s.name].append(frame.reformat(width=w, height=h, format=fmt).to_ndarray())
                times[s.name].append(t)
                if s.fps is not None:
                    step = 1.0 / s.fps
                    while next_t[s.name] <= t + 1e-6:
                        next_t[s.name] += step

    for s in specs:
        bundle.times[s.name] = np.asarray(times[s.name], dtype=np.float64)
        bundle.frames[s.name] = frames[s.name]
    return bundle


def grab_frame(path: str | Path, t: float, short_side: int = 360) -> np.ndarray | None:
    """取最接近时间 t 的一帧（用于拼图）。"""
    with av.open(str(path)) as c:
        st = c.streams.video[0]
        t0 = stream_t0(st)
        w, h = target_size(st.codec_context.width, st.codec_context.height, short_side)
        if st.time_base is not None and t > 0.5:
            c.seek(int((t + t0 - 0.5) / st.time_base), stream=st, backward=True)
        last = None
        for frame in c.decode(st):
            last = frame
            if frame.time is not None and frame.time - t0 >= t:
                break
        return None if last is None else last.reformat(width=w, height=h, format="rgb24").to_ndarray()
