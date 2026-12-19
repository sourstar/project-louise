"""THE WEB OPENS MANIFESTS AND NEVER MAKES ONE (München, 2026-12-16,
wikipedia-nemo): its Library cards, events page and counts opened every
collection on disk with `db.connect`, which makes a missing manifest — so a
sister's make (case J, paused until her carry) was followed by an empty
manifest from the web. It held that manifest open when her carry came to
replace it (refused after 34 minutes of seeding), and the worker, whose guard
leaves alone a paused collection with NO manifest, joined her a second later.

`db.never_make_manifests()` (called by app/surfaces/web_main.py) makes `connect` raise
`db.NoManifest` for a collection with none, before any directory is made; the
pages render, she is named as being made, searches leave her out and say so."""
from __future__ import annotations

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app.engines import collections as collections_mod
from app.store import db
from app.ask import query_service
from tests.test_unreadable_manifest_pages import ADMIN, _sweep
from tests.test_web_pages import _patch_hash, _patch_health_pings


def _being_made(tmp_path, real, name="wikipedia-nemo"):
    base = tmp_path / name
    # her folder is there, made by her maker with her Codex in it (a collection
    # with no Codex is not loaded at all); what is NOT there is her manifest
    base.mkdir(parents=True, exist_ok=True)
    return replace(real, name=name, manifest_path=base / "state" / "manifest.sqlite",
                   fts_dir=base / "fts", lance_dir=base / "lancedb")


def _nothing_of_hers(c) -> bool:
    return not any(p.exists() for p in (c.manifest_path, c.manifest_path.parent, c.fts_dir, c.lance_dir))


def _web_node(monkeypatch, tmp_path, *, first: bool):
    from app.store import config
    _patch_hash(monkeypatch)
    _patch_health_pings(monkeypatch)
    monkeypatch.setattr(config, "ADMIN_TOKEN", "sekrit")
    real = collections_mod.default_collection()
    db.connect(real).close()
    her = _being_made(tmp_path, real)
    held = [her, real] if first else [real, her]
    monkeypatch.setattr(collections_mod, "load_all",
                        lambda *, skip_unreadable=False: (held, []) if skip_unreadable else held)
    monkeypatch.setattr(collections_mod, "load_public", lambda *a, **k: list(held))
    monkeypatch.setattr(db, "_MAKES_MANIFESTS", False)       # the web's process (web_main)
    return real, her


def test_a_process_that_makes_no_manifest_raises_and_makes_nothing(isolated_config, monkeypatch, tmp_path):
    real = collections_mod.default_collection()
    her = _being_made(tmp_path, real)
    monkeypatch.setattr(db, "_MAKES_MANIFESTS", False)
    with pytest.raises(db.NoManifest, match="wikipedia-nemo: no manifest yet — being made"):
        db.connect(her)
    assert _nothing_of_hers(her), "no directory, no manifest, no text index, no table"
    assert db.unreadable(db.NoManifest("x: no manifest yet")) == "x: no manifest yet"
    monkeypatch.setattr(db, "_MAKES_MANIFESTS", True)          # the worker's, or her carry's
    db.connect(her).close()
    monkeypatch.setattr(db, "_MAKES_MANIFESTS", False)
    con = db.connect(her)                                      # made: this process opens it
    try:
        assert con.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 0
    finally:
        con.close()


def test_the_web_s_entry_point_makes_no_manifest(monkeypatch):
    """Set by app/surfaces/web_main.py, not at import: a test process makes them."""
    import uvicorn
    from app.store import log_file
    from app.ask import viewing
    from app.surfaces import web_main
    assert db._MAKES_MANIFESTS, "a process that imported the app still makes manifests"
    monkeypatch.setattr(db, "_MAKES_MANIFESTS", True)
    monkeypatch.setattr(log_file, "tee_std", lambda name: None)
    monkeypatch.setattr(viewing, "serve_readers", lambda: None)
    monkeypatch.setattr(uvicorn, "main", lambda: 0)
    import signal
    before = signal.getsignal(signal.SIGTERM)
    try:
        assert web_main.main([]) == 0
    finally:
        signal.signal(signal.SIGTERM, before)
    assert db._MAKES_MANIFESTS is False


@pytest.mark.parametrize("first", [False, True], ids=["beside", "sorted-first"])
def test_a_collection_being_made_takes_no_page_down_and_gets_no_manifest(isolated_config, monkeypatch,
                                                                         tmp_path, first):
    """Every GET page and fragment renders (or answers 409 and why) while she
    has no manifest — sorted first, she is `default_collection()` — and none is
    made for her; the Library names her as being made."""
    from app.surfaces.api import app
    _real, her = _web_node(monkeypatch, tmp_path, first=first)
    with TestClient(app, raise_server_exceptions=False) as client:
        assert not _sweep(client)
        page = client.get("/admin/library", headers=ADMIN)
        assert page.status_code == 200
        assert "wikipedia-nemo" in page.text and "being made" in page.text
    assert _nothing_of_hers(her), "the web made nothing of hers"


def test_a_search_leaves_her_out_and_says_why(isolated_config, monkeypatch, tmp_path):
    real, her = _web_node(monkeypatch, tmp_path, first=False)
    assert query_service.withheld_reason(her).startswith("being made: no manifest yet")
    assert not query_service.withheld_reason(real)
    assert [c.name for c in query_service.resolve_collections(None)] == [real.name]
    assert [w["collection"] for w in query_service.withheld_from(None)] == ["wikipedia-nemo"]
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as e:
        query_service.resolve_collections(["wikipedia-nemo"])
    assert e.value.status_code == 403 and "being made" in e.value.detail
    assert _nothing_of_hers(her)
    # the web's boot check does not refuse her: a refusal would outlive her
    # carry for the web's life; once her manifest is there she is searched
    assert query_service.refuse_at_start([real, her]) == []
    monkeypatch.setattr(db, "_MAKES_MANIFESTS", True)          # her carry, or the worker
    db.connect(her).close()
    assert query_service.withheld_reason(her) is None


def test_a_route_that_writes_to_her_answers_409_never_500(isolated_config, monkeypatch, tmp_path):
    """A button pressed on her (the Library's Rescan): 409 and why, never a
    500, and nothing made; a resume's best-effort event line is left out."""
    from app.surfaces.api import app
    _real, her = _web_node(monkeypatch, tmp_path, first=False)
    monkeypatch.setattr(collections_mod, "by_name", lambda n: her if n == her.name else None)
    with TestClient(app, raise_server_exceptions=False) as client:
        r = client.post(f"/admin/library/{her.name}/discover", headers=ADMIN)
        assert r.status_code == 409 and "being made" in r.json()["detail"], (r.status_code, r.text)
        r = client.post(f"/admin/library/{her.name}/resume", headers=ADMIN)
        assert r.status_code == 200, (r.status_code, r.text)
    assert _nothing_of_hers(her)
