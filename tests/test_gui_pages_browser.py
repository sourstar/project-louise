"""The new web interface's other pages (gui/; 07 §7.4 "Every route is public"):
the Library, the Archive, the Network, the System, Users, Connect, Debug, Help
and the login. What the pages read is what the app answers (`test_…_are_answered`),
then in a real browser: gui_library.js and gui_pages.js drive them against a node
that answers what this app answered, with the states a small node never shows;
the last tests open them on the app itself, at a phone's width too."""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.ask import users
from app.engines import collections as collections_mod
from app.store import config
from app.surfaces.api import app
from tests import browser_support
from tests.test_debug_log_browser import served
from tests.test_gui_browser import GUI, _run
from tests.test_mobile_width_browser import served as wide_node  # noqa: F401 — the fixture: ids with nothing to break on
from tests.test_public_api_admin import TOKEN
from tests.test_web_collections import _an_annotations_collection

SRC = Path(__file__).resolve().parents[1] / "gui" / "src"
in_a_browser = pytest.mark.skipif(
    not browser_support.available() or not (GUI / "index.html").is_file(),
    reason="no browser, or the web interface is not built (gui/: npm ci && npm run build): the dev image has both")
PAGES = ("library", "archive", "network", "system", "users", "connect", "debug", "help")


@pytest.fixture
def answers(isolated_config, monkeypatch):
    """What this app answers each page, on a node with a collection, its
    annotations and an archived one's card."""
    from app.engines import spaces
    from app.surfaces import web
    _an_annotations_collection(monkeypatch)
    monkeypatch.setattr(spaces, "resolve_embed_model_hash", lambda *a: ("abc123", False))
    monkeypatch.setattr(web, "_ping", lambda url: True)
    monkeypatch.setattr(config, "ADMIN_TOKEN", "sekrit")
    users.add("ada")
    asked = {"me": "/api/me", "cards": "/api/hold/collection/cards", "reader": "/api/ask/library", "show": "/api/node/show",
             "gpu": "/api/node/cards", "log": "/api/node/log", "users": "/api/users", "connect": "/api/ask/connect",
             "identity": "/api/node/identity/show"}
    with TestClient(app) as c:
        c.headers.update(TOKEN)
        got = {}
        for name, address in asked.items():
            r = c.get(address)
            assert r.status_code == 200, (address, r.text)
            got[name] = r.json()
    return got


# ---- the pages read what the API answers ------------------------------------------------

def _fields(file: str, name: str) -> set[str]:
    """The keys an interface of the pages always reads (the optional ones, `?`, are not)."""
    text = (SRC / file).read_text(encoding="utf-8")
    m = re.search(rf"interface {name}(?: extends (\w+))? \{{", text)
    assert m, f"{name} is not in {file}"
    out, depth, body = _fields(file, m[1]) if m[1] else set(), 1, ""
    for ch in text[m.end():]:
        depth += (ch in "{[(") - (ch in "}])")
        if depth == 0:
            break
        if depth == 1 and ch not in "}])":
            body += ch
    return out | set(re.findall(r"(?:^|;)\s*(\w+):", re.sub(r"//.*", "", body), re.M))


def test_what_the_pages_read_is_what_the_app_answers(answers):
    cards, system = answers["cards"], answers["show"]["system"]
    lib, sys_, net, use = "library/types.ts", "system/types.ts", "network/types.ts", "users/types.ts"
    for got, file, name in [
            (cards, lib, "Cards"), (cards["shelves"][0], lib, "Card"), (answers["reader"]["shelves"][0], lib, "CardTop"),
            (cards["annotations"][0], lib, "AnnotationsCard"), (cards["references"]["sources"][0], lib, "Reference"),
            (cards["run_modes"][0], lib, "RunMode"), (cards["shelves"][0]["license"], lib, "License"),
            (cards["shelves"][0]["copy_state"], lib, "CopyState"), (system, sys_, "SystemShown"),
            (system["models"][0], sys_, "ModelUse"), (system["modes"]["rows"][0], sys_, "ModeOfUse"),
            (answers["gpu"], sys_, "Gpu"), (answers["identity"], net, "Identity"), (answers["users"], use, "UsersAnswer"),
            (answers["users"]["users"][0], use, "Account"), (answers["users"]["collections"][0], use, "Choice"),
            (answers["connect"], "types.ts", "Connect")]:
        missing = _fields(file, name) - set(got)
        assert not missing, f"{name} ({file}) reads {missing}, which the app does not answer"


