"""THE FETCH LEDGER'S COUNTS ARE CACHED (München's py-spy, 2026-11-29:
/admin/library 16.5 s, ~5.7 s of it the fetch_files scans of EUR-Lex5.next's
million rows, on every view): counted once, served, refreshed behind; a
first count that is still running is said, never shown as 0."""
import threading
import time
from types import SimpleNamespace

from app import web


def _spec():
    return SimpleNamespace(source_id="s", layout="one-file-per-doc", docs_by_leaf_dir=False)


def test_a_second_view_does_not_count_again(monkeypatch, tmp_path):
    monkeypatch.setattr(web, "_fetch_cache", {})
    monkeypatch.setattr(web, "_fetch_refreshing", {})
    calls = []
    monkeypatch.setattr(web, "_fetch_ledger_query",
                        lambda c, s: calls.append(1) or {"fc_total": 5, "fc_done": 3, "xc_total": 0, "xc_done": 0})
    c = SimpleNamespace(name="EUR-Lex5.next", manifest_path=tmp_path / "m.sqlite")
    assert web._fetch_ledger(c, _spec())["fc_done"] == 3
    assert web._fetch_ledger(c, _spec())["fc_done"] == 3
    assert calls == [1], "counted once within the TTL"


def test_a_slow_first_count_is_said_and_lands_later(monkeypatch, tmp_path):
    monkeypatch.setattr(web, "_fetch_cache", {})
    monkeypatch.setattr(web, "_fetch_refreshing", {})
    monkeypatch.setattr(web, "_COUNTS_COLD_WAIT_S", 0.05)
    release = threading.Event()

    def slow(c, s):
        release.wait(5)
        return {"fc_total": 7, "fc_done": 7, "xc_total": 0, "xc_done": 0}
    monkeypatch.setattr(web, "_fetch_ledger_query", slow)
    c = SimpleNamespace(name="EUR-Lex5.next", manifest_path=tmp_path / "m.sqlite")
    t0 = time.monotonic()
    assert web._fetch_ledger(c, _spec()) is None, "still counting: the card says so"
    assert time.monotonic() - t0 < 1, "the view is not held for the count"
    release.set()
    for _ in range(100):
        if web._fetch_cache:
            break
        time.sleep(0.02)
    assert web._fetch_ledger(c, _spec())["fc_total"] == 7


def test_an_action_that_changes_the_counts_drops_the_ledger(monkeypatch, tmp_path):
    """`invalidate_counts` (a reset, a rescan) drops the fetch ledger with the
    document counts: the deploy of main 544000030 stopped on two tests that
    read the counts from before their own rows changed (München, 2026-11-29)."""
    monkeypatch.setattr(web, "_fetch_cache", {})
    monkeypatch.setattr(web, "_fetch_refreshing", {})
    rows = {"fc_done": 3}
    monkeypatch.setattr(web, "_fetch_ledger_query",
                        lambda c, s: {"fc_total": 5, "fc_done": rows["fc_done"], "xc_total": 0, "xc_done": 0})
    c = SimpleNamespace(name="a", manifest_path=tmp_path / "a.sqlite")
    other = SimpleNamespace(name="b", manifest_path=tmp_path / "b.sqlite")
    assert web._fetch_ledger(c, _spec())["fc_done"] == 3
    assert web._fetch_ledger(other, _spec())["fc_done"] == 3
    rows["fc_done"] = 5
    web.invalidate_counts(c)
    assert web._fetch_ledger(c, _spec())["fc_done"] == 5, "its own ledger counted again"
    assert web._fetch_ledger(other, _spec())["fc_done"] == 3, "another collection's kept"
    rows["fc_done"] = 4
    web.invalidate_counts()
    assert web._fetch_ledger(other, _spec())["fc_done"] == 4, "no argument: every ledger"


def test_a_count_begun_before_an_action_is_not_kept(monkeypatch, tmp_path):
    monkeypatch.setattr(web, "_fetch_cache", {})
    monkeypatch.setattr(web, "_fetch_refreshing", {})
    monkeypatch.setattr(web, "_COUNTS_COLD_WAIT_S", 0.05)
    began, release = threading.Event(), threading.Event()

    def slow(c, s):
        began.set()
        release.wait(5)
        return {"fc_total": 1, "fc_done": 0, "xc_total": 0, "xc_done": 0}
    monkeypatch.setattr(web, "_fetch_ledger_query", slow)
    c = SimpleNamespace(name="a", manifest_path=tmp_path / "a.sqlite")
    assert web._fetch_ledger(c, _spec()) is None
    began.wait(5)
    web.invalidate_counts(c)               # the rows changed while it counted
    release.set()
    for _ in range(50):
        if not web._fetch_refreshing:
            break
        time.sleep(0.02)
    assert web._fetch_cache == {}, "counted before the action: discarded when it lands"


def test_api_stats_languages_are_counted_once_and_refreshed_behind(monkeypatch, tmp_path):
    """München's py-spy: /api/stats's GROUP BY over every document was
    ~6.5 s of the route, on every request."""
    from app import api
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
