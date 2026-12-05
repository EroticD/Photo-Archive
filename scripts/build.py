# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Photo Archive contributors

#!/usr/bin/env python3
"""Builds library.json and web-ready derivatives for Photo Archive.

Run:  python3 scripts/build.py            (incremental)
      python3 scripts/build.py --clean    (deletes media/ and rebuilds everything)

Sources:  photos/<album>/<file>
Out:      media/<album>/<name>-<width>.webp
          library.json
"""

from __future__ import annotations

import argparse
import atexit
import hashlib
import json
import os
from concurrent.futures import ProcessPoolExecutor, as_completed
import re
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

try:
    from PIL import Image, ExifTags, ImageOps
except ModuleNotFoundError:
    print(
        "Pillow is missing. Run 'bash scripts/setup.sh' once, then use\n"
        "'.venv/bin/python scripts/build.py'."
    )
    raise SystemExit(1)

sys.path.insert(0, str(Path(__file__).resolve().parent))
import assets as assets_mod  # noqa: E402  (same directory as this script)

ROOT = Path(__file__).resolve().parent.parent
PHOTOS = ROOT / "photos"
MEDIA = ROOT / "media"
LIBRARY = ROOT / "library.json"
LIBRARY_JS = ROOT / "assets" / "data" / "library.js"
PAGES = ROOT / "pages"
SITE_FILE = ROOT / "site.json"
STATE_FILE = ROOT / ".build-state.json"
CACHE_FILE = ROOT / ".cache" / "index.json"
# Bump when the metadata logic changes (e.g. new EXIF fields), so old cache entries
# are not reused with outdated values.
CACHE_VERSION = 2
LOCK_FILE = ROOT / ".build.lock"

WIDTHS = (480, 960, 1600, 2400)
QUALITY = 82
EXTS = {".jpg", ".jpeg", ".png", ".webp", ".avif", ".tif", ".tiff", ".bmp"}
SKIP_DIRS = {"@eaDir", "__macosx"}

EXIF_IFD = {v: k for k, v in ExifTags.TAGS.items()}


def slugify(text: str) -> str:
    # Norwegian characters transliterate to ASCII (functional, not text).
    text = text.lower().strip()
    text = re.sub(r"[\u00e6\u00e5]", "a", text)
    text = re.sub(r"\u00f8", "o", text)
    text = re.sub(r"[^a-z0-9]+", "-", text)
    return text.strip("-") or "album"


def prettify(name: str) -> str:
    name = re.sub(r"[-_]+", " ", name).strip()
    if name.islower() or name.isupper():
        name = name.capitalize()
    return name


