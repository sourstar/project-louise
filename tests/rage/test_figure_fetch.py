"""`hold records fetch <c> --figures` (app/rage/figure_fetch.py): the
origin-only pictures a node fetches for itself — admitted ones only, one
request at a time at the endpoint's pace, every byte from the budget, a
refusal the engine's (the endpoint cooled), a picture
over the terms' size refused, asked again only when its record changed."""
from __future__ import annotations

import io
import threading
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image

from app.hold import codex as cx
from app.rage import figure_fetch as ff, origin_figures as of
from tests.hold.test_origin_only import _v15
from tests.rage.test_origin_figures import RECORD, Plugin


def _jpeg(w: int, h: int) -> bytes:
    b = io.BytesIO()
    Image.new("RGB", (w, h), (200, 180, 150)).save(b, "JPEG")
    return b.getvalue()


SMALL, LARGE = _jpeg(150, 100), _jpeg(1600, 900)


class _Origin:
    """The origin's media host: an answer per URL (a list: answers in turn;
    an exception class: raised), what was asked in order, and when (the
    manager's clock)."""

    def __init__(self, answers, clock=None):
        self.answers, self.asked, self.at, self.at_once, self._now = answers, [], [], 0, 0
        self.clock = clock

    def stream(self, method, url, timeout=None):
        import contextlib
        self._now += 1
        self.at_once = max(self.at_once, self._now)
        self.asked.append(url)
        self.at.append(self.clock.monotonic() if self.clock else None)
        a = self.answers[url]
        a = a.pop(0) if isinstance(a, list) else a
        self._now -= 1
        req = httpx.Request(method, url)
        if isinstance(a, type) and issubclass(a, Exception):
            raise a("unreachable", request=req)
        if isinstance(a, tuple):
            status, headers = a
            return contextlib.nullcontext(httpx.Response(status, headers=headers, request=req))
        if isinstance(a, int):
            return contextlib.nullcontext(httpx.Response(a, request=req))
        return contextlib.nullcontext(
            httpx.Response(200, content=a, headers={"Content-Type": "image/jpeg"}, request=req))


class _Plugin(Plugin):
    origin_figures_max_side = 1500


A, B, C = (im["url"] for im in RECORD["extra"]["image"])      # B: ADAGP, never admitted


@pytest.fixture
def node(tmp_path, monkeypatch):
    root = tmp_path / "collections"
    col = SimpleNamespace(name="louvre", codex=cx.from_dict(_v15()))
    recs = [dict(RECORD, origin_hash="blake2b:1")]
    monkeypatch.setattr(ff, "refusal", lambda c, codex: None)
    from app.share import seeder
    monkeypatch.setattr(seeder, "current_snapshot", lambda tree: SimpleNamespace(shards=(), hash="sha256:s1"))
    monkeypatch.setattr(seeder, "cached_snapshot", lambda tree: SimpleNamespace(shards=(), hash="sha256:s1"))

    def records(tree, snap, start=(0, 0)):
        # one shard: (0, j) for the j-th record
        return iter([((0, j), r) for j, r in enumerate(recs) if (0, j) >= start])
    monkeypatch.setattr(ff, "records", records)
    import contextlib
    real_claim = ff.claim
    monkeypatch.setattr(ff, "claim", lambda c, spec: contextlib.nullcontext(lambda: None))
    drawn = []
    from app.acquire import budget
    monkeypatch.setattr(budget, "acquire_bytes", lambda n: drawn.append(n))
    from app.acquire import aimd
    monkeypatch.setattr(aimd, "save", lambda url, ctl: None)
    from app.acquire.specs import LOUVRE_SPEC
    from app.transfer.clock import FakeClock
    from app.transfer.manager import TransferManager
    from tests.acquire.test_engine_transfer import _manager
    clock = FakeClock(start=1000.0)
    manager = TransferManager(platform=_manager()._platform, clock=clock)
    return SimpleNamespace(root=root, col=col, recs=recs, drawn=drawn, clock=clock, manager=manager,
                           spec=LOUVRE_SPEC, key="https://collections.louvre.fr", real_claim=real_claim,
                           monkeypatch=monkeypatch, tmp=tmp_path)


