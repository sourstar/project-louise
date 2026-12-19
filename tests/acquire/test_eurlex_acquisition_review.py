"""The EUR-Lex acquisition defects of the review of 2026-11-21 (Q1-Q8,
docs/notes/eurlex-review-2026-11-21.md), each reproduced by the reviewer
before it was fixed. The engine's own (Q3) is in test_fetch_backoff.py and
test_common_engine.py, on a generic spec."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.acquire import cellar, eurlex_dump, work_trees
from app.acquire.spec import Filter, RemoteFile
from app.plugins.eurlex import from_tree, rdf
from tests.acquire.test_cellar import _spec, _years, listing_cache, mock, no_wait  # noqa: F401
from tests.acquire.test_eurlex_dump import FORMEX, MTD, _items, serial  # noqa: F401


# ---- Q1: a kept tree older than the listing's date is never landed as current ----------------

_MANIF = b'rdf:about="http://publications.europa.eu/resource/cellar/81716b12-9c7b-4b5f-ba41-ddd13747a029.0005.04">'
_WAS = b"2016-10-26T10:18:11.971+02:00"


def _trees() -> tuple[bytes, bytes]:
    """The work's tree as Cellar served it at 13:00, and as it serves it
    after its Italian Formex manifestation was replaced at 15:38."""
    old = (FORMEX[2] / MTD).read_bytes()
    j = old.index(_WAS, old.index(_MANIF))
    return old, old[:j] + b"2026-11-19T15:38:00.000+01:00" + old[j + len(_WAS):]


def _served(monkeypatch, new: bytes) -> list[str]:
    old = _trees()[0]
    items = _items(FORMEX[2])
    names = {it.uri: it.name for f in from_tree.notice(rdf.scope(rdf.read(old), "ITA"), "ITA", FORMEX[0]).items.values()
             for it in f}
    asked: list[str] = []

    def get(client, url, headers, what, *, charge, ok=(200,), follow=True, **kw):
        asked.append(what)
        body = new if headers.get("Accept") == cellar.RDF_ACCEPT else items[names[url]]
        return httpx.Response(200, content=body, request=httpx.Request("GET", url))
    monkeypatch.setattr(cellar, "_get", get)
    return asked


def test_a_kept_tree_older_than_the_listing_is_asked_of_cellar_again(tmp_path, monkeypatch):
    """13:00: a unit of the work had Cellar's tree, kept 6 h. 16:00: the
    listing dates the Italian unit 15:38. The kept tree dated it 2016: it
    landed, and the engine recorded `remote_mtime=15:38, fetch_done=1` —
    no later pass would fetch it again."""
    old, new = _trees()
    celex = FORMEX[0]
    assert from_tree.notice(rdf.scope(rdf.read(new), "ITA"), "ITA", celex).modified.startswith("2026-11-19")
    asked = _served(monkeypatch, new)
    corpus = tmp_path / "corpus"
    recent = work_trees.RecentTrees(tmp_path / "recent")
    monkeypatch.setattr(work_trees, "recent_for", lambda root: recent)
    recent.get(celex, lambda: old)
    rel = cellar.rel_path("it", celex)
    remote = RemoteFile(rel_path=rel, mtime=cellar._epoch("2026-11-19T15:38:00+01:00"),
                        remote=cellar.encode(celex, "it"))
    cellar.TREE_UNITS.fetch(SimpleNamespace(url="https://cellar.test"), remote, corpus / rel)
    held = from_tree.notice(rdf.loads((corpus / rel).read_bytes()), "ITA", celex)
    assert cellar._epoch(held.modified) >= remote.mtime, "the unit held is as recent as the listing says"
    assert sum("non-inferred tree" in a for a in asked) == 1, "the stale kept tree asked of Cellar again"
    assert recent.get(celex, lambda: pytest.fail("kept anew"))[0] == new, "Cellar's answer kept"


def test_a_kept_tree_as_recent_as_the_listing_still_serves_without_a_request(tmp_path, monkeypatch):
    old, new = _trees()
    celex = FORMEX[0]
    asked = _served(monkeypatch, new)
    recent = work_trees.RecentTrees(tmp_path / "recent")
    recent.get(celex, lambda: new)
    when = cellar._epoch("2026-11-19T15:38:00+01:00")
    got = cellar.fetch_unit_from_tree("https://cellar.test", celex, "it", tmp_path / "u", client=object(),
                                      trees=recent, listed_mtime=when)
    assert got.tree_from == "kept" and not any("non-inferred tree" in a for a in asked)
    # the dump's incomplete list states no date: the window alone, as before
    recent2 = work_trees.RecentTrees(tmp_path / "recent2")
    recent2.get(celex, lambda: old)
    got = cellar.fetch_unit_from_tree("https://cellar.test", celex, "it", tmp_path / "v", client=object(),
                                      trees=recent2, listed_mtime=None)
    assert got.tree_from == "kept"


# ---- Q4: the incomplete record is locked across processes -------------------------------------

def _marker(corpus: str, n: int, start) -> None:
    start.wait()
    for i in range(n):
        eurlex_dump.mark_fetched(Path(corpus), "it", f"32000R{i:05d}")


def _builder(corpus: str, n: int, start) -> None:
    import time
    start.wait()
    for k in range(n):
        eurlex_dump._record_incomplete(Path(corpus), {"fr": {f"32001R{j:05d}": "true" for j in range(k + 1)}})
        time.sleep(0.01)


def test_the_cli_build_and_the_worker_lose_none_of_each_other_s_marks(tmp_path):
    """The CLI build (`louise dev eurlex-dump`) records its languages while
    the worker marks the units Cellar gave: a lock per PROCESS lost marks
    (reproduced: 298 of 300 fetched marks kept, the build's 33 of 40)."""
    import json
    import multiprocessing
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    n = 300
    base = {"it": {f"32000R{i:05d}": {"in_force": "true", "reform": True, "tried": None} for i in range(n)}}
    for j in range(2000):
        base["it"][f"39999R{j:05d}"] = {"in_force": "true", "tried": None}
    (corpus / eurlex_dump.INCOMPLETE).write_text(json.dumps(base))
    ctx = multiprocessing.get_context("spawn")
    start = ctx.Event()
    a = ctx.Process(target=_marker, args=(str(corpus), n, start))
    b = ctx.Process(target=_builder, args=(str(corpus), 40, start))
    a.start()
    b.start()
    start.set()
    a.join(120)
    b.join(120)
    assert (a.exitcode, b.exitcode) == (0, 0)
    got = eurlex_dump.incomplete(corpus)
    fetched = sum(1 for i in range(n) if (got["it"].get(f"32000R{i:05d}") or {}).get("fetched"))
    assert (fetched, len(got.get("fr") or {})) == (n, 40)


# ---- Q5: a mark and a listing cost per unit of work, not per record size ---------------------

def _record(corpus: Path, n_per_lang: int = 10_000) -> dict:
    import json
    corpus.mkdir(parents=True, exist_ok=True)
    rec = {lang: {f"3{2000 + i % 25}R{i:05d}": {"in_force": "true", "reform": True, "tried": None}
                  for i in range(n_per_lang)} for lang in cellar.held_languages(SimpleNamespace(slices=None))}
    (corpus / eurlex_dump.INCOMPLETE).write_text(json.dumps(rec, sort_keys=True))
    return rec


def test_a_mark_appends_a_line_and_never_rewrites_the_record(tmp_path):
    """Reproduced: 15.6 MiB at 240k entries rewritten per unit, 379 ms under
    the lock (measured here 426 ms; after, 0.10 ms)."""
    import time
    corpus = tmp_path / "corpus"
    rec = _record(corpus)
    path = corpus / eurlex_dump.INCOMPLETE
    before = eurlex_dump._sig(path)
    assert before[2] > 15 << 20
    keys = [(l, c) for l in sorted(rec) for c in list(rec[l])[:20]]
    # the cost is measured in this process's CPU time, not the wall clock: the defect was
    # CPU (a 15.6 MiB JSON re-serialised per mark, ~400 ms), and wall time is the node's
    # load (76.5 ms a mark in the deploy's run beside the live worker and a Go build, load
    # average 27; 2.4-2.7 s for the whole test alone — München, 2026-11-27)
    t0 = time.process_time()
    for l, c in keys:
        eurlex_dump.mark_fetched(corpus, l, c)
    eurlex_dump.mark_tried(corpus, *keys[-1], "cellar: 404 to the tree")
    per = (time.process_time() - t0) / len(keys)
    assert eurlex_dump._sig(path) == before, "the record is not rewritten by a mark"
    assert (corpus / eurlex_dump.MARKS).stat().st_size < 120 * (len(keys) + 2), "a line a mark"
    assert per < 0.02, f"{per * 1000:.1f} ms of CPU a mark"
    got = eurlex_dump.incomplete(corpus)
    assert all(got[l][c]["fetched"] for l, c in keys) and got[keys[-1][0]][keys[-1][1]]["tried"]
    assert sum(1 for u in got.values() for e in u.values() if e.get("fetched")) == len(keys)


def test_the_marks_are_folded_once_they_outgrow_the_record_and_a_stale_file_is_void(tmp_path, monkeypatch):
    import json
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / eurlex_dump.INCOMPLETE).write_text(json.dumps(
        {"it": {f"32000R{i:05d}": {"in_force": "true", "tried": None} for i in range(50)}}))
    monkeypatch.setattr(eurlex_dump, "FOLD_MIN", 0)
    size = (corpus / eurlex_dump.INCOMPLETE).stat().st_size
    for i in range(50):
        eurlex_dump.mark_fetched(corpus, "it", f"32000R{i:05d}")
        if not (corpus / eurlex_dump.MARKS).exists():
            break
    assert i < 49 and not (corpus / eurlex_dump.MARKS).exists(), "folded once larger than the record"
    folded = json.loads((corpus / eurlex_dump.INCOMPLETE).read_text())
    assert all(folded["it"][f"32000R{k:05d}"]["fetched"] for k in range(i + 1)) and size
    # marks written against a record a build has since replaced (a crash between
    # the record's write and the marks' removal) are never read again
    eurlex_dump.mark_tried(corpus, "it", "32000R00049", "a verdict")
    stale = (corpus / eurlex_dump.MARKS).read_bytes()
    eurlex_dump._record_incomplete(corpus, {"it": {"32000R00049": "true"}})
    (corpus / eurlex_dump.MARKS).write_bytes(stale)
    assert eurlex_dump.incomplete(corpus)["it"]["32000R00049"]["tried"] == "a verdict", "kept by the build"
    eurlex_dump._record_incomplete(corpus, {"it": {"32000R00049": "true", "32000R00001": "true"}})
    (corpus / eurlex_dump.MARKS).write_bytes(stale.replace(b"00049", b"00001"))
    assert not eurlex_dump.incomplete(corpus)["it"]["32000R00001"].get("tried"), "a stale marks file is void"


