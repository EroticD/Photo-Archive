# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Photo Archive contributors

#!/usr/bin/env python3
"""Branding for Photo Archive: name, logo, accent colour and credit.

Example:
    python3 scripts/brand.py --name "Jane Doe" \\
        --tagline "Landscapes, coast and people" \\
        --logo ~/Pictures/logo.svg \\
        --accent "#c9a227" \\
        --credit "© 2026 Jane Doe"

The logo is copied into assets/brand/ and referenced from site.json. Run
build.py afterwards (brand.py does this itself unless --no-build is given).
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE_FILE = ROOT / "site.json"
BRAND_DIR = ROOT / "assets" / "brand"
ALLOWED_LOGO = {".svg", ".png", ".jpg", ".jpeg", ".webp", ".avif", ".gif"}


def main() -> int:
    parser = argparse.ArgumentParser(description="Set the name, logo and colour for Photo Archive")
    parser.add_argument("--name", help="the name shown in the top bar and in the title")
    parser.add_argument("--tagline", help="one line below the title on the front page")
    parser.add_argument("--logo", help="path to the logo (svg or png). Use --no-logo to remove it")
    parser.add_argument("--no-logo", action="store_true", help="remove the logo")
    parser.add_argument("--accent", help="accent colour as hex, e.g. #c9a227")
    parser.add_argument("--credit", help="credit line at the bottom of the page")
    parser.add_argument("--no-build", action="store_true", help="do not run build.py afterwards")
    args = parser.parse_args()

    site = {}
    if SITE_FILE.exists():
        try:
            site = json.loads(SITE_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            print("site.json is not valid JSON — fixing it")
            site = {}

    if args.name:
        site["title"] = args.name
    if args.tagline is not None:
        site["tagline"] = args.tagline
    if args.credit is not None:
        site["credit"] = args.credit

    if args.accent:
        if not re.fullmatch(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})", args.accent):
            print("The accent colour must be hex, for example #96b9d3")
            return 1
        site["accent"] = args.accent

    if args.no_logo:
        site["logo"] = ""
    elif args.logo:
        source = Path(args.logo).expanduser()
        if not source.is_file():
            print(f"Could not find {source}")
            return 1
        if source.suffix.lower() not in ALLOWED_LOGO:
            print(f"Unsupported {source.suffix} — use svg, png, jpg or webp")
            return 1
        BRAND_DIR.mkdir(parents=True, exist_ok=True)
        target = BRAND_DIR / f"logo{source.suffix.lower()}"
        for old in BRAND_DIR.glob("logo.*"):
            if old != target:
                old.unlink()
        shutil.copyfile(source, target)
        site["logo"] = target.relative_to(ROOT).as_posix()
        print(f"Logo: {site['logo']}")

    SITE_FILE.write_text(json.dumps(site, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Name: {site.get('title', 'Photo Archive')}")
    if site.get("tagline"):
        print(f"Tagline: {site['tagline']}")
    if site.get("accent"):
        print(f"Accent: {site['accent']}")

    if not args.no_build:
        print("\nBuilding …")
        return subprocess.call([sys.executable, str(ROOT / "scripts" / "build.py")])
    return 0


if __name__ == "__main__":
    sys.exit(main())