def _run(node, origin, **kw):
    kw.setdefault("sleep", node.clock.advance)
    origin.clock = node.clock
    return ff.fetch(node.col, node.col.codex, root=node.root, plugin=_Plugin(), spec=node.spec,
                    manager=node.manager, client_for=lambda url: origin, say=lambda m: None, **kw)


def test_the_admitted_pictures_are_fetched_one_at_a_time_from_the_budget(node):
    origin = _Origin({A: SMALL, C: SMALL})
    out = _run(node, origin)
    assert origin.asked == [A, C] and origin.at_once == 1, "ADAGP never asked; one request at a time"
    assert out.fetched == 2 and out.not_admitted == 1 and out.exit_code() == 0
    assert sum(node.drawn) == 2 * len(SMALL), "every byte from the budget"
    held = of.held(node.root, "louvre")
    assert set(held) == {A, C} and held[A].lastmod == "blake2b:1" and held[A].media_type == "image/jpeg"
    # nothing is asked again while the record is the same
    again = _Origin({})
    assert _run(node, again).already == 2 and again.asked == []
    # its record changed: asked again, its bytes judged by their hash
    node.recs[0] = dict(RECORD, origin_hash="blake2b:2")
    third = _Origin({A: SMALL, C: SMALL})
    assert _run(node, third).fetched == 2 and third.asked == [A, C]


def test_a_picture_over_the_terms_size_or_not_served_is_refused_and_not_asked_again(node):
    origin = _Origin({A: LARGE, C: 404})
    out = _run(node, origin)
    assert out.fetched == 0 and of.held(node.root, "louvre") == {}
    assert out.refused == {"not served (404)": 1, "over the site's medium size (1600 px > 1500)": 1}
    assert {u for u in of.refused(node.root, "louvre")} == {A, C}
    again = _Origin({})
    assert _run(node, again).refused == out.refused and again.asked == []
    node.recs[0] = dict(RECORD, origin_hash="blake2b:2")        # the notice moved: asked again
    fixed = _Origin({A: SMALL, C: SMALL})
    assert _run(node, fixed).fetched == 2
    assert of.refused(node.root, "louvre") == {}, "a held picture is never refused"


def test_a_response_that_is_no_picture_is_refused(node):
    origin = _Origin({A: b"<html>maintenance</html>", C: SMALL})
    out = _run(node, origin)
    assert out.refused == {"not a picture": 1} and out.fetched == 1


def test_a_503_is_a_deferral_honouring_retry_after_never_a_record_error(node):
    waited = []

    def sleep(s):
        waited.append(s)
        node.clock.advance(s)
    origin = _Origin({A: [(503, {"Retry-After": "7"}), SMALL], C: SMALL})
    out = _run(node, origin, sleep=sleep)
    assert 7.0 in waited and out.fetched == 2 and out.exit_code() == 0
    stubborn = _Origin({A: [(503, {"Retry-After": "1"})] * 5, C: SMALL})
    node.recs[0] = dict(RECORD, origin_hash="blake2b:2")
    out = _run(node, stubborn)
    assert out.deferred and out.exit_code() == 3 and stubborn.asked == [A] * ff.DEFERRALS
    assert of.refused(node.root, "louvre") == {}, "a deferral writes nothing"


def test_a_refusal_is_asked_once_cools_the_endpoint_and_defers_the_pass(node):
    """Architecture's review of #1324, B1: a 403 to every request asked all
    200 pictures. The engine's own `_refused` handles it: the host cools for
    every pass (the notices' too), AIMD halves, the pass ends deferred."""
    origin = _Origin({A: 403, C: SMALL})
    ctl = node.manager.rate_of(node.key, node.spec)
    before = ctl.current()
    out = _run(node, origin)
    assert origin.asked == [A] and out.deferred and out.exit_code() == 3 and out.failed == 0
    assert node.manager.cooled_for(node.key) > 0, "the endpoint cools down"
    assert ctl.current() == max(ctl.minimum, before / 2), "AIMD halved"
    assert of.refused(node.root, "louvre") == {} and of.held(node.root, "louvre") == {}
    # a cooled endpoint is asked nothing, by this pass or the next
    again = _Origin({A: SMALL, C: SMALL})
    out = _run(node, again)
    assert again.asked == [] and out.deferred and "cools down" in out.deferred


