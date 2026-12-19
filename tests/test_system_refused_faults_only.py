"""The System page's "Refused collections" lists FAULTS only (operator,
2026-12-09: "System, Refused collections: the offline collections shall not
be listed"): a collection kept on purpose — offline, locked — is the
operator's act, on the Archive tab or its Library card."""
from pathlib import Path

from app.engines import collections as collections_mod
from tests.test_web_compact_details import client  # noqa: F401 — a fixture


def test_an_offline_collection_is_not_among_the_refused(client, monkeypatch):
    Refusal = collections_mod.Refusal
    fake = (Refusal("shelved-one", Path("/c/shelved-one.toml"), "offline (boxed)", kept=True),
            Refusal("broken-one", Path("/c/broken-one.toml"), "names no encoder this node runs"))
    real = collections_mod.load_all

    def load_all(*a, **k):                  # what this node's files gave, and the two
        out = real(*a, **k)
        collections_mod._REFUSALS = (*collections_mod._REFUSALS, *fake)
        return out
    monkeypatch.setattr(collections_mod, "load_all", load_all)
    monkeypatch.setattr(collections_mod, "_REFUSALS", fake)
    page = client.get("/admin/system").text
    assert "broken-one" in page and "names no encoder this node runs" in page
    assert "shelved-one" not in page
