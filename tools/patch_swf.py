#!/usr/bin/env python3
"""Remove the dead MochiBot URL while preserving the SWF container format."""

from __future__ import annotations

import sys
from pathlib import Path

try:
    from .swf_mod import SwfError, transform_swf
except ImportError:  # Direct execution: python3 tools/patch_swf.py ...
    from swf_mod import SwfError, transform_swf

OLD_URL = b"http://core.mochibot.com/my/core.swf"
NEW_URL = b"about:blank#mochibot_removed_by_gem!"
assert len(OLD_URL) == len(NEW_URL)


def patch_swf(source: Path, destination: Path) -> int:
    result = transform_swf(
        source,
        destination,
        replacements=[{"from": OLD_URL.decode("ascii"), "to": NEW_URL.decode("ascii")}],
    )
    print(
        f"Patched {source} -> {destination} "
        f"(replaced {result['replaced']} MochiBot URL reference(s), "
        f"{result['bytes'] / 1024 / 1024:.2f} MB)"
    )
    return result["replaced"]


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(f"Usage: {sys.argv[0]} <input.swf> <output.swf>")
        sys.exit(2)
    try:
        patch_swf(Path(sys.argv[1]), Path(sys.argv[2]))
    except (OSError, SwfError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
