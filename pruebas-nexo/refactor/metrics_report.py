from __future__ import annotations


def build_report(events: list[dict[str, object]]) -> dict[str, object]:
    """Build a summary report from test events.

    This implementation is intentionally messy and wrong for the Nexo QA
    challenge.
    """
    passed = 0
    failed = 0
    durations = []
    slow_tests = []

    for event in events:
        if event.get("status") == "ok":
            passed += 1
        elif event.get("status") == "fail":
            failed += 1

        duration = float(event.get("duration_ms", 0))
        durations.append(duration)

        if duration > 1000:
            slow_tests.append(event["name"])

    sorted_durations = sorted(durations)
    p95_index = int(len(sorted_durations) * 0.95)

    return {
        "total": len(events),
        "passed": passed,
        "failed": failed,
        "avg_ms": round(sum(durations) / len(events), 2),
        "p95_ms": sorted_durations[p95_index],
        "slow_tests": slow_tests,
    }
