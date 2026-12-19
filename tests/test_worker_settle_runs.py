"""tests/test_worker_settle_runs.py — the run of a collection that holds
vectors and does not embed here is settled for search once per process
(03 §3.3). Live, 2026-10-07: the node took in the second peer's bundles,
and its vector leg stayed withheld, because the re-check ran only inside
the embed path."""
from types import SimpleNamespace

from app.engines import run_check
from app.node import worker
from app.node import worker_publish
from app.node import worker_shared


class _EveryLock(dict):
    """The node runs every collection of the test: its write lock is held by
    this process as the node (`worker_shared._locks`, which a unit asks —
    app/store/at_work.py)."""
    def __contains__(self, name) -> bool:
        return True


def _running(monkeypatch, runs=None):
    """The node in a mode that embeds, nothing paused, the collections' locks
    held by it (`runs`: only these): a settle embeds."""
    from app.store import node_state
    monkeypatch.setattr(node_state, "worker_state", lambda *a: "running")
    monkeypatch.setattr(node_state, "paused_collections", lambda *a: set())
    monkeypatch.setattr(worker_publish, "_sweep_unheld_embedders", lambda collections: [])
    monkeypatch.setattr(worker_shared, "_locks", _EveryLock() if runs is None else {n: object() for n in runs})


