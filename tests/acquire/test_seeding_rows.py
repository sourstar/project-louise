"""The seeding table is written only while a page asks, and then only the
rows that changed; what changed comes from libtorrent's own feed
(operator, 2026-12-11: "just update the changes, and update it only when a
page asks for it" — the beat had rewritten a 25 MB value every 10 s, and
the stats publisher was 17.6 % of the worker's GIL)."""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from app.engines import collections as collections_mod
from app.store import db
from app.acquire import seeding, torrent_landed, torrent_publish, transport_torrent as tt


class _Handle:
    def __init__(self, uploaded: int = 0, peers: int = 0):
        self.uploaded, self.peers, self.calls = uploaded, peers, 0

    def status(self):
        self.calls += 1
        return SimpleNamespace(total_upload=self.uploaded, num_peers=self.peers, is_seeding=True,
                               state=5, handle=self)

    def pause(self, *a):
        pass

    def resume(self):
        pass


def _published(con, tmp_path, n: int, *, kind: str = "member", prefix: str = "ih") -> list[dict]:
    entries = []
    for i in range(n):
        torrent = tmp_path / f"{prefix}{i}.torrent"
        torrent.write_bytes(b"d")
        entries.append({"name": f"part {i}", "info_hash": f"{prefix}{i}", "kind": kind,
                        "torrent_path": str(torrent), "root": str(tmp_path), "files": 1, "bytes": 100})
    import json
    db.set_control(con, seeding.TORRENT_PUBLISHED_KEY, json.dumps(entries))
    return entries


@pytest.fixture
def fakes(monkeypatch):
    """Handles from a fake `seed`, no libtorrent session: every handle is
    asked directly (the test's own handles)."""
    made: dict[str, _Handle] = {}

    def seed(torrent_path, root, announce=True):
        made[str(torrent_path)] = h = _Handle()
        return h
    monkeypatch.setattr(torrent_publish, "seed", seed)
    monkeypatch.setattr(tt, "_session", None)
    monkeypatch.setattr(seeding, "_seeder", None)
    from app.share import seeder as share_seeder
    monkeypatch.setattr(share_seeder, "wants_serving", lambda c: True)   # its file says share = true
    return made


def _rows(con) -> int:
    try:
        return con.execute(f"SELECT COUNT(*) FROM {seeding.ROWS_TABLE}").fetchone()[0]
    except Exception:   # noqa: BLE001 — no table: no row
        return 0


# ---- only when a page asks ------------------------------------------------

def test_the_beat_writes_no_row_until_a_page_asks(isolated_config, tmp_path, fakes):
    c = collections_mod.default_collection()
    con, control = db.connect(c), db.control()
    _published(con, tmp_path, 3)
    seeding.tick([c], {c.name: con}, control, "running")
    assert len(seeding.get_seeder().table()) == 3, "served whether or not anyone looks"
    assert _rows(control) == 0 and db.get_control(control, seeding.SEEDING_AT_KEY) is None

    seeding.ask(control)
    seeding.tick([c], {c.name: con}, control, "running")
    assert _rows(control) == 3
    at = db.get_control(control, seeding.SEEDING_AT_KEY)

    seeding.ask(control, now=time.time() - seeding.ASK_FRESH_S - 1)   # the page closed
    seeding.tick([c], {c.name: con}, control, "running")
    assert db.get_control(control, seeding.SEEDING_AT_KEY) == at, "nobody asks: nothing written"


def test_only_the_rows_that_changed_are_written(isolated_config, tmp_path, fakes):
    c = collections_mod.default_collection()
    con, control = db.connect(c), db.control()
    _published(con, tmp_path, 50)
    seeding.ask(control)
    seeding.tick([c], {c.name: con}, control, "running")
    s = seeding.get_seeder()
    assert _rows(control) == 50
    s.statuses()
    assert s.publish_rows(control) == 0, "nothing moved: nothing written"

    fakes[str(tmp_path / "ih7.torrent")].uploaded = 4096
    s.statuses()
    assert s.publish_rows(control) == 1
    row = control.execute(f"SELECT uploaded, state FROM {seeding.ROWS_TABLE} WHERE info_hash='ih7'").fetchone()
    assert tuple(row) == (4096, "seeding")

    assert s.drop(["ih3"]) == 1
    s.statuses()
    assert s.publish_rows(control) == 1 and _rows(control) == 49, "a torrent no longer served: its row goes"

    s.set_paused(True)
    s.statuses()
    assert s.publish_rows(control) == 49, "paused: every row's state moved"


