"""从 Pexels 下载演示/压测素材，并为每个视频写一份同名 .json 来源信息。

需要环境变量 PEXELS_API_KEY（在 https://www.pexels.com/api/ 免费申请）。
素材仅用于个人研究演示；来源链接、作者、许可证都会记录进 manifest。

示例：
  python scripts/download_pexels.py --out data/demo/raw --per-query 4
  python scripts/download_pexels.py --out data/stress --per-query 80 --queries cooking kitchen food
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

import httpx

API = "https://api.pexels.com/videos/search"

DEMO_QUERIES = [
    "chopping vegetables", "cutting onion knife", "slicing bread", "mincing meat cleaver",
    "peeling potato",            # 边界：削皮
    "stirring soup pot", "stirring coffee spoon", "whisking eggs", "stir fry wok",
    "pouring milk glass", "pouring coffee cup", "pouring sauce", "pouring honey",
    "pouring flour bowl",        # 干扰项：粉末不算液体
    "plating food", "slow motion pouring",  # 慢动作
    "two people cooking together",          # 多人操作（第三轮规则）
]


def title_from_url(url: str) -> str:
    m = re.search(r"/video/([^/]+?)-\d+/?$", url)
    return m.group(1).replace("-", " ") if m else ""


def pick_file(files: list[dict], min_short: int, prefer_short: int = 1080) -> dict | None:
    ok = [f for f in files if f.get("file_type") == "video/mp4" and f.get("width") and f.get("height")
          and min(f["width"], f["height"]) >= min_short]
    if not ok:
        return None
    return min(ok, key=lambda f: abs(min(f["width"], f["height"]) - prefer_short))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--queries", nargs="*", default=None)
    ap.add_argument("--per-query", type=int, default=3)
    ap.add_argument("--min-short-side", type=int, default=720)
    ap.add_argument("--max-duration", type=int, default=60)
    args = ap.parse_args()

    key = os.environ.get("PEXELS_API_KEY")
    if not key:
        sys.exit("请先设置环境变量 PEXELS_API_KEY")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    seen = {p.stem for p in out.glob("*.mp4")}

    with httpx.Client(headers={"Authorization": key}, timeout=60, follow_redirects=True) as client:
        for q in args.queries or DEMO_QUERIES:
            r = client.get(API, params={"query": q, "per_page": min(80, args.per_query * 3)})
            r.raise_for_status()
            got = 0
            for v in r.json().get("videos", []):
                if got >= args.per_query:
                    break
                stem = f"pexels_{v['id']}"
                if stem in seen or v.get("duration", 0) > args.max_duration:
                    continue
                f = pick_file(v.get("video_files", []), args.min_short_side)
                if f is None:
                    continue
                dst = out / f"{stem}.mp4"
                with client.stream("GET", f["link"]) as resp:
                    resp.raise_for_status()
                    with open(dst, "wb") as fh:
                        for chunk in resp.iter_bytes(1 << 20):
                            fh.write(chunk)
                meta = {"source": "pexels", "pexels_id": v["id"], "source_url": v["url"],
                        "title": title_from_url(v["url"]), "query": q,
                        "author": (v.get("user") or {}).get("name", ""),
                        "author_url": (v.get("user") or {}).get("url", ""),
                        "license": "Pexels License (personal research demo)",
                        "width": f["width"], "height": f["height"], "fps": f.get("fps")}
                dst.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
                seen.add(stem)
                got += 1
                print(f"[{q}] {dst.name} {f['width']}x{f['height']} {v.get('duration')}s")
            time.sleep(1.0)  # Pexels 免费额度：每小时 200 次请求


if __name__ == "__main__":
    main()
