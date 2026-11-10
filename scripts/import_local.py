"""把手动下载的视频接入 ClipForge（不需要任何网站的 API）。

流程分两步：
  1. 生成清单模板：扫描目录里的视频，写出 sources.csv（file, title, note 三列）
       python scripts/import_local.py data/demo/raw --template
  2. 你在 sources.csv 里补上标题（note 可选）后，再运行一次，
     来源链接和许可证从 Pexels 的默认文件名自动推断（其他站可以手动加 source_url / license 列），
     为每个视频写出同名 .json 来源信息（入库时会读取它）
       python scripts/import_local.py data/demo/raw --max-short-side 1080
     加 --max-short-side 会先把 4K 等大文件缩到 1080p（原文件另存），CPU 处理快很多。

顺序：本脚本 → make_traps.py → clipforge ingest。陷阱素材的 .json 不会被本脚本覆盖。
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # 让脚本能 import clipforge

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
COLUMNS = ["file", "title", "note"]  # 只需要人填标题；来源链接、许可证从文件名推出来
# 可选列：source_url / author / license。填了就用填的，没填就按文件名推断
PEXELS_NAME = re.compile(r"^(\d{5,})[-_]")  # Pexels 默认文件名：<视频ID>-hd_1920_1080_25fps.mp4


def list_videos(folder: Path) -> list[Path]:
    return sorted(p for p in folder.iterdir() if p.suffix.lower() in VIDEO_EXTS)


def guess_title(name: str) -> str:
    """从文件名猜一个标题：去掉扩展名、数字编号、分辨率帧率，把连字符换成空格。"""
    stem = Path(name).stem
    stem = re.sub(r"\d{3,4}[x ]\d{3,4}|\buhd\b|\bhd\b|\bsd\b|\d+fps|\d{5,}", " ", stem.replace("_", " "),
                  flags=re.IGNORECASE)
    return re.sub(r"[\s_\-]+", " ", stem).strip()


def write_template(folder: Path, csv_path: Path) -> None:
    if csv_path.exists():
        sys.exit(f"{csv_path} 已存在，为避免覆盖你填好的内容，先手动删除或改名")
    videos = list_videos(folder)
    with open(csv_path, "w", newline="", encoding="utf-8-sig") as f:  # utf-8-sig：Excel 打开不乱码
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        for p in videos:
            w.writerow({"file": p.name, "title": guess_title(p.name), "license": ""})
    print(f"已写出 {csv_path}（{len(videos)} 个视频）。请补上 title 后再运行一次（Pexels 的来源链接和许可证会自动推断）。")


def downscale(folder: Path, max_short: int) -> None:
    """网站默认常给 4K 文件，CPU 解码 4K 比 1080p 慢好几倍。

    短边超过 max_short 的视频重新编码缩小，原文件移到 originals_hires/ 保留。
    必须在入库之前做：入库用的是内容哈希，缩放后文件内容就变了。
    """
    from clipforge.media.probe import probe
    from clipforge.media.writer import transform_video

    keep = folder.parent / "originals_hires"
    for p in list_videos(folder):
        short = probe(p)["short_side"]
        if short <= max_short:
            continue
        tmp = p.with_name(p.stem + ".tmp" + p.suffix)
        n = transform_video(p, tmp, short_side=max_short)
        keep.mkdir(exist_ok=True)
        shutil.move(str(p), keep / p.name)
        tmp.rename(p)
        print(f"缩放 {p.name}：短边 {short} → {max_short}（{n} 帧），原文件在 {keep.name}/")


def site_of(url: str) -> str:
    m = re.match(r"https?://(?:www\.)?([^/]+)", url or "")
    return m.group(1) if m else "manual"


def infer_source(name: str) -> dict:
    """从下载站的默认文件名推出来源。目前认得 Pexels；认不出来就留空。"""
    m = PEXELS_NAME.match(name)
    if m:
        return {"source_url": f"https://www.pexels.com/video/{m.group(1)}/", "license": "Pexels License"}
    return {"source_url": "", "license": ""}


def write_sidecars(folder: Path, csv_path: Path) -> None:
    if not csv_path.exists():
        sys.exit(f"找不到 {csv_path}，先运行一次 --template")
    with open(csv_path, encoding="utf-8-sig") as f:
        rows = {r["file"].strip(): r for r in csv.DictReader(f) if r.get("file", "").strip()}
    videos = {p.name: p for p in list_videos(folder)}

    # 先检查，再写：清单和目录对不上时一次性把问题列出来
    errors = [f"清单里有、目录里没有：{name}" for name in rows if name not in videos]
    if errors:
        sys.exit("\n".join(errors))
    warnings = [f"目录里有、清单里没有（只记录文件名）：{name}" for name in videos if name not in rows]
    warnings += [f"{name} 没有标题（慢动作检测 v0 依赖标题关键词）" for name, r in rows.items() if not r["title"].strip()]

    written = 0
    for name, p in videos.items():
        sidecar = p.with_suffix(".json")
        if sidecar.exists() and '"trap"' in sidecar.read_text(encoding="utf-8"):
            continue  # 陷阱素材的来源信息由 make_traps.py 写，里面有真值，不能覆盖
        written += 1
        r = {k: (v or "").strip() for k, v in rows.get(name, {}).items()}
        auto = infer_source(name)
        url = r.get("source_url") or auto["source_url"]
        meta = {
            "source": site_of(url),
            "source_url": url,
            "title": r.get("title", ""),
            "author": r.get("author", ""),
            "license": r.get("license") or auto["license"],
            "note": r.get("note", ""),
        }
        if not meta["license"]:
            warnings.append(f"{name} 认不出来源，也没有填 license 列")
        sidecar.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    for w in warnings:
        print(f"[提示] {w}")
    print(f"已为 {written} 个视频写出来源信息（.json），跳过 {len(videos) - written} 个陷阱素材")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # Windows 终端默认 GBK，中文会乱码
    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("--template", action="store_true", help="生成 sources.csv 模板")
    ap.add_argument("--max-short-side", type=int, default=None,
                    help="短边超过这个值的视频先缩小（建议 1080），原文件另存")
    args = ap.parse_args()
    folder = Path(args.folder)
    csv_path = folder / "sources.csv"
    if args.template:
        write_template(folder, csv_path)
        return
    if args.max_short_side:
        downscale(folder, args.max_short_side)
    write_sidecars(folder, csv_path)


if __name__ == "__main__":
    main()
