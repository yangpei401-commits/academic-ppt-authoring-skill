"""Restore a version recorded in version_history.json.

Usage:
  python scripts/rollback.py --version-history /app/output/version_history.json \
      --version v001_start --target /app/output/presentation.pptx
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import append_log, now_iso, read_json, sha256_file


def main() -> int:
    p = argparse.ArgumentParser(description="Roll back a deck to a recorded version")
    p.add_argument("--version-history", required=True)
    p.add_argument("--version", required=True)
    p.add_argument("--target", required=True)
    p.add_argument("--no-log", action="store_true")
    args = p.parse_args()

    hist_path = Path(args.version_history).resolve()
    hist = read_json(hist_path, None)
    if not isinstance(hist, dict):
        print(f"ERROR: cannot read version history: {hist_path}", file=sys.stderr)
        return 2
    versions = hist.get("versions") or []
    selected = next((v for v in versions if v.get("id") == args.version), None)
    if selected is None:
        print(f"ERROR: version '{args.version}' not found. Available: {[v.get('id') for v in versions]}", file=sys.stderr)
        return 3
    src = Path(selected.get("path") or "")
    if not src.exists():
        # Try resolving relative to the version-history directory.
        alt = hist_path.parent / src.name
        if alt.exists():
            src = alt
        else:
            print(f"ERROR: version file missing: {src}", file=sys.stderr)
            return 4
    target = Path(args.target).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    before_hash = sha256_file(target) if target.exists() else None
    shutil.copyfile(src, target)
    after_hash = sha256_file(target)
    log_path = hist_path.parent / "run_log.md"
    if not args.no_log:
        append_log(log_path, f"ROLLBACK version={args.version} source={src} target={target} sha256={after_hash}")
    print(json.dumps({
        "status": "restored",
        "version": args.version,
        "source": str(src),
        "target": str(target),
        "before_sha256": before_hash,
        "after_sha256": after_hash,
        "restored_at": now_iso(),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
