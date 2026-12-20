"""RAGE's bench (app/rage/bench.py): a collection's BEFORE/AFTER row from the
card record alone — busy, chunks a second, lost, gaps, and whether it ran
alone (docs/notes/gpu-saturation-plan.md, the testbench)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.store import stats
from app.rage import bench, card_record as cr
from tools import sched_report

PDEV = "0000:03:00.0"
URL = "http://localai:8080"
T0 = 1_762_000_000


@pytest.fixture(autouse=True)
def fresh():
    stats.recorder().reset()
    yield
    stats.recorder().reset()


def test_the_recorder_counts_what_was_embedded_since_start():
    r = stats.recorder()
    r.record_embed("wikidata", seconds=0.5, docs=1, chunks=3, chars=900)
    r.record_embed("wikidata", seconds=0.5, docs=2, chunks=2, chars=600)
    assert r.done() == {"wikidata": (3, 5)}
    r.reset()
    assert r.done() == {}


def test_each_second_records_the_work_done_in_it(tmp_path):
    done = {"wikidata": (0, 0)}
    t = [float(T0)]
    rec = cr.CardRecorder("u", tmp_path, gates=lambda: {}, feeders=lambda: {},
                          claim=lambda: False, done=lambda: dict(done),
                          fetch=lambda url, since: {"cards": {}}, wall=lambda: t[0])
    rec.tick()                                     # the baseline
    t[0] += 1
    done["wikidata"] = (2, 7)
    rec.tick()
    t[0] += 1
    rec.tick()                                     # nothing new
    rec.flush(final=True)
    rows = [json.loads(l) for f in tmp_path.glob("*.jsonl") for l in f.read_text().splitlines()]
    assert [r.get("done") for r in rows] == [None, {"wikidata": [2, 7]}, None]


def _write(out: Path, seconds: int, *, busy: float, chunks_per_s: int, others: dict | None = None,
           start: int = T0, backlog: bool = True) -> None:
    out.mkdir(parents=True, exist_ok=True)
    with open(out / f"{cr._day(start)}.jsonl", "a") as fh:
        for i in range(seconds):
            served = {"wikipedia": 1.8, **(others or {})}
            fh.write(json.dumps({"t": start + i, "q": 0, "cards": {PDEV: busy},
                                 "gates": {URL: {"running": 2, "waiting": 0, "served": served}},
                                 "feed": {"wikipedia": {"in": 6, "backlog": int(backlog)}},
                                 "done": {"wikipedia": [1, chunks_per_s]}}) + "\n")


def test_a_window_alone_is_a_row_and_a_settings_measurement(tmp_path):
    _write(tmp_path, 900, busy=0.465, chunks_per_s=30)
    r = bench.row("wikipedia", T0, T0 + 899, out_dir=tmp_path)
    assert r.seconds == 900 and r.alone
    assert r.busy == pytest.approx(0.465)
    assert r.chunks_per_s == pytest.approx(30.0) and r.docs_per_s == pytest.approx(1.0)
    assert r.lost_per_min == pytest.approx(60 * 0.535, abs=0.05)
    assert r.gaps_per_min == 0.0 and r.waiting_s == 900
    assert "46.5% busy" in bench.text(r) and "alone" in bench.text(r)
    cmd = bench.record_command(r, batch=16, concurrency=2)
    assert cmd == ("louise hold rage-settings record wikipedia --batch 16 --concurrency 2 "
                   "--busy 0.465 --chunks-per-s 30.0 --window-s 900")


def test_a_window_shared_with_another_collection_is_not_its_row_to_record(tmp_path):
    _write(tmp_path, 900, busy=0.9, chunks_per_s=30, others={"wikidata": 1.2})
    r = bench.row("wikipedia", T0, T0 + 899, out_dir=tmp_path)
    assert not r.alone and r.others == {"wikidata": pytest.approx(1080.0)}
    assert "NOT alone" in bench.text(r)
    assert bench.record_command(r, batch=16, concurrency=2) is None
    assert "another collection" in bench.why_not_recorded(r)


def test_a_short_window_is_a_row_but_not_a_measurement(tmp_path):
    _write(tmp_path, 120, busy=0.8, chunks_per_s=10)
    r = bench.row("wikipedia", T0, T0 + 119, out_dir=tmp_path)
    assert r.alone and bench.record_command(r, batch=16, concurrency=4) is None
    assert "600 s" in bench.why_not_recorded(r)


def test_an_idle_card_with_work_waiting_counts_gaps(tmp_path):
    _write(tmp_path, 60, busy=0.01, chunks_per_s=0)
    r = bench.row("wikipedia", T0, T0 + 59, out_dir=tmp_path)
    assert r.gaps_per_min == 60.0 and r.lost_per_min == pytest.approx(59.4)


def test_nothing_recorded_says_so(tmp_path):
    r = bench.row("wikipedia", T0, T0 + 60, out_dir=tmp_path)
    assert r.seconds == 0 and "nothing recorded" in bench.text(r)


def test_the_window_is_written_as_the_log_writes_it():
    now = 1_762_000_000.0
    assert sched_report.parse_when("1762000000") == 1_762_000_000.0
    t = sched_report.parse_when("22:32", now=now)
    import datetime as dt
    d = dt.datetime.fromtimestamp(t)
    assert (d.hour, d.minute, d.second) == (22, 32, 0)
    assert sched_report.parse_when("2026-11-01T22:32:00+01:00") == \
        dt.datetime(2026, 11, 1, 21, 32, tzinfo=dt.timezone.utc).timestamp()


def test_the_command_prints_the_row(tmp_path, monkeypatch, capsys):
    _write(tmp_path, 900, busy=0.5, chunks_per_s=20)
    monkeypatch.setattr(cr, "directory", lambda: tmp_path)
    assert sched_report.main(["--bench", "wikipedia", "--since", str(T0),
                              "--until", str(T0 + 899), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["collection"] == "wikipedia" and out["chunks_per_s"] == pytest.approx(20.0)
    assert out["alone"] is True


# --- what the chunks carried (2026-12-20): two windows compare by characters ---

def test_the_recorder_counts_the_characters_of_what_it_sent():
    r = stats.recorder()
    r.record_embed("wikidata", seconds=0.5, docs=1, chunks=3, chars=900)
    r.record_embed("wikidata", seconds=0.5, docs=2, chunks=2, chars=600)
    assert r.sent() == {"wikidata": (3, 5, 1500)}
    assert r.done() == {"wikidata": (3, 5)}            # as it always read
    r.reset()
    assert r.sent() == {}


def _recorded(tmp_path, source, steps):
    """The rows a recorder writes while `source` moves through `steps`."""
    now = dict(source)
    t = [float(T0)]
    rec = cr.CardRecorder("u", tmp_path, gates=lambda: {}, feeders=lambda: {},
                          claim=lambda: False, done=lambda: dict(now),
                          fetch=lambda url, since: {"cards": {}}, wall=lambda: t[0])
    rec.tick()                                         # the baseline
    for advance, change in steps:
        t[0] += advance
        now.update(change)
        rec.tick()
    rec.flush(final=True)
    return [json.loads(l) for f in sorted(tmp_path.glob("*.jsonl")) for l in f.read_text().splitlines()]


def test_each_second_records_the_characters_of_its_chunks(tmp_path):
    rows = _recorded(tmp_path, {"wikidata": (0, 0, 0)},
                     [(1, {"wikidata": (2, 7, 2100)}), (1, {}), (1, {"wikidata": (3, 9, 2500)})])
    assert [r.get("done") for r in rows] == [None, {"wikidata": [2, 7]}, None, {"wikidata": [1, 2]}]
    assert [r.get("chars") for r in rows] == [None, {"wikidata": 2100}, None, {"wikidata": 400}]


def test_a_source_of_documents_and_chunks_alone_writes_no_characters(tmp_path):
    """Unknown is not zero: a row without `chars` is a row whose characters
    nobody counted, and a reader must be able to tell."""
    rows = _recorded(tmp_path, {"wikidata": (0, 0)}, [(1, {"wikidata": (2, 7)})])
    assert rows[1]["done"] == {"wikidata": [2, 7]} and "chars" not in rows[1]


def test_two_ticks_of_one_second_add_their_characters(tmp_path):
    rows = _recorded(tmp_path, {"wikidata": (0, 0, 0)},
                     [(1, {"wikidata": (1, 2, 500)}), (0, {"wikidata": (2, 5, 1400)})])
    assert rows[1]["done"] == {"wikidata": [2, 5]} and rows[1]["chars"] == {"wikidata": 1400}


def test_the_worker_s_own_recorder_writes_them(tmp_path):
    """The default source: what the embed stream told the stats recorder."""
    t = [float(T0)]
    rec = cr.CardRecorder("u", tmp_path, gates=lambda: {}, feeders=lambda: {}, claim=lambda: False,
                          fetch=lambda url, since: {"cards": {}}, wall=lambda: t[0])
    stats.recorder().record_embed("gutenberg", seconds=1.0, docs=1, chunks=1, chars=10)
    rec.tick()
    t[0] += 1
    stats.recorder().record_embed("gutenberg", seconds=1.0, docs=1, chunks=16, chars=24_000)
    rec.tick()
    rec.flush(final=True)
    rows = [json.loads(l) for f in tmp_path.glob("*.jsonl") for l in f.read_text().splitlines()]
    assert rows[1]["done"] == {"gutenberg": [1, 16]} and rows[1]["chars"] == {"gutenberg": 24_000}


def _write_carrying(out: Path, seconds: int, *, chunks_per_s: int, chars_a_chunk: int | None,
                    start: int = T0, others: dict | None = None) -> None:
    out.mkdir(parents=True, exist_ok=True)
    with open(out / f"{cr._day(start)}.jsonl", "a") as fh:
        for i in range(seconds):
            row = {"t": start + i, "q": 0, "cards": {PDEV: 0.8},
                   "gates": {URL: {"running": 2, "waiting": 2,
                                   "served": {"wikipedia": 2.0, **(others or {})}}},
                   "feed": {"wikipedia": {"in": 4, "backlog": 1}},
                   "done": {"wikipedia": [1, chunks_per_s]}}
            if chars_a_chunk is not None:
                row["chars"] = {"wikipedia": chunks_per_s * chars_a_chunk}
            fh.write(json.dumps(row) + "\n")


def test_two_windows_of_other_documents_compare_by_their_characters(tmp_path):
    """The night of 2026-12-20: a third of the chunks a second, and the same
    encoder. Short chunks then long ones, the same characters a second."""
    _write_carrying(tmp_path / "short", 900, chunks_per_s=30, chars_a_chunk=100, others={"wikidata": 2.0})
    _write_carrying(tmp_path / "long", 900, chunks_per_s=10, chars_a_chunk=300, others={"wikidata": 2.0})
    short = bench.row("wikipedia", T0, T0 + 899, out_dir=tmp_path / "short")
    long = bench.row("wikipedia", T0, T0 + 899, out_dir=tmp_path / "long")
    assert short.chunks_per_s == pytest.approx(3 * long.chunks_per_s)
    assert short.chars_per_s == pytest.approx(3000.0) == pytest.approx(long.chars_per_s)
    assert short.chars_per_held_s == pytest.approx(1500.0) == pytest.approx(long.chars_per_held_s)
    assert (short.chars_per_chunk, long.chars_per_chunk) == (pytest.approx(100.0), pytest.approx(300.0))
    assert not short.alone                              # a shared card: the figure still stands
    said = bench.text(long)
    assert "3,000 chars/s" in said and "300 chars a chunk" in said
    assert "1,500 chars per request-second" in said


def test_a_window_reaching_into_a_record_without_characters_gives_no_rate_of_them(tmp_path):
    _write_carrying(tmp_path, 600, chunks_per_s=10, chars_a_chunk=None)
    _write_carrying(tmp_path, 300, chunks_per_s=10, chars_a_chunk=200, start=T0 + 600)
    r = bench.row("wikipedia", T0, T0 + 899, out_dir=tmp_path)
    assert (r.chunks, r.chars_chunks, r.chars) == (9000, 3000, 600_000)
    assert not r.chars_known and r.chars_per_s is None and r.chars_per_held_s is None
    assert r.chars_per_chunk == pytest.approx(200.0)    # of the chunks it knows, never of all
    said = bench.text(r)
    assert "characters recorded for 3,000 of 9,000 chunks" in said and "no rate of characters" in said
    assert "chars/s" not in said
    assert r.to_dict()["chars_per_s"] is None and r.to_dict()["chars_per_chunk"] == 200.0


def test_a_record_written_before_the_count_says_it_has_none(tmp_path):
    _write(tmp_path, 900, busy=0.5, chunks_per_s=20)
    r = bench.row("wikipedia", T0, T0 + 899, out_dir=tmp_path)
    assert r.chars_chunks == 0 and r.chars_per_chunk is None and r.chars_per_s is None
    assert "characters not recorded" in bench.text(r)
    assert r.chunks_per_s == pytest.approx(20.0)        # what it said before, it still says


def test_a_window_that_embedded_nothing_says_nothing_of_characters(tmp_path):
    _write(tmp_path, 60, busy=0.01, chunks_per_s=0)
    assert "char" not in bench.text(bench.row("wikipedia", T0, T0 + 59, out_dir=tmp_path))


def test_the_command_s_json_carries_the_characters(tmp_path, monkeypatch, capsys):
    _write_carrying(tmp_path, 900, chunks_per_s=10, chars_a_chunk=300)
    monkeypatch.setattr(cr, "directory", lambda: tmp_path)
    assert sched_report.main(["--bench", "wikipedia", "--since", str(T0),
                              "--until", str(T0 + 899), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["chars_per_s"] == pytest.approx(3000.0) and out["chars_per_chunk"] == pytest.approx(300.0)
    assert out["chars_per_held_s"] == pytest.approx(1500.0)
    assert out["chunks_per_s"] == pytest.approx(10.0)
