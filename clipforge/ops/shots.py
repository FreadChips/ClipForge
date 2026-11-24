"""S1 镜头切分：PySceneDetect 的 AdaptiveDetector（自适应帧差），外面包一层适配。

v1、v2 是自己写的自适应帧差。v3 换成成熟库，依据是在 26 个真实视频上的对比：
25 个结果一致，剩下 1 个（俯拍摆盘，手快速划出画面）逐帧看是自写版误切。
适配层负责三件事：
- 直接喂"解码一次"得到的 det 帧（每帧、短边 64），不让它自己再解码一遍；
- 片尾不足 min_shot_s 的切点丢弃，避免切出长度接近 0 的尾巴镜头；
- 库的版本号进 key：升级 PySceneDetect 后结果可能变，要自动重切。
只处理硬切；渐变转场不在检测范围内。
"""

from __future__ import annotations

from importlib.metadata import version as lib_version

import cv2
import numpy as np

from clipforge.core.ids import params_hash, shot_id


class ShotDetector:
    name = "shots"
    version = "v3"

    def __init__(self, threshold: float = 3.0, min_content: float = 15.0, min_shot_s: float = 0.6) -> None:
        self.params = dict(threshold=threshold, min_content=min_content, min_shot_s=min_shot_s)

    @property
    def key(self) -> str:
        return f"{self.version}+{params_hash({**self.params, 'scenedetect': lib_version('scenedetect')})}"

    def cuts(self, times: np.ndarray, frames: list[np.ndarray], duration: float, fps: float) -> list[float]:
        """喂入 RGB 小帧，返回切点时间（秒）。"""
        from scenedetect import AdaptiveDetector, FrameTimecode

        p = self.params
        det = AdaptiveDetector(adaptive_threshold=p["threshold"], min_content_val=p["min_content"],
                               min_scene_len=max(1, round(fps * p["min_shot_s"])))
        found = []
        for i, f in enumerate(frames):  # PySceneDetect 要 BGR
            found += det.process_frame(FrameTimecode(i, fps=fps), cv2.cvtColor(f, cv2.COLOR_RGB2BGR))
        secs = [float(times[c.frame_num]) for c in found]
        return [t for t in secs if t >= p["min_shot_s"] and duration - t >= p["min_shot_s"]]

    def detect(self, times: np.ndarray, frames: list[np.ndarray], duration: float, fps: float,
               video_id: str) -> list[dict]:
        bounds = [0.0] + self.cuts(times, frames, duration, fps) + [duration]
        rows = []
        for idx, (a, b) in enumerate(zip(bounds[:-1], bounds[1:])):
            a, b = round(a, 3), round(b, 3)
            rows.append({"video_id": video_id, "op_key": self.key, "shot_id": shot_id(video_id, a, b),
                         "idx": idx, "start": a, "end": b})
        return rows
