"""The seeding beat's cost scales with what changed, not with the list
(München's py-spy, 2026-12-09: the stats publisher 8.2 % of the worker's GIL
in seeding.tick — a stat per published entry, each collection's list decoded,
two `status()` calls a handle, every 10 s)."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from app.store import db
from app.acquire import seeding


class _Handle:
    def __init__(self):
        self.calls = 0

    def status(self):
        self.calls += 1
        return SimpleNamespace(total_upload=0, num_peers=0, is_seeding=True, state=5)


def test_a_started_handle_is_not_stat_ed_again(tmp_path, monkeypatch):
    s = seeding.Seeder()
    s._handles["ih"] = _Handle()
    stats = []
    real = Path.is_file
    monkeypatch.setattr(Path, "is_file", lambda self: (stats.append(self), real(self))[1])
    entry = {"torrent_path": str(tmp_path / "gone.torrent"), "info_hash": "ih"}
    assert s.ensure(SimpleNamespace(name="c"), entry) is True
    assert stats == [], "a handle already started is not stat-ed"


def test_each_handle_answers_status_once_a_beat():
    s = seeding.Seeder()
    handles = {f"ih{i}": _Handle() for i in range(5)}
    s._handles.update(handles)
    st = s.statuses()
    s.account(st)
    s.table(st)
    assert [h.calls for h in handles.values()] == [1] * 5


def test_the_published_list_is_decoded_once_while_unchanged(isolated_config, monkeypatch):
    con = db.control()
    entries = [{"torrent_path": f"/x/{i}.torrent", "info_hash": f"h{i}"} for i in range(3)]
    db.set_control(con, seeding.TORRENT_PUBLISHED_KEY, json.dumps(entries))
    loads = []
    real = json.loads
    monkeypatch.setattr(seeding.json, "loads", lambda t, *a, **k: (loads.append(1), real(t, *a, **k))[1])
    first = seeding.read_published(con)
    assert seeding.read_published(con) == first == entries and len(loads) == 1
    db.set_control(con, seeding.TORRENT_PUBLISHED_KEY, json.dumps(entries[:1]))
    assert seeding.read_published(con) == entries[:1] and len(loads) == 2, "a changed list is read again"


def _seeder_with(n: int):
    s = seeding.Seeder()
    for i in range(n):
        k = f"ih{i}"
        s._handles[k] = _Handle()
        s._meta[k] = {"collection": "c", "name": f"part {i}", "files": [f"f{j}" for j in range(50)],
                      "bytes": 10, "members": [], "magnet": f"magnet:?xt={i}"}
    return s


def test_the_published_rows_are_the_table(isolated_config):
    """`table_json` and its 25 MB value are gone (2026-12-11): the rows are
    written to ROWS_TABLE, and `read_table` gives back what `table` says."""
    s = _seeder_with(4)
    con = db.control()
    s.statuses()
    s.publish_rows(con)
    rows, age = seeding.read_table(con)
    by_key = lambda r: r["info_hash"]                               # noqa: E731
    assert sorted(rows, key=by_key) == sorted(s.table(), key=by_key) and age is not None and age < 5


def test_a_rows_fixed_part_is_encoded_once_while_its_entry_stands(isolated_config, monkeypatch):
    """München's py-spy, 2026-12-09: the beat's json.dumps of the whole table,
    3.9 % of the worker's wall every 10 s. Now a row is looked at only when
    its status or its entry changed, and its fixed part encoded once."""
    s = _seeder_with(3)
    con = db.control()
    s.statuses()
    s.publish_rows(con)
    sizes = []
    real = seeding.json.dumps
    monkeypatch.setattr(seeding.json, "dumps", lambda o, *a, **k: (sizes.append(len(o)), real(o, *a, **k))[1])
    s.statuses()
    assert s.publish_rows(con) == 0, "no status moved: no row written"
    assert sizes == [6, 6, 6], "only the six live fields of each row"
    s._meta["ih1"] = {**s._meta["ih1"], "name": "renamed"}         # `ensure` replaces an entry
    s._dirty.add("ih1")
    assert s.publish_rows(con) == 1
    assert sorted(r["name"] for r in seeding.read_table(con)[0]) == ["part 0", "part 2", "renamed"]
