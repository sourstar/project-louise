"""The Library lists the reference sources, a third kind (operator,
2026-11-30: "List them as well"; docs/notes/library-references.md): one row
per registered source, read only, from the registry and `ref_meta` alone.
The counts are the ones a completed sync wrote (a COUNT over refs.db's large
tables ran past 60 s on the node), so a page view never counts, never
writes and never creates the store."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from app.store import config
from app import refs
from app.plugins.base import RefSyncState
from app.refs import listing
from app.refs import store as refs_store

FIXTURE_REFS = Path(__file__).parent / "fixtures" / "refs-mini"


def _row(rows, sid):
    return next(r for r in rows["sources"] if r["source"] == sid)


def test_a_completed_sync_writes_its_counts_and_folder(tmp_path):
    con = refs.connect(tmp_path / "refs.db")
    refs_store.sync_source(con, refs.REFS_REGISTRY["hgnc"], RefSyncState(ref_root=FIXTURE_REFS))
    info = json.loads(con.execute("SELECT sync_info FROM ref_meta WHERE source_id='hgnc'").fetchone()[0])
    assert info == {"tables": {"hgnc_gene": 4}, "src": str(FIXTURE_REFS)}


def test_a_skipped_sync_keeps_the_last_counts(tmp_path):
    con = refs.connect(tmp_path / "refs.db")
    source, state = refs.REFS_REGISTRY["hgnc"], RefSyncState(ref_root=FIXTURE_REFS)
    refs_store.sync_source(con, source, state)
    before = con.execute("SELECT sync_info, synced_at FROM ref_meta").fetchone()
    assert refs_store.sync_source(con, source, state)["skipped"] is True
    assert tuple(con.execute("SELECT sync_info, synced_at FROM ref_meta").fetchone()) == tuple(before)


def test_every_registered_source_is_listed_with_what_it_is(tmp_path):
    con = refs.connect(tmp_path / "refs.db")
    refs_store.sync_source(con, refs.REFS_REGISTRY["hgnc"], RefSyncState(ref_root=FIXTURE_REFS))
    con.close()
    shown = listing.listing(tmp_path / "refs.db")
    assert [r["source"] for r in shown["sources"]] == list(refs.REFS_REGISTRY)
    assert shown["unreadable"] is None
    hgnc = _row(shown, "hgnc")
    assert hgnc["rows"] == {"hgnc_gene": 4} and hgnc["says"] is None
    assert hgnc["synced_version"] == hgnc["version"] and hgnc["src"] == str(FIXTURE_REFS)
    assert hgnc["shared"] == listing.LOCAL_ONLY
    assert _row(shown, "normattiva-refs")["namespaces"] == ["urn", "akn"]
    assert _row(shown, "clinvar-mini")["says"].startswith("not synced yet")
    tlio = _row(shown, "tlio")
    assert tlio["license"] == "red" and tlio["credit"]
    assert tlio["ack"].startswith("not known until it is synced")
    assert all(r["title"] for r in shown["sources"]), "each says what it is (its module's first line)"


def test_a_store_synced_before_the_counts_says_not_counted_yet(tmp_path):
    path = tmp_path / "refs.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE ref_meta (source_id TEXT PRIMARY KEY, ref_version INTEGER, synced_at INTEGER)")
    con.execute("INSERT INTO ref_meta VALUES ('hgnc', 1, 1700000000)")
    con.commit()
    con.close()
    hgnc = _row(listing.listing(path), "hgnc")
    assert hgnc["rows"] is None and hgnc["says"].startswith("not counted yet")
    cols = [r[1] for r in sqlite3.connect(path).execute("PRAGMA table_info('ref_meta')")]
    assert "sync_info" not in cols, "a view migrates nothing: the store is opened read only"


def test_no_store_yet_creates_none_and_lists_every_source_unsynced(tmp_path):
    shown = listing.listing(tmp_path / "refs.db")
    assert not (tmp_path / "refs.db").exists()
    assert all(r["says"].startswith("not synced yet") for r in shown["sources"])


def test_a_view_counts_nothing(tmp_path, monkeypatch):
    con = refs.connect(tmp_path / "refs.db")
    refs_store.sync_source(con, refs.REFS_REGISTRY["hgnc"], RefSyncState(ref_root=FIXTURE_REFS))
    con.close()
    seen: list[str] = []
    real = sqlite3.connect

    def traced(*a, **k):
        c = real(*a, **k)
        c.set_trace_callback(seen.append)
        return c
    monkeypatch.setattr(listing.sqlite3, "connect", traced)
    listing.listing(tmp_path / "refs.db")
    assert seen == ["SELECT * FROM ref_meta"]


def test_a_red_source_names_its_acknowledgement_by_the_sync_s_resolution(tmp_path):
    (tmp_path / "src" / "tlio").mkdir(parents=True)
    path = tmp_path / "refs.db"
    con = refs.connect(path)
    con.execute("INSERT INTO ref_meta(source_id, ref_version, synced_at, sync_info) VALUES(?,?,?,?)",
                ("tlio", 1, 1, json.dumps({"tables": {}, "src": str(tmp_path / "src")})))
    con.commit()
    con.close()
    assert "TERMS" in _row(listing.listing(path), "tlio")["ack"]
    from app.engines import licensing
    (tmp_path / "src" / "tlio" / licensing.REF_TERMS).write_bytes(b"terms\n")
    licensing.make_ref_ack(tmp_path / "src" / "tlio")
    assert _row(listing.listing(path), "tlio")["ack"] == "acknowledged"


@pytest.fixture
def client(isolated_config, monkeypatch):
    from fastapi.testclient import TestClient

    from app.surfaces.api import app
    monkeypatch.setattr(config, "ADMIN_TOKEN", "sekrit")
    with TestClient(app) as c:
        yield c


def test_the_api_and_the_page_show_the_same_list(client):
    con = refs.connect(config.refs_db_path())
    refs_store.sync_source(con, refs.REFS_REGISTRY["hgnc"], RefSyncState(ref_root=FIXTURE_REFS))
    con.close()
    assert client.get("/api/refs").status_code == 401
    r = client.get("/api/refs", headers={"X-Admin-Token": "sekrit"})
    assert r.status_code == 200 and r.json() == listing.listing()
    page = client.get("/admin/library", headers={"X-Admin-Token": "sekrit"})
    assert page.status_code == 200
    assert "Reference sources" in page.text and 'data-reference="tlio"' in page.text
    assert "hgnc_gene 4" in page.text and listing.LOCAL_ONLY in page.text