def test_a_restart_leaves_no_row_behind_and_the_old_value_goes(isolated_config, tmp_path, fakes):
    """The first publish of a process reads what the table holds and writes
    the difference: a torrent the last process served and this one does not
    loses its row; the old 25 MB control value is deleted."""
    control = db.control()
    db.set_control(control, seeding.SEEDING_TABLE_KEY, '{"at": 1, "rows": []}')
    seeding._ensure_rows_table(control)
    control.execute(f"INSERT INTO {seeding.ROWS_TABLE}(info_hash, collection, kind, fixed, live) "
                    f"VALUES ('gone', 'c', 'member', '{{}}', '{{}}')")
    s = seeding.Seeder()
    s._handles["kept"], s._meta["kept"] = _Handle(), {"collection": "c"}
    s.statuses()
    assert s.publish_rows(control) == 2                     # one written, one deleted
    keys = [r[0] for r in control.execute(f"SELECT info_hash FROM {seeding.ROWS_TABLE}")]
    assert keys == ["kept"]
    assert db.get_control(control, seeding.SEEDING_TABLE_KEY) is None


# ---- what the page reads ----------------------------------------------------

def _two_collections(control):
    s = seeding.Seeder()
    for coll, n in (("alpha", 3), ("beta", 2)):
        for i in range(n):
            k = f"{coll}{i}"
            s._handles[k] = _Handle(uploaded=100 * (i + 1), peers=i)
            s._meta[k] = {"collection": coll, "name": f"{coll} {i}", "kind": "member", "files": 2,
                          "bytes": 10, "slice": "it"}
    s._handles["index"] = _Handle()
    s._meta["index"] = {"collection": "alpha", "kind": "collection", "magnet": "magnet:?xt=urn:btih:ix",
                        "peer_hint": "10.0.0.2:6881", "files": 3, "bytes": 1}
    s.statuses()
    s.publish_rows(control)
    return s


def test_the_page_gets_one_group_a_collection(isolated_config):
    control = db.control()
    _two_collections(control)
    out = seeding.read_summary(control)
    groups = {g["collection"]: g for g in out["collections"]}
    assert set(groups) == {"alpha", "beta"} and out["torrents"] == 6
    a = groups["alpha"]
    assert (a["torrents"], a["files"], a["bytes"], a["uploaded"], a["peers"]) == (3, 6, 30, 600, 3), \
        "the members summed, the torrent-collection index apart"
    assert a["states"] == ["seeding"]
    assert a["magnet"] == "magnet:?xt=urn:btih:ix" and a["peer_hint"] == "10.0.0.2:6881"
    assert groups["beta"]["magnet"] is None


def test_an_open_group_shows_its_most_uploaded_torrents_first(isolated_config):
    control = db.control()
    _two_collections(control)
    got = seeding.read_members(control, "alpha", limit=2)
    assert got["total"] == 3 and [r["name"] for r in got["rows"]] == ["alpha 2", "alpha 1"]
    plan = " ".join(str(tuple(r)) for r in control.execute(
        f"EXPLAIN QUERY PLAN SELECT fixed, live FROM {seeding.ROWS_TABLE} WHERE collection IS ? "
        f"AND kind != 'collection' ORDER BY uploaded DESC LIMIT ?", ("alpha", 2)))
    assert "TEMP B-TREE" not in plan and "USING INDEX" in plan, plan


def test_the_stream_carries_groups_and_a_group_its_members(isolated_config):
    from app.surfaces import web
    control = db.control()
    _two_collections(control)
    web._SEEDING_VIEW[:] = [None, None, None]
    seeding_view = web._bandwidth_payload()["seeding"]
    assert "rows" not in seeding_view, "56,289 rows every 2 s were 25 MB a poll"
    assert [g["collection"] for g in seeding_view["collections"]] == ["alpha", "beta"]
    assert seeding_view["age_seconds"] is not None and seeding_view["age_seconds"] < 5
    assert web.seeding_members(collection="beta", limit=500)["total"] == 2


