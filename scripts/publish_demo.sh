#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Photo Archive contributors
#
# Build the demo and publish it to the gh-pages branch that GitHub Pages serves.
# Usage: scripts/publish_demo.sh [remote]   (default: origin)

set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"

remote="${1:-$(git remote get-url origin)}"
name="$(git log -1 --format='%s' 2>/dev/null || echo 'Demo build')"

echo "Building …"
python3 scripts/build.py

stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT

# Only files the site needs at runtime. Sources and the build scripts stay
# in the master branch; generated output is not tracked there.
cp index.html library.json sw.js "$stage/"
[ -f site.json ] && cp site.json "$stage/"
mkdir -p "$stage/assets"
cp -r assets/dist assets/brand assets/fonts "$stage/assets/"
cp -r media "$stage/"

# Valgfri skalademo: SCALE_COUNT=100000 legger et syntetisk katalog på /scale/.
if [ -n "${SCALE_COUNT:-}" ] && [ "${SCALE_COUNT:-0}" != "0" ]; then
  echo "Generating scale demo ($SCALE_COUNT photos) …"
  python3 scripts/make_scale_demo.py --count "$SCALE_COUNT" --out "$stage/scale" --media-prefix ../media/demo
fi

touch "$stage/.nojekyll"

cd "$stage"
git init -q -b gh-pages
git add -A
git -c user.name="${GIT_AUTHOR_NAME:-Photo Archive}" \
    -c user.email="${GIT_AUTHOR_EMAIL:-photo-archive@example.com}" \
    commit -q -m "Demo build: $name"
git push --force "$remote" gh-pages

echo "Published to gh-pages ($(du -sh "$stage" | cut -f1))."
echo "Demo: see the Pages URL in the repository settings."
