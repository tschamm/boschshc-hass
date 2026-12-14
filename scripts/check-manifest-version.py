#!/usr/bin/env python3
"""Fail when manifest.json's version differs from CHANGELOG.md's newest entry.

HA and HACS display manifest.json's version. Releases 0.12.51-0.12.53 shipped
with a stale "0.12.50" there because nothing checked it. Every release adds a
new top "## X.Y.Z" heading, so the two must agree (beta suffix ignored).
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "custom_components" / "bosch_shc" / "manifest.json"
CHANGELOG = ROOT / "CHANGELOG.md"


def main() -> int:
    """Compare the manifest version with the newest changelog heading."""
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))["version"]
    match = re.search(
        r"^## (\d+\.\d+\.\d+)(?=\s|$)",
        CHANGELOG.read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    if match is None:
        print("ERROR: no '## X.Y.Z' heading found in CHANGELOG.md")
        return 1
    base = re.sub(r"-beta\.\d+$", "", manifest)
    if base != match.group(1):
        print(
            f"ERROR: manifest.json version {manifest!r} does not match the "
            f"newest CHANGELOG.md entry {match.group(1)!r}. Bump manifest.json "
            "in the release commit."
        )
        return 1
    print(f"OK: manifest.json version {manifest} matches CHANGELOG.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