def _reform_corpus(tmp_path) -> tuple[Path, Path]:
    """A unit held as XHTML whose tree lists a Formex package the dump lacks:
    recorded by the build to re-form (test_eurlex_package.py)."""
    from tests.test_eurlex_package import _held_as_xhtml, _packaged_dump
    corpus = tmp_path / "corpus"
    unit = _held_as_xhtml(corpus)
    got = eurlex_dump.build(_packaged_dump(tmp_path / "dump", with_package=False), corpus, ["it"],
                            log=lambda m: None)["it"]
    assert got["package-not-in-dump"] == 1
    return corpus, unit


def _no_reads(monkeypatch) -> list[str]:
    """Every read of a held unit's tree or wrapper, counted."""
    from app.plugins.eurlex import from_tree as ft
    read: list[str] = []
    notice, named = ft.notice, eurlex_dump.held_not_its_name
    monkeypatch.setattr(ft, "notice", lambda *a, **k: read.append("tree") or notice(*a, **k))
    monkeypatch.setattr(eurlex_dump, "held_not_its_name", lambda *a: read.append("wrapper") or named(*a))
    return read


def test_a_held_unit_to_re_form_is_judged_by_a_stat_not_read_every_listing(tmp_path, serial, monkeypatch):  # noqa: F811
    """Reproduced: every listing read and parsed every held re-form unit's
    tree and wrapper (0.9 ms an entry, ~3.5 min at 232k; measured here
    1.2-1.4 ms, after 7-8 us)."""
    from tests.test_eurlex_package import PKG, _package
    corpus, unit = _reform_corpus(tmp_path)
    entry = eurlex_dump.incomplete(corpus)["it"][FORMEX[0]]
    assert entry["lacks"] == [PKG] and entry["held"] == eurlex_dump._sig(unit / rdf.TREE_FILE)
    read = _no_reads(monkeypatch)
    for _ in range(3):
        assert [c for _l, c, _f in eurlex_dump.incomplete_due(corpus, {"it"})] == [FORMEX[0]]
    assert read == [], "as the build found it: nothing read"
    (unit / PKG).write_bytes(_package())
    assert eurlex_dump.incomplete_due(corpus, {"it"}) == [], "held whole now: judged from its files"
    assert read and set(read) <= {"tree", "wrapper"}
    read.clear()
    assert eurlex_dump.incomplete_due(corpus, {"it"}) == [] and read == [], "judged once: a stat again"


