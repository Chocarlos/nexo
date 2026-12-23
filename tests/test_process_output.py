import threading
import time

import pytest

from nexo.process_output import ProcessOutput


def test_coalesces_bounds_and_redacts_before_fanout():
    output = ProcessOutput()
    received = []
    ready = threading.Event()
    off = output.subscribe(lambda event: (received.append(event), ready.set()))
    try:
        secret = "sk-" + "aB12" * 12
        with output._condition:
            for _ in range(1000):
                output.append("proc_1", f"api_key={secret} " + "x" * 2000)
            output.finish("proc_1", "failed", 3)
        assert ready.wait(3)
        event = received[-1]
        assert event["sequence"] > 0
        assert len(event["lines"]) <= 32 and sum(map(len, event["lines"])) <= 4096
        assert event["dropped"] > 0 and secret not in repr(event)
        assert event["state"] == "failed" and event["exit_code"] == 3
        assert len(received) < 20
    finally:
        off()
    assert output._worker is None and not output._pending


@pytest.mark.parametrize("state,code", [("exited", 0), ("failed", 2), ("cancelled", -9)])
def test_delivers_output_before_terminal_and_preserves_terminal(state, code):
    output = ProcessOutput()
    received = []
    ready = threading.Event()
    off = output.subscribe(lambda event: (received.append(event), ready.set()))
    try:
        output.append("proc_1", "first\n")
        assert ready.wait(3)
        assert received[-1]["state"] == "running" and received[-1]["exit_code"] is None
        ready.clear()
        output.finish("proc_1", state, code)
        assert ready.wait(3)
        assert received[-1]["state"] == state and received[-1]["exit_code"] == code
        assert received[-1]["sequence"] > received[0]["sequence"]
    finally:
        off()


def test_no_buffer_without_consumers_and_broken_consumer_does_not_kill_fanout():
    output = ProcessOutput()
    output.append("p", "ignored")
    assert not output._pending and output._worker is None
    bad = output.subscribe(lambda _event: 1 / 0)
    ready = threading.Event()
    good = output.subscribe(lambda _event: ready.set())
    output.append("p", "first")
    assert ready.wait(3)
    bad()
    ready.clear()
    output.append("p", "second")
    assert ready.wait(3)
    good()
    output.append("p", "ignored")
    assert output._worker is None and not output._pending


def test_process_cap_and_close_while_pending():
    output = ProcessOutput()
    output.subscribe(lambda _event: None)
    with output._condition:
        for i in range(100):
            output.append(str(i), "line")
        assert len(output._pending) == 24
    output.close()
    time.sleep(0.02)
    assert output._worker is None and not output._pending
