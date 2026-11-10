"""读取视频元数据（不解码画面）。用 PyAV 自带的 FFmpeg，不依赖系统 ffprobe。"""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import av
import pyarrow as pa

PROBE_KEY = "v1"

PROBE_OUTPUTS: dict[str, pa.DataType] = {
    "duration": pa.float64(),
    "fps": pa.float64(),
    "width": pa.int32(),
    "height": pa.int32(),
    "short_side": pa.int32(),
    "codec": pa.string(),
    "n_frames": pa.int64(),
    "has_audio": pa.bool_(),
}


def probe(path: str | Path) -> dict:
    with av.open(str(path)) as c:
        if not c.streams.video:
            raise ValueError("没有视频流")
        s = c.streams.video[0]
        rate = s.average_rate or s.guessed_rate or Fraction(25)
        fps = float(rate)
        if s.duration is not None and s.time_base is not None:
            duration = float(s.duration * s.time_base)
        elif c.duration is not None:
            duration = c.duration / av.time_base
        else:
            raise ValueError("无法得到时长")
        width, height = int(s.codec_context.width), int(s.codec_context.height)
        if width <= 0 or height <= 0:
            raise ValueError("分辨率无效")
        n_frames = int(s.frames) if s.frames else int(round(duration * fps))
        return {
            "duration": duration,
            "fps": fps,
            "width": width,
            "height": height,
            "short_side": min(width, height),
            "codec": s.codec_context.name,
            "n_frames": n_frames,
            "has_audio": bool(c.streams.audio),
        }
