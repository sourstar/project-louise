"""The acquisition engine is COMMON (operator, 2026-11-08: "The rag engine
must be common … No per exception spaghetti code"). An origin the transports
cannot list or fetch declares an `Inventory` and/or a `UnitFetcher` on its
spec (app/acquire/spec.py); the engine asks them and names no plugin.

- The guard: app/acquire/engine.py and the transports import no plugin's
  acquisition module and name no source id. The one path not yet moved is on
  the allow-list below with its reason; the list only shrinks.
- The protocols, end to end with fakes and no network: an Inventory's files
  are what a pass plans, its reports are logged with the collection, a
  `built_on_request` inventory is never asked a HEAD, and a UnitFetcher's
  unit is landed through the engine's one generic path."""
from __future__ import annotations

import ast
import re
from pathlib import Path

from app.store import db
from app.acquire import engine, specs
from app.acquire.spec import (AcquisitionSpec, ChecksumSource, DeltaSpec, Endpoint, Filter,
                              RemoteFile, Transport)
from tests.acquire.test_engine_transfer import _collection, _manager

ROOT = Path(__file__).resolve().parents[2]
COMMON = ("app/acquire/engine.py", "app/acquire/transport_https.py", "app/acquire/transport_ftp.py",
          "app/acquire/transport_rsync.py", "app/acquire/transport_hf_hub.py", "app/acquire/transports.py")

#: per-origin modules the common engine may still import, each with its reason
#: and the move that removes it (for the architecture session)
NOT_YET_MOVED = {
    "export_job": "Normattiva's on-request export (2026-10-13): a file built by an API job, adopted "
                  "when the update feed names nothing; to become a UnitFetcher once `fetch` can "
                  "answer 'adopted' and 'deferred' (it is live on the node: moved with a measured pass)",
}


def _imports(rel: str) -> set[str]:
    tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
    out: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and n.level >= 1:
            out |= {a.name for a in n.names} if not n.module else {n.module.split(".")[0]}
        elif isinstance(n, ast.Import):
            out |= {a.name.split(".")[-1] for a in n.names}
    return out


def test_the_common_engine_imports_no_origin_s_own_module():
    per_origin = {p.stem for p in (ROOT / "app" / "acquire").glob("*.py")} - {
        "__init__", "aimd", "backoff", "budget", "checksum", "fetch_settings", "claim", "engine", "mirrors", "seeding", "spec", "specs",
        "transports", "transport_https", "transport_ftp", "transport_rsync", "transport_hf_hub",
        "transport_torrent", "torrent_collection", "torrent_landed", "torrent_publish",
        "updatefiles", "zipdelta", "file_origin", "member_origin", "unit_origin",
        # the fetch hold at a period's cutoff (06 §6.2 record-date): common, by
        # the collection's cutoff rule (app/pack/cutoff.py), naming no origin
        "cutoff_hold"}
    for rel in COMMON:
        bad = (_imports(rel) & per_origin) - set(NOT_YET_MOVED)
        assert not bad, f"{rel} imports {sorted(bad)}: declare an Inventory/UnitFetcher on the spec instead"
    assert set(NOT_YET_MOVED) <= per_origin, "an allow-list entry whose module is gone: remove it"


def test_the_common_engine_names_no_source():
    names = set(specs.ACQUIRE_REGISTRY)
    for rel in COMMON:
        code = "\n".join(l for l in (ROOT / rel).read_text(encoding="utf-8").splitlines()
                         if not l.strip().startswith("#"))
        body = re.sub(r'"""[\s\S]*?"""', "", code)
        hits = sorted(n for n in names if re.search(rf"""["']{re.escape(n)}["']""", body))
        assert not hits, f"{rel} names {hits}: the engine reads what a spec declares, never its id"


