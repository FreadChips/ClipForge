"""视频写出：切片交付、制作陷阱素材、生成合成测试视频。统一重新编码（不用流复制），保证切点准确。"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from fractions import Fraction
from pathlib import Path

import av
import numpy as np

from clipforge.media.decode import stream_t0, target_size

FrameFn = Callable[[np.ndarray, float], np.ndarray]


class VideoWriter:
    def __init__(self, dst: str | Path, width: int, height: int, fps: float | Fraction,
                 crf: int = 20, preset: str = "veryfast") -> None:
        Path(dst).parent.mkdir(parents=True, exist_ok=True)
        rate = fps if isinstance(fps, Fraction) else Fraction(fps).limit_denominator(1001)
        self.out = av.open(str(dst), "w")
        self.st = self.out.add_stream("libx264", rate=rate)
        self.st.width, self.st.height = width - width % 2, height - height % 2
        self.st.pix_fmt = "yuv420p"
        self.st.options = {"crf": str(crf), "preset": preset}
        self.n = 0

    def write(self, img: np.ndarray) -> None:
        h, w = self.st.height, self.st.width
        if img.shape[0] != h or img.shape[1] != w:
            img = np.ascontiguousarray(img[:h, :w])
        vf = av.VideoFrame.from_ndarray(img, format="rgb24")
        vf.pts = self.n
        self.n += 1
        for pkt in self.st.encode(vf):
            self.out.mux(pkt)

    def close(self) -> None:
        for pkt in self.st.encode():
            self.out.mux(pkt)
        self.out.close()

    def __enter__(self) -> VideoWriter:
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def write_frames(dst: str | Path, frames: Iterable[np.ndarray], fps: float, **kw) -> int:
    it = iter(frames)
    first = next(it)
    with VideoWriter(dst, first.shape[1], first.shape[0], fps, **kw) as w:
        w.write(first)
        for img in it:
            w.write(img)
        return w.n


def transform_video(src: str | Path, dst: str | Path, fn: FrameFn | None = None, *,
                    start: float | None = None, end: float | None = None,
                    short_side: int | None = None, crf: int = 20) -> int:
    """解码 src 的 [start, end) 区间，逐帧套用 fn(img, t) 后编码到 dst。返回写出的帧数。"""
    with av.open(str(src)) as c:
        st = c.streams.video[0]
        st.thread_type = "AUTO"
        t0 = stream_t0(st)
        rate = st.average_rate or Fraction(25)
        sw, sh = st.codec_context.width, st.codec_context.height
        w, h = target_size(sw, sh, short_side) if short_side else (sw - sw % 2, sh - sh % 2)
        if start and st.time_base is not None:
            c.seek(int((start + t0) / st.time_base), stream=st, backward=True)
        writer = None
        try:
            for i, frame in enumerate(c.decode(st)):
                t = (frame.time - t0) if frame.time is not None else i / float(rate)
                if start is not None and t < start - 1e-6:
                    continue
                if end is not None and t >= end - 1e-6:
                    break
                img = frame.reformat(width=w, height=h, format="rgb24").to_ndarray()
                if fn is not None:
                    img = fn(img, t)
                if writer is None:
                    writer = VideoWriter(dst, img.shape[1], img.shape[0], rate, crf=crf)
                writer.write(img)
        finally:
            if writer is not None:
                writer.close()
        return 0 if writer is None else writer.n


def cut(src: str | Path, dst: str | Path, start: float, end: float,
        short_side: int | None = None) -> int:
    return transform_video(src, dst, None, start=start, end=end, short_side=short_side)