def test_the_page_asks_at_most_every_ten_seconds(isolated_config):
    from app.surfaces import web
    web._SEEDING_ASKED[0] = 0.0
    t = 1_000_000.0
    assert web._ask_for_seeding(now=t) is True
    assert web._ask_for_seeding(now=t + seeding.ASK_EVERY_S - 1) is False
    assert web._ask_for_seeding(now=t + seeding.ASK_EVERY_S) is True
    assert seeding.wanted(db.control(), now=t + seeding.ASK_EVERY_S + 1)
    assert not seeding.wanted(db.control(), now=t + seeding.ASK_EVERY_S + seeding.ASK_FRESH_S)


# ---- what changed, from libtorrent's feed ----------------------------------

class state_update_alert:            # noqa: N801 — the name libtorrent's binding gives it
    def __init__(self, statuses):
        self.status = statuses


class _FeedSession:
    """`post_torrent_updates` answers with the statuses of the handles
    whose status changed since it was last asked."""
    def __init__(self, handles):
        self.handles, self.queue, self.pops = handles, [], 0
        self.seen: dict[int, tuple] = {}

    def post_torrent_updates(self, flags):
        changed = []
        for h in self.handles:
            now = (h.uploaded, h.peers)
            if self.seen.get(id(h)) != now:
                self.seen[id(h)] = now
                changed.append(SimpleNamespace(total_upload=h.uploaded, num_peers=h.peers,
                                               is_seeding=True, state=5, handle=h))
        self.queue.append(state_update_alert(changed))

    def pop_alerts(self):
        self.pops += 1
        out, self.queue = self.queue, []
        return out


def test_the_beat_asks_libtorrent_what_changed_not_every_handle(isolated_config, tmp_path, fakes,
                                                                  monkeypatch):
    c = collections_mod.default_collection()
    con = db.connect(c)
    n = 3 * seeding.SWEEP
    _published(con, tmp_path, n)
    s = seeding.get_seeder()
    for e in seeding.read_published(con):
        s.ensure(c, e)
    handles = list(fakes.values())
    monkeypatch.setattr(tt, "_session", _FeedSession(handles))
    s.statuses()                                     # the first answer: every torrent
    for h in handles:
        h.calls = 0
    handles[5].uploaded = 12345
    st = s.statuses()
    assert st["ih5"].total_upload == 12345, "the change came through the feed"
    assert sum(h.calls for h in handles) <= seeding.SWEEP, "direct asks bounded by the sweep, not the list"
    assert handles[5].calls == 0, "the sweep takes the list from its end: ih5 came from the feed alone"
    assert s.account(st) == 12345
    assert s.account(s.statuses()) == 0, "a total that did not move credits nothing"


def test_a_reader_waiting_for_its_alerts_is_never_drained():
    session = SimpleNamespace(pops=0)

    def pop_alerts():
        session.pops += 1
        return [state_update_alert([])]
    session.pop_alerts = pop_alerts
    before = torrent_landed.state_update_count()
    with tt.reading():
        assert tt.drain_alerts(session) is False and session.pops == 0, \
            "a DHT answer or a rename confirmation someone waits for is theirs"
    assert tt.drain_alerts(session) is True and session.pops == 1
    assert torrent_landed.state_update_count() == before + 1, "routed whoever popped it"
    torrent_landed.take_state_updates()


def test_a_settled_collection_is_not_ensured_again_until_a_handle_leaves(isolated_config, tmp_path,
                                                                         fakes, monkeypatch):
    c = collections_mod.default_collection()
    con, control = db.connect(c), db.control()
    _published(con, tmp_path, 40)
    calls = []
    real = seeding.Seeder.ensure
    monkeypatch.setattr(seeding.Seeder, "ensure",
                        lambda self, col, e: (calls.append(e["info_hash"]), real(self, col, e))[1])
    seeding.tick([c], {c.name: con}, control, "running")
    assert len(calls) == 40
    calls.clear()
    seeding.tick([c], {c.name: con}, control, "running")
    assert calls == [], "every entry already served: the list is not walked"
    seeding.get_seeder().drop(["ih9"])
    seeding.tick([c], {c.name: con}, control, "running")
    assert len(calls) == 40 and "ih9" in seeding.get_seeder()._handles, "a handle left: walked again"


