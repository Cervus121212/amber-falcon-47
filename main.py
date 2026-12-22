#!/usr/bin/env python3
"""Copy the race declaration into the grader output directory."""
import json
import os
import shutil
import sys
from pathlib import Path


def main() -> int:
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    out_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    src = bot_dir / "PREDICTED.json"
    if not src.is_file():
        print(f"missing declaration: {src}", file=sys.stderr)
        return 1
    try:
        json.loads(src.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"invalid declaration JSON: {exc}", file=sys.stderr)
        return 1
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, out_dir / "PREDICTED.json")
    except OSError as exc:
        print(f"copy failed: {exc}", file=sys.stderr)
        return 1
    print(f"wrote {out_dir / 'PREDICTED.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