def test_an_unreachable_origin_defers_the_pass_never_fails_its_pictures(node):
    origin = _Origin({A: httpx.ConnectError, C: SMALL})
    out = _run(node, origin)
    assert origin.asked == [A] * ff.DEFERRALS and out.exit_code() == 3 and out.failed == 0
    five = _Origin({A: 500, C: SMALL})
    assert _run(node, five).exit_code() == 3 and five.asked == [A] * ff.DEFERRALS


def test_requests_start_at_the_endpoints_aimd_interval(node):
    """The notices' pace (LOUVRE_SPEC: AIMD from 1 request a second) is the
    pictures' too: one endpoint, one rate (fake clock)."""
    recs = [dict(RECORD, uid=f"louvre:cl0100007{i:02d}", origin_hash="blake2b:1",
                 extra={"image": [{"url": f"https://collections.louvre.fr/media/p{i}.JPG",
                                   "copyright": "© Musée du Louvre / X"}]}) for i in range(4)]
    node.recs[:] = recs
    origin = _Origin({f"https://collections.louvre.fr/media/p{i}.JPG": SMALL for i in range(4)})
    interval = node.manager.rate_of(node.key, node.spec).interval_s()
    out = _run(node, origin)
    assert out.fetched == 4
    gaps = [b - a for a, b in zip(origin.at, origin.at[1:])]
    assert all(g >= interval - 1e-9 for g in gaps), gaps


def test_a_picture_over_the_byte_cap_is_not_read_further(node, monkeypatch):
    monkeypatch.setattr(ff, "MAX_BYTES", 100)
    out = _run(node, _Origin({A: SMALL, C: SMALL}))
    assert out.fetched == 0 and out.refused == {"over 100 bytes": 2}


def test_retry_after_as_an_http_date():
    from email.utils import format_datetime
    from datetime import datetime, timedelta, timezone
    when = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=120), usegmt=True)
    r = httpx.Response(503, headers={"Retry-After": when})
    assert 100 < ff._retry_after(r) <= 120
    assert ff._retry_after(httpx.Response(503, headers={"Retry-After": "9"})) == 9.0
    assert ff._retry_after(httpx.Response(503)) is None


def test_a_held_picture_no_record_names_or_admits_is_counted_never_deleted(node):
    _run(node, _Origin({A: SMALL, C: SMALL}))
    rec = dict(RECORD, origin_hash="blake2b:1", extra={"image": [RECORD["extra"]["image"][0]]})
    node.recs[:] = [rec]                                           # C no longer named
    out = _run(node, _Origin({}))
    assert out.unnamed == 1 and out.unnamed_bytes == len(SMALL)
    assert C in of.held(node.root, "louvre"), "kept: removing it is the operator's word"
    assert "1 held picture(s) no record names or admits" in ff.report("louvre", out)


def test_a_stop_ends_the_pass_between_pictures(node):
    stop = threading.Event()
    stop.set()
    origin = _Origin({})
    out = _run(node, origin, stop=stop)
    assert out.stopped and out.exit_code() == 130 and origin.asked == []


def test_a_dry_run_asks_nothing(node):
    origin = _Origin({})
    said = []
    out = ff.fetch(node.col, node.col.codex, root=node.root, plugin=_Plugin(), client_for=lambda u: origin,
                   say=said.append, dry_run=True, spec=node.spec, manager=node.manager)
    assert origin.asked == [] and out.fetched == 0 and "2 picture(s) to fetch" in said[0]