# ---- the real libtorrent feed ------------------------------------------------

def test_libtorrents_feed_reports_an_upload_with_no_direct_ask(tmp_path, isolated_config, monkeypatch):
    """SWEEP = 0: no handle is asked directly once reported, so the upload
    can only reach the UP bucket through `post_torrent_updates`."""
    lt = pytest.importorskip("libtorrent")
    from app.transfer import manager as tm
    from app.transfer.bucket import Priority
    from app.transfer.manager import Direction, get_manager

    settings = {"listen_interfaces": "127.0.0.1:0", "enable_dht": False, "enable_lsd": False,
                "enable_upnp": False, "enable_natpmp": False, "alert_mask": 0}
    monkeypatch.setattr(tt, "_session", None)
    monkeypatch.setattr(tt, "_session_lock", threading.Lock())
    monkeypatch.setattr(tt, "session_settings", lambda: dict(settings))
    monkeypatch.setattr(seeding, "_seeder", None)
    monkeypatch.setattr(seeding, "SWEEP", 0)
    monkeypatch.setattr(tm, "_manager", None, raising=False)
    from app.share import seeder as share_seeder
    monkeypatch.setattr(share_seeder, "wants_serving", lambda c: True)   # its file says share = true

    c = collections_mod.default_collection()
    root = tmp_path / "corpus" / "data"
    root.mkdir(parents=True)
    (root / "000.parquet").write_bytes(b"z" * 300_000)
    out = tmp_path / "feed.torrent"
    published = torrent_publish.publish_corpus(root, out, piece_size=16 * 1024)
    con, control = db.connect(c), db.control()
    seeding.record_published(con, {**published.as_catalog_entry(), "torrent_path": str(out), "root": str(root)})
    seeding.tick([c], {c.name: con}, control, "running")
    s = seeding.get_seeder()
    key = next(iter(s._handles))
    s.statuses()
    assert not s._unreported, "every handle answered once"
    before_count = torrent_landed.state_update_count()
    before = get_manager().bucket(Direction.UP).core.granted[Priority.SEEDING]

    leech = lt.session(settings)
    params = lt.add_torrent_params()
    params.ti = lt.torrent_info(str(out))
    params.save_path = str(tmp_path / "leech")
    h = leech.add_torrent(params)
    h.connect_peer(("127.0.0.1", tt.get_session().listen_port()))
    deadline = time.time() + 60
    while time.time() < deadline:
        s.account(s.statuses())
        if h.status().is_seeding and s._status[key].total_upload >= 300_000:
            break
        time.sleep(0.3)
    s.account(s.statuses())
    leech.remove_torrent(h)
    assert torrent_landed.state_update_count() > before_count, "libtorrent's answers arrived"
    assert s._status[key].total_upload >= 300_000
    assert get_manager().bucket(Direction.UP).core.granted[Priority.SEEDING] - before >= 300_000
    tt.shutdown_session()


def test_a_collection_not_shared_serves_no_corpus_torrent(isolated_config, tmp_path, fakes, monkeypatch):
    """The operator, 2026-12-17: the Network card seeded collections the
    Library card says are not shared — a corpus torrent of the retired
    `torrent publish` (no `member`) was seeded whatever `share` said. Share
    off: drained, its entry kept; on again: served again."""
    from app.share import seeder as share_seeder
    c = collections_mod.default_collection()
    con, control = db.connect(c), db.control()
    _published(con, tmp_path, 2)
    seeding.tick([c], {c.name: con}, control, "running")
    assert len(seeding.get_seeder().table()) == 2
    monkeypatch.setattr(share_seeder, "wants_serving", lambda c: False)
    seeding.tick([c], {c.name: con}, control, "running")
    seeder = seeding.get_seeder()
    assert seeder.draining(c.name) == 2 and not seeder._handles, "nothing new served, the transfers finish"
    assert len(seeding.read_published(con)) == 2, "the entries stay: sharing on again hashes nothing"