class FakeInventory:
    built_on_request = True

    def __init__(self, files):
        self.files, self.asked, self._reports = files, [], ["one expression reported deleted"]

    def list(self, endpoint, spec, profile_filter):
        self.asked.append(profile_filter)
        return list(self.files)

    def reports(self):
        out, self._reports = self._reports, []
        return out


class FakeUnits:
    def __init__(self):
        self.fetched = []

    def handles(self, remote):
        return str(remote.remote or "").startswith("unit:")

    def fetch(self, endpoint, remote, dest):
        dest.parent.mkdir(parents=True, exist_ok=True)
        (dest.parent / "part.xml").write_bytes(b"<part/>")
        dest.write_bytes(b"<mark/>")                    # the completion mark, last
        self.fetched.append(remote.rel_path)
        return 14

    def refetch(self, spec, locator, base):
        raise NotImplementedError


def _spec(inventory, units=None) -> AcquisitionSpec:
    return AcquisitionSpec(
        source_id="fake", transport=Transport.HTTPS,
        endpoints=(Endpoint(transport=Transport.HTTPS, url="https://origin.invalid", max_conns=1),),
        layout="one-file-per-doc", checksums=ChecksumSource(kind="none"),
        delta=DeltaSpec(mode="full-resync"), profiles={"demo": Filter(include=("a/*",))},
        estimated_bytes={"demo": 1}, inventory=inventory, unit_fetcher=units)


def test_an_inventory_is_what_a_pass_plans_and_its_reports_are_said(tmp_path, monkeypatch):
    files = [RemoteFile(rel_path="a/1/mark.xml", remote="unit:1", mtime=1),
             RemoteFile(rel_path="b/2/mark.xml", remote="unit:2", mtime=1)]
    inv, units = FakeInventory(files), FakeUnits()
    spec = _spec(inv, units)
    _manager(workers=1)
    collection = _collection(tmp_path, plugin="fake")
    con = db.connect(collection)
    heads = []
    monkeypatch.setattr(engine.transport_https.HttpsTransport, "size_of",
                        lambda self, ep, f: heads.append(f) or None)
    out = engine.run_acquisition(con, collection, spec, "demo")
    assert inv.asked and inv.asked[0].include == ("a/*",), "asked for the profile's filter"
    assert units.fetched == ["a/1/mark.xml"], "the profile's file, through the unit fetcher"
    assert out["fetched"] == 1 and heads == [], "built on request: never a HEAD"
    assert (collection.corpus_dir / "a/1/part.xml").is_file()
    row = con.execute("SELECT fetch_done FROM fetch_files WHERE rel_path='a/1/mark.xml'").fetchone()
    assert row["fetch_done"] == 1
    logged = [r["message"] for r in con.execute("SELECT message FROM events")]
    assert any("reported deleted" in m for m in logged), "the inventory's report, said as an event"


# ---- a unit fetcher's prepare: a stop and a bulk that must be used first end the pass --------
# (review 2026-11-21, Q6 and Q7: an unreadable newer bulk was "not prepared", a warning, and the
# pass went on to the origin's per-unit API for everything; a stop never reached a long build)

class PreparingUnits(FakeUnits):
    def __init__(self, raises=None, on_prepare=None):
        super().__init__()
        self.raises, self.on_prepare = raises, on_prepare
        self.seen_stop, self.closed = "unbound", False

    def prepare(self, files, pending, collection, endpoint):
        from app.transfer.manager import current_handle
        handle = current_handle()
        self.seen_stop = getattr(handle, "stop", None) if handle is not None else "unbound"
        if self.on_prepare is not None:
            self.on_prepare()
        if self.raises is not None:
            raise self.raises
        return []

    def close(self):
        self.closed = True


def _pass(tmp_path, units, **kw):
    files = [RemoteFile(rel_path="a/1/mark.xml", remote="unit:1", mtime=1)]
    spec = _spec(FakeInventory(files), units)
    _manager(workers=1)
    collection = _collection(tmp_path, plugin="fake")
    con = db.connect(collection)
    return con, engine.run_acquisition(con, collection, spec, "demo", **kw)


