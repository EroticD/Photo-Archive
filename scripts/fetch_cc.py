# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Photo Archive contributors

#!/usr/bin/env python3
"""Fetches Creative Commons images from Openverse into an album.

Example:
    python3 scripts/fetch_cc.py "northern lights norway" --album northern-lights --count 3
    python3 scripts/fetch_cc.py "bryggen bergen" --album city

Each image is downloaded to photos/<album>/, and the photographer, licence and
source are written into album.json so the attribution follows the image. Run
build.py afterwards.

Only licences that require attribution or are entirely free are used:
CC0, PDM, CC BY and CC BY-SA.
"""

from __future__ import annotations

import argparse
import io
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
PHOTOS = ROOT / "photos"
API = "https://api.openverse.org/v1/images/"
LICENSES = "by,by-sa,cc0,pdm"
UA = {"User-Agent": "photo-archive/1.0 (+flat-file photo archive)"}


def get(url: str, timeout: int = 60) -> bytes:
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout).read()


def slugify(text: str) -> str:
    # Transliterate Norwegian characters so slugs stay ASCII (functional, not text).
    text = text.lower().strip().replace("\u00e6", "ae").replace("\u00f8", "o").replace("\u00e5", "a")
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-") or "bilde"


def license_label(item: dict) -> str:
    name = (item.get("license") or "").upper()
    version = item.get("license_version") or ""
    return f"CC {name} {version}".strip()


def fetch(query: str, count: int, min_width: int) -> list[dict]:
    url = API + "?" + urllib.parse.urlencode(
        {"q": query, "license": LICENSES, "page_size": min(50, count * 6), "mature": "false"}
    )
    data = json.loads(get(url))
    picked: list[dict] = []

    for item in data.get("results", []):
        if len(picked) >= count:
            break
        source = item.get("url")
        if not source:
            continue
        try:
            blob = get(source)
            probe = Image.open(io.BytesIO(blob))
            width, height = probe.size
        except Exception:
            continue
        if width < min_width or not (0.4 < width / height < 3.0):
            continue
        picked.append({"item": item, "blob": blob, "width": width, "height": height})
        time.sleep(0.4)
    return picked


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch CC images from Openverse")
    parser.add_argument("query")
    parser.add_argument("--album", required=True, help="folder name under photos/")
    parser.add_argument("--count", type=int, default=3)
    parser.add_argument("--min-width", type=int, default=1200)
    parser.add_argument("--tags", default="", help="comma-separated tags applied to every image")
    args = parser.parse_args()

    album_dir = PHOTOS / slugify(args.album)
    album_dir.mkdir(parents=True, exist_ok=True)
    meta_path = album_dir / "album.json"

    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        meta = {"title": slugify(args.album).replace("-", " ").capitalize(), "photos": {}}
    meta.setdefault("photos", {})

    results = fetch(args.query, args.count, args.min_width)
    if not results:
        print("No suitable results found. Try a different search query.")
        return 1

    extra_tags = [t.strip() for t in args.tags.split(",") if t.strip()]
    added = 0

    for res in results:
        item = res["item"]
        stem = slugify(item.get("title") or args.query)[:48]
        name = f"{stem}.jpg"
        n = 2
        while (album_dir / name).exists() or name in meta["photos"]:
            name = f"{stem}-{n}.jpg"
            n += 1
        (album_dir / name).write_bytes(res["blob"])

        tags = [t["name"] for t in (item.get("tags") or []) if t.get("name")][:5]
        tags = list(dict.fromkeys([t.lower() for t in tags] + extra_tags))

        meta["photos"][name] = {
            "title": (item.get("title") or stem).strip()[:110],
            "tags": tags,
            "credit": item.get("creator") or item.get("source") or "Unknown",
            "license": license_label(item),
            "licenseUrl": item.get("license_url") or "",
            "sourceUrl": item.get("foreign_landing_url") or "",
        }
        added += 1
        print(f"+ {name}  ({res['width']}×{res['height']})  {license_label(item)} · {meta['photos'][name]['credit']}")

    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\n{added} image{'s' if added != 1 else ''} added to {album_dir.relative_to(ROOT)}/ — run python3 scripts/build.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