def test_the_cards_carry_the_names_and_the_modes_a_client_shows(answers):
    """07 §7.4, the keys added for the interface: a client never works out a name or a mode."""
    from app.store import display_names, node_mode, node_state
    cards = answers["cards"]
    for c in [*cards["shelves"], *cards["annotations"], *answers["reader"]["shelves"]]:
        assert c["label"] == display_names.label(c["name"])
    target = cards["annotations"][0]["targets"][0]
    assert target["target_label"] == display_names.label(target["target"]) and isinstance(target["applies_to_labels"], list)
    assert [m["state"] for m in cards["run_modes"]] == [s for s, _ in node_state.MODE_LABELS]
    for m in cards["run_modes"]:
        assert m["runs"] == sorted(node_state.MODE_RUNS[m["state"]]) and m["refused"] == node_mode.refuses(m["state"])
    assert cards["node_mode"] == node_mode.current() and answers["show"]["system"]["run_modes"] == cards["run_modes"]
    assert answers["reader"]["fetches"] == node_state.mode_runs(answers["reader"]["worker_state"], "fetch")
    assert all(r["label"] for r in answers["show"]["system"]["boot_report"])


def test_help_s_sections_are_each_in_a_tab_and_its_links_lead_somewhere():
    text = (SRC / "help/sections.tsx").read_text(encoding="utf-8")
    ids = re.findall(r"^  \{ id: '(\w+)'", text, re.M)
    assert len(ids) == len(set(ids)) >= 13
    tabs = re.findall(r"'(\w+)'", re.search(r"const TABS.*?\n\];", (SRC / "help/HelpPage.tsx").read_text(encoding="utf-8"), re.S)[0])
    assert {t for t in tabs if t.islower()} <= set(ids), "a tab names a section that is not there"
    assert set(re.findall(r'href="#(\w+)"', text)) <= set(ids)


# ---- in a browser, with the states a small node never shows ---------------------------------

