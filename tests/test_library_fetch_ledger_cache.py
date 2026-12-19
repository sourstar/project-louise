"""THE FETCH LEDGER'S COUNTS ARE CACHED (München's py-spy, 2026-11-29:
/admin/library 16.5 s, ~5.7 s of it the fetch_files scans of EUR-Lex5.next's
million rows, on every view): counted once, served, refreshed behind; a
first count that is still running is said, never shown as 0."""
import threading
import time
from types import SimpleNamespace

from app.surfaces import web
from app.node import collection_card


def _spec():
    return SimpleNamespace(source_id="s", layout="one-file-per-doc", docs_by_leaf_dir=False)


def test_a_second_view_does_not_count_again(monkeypatch, tmp_path):
    monkeypatch.setattr(collection_card, "_fetch_cache", {})
    monkeypatch.setattr(collection_card, "_fetch_refreshing", {})
    calls = []
    monkeypatch.setattr(collection_card, "_fetch_ledger_query",
                        lambda c, s: calls.append(1) or {"fc_total": 5, "fc_done": 3, "xc_total": 0, "xc_done": 0})
    c = SimpleNamespace(name="EUR-Lex5.next", manifest_path=tmp_path / "m.sqlite")
    assert collection_card._fetch_ledger(c, _spec())["fc_done"] == 3
    assert collection_card._fetch_ledger(c, _spec())["fc_done"] == 3
    assert calls == [1], "counted once within the TTL"


def test_a_slow_first_count_is_said_and_lands_later(monkeypatch, tmp_path):
    monkeypatch.setattr(collection_card, "_fetch_cache", {})
    monkeypatch.setattr(collection_card, "_fetch_refreshing", {})
    monkeypatch.setattr(collection_card, "_COUNTS_COLD_WAIT_S", 0.05)
    release = threading.Event()

    def slow(c, s):
        release.wait(5)
        return {"fc_total": 7, "fc_done": 7, "xc_total": 0, "xc_done": 0}
    monkeypatch.setattr(collection_card, "_fetch_ledger_query", slow)
    c = SimpleNamespace(name="EUR-Lex5.next", manifest_path=tmp_path / "m.sqlite")
    t0 = time.monotonic()
    assert collection_card._fetch_ledger(c, _spec()) is None, "still counting: the card says so"
    assert time.monotonic() - t0 < 1, "the view is not held for the count"
    release.set()
    for _ in range(100):
        if collection_card._fetch_cache:
            break
        time.sleep(0.02)
    assert collection_card._fetch_ledger(c, _spec())["fc_total"] == 7


def test_an_action_that_changes_the_counts_drops_the_ledger(monkeypatch, tmp_path):
    """`invalidate_counts` (a reset, a rescan) drops the fetch ledger with the
    document counts: the deploy of main 544000030 stopped on two tests that
    read the counts from before their own rows changed (München, 2026-11-29)."""
    monkeypatch.setattr(collection_card, "_fetch_cache", {})
    monkeypatch.setattr(collection_card, "_fetch_refreshing", {})
    rows = {"fc_done": 3}
    monkeypatch.setattr(collection_card, "_fetch_ledger_query",
                        lambda c, s: {"fc_total": 5, "fc_done": rows["fc_done"], "xc_total": 0, "xc_done": 0})
    c = SimpleNamespace(name="a", manifest_path=tmp_path / "a.sqlite")
    other = SimpleNamespace(name="b", manifest_path=tmp_path / "b.sqlite")
    assert collection_card._fetch_ledger(c, _spec())["fc_done"] == 3
    assert collection_card._fetch_ledger(other, _spec())["fc_done"] == 3
    rows["fc_done"] = 5
    collection_card.invalidate_counts(c)
    assert collection_card._fetch_ledger(c, _spec())["fc_done"] == 5, "its own ledger counted again"
    assert collection_card._fetch_ledger(other, _spec())["fc_done"] == 3, "another collection's kept"
    rows["fc_done"] = 4
    collection_card.invalidate_counts()
    assert collection_card._fetch_ledger(other, _spec())["fc_done"] == 4, "no argument: every ledger"