def test_a_bulk_that_must_be_used_first_and_cannot_holds_the_pass_said_never_the_api(tmp_path):
    from app.acquire.spec import HeldBack
    why = "fake: the newer bulk does not read (LEG_MTD.zip: File is not a zip file); bulk first"
    units = PreparingUnits(raises=HeldBack(why))
    con, out = _pass(tmp_path, units)
    assert units.fetched == [] and out["fetched"] == 0 and out["stopped"] == why
    assert units.closed, "what prepare opened, let go"
    warned = [r["message"] for r in con.execute("SELECT message FROM events WHERE level='warn'")]
    assert why in warned
    assert con.execute("SELECT COUNT(*) FROM fetch_files").fetchone()[0] == 0, "nothing recorded against a file"


def test_a_stop_reaches_prepare_and_ends_the_pass_there(tmp_path):
    import threading
    from app.acquire.spec import TransferAborted
    stop = threading.Event()
    units = PreparingUnits(raises=TransferAborted("stopped at a chunk boundary"), on_prepare=stop.set)
    con, out = _pass(tmp_path, units, stop=stop)
    assert units.seen_stop is stop, "prepare runs under the pass's stop"
    assert units.fetched == [] and "chunk boundary" in out["stopped"]


def test_any_other_failure_of_prepare_still_leaves_the_pass_to_the_transport(tmp_path):
    units = PreparingUnits(raises=RuntimeError("an index that did not open"))
    con, out = _pass(tmp_path, units)
    assert units.fetched == ["a/1/mark.xml"] and out["fetched"] == 1


# ---- a held unit is adopted where its fetcher says held is current -------------------------
# (München, 2026-12-03: the Met's ledger restarted with its re-create, and objects already on
# disk were fetched again, ~700 every 10 minutes)

class HeldCurrentUnits(PreparingUnits):
    held_is_current = True

    def __init__(self, revised=()):
        super().__init__()
        self.revised = list(revised)

    def prepare(self, files, pending, collection, endpoint):
        return self.revised


def _held_pass(tmp_path, units):
    files = [RemoteFile(rel_path="a/1/mark.xml", remote="unit:1"),
             RemoteFile(rel_path="a/2/mark.xml", remote="unit:2"),
             RemoteFile(rel_path="a/3/mark.xml", remote="unit:3")]
    spec = _spec(FakeInventory(files), units)
    _manager(workers=1)
    collection = _collection(tmp_path, plugin="fake")
    for n in (1, 2):                                       # held, the ledger empty: a re-create
        p = collection.corpus_dir / f"a/{n}/mark.xml"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"<held/>")
    con = db.connect(collection)
    return con, engine.run_acquisition(con, collection, spec, "demo")


def test_a_held_unit_is_adopted_not_asked_again_and_a_revised_one_is_fetched(tmp_path):
    units = HeldCurrentUnits(revised=["a/2/mark.xml"])
    con, out = _held_pass(tmp_path, units)
    assert sorted(units.fetched) == ["a/2/mark.xml", "a/3/mark.xml"], \
        "1 held: adopted; 2 held and revised: fetched; 3 not held: fetched"
    done = [r[0] for r in con.execute("SELECT rel_path FROM fetch_files WHERE fetch_done=1 ORDER BY rel_path")]
    assert done == ["a/1/mark.xml", "a/2/mark.xml", "a/3/mark.xml"], "the adopted one recorded too"



def test_a_failed_prepare_adopts_nothing(tmp_path):
    """Architecture's review of #1323, B5: where a held unit is current unless
    `prepare` names it revised, a `prepare` that raises (a full disk) named
    nothing — every held unit was adopted, a revised one recorded stale."""
    import errno

    class Failing(HeldCurrentUnits):
        def prepare(self, files, pending, collection, endpoint):
            raise OSError(errno.ENOSPC, "No space left on device")
    units = Failing()
    con, out = _held_pass(tmp_path, units)
    assert sorted(units.fetched) == ["a/1/mark.xml", "a/2/mark.xml", "a/3/mark.xml"], "nothing adopted"
    assert out["adopted"] == 0