def _rich(cards: dict) -> dict:
    out = copy.deepcopy(cards)
    base = out["shelves"][0]
    out.update(worker_state="running", node_mode="embed", counts_age=125.0)
    full = {**copy.deepcopy(base), "name": "gutenberg", "label": "Project Gutenberg", "share": False, "embed_mode": "lazy", "embed_mode_file": "lazy",
            "embed_blocked": [], "paused": None, "shareable": True, "share_refused": None, "counts_pending": False, "counts_age": 300.0,
            "total": 4020578, "rdf_done": 4020000, "fts_done": 3000000, "embed_done": 36000, "blocked": 3, "unindexable": 1454,
            "stage_targets": {"fetch": 10, "rdf": 4020578, "fts": 4020578, "embed": 4020578}, "stage_superseded": {"fts": 500000, "embed": 10},
            "stage_etas": {"fetch": "~5min", "rdf": None, "fts": "~3h", "embed": None}, "stage_eta_why": {"fetch": "+120/h", "rdf": None, "fts": "counted", "embed": None},
            "stage_rates": {"fetch": None, "rdf": None, "fts": 100000, "embed": None}, "embed_eta": {"best": "~2h", "current": "~9h", "current_why": "why", "rate": "+16.000/h"},
            "fetched": {"complete": False, "containers": True, "done": 1836, "total": 1836, "remote_total": 501032, "docs_total": None, "docs_done": None, "records": 12,
                        "has_extras": True, "extra_done": 1, "extra_total": 2, "source": "the origin", "label": None, "counting": False, "no_snapshot": False},
            "figures": {"side": True, "done": 90, "target": 100, "held": 120, "main_only": False, "faulted": 1, "counted_at": 1, "why": None, "behind": 5,
                        "behind_line": "5 documents are in no snapshot yet"},
            "license": {**base["license"], "class": "yellow", "needs_ack": True, "ok": False, "state": "missing"},
            "issues": {"b-code": 1, "a-code": 1200}, "grow_options": [{"name": n, "label": n.upper()} for n in ("en", "it", "de", "all")],
            "profile_mode": "additive", "profile_parts": ["en"], "extras_offered": ["epub"], "extras_held": [],
            "embed_slices": {"noun": "language", "nouns": "languages", "all": False, "smart": False, "line": "Embedded: 1 of 2 languages", "declined": 77,
                             "one_archive": False, "total": 3, "embedded": ["en"],
                             "rows": [{"name": "en", "short": "en", "label": "English", "embedded": True, "part": False, "documents": 10},
                                      {"name": "it", "short": "it", "label": "Italian", "embedded": False, "part": True, "documents": 4020}]},
            "embed_kinds": {"text": True, "images": False, "mode_off": False}, "asks_origin": True,
            "frozen": {"says": "frozen by an operator", "when": "2026-12-01"},
            "p2p": {"covered_pct": 12.5, "open": 3, "parts": 1000, "leads": 2, "left": 1, "peers": 2, "from_here": 1, "from_peers": 0},
            "gating": {"own": [{"collection": "gutenberg", "role": "document", "run_short": "ab12", "model": "m", "since_text": "03:12", "end_text": None, "alone": False}], "waiting": [], "beside": []}}
    shared = {**copy.deepcopy(base), "name": "wikipedia", "label": "Wikipedia", "share": True, "embed_mode": "p2p", "embed_mode_file": "p2p", "embed_blocked": [],
              "shareable": True, "share_refused": None, "grow_options": [{"name": "demo", "label": "demo"}, {"name": "full", "label": "full"}],
              "profile_mode": "incremental", "profile_parts": [], "embed_kinds": None, "embed_select": {"policy": "smart"}}
    out["shelves"] = [full, shared]
    out["locked"] = [{"name": "kept", "label": "Kept", "source": "origin", "reason": "locked: kept as it is", "annotations": False, "lock": True}]
    out["refused"] = [{"name": "broken", "reason": "its space does not match"}]
    offer = {"collection_id": "sha256:" + "ab" * 32, "lineage_id": "sha256:" + "ab" * 32, "relation": "root", "title": "The Met", "plugin": "met", "summary": "Objects",
             "license": "green", "privacy": "public", "publication": "open", "first_seen": "2026-12-01", "announced_by": "k", "superseded_by": None, "codex_known": True,
             "takeable": True, "waiting": "", "served_by": [{"key": "k" * 40, "address": "10.0.0.1:1", "snapshot_id": "s1", "members": 1}]}
    out["offered"] = [offer, {**offer, "collection_id": "sha256:" + "cd" * 32, "title": "Louvre", "takeable": False, "waiting": "no snapshot is served yet"}]
    out["archive"] = [{"name": "old", "label": "Old laws", "state": "shelved", "online": False, "locked": False, "annotations": False, "where": "the data pool",
                       "owed": ["its folder to move to the archive root"], "progress": "moved 1 of 2 GB", "said": "begun", "said_at": "03:12", "share": True, "shareable": True,
                       "share_not_served": None, "acts": [{"act": "unshelf", "to": "ready", "label": "Unshelf"}, {"act": "box", "to": "boxed", "label": "Box"}]}]
    out["plugins"], out["plugin_recipes"] = ["gutenberg", "met"], {"gutenberg": "recipes/gutenberg.toml"}
    return out


