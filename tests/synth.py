"""合成测试视频：平滑随机纹理水平滚动（有内容、有运动、不同种子互不相似）。"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from clipforge.media.writer import VideoWriter


def texture(seed: int, h: int, w: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    low = rng.random((max(2, h // 24), max(2, w // 24), 3)).astype(np.float32)
    big = cv2.resize(low, (w, h), interpolation=cv2.INTER_CUBIC)
    fine = rng.random((h, w, 3)).astype(np.float32) * 0.15
    img = np.clip((big * 0.85 + fine) * 255, 0, 255)
    return img.astype(np.uint8)


def segment_frames(seed: int, w: int, h: int, fps: int, dur: float, speed: int = 4):
    n = int(round(dur * fps))
    base = texture(seed, h, w + speed * n + 1)
    for i in range(n):
        yield np.ascontiguousarray(base[:, i * speed: i * speed + w])


def make_video(dst: Path, segments: list[tuple[int, float]], w: int = 1280, h: int = 720, fps: int = 25,
               fn=None) -> Path:
    """segments: [(种子, 时长)]；种子为 None 表示黑屏。fn(img, t) 可叠加陷阱。"""
    with VideoWriter(dst, w, h, fps) as wr:
        t = 0.0
        for seed, dur in segments:
            frames = (np.zeros((h, w, 3), np.uint8) for _ in range(int(round(dur * fps)))) if seed is None \
                else segment_frames(seed, w, h, fps, dur)
            for img in frames:
                wr.write(fn(img, t) if fn else img)
                t += 1.0 / fps
    return dst
