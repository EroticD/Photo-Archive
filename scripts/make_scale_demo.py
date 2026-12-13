#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Photo Archive contributors
"""Generate a synthetic catalogue to demonstrate the site at scale.

The pictures themselves are reused from the demo album, so the archive can grow
to tens of thousands of entries without shipping tens of thousands of files.
Only library.json (and a small index.html) is written.

    python3 scripts/make_scale_demo.py --count 100000 --out /tmp/scale

The entries are spread over all albums in the current library.json, so album
filtering, per-album counts and the tag rail still behave like the real site.
"""

from __future__ import annotations

import argparse
import json
import random
import shutil
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BANNER = "/* SPDX-License-Identifier: GPL-3.0-or-later */\n"

WORDS = [
    "ridge", "shore", "field", "morning", "winter", "summer", "harbour", "fjord",
    "cliff", "valley", "forest", "lake", "storm", "calm", "evening", "dawn",
]
PLACES = ["North ridge", "Lake shore", "Valley floor", "Coastline", "Hill top", "Frozen lake"]

# Når demoarkivet har få album, lages flere syntetiske, slik at albumfilteret og
# tellerne blir testet med en fordeling over flere album.
SYNTHETIC_ALBUMS = [
    ("Coast", "coast", "Where the land meets the water."),
    ("Forest", "forest", "Trees, moss and morning light."),
    ("Mountains", "mountains", "Ridges, snow and long views."),
    ("Winter", "winter", "Frost, blue hours and northern light."),
    ("City", "city", "Streets, harbours and rooftops."),
]


def load_library() -> dict:
    path = ROOT / "library.json"
    if not path.exists():
        raise SystemExit("library.json is missing — run scripts/build.py first.")
    return json.loads(path.read_text(encoding="utf-8"))


def album_plan(library: dict, wanted: int) -> list[dict]:
    """Bruker albumene som finnes, og legger til syntetiske hvis det er for få."""
    albums = [dict(a) for a in library["albums"]]
    template = albums[0] if albums else {}
    index = len(albums)
    for title, slug, description in SYNTHETIC_ALBUMS:
        if len(albums) >= max(3, wanted):
            break
        index += 1
        albums.append(
            {
                "slug": slug,
                "title": title,
                "description": description,
                "credit": template.get("credit", ""),
                "license": template.get("license", ""),
                "licenseUrl": template.get("licenseUrl", ""),
                "sourceUrl": "",
                "order": index,
                "cover": template.get("cover", {}),
                "photos": [],
            }
        )
    return albums


def build(count: int, media_prefix: str, seed: int, albums_wanted: int) -> dict:
    library = load_library()
    albums = album_plan(library, albums_wanted)
    pool = [p for album in albums for p in album.get("photos", [])]
    if not pool:
        raise SystemExit("The demo album is empty — add a few photos first.")

    rng = random.Random(seed)
    base = datetime(2004, 1, 1)
    span = (datetime(2026, 12, 1) - base).days
    titles = [f"{a.title()} {b}" for a in WORDS for b in WORDS][:180]

    share = max(1, count // len(albums))
    out_albums = []
    total = 0

    for album in albums:
        photos = []
        for i in range(share):
            source = pool[(total + i) % len(pool)]
            day = base + timedelta(days=rng.randrange(span))
            stamp = day.replace(hour=rng.randrange(24), minute=rng.randrange(60)).isoformat(timespec="seconds")
            entry = {
                "id": f"{album['slug']}/synthetic-{i}",
                "name": f"synthetic-{i}.jpg",
                "album": album["slug"],
                "w": source["w"],
                "h": source["h"],
                "aspect": source["aspect"],
                "color": source["color"],
                "srcs": [{**s, "url": f"{media_prefix}/{s['url'].split('/')[-1]}"} for s in source["srcs"]],
                "date": stamp,
                "added": stamp,
            }
            for key in ("camera", "lens", "aperture", "exposure", "iso", "focal"):
                if key in source:
                    entry[key] = source[key]
            if i % 3 != 2:
                entry["title"] = rng.choice(titles)
            if i % 4 != 3:
                entry["place"] = rng.choice(PLACES)
            if i % 5 != 4:
                entry["tags"] = rng.sample(WORDS, rng.choice([1, 2, 2, 3]))
            photos.append(entry)
        album_out = dict(album)
        album_out["photos"] = photos
        album_out["count"] = len(photos)
        cover = album.get("cover") or {}
        if cover.get("srcs"):
            album_out["cover"] = {
                "src": f"{media_prefix}/{cover['src'].split('/')[-1]}",
                "srcs": [{**s, "url": f"{media_prefix}/{s['url'].split('/')[-1]}"} for s in cover["srcs"]],
                "color": cover.get("color", "#1a1816"),
                "aspect": cover.get("aspect", 1.5),
            }
        out_albums.append(album_out)
        total += len(photos)

    return {
        "generated": datetime.now().isoformat(timespec="seconds"),
        "site": library["site"],
        "total": total,
        "pages": library["pages"],
        "albums": out_albums,
    }


def write_page(out: Path) -> None:
    """Kopierer forsiden og peker asset-stiene ett nivå opp."""
    source = ROOT / "index.html"
    if not source.exists():
        raise SystemExit("index.html is missing — run scripts/build.py first.")
    html = source.read_text(encoding="utf-8")
    html = html.replace('href="assets/', 'href="../assets/').replace('src="assets/', 'src="../assets/')
    html = html.replace("<title>", "<title>Scale demo — ").replace(
        "</title>", "</title>", 1
    )
    banner = (
        '<!-- Synthetic catalogue for scale testing: every entry points at one of '
        'the demo pictures. Generated by scripts/make_scale_demo.py. -->\n'
    )
    html = html.replace("<!doctype html>\n", "<!doctype html>\n" + banner, 1)
    (out / "index.html").write_text(html, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate a synthetic catalogue for scale testing")
    parser.add_argument("--count", type=int, default=100_000, help="number of photos (default 100000)")
    parser.add_argument("--out", default="scale", help="output directory (default ./scale)")
    parser.add_argument("--media-prefix", default="../media/demo", help="URL prefix for the reused pictures")
    parser.add_argument("--seed", type=int, default=7, help="random seed")
    parser.add_argument("--albums", type=int, default=5, help="minimum number of albums to spread the photos over")
    args = parser.parse_args()

    out = Path(args.out)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)

    library = build(args.count, args.media_prefix, args.seed, args.albums)
    payload = json.dumps(library, ensure_ascii=False, separators=(",", ":"))
    (out / "library.json").write_text(payload, encoding="utf-8")
    write_page(out)

    size = len(payload.encode()) / 1e6
    print(f"{library['total']:,} photos over {len(library['albums'])} albums → {out}/library.json ({size:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
