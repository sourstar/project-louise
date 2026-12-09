"""The seeding beat's cost scales with what changed, not with the list
(München's py-spy, 2026-12-09: the stats publisher 8.2 % of the worker's GIL
in seeding.tick — a stat per published entry, each collection's list decoded,
two `status()` calls a handle, every 10 s)."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from app import db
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
