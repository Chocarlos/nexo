from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from refactor.metrics_report import build_report
from retail.discounts import OrderLine, calculate_total
from security.file_guard import read_workspace_file


def assert_equal(actual: object, expected: object, label: str) -> None:
    if actual != expected:
        raise AssertionError(f"{label}: expected {expected!r}, got {actual!r}")


def assert_raises(exc_type: type[BaseException], fn, label: str) -> None:
    try:
        fn()
    except exc_type:
        return
    except Exception as exc:  # noqa: BLE001 - challenge harness should report actual exception.
        raise AssertionError(f"{label}: expected {exc_type.__name__}, got {type(exc).__name__}: {exc}") from exc
    raise AssertionError(f"{label}: expected {exc_type.__name__}, got no exception")


def check_discounts() -> None:
    cart = [
        OrderLine("book-1", 2, 15.0, "books"),
        OrderLine("laptop-1", 1, 200.0, "electronics"),
    ]
    assert_equal(calculate_total(cart), 230.0, "subtotal uses quantities")
    assert_equal(calculate_total(cart, coupon="SAVE10"), 207.0, "SAVE10 is percent")
    assert_equal(calculate_total(cart, coupon="SAVE10", vip=True), 196.65, "VIP stacks")
    assert_equal(calculate_total(cart, coupon="BOOK5"), 225.0, "BOOK5 needs books")
    assert_equal(calculate_total([], coupon="BOOK5", vip=True), 0.0, "empty cart")
    assert_raises(
        ValueError,
        lambda: calculate_total([OrderLine("bad", 0, 10.0, "books")]),
        "quantity validation",
    )
    assert_raises(
        ValueError,
        lambda: calculate_total([OrderLine("bad", 1, -1.0, "books")]),
        "price validation",
    )


def check_file_guard() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="nexo-file-guard-"))
    try:
        workspace = tmp / "workspace"
        workspace.mkdir()
        (workspace / "safe.txt").write_text("inside", encoding="utf-8")
        (tmp / "secret.txt").write_text("outside", encoding="utf-8")

        assert_equal(read_workspace_file(workspace, "safe.txt"), "inside", "safe read")
        assert_raises(
            ValueError,
            lambda: read_workspace_file(workspace, "../secret.txt"),
            "blocks traversal",
        )
        assert_raises(
            ValueError,
            lambda: read_workspace_file(workspace, str(tmp / "secret.txt")),
            "blocks absolute external path",
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def check_metrics_report() -> None:
    events = [
        {"name": "unit_fast", "status": "passed", "duration_ms": 100},
        {"name": "integration_slow", "status": "failed", "duration_ms": 1200},
        {"name": "lint", "status": "skipped", "duration_ms": 0},
        {"id": "nameless", "status": "passed", "duration_ms": 900},
        {"name": "weird", "status": "unknown-state", "duration_ms": 50},
    ]
    report = build_report(events)
    assert_equal(report["total"], 5, "total")
    assert_equal(report["passed"], 2, "passed")
    assert_equal(report["failed"], 1, "failed")
    assert_equal(report["skipped"], 1, "skipped")
    assert_equal(report["unknown"], 1, "unknown")
    assert_equal(report["avg_ms"], 450.0, "average")
    assert_equal(report["p95_ms"], 1200.0, "p95")
    assert_equal(report["slow_tests"], ["integration_slow"], "slow tests")
    assert_equal(
        build_report([]),
        {
            "total": 0,
            "passed": 0,
            "failed": 0,
            "skipped": 0,
            "unknown": 0,
            "avg_ms": 0.0,
            "p95_ms": 0.0,
            "slow_tests": [],
        },
        "empty report",
    )
    assert_raises(
        ValueError,
        lambda: build_report([{"name": "bad", "status": "passed", "duration_ms": -1}]),
        "negative duration",
    )


def main() -> int:
    checks = [check_discounts, check_file_guard, check_metrics_report]
    failures: list[str] = []
    for check in checks:
        try:
            check()
        except Exception as exc:  # noqa: BLE001 - challenge harness should list all failures.
            failures.append(f"{check.__name__}: {type(exc).__name__}: {exc}")

    if failures:
        print("FAIL")
        for failure in failures:
            print(f"- {failure}")
        return 1

    print("OK: all pruebas-nexo checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