def test_nothing_is_fetched_for_a_collection_not_origin_only_offline_or_unacknowledged(monkeypatch, tmp_path):
    from app import collections as collections_mod, licensing
    from tests.hold.test_codex_document_instruction import _v11
    col = SimpleNamespace(name="louvre", codex=cx.from_dict(_v15()))
    monkeypatch.setattr(collections_mod, "is_offline_collection", lambda c: False)
    monkeypatch.setattr(licensing, "state_for", lambda c, spec=None: licensing.ACKNOWLEDGED)
    assert ff.refusal(col, col.codex) is None
    carried = SimpleNamespace(name="met", codex=cx.from_dict(_v11()))
    assert "not origin-only" in ff.refusal(carried, carried.codex)
    monkeypatch.setattr(collections_mod, "is_offline_collection", lambda c: True)
    assert "offline" in ff.refusal(col, col.codex)
    monkeypatch.setattr(collections_mod, "is_offline_collection", lambda c: False)
    monkeypatch.setattr(licensing, "state_for", lambda c, spec=None: licensing.MISSING)
    assert "not acknowledged" in ff.refusal(col, col.codex)
    with pytest.raises(ff.FigureFetchRefused):
        ff.fetch(col, col.codex, root=tmp_path, plugin=_Plugin())


def test_the_louvre_states_the_terms_size():
    from app.plugins.louvre import SOURCE
    assert SOURCE.origin_figures_max_side == 1500


def test_the_command_line_fetches_pictures_and_refuses_what_it_cannot(monkeypatch, capsys):
    """`hold records fetch <c> --figures`: exit 2 for a collection whose
    figures are not origin-only, refused alongside --slice; otherwise the
    pass's own exit."""
    from app import collections as collections_mod, louise
    from app.hold import records_fetch
    from tests.hold.test_codex_document_instruction import _v11
    col = SimpleNamespace(name="louvre", plugin="louvre", codex=cx.from_dict(_v15()), source="origin")
    monkeypatch.setattr(collections_mod, "by_name", lambda n: col)
    monkeypatch.setattr(collections_mod, "sister_refusal", lambda c: None)
    monkeypatch.setattr(records_fetch.signal, "signal", lambda *a: None)
    seen = {}

    def fake(c, codex, **kw):
        seen.update(kw)
        return ff.Result(fetched=3, bytes=300)
    monkeypatch.setattr(ff, "fetch", fake)
    assert louise.main(["hold", "records", "fetch", "louvre", "--figures"]) == 0
    assert "fetched=3" in capsys.readouterr().out and seen["dry_run"] is False
    assert louise.main(["hold", "records", "fetch", "louvre", "--figures", "--slice", "all"]) != 0
    monkeypatch.undo()
    carried = SimpleNamespace(name="met", plugin="met", codex=cx.from_dict(_v11()), source="origin")
    monkeypatch.setattr(collections_mod, "by_name", lambda n: carried)
    monkeypatch.setattr(collections_mod, "sister_refusal", lambda c: None)
    monkeypatch.setattr(records_fetch.signal, "signal", lambda *a: None)
    assert louise.main(["hold", "records", "fetch", "met", "--figures"]) == 2
    assert "not origin-only" in capsys.readouterr().err


def test_an_origin_with_no_declared_pace_is_asked_at_most_once_a_second(node):
    node.spec = None
    recs = [dict(RECORD, uid=f"louvre:cl0100007{i:02d}", origin_hash="blake2b:1",
                 extra={"image": [{"url": f"https://elsewhere.example/p{i}.JPG",
                                   "copyright": "© Musée du Louvre / X"}]}) for i in range(3)]
    node.recs[:] = recs
    origin = _Origin({f"https://elsewhere.example/p{i}.JPG": SMALL for i in range(3)})
    out = _run(node, origin)
    assert out.fetched == 3
    assert all(b - a >= ff.FLOOR_S for a, b in zip(origin.at, origin.at[1:]))