def test_an_entry_recorded_before_its_state_was_is_judged_once(tmp_path, monkeypatch):
    import json
    from tests.test_eurlex_package import _held_as_xhtml
    corpus = tmp_path / "corpus"
    _held_as_xhtml(corpus)
    (corpus / eurlex_dump.INCOMPLETE).write_text(json.dumps(
        {"it": {FORMEX[0]: {"in_force": "true", "reform": True, "tried": None}}}))
    read = _no_reads(monkeypatch)
    assert len(eurlex_dump.incomplete_due(corpus, {"it"})) == 1 and read
    read.clear()
    assert len(eurlex_dump.incomplete_due(corpus, {"it"})) == 1 and read == []


# ---- Q2: a due unit failing as an episode never starves the complete listing ------------------

def _incomplete_corpus(tmp_path) -> Path:
    """A dump build that left 31972R1473 (it) incomplete: its Formex body missing."""
    from tests.acquire.test_eurlex_dump import _dump
    corpus = tmp_path / "corpus"
    eurlex_dump.build(_dump(tmp_path / "dump", drop="L_1972160IT.01000101.xml"), corpus, ["it"],
                      log=lambda m: None)
    return corpus


def test_a_due_unit_failing_as_an_episode_never_starves_the_complete_listing(tmp_path, serial, mock,  # noqa: F811
                                                                             monkeypatch):
    """Reproduced: Cellar answering 500 on the one unit the dump lacked
    (`_get`'s attempts spent: an episode, no verdict) — 50 passes, the due
    list every time, the complete listing (every new act) never once."""
    _years(monkeypatch)
    corpus = _incomplete_corpus(tmp_path)

    def five_hundred(*a, **kw):
        raise cellar.TransportError("cellar: 500 to L_1972160IT.01000101.xml of 31972R1473 (ITA) after 5 "
                                    "attempts (connection timed out: deferred to the next round)")
    monkeypatch.setattr(cellar, "fetch_unit_from_tree", five_hundred)
    spec = _spec(mock)
    inv = cellar.TreeInventory(corpus, "eurlex5")
    monkeypatch.setattr(inv, "_say", lambda m: None)
    ep = SimpleNamespace(url="https://cellar.test")
    listed_at = None
    for k in range(50):
        for f in inv.list(spec.endpoints[0], spec, Filter(include=("lang=it/*", "lang=fr/*"))):
            with pytest.raises(cellar.TransportError):
                cellar.TREE_UNITS.fetch(ep, f, corpus / f.rel_path)
        if mock.queries():
            listed_at = k
            break
    assert listed_at == 1, "the pass after the episode lists"
    entry = eurlex_dump.incomplete(corpus)["it"][FORMEX[0]]
    assert entry["deferred"]["n"] == 1 and not entry.get("tried"), "an episode is no verdict"
    at = entry["deferred"]["at"]
    # due again once the engine's wait for a first failure (60 s) is out, and longer after the next
    assert eurlex_dump.incomplete_due(corpus, ("it",), now=at + 59) == []
    assert eurlex_dump.incomplete_due(corpus, ("it",), now=at + 60) == [("it", FORMEX[0], "true")]
    due = RemoteFile(rel_path=cellar.rel_path("it", FORMEX[0]), mtime=None, remote=cellar.encode(FORMEX[0], "it"))
    with pytest.raises(cellar.TransportError):
        cellar.TREE_UNITS.fetch(ep, due, corpus / due.rel_path)
    entry = eurlex_dump.incomplete(corpus)["it"][FORMEX[0]]
    assert entry["deferred"]["n"] == 2
    assert eurlex_dump.incomplete_due(corpus, ("it",), now=entry["deferred"]["at"] + 299) == []
    assert eurlex_dump.incomplete_due(corpus, ("it",), now=entry["deferred"]["at"] + 300)


def test_a_stop_on_a_due_unit_is_neither_a_verdict_nor_an_episode(tmp_path, serial, monkeypatch):  # noqa: F811
    from app.acquire.spec import TransferAborted
    corpus = _incomplete_corpus(tmp_path)

    def stopped(*a, **kw):
        raise TransferAborted("cellar: stopped between requests")
    monkeypatch.setattr(cellar, "fetch_unit_from_tree", stopped)
    due = RemoteFile(rel_path=cellar.rel_path("it", FORMEX[0]), mtime=None, remote=cellar.encode(FORMEX[0], "it"))
    with pytest.raises(TransferAborted):
        cellar.TREE_UNITS.fetch(SimpleNamespace(url="https://cellar.test"), due, corpus / due.rel_path)
    assert eurlex_dump.incomplete_due(corpus, ("it",)) == [("it", FORMEX[0], "true")], "due at once"