def md_to_html(text: str) -> str:
    """Tiny Markdown conversion: headings, paragraphs, lists, quote, code,
    bold/italic, inline code, links and images. Images with a relative path are
    loaded from pages/."""
    import html as htmllib

    def safe_url(url: str) -> str:
        """Scheme allowlist: no javascript: links, but relative paths are allowed."""
        url = url.strip()
        if re.match(r"^(https?:|mailto:|tel:|data:image/)", url, re.I):
            return url
        if re.match(r"^[a-z][a-z0-9+.-]*:", url, re.I):
            return "#"
        return url

    def attr(value: str) -> str:
        # The group is already HTML-escaped for &, < and >, but not for quotes.
        return htmllib.escape(htmllib.unescape(value), quote=True)

    def inline(s: str) -> str:
        s = htmllib.escape(s, quote=False)
        s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
        s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
        s = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", s)

        def image(m):
            alt, src = m.group(1), safe_url(m.group(2))
            if not re.match(r"^(https?:|data:|/|\.)", src):
                src = "pages/" + src.lstrip("./")
            return f'<img src="{attr(src)}" alt="{attr(alt)}" loading="lazy">'

        def link(m):
            label, href = m.group(1), safe_url(m.group(2))
            return f'<a href="{attr(href)}">{label}</a>'

        # one nested level of parentheses, so URLs like "Foo_(bar)" are not cut off
        url = r"((?:[^()\s]|\([^()\s]*\))+)"
        s = re.sub(r"!\[([^\]]*)\]\(" + url + r"\)", image, s)
        s = re.sub(r"\[([^\]]+)\]\(" + url + r"\)", link, s)
        return s

    lines = text.replace("\r\n", "\n").split("\n")
    out: list[str] = []
    para: list[str] = []
    list_items: list[str] = []
    list_tag = ""
    quote: list[str] = []
    code: list[str] = []
    in_code = False

    def flush_para():
        nonlocal para
        if para:
            out.append("<p>" + inline(" ".join(para)).strip() + "</p>")
            para = []

    def flush_list():
        nonlocal list_items, list_tag
        if list_items:
            out.append(f"<{list_tag}>" + "".join(f"<li>{inline(i)}</li>" for i in list_items) + f"</{list_tag}>")
            list_items = []
            list_tag = ""

    def flush_quote():
        nonlocal quote
        if quote:
            out.append("<blockquote>" + "".join(f"<p>{inline(q)}</p>" for q in quote) + "</blockquote>")
            quote = []

    for line in lines:
        raw = line.rstrip()
        if raw.startswith("```"):
            if in_code:
                out.append("<pre><code>" + htmllib.escape("\n".join(code)) + "</code></pre>")
                code = []
                in_code = False
            else:
                flush_para(); flush_list(); flush_quote()
                in_code = True
            continue
        if in_code:
            code.append(line)
            continue

        if not raw.strip():
            flush_para(); flush_list(); flush_quote()
            continue

        heading = re.match(r"^(#{1,4})\s+(.*)$", raw)
        if heading:
            flush_para(); flush_list(); flush_quote()
            level = len(heading.group(1))
            out.append(f"<h{level}>{inline(heading.group(2))}</h{level}>")
            continue

        if re.match(r"^(-{3,}|\*{3,})$", raw.strip()):
            flush_para(); flush_list(); flush_quote()
            out.append("<hr>")
            continue

        if raw.startswith(">"):
            flush_para(); flush_list()
            quote.append(raw.lstrip("> ").strip())
            continue

        bullet = re.match(r"^\s*[-*]\s+(.*)$", raw)
        ordered = re.match(r"^\s*\d+[.)]\s+(.*)$", raw)
        if bullet or ordered:
            flush_para(); flush_quote()
            tag = "ul" if bullet else "ol"
            if list_tag and list_tag != tag:
                flush_list()
            list_tag = tag
            list_items.append((bullet or ordered).group(1))
            continue

        flush_list(); flush_quote()
        para.append(raw.strip())

    if in_code and code:
        out.append("<pre><code>" + htmllib.escape("\n".join(code)) + "</code></pre>")
    flush_para(); flush_list(); flush_quote()
    return "\n".join(out)


def read_page(path: Path) -> dict:
    """Reads a Markdown page with optional frontmatter (title, order, nav)."""
    text = path.read_text(encoding="utf-8")
    meta: dict = {}
    body = text
    if text.startswith("---\n"):
        parts = text.split("---", 2)
        block = parts[1] if len(parts) >= 3 else ""
        pairs = [ln for ln in block.strip().splitlines() if ln.strip()]
        # Only real frontmatter if every line is "key: value".
        if len(parts) >= 3 and pairs and all(re.match(r"^[A-Za-z][\w-]*:\s*\S", ln) for ln in pairs):
            for line in pairs:
                key, value = line.split(":", 1)
                meta[key.strip()] = value.strip()
            body = parts[2]

    first_heading = re.search(r"^#\s+(.+)$", body, re.M)
    title = meta.get("title") or (first_heading.group(1).strip() if first_heading else path.stem.capitalize())
    if meta.get("order"):
        body = re.sub(r"^#\s+.+\n?", "", body, count=1, flags=re.M)  # the title is already shown in the masthead

    return {
        "slug": path.stem,
        "title": title,
        "order": int(meta.get("order", 50)) if str(meta.get("order", "")).isdigit() else 50,
        "nav": str(meta.get("nav", "true")).lower() not in ("false", "no", "0"),
        "html": md_to_html(body).strip(),
    }


