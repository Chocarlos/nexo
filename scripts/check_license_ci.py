"""Run the signed-license contract with its optional dependency and no skipped tests."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


class NoSkips:
    skipped = False

    def pytest_runtest_logreport(self, report):
        if report.skipped:
            self.skipped = True

    def pytest_collectreport(self, report):
        if report.skipped:
            self.skipped = True


def main() -> int:
    Ed25519PrivateKey.generate()  # Hard dependency here: importorskip cannot hide a missing extra.
    plugin = NoSkips()
    result = pytest.main([str(Path(__file__).resolve().parents[1] / "tests/test_licensing.py"), "-q"], plugins=[plugin])
    if plugin.skipped:
        print("ERROR: el contrato de licencia no admite skips", file=sys.stderr)
        return 1
    return int(result)


if __name__ == "__main__":
    raise SystemExit(main())