def test_without_held_is_current_a_held_unit_is_the_fetchers_to_judge(tmp_path):
    units = PreparingUnits()
    con, out = _held_pass(tmp_path, units)
    assert sorted(units.fetched) == ["a/1/mark.xml", "a/2/mark.xml", "a/3/mark.xml"], "as before (Cellar)"


def test_a_held_unit_is_adopted_before_the_origin_s_slot_and_its_pace(tmp_path, monkeypatch):
    """München, 2026-12-04: the Met's held objects were adopted one every
    2.0 s — each took the origin's slot and waited out its `min_interval_s`
    first, asking nothing. A held unit takes no slot; the two fetched do."""
    from app.transfer import pool
    taken = []
    real = pool.acquire_endpoint_slot

    def counted(*a, **k):
        taken.append(1)
        return real(*a, **k)
    monkeypatch.setattr(pool, "acquire_endpoint_slot", counted)
    units = HeldCurrentUnits(revised=["a/2/mark.xml"])
    _con, out = _held_pass(tmp_path, units)
    assert sorted(units.fetched) == ["a/2/mark.xml", "a/3/mark.xml"] and out["adopted"] == 1
    assert len(taken) == 2, "the adopted unit took no slot, so it paid no pace"


def test_no_held_unit_waits_behind_a_unit_that_asks_the_origin(tmp_path, monkeypatch):
    """München, 2026-12-04: after a first burst the Met adopted ~150 held
    units a minute — 2,775 adopted, 45 fetched in 18.9 min — because every
    pool thread was soon held by a unit asking the origin, and a held unit
    was adopted only when one let go (~62 per fetch). COST: when the origin
    is first asked, every held unit is already adopted, whatever the order
    of the listing and with a pool of two; one whose bytes do not verify is
    fetched, once."""
    from app.acquire import checksum
    n_held = 40
    files = [RemoteFile(rel_path=f"a/{n}/mark.xml", remote=f"unit:{n}") for n in range(n_held + 3)]
    adopted_when_asked: list[int] = []
    adopted: list[str] = []
    real = engine._adopt_one_file

    def counting(f, collection, spec):
        r = real(f, collection, spec)
        if r is not None:
            adopted.append(f.rel_path)
        return r
    monkeypatch.setattr(engine, "_adopt_one_file", counting)

    class Asked(HeldCurrentUnits):
        def fetch(self, endpoint, remote, dest):
            adopted_when_asked.append(len(adopted))
            return super().fetch(endpoint, remote, dest)
    units = Asked()
    spec = _spec(FakeInventory(files), units)
    _manager(workers=2)
    collection = _collection(tmp_path, plugin="fake")
    for n in range(2, n_held + 3):                         # 0 and 1, first listed: not held
        p = collection.corpus_dir / f"a/{n}/mark.xml"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"<held/>")
    bad = f"a/{n_held + 2}/mark.xml"
    real_verify = checksum.digest_and_verify

    def verify(path, checksums):
        if str(path).endswith(bad) and Path(path).read_bytes() == b"<held/>":
            raise ValueError("does not verify")
        return real_verify(path, checksums)
    monkeypatch.setattr(checksum, "digest_and_verify", verify)
    con = db.connect(collection)
    out = engine.run_acquisition(con, collection, spec, "demo")
    assert sorted(units.fetched) == sorted(["a/0/mark.xml", "a/1/mark.xml", bad]), "each asked once"
    assert out["adopted"] == n_held and len(adopted) == n_held
    assert adopted_when_asked and min(adopted_when_asked) == n_held, \
        f"the origin was asked before every held unit was adopted: {adopted_when_asked}"
    assert con.execute("SELECT COUNT(*) FROM fetch_files WHERE fetch_done=1").fetchone()[0] == n_held + 3


