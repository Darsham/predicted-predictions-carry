"""Copy the competition binding receipt into the sandbox output directory."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys


def main() -> int:
    """Copy PREDICTED.json without performing any network access."""
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    source = bot_dir / "PREDICTED.json"
    destination = output_dir / "PREDICTED.json"

    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
    except OSError as exc:
        print(f"Unable to copy {source} to {destination}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
