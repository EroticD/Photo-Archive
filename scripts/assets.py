# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Photo Archive contributors

"""Cache and asset handling for Photo Archive.

Produces content-hashed filenames in assets/dist/, minifies CSS/JS, extracts
critical CSS for inlining in <head>, renders the HTML templates and writes
the service worker.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

# Files that get a content hash in their name and can be cached as immutable.
HASHED = [
    "assets/css/style.css",
    "assets/css/admin.css",
    "assets/js/app.js",
    "assets/js/admin.js",
    "assets/js/admin-library.js",
    "assets/brand/logo.png",
    "assets/brand/favicon.ico",
    "assets/brand/favicon-32.png",
    "assets/brand/favicon-192.png",
    "assets/brand/apple-touch-icon.png",
]

# Files that must always be revalidated.
FRESH = ["index.html", "library.json", "sw.js"]

TEMPLATES = {"index.template.html": "index.html", "admin.template.html": "admin.html"}

TOKEN = re.compile(r"\{\{asset:([^}]+)\}\}")

# Selectors that must be included in the critical CSS: everything drawn in the
# first viewport (top bar, filter row, masthead and the first rows of images).
CRITICAL_TOKENS = (
    ":root", "html", "body", "main", "header", "[hidden]", "::selection", ":focus-visible",
    ".skip", ".sr-only", ".bar", ".brand", ".search", ".page-nav", ".page-link",
    ".density", ".rail", ".chip", ".masthead", ".lede", ".facts",
    ".grid", ".rows", ".row", ".tile", ".cap", ".state",
)


# --------------------------------------------------------------------------
# Minification
# --------------------------------------------------------------------------

def _strip_css_comments(text: str) -> str:
    out = []
    i, n = 0, len(text)
    quote = ""
    while i < n:
        ch = text[i]
        if quote:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = ""
            i += 1
            continue
        if ch in "'\"":
            quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def minify_css(text: str) -> str:
    """Removes comments and redundant whitespace. Keeps strings and url()."""
    text = _strip_css_comments(text)
    out = []
    i, n = 0, len(text)
    quote = ""
    while i < n:
        ch = text[i]
        if quote:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = ""
            i += 1
            continue
        if ch in "'\"":
            quote = ch
            out.append(ch)
            i += 1
            continue
        if ch.isspace():
            # Keep a single space where it may matter (between selectors/values).
            j = i
            while j < n and text[j].isspace():
                j += 1
            prev = out[-1] if out else ""
            nxt = text[j] if j < n else ""
            if prev and nxt and prev not in "{};,>~(" and nxt not in "{};,>~)":
                out.append(" ")
            i = j
            continue
        out.append(ch)
        i += 1
    css = "".join(out)
    css = re.sub(r"\s*([{};:,>~])\s*", r"\1", css)
    return css.strip()


def minify_js(text: str) -> str:
    """Conservative minification: removes comment lines, indentation and blank lines.

    The code is not rewritten (no name mangling), only the layout. This is safe
    without a full JS parser and yields roughly 20% smaller files before compression.
    """
    out = []
    in_block = False
    for line in text.splitlines():
        stripped = line.strip()
        if in_block:
            if "*/" in stripped:
                in_block = False
                stripped = stripped.split("*/", 1)[1].strip()
                if not stripped:
                    continue
            else:
                continue
        if stripped.startswith("/*"):
            if "*/" not in stripped:
                in_block = True
                continue
            stripped = stripped.split("*/", 1)[1].strip()
            if not stripped:
                continue
        if stripped.startswith("//"):
            continue
        if not stripped:
            if out and out[-1] != "":
                out.append("")
            continue
        out.append(stripped)
    return "\n".join(out).strip() + "\n"


BANNER = "/* SPDX-License-Identifier: GPL-3.0-or-later */\n"


def _transform(rel: str, text: str) -> str:
    # The minifier drops every comment, so the licence notice is put back on top.
    if rel.endswith(".css"):
        return BANNER + minify_css(text)
    if rel.endswith(".js"):
        return BANNER + minify_js(text)
    return text


# --------------------------------------------------------------------------
# Critical CSS
# --------------------------------------------------------------------------

def _matches(selector: str) -> bool:
    return any(token in selector for token in CRITICAL_TOKENS)


def _split_blocks(css: str):
    """Splits CSS into (prelude, body) at the top level."""
    blocks = []
    i, n = 0, len(css)
    start = 0
    while i < n:
        ch = css[i]
        if ch == "{":
            prelude = css[start:i].strip()
            depth = 1
            j = i + 1
            while j < n and depth:
                if css[j] == "{":
                    depth += 1
                elif css[j] == "}":
                    depth -= 1
                j += 1
            blocks.append((prelude, css[i + 1 : j - 1]))
            i = j
            start = j
            continue
        if ch == ";":
            blocks.append((css[start:i].strip(), None))
            i += 1
            start = i
            continue
        i += 1
    tail = css[start:].strip()
    if tail:
        blocks.append((tail, None))
    return blocks


def critical_css(css: str) -> str:
    kept = []
    for prelude, body in _split_blocks(css):
        if body is None:
            continue
        if prelude.startswith("@font-face"):
            # Only the latin subset is inlined; latin-ext lives in the deferred file.
            if "-ext." not in body:
                kept.append(f"{prelude}{{{body}}}")
            continue
        if prelude.startswith("@media") or prelude.startswith("@supports"):
            inner = critical_css(body)
            if inner:
                kept.append(f"{prelude}{{{inner}}}")
            continue
        if prelude.startswith("@"):
            continue  # keyframes and similar are only used in the image viewer
        if _matches(prelude):
            kept.append(f"{prelude}{{{body}}}")
    return "".join(kept)


# --------------------------------------------------------------------------
# Build
# --------------------------------------------------------------------------

def _hash_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:10]


def build_dist(root: Path) -> tuple[dict[str, str], str]:
    """Writes hashed, minified files and returns (mapping, critical CSS)."""
    dist = root / "assets" / "dist"
    dist.mkdir(parents=True, exist_ok=True)
    mapping: dict[str, str] = {}
    keep: set[str] = set()
    critical = ""

    for rel in HASHED:
        source = root / rel
        if not source.exists():
            continue
        if source.suffix in {".css", ".js"}:
            raw = source.read_text(encoding="utf-8")
            data = _transform(rel, raw).encode("utf-8")
            if rel == "assets/css/style.css":
                critical = minify_css(critical_css(_strip_css_comments(raw)))
        else:
            data = source.read_bytes()
        digest = _hash_bytes(data)
        target = dist / f"{source.stem}.{digest}{source.suffix}"
        if not target.exists() or target.read_bytes() != data:
            target.write_bytes(data)
        keep.add(target.name)
        mapping[rel] = target.relative_to(root).as_posix()

    # Remove variants from previous builds.
    for old in dist.iterdir():
        if old.is_file() and old.name not in keep:
            old.unlink()

    return mapping, critical


def render_templates(root: Path, mapping: dict[str, str], critical: str) -> None:
    for template_name, output_name in TEMPLATES.items():
        template = root / template_name
        if not template.exists():
            continue
        text = template.read_text(encoding="utf-8")

        def replace(match: re.Match[str]) -> str:
            rel = match.group(1).strip()
            return mapping.get(rel, rel)

        rendered = TOKEN.sub(replace, text)

        # {{styles}} = inlined critical CSS + deferred loading of the rest.
        css_url = mapping.get("assets/css/style.css", "assets/css/style.css")
        styles = (
            f"<style>{critical}</style>\n"
            f'<link rel="preload" as="style" href="{css_url}" onload="this.onload=null;this.rel=\'stylesheet\'">\n'
            f'<noscript><link rel="stylesheet" href="{css_url}"></noscript>'
        )
        rendered = rendered.replace("{{styles}}", styles)

        target = root / output_name
        if not target.exists() or target.read_text(encoding="utf-8") != rendered:
            target.write_text(rendered, encoding="utf-8")


def render_service_worker(root: Path, mapping: dict[str, str], version: str) -> None:
    """Writes sw.js with the correct version and precache list."""
    # Only the shell is precached: HTML, hashed CSS/JS and favicon. library.json
    # and the fonts are cached on use, so installation does not compete with the LCP image.
    precache = [f"/{url}" for url in mapping.values()]
    precache += ["/", "/assets/brand/favicon-32.png"]
    precache = sorted(set(precache))

    source = root / "assets" / "js" / "sw.js"
    if not source.exists():
        return

    text = source.read_text(encoding="utf-8")
    text = text.replace("__VERSION__", version)
    text = text.replace("__PRECACHE__", json.dumps(precache, ensure_ascii=False))
    target = root / "sw.js"
    if not target.exists() or target.read_text(encoding="utf-8") != text:
        target.write_text(text, encoding="utf-8")