def test_a_count_begun_before_an_action_is_not_kept(monkeypatch, tmp_path):
    monkeypatch.setattr(collection_card, "_fetch_cache", {})
    monkeypatch.setattr(collection_card, "_fetch_refreshing", {})
    monkeypatch.setattr(collection_card, "_COUNTS_COLD_WAIT_S", 0.05)
    began, release = threading.Event(), threading.Event()

    def slow(c, s):
        began.set()
        release.wait(5)
        return {"fc_total": 1, "fc_done": 0, "xc_total": 0, "xc_done": 0}
    monkeypatch.setattr(collection_card, "_fetch_ledger_query", slow)
    c = SimpleNamespace(name="a", manifest_path=tmp_path / "a.sqlite")
    assert collection_card._fetch_ledger(c, _spec()) is None
    began.wait(5)
    collection_card.invalidate_counts(c)               # the rows changed while it counted
    release.set()
    for _ in range(50):
        if not collection_card._fetch_refreshing:
            break
        time.sleep(0.02)
    assert collection_card._fetch_cache == {}, "counted before the action: discarded when it lands"


def test_api_stats_languages_are_counted_once_and_refreshed_behind(monkeypatch, tmp_path):
    """München's py-spy: /api/stats's GROUP BY over every document was
    ~6.5 s of the route, on every request."""
    from app.surfaces import api
    monkeypatch.setattr(api, "_stats_langs", {})
    calls = []

    class Con:
        def execute(self, sql):
            calls.append(sql)
            return [{"lang": "it", "books": 3, "fts_done": 3, "embed_done": 1, "tokens": 9}]

        def close(self):
            pass
    monkeypatch.setattr(api.db, "connect", lambda c: Con())
    c = SimpleNamespace(name="EUR-Lex5.next", manifest_path=tmp_path / "m.sqlite")
    assert api._langs_of(c)[0]["books"] == 3
    assert api._langs_of(c)[0]["books"] == 3
    assert len(calls) == 1, "counted once within the TTL"


def test_the_pages_counts_are_counted_once_at_the_start(monkeypatch, tmp_path):
    """München, 2026-11-29 (9201abe): /admin/library 21.9 s and /api/stats
    32.6 s on the first view after the start, 3.0 s and 0.5 s after — the
    first view paid every collection's count. The web counts them once in
    the background when it starts, with the pages' own functions."""
    calls = []
    monkeypatch.setattr(collection_card, "_document_counts", lambda c: calls.append(("counts", c.name)) or ({}, 0.0))
    monkeypatch.setattr(collection_card, "_fetch_ledger", lambda c, s: calls.append(("fetch", c.name)) or {})
    monkeypatch.setitem(web.ACQUIRE_REGISTRY, "plugin-x", SimpleNamespace(source_id="s"))

    def langs(c):
        calls.append(("langs", c.name))
        if c.name == "broken":
            raise RuntimeError("a manifest that does not read")
        return []
    cols = [SimpleNamespace(name="a", plugin="plugin-x", acquire_enabled=True, manifest_path=tmp_path / "a"),
            SimpleNamespace(name="broken", plugin="other", acquire_enabled=False, manifest_path=tmp_path / "b"),
            SimpleNamespace(name="c", plugin="other", acquire_enabled=False, manifest_path=tmp_path / "c")]
    done = collection_card.prewarm_counts(cols, langs=langs)
    assert done == {"a": ["counts", "fetch", "langs"], "broken": ["counts"], "c": ["counts", "langs"]}
    assert ("counts", "c") in calls, "one collection that fails stops none of the others"


def test_a_cold_language_count_waits_for_the_one_running(monkeypatch, tmp_path):
    from app.surfaces import api
    monkeypatch.setattr(api, "_stats_langs", {})
    started, release, counted = threading.Event(), threading.Event(), []

    class Con:
        def execute(self, sql):
            counted.append(1)
            started.set()
            release.wait(5)
            return [{"lang": "it", "books": 1, "fts_done": 1, "embed_done": 1, "tokens": 1}]

        def close(self):
            pass
    monkeypatch.setattr(api.db, "connect", lambda c: Con())
    c = SimpleNamespace(name="x", manifest_path=tmp_path / "m.sqlite")
    first = threading.Thread(target=api._langs_of, args=(c,))
    first.start()
    started.wait(5)
    second: list = []
    t2 = threading.Thread(target=lambda: second.append(api._langs_of(c)))
    t2.start()
    time.sleep(0.1)
    release.set()
    first.join(5)
    t2.join(5)
    assert counted == [1], "the second request read the first count, never a second GROUP BY"
    assert second and second[0][0]["lang"] == "it"


def test_the_start_s_prewarm_follows_the_warmup_switch(monkeypatch):
    monkeypatch.setenv("LOUISE_WARMUP", "0")
    assert web.start_prewarm() is None, "the test suite's setting: nothing counts behind a test"
    ran = []
    monkeypatch.setenv("LOUISE_WARMUP", "1")
    monkeypatch.setattr(collection_card, "prewarm_counts", lambda collections=None, langs=None: ran.append(1))
    th = web.start_prewarm()
    th.join(5)
    assert ran == [1]