# ---- Q8: a NEWER dump records its incomplete units afresh -------------------------------------

def _dated_dump(base: Path, created: str, **kw) -> Path:
    import json
    from tests.acquire.test_eurlex_dump import _dump
    got = _dump(base, **kw)
    (got / "datadump-it" / "datadump.json").write_text(json.dumps({"language": "it", "created": created}))
    return got


def test_a_newer_dump_clears_tried_and_fetched_for_the_units_it_records_again(tmp_path, serial):  # noqa: F811
    """Reproduced: `tried` and `fetched` kept through a newer dump's build,
    so a unit Cellar failed (or gave) once was never asked first again, as
    "until a newer dump" and "records it afresh" promise."""
    corpus = tmp_path / "corpus"
    drop = "L_1972160IT.01000101.xml"
    eurlex_dump.build(_dated_dump(tmp_path / "d1", "2026-11-15T01:00:00+01:00", drop=drop), corpus, ["it"],
                      log=lambda m: None)
    eurlex_dump.mark_tried(corpus, "it", FORMEX[0], "cellar: the tree names no item")
    eurlex_dump.mark_deferred(corpus, "it", FORMEX[0], "cellar: 503 to the tree")
    assert eurlex_dump.incomplete_due(corpus, ("it",)) == []
    # the same dump again: the verdict kept (test_eurlex_phase2)
    eurlex_dump.build(_dated_dump(tmp_path / "d2", "2026-11-15T01:00:00+01:00", drop=drop), corpus, ["it"],
                      log=lambda m: None)
    assert eurlex_dump.incomplete(corpus)["it"][FORMEX[0]]["tried"]
    eurlex_dump._LANGS.clear()
    eurlex_dump._MTDS.clear()
    got = eurlex_dump.build_newer(_dated_dump(tmp_path / "d3", "2026-11-22T01:00:00+01:00", drop=drop), corpus,
                                  ["it"], log=lambda m: None)
    assert got["it"]["incomplete"] == 1
    entry = eurlex_dump.incomplete(corpus)["it"][FORMEX[0]]
    assert not entry.get("tried") and not entry.get("fetched") and not entry.get("deferred"), entry
    assert eurlex_dump.incomplete_due(corpus, ("it",)) == [("it", FORMEX[0], "true")], "asked first again"
    eurlex_dump.mark_fetched(corpus, "it", FORMEX[0])
    eurlex_dump._LANGS.clear()
    eurlex_dump._MTDS.clear()
    eurlex_dump.build_newer(_dated_dump(tmp_path / "d4", "2026-11-29T01:00:00+01:00", drop=drop), corpus,
                            ["it"], log=lambda m: None)
    assert not eurlex_dump.incomplete(corpus)["it"][FORMEX[0]].get("fetched"), "fetched cleared too"


# ---- Q6: an unreadable bulk holds the pass back; never the API, never a language stamped -------

def _coll(corpus: Path):
    return SimpleNamespace(name="eurlex5", corpus_dir=corpus, slices=None,
                           codex=SimpleNamespace(parser=SimpleNamespace(version=5)))


