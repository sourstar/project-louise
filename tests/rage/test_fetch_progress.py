"""app/rage/fetch_progress.py: a known total is shown, whoever fetches
(operator, 2026-12-03, "Make it part of RAGE API")."""
import json
from types import SimpleNamespace

from app import db
from app.acquire import engine
from app.rage import fetch_progress


def test_shown_where_the_worker_fetches_or_a_pass_recorded_the_origins_total(tmp_path):
    from app import collections as collections_mod
    c = collections_mod.Collection(
        name="met", plugin="met", profile=None, embed_mode_default=None, corpus_dir=tmp_path / "corpus",
        manifest_path=tmp_path / "m" / "manifest.db", fts_dir=tmp_path / "m" / "fts",
        lance_dir=tmp_path / "m" / "lancedb")
    con = db.connect(c)
    spec = object()
    assert not fetch_progress.shows(c, None, con), "no acquisition spec: no bar"
    assert not fetch_progress.shows(c, spec, con) and fetch_progress.listing(con) is None
    db.set_control(con, engine.LISTING_KEY, json.dumps({"files_total": 503_521, "docs_total": 503_521}))
    con.commit()
    assert fetch_progress.shows(c, spec, con) and fetch_progress.listing(con)["docs_total"] == 503_521
    assert fetch_progress.shows(c, spec), "its own connection where none is given"
    assert fetch_progress.profile(c) is None, "the listing names no profile"
    db.set_control(con, engine.LISTING_KEY, json.dumps({"files_total": 503_521, "profile": "full"}))
    con.commit()
    assert fetch_progress.profile(c) == "full", "the card's profile where the file names none"
    con.close()
    assert fetch_progress.shows(SimpleNamespace(acquire_enabled=True), spec), "the worker fetches it"