def test_a_pass_says_how_far_it_is_adopted_apart_from_fetched(tmp_path, monkeypatch):
    """München, 2026-12-04: 36 minutes of the Met's pass said nothing after
    its listing."""
    monkeypatch.setattr(engine, "PASS_PROGRESS_S", 0.0)
    con, _out = _held_pass(tmp_path, HeldCurrentUnits(revised=["a/2/mark.xml"]))
    said = [r["message"] for r in con.execute("SELECT message FROM events") if r["message"].startswith("pass: ")]
    assert said and said[-1] == "pass: 3 of 3 planned — 1 adopted from disk (nothing asked), 2 fetched, 0 failed"


def test_the_planning_says_what_it_took(tmp_path):
    """2026-12-04, the Met: 9.5 minutes between its listing and its pool, said
    by nothing. The per-file checks and the fetcher's preparation, timed apart."""
    con, _out = _held_pass(tmp_path, HeldCurrentUnits(revised=["a/1/mark.xml"]))
    said = [r["message"] for r in con.execute("SELECT message FROM events") if r["message"].startswith("planned: ")]
    assert len(said) == 1, said
    assert said[0].startswith("planned: 3 listed — 3 to fetch (1 revised by the origin), 0 waiting out a "
                              "backoff, 0 current; the per-file checks "), said[0]
    assert ", the fetcher's preparation " in said[0] and said[0].endswith(" s")


class UnservedUnits(HeldCurrentUnits):
    """A fetcher whose origin said it does not serve some units (the Met's
    404s, spec.UnitFetcher `unserved`; the operator, 2026-12-05)."""

    def __init__(self, unserved=(), revised=(), fails=False):
        super().__init__(revised=revised)
        self.not_served, self.fails, self.asked_with = list(unserved), fails, []

    def unserved(self, files, collection):
        self.asked_with.append(sorted(f.rel_path for f in files))
        if self.fails:
            raise OSError("the ledger does not read")
        return set(self.not_served)


def test_what_the_origin_does_not_serve_is_left_out_of_the_pass_and_counted(tmp_path):
    units = UnservedUnits(unserved=["a/3/mark.xml"])
    con, _out = _held_pass(tmp_path, units)
    assert units.asked_with == [["a/1/mark.xml", "a/2/mark.xml", "a/3/mark.xml"]], \
        "asked once, after prepare, of the pending units (the held ones too: no ledger row yet)"
    assert sorted(units.fetched) == [], "1 and 2 held and current: adopted; 3 not served: not asked"
    assert con.execute("SELECT COUNT(*) FROM fetch_files WHERE rel_path='a/3/mark.xml'").fetchone()[0] == 0
    said = [r["message"] for r in con.execute("SELECT message FROM events") if r["message"].startswith("planned: ")]
    assert said[0].startswith("planned: 3 listed — 2 to fetch (0 revised by the origin), 0 waiting out a "
                              "backoff, 1 the origin does not serve (asked again when its bulk shows them "
                              "changed), 0 current; "), said[0]


def test_a_unit_prepare_names_revised_is_fetched_whatever_unserved_answers(tmp_path):
    units = UnservedUnits(unserved=["a/2/mark.xml", "a/3/mark.xml"], revised=["a/2/mark.xml"])
    _con, _out = _held_pass(tmp_path, units)
    assert sorted(units.fetched) == ["a/2/mark.xml"]


def test_an_unserved_hook_that_fails_asks_every_unit_and_says_so(tmp_path):
    units = UnservedUnits(unserved=["a/3/mark.xml"], fails=True)
    con, _out = _held_pass(tmp_path, units)
    assert sorted(units.fetched) == ["a/3/mark.xml"], "the safe side: asked"
    assert any("what the origin does not serve not read: OSError" in r["message"]
               for r in con.execute("SELECT message FROM events"))