def test_a_declared_pace_is_not_capped_by_the_floor(node):
    """Architecture, on 32b0cdb5: the floor is only where no pace is declared;
    LOUVRE_SPEC's AIMD at 4 rps spaces the starts 0.25 s apart, not 1 s."""
    import pytest as _pytest
    node.manager.rate_of(node.key, node.spec).seed(4.0)
    recs = [dict(RECORD, uid=f"louvre:cl0100007{i:02d}", origin_hash="blake2b:1",
                 extra={"image": [{"url": f"https://collections.louvre.fr/media/q{i}.JPG",
                                   "copyright": "© Musée du Louvre / X"}]}) for i in range(4)]
    node.recs[:] = recs
    origin = _Origin({f"https://collections.louvre.fr/media/q{i}.JPG": SMALL for i in range(4)})
    assert _run(node, origin).fetched == 4
    gaps = [b - a for a, b in zip(origin.at, origin.at[1:])]
    assert gaps == [_pytest.approx(0.25)] * 3, gaps


# ---- 4c: the cursor, the gate, the bounded slice --------------------------------

def _many(node, n):
    node.recs[:] = [dict(RECORD, uid=f"louvre:cl0100007{i:02d}", origin_hash="blake2b:1",
                         extra={"image": [{"url": f"https://collections.louvre.fr/media/m{i}.JPG",
                                           "copyright": "© Musée du Louvre / X"}]}) for i in range(n)]
    return {f"https://collections.louvre.fr/media/m{i}.JPG": SMALL for i in range(n)}


def test_a_finished_pass_is_not_due_again_until_a_new_snapshot(node, monkeypatch):
    from app.share import seeder
    assert ff.due(node.root, "louvre"), "nothing walked yet"
    _run(node, _Origin(_many(node, 3)))
    state = ff.read_pass(node.root, "louvre")
    assert state["complete"] and state["snapshot"] == "sha256:s1"
    assert not ff.due(node.root, "louvre")
    monkeypatch.setattr(seeder, "cached_snapshot", lambda tree: SimpleNamespace(shards=(), hash="sha256:s2"))
    assert ff.due(node.root, "louvre"), "a new snapshot"
    assert not list(of.store_dir(node.root, "louvre").glob(".pass.*.tmp")), "written whole"


def test_a_pass_bounded_in_time_yields_and_the_next_resumes_where_it_stopped(node):
    answers = _many(node, 6)
    t = [0.0]

    def clock():
        return t[0]

    class Ticking(_Origin):
        def stream(self, method, url, timeout=None):
            t[0] += 10.0                         # each picture: 10 s of the slice
            return super().stream(method, url, timeout)
    first = Ticking(dict(answers))
    out = _run(node, first, bound_s=25.0, clock=clock)
    assert out.yielded and out.fetched == 3 and out.exit_code() == 0
    state = ff.read_pass(node.root, "louvre")
    assert not state["complete"] and (state["shard"], state["record"]) == (0, 3), "the next record, unasked"
    assert ff.due(node.root, "louvre")
    second = _Origin(dict(answers))
    out = _run(node, second)
    assert second.asked == [f"https://collections.louvre.fr/media/m{i}.JPG" for i in (3, 4, 5)], \
        "resumed at the cursor: nothing before it walked again"
    assert out.fetched == 3 and out.unnamed == 0 and ff.read_pass(node.root, "louvre")["complete"]


def test_a_stop_or_a_crash_keeps_the_cursor_at_the_record_in_flight(node):
    answers = _many(node, 4)
    stop = threading.Event()

    class Stopping(_Origin):
        def stream(self, method, url, timeout=None):
            if url.endswith("m2.JPG"):
                stop.set()
            return super().stream(method, url, timeout)
    out = _run(node, Stopping(dict(answers)), stop=stop)
    assert out.stopped and out.fetched == 3
    assert (ff.read_pass(node.root, "louvre")["record"]) == 3

    class Crashing(_Origin):
        def stream(self, method, url, timeout=None):
            raise RuntimeError("a bug")
    with pytest.raises(RuntimeError):
        _run(node, Crashing(dict(answers)))
    state = ff.read_pass(node.root, "louvre")
    assert not state["complete"] and state["record"] == 3, "the record in flight, walked again"


