"""Measure the shipped Python core without counting optional extras or tests."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def measure(repo_root: Path = REPO_ROOT) -> dict[str, int]:
    roots = [repo_root / "nexo"]
    files = []
    for root in roots:
        if root.is_file():
            files.append(root)
        elif root.is_dir():
            files.extend(path for path in root.rglob("*.py") if "__pycache__" not in path.parts)
    bytes_total = 0
    lines_total = 0
    for path in sorted(set(files)):
        content = path.read_bytes()
        bytes_total += len(content)
        lines_total += content.count(b"\n") + (1 if content and not content.endswith(b"\n") else 0)
    return {"files": len(set(files)), "bytes": bytes_total, "python_lines": lines_total}


def main() -> int:
    parser = argparse.ArgumentParser(description="Measure Nexo core source size.")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    payload = measure()
    if args.json:
        print(json.dumps(payload, sort_keys=True))
    else:
        print(f"core files={payload['files']} bytes={payload['bytes']} python_lines={payload['python_lines']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