def _cut(p: Path) -> None:
    p.write_bytes(p.read_bytes()[: p.stat().st_size // 2])         # still being copied


def test_a_newer_dump_whose_mtd_does_not_open_holds_the_pass_back(tmp_path, serial, monkeypatch):  # noqa: F811
    """Reproduced: `works()` raised into prepare, the engine logged "bulk
    transport not prepared" and asked Cellar for every pending unit."""
    from app.acquire import datadump
    from app.acquire.spec import HeldBack
    from tests.acquire.test_eurlex_dump import _dump
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    eurlex_dump._stamp(corpus, {"it": "2026-10-01T01:00:00+01:00"})
    dump = _dump(tmp_path / "dump")
    for p in dump.rglob("*MTD*.zip"):
        _cut(p)
    monkeypatch.setattr(datadump, "_DUMPS", datadump.Dumps(dump))
    pending = [RemoteFile(rel_path=cellar.rel_path("it", FORMEX[0]), remote=cellar.encode(FORMEX[0], "it"), mtime=1)]
    with pytest.raises(HeldBack, match="LEG_MTD.zip does not read.*bulk first"):
        cellar.TREE_UNITS.prepare(pending, pending, _coll(corpus), None)
    assert eurlex_dump.stamp(corpus) == {"it": "2026-10-01T01:00:00+01:00"}, "not stamped"


def test_any_failure_of_a_newer_dump_s_build_holds_the_pass_back(tmp_path, serial, monkeypatch):  # noqa: F811
    from app.acquire import datadump
    from app.acquire.spec import HeldBack
    from tests.acquire.test_eurlex_dump import _dump
    monkeypatch.setattr(datadump, "_DUMPS", datadump.Dumps(_dump(tmp_path / "dump")))
    monkeypatch.setattr(eurlex_dump, "build_newer", lambda *a, **k: (_ for _ in ()).throw(KeyError("uuid")))
    pending = [RemoteFile(rel_path=cellar.rel_path("it", FORMEX[0]), remote=cellar.encode(FORMEX[0], "it"), mtime=1)]
    with pytest.raises(HeldBack, match="eurlex5: a newer Data Dump of it was not built.*KeyError"):
        cellar.TREE_UNITS.prepare(pending, pending, _coll(tmp_path / "corpus"), None)


def test_an_item_zip_that_does_not_open_stops_the_build_and_stamps_nothing(tmp_path, serial):  # noqa: F811
    """Reproduced: LangZips skipped it ("left to the API"), its units were
    counted not-in-language — never recorded for the API either — and the
    language was stamped built from that dump."""
    from tests.acquire.test_eurlex_dump import _dump
    corpus = tmp_path / "corpus"
    dump = _dump(tmp_path / "dump")
    _cut(dump / "datadump-it" / "LEG_IT_HTML.zip")
    with pytest.raises(eurlex_dump.BulkUnreadable, match="LEG_IT_HTML.zip does not read"):
        eurlex_dump.build(dump, corpus, ["it"], log=lambda m: None)
    assert eurlex_dump.stamp(corpus) == {} and eurlex_dump.incomplete(corpus) == {}
    assert eurlex_dump.packages_read(corpus) == set()


def _bad_crc(path: Path) -> str:
    """The first member of the zip at `path` corrupted in place: the zip
    opens, that member's CRC-32 no longer matches. Its name."""
    import zipfile
    with zipfile.ZipFile(path) as z:
        info = z.infolist()[0]
    data = bytearray(path.read_bytes())
    data[info.header_offset + 30 + len(info.filename.encode()) + len(info.extra) + 10] ^= 0xFF
    path.write_bytes(bytes(data))
    return info.filename


def test_a_member_that_does_not_read_is_that_unit_s_the_api_s_and_the_build_completes(tmp_path, serial,  # noqa: F811
                                                                                     monkeypatch):
    """Coordinator, 2026-11-21 (Q6 follow-up): a member whose read fails
    inside a zip that opens is a fact about ITS unit — the bulk cannot give
    it — not about the bulk: holding the pass for it stalled EUR-Lex on
    every pass for one corrupt member. The build goes on, the unit is
    recorded for Cellar with the reason, the language is stamped."""
    from app.acquire import datadump
    from tests.acquire.test_eurlex_dump import HTML, _dump
    from app.plugins.eurlex import source as src
    corpus = tmp_path / "corpus"
    dump = _dump(tmp_path / "dump")
    member = _bad_crc(dump / "datadump-it" / "LEG_IT_HTML.zip")
    assert member.startswith(HTML[1])
    got = eurlex_dump.build(dump, corpus, ["it"], log=lambda m: None)["it"]
    assert got["built"] == 1 and got["member-unreadable"] == 1 and got["incomplete"] == 1, got
    assert (corpus / src.unit_rel("it", FORMEX[0]) / rdf.TREE_FILE).is_file(), "the other units landed"
    assert not (corpus / src.unit_rel("it", HTML[0])).exists()
    assert eurlex_dump.stamp(corpus) == {"it": "2026-11-15T01:00:00+01:00"}, "the language built, as usual"
    why = eurlex_dump.incomplete(corpus)["it"][HTML[0]]["why"]
    assert "LEG_IT_HTML.zip" in why and member in why and "CRC" in why, why
    assert ("it", HTML[0], "true") in eurlex_dump.incomplete_due(corpus, ("it",)), "offered to Cellar"
    # the pass is not held back: a newer dump with that member corrupt builds and returns
    eurlex_dump._stamp(corpus, {"it": "2026-11-01T01:00:00+01:00"})
    eurlex_dump._LANGS.clear()
    eurlex_dump._MTDS.clear()
    monkeypatch.setattr(datadump, "_DUMPS", datadump.Dumps(dump))
    pending = [RemoteFile(rel_path=cellar.rel_path("it", HTML[0]), remote=cellar.encode(HTML[0], "it"), mtime=1)]
    assert cellar.TREE_UNITS.prepare(pending, pending, _coll(corpus), None) == []
    assert eurlex_dump.stamp(corpus) == {"it": "2026-11-15T01:00:00+01:00"}


def test_one_work_s_tree_that_does_not_read_in_an_mtd_that_opens_is_counted_and_the_build_completes(
        tmp_path, serial):  # noqa: F811
    """Its CELEX is inside the tree that does not read, so it cannot be
    recorded by unit: counted as a tree that does not parse is, its units the
    listing's; the build is not held back for it."""
    from tests.acquire.test_eurlex_dump import _dump
    corpus = tmp_path / "corpus"
    dump = _dump(tmp_path / "dump")
    assert _bad_crc(dump / "datadump-it" / "LEG_MTD.zip").startswith(FORMEX[1])     # the Formex act's tree
    got = eurlex_dump.build(dump, corpus, ["it"], log=lambda m: None)["it"]
    assert (got["mtd-member-unreadable"], got["built"]) == (1, 1), got
    assert eurlex_dump.stamp(corpus) == {"it": "2026-11-15T01:00:00+01:00"}


# ---- a dump folder whose datadump.json does not read is never skipped silently ------------------
# (coordinator, 2026-11-21: Dumps._scan printed it and went on; a worker's pass said nothing)

def _two_dumps(tmp_path, *, unreadable_newest: bool) -> tuple[Path, Path, Path]:
    import os
    from tests.acquire.test_eurlex_dump import _dump
    base = _dump(tmp_path / "dumps")
    bad = base / "datadump-it-2026-11-22"
    bad.mkdir()
    (bad / "datadump.json").write_text('{"language": "it", "created": ')        # cut mid-copy
    (bad / "LEG_MTD.zip").write_bytes(b"PK")
    good = base / "datadump-it"
    old, new = 1_790_000_000, 1_795_000_000
    for p in [bad, *bad.iterdir()]:
        os.utime(p, (new, new) if unreadable_newest else (old, old))
    for p in [good, *good.iterdir()]:
        os.utime(p, (old, old) if unreadable_newest else (new, new))
    return base, bad, good


@pytest.mark.parametrize("newest", [False, True])
def test_an_unreadable_statement_is_a_warning_each_day_and_never_holds_the_pass_back(tmp_path, serial,  # noqa: F811
                                                                                    monkeypatch, newest):
    from app.acquire import datadump
    base, bad, _good = _two_dumps(tmp_path, unreadable_newest=newest)
    monkeypatch.setattr(eurlex_dump, "_unread_said", {})
    monkeypatch.setattr(datadump, "_DUMPS", datadump.Dumps(base))
    corpus = tmp_path / "corpus"
    eurlex_dump.build(base, corpus, ["it"], log=lambda m: None)          # the readable dump is still a bulk
    assert eurlex_dump.stamp(corpus) == {"it": "2026-11-15T01:00:00+01:00"}
    inv = cellar.TreeInventory(corpus, "eurlex5")
    (said,) = inv.reports()
    assert str(bad) in said and "datadump.json" in said and "unreadable" in said, said
    assert ("newest" in said and "not used" in said) is newest, said
    italian = SimpleNamespace(**{**vars(_coll(corpus)), "slices": ("lang=it",)})
    assert inv.held_back(italian) is None, "not held back"
    assert inv.reports() == [], "once a day per folder"
    import time
    assert eurlex_dump.unread_statements(base, corpus, now=time.time() + 86_401), "the next day, again"


def test_a_worker_pass_says_the_unreadable_statement_as_a_warning_event(tmp_path, serial, monkeypatch):  # noqa: F811
    """End to end through the engine: the inventory's reports are logged as
    warnings of the collection, and the pass goes on from the readable dump."""
    from app.store import db
    from app.acquire import datadump, engine, specs
    from tests.acquire.test_engine_transfer import _collection, _manager
    base, bad, _good = _two_dumps(tmp_path, unreadable_newest=True)
    monkeypatch.setattr(eurlex_dump, "_unread_said", {})
    monkeypatch.setattr(datadump, "_DUMPS", datadump.Dumps(base))
    collection = _collection(tmp_path, plugin="eurlex")
    eurlex_dump.build(base, collection.corpus_dir, ["it"], log=lambda m: None)
    spec = specs.ACQUIRE_REGISTRY["eurlex"]
    monkeypatch.setattr(engine, "_require_license_ack", lambda *a, **k: None)
    monkeypatch.setattr(engine, "effective_spec", lambda c, s, p, **k: __import__("dataclasses").replace(
        s, inventory=cellar.TreeInventory(c.corpus_dir, "eurlex5"), unit_fetcher=cellar.TREE_UNITS))
    monkeypatch.setattr(cellar.TreeInventory, "list", lambda self, *a: [])
    _manager(workers=1)
    con = db.connect(collection)
    engine.run_acquisition(con, collection, spec, "it")
    warned = [r["message"] for r in con.execute("SELECT message FROM events WHERE level='warn'")]
    assert any(str(bad) in m and "not used" in m for m in warned), warned


# ---- Q7: a stop ends the build at a chunk boundary; the next build resumes after it ------------

def _counting(monkeypatch) -> list[list[str]]:
    """The works of every chunk computed (build_chunk), in order."""
    calls: list[list[str]] = []
    real = eurlex_dump.build_chunk
    monkeypatch.setattr(eurlex_dump, "build_chunk", lambda *a: calls.append(list(a[1])) or real(*a))
    return calls


def test_a_stop_ends_the_build_at_a_chunk_boundary_and_the_next_resumes_after_it(tmp_path, serial,  # noqa: F811
                                                                                  monkeypatch):
    """Reproduced: no stop was read during `prepare`'s build — a SIGTERM
    waited for a ~932k-unit refresh, then SIGKILL, then the build again."""
    from tests.acquire.test_eurlex_dump import HTML, _dump
    from app.plugins.eurlex import source as src
    corpus = tmp_path / "corpus"
    dump = _dump(tmp_path / "dump")
    calls = _counting(monkeypatch)
    # three works, one a chunk, in uuid order: the consolidation (no Italian item), the Formex act, the HTML act
    with pytest.raises(eurlex_dump.Stopped, match="2/3 chunks landed"):
        eurlex_dump.build(dump, corpus, ["it"], log=lambda m: None, chunk=1, stop=lambda: len(calls) >= 2)
    assert (corpus / src.unit_rel("it", FORMEX[0]) / rdf.TREE_FILE).is_file(), "what it built, landed"
    assert not (corpus / src.unit_rel("it", HTML[0])).exists(), "the chunk after the stop not computed"
    assert eurlex_dump.stamp(corpus) == {} and eurlex_dump.incomplete(corpus) == {}, "the stamp only when whole"
    said: list[str] = []
    got = eurlex_dump.build(dump, corpus, ["it"], log=said.append, chunk=1)
    assert calls[2:] == [[HTML[1]]], "resumed after the chunks landed: only the third computed"
    assert any("resumed: 2/3 chunks" in m for m in said)
    assert got["it"]["built"] == 2 and got["it"]["not-in-language"] == 1, "the counts of the whole build"
    assert eurlex_dump.stamp(corpus) == {"it": "2026-11-15T01:00:00+01:00"}
    assert not (corpus / eurlex_dump.PROGRESS).exists(), "complete: nothing to resume"


def test_a_resumed_build_records_what_the_chunks_before_the_stop_left_to_the_api(tmp_path, serial,  # noqa: F811
                                                                                 monkeypatch):
    from tests.acquire.test_eurlex_dump import _dump
    corpus = tmp_path / "corpus"
    dump = _dump(tmp_path / "dump", drop="L_1972160IT.01000101.xml")    # the Formex act incomplete, chunk 2
    calls = _counting(monkeypatch)
    with pytest.raises(eurlex_dump.Stopped):
        eurlex_dump.build(dump, corpus, ["it"], log=lambda m: None, chunk=1, stop=lambda: len(calls) >= 2)
    eurlex_dump.build(dump, corpus, ["it"], log=lambda m: None, chunk=1)
    assert len(calls) == 3
    assert eurlex_dump.incomplete(corpus) == {"it": {FORMEX[0]: {"in_force": "true", "tried": None}}}


def test_another_dump_s_progress_is_not_resumed(tmp_path, serial, monkeypatch):  # noqa: F811
    corpus = tmp_path / "corpus"
    calls = _counting(monkeypatch)
    with pytest.raises(eurlex_dump.Stopped):
        eurlex_dump.build(_dated_dump(tmp_path / "d1", "2026-11-15T01:00:00+01:00"), corpus, ["it"],
                          log=lambda m: None, chunk=1, stop=lambda: len(calls) >= 2)
    eurlex_dump.build(_dated_dump(tmp_path / "d2", "2026-11-22T01:00:00+01:00"), corpus, ["it"],
                      log=lambda m: None, chunk=1)
    assert len(calls) == 5, "a newer dump: every chunk computed"


def test_prepare_s_build_reads_the_pass_s_stop(tmp_path, serial, monkeypatch):  # noqa: F811
    import threading
    from app.acquire import datadump
    from app.acquire.spec import TransferAborted
    from app.transfer.bucket import Priority
    from app.transfer.manager import get_manager
    from tests.acquire.test_eurlex_dump import _dump
    corpus = tmp_path / "corpus"
    monkeypatch.setattr(datadump, "_DUMPS", datadump.Dumps(_dump(tmp_path / "dump")))
    pending = [RemoteFile(rel_path=cellar.rel_path("it", FORMEX[0]), remote=cellar.encode(FORMEX[0], "it"), mtime=1)]
    stop = threading.Event()
    stop.set()
    with get_manager().bind(Priority.BACKFILL, stop=stop):
        with pytest.raises(TransferAborted):
            cellar.TREE_UNITS.prepare(pending, pending, _coll(corpus), None)
    assert eurlex_dump.stamp(corpus) == {}


def test_the_command_exits_130_on_a_stop(tmp_path, monkeypatch):
    import signal
    from app.engines import collections as collections_mod
    from app.surfaces import louise
    coll = SimpleNamespace(plugin="eurlex", corpus_dir=tmp_path / "corpus", slices=None,
                           codex=SimpleNamespace(parser=SimpleNamespace(version=5)))
    monkeypatch.setattr(collections_mod, "by_name", lambda name: coll)
    seen = {}

    def build(*a, stop, **k):
        seen["stop"] = stop
        signal.raise_signal(signal.SIGTERM)          # the handler sets the stop, nothing dies
        assert stop()
        raise eurlex_dump.Stopped("stopped at a chunk boundary: 1/3 chunks landed")
    monkeypatch.setattr(eurlex_dump, "build", build)
    before = signal.getsignal(signal.SIGTERM)
    a = SimpleNamespace(collection="eurlex5", dump=str(tmp_path), languages="it", carry_from=None)
    assert louise.cmd_dev_eurlex_dump(a) == 130
    assert signal.getsignal(signal.SIGTERM) is before, "its handlers restored"


# ---- two builds of one corpus at once: the second never waits ----------------------------------
# (coordinator, 2026-11-21: the CLI build and the worker's prepare could both land the same units)

def _slow_build(corpus: str, dump: str, started, release) -> None:
    """A real build whose first chunk waits for `release` (one process)."""
    from app.engines import parallel
    parallel.processes = lambda: 1
    real = eurlex_dump.build_chunk

    def slow(*a):
        started.set()
        release.wait(60)
        return real(*a)
    eurlex_dump.build_chunk = slow
    eurlex_dump.build(Path(dump), Path(corpus), ["it"], log=lambda m: None)


def _second_build(corpus: str, dump: str, out) -> None:
    from app.engines import parallel
    parallel.processes = lambda: 1
    try:
        eurlex_dump.build(Path(dump), Path(corpus), ["it"], log=lambda m: None)
        out.put(("built", ""))
    except Exception as e:  # noqa: BLE001 — what it raised is the answer
        out.put((type(e).__name__, str(e)))


def test_a_second_build_of_one_corpus_never_waits_and_says_who_holds_it(tmp_path, monkeypatch):
    import multiprocessing
    import time
    from app.engines import collections as collections_mod
    from app.surfaces import louise
    from app.acquire import datadump
    from app.acquire.spec import HeldBack
    from tests.acquire.test_eurlex_dump import _dump
    corpus = tmp_path / "corpus"
    dump = _dump(tmp_path / "dump")
    ctx = multiprocessing.get_context("spawn")
    started, release, out = ctx.Event(), ctx.Event(), ctx.Queue()
    first = ctx.Process(target=_slow_build, args=(str(corpus), str(dump), started, release))
    first.start()
    try:
        assert started.wait(60), "the first build is running"
        second = ctx.Process(target=_second_build, args=(str(corpus), str(dump), out))
        t0 = time.monotonic()
        second.start()
        second.join(60)
        kind, why = out.get(timeout=5)
        assert kind == "BuildRunning" and "a dump build is running" in why and f"pid {first.pid}" in why, why
        assert time.monotonic() - t0 < 30, "never waits"
        # the CLI: exit 3 (deferred, supervise-pass.sh), saying so
        coll = SimpleNamespace(plugin="eurlex", corpus_dir=corpus, slices=None,
                               codex=SimpleNamespace(parser=SimpleNamespace(version=5)))
        monkeypatch.setattr(collections_mod, "by_name", lambda name: coll)
        a = SimpleNamespace(collection="eurlex5", dump=str(dump), languages="it", carry_from=None)
        assert louise.cmd_dev_eurlex_dump(a) == 3
        # the worker's prepare: held back, said
        monkeypatch.setattr(datadump, "_DUMPS", datadump.Dumps(dump))
        pending = [RemoteFile(rel_path=cellar.rel_path("it", FORMEX[0]), remote=cellar.encode(FORMEX[0], "it"),
                              mtime=1)]
        with pytest.raises(HeldBack, match="a dump build is running"):
            cellar.TREE_UNITS.prepare(pending, pending, _coll(corpus), None)
    finally:
        release.set()
        first.join(120)
    assert first.exitcode == 0 and eurlex_dump.stamp(corpus) == {"it": "2026-11-15T01:00:00+01:00"}
    eurlex_dump._LANGS.clear()
    eurlex_dump._MTDS.clear()
    assert eurlex_dump.build(dump, corpus, ["it"], log=lambda m: None)["it"]["held"] == 2, "released with it"


def test_a_record_naming_no_package_lacked_is_judged_from_its_files_not_due_forever(tmp_path, serial, monkeypatch):  # noqa: F811
    """2026-11-28, bg 32006R1828 on the node: a re-form record with `held` its
    tree's identity and `lacks: []` (the build could not judge it), held whole
    since 11-20, stayed due on every pass while the engine skipped it as
    fetched — and the complete listing never had its turn."""
    import json
    from tests.test_eurlex_package import PKG, _package
    corpus, unit = _reform_corpus(tmp_path)
    (unit / PKG).write_bytes(_package())                          # held whole
    rec = json.loads((corpus / eurlex_dump.INCOMPLETE).read_text())
    rec["it"][FORMEX[0]] = {"held": eurlex_dump._sig(unit / rdf.TREE_FILE), "in_force": "true",
                            "lacks": [], "reform": True, "tried": None}
    (corpus / eurlex_dump.INCOMPLETE).write_text(json.dumps(rec))
    read = _no_reads(monkeypatch)
    assert eurlex_dump.incomplete_due(corpus, {"it"}) == [], "judged from its files: whole, not due"
    assert read
    read.clear()
    assert eurlex_dump.incomplete_due(corpus, {"it"}) == [] and read == [], "judged once: a stat again"


def test_a_unit_asked_first_that_the_engine_would_skip_is_named_back_to_be_fetched(tmp_path):
    """bg 32006R1828: held, its row done, due by the ledger (two files in each
    other's place): the engine skipped it every pass and the asked-first list
    never emptied. `prepare` names it back, so it is fetched once and marked."""
    from app.acquire.spec import RemoteFile
    corpus = tmp_path / "corpus"
    rel = cellar.rel_path("bg", "32006R1828")
    (corpus / rel).parent.mkdir(parents=True)
    (corpus / rel).write_bytes(b"{}")
    held = RemoteFile(rel_path=rel, mtime=None, remote=cellar.encode("32006R1828", "bg"))
    other = RemoteFile(rel_path=cellar.rel_path("bg", "32006R0001"), mtime=None, remote="x")
    listed = RemoteFile(rel_path=cellar.rel_path("bg", "32006R0002"), mtime=5, remote="y")
    (corpus / listed.rel_path).parent.mkdir(parents=True)
    (corpus / listed.rel_path).write_bytes(b"{}")
    assert cellar._held_but_due([held, other, listed], [other], corpus) == [rel], \
        "held and skipped: named back; pending or listed by date: not"


def test_a_held_unit_judged_not_whole_is_fetched_once_and_leaves_the_asked_first_list(tmp_path, serial, monkeypatch):  # noqa: F811
    """Architecture's read of 969bb40f, the live shape (bg 32006R1828): judged
    NOT whole with `lacks: []` (two files in each other's place), its row
    done, so the engine skipped it every pass. `prepare` names it back
    (`_held_but_due`), the engine fetches it, `mark_fetched` follows: after
    one pass it is not due."""
    import json
    from types import SimpleNamespace
    from app.acquire.spec import RemoteFile
    from tests.test_eurlex_package import PKG, _package
    corpus, unit = _reform_corpus(tmp_path)
    (unit / PKG).write_bytes(_package())
    rec = json.loads((corpus / eurlex_dump.INCOMPLETE).read_text())
    rec["it"][FORMEX[0]] = {"held": eurlex_dump._sig(unit / rdf.TREE_FILE), "in_force": "true",
                            "lacks": [], "whole": False, "reform": True, "tried": None}
    (corpus / eurlex_dump.INCOMPLETE).write_text(json.dumps(rec))
    assert [c for _l, c, _f in eurlex_dump.incomplete_due(corpus, {"it"})] == [FORMEX[0]], "due by the ledger"
    rel = cellar.rel_path("it", FORMEX[0])
    f = RemoteFile(rel_path=rel, mtime=None, remote=cellar.encode(FORMEX[0], "it"))
    assert cellar._held_but_due([f], [], corpus) == [rel], "named back to the engine (line: prepare's return)"
    monkeypatch.setattr(cellar, "fetch_unit_from_tree",
                        lambda *a, **k: cellar.Fetched(files={rdf.TREE_FILE: 1}, moved=1, tree_from="cellar"))
    monkeypatch.setattr(cellar.TreeUnits, "_bulk_of", lambda self, *a: (None, None))
    cellar.TreeUnits().fetch(SimpleNamespace(url="https://cellar.test"), f, corpus / rel)
    assert eurlex_dump.incomplete_due(corpus, {"it"}) == [], "fetched once and marked: no longer due"



def test_the_state_says_why_a_held_unit_is_not_whole(tmp_path, serial, monkeypatch):  # noqa: F811
    """Architecture, 2026-11-28: `lacks: []` meant nothing missing, a tree
    unreadable, or files another act's bytes. The state now says which."""
    import json
    from tests.test_eurlex_package import PKG, _package
    corpus, unit = _reform_corpus(tmp_path)
    (unit / PKG).write_bytes(_package())                          # nothing missing
    rec = json.loads((corpus / eurlex_dump.INCOMPLETE).read_text())
    rec["it"][FORMEX[0]] = {"held": [0, 0, 0], "in_force": "true", "lacks": [], "reform": True, "tried": None}
    (corpus / eurlex_dump.INCOMPLETE).write_text(json.dumps(rec))
    from app.plugins.eurlex import source as src
    swap = ["in each other's place: a.xml, b.xml"]
    monkeypatch.setattr(src, "unit_gaps", lambda *a: {"a.xml": ("another's: b.xml", swap),
                                                       "b.xml": ("another's: a.xml", swap)})
    eurlex_dump.incomplete_due(corpus, {"it"})
    entry = eurlex_dump.incomplete(corpus)["it"][FORMEX[0]]
    assert entry["whole"] is False and entry["why"].startswith("not its name: in each other's place")
    assert "a.xml" in entry["why"] and entry["lacks"] == [], "`lacks: []` now means only: nothing missing"
