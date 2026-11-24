"""造一批没参与过阈值调整的片段，用来公平对比自写算子和现成工具。

干净组：全部原视频（含被陷阱替换掉的原片）各取前 8 秒；
水印组、字幕组：各 6 种新样式 × 2 个底片（固定随机种子抽，不挑）。
全部用同样参数重新编码，避免"编码差异"变成线索。真值写到 data/compare/truth.json。

  python scripts/make_compare_set.py           # A 组：选方案用
  python scripts/make_compare_set.py --set b   # B 组：方案定了以后再考一次，含不该被判的"场景文字"
"""

from __future__ import annotations

import json
import math
import random
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from clipforge.media.writer import transform_video  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "compare"
SECONDS = 8.0


def font(px: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(f"C:/Windows/Fonts/{'msyhbd' if bold else 'msyh'}.ttc", max(8, int(px)))


def overlay_fn(draw_layer):
    """draw_layer(w, h, t) -> 透明图层的 key 和画法；同一个 key 只画一次。"""
    cache: dict = {}

    def fn(img: np.ndarray, t: float) -> np.ndarray:
        h, w = img.shape[:2]
        key, paint = draw_layer(w, h, t)
        if (key, w, h) not in cache:
            layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            paint(ImageDraw.Draw(layer), layer)
            a = np.asarray(layer).astype(np.float32)
            cache[(key, w, h)] = (a[..., :3], a[..., 3:] / 255.0)
        rgb, alpha = cache[(key, w, h)]
        return (img * (1 - alpha) + rgb * alpha).astype(np.uint8)

    return fn


def text_at(s, xy, px, fill, anchor, stroke=0, bold=False):
    def paint_for(w, h):
        def paint(d, layer):
            d.text((xy[0] * w, xy[1] * h), s, font=font(px * min(w, h), bold), fill=fill, anchor=anchor,
                   stroke_width=int(stroke * min(w, h)), stroke_fill=(0, 0, 0, fill[3]))
        return paint
    return overlay_fn(lambda w, h, t: ("k", paint_for(w, h)))


def logo_graphic():  # 没有文字的图形 logo
    def layer(w, h, t):
        def paint(d, _):
            s = min(w, h); x, y, r = int(.05 * s), int(.05 * s), int(.10 * s)
            d.ellipse([x, y, x + r, y + r], outline=(255, 255, 255, 190), width=max(2, s // 180))
            d.polygon([(x + r * .35, y + r * .25), (x + r * .35, y + r * .75), (x + r * .78, y + r * .5)],
                      fill=(255, 255, 255, 190))
        return "k", paint
    return overlay_fn(layer)


def tiled():  # 斜向平铺的半透明文字
    def layer(w, h, t):
        def paint(d, im):
            tile = Image.new("RGBA", (w * 2, h * 2), (0, 0, 0, 0)); dd = ImageDraw.Draw(tile); s = min(w, h)
            for y in range(0, h * 2, int(.28 * s)):
                for x in range(0, w * 2, int(.55 * s)):
                    dd.text((x, y), "SAMPLE", font=font(.07 * s, True), fill=(255, 255, 255, 80))
            tile = tile.rotate(25).crop((w // 2, h // 2, w // 2 + w, h // 2 + h)); im.alpha_composite(tile)
        return "k", paint
    return overlay_fn(layer)


def moving():  # 每 2 秒换一个角的账号水印
    spots = [((.03, .05), "la"), ((.97, .05), "ra"), ((.97, .95), "rd"), ((.03, .95), "ld")]

    def layer(w, h, t):
        (x, y), anchor = spots[int(t // 2) % 4]

        def paint(d, _):
            d.text((x * w, y * h), "@daily_kitchen", font=font(.04 * min(w, h), True), fill=(255, 255, 255, 220), anchor=anchor)
        return anchor, paint
    return overlay_fn(layer)


def sub_box():  # 黑底条 + 白字
    def layer(w, h, t):
        def paint(d, _):
            s = min(w, h); f = font(.045 * s); txt = "Then add a little salt and mix well"
            b = d.textbbox((w / 2, .92 * h), txt, font=f, anchor="mm"); p = int(.012 * s)
            d.rectangle([b[0] - p, b[1] - p, b[2] + p, b[3] + p], fill=(0, 0, 0, 170))
            d.text((w / 2, .92 * h), txt, font=f, fill=(255, 255, 255, 255), anchor="mm")
        return "k", paint
    return overlay_fn(layer)


W = (255, 255, 255)
VARIANTS = {
    "watermark": {
        "wm_small_url": text_at("www.foodstock.net", (.97, .96), .028, (*W, 110), "rd"),
        "wm_graphic_logo": logo_graphic(),
        "wm_tiled": tiled(),
        "wm_handle": text_at("@kitchen_day", (.03, .05), .04, (*W, 210), "la", bold=True),
        "wm_chinese": text_at("美食日记", (.97, .05), .05, (*W, 160), "ra", bold=True),
        "wm_moving": moving(),
    },
    "subtitle": {
        "sub_chinese": text_at("接下来把洋葱切成小丁", (.5, .92), .05, (*W, 255), "mm", .003),
        "sub_yellow": text_at("Now we cut it into thin slices", (.5, .9), .05, (255, 220, 40, 255), "mm", .003, True),
        "sub_black_bar": sub_box(),
        "sub_top": text_at("今天做一道家常菜", (.5, .1), .06, (*W, 255), "mm", .003, True),
        "sub_left": text_at("Add two eggs and stir", (.04, .93), .045, (*W, 255), "lm", .003),
        "sub_short": text_at("好吃", (.5, .9), .07, (*W, 255), "mm", .004, True),
    },
}


# ---- B 组：全新样式 ----

def painted(paint_for):  # 静止图层
    def layer(w, h, t):
        return "k", lambda d, im: paint_for(d, im, w, h, min(w, h))
    return overlay_fn(layer)


def rotated(d, im, w, h, s):
    tile = Image.new("RGBA", (int(.5 * s), int(.5 * s)), (0, 0, 0, 0))
    ImageDraw.Draw(tile).text((.25 * s, .25 * s), "VIDEOLAB", font=font(.06 * s, True), fill=(255, 255, 255, 170), anchor="mm")
    im.alpha_composite(tile.rotate(20), (w - int(.5 * s), 0))


def outline_logo(d, im, w, h, s):
    x, y, r = w - int(.17 * s), h - int(.17 * s), int(.12 * s)
    d.rectangle([x, y, x + r, y + r], outline=(255, 255, 255, 150), width=max(2, s // 160))
    d.line([x, y + r, x + r, y], fill=(255, 255, 255, 150), width=max(2, s // 160))


def star(d, im, w, h, s):
    cx, cy = w - .1 * s, .1 * s
    pts = [(cx + (.06 if i % 2 == 0 else .025) * s * math.sin(i * math.pi / 5),
            cy - (.06 if i % 2 == 0 else .025) * s * math.cos(i * math.pi / 5)) for i in range(10)]
    d.polygon(pts, fill=(255, 255, 255, 200))


def logo_handle(d, im, w, h, s):
    d.ellipse([.04 * s, h - .12 * s, .11 * s, h - .05 * s], fill=(255, 80, 80, 210))
    d.text((.125 * s, h - .085 * s), "@meishi", font=font(.04 * s, True), fill=(255, 255, 255, 220), anchor="lm")


def bilingual(d, im, w, h, s):
    kw = dict(fill=(255, 255, 255, 255), anchor="mm", stroke_width=2, stroke_fill=(0, 0, 0, 255))
    d.text((w / 2, .88 * h), "把面糊慢慢倒进锅里", font=font(.045 * s), **kw)
    d.text((w / 2, .95 * h), "Slowly pour the batter into the pan", font=font(.03 * s), **kw)


def vertical(d, im, w, h, s):
    for i, ch in enumerate("小火慢煮十分钟"):
        d.text((w - .1 * s, .2 * h + i * .065 * s), ch, font=font(.055 * s), fill=(255, 255, 255, 255), anchor="mm",
               stroke_width=2, stroke_fill=(0, 0, 0, 255))


def karaoke(d, im, w, h, s):
    f = font(.05 * s, True)
    n = d.textlength("搅拌均匀", font=f)
    kw = dict(font=f, anchor="lm", stroke_width=2, stroke_fill=(0, 0, 0, 255))
    d.text((w / 2 - n, .9 * h), "搅拌均匀", fill=(255, 200, 0, 255), **kw)
    d.text((w / 2, .9 * h), "再加盐", fill=(255, 255, 255, 255), **kw)


def fade():  # 只在 2–5 秒出现（8 秒里的 3 秒）
    on = text_at("最后撒上葱花", (.5, .91), .05, (*W, 255), "mm", .003)
    return lambda img, t: on(img, t) if 2 <= t < 5 else img


def label(txt, bg, fg, moving_label):  # 场景文字：贴在物体上的标签，不是叠加物，不该被判
    def fn(img, t):
        h, w = img.shape[:2]
        s, m = min(w, h), moving_label
        tile = Image.new("RGBA", (int(.34 * s), int(.14 * s)), (0, 0, 0, 0))
        d = ImageDraw.Draw(tile)
        d.rounded_rectangle([0, 0, tile.width - 1, tile.height - 1], 8, fill=(*bg, 255))
        d.text((tile.width / 2, tile.height / 2), txt, font=font(.065 * s, True), fill=(*fg, 255), anchor="mm")
        tile = tile.rotate(8 + (10 * math.sin(t * 1.3) if m else 0), expand=True, resample=Image.BICUBIC)
        x = int(w * (.55 + (.18 * math.sin(t * .9) if m else 0)))
        y = int(h * (.4 + (.12 * math.sin(t * 1.4) if m else 0)))
        out = Image.fromarray(img).convert("RGBA")
        out.alpha_composite(tile, (max(0, min(x, w - tile.width)), max(0, min(y, h - tile.height))))
        return np.asarray(out.convert("RGB"))

    return fn


VARIANTS_B = {
    "watermark": {"wm_rotated": painted(rotated), "wm_outline_logo": painted(outline_logo),
                  "wm_center_big": text_at("PREVIEW", (.5, .5), .16, (*W, 70), "mm", bold=True),
                  "wm_logo_handle": painted(logo_handle),
                  "wm_timestamp": text_at("2024-05-01 12:30:08", (.03, .05), .035, (*W, 230), "la"),
                  "wm_star": painted(star)},
    "subtitle": {"sub_bilingual": painted(bilingual),
                 "sub_small": text_at("先把水烧开", (.5, .94), .028, (*W, 255), "mm", .002),
                 "sub_vertical": painted(vertical),
                 "sub_grey": text_at("Mix until smooth", (.5, .9), .045, (200, 200, 200, 160), "mm"),
                 "sub_karaoke": painted(karaoke), "sub_fade": fade()},
    "scene": {"scene_moving_en": label("ORGANIC", (245, 245, 235), (30, 90, 40), True),
              "scene_moving_cn": label("橄榄油", (40, 80, 40), (250, 240, 200), True),
              "scene_static": label("COFFEE", (70, 45, 30), (245, 230, 210), False)},
}


def main() -> None:
    global OUT
    sys.stdout.reconfigure(encoding="utf-8")
    set_b = "--set" in sys.argv and sys.argv[sys.argv.index("--set") + 1] == "b"
    OUT = ROOT / "data" / ("compare_b" if set_b else "compare")
    OUT.mkdir(parents=True, exist_ok=True)
    bases = sorted([p for p in (ROOT / "data/demo/raw").glob("*.mp4") if "__trap_" not in p.stem]
                   + list((ROOT / "data/demo/originals").glob("*.mp4")), key=lambda p: p.name)
    truth, rng = [], random.Random(20261125 if set_b else 20261124)
    for p in [] if set_b else bases:
        dst = OUT / f"clean__{p.name.split('-')[0].split('_')[0]}.mp4"
        transform_video(p, dst, None, start=0.0, end=SECONDS, short_side=720)
        truth.append({"file": dst.name, "kind": "clean", "variant": "clean", "base": p.name})
    for kind, variants in (VARIANTS_B if set_b else VARIANTS).items():
        for name, fn in variants.items():
            for p in rng.sample(bases, 2):
                dst = OUT / f"{name}__{p.name.split('-')[0].split('_')[0]}.mp4"
                transform_video(p, dst, fn, start=0.0, end=SECONDS, short_side=720)
                truth.append({"file": dst.name, "kind": kind, "variant": name, "base": p.name})
    (OUT / "truth.json").write_text(json.dumps(truth, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"共 {len(truth)} 段：", {k: sum(t['kind'] == k for t in truth) for k in ("clean", "watermark", "subtitle", "scene")})


if __name__ == "__main__":
    main()
