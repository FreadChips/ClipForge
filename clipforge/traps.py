"""陷阱素材：在干净素材上人为制造已知问题，作为排除清单和算子评测的真值。"""

from __future__ import annotations

import cv2
import numpy as np

SUBTITLE_LINES = ["Today we are making a simple home recipe", "Cut everything into small even pieces",
                  "Keep stirring so nothing sticks to the pot"]


def subtitle(text: str, rel_height: float = 0.05):
    """底部居中的白字黑边字幕。rel_height 是字高占短边的比例。"""

    def fn(img: np.ndarray, t: float) -> np.ndarray:
        h, w = img.shape[:2]
        line = SUBTITLE_LINES[int(t // 3) % len(SUBTITLE_LINES)] if text == "auto" else text
        scale = rel_height * min(h, w) / 22.0
        thick = max(1, int(scale * 2))
        (tw, th), _ = cv2.getTextSize(line, cv2.FONT_HERSHEY_SIMPLEX, scale, thick)
        org = ((w - tw) // 2, int(h * 0.92))
        out = img.copy()
        cv2.putText(out, line, org, cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), thick * 3, cv2.LINE_AA)
        cv2.putText(out, line, org, cv2.FONT_HERSHEY_SIMPLEX, scale, (255, 255, 255), thick, cv2.LINE_AA)
        return out

    return fn


def watermark(label: str = "STOCKCLIP", corner: str = "top_right", alpha: float = 0.6):
    def fn(img: np.ndarray, t: float) -> np.ndarray:
        h, w = img.shape[:2]
        s = min(h, w)
        scale = s / 600.0
        thick = max(1, int(scale * 2))
        (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_DUPLEX, scale, thick)
        pad = int(0.03 * s)
        x = w - tw - 2 * pad if "right" in corner else pad
        y = pad if "top" in corner else h - th - 3 * pad
        overlay = img.copy()
        cv2.rectangle(overlay, (x - pad // 2, y), (x + tw + pad // 2, y + th + pad), (255, 255, 255), thick)
        cv2.putText(overlay, label, (x, y + th + pad // 3), cv2.FONT_HERSHEY_DUPLEX, scale, (255, 255, 255),
                    thick, cv2.LINE_AA)
        return cv2.addWeighted(overlay, alpha, img, 1 - alpha, 0)

    return fn


def black_gap(start: float, end: float):
    def fn(img: np.ndarray, t: float) -> np.ndarray:
        return np.zeros_like(img) if start <= t < end else img

    return fn


def near_duplicate(crop: float = 0.04, brightness: int = 8):
    """裁掉一圈边再放大回原尺寸，并调亮一点：模拟同一素材被二次加工。"""

    def fn(img: np.ndarray, t: float) -> np.ndarray:
        h, w = img.shape[:2]
        dy, dx = int(h * crop), int(w * crop)
        out = cv2.resize(img[dy:h - dy, dx:w - dx], (w, h), interpolation=cv2.INTER_LINEAR)
        return cv2.add(out, np.full_like(out, brightness))

    return fn
