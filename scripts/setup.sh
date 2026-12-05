#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Photo Archive contributors
# Creates a local Python environment with Pillow, so the build works regardless of
# what the system's python3 has installed.
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
.venv/bin/pip install --quiet --upgrade pip
.venv/bin/pip install --quiet pillow
echo "Ready. Build with:  .venv/bin/python scripts/build.py"
