"""SIGUSR2: every thread by name, no cap (app/format/stack_dump.py; 2026-12-04, the
worker ran 408 threads and faulthandler's SIGUSR1 printed 100 of them)."""
import io
import os
import signal
import threading

import pytest

from app.format import stack_dump


def _parked(n: int):
    go = threading.Event()
    threads = [threading.Thread(target=go.wait, name=f"parked-{i}", daemon=True) for i in range(n)]
    for t in threads:
        t.start()
    return go, threads


def test_every_thread_is_printed_by_name_past_faulthandlers_hundred():
    go, threads = _parked(130)
    try:
        out = io.StringIO()
        n = stack_dump.dump(out)
        text = out.getvalue()
    finally:
        go.set()
        for t in threads:
            t.join(5)
    assert n >= 131
    for i in (0, 64, 129):
        assert f"--- thread 'parked-{i}'" in text
    assert text.count("--- thread ") == n
    # the count by innermost frame: 130 threads waiting in the same place
    tally = text.split("=== threads by innermost app frame ===", 1)[1]
    assert any(line.split()[0].isdigit() and int(line.split()[0]) >= 130 for line in tally.splitlines()
               if line.strip() and not line.startswith("===")), tally


def test_the_innermost_app_frame_is_named_where_a_thread_waits_in_the_library():
    import traceback
    stack = traceback.StackSummary.from_list([
        ("/app/app/acquire/met.py", 483, "_unit", None),
        ("/usr/lib/python3/site-packages/httpcore/_sync/http11.py", 217, "_receive_event", None),
    ])
    assert stack_dump._innermost_app_frame(stack) == "app/acquire/met.py:483 _unit"


@pytest.mark.skipif(not hasattr(signal, "SIGUSR2"), reason="no SIGUSR2 here")
def test_sigusr2_prints_and_the_process_goes_on(capsys):
    before = signal.getsignal(signal.SIGUSR2)
    try:
        assert stack_dump.register() is True
        os.kill(os.getpid(), signal.SIGUSR2)
        err = capsys.readouterr().err
    finally:
        signal.signal(signal.SIGUSR2, before)
    assert "=== stack dump:" in err and "=== end of stack dump ===" in err


def test_off_the_main_thread_it_is_never_a_reason_not_to_start():
    got: list = []
    t = threading.Thread(target=lambda: got.append(stack_dump.register()))
    t.start()
    t.join(5)
    assert got == [False]