def _gpu(empty: dict) -> dict:
    gib = 2 ** 30
    row = {"model": "vega-nemotron", "shown": "Nemotron 3 Embed 1B", "backend": "llama-cpp", "vram": 8 * gib, "uses": ["gutenberg: embedding"], "paged": gib, "parked": False, "louise": True}
    other = {**row, "model": "x", "shown": "x", "uses": [], "louise": False, "vram": 4 * gib, "paged": 0}
    return {**empty, "state": "ok", "busy_now": {"0000:03:00.0": [0.87, 58.0]}, "notes": ["a note of the probe"],
            "models": {"rows": [row, other], "asked": ["u"], "failed": ["http://b: no answer"], "louise": 8 * gib, "other": 4 * gib}, "cpu": [{**other, "vram": 0}], "unplaced": [],
            "governor": {"state": "running", "pinned": True, "hold_mhz": 2400, "rest_mhz": 400, "max_mhz": 2800,
                         "level": {"name": "quiet", "via": "power1_max", "power_w": 190, "fan": "auto", "clamped": {"power": "at 200 W"}}},
            "throughput": {"now": {"tokens_known": True, "tokens_per_s": 16321.4, "tokens_per_text": 402.2, "busy": 0.9, "tokens": 100, "texts": 5, "untold": 0, "models": {"a": 75, "b": 25}},
                           "embedding": 2, "now_minutes": 5, "levels_hours": 24, "left": [[12, "a person's query held the card in"]],
                           "levels": [{"collections": 1, "minutes": 1200, "tokens_per_s": 15000.0, "tokens_per_text": 400.0, "busy": 0.95, "p10": 1.0, "median": 2.0, "p90": 3.0, "names": {"g": 3}}]},
            "devices": [{"card": "card0", "pdev": "0000:03:00.0", "driver": "xe", "vendor_id": "8086", "device_id": "e223", "vendor": "Intel", "name": "Arc Pro B70", "vram_total": 32 * gib,
                         "vram_used": 14 * gib, "used": 14 * gib, "free": 18 * gib, "used_pct": 43.75, "attributed": 12 * gib, "unattributed": 2 * gib, "processes": [{}],
                         "models": {"rows": [row, other], "asked": ["u"], "failed": [], "louise": 8 * gib, "other": 4 * gib},
                         "bar": {"louise": 25.0, "other": 12.5, "outside": 6.25, "outside_bytes": 2 * gib, "free": 56.25},
                         "paging": {"cpu": "Ryzen", "paged": 3 * gib, "paged_pct": 5.0, "other": 20 * gib, "other_pct": 40.0, "available": 27 * gib, "total": 50 * gib, "scale": 40 * gib, "floor": 10 * gib},
                         "sensors": {"fans": [900], "temps": [["pkg", 61.0]], "power_w": 180.0, "power_cap_w": 230.0, "clock_mhz": 2400, "clock_max_mhz": 2800}}]}


@pytest.fixture
def written(answers, tmp_path):
    out = {**answers, "cards": _rich(answers["cards"]), "gpu": _gpu(answers["gpu"])}
    system = out["show"]["system"]
    system["health"] = [{"names": ["chat"], "url": "http://a", "ok": True}, {"names": ["rerank"], "url": "http://b", "ok": False}]
    # a pin as model_pins.status() gives it: its holders a mapping of name to renewal time
    system["model_pins"] = {"pins": [{"model": "vega-nemotron", "server": "http://a", "prior": False,
                                      "holders": {"worker embed gutenberg": 1766700000.0, "a gate": 1766700001.0}}], "stuck": [], "failures": {"count": 1, "recent": []},
                            "shown": {"count": 1, "fresh": 1, "recent": [{"at": 1, "call": "pin", "model": "m", "server": "s", "holder": "a gate", "collection": None, "detail": "refused"}]}}
    system["server_models"] = ["big-model", "small-model"]
    out["log"] = {"events": [{"ts": 1766700000.0, "level": "error", "collection": "gutenberg", "stage": "embed", "doc_uid": "7", "message": "<b>it broke</b>"}]}
    out["options"] = {}
    out["users"]["voices"] = [{"name": "Ada", "voice": "v1", "language": "it"}, {"name": "Node", "voice": "v0", "language": None}]
    out["users"]["default_voice"] = "v0"
    for name, body in out.items():
        (tmp_path / f"{name}.json").write_text(json.dumps(body), encoding="utf-8")
    return tmp_path


@in_a_browser
@pytest.mark.own_refs("*.json", "*.json#*")
@pytest.mark.parametrize("script", ["gui_library.js", "gui_pages.js"])
def test_the_pages_do_what_the_old_ones_did(written, script):
    _run(script, written, GUI)


@in_a_browser
def test_every_page_opens_on_the_app_itself_and_an_act_reaches_the_file(isolated_config, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_TOKEN", "sekrit")
    _, token = users.add("ada")
    users.set_profile("ada", debug=True)
    path = collections_mod.config_toml_path("gutenberg")
    before = path.read_text(encoding="utf-8")
    with served(monkeypatch) as address:
        _run("gui_real_pages.js", address, "sekrit", token)
    after = path.read_text(encoding="utf-8")
    assert "Books of Gutenberg" in after and "Books of Gutenberg" not in before


@in_a_browser
def test_no_page_is_wider_than_a_phone(wide_node, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ADMIN_TOKEN", "sekrit")
    _run("mobile_width.js", wide_node, 360, *[f"/app/{p}" for p in (*PAGES, "login")])

