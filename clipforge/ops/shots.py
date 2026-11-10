"""S1 镜头切分：自适应帧差检测（思路同 PySceneDetect 的 AdaptiveDetector）。

直接用"解码一次"得到的 det 帧（每帧、短边 64）计算，不用为切分单独再解码一遍。
当前只处理硬切；渐变转场由后面的黑屏/质量检测兜底。
"""

from __future__ import annotations

import cv2
import numpy as np

from clipforge.core.ids import params_hash, shot_id


class ShotDetector:
    name = "shots"
    version = "v2"  # v2：视频末尾 min_shot_s 以内的切点不算（v1 会切出长度为 0 的尾巴镜头）

    def __init__(self, threshold: float = 3.0, min_content: float = 12.0, min_shot_s: float = 0.6,
                 window_s: float = 0.5) -> None:
        self.params = dict(threshold=threshold, min_content=min_content, min_shot_s=min_shot_s,
                           window_s=window_s)

    @property
    def key(self) -> str:
        return f"{self.version}+{params_hash(self.params)}"

    def scores(self, frames: list[np.ndarray]) -> np.ndarray:
        if len(frames) < 2:
            return np.zeros(len(frames))
        hsv = [cv2.cvtColor(f, cv2.COLOR_RGB2HSV).astype(np.int16) for f in frames]
        s = [0.0] + [float(np.abs(hsv[i] - hsv[i - 1]).mean()) for i in range(1, len(hsv))]
        return np.asarray(s)

    def detect(self, times: np.ndarray, frames: list[np.ndarray], duration: float, fps: float,
               video_id: str) -> list[dict]:
        p = self.params
        score = self.scores(frames)
        k = max(2, int(round(fps * p["window_s"])))
        cuts: list[float] = []
        last = 0.0
        for i in range(1, len(score)):
            lo, hi = max(1, i - k), min(len(score), i + k + 1)
            neigh = np.concatenate([score[lo:i], score[i + 1:hi]])
            avg = float(neigh.mean()) if len(neigh) else 0.0
            ratio = score[i] / (avg + 1e-3)
            t = float(times[i])
            if (score[i] >= p["min_content"] and ratio >= p["threshold"]
                    and t - last >= p["min_shot_s"]          # 离上一个切点够远
                    and duration - t >= p["min_shot_s"]):    # 离视频结尾也够远，否则这一小段并入前一个镜头
                cuts.append(t)
                last = t
        bounds = [0.0] + cuts + [duration]
        rows = []
        for idx, (a, b) in enumerate(zip(bounds[:-1], bounds[1:])):
            if b - a < 1e-3:
                continue
            a, b = round(a, 3), round(b, 3)
            rows.append({"video_id": video_id, "op_key": self.key, "shot_id": shot_id(video_id, a, b),
                         "idx": idx, "start": a, "end": b})
        return rows