def _store_is_whole(node) -> None:
    """Every picture the ledger names is on disk under its sha256, and no
    temporary file is left beside it (B3: shelved or boxed mid-slice)."""
    import hashlib
    for url, h in of.held(node.root, "louvre").items():
        assert hashlib.sha256(of.path_of(node.root, "louvre", h.sha256).read_bytes()).hexdigest() == h.sha256
    assert not [p for p in of.store_dir(node.root, "louvre").rglob("*.tmp")], "no half-written file"


def test_a_retirement_mid_pass_leaves_every_picture_the_ledger_names_whole(node):
    """The operator's ask, "keep the images in the shelved and boxed states":
    a shelve or a box move sets the stop (`_gone_event`, in the worker's stop)
    while a picture is in flight; it lands whole, nothing after it is asked."""
    answers = _many(node, 4)
    stop = threading.Event()

    class Retired(_Origin):
        def stream(self, method, url, timeout=None):
            if url.endswith("m1.JPG"):
                stop.set()
            return super().stream(method, url, timeout)
    origin = Retired(dict(answers))
    out = _run(node, origin, stop=stop)
    assert out.stopped and len(origin.asked) == out.fetched
    _store_is_whole(node)


def test_two_writers_of_one_collection_exclude_each_other_through_the_acquisition_claim(node):
    """B2: `hold records fetch --figures` and the worker's slice take the same
    flock the notice pass takes; the one that finds it held defers, asks
    nothing, moves no cursor, and says so."""
    from app import collections as collections_mod, db
    from app.acquire import claim as claim_mod
    node.monkeypatch.setattr(ff, "claim", node.real_claim)
    corpus = node.tmp / "corpus"
    corpus.mkdir()
    col = collections_mod.Collection(
        name="louvre", plugin="louvre", profile=None, embed_mode_default=None, corpus_dir=corpus,
        manifest_path=node.tmp / "manifest.db", fts_dir=node.tmp / "fts", lance_dir=node.tmp / "lancedb")
    node.col = SimpleNamespace(name="louvre", plugin="louvre", codex=node.col.codex,
                               manifest_path=col.manifest_path)
    node.monkeypatch.setattr(db, "connect", lambda c, _real=db.connect: _real(col))
    other = db.connect(col)
    said = []
    with claim_mod.acquisition_claim(other, "louvre"):        # the other writer, mid-pass
        origin = _Origin({A: SMALL, C: SMALL})
        out = ff.fetch(node.col, node.col.codex, root=node.root, plugin=_Plugin(), spec=node.spec,
                       manager=node.manager, client_for=lambda url: origin, say=said.append,
                       sleep=node.clock.advance)
    assert out.deferred and out.exit_code() == 3 and origin.asked == []
    assert ff.read_pass(node.root, "louvre") is None, "no cursor moved"
    assert "another fetch of louvre is running" in said[0]
    origin = _Origin({A: SMALL, C: SMALL})
    out = ff.fetch(node.col, node.col.codex, root=node.root, plugin=_Plugin(), spec=node.spec,
                   manager=node.manager, client_for=lambda url: origin, say=said.append,
                   sleep=node.clock.advance)
    assert out.fetched == 2 and out.exit_code() == 0, "the claim given back: the pass runs"
    other.close()


def test_a_whole_walk_over_a_large_ledger_keeps_its_memory_bounded():
    """Architecture's B2 on 4c: the ledger is read one picture at a time and
    `unnamed` counted in SQL, so the walk's peak RSS does not grow with the
    ledger (measured at 1 M rows: 4.7 MiB, against 706 MiB loaded whole —
    tools/measure/figure_walk_memory.py). 200,000 rows, in a process of its own."""
    import json
    import subprocess
    import sys
    from pathlib import Path
    tool = Path(__file__).resolve().parents[2] / "tools" / "measure" / "figure_walk_memory.py"
    out = subprocess.run([sys.executable, str(tool), "200000"], capture_output=True, text=True, timeout=300)
    assert out.returncode == 0, out.stderr[-2000:]
    got = json.loads(out.stdout)
    assert got["peak_mib"] < 32, got
