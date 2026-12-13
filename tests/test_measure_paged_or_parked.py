"""The evidence for paged against parked, summed per model and state
(tools/measure/paged_or_parked.py; docs/notes/paged-or-parked.md)."""
from __future__ import annotations

import json

from tools.measure import paged_or_parked

MIB = 1 << 20


def _write(d, day: str, *lines: dict) -> None:
    (d / f"{day}.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines) + "{cut short\n")


def test_each_model_and_state_is_one_row(tmp_path, capsys):
    _write(tmp_path, "2026-12-10",
           {"kind": "search", "models_used": [
               {"model": "bge", "state": "paged", "first_output_ms": 300.0, "moved_back_bytes": 500 * MIB},
               {"model": "bge", "state": "parked", "first_output_ms": 240.0, "moved_back_bytes": 600 * MIB}]},
           {"kind": "search", "models_used": [
               {"model": "bge", "state": "paged", "first_output_ms": 500.0, "moved_back_bytes": 700 * MIB},
               {"model": "rerank", "state": "cold", "first_output_ms": None}]},
           {"kind": "answer"})                                   # a line from before the record: nothing
    _write(tmp_path, "2026-12-09", {"models_used": [{"model": "bge", "state": "paged", "first_output_ms": 9e9}]})
    rows = {(r["model"], r["state"]): r
            for r in paged_or_parked.summary(paged_or_parked.uses(sorted(tmp_path.glob("2026-12-10.jsonl"))))}
    assert rows[("bge", "paged")]["n"] == 2 and rows[("bge", "paged")]["first_output_ms_median"] == 400.0
    assert rows[("bge", "paged")]["moved_back_mib_median"] == 600.0
    assert rows[("bge", "parked")]["first_output_ms_max"] == 240.0
    assert rows[("rerank", "cold")]["timed"] == 0 and rows[("rerank", "cold")]["first_output_ms_median"] is None
    assert paged_or_parked.main([str(tmp_path), "--since", "2026-12-10"]) == 0
    out = capsys.readouterr().out
    assert "1 day(s) of traces, 4 model uses" in out and "9,000,000,000" not in out


def test_a_paged_written_before_the_rest_is_judged_again_by_what_the_card_holds():
    """Lines from before 2026-12-11 said `paged` for any 256 MiB in host
    memory: the 9B chat's 680.9 MB by design (München's rows that day)."""
    old_chat = {"model": "chat", "state": "paged", "card_bytes_before": 9_993_637_888,
                "host_bytes_before": 680_935_424, "first_output_ms": 1321.0}
    old_paged = {"model": "rerank", "state": "paged", "card_bytes_before": 1 * MIB,
                 "host_bytes_before": 900 * MIB, "first_output_ms": 2643.0}
    new = {"model": "chat", "state": "paged", "card_bytes_before": 9_993_637_888,
           "host_bytes_before": 680_935_424, "rest_bytes": 10_500_000_000}   # judged by the app: kept
    unread = {"model": "chat", "state": "paged"}                             # no bytes: kept as said
    assert [paged_or_parked.state_of(u) for u in (old_chat, old_paged, new, unread)] == \
        ["resident", "paged", "paged", "paged"]
    rows = {(r["model"], r["state"]) for r in paged_or_parked.summary([old_chat, old_paged])}
    assert rows == {("chat", "resident"), ("rerank", "paged")}
