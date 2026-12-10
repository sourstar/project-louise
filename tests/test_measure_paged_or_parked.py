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