def test_a_collection_holding_vectors_is_settled_once_and_one_without_is_left(tmp_path, monkeypatch):
    held = tmp_path / "held"
    (held / "lance" / "chunks.lance").mkdir(parents=True)
    empty = tmp_path / "empty"
    (empty / "lance").mkdir(parents=True)
    a = SimpleNamespace(name="a", manifest_path=held / "manifest.sqlite", lance_dir=held / "lance")
    b = SimpleNamespace(name="b", manifest_path=empty / "manifest.sqlite", lance_dir=empty / "lance")
    monkeypatch.setattr(worker.collections_mod, "load_all", lambda: [a, b])
    monkeypatch.setattr(run_check, "applies", lambda c: True)
    monkeypatch.setattr(worker.db, "connect", lambda c: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(worker_publish, "_settled_for_search", set())
    monkeypatch.setattr(worker_publish, "SETTLE_BEAT_S", 0.0)
    _running(monkeypatch)
    settled = []
    beats = []

    def fake_allowed(con, collection, *, stop=None):
        settled.append(collection.name)
        return True

    class Stop:
        def wait(self, s):
            beats.append(s)
            return len(beats) > 2              # two beats, then stop

        def is_set(self):
            return False
    monkeypatch.setattr(run_check, "embed_allowed", fake_allowed)
    monkeypatch.setattr(worker_shared, "_stop", Stop())
    worker_publish._settle_runs_for_search()
    assert settled == ["a"], "settled once, on the collection that holds vectors"


def test_a_deferral_is_tried_again_at_the_next_beat(tmp_path, monkeypatch):
    held = tmp_path / "held"
    (held / "lance" / "chunks.lance").mkdir(parents=True)
    a = SimpleNamespace(name="a", manifest_path=held / "manifest.sqlite", lance_dir=held / "lance")
    monkeypatch.setattr(worker.collections_mod, "load_all", lambda: [a])
    monkeypatch.setattr(run_check, "applies", lambda c: True)
    monkeypatch.setattr(worker.db, "connect", lambda c: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(worker_publish, "_settled_for_search", set())
    _running(monkeypatch)
    answers = [False, True]
    calls = []

    def fake_allowed(con, collection, *, stop=None):
        calls.append(1)
        return answers.pop(0)
    beats = []

    class Stop:
        def wait(self, s):
            beats.append(s)
            return len(beats) > 3

        def is_set(self):
            return False
    monkeypatch.setattr(run_check, "embed_allowed", fake_allowed)
    monkeypatch.setattr(worker_shared, "_stop", Stop())
    worker_publish._settle_runs_for_search()
    assert len(calls) == 2, "the encoder away once: asked again, then settled and left"


def test_a_mode_that_does_not_embed_settles_nothing(tmp_path, monkeypatch):
    """A settle embeds sixteen texts: the EMBED activity of the node's mode.
    2026-10-23: the node went seed-only because the operator needed the GPU,
    and this thread, asking every minute, would have loaded an encoder for a
    collection not yet settled. Nor is a collection the node paused settled."""
    from app.store import node_state
    held = tmp_path / "held"
    (held / "lance" / "chunks.lance").mkdir(parents=True)
    other = tmp_path / "other"
    (other / "lance" / "chunks.lance").mkdir(parents=True)
    a = SimpleNamespace(name="a", manifest_path=held / "manifest.sqlite", lance_dir=held / "lance")
    p = SimpleNamespace(name="p", manifest_path=other / "manifest.sqlite", lance_dir=other / "lance")
    monkeypatch.setattr(worker.collections_mod, "load_all", lambda: [a, p])
    monkeypatch.setattr(run_check, "applies", lambda c: True)
    monkeypatch.setattr(worker.db, "connect", lambda c: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(worker_publish, "_settled_for_search", set())
    monkeypatch.setattr(worker_publish, "_sweep_unheld_embedders", lambda collections: [])
    mode = ["seed-only"]
    monkeypatch.setattr(worker_shared, "_locks", _EveryLock())      # the node runs them
    monkeypatch.setattr(node_state, "worker_state", lambda *a: mode[0])
    monkeypatch.setattr(node_state, "paused_collections", lambda *a: {"p"})
    settled = []
    monkeypatch.setattr(run_check, "embed_allowed",
                        lambda con, collection, *, stop=None: settled.append(collection.name) or True)
    beats = []

    class Stop:
        def wait(self, s):
            beats.append(s)
            if len(beats) == 3:
                mode[0] = "running"            # the operator resumes
            return len(beats) > 4

        def is_set(self):
            return False
    monkeypatch.setattr(worker_shared, "_stop", Stop())
    worker_publish._settle_runs_for_search()
    assert settled == ["a"], "nothing while seed-only; once running, the held one, never the paused"


def test_a_quiet_profile_still_settles_for_search(tmp_path, monkeypatch):
    """A settle serves searches, and a profile never limits a query
    (node-profiles-design.md decision 6): a worker restarted in a quiet
    window settles as by day, or its vector leg would wait for 08:00."""
    from datetime import datetime, timedelta

    from app.store import cpu_limit, node_profile, node_state
    from app.store.node_profile import Active, GpuLevel, Profile
    held = tmp_path / "held"
    (held / "lance" / "chunks.lance").mkdir(parents=True)
    a = SimpleNamespace(name="a", manifest_path=held / "manifest.sqlite", lance_dir=held / "lance")
    monkeypatch.setattr(worker.collections_mod, "load_all", lambda: [a])
    monkeypatch.setattr(run_check, "applies", lambda c: True)
    monkeypatch.setattr(worker.db, "connect", lambda c: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(worker_publish, "_settled_for_search", set())
    _running(monkeypatch)
    monkeypatch.setattr(cpu_limit, "TTL_S", 0.0)
    cpu_limit.reset()
    quiet = Active(profile=Profile("quiet", 0, "full", "acquire-only"), level=GpuLevel("full"),
                   until=datetime.now() + timedelta(hours=1), next="day")
    monkeypatch.setattr(node_profile, "active", lambda now=None: quiet)
    assert not node_state.runs("running", node_state.EMBED), "the quiet window holds embedding"
    settled = []

    class Stop:
        n = 0

        def wait(self, s):
            Stop.n += 1
            return Stop.n > 1

        def is_set(self):
            return False
    monkeypatch.setattr(run_check, "embed_allowed",
                        lambda con, collection, *, stop=None: settled.append(collection.name) or True)
    monkeypatch.setattr(worker_shared, "_stop", Stop())
    worker_publish._settle_runs_for_search()
    assert settled == ["a"]


def test_query_mode_s_download_only_settles_and_fills_the_record_search_reads(tmp_path, monkeypatch):
    """The node, 2026-12-09 19:47Z (deploy 656832ab): restarted in query mode
    (download only), the worker emptied its re-check record and nothing
    re-checked — the settle was held to EMBED — so the web withheld the vector
    leg of pubmed and wikidata for the whole of query mode. Download only is
    not the node's pause (16138515): the settle runs, and what it re-checks is
    in the record the web reads."""
    from app.engines import collections as collections_mod
    from app.store import node_state
    monkeypatch.setattr(collections_mod, "louise_root", lambda: tmp_path)
    held = tmp_path / "held"
    (held / "lance" / "chunks.lance").mkdir(parents=True)
    a = SimpleNamespace(name="a", manifest_path=held / "manifest.sqlite", lance_dir=held / "lance")
    monkeypatch.setattr(worker.collections_mod, "load_all", lambda: [a])
    monkeypatch.setattr(run_check, "applies", lambda c: True)
    monkeypatch.setattr(worker.db, "connect", lambda c: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(worker_publish, "_settled_for_search", set())
    monkeypatch.setattr(worker_publish, "_sweep_unheld_embedders", lambda collections: [])
    monkeypatch.setattr(worker_publish, "_release_embedder", lambda *a, **k: None)
    monkeypatch.setattr(node_state, "worker_state", lambda *a: "acquire-only")
    monkeypatch.setattr(node_state, "paused_collections", lambda *a: set())
    monkeypatch.setattr(worker_shared, "_locks", _EveryLock())      # the node runs it
    codex = SimpleNamespace(space_id="sha256:space")
    body = {"run": "sha256:095dbeec", "verdict": "pass"}
    monkeypatch.setattr(run_check, "_publishing", [])
    monkeypatch.setattr(run_check, "_rechecked", set())
    run_check.publish_rechecks()                    # the worker's start: the record, empty
    assert not run_check.worker_rechecked(codex, "query", "sha256:095dbeec", body)

    def recheck_by_the_settle(con, collection, *, stop=None):
        run_check._mark(codex, "query", "sha256:095dbeec", body)   # what a held re-check marks
        return True
    monkeypatch.setattr(run_check, "embed_allowed", recheck_by_the_settle)

    class Stop:
        n = 0

        def wait(self, s):
            Stop.n += 1
            return Stop.n > 1

        def is_set(self):
            return False
    monkeypatch.setattr(worker_shared, "_stop", Stop())
    worker_publish._settle_runs_for_search()
    assert run_check.worker_rechecked(codex, "query", "sha256:095dbeec", body), \
        "query mode's start re-checks, and search relies on the kept statement"


def test_a_paused_collection_is_re_checked_read_only_and_never_gated(tmp_path, monkeypatch):
    """A collection pause stops its work, not its readers (wikidata, paused
    for its update --retry, 2026-12-09: vector leg withheld throughout)."""
    from app.store import node_state
    held = tmp_path / "held"
    (held / "lance" / "chunks.lance").mkdir(parents=True)
    p = SimpleNamespace(name="p", manifest_path=held / "manifest.sqlite", lance_dir=held / "lance")
    monkeypatch.setattr(worker.collections_mod, "load_all", lambda: [p])
    monkeypatch.setattr(run_check, "applies", lambda c: True)
    monkeypatch.setattr(worker_publish, "_settled_for_search", set())
    monkeypatch.setattr(worker_publish, "_rechecked_paused", {})
    monkeypatch.setattr(worker_publish, "_sweep_unheld_embedders", lambda collections: [])
    monkeypatch.setattr(node_state, "worker_state", lambda *a: "acquire-only")
    monkeypatch.setattr(node_state, "paused_collections", lambda *a: {"p"})
    gated, rechecked = [], []
    monkeypatch.setattr(run_check, "embed_allowed",
                        lambda con, collection, *, stop=None: gated.append(collection.name) or True)
    answers = [RuntimeError("encoder away"), {"document": "sha256:r1"}]
    heard = {"document": "sha256:r1"}
    monkeypatch.setattr(run_check, "answering", lambda c: dict(heard))

    def read_only(c, *, stop=None, log=None, because=None):
        assert because == "the collection is paused"
        rechecked.append(c.name)
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    monkeypatch.setattr(run_check, "recheck_paused", read_only)

    class Stop:
        n = 0

        def wait(self, s):
            Stop.n += 1
            return Stop.n > 6

        def is_set(self):
            return False
    monkeypatch.setattr(worker_shared, "_stop", Stop())
    worker_publish._settle_runs_for_search()
    assert gated == [], "a paused collection is never gated"
    assert rechecked == ["p", "p"], \
        "the encoder away once, asked again; the verdict then kept across the beats"
    # an engine swapped: another run heard, a new verdict due
    heard["document"] = "sha256:r2"
    answers.append({"document": "sha256:r2"})
    Stop.n = 0
    worker_publish._settle_runs_for_search()
    assert rechecked == ["p", "p", "p"]


def test_a_collection_a_command_holds_is_not_settled_and_nothing_of_it_is_opened(tmp_path, monkeypatch):
    """The worker stands aside for a `hold` command that holds a collection's
    write lock, and the collection is not paused. This thread asked only
    "paused?": it settled the run under the command's lock, and its
    `db.connect` made the manifest of a collection being made (app/store/db.py
    `never_make_manifests` tells the same of the web). A unit asks whether
    the node runs the collection, after it is registered (app/store/at_work.py).
    Its SEARCH is still served: the read-only look of a paused collection,
    which asks for no lock — or its vector leg would wait out the command."""
    cols = []
    for n in ("a", "b"):
        d = tmp_path / n
        (d / "lance" / "chunks.lance").mkdir(parents=True)
        cols.append(SimpleNamespace(name=n, manifest_path=d / "manifest.sqlite", lance_dir=d / "lance"))
    monkeypatch.setattr(worker.collections_mod, "load_all", lambda: cols)
    monkeypatch.setattr(run_check, "applies", lambda c: True)
    opened = []
    monkeypatch.setattr(worker.db, "connect", lambda c: opened.append(c.name) or SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(worker_publish, "_settled_for_search", set())
    monkeypatch.setattr(worker_publish, "SETTLE_BEAT_S", 0.0)
    _running(monkeypatch, runs=["b"])                # `a`: a command has its lock
    settled, at, beats = [], [], []

    def fake_allowed(con, collection, *, stop=None):
        from app.store import at_work
        settled.append(collection.name)
        at.append(at_work.at(collection.name))
        assert stop() is False
        return True

    class Stop:
        def wait(self, s):
            beats.append(s)
            return len(beats) > 2

        def is_set(self):
            return False
    looked = []
    monkeypatch.setattr(worker_publish, "_rechecked_paused", {})
    monkeypatch.setattr(run_check, "answering", lambda c: {"document": "sha256:r1"})
    monkeypatch.setattr(run_check, "recheck_paused",
                        lambda c, *, stop=None, log=None, because=None:
                        looked.append((c.name, because)) or {"document": "sha256:r1"})
    monkeypatch.setattr(run_check, "embed_allowed", fake_allowed)
    monkeypatch.setattr(worker_shared, "_stop", Stop())
    worker_publish._settle_runs_for_search()
    assert settled == ["b"] and opened == ["b"], "settled, or opened, under a command's lock"
    assert looked == [("a", "a command holds the collection")], "read only, once: its search is served"
    assert at == [["its run's settling"]], "a unit the retirement waits for"