def fingerprint() -> str:
    """Fingerprint of all sources: name, size and mtime. Changes only when
    there are actually new or changed files, so the hourly job can sleep otherwise."""
    digest = hashlib.sha256()
    files = []
    for folder in sorted(p for p in PHOTOS.iterdir() if p.is_dir()):
        if folder.name.startswith(".") or folder.name.lower() in SKIP_DIRS:
            continue
        for f in sorted(folder.iterdir()):
            if f.suffix.lower() in EXTS or f.name == "album.json":
                files.append(f)
    if SITE_FILE.exists():
        files.append(SITE_FILE)
    if PAGES.exists():
        files.extend(sorted(f for f in PAGES.iterdir() if f.suffix.lower() in (".md", ".markdown")))
    # Templates and CSS/JS sources: if they change, the site must be rebuilt.
    for rel in assets_mod.HASHED + list(assets_mod.TEMPLATES):
        candidate = ROOT / rel
        if candidate.exists():
            files.append(candidate)
    for f in files:
        st = f.stat()
        digest.update(f"{f.relative_to(ROOT).as_posix()}|{st.st_size}|{st.st_mtime_ns}\n".encode())
    return digest.hexdigest()


def write_atomic(path: Path, text: str) -> None:
    """Write to temp and move into place, so an interrupted run does not leave a half file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except json.JSONDecodeError as exc:
        print(f"  ! could not read {path.relative_to(ROOT)}: {exc}")
        return default


def exif_dict(img: Image.Image) -> dict:
    raw = img.getexif()
    data: dict = {}
    if not raw:
        return data
    for tag, value in raw.items():
        name = ExifTags.TAGS.get(tag, str(tag))
        data[name] = value
    try:
        for tag, value in raw.get_ifd(ExifTags.IFD.Exif).items():
            data[ExifTags.TAGS.get(tag, str(tag))] = value
    except Exception:
        pass
    return data


def _rational(value) -> float | None:
    try:
        if isinstance(value, tuple) and len(value) == 2:
            return value[0] / value[1] if value[1] else None
        return float(value)
    except Exception:
        return None


def camera_meta(exif: dict) -> dict:
    meta: dict = {}

    make = str(exif.get("Make", "")).strip()
    model = str(exif.get("Model", "")).strip()
    if model:
        if make and model.lower().startswith(make.lower().split()[0]):
            model = model[len(make.split()[0]):].strip() or model
        meta["camera"] = " ".join(x for x in (make.split()[0] if make else "", model) if x)
    elif make:
        meta["camera"] = make

    lens = exif.get("LensModel") or exif.get("Lens")
    if isinstance(lens, bytes):
        lens = lens.decode("utf-8", "ignore")
    if lens and str(lens).strip():
        meta["lens"] = str(lens).strip().strip("\x00")

    fnum = _rational(exif.get("FNumber"))
    if fnum:
        meta["aperture"] = f"f/{fnum:g}"

    exp = _rational(exif.get("ExposureTime"))
    if exp:
        meta["exposure"] = f"1/{round(1 / exp)} s" if exp < 1 else f"{exp:g} s"

    iso = exif.get("ISOSpeedRatings") or exif.get("PhotographicSensitivity")
    if isinstance(iso, (list, tuple)):
        iso = iso[0] if iso else None
    if iso:
        # The value is shown after the "ISO" label in the image viewer — do not repeat the prefix.
        meta["iso"] = str(iso)

    focal = _rational(exif.get("FocalLength"))
    if focal:
        meta["focal"] = f"{round(focal)} mm"

    date = exif.get("DateTimeOriginal") or exif.get("DateTimeDigitized") or exif.get("DateTime")
    if date:
        try:
            meta["date"] = datetime.strptime(str(date).strip(), "%Y:%m:%d %H:%M:%S").isoformat()
        except ValueError:
            pass
    return meta


def dominant_color(img: Image.Image) -> str:
    small = img.convert("RGB").resize((8, 8), Image.Resampling.BILINEAR)
    raw = small.tobytes()  # RGB, three bytes per pixel
    count = len(raw) // 3
    r = sum(raw[0::3]) // count
    g = sum(raw[1::3]) // count
    b = sum(raw[2::3]) // count
    return f"#{r:02x}{g:02x}{b:02x}"


def derivative_stem(name: str, used: set) -> str:
    """Unique filename for the webp copies. Two files named "a.jpg" and "a.png"
    must not overwrite the same derivative."""
    stem = Path(name).stem
    if stem in used:
        stem = f"{stem}-{Path(name).suffix.lstrip('.').lower()}"
    used.add(stem)
    return stem


def process_image(task: tuple) -> dict:
    """Reads one image, creates webp copies and returns technical data.

    Runs in a separate process, so everything returned must be JSON-serialisable.
    """
    src_str, album, stem = task
    src = Path(src_str)
    out_dir = MEDIA / album
    out_dir.mkdir(parents=True, exist_ok=True)

    with Image.open(src) as raw:
        exif = exif_dict(raw)
        img = ImageOps.exif_transpose(raw)
        width, height = img.size
        color = dominant_color(img)

        srcs = []
        for w in WIDTHS:
            if width < w * 0.8:
                continue
            target = out_dir / f"{stem}-{w}.webp"
            h = round(height * (w / width))
            img.resize((w, h), Image.Resampling.LANCZOS).save(target, "WEBP", quality=QUALITY, method=6)
            srcs.append({"w": w, "url": target.relative_to(ROOT).as_posix()})
        if not srcs:
            srcs.append({"w": width, "url": src.relative_to(ROOT).as_posix()})

    return {
        "v": CACHE_VERSION,
        "stem": stem,
        "w": width,
        "h": height,
        "color": color,
        "srcs": srcs,
        "info": camera_meta(exif),
        "added": datetime.fromtimestamp(src.stat().st_mtime).isoformat(timespec="seconds"),
        "mtime": src.stat().st_mtime,
        "size": src.stat().st_size,
    }


def load_cache() -> dict:
    try:
        return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_cache(cache: dict) -> None:
    write_atomic(CACHE_FILE, json.dumps(cache, ensure_ascii=False))


def cache_is_intact() -> bool:
    """Cheap check: if a webp file (or the whole media/) is missing, we must build."""
    cache = load_cache()
    if not cache:
        return LIBRARY.exists()
    for entry in cache.values():
        for s in entry.get("srcs", []):
            if not (ROOT / s["url"]).exists():
                return False
    return True


def acquire_lock() -> bool:
    """One build at a time. An old lock (over 6 hours) is considered stale."""
    try:
        if LOCK_FILE.exists() and time.time() - LOCK_FILE.stat().st_mtime > 6 * 3600:
            LOCK_FILE.unlink()
        fd = os.open(LOCK_FILE, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        return True
    except FileExistsError:
        return False


def release_lock() -> None:
    try:
        LOCK_FILE.unlink()
    except FileNotFoundError:
        pass


QUIET = False


def main() -> int:
    global QUIET

    parser = argparse.ArgumentParser(description="Build Photo Archive")
    parser.add_argument("--clean", action="store_true", help="delete media/ and regenerate everything")
    parser.add_argument(
        "--if-new",
        action="store_true",
        help="do nothing (and write nothing) if no images or metadata have changed",
    )
    parser.add_argument("--jobs", type=int, default=0, help="number of parallel processes (default: up to 8)")
    args = parser.parse_args()

    QUIET = args.if_new
    if not PHOTOS.exists():
        print(f"Missing {PHOTOS} — create the folder and put the images there.")
        return 1

    fp = fingerprint()
    if args.if_new and not args.clean:
        previous = read_json(STATE_FILE, {}).get("fingerprint")
        if previous == fp and LIBRARY.exists() and LIBRARY_JS.exists() and cache_is_intact():
            return 0

    if not acquire_lock():
        if not QUIET:
            print("A build is already running — skipping this time.")
        return 0
    atexit.register(release_lock)

    if args.clean and MEDIA.exists():
        shutil.rmtree(MEDIA)
        print("Deleted media/")

    site = read_json(SITE_FILE, {})
    started = time.time()

    if not PHOTOS.exists():
        print(f"Missing {PHOTOS}")
        return 1

    albums: list[dict] = []
    total = 0
    cache = load_cache()
    tech: dict = {}
    jobs = []
    reused = 0

    folders = [
        f
        for f in sorted(PHOTOS.iterdir())
        if f.is_dir() and not f.name.startswith(".") and f.name.lower() not in SKIP_DIRS
    ]

    # 1) Reuse the cache when the file is unchanged and all webp copies exist.
    for folder in folders:
        slug = slugify(folder.name)
        used_stems: set = set()
        for src in sorted(p for p in folder.iterdir() if p.is_file()):
            if src.suffix.lower() not in EXTS:
                continue
            key = f"{slug}/{src.name}"
            stem = derivative_stem(src.name, used_stems)
            st = src.stat()
            hit = cache.get(key)
            if (
                hit
                and hit.get("v") == CACHE_VERSION
                and hit.get("mtime") == st.st_mtime
                and hit.get("size") == st.st_size
                and all((ROOT / s["url"]).exists() for s in hit.get("srcs", []))
            ):
                tech[key] = hit
                reused += 1
            else:
                jobs.append((str(src), slug, stem, key))

    # 2) Process new and changed images in parallel.
    workers = args.jobs or min(6, os.cpu_count() or 4)
    if jobs:
        if not QUIET:
            print(f"  {len(jobs)} images to process ({reused} reused), {workers} processes")
        with ProcessPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(process_image, (src, slug, stem)): key for src, slug, stem, key in jobs}
            finished = 0
            for fut in as_completed(futures):
                key = futures[fut]
                finished += 1
                try:
                    tech[key] = fut.result()
                except Exception as exc:
                    print(f"  ! skipped {key}: {exc}")
                if not QUIET and (finished % 25 == 0 or finished == len(jobs)):
                    print(f"    {finished}/{len(jobs)} done")

    # 3) Assemble the albums with metadata from album.json.
    for folder in folders:
        slug = slugify(folder.name)
        meta = read_json(folder / "album.json", {})
        photo_meta = meta.get("photos", {}) or {}
        album_title = meta.get("title") or prettify(folder.name)
        entries = []

        for src in sorted(p for p in folder.iterdir() if p.is_file()):
            if src.suffix.lower() not in EXTS:
                continue
            data = tech.get(f"{slug}/{src.name}")
            if not data:
                continue
            info = data.get("info", {})
            per_photo = photo_meta.get(src.name, {}) or {}
            # Hidden images stay on disk and in album.json but are not shown in
            # the archive. They can be brought back from the admin without re-uploading.
            if per_photo.get("hidden"):
                continue

            title = per_photo.get("title") or ""
            date = per_photo.get("date") or info.get("date")
            if not date:
                date = datetime.fromtimestamp(src.stat().st_mtime).isoformat(timespec="seconds")

            tags = per_photo.get("tags") or []
            if isinstance(tags, str):
                tags = [t.strip() for t in tags.split(",") if t.strip()]
            place = per_photo.get("place", "")
            description = per_photo.get("description", "")
            license_name = per_photo.get("license") or meta.get("license", "")
            license_url = per_photo.get("licenseUrl") or meta.get("licenseUrl", "")
            source_url = per_photo.get("sourceUrl") or meta.get("sourceUrl", "")

            # Fields that are the same for the whole album live on the album, not per image.
            # The client (assets/js/app.js) fills in the defaults again on load.
            album_defaults = {
                "credit": meta.get("photographer", ""),
                "license": license_name,
                "licenseUrl": license_url,
                "sourceUrl": source_url,
            }
            entry = {
                "id": f"{slug}/{data.get('stem') or Path(src.name).stem}",
                "name": src.name,
                "album": slug,
                "w": data["w"],
                "h": data["h"],
                "aspect": round(data["w"] / data["h"], 4),
                "color": data["color"],
                "srcs": data["srcs"],
                "date": date,
                "added": data["added"],
                **{k: v for k, v in info.items() if k != "date"},
            }
            for key, value in (
                ("title", title),
                ("description", description),
                ("place", place),
                ("tags", tags),
            ):
                if value:
                    entry[key] = value
            for key, value in album_defaults.items():
                own = {
                    "credit": per_photo.get("credit"),
                    "license": per_photo.get("license"),
                    "licenseUrl": per_photo.get("licenseUrl"),
                    "sourceUrl": per_photo.get("sourceUrl"),
                }[key]
                if own and own != value:
                    entry[key] = own

            entries.append(entry)

        if not entries:
            continue

        entries.sort(key=lambda p: (p["added"], p["date"]), reverse=True)
        cover = meta.get("cover")
        cover_photo = next((p for p in entries if p["name"] == cover), entries[0])
        albums.append(
            {
                "slug": slug,
                "title": album_title,
                "description": meta.get("description", ""),
                "credit": meta.get("photographer", ""),
                "license": meta.get("license", ""),
                "licenseUrl": meta.get("licenseUrl", ""),
                "sourceUrl": meta.get("sourceUrl", ""),
                "order": meta.get("order", 99),
                "count": len(entries),
                "cover": {
                    "src": cover_photo["srcs"][-1]["url"],
                    "srcs": cover_photo["srcs"],
                    "color": cover_photo["color"],
                    "aspect": cover_photo["aspect"],
                },
                "photos": entries,
            }
        )
        total += len(entries)

    def order_key(album: dict) -> tuple:
        try:
            return (int(album["order"]), album["title"])
        except (TypeError, ValueError):
            return (99, album["title"])

    albums.sort(key=order_key)

    logo = site.get("logo", "")
    if logo and not (ROOT / logo).exists():
        print(f"  ! logo missing: {logo} (skipped)")
        logo = ""

    pages = []
    if PAGES.exists():
        for path in sorted(PAGES.iterdir()):
            if path.suffix.lower() not in (".md", ".markdown"):
                continue
            try:
                pages.append(read_page(path))
            except Exception as exc:
                print(f"  ! could not read {path.name}: {exc}")
        pages.sort(key=lambda p: (p["order"], p["title"]))

    library = {
        "generated": datetime.now().isoformat(timespec="seconds"),
        "site": {
            "title": site.get("title", "Photo Archive"),
            "tagline": site.get("tagline", ""),
            "logo": logo,
            "logoWithName": bool(site.get("logoWithName", False)),
            "accent": site.get("accent", ""),
            "credit": site.get("credit", ""),
        },
        "total": total,
        "pages": pages,
        "albums": albums,
    }
    payload = json.dumps(library, ensure_ascii=False, separators=(",", ":"))
    write_atomic(LIBRARY, payload)

    # Same data as a plain script, so the site also works when index.html
    # is opened directly from disk (file:// where fetch() is blocked).
    write_atomic(LIBRARY_JS, "/* Generated by scripts/build.py — do not edit. */\n" f"window.PHOTO_ARCHIVE_LIBRARY = {payload};\n")

    # Content-hashed filenames + rendered HTML templates + service worker.
    mapping, critical = assets_mod.build_dist(ROOT)
    assets_mod.render_templates(ROOT, mapping, critical)
    version = hashlib.sha256("|".join(sorted(mapping.values())).encode()).hexdigest()[:12]
    assets_mod.render_service_worker(ROOT, mapping, version)

    save_cache({k: v for k, v in tech.items()})

    write_atomic(STATE_FILE, json.dumps({"fingerprint": fp, "generated": library["generated"]}, indent=2))

    elapsed = time.time() - started
    print(f"\n{total} images in {len(albums)} album{"s" if len(albums) != 1 else ""} → library.json, assets/dist/, index.html, admin.html and sw.js ({elapsed:.1f} s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
