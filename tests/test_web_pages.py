"""P0.6 acceptance: Ask/Library/Network/System pages render from fixture
manifests over real (non-mocked) code paths; admin routes are gated by a
single ADMIN_TOKEN (header or /admin/login cookie); reader-facing routes
stay open with no token at all — "Ask is LAN-open read-only"
(architecture-v2.md §15).
"""
import os
import re
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.engines import collections as collections_mod, spaces
from app.store import config, db, fts
from app.surfaces import web
from app.node import collection_card
from app.surfaces.api import app


def _patch_hash(monkeypatch, value="abc123", weak=False):
    monkeypatch.setattr(spaces, "resolve_embed_model_hash", lambda *a: (value, weak))


def _patch_health_pings(monkeypatch):
    # web._ping(), not httpx.Client.get — patching the latter globally would
    # also break TestClient itself, since it's httpx-based.
    monkeypatch.setattr(web, "_ping", lambda url: True)


def _chunk(uid, native_id, seq, chapter, text):
    return {"id": f"{uid}:{seq}:1", "book_id": native_id, "seq": seq,
            "chapter": chapter, "text": text, "tokens": max(1, len(text) // 4)}


def _seed_one_book():
    collection = collections_mod.default_collection()
    con = db.connect(collection)
    uid = "gutenberg:1"
    con.execute(
        "INSERT INTO documents(uid,source,native_id,path,lang,title,authors,rdf_done,fts_done,"
        "updated_at) VALUES(?,?,?,?,?,?,?,1,1,?)",
        (uid, "gutenberg", "1", "/fake/1", "en", "The Lighthouse Keeper", "A. Author",
         int(time.time())))
    fts.index_book("en", 1, [_chunk(uid, 1, 0, "Chapter I",
                    "the lighthouse keeper lit the lamp every single night")], collection)


@pytest.fixture
def client(isolated_config, monkeypatch):
    _patch_hash(monkeypatch)
    _patch_health_pings(monkeypatch)
    monkeypatch.setattr(config, "ADMIN_TOKEN", "sekrit")
    with TestClient(app) as c:
        yield c


def test_ask_page_renders_open_without_auth(client):
    r = client.get("/ask")
    assert r.status_code == 200
    assert "Ask" in r.text


def test_static_assets_the_new_pages_reference_are_actually_served(client):
    # base.html links these; index.html never needed a static mount at all
    # (fully self-contained inline CSS/JS) so this was a real gap until it
    # was added alongside the new pages.
    r = client.get("/static/admin.css")
    assert r.status_code == 200 and "nav{" in r.text
    r = client.get("/static/vendor/htmx.min.js")
    assert r.status_code == 200 and len(r.content) > 1000


def test_the_logo_is_top_left_on_every_page_and_served_small(client):
    # operator, 2026-11-13: "Top left, properly scaled and reduced in size". base.html carries it, so
    # every page has it; the file served is the reduced one (2x of the 56 px shown), not the README's 1 MB
    page = client.get("/ask").text
    assert '<a href="/" class="logo"' in page and 'src="/static/logo.png' in page
    # the tab icon and the phone's home-screen icon, the same mark (operator, through the coordinator: "A")
    assert 'rel="icon" type="image/png" sizes="32x32" href="/static/favicon-32.png' in page
    assert 'rel="apple-touch-icon" sizes="180x180" href="/static/apple-touch-icon.png' in page
    for name, side in (("logo.png", 112), ("favicon-32.png", 32), ("apple-touch-icon.png", 180)):
        r = client.get(f"/static/{name}")
        assert r.status_code == 200 and r.headers["content-type"] == "image/png", name
        b = r.content
        assert b[:8] == b"\x89PNG\r\n\x1a\n" and len(b) < 64 * 1024, name
        assert int.from_bytes(b[16:20], "big") == side and int.from_bytes(b[20:24], "big") == side, name
    css = client.get("/static/admin.css").text
    assert "nav a.logo{position:absolute;left:16px;top:14px" in css
    # a phone keeps it top left as well (operator, 2026-11-14: "on the upper left"), not in the centred column;
    # the name sits on its middle and the menu starts below it (2026-11-15, 2026-11-16: measured in a
    # browser by tests/test_header_logo_browser.py)
    assert "nav a.logo{left:10px}" in css and "nav a.logo{top:10px}" in css
    assert "min-height:56px;display:flex;align-items:center" in css and "nav .brand{min-height:36px}" in css


def test_the_logo_background_is_transparent(client):
    # operator, 2026-11-14: "Logo's background shall be transparent": the page's colour shows through, on
    # every theme; the corners are fully transparent, the mark itself opaque
    import io
    Image = pytest.importorskip("PIL.Image")      # in the app's image (12.3), not a direct requirement
    b = client.get("/static/logo.png").content
    assert b[25] == 6, "colour type 6 = RGBA"
    img = Image.open(io.BytesIO(b))
    assert img.mode == "RGBA"
    alpha = img.getchannel("A")
    w, h = img.size
    for xy in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)):
        assert alpha.getpixel(xy) == 0, xy
    assert alpha.getextrema() == (0, 255)


def test_ask_query_shows_hit_with_local_verification_badge(client):
    _seed_one_book()
    r = client.post("/ask/query", json={"query": "lighthouse keeper", "mode": "fts"})
    assert r.status_code == 200
    assert "local ✓" in r.text
    assert "lighthouse" in r.text.lower()


def test_browser_page_navigation_redirects_to_login_not_401(client):
    """A human hitting an admin PAGE without a session gets the login form
    with a return path — only clients that accept text/html, so the API
    contract (bare 401) is untouched."""
    r = client.get("/admin/library", headers={"Accept": "text/html"},
                   follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/admin/login?next=/admin/library"


def test_htmx_fragment_polling_still_gets_401_not_a_redirect(client):
    # htmx would happily swap the login page into a log fragment — it must
    # see the honest 401 instead
    r = client.get("/admin/system/log",
                   headers={"Accept": "text/html", "HX-Request": "true"},
                   follow_redirects=False)
    assert r.status_code == 401


def test_legacy_dashboard_is_gone_root_goes_to_ask(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code in (302, 307)
    assert r.headers["location"] == "/ask"


def test_help_page_is_open_and_documents_the_platform(client):
    r = client.get("/help")
    assert r.status_code == 200
    for anchor in ("Embedding safety", "backend gate", "EMBED_BATCH=1",
                    "Adding a collection", "collections/", "hold collection ack",
                    "What a profile is", "starter", "grow profile",
                    "Reusing published embeddings", "genesis import",
                    "CLI reference", "Troubleshooting"):
        assert anchor in r.text, f"help page must document: {anchor}"


def test_a_llama_model_in_use_is_said_built_with_llama_in_help(client):
    """The Llama 3.2 Community License asks a service built on a Llama model
    to display "Built with Llama" prominently, on its interface, about page or
    documentation (2026-11-12: the reranker of most collections,
    llama-nemotron-rerank-1b-v2, is fine-tuned from Llama 3.2 1B). Help says it,
    and only Help (operator, 2026-11-12: "Move Built with Llama in the help
    section"); when the model leaves, this test says to take the line out."""
    from pathlib import Path
    models = Path(__file__).parents[1] / "deploy/vega/stage/models"
    shipped = models / "louise-rerank-nemotron-1b.yaml"
    ask, help_page = client.get("/ask").text, client.get("/help").text
    assert "Built with Llama" not in ask, "in the help section, not on Ask"
    # whether a Llama model ships is the REPO's question, asked where its
    # deploy tree is: the app image copies app/, tools/ and calibration/ only,
    # and read a missing tree as "no Llama model" (München, 2026-11-13: red in
    # the staged image, green in the checkout). The panel is checked everywhere
    if models.is_dir() and not shipped.exists():
        assert "Built with Llama" not in help_page, "no Llama model ships: take the attribution out"
        return
    panel = help_page[help_page.index('<div class="panel" id="models">'):]
    panel = panel[:panel.index("</div>")]
    assert "Built with Llama" in panel and "llama-nemotron-rerank-1b-v2" in panel
    assert "https://www.llama.com/llama3_2/license/" in panel and "https://openmdw.ai/license/1-1/" in panel
    assert "Copyright © Meta Platforms, Inc. All Rights Reserved." in panel
    assert '["Basics", ["overview", "models",' in help_page, "on the first tab, where Help opens"


def test_a_phone_keeps_no_hover_look_on_the_voice_buttons(client):
    """A phone keeps :hover on the button last tapped: the microphone kept
    its accent border after speaking, red in the warm themes (operator,
    2026-11-12: "the button remains red")."""
    page = client.get("/ask").text
    assert "@media (hover:none){.voice-btn:not(.rec):not(.on):hover{border-color:var(--line)}}" in page


def test_ui_is_rebranded_no_legacy_name_or_link(client):
    r = client.get("/ask")
    # the header names the project, not the container (operator, 2026-10-30)
    assert '<div class="brand">Project Louise</div>' in r.text and "<title>Ask — Project Louise</title>" in r.text
    assert "gutenberg-rag" not in r.text
    assert "legacy dashboard" not in r.text


def test_admin_routes_require_token(client):
    r = client.get("/admin/library")
    assert r.status_code == 401

    r = client.get("/admin/library", headers={"X-Admin-Token": "wrong"})
    assert r.status_code == 401

    r = client.get("/admin/library", headers={"X-Admin-Token": "sekrit"})
    assert r.status_code == 200


def test_admin_token_unset_locks_out_entirely(client, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_TOKEN", "")
    r = client.get("/admin/library", headers={"X-Admin-Token": "anything"})
    assert r.status_code == 401


def test_admin_login_cookie_authorizes_subsequent_navigation(client):
    r = client.post("/admin/login", json={"token": "wrong"})
    assert r.status_code == 401

    r = client.post("/admin/login", json={"token": "sekrit"})
    assert r.status_code == 200
    assert "admin_token" in r.cookies

    r = client.get("/admin/library")   # TestClient persists cookies across calls
    assert r.status_code == 200


def test_the_name_is_centred_above_the_menu_and_no_search_button_is_lit(client):
    """The operator (2026-10-30): the application's name at the centre on
    top, the menu entries below it; on Ask neither search button lit at
    rest (a lit one read as already pressed)."""
    html = client.get("/ask").text
    nav = html[html.index("<nav>"):html.index("</nav>")]
    assert nav.index('<div class="brand">Project Louise</div>') < nav.index('<div class="menu">') \
        < nav.index('href="/ask"')
    assert 'class="primary"' not in html[html.index('id="q"'):html.index('id="results"')]
    css = (Path(web.__file__).parents[1] / "static" / "admin.css").read_text()
    assert "nav{display:flex;flex-direction:column;align-items:center" in css


def test_four_themes_each_reader_chooses_and_each_defines_every_colour(client):
    """The operator (2026-10-30): "Themes, make them selectable by the user,
    I like them all" — Slate, Kelsch, Grès des Vosges and Colmar, chosen in
    the menu, kept in the reader's browser and applied before the page
    draws; every theme sets every colour the pages use."""
    import re
    html = client.get("/ask").text
    assert html.index("localStorage.getItem('louise-theme')") < html.index("<body>"), "set before drawing"
    themes = re.findall(r'<option value="([a-z]*)">', html[html.index('id="theme"'):html.index("</select>")])
    assert themes == ["", "kelsch", "gres", "colmar"]
    css = (Path(web.__file__).parents[1] / "static" / "admin.css").read_text()
    base = set(re.findall(r"--([a-z0-9]+):", css[css.index(":root{"):css.index("}", css.index(":root{"))])) - {"mono"}
    for t in themes[1:]:
        block = css[css.index(f':root[data-theme="{t}"]{{'):]
        block = block[:block.index("}")]
        assert set(re.findall(r"--([a-z0-9]+):", block)) == base, t
        assert "color-scheme:" in block
    pages = [css] + [p.read_text() for p in (Path(web.__file__).parents[1] / "templates").rglob("*.html")]
    for literal in ("#233240", "#b9c8d2", "#9fb0bc"):
        assert sum(t.count(literal) for t in pages) == (1 if literal != "#9fb0bc" else 0), literal


def test_one_ask_button_a_switch_and_the_settings_out_of_the_way(client):
    """The operator (2026-10-30): "ask and search are confusing" — one Ask
    button, a switch "Search only" / "AI summary", and the settings a
    reader need not touch behind one closed line."""
    html = client.get("/ask").text
    # the question's form ends where the answer pane begins: the answer's own
    # buttons (read aloud, save pdf) are the answer's, not the form's
    form = html[html.index('id="q"'):html.index('id="answer-pane"')]
    # Ask, and Abort while the question is being answered (operator, 2026-11-25);
    # beside it Follow up, while the page holds a conversation (2026-12-12)
    assert form.count("<button") == 2 and 'id="ask-btn" onclick="askOrAbort()"' in form
    assert '>Ask</button>' in form and 'id="follow-btn" type="button" hidden onclick="followUp()"' in form
    assert "<span>Search only</span></label>" in form and "<span>Search + AI summary</span></label>" in form
    assert "Ask (RAG)" not in html and 'onclick="search()"' not in form
    settings = form[form.index('<details class="settings">'):form.index("</details>")]
    for control in ('id="mode"', 'id="limit"', 'id="rerank-depth"', 'id="lang-scope"'):
        assert control in settings, control
    assert 'id="lang"' in form and 'id="lang"' not in settings, "the results' language stays in sight"
    assert "function go(){return running(()=>howAsk()==='search'?search():ask())}" in html


def test_admin_login_takes_the_token_as_copied_with_its_spaces(client):
    """/login stripped the pasted token and /admin/login did not: a newline
    or space a copy picked up refused the right token (2026-10-30)."""
    r = client.post("/admin/login", json={"token": " sekrit\n"})
    assert r.status_code == 200
    client.cookies.clear()
    client.cookies.set("admin_token", r.cookies["admin_token"])
    assert client.get("/admin/library").status_code == 200, "the cookie holds the token, not its spaces"


def test_reader_routes_stay_open_with_no_token(client):
    _seed_one_book()
    checks = [
        ("get", "/api/status", {}),
        ("get", "/api/stats", {}),
        ("get", "/api/events", {}),
        ("get", "/api/books", {}),
        ("post", "/api/search", {"json": {"query": "lighthouse", "mode": "fts"}}),
    ]
    for method, path, kwargs in checks:
        r = getattr(client, method)(path, **kwargs)
        assert r.status_code != 401, f"{path} must stay open (no admin token supplied)"


def test_mutating_routes_are_gated(client):
    checks = [
        ("post", "/api/control", {"json": {"state": "running"}}),
        ("post", "/api/scope", {"json": {}}),
        ("post", "/api/discover", {}),
        ("post", "/api/reset", {"json": {"stage": "errors"}}),
    ]
    for method, path, kwargs in checks:
        r = getattr(client, method)(path, **kwargs)
        assert r.status_code == 401, f"{path} must require admin token"


def test_library_page_renders_shelf_card(client):
    r = client.get("/admin/library", headers={"X-Admin-Token": "sekrit"})
    assert r.status_code == 200
    # the default fixture collection has acquire_enabled=False, so the
    # "fetched" stage bar is honestly absent — its n/a explanation stands in
    assert "fetch stage: off" in r.text
    assert ">parsed</span>" in r.text
    assert ">indexed</span>" in r.text and ">embedded</span>" in r.text
    assert "grow profile" in r.text


def test_a_known_total_is_shown_as_a_fetch_bar_whoever_fetches(client):
    """Operator, 2026-12-03: "The Met collection: if the total number of the
    entries is known, it shall be shown in a fetch bar" — "Make it part of
    RAGE API" (app/rage/fetch_progress.py). The Met is fetched by an operator
    pass, its file states no acquire_enabled: the card showed no bar though
    the listing's 503,521 objects were recorded."""
    import json
    from app.engines import collections as collections_mod
    from app.acquire import engine
    c = collections_mod.load_all()[0]
    con = db.connect(c)
    db.set_control(con, engine.LISTING_KEY, json.dumps({
        "files_total": 503_521, "bytes_total": 0, "docs_total": 503_521, "layout": "one-dir-per-doc",
        "extra_files_total": 0, "extra_bytes_total": 0, "profile": c.profile, "ts": int(time.time())}))
    con.commit()
    con.close()
    collection_card._fetch_cache.clear()
    text = client.get("/admin/library", headers={"X-Admin-Token": "sekrit"}).text
    assert "fetch stage: off" not in text and ">fetched</span>" in text
    i = text.index(">fetched</span>")
    assert "/ 503.521" in text[i:i + 600], text[i:i + 600]
    assert "/ 503.521 · 0,0 %" in text[i:i + 600], "its share, as the other stages show it (2026-12-06)"


def test_network_page_honest_empty_state(client):
    r = client.get("/admin/network", headers={"X-Admin-Token": "sekrit"})
    assert r.status_code == 200
    assert "not yet available" in r.text


def test_bandwidth_payload_reports_real_per_class_rates(isolated_config):
    # Not driving the live /admin/network/bandwidth/stream endpoint here: its
    # generator runs forever (by design — a real SSE feed), and a sync
    # generator blocked in time.sleep() inside a worker thread can't be
    # reliably cancelled mid-sleep by anyio, making an in-process end-to-end
    # consumption a hang risk. _bandwidth_payload() is the same payload the
    # endpoint yields every 2s.
    payload = web._bandwidth_payload()
    for direction in ("down", "up"):
        assert set(payload[direction]) == {"interactive", "delta", "backfill", "archive", "seeding"}
    assert "schedule" in payload["limits"]


def test_bandwidth_override_is_tier3_and_expires(client):
    r = client.post("/admin/network/bandwidth/override",
                     json={"rate": "10Mbit", "hours": 6},
                     headers={"X-Admin-Token": "sekrit"})
    assert r.status_code == 200
    assert r.json()["rate_bps"] == 1_250_000

    # in state/node.sqlite, where the worker reads it (app/store/node_state.py)
    from app.store import node_state
    assert node_state.bandwidth_override() == 1_250_000
    # never written to platform.toml — the file always wins on restart
    assert not (Path(os.environ["CONFIG_DIR"]) / "platform.toml").exists()

    r = client.post("/admin/network/bandwidth/override", json={"rate": None},
                     headers={"X-Admin-Token": "sekrit"})
    assert r.status_code == 200
    assert node_state.bandwidth_override() is None


def test_bandwidth_override_rejects_a_malformed_rate(client):
    r = client.post("/admin/network/bandwidth/override", json={"rate": "400Furlongs"},
                     headers={"X-Admin-Token": "sekrit"})
    assert r.status_code == 400


def test_bandwidth_override_requires_admin(client):
    r = client.post("/admin/network/bandwidth/override", json={"rate": "1Mbit"})
    assert r.status_code == 401


def test_system_page_shows_platform_toml_tier2_rows(client):
    r = client.get("/admin/system", headers={"X-Admin-Token": "sekrit"})
    assert r.status_code == 200
    assert "platform.toml" in r.text
    assert "bandwidth.schedule" in r.text
    assert "transfer.workers" in r.text
    assert "ask.latency_budget_ms" in r.text, "the reranker's budget (07 §7.8)"


def test_the_system_page_shows_each_collections_reranker_and_pings_it(isolated_config,
                                                                     monkeypatch):
    """The page listed RERANK_URL "(disabled)" and every collection's
    encoder, and no collection's reranker — while each collection's own
    [reranker] was live (2026-09-15)."""
    import dataclasses
    rr = collections_mod.RerankRecipe(url="http://gpu:30447/v1/rerank", api="jina",
                                      model="bge-reranker-v2-m3")
    c = dataclasses.replace(collections_mod.default_collection(), reranker=rr)
    monkeypatch.setattr(collections_mod, "load_all", lambda **kw: [c])
    monkeypatch.setattr(web, "_ping", lambda url: True)
    eff = web._effective_config()
    assert eff["tier2"][0]["reranker"] == "bge-reranker-v2-m3 @ http://gpu:30447/v1/rerank (jina)"
    assert eff["tier2_platform"]["ask.latency_budget_ms"] == 8000
    assert any(h["url"] == rr.url and f"{c.name}.rerank" in h["names"]
               for h in web._health_pings())


def test_system_page_renders_effective_config_and_boot_report(client):
    r = client.get("/admin/system", headers={"X-Admin-Token": "sekrit"})
    assert r.status_code == 200
    assert "Tier 1" in r.text and "Tier 2" in r.text and "Tier 3" in r.text
    assert "Boot-validation report" in r.text


def _model_inputs(html: str) -> dict[str, str]:
    # the Models panel's own inputs (the Mode panel above it has its budgets'),
    # and its drop-downs' selected options (the chat fields, 2026-11-28)
    models = html[html.index('id="sys-models"'):]
    out = dict(re.findall(r'<input name="([a-z_]+)" value="([^"]*)"', models))
    for name, body in re.findall(r'<select name="([a-z_]+)"[^>]*>(.*?)</select>', models, re.S):
        chosen = re.search(r'<option value="([^"]*)" selected', body)
        out[name] = chosen.group(1) if chosen else ""
    return out


@pytest.fixture
def models_page(client, monkeypatch):
    """The System page against an empty platform.toml in this test's CONFIG_DIR, the model
    server not asked, and config's two models resolved from the file (not a static patch)."""
    import os
    from pathlib import Path
    from app.surfaces import api
    from app.store import config
    monkeypatch.setattr(api, "_models_at", lambda url, timeout=3.0: ["chat-a", "chat-b", "madlad-f16"])
    for name in ("CHAT_MODEL", "TRANSLATE_MODEL"):
        if name in vars(config):        # an earlier test's patch, undone to a static value
            monkeypatch.delattr(config, name)
    monkeypatch.setattr(config, "ENV_CHAT_MODEL", "chat-env")
    monkeypatch.setattr(config, "ENV_TRANSLATE_MODEL", "madlad-env")
    path = Path(os.environ["CONFIG_DIR"]) / "platform.toml"
    path.write_text('# the node\n[speech]\nstt_model = "stt-x"\nvad_model = "vad-x"\n\n[ask]\nlatency_budget_ms = 9000\n',
                    encoding="utf-8")
    return client, path


def test_system_page_shows_the_node_models(models_page):
    # operator, 2026-11-15: "In system I don't see any settings for chat, vad, stt, tts and translator, add them"
    client, _ = models_page
    html = client.get("/admin/system", headers={"X-Admin-Token": "sekrit"}).text
    assert 'id="sys-models"' in html and 'action="/admin/system/models"' in html
    # the two chat settings (operator, 2026-11-25), each the environment's until set
    assert _model_inputs(html) == {"chat_large": "chat-env", "chat_small": "chat-env", "chat": "chat-env",
                                   "translate": "madlad-env", "image_to_text": "", "speaker": "", "reading": "",
                                   "stt_model": "stt-x", "vad_model": "vad-x", "tts_model": "", "tts_voice": "", "admin_voices": "",
                                   "synthetic_voices": "", "tts_steps": ""}, \
        "the readers' synthetic voices too (2026-11-16), and the steps of a synthesis (2026-11-25)"
    # the steps are a NUMBER the admin picks, within the range the file accepts (operator, 2026-11-25:
    # "in the web gui I shall be able to select the number of steps from the admin account")
    steps = re.search(r'<input name="tts_steps"[^>]*>', html).group(0)
    assert 'type="number"' in steps and 'min="4"' in steps and 'max="64"' in steps and 'list=' not in steps
    assert '<option value="madlad-f16">' in html, "the server's models as suggestions"


def test_the_models_are_edited_from_the_page(models_page):
    # operator, 2026-11-15: "I want them to be editable from the page for quick testing"
    import tomllib
    from app.store import config
    client, path = models_page
    form = {"chat_small": "chat-b", "chat_large": "chat-env", "translate": "madlad-env",
            "reading": "la = index-x, GRC = index-y",
            "stt_model": "stt-x", "vad_model": "", "tts_model": "tts-z", "tts_voice": "v1", "tts_steps": "24"}
    r = client.post("/admin/system/models", data=form, headers={"X-Admin-Token": "sekrit"}, follow_redirects=False)
    assert r.status_code == 303 and "models_saved=1" in r.headers["location"]
    text = path.read_text(encoding="utf-8")
    got = tomllib.loads(text)
    assert got["models"] == {"chat_small": "chat-b"}, "the environment's own value writes no key"
    assert got["translate"]["reading"] == {"la": "index-x", "grc": "index-y"}
    assert got["speech"] == {"stt_model": "stt-x", "tts_model": "tts-z", "tts_voice": "v1", "tts_steps": "24"}
    assert text.startswith("# the node\n") and got["ask"] == {"latency_budget_ms": 9000}, "the rest of the file kept"
    # in force at once: every reader asks the file — the small one is embed
    # mode's; a node never switched is in custom mode, whose model is
    # `[models] chat`, here the environment's
    assert config.chat_model_for("embed") == "chat-b" and config.TRANSLATE_MODEL == "madlad-env"
    assert config.chat_model_for("query") == "chat-env" and config.CHAT_MODEL == "chat-env"
    html = client.get("/admin/system", headers={"X-Admin-Token": "sekrit"}).text
    assert _model_inputs(html)["chat_small"] == "chat-b" and "over the environment's chat-env" in html
    # empty: back to the environment's
    r = client.post("/admin/system/models", data={**form, "chat_small": ""}, headers={"X-Admin-Token": "sekrit"},
                    follow_redirects=False)
    assert "models" not in tomllib.loads(path.read_text(encoding="utf-8")) or \
        "chat_small" not in tomllib.loads(path.read_text(encoding="utf-8"))["models"]
    assert config.CHAT_MODEL == "chat-env"


def test_the_image_to_text_model_is_set_from_the_page(models_page):
    """Operator, 2026-11-29: "Add in the configuration parameters a model for
    image to text". `[models] image_to_text`, a drop-down of the model
    server's models; unset, none — no chat model stands in for it."""
    import tomllib
    from app.store import config
    client, path = models_page
    html = client.get("/admin/system", headers={"X-Admin-Token": "sekrit"}).text
    assert "image to text" in html and '<select name="image_to_text"' in html
    assert "none — no picture is described here" in html
    assert config.image_to_text_model() is None
    r = client.post("/admin/system/models", data={"image_to_text": "chat-b"},
                    headers={"X-Admin-Token": "sekrit"}, follow_redirects=False)
    assert r.status_code == 303 and "models_saved=1" in r.headers["location"]
    assert tomllib.loads(path.read_text(encoding="utf-8"))["models"] == {"image_to_text": "chat-b"}
    assert config.image_to_text_model() == "chat-b", "in force at once"
    assert _model_inputs(client.get("/admin/system", headers={"X-Admin-Token": "sekrit"}).text)[
        "image_to_text"] == "chat-b"
    client.post("/admin/system/models", data={"image_to_text": ""}, headers={"X-Admin-Token": "sekrit"},
                follow_redirects=False)
    assert "image_to_text" not in tomllib.loads(path.read_text(encoding="utf-8")).get("models", {})
    assert config.image_to_text_model() is None


def test_image_to_text_is_a_model_name(tmp_path):
    import pytest
    from app.store import platform_config as pc
    from app.transfer import schedule as schedule_mod
    p = tmp_path / "platform.toml"
    p.write_text('[models]\nimage_to_text = "qwen-vl"\n', encoding="utf-8")
    assert pc._load_one(p).models.image_to_text == "qwen-vl"
    p.write_text('[models]\nimage_to_text = 3\n', encoding="utf-8")
    with pytest.raises(schedule_mod.ScheduleError, match="models.image_to_text is a model name"):
        pc._load_one(p)


def test_a_model_field_that_does_not_read_changes_nothing(models_page):
    client, path = models_page
    before = path.read_text(encoding="utf-8")
    r = client.post("/admin/system/models", data={"reading": "latin index-x"},
                    headers={"X-Admin-Token": "sekrit"}, follow_redirects=False)
    assert r.status_code == 303 and "models_error=" in r.headers["location"]
    assert path.read_text(encoding="utf-8") == before
    html = client.get(r.headers["location"], headers={"X-Admin-Token": "sekrit"}).text
    assert "not saved" in html


def test_set_keys_edits_one_table_and_keeps_the_rest(tmp_path):
    import tomllib
    from app.store import platform_config as pc
    p = tmp_path / "platform.toml"
    p.write_text('[models]  # bounds\nload_timeout_s = 90\n\n[translate]\nslots = 4\n', encoding="utf-8")
    assert pc.set_keys(p, "models", {"chat": "c1", "translate": None}) == ["chat"]
    assert pc.set_keys(p, "models", {"chat": "c1"}) == [], "the same value writes nothing"
    assert pc.set_keys(p, "translate", {"reading": {"la": "m"}}) == ["reading"]
    got = tomllib.loads(p.read_text(encoding="utf-8"))
    assert got == {"models": {"load_timeout_s": 90, "chat": "c1"}, "translate": {"slots": 4, "reading": {"la": "m"}}}
    assert "[models]  # bounds" in p.read_text(encoding="utf-8")
    assert pc.set_keys(p, "models", {"chat": None}) == ["chat"]
    assert tomllib.loads(p.read_text(encoding="utf-8"))["models"] == {"load_timeout_s": 90}
    assert pc.set_keys(p, "deposit", {"x": None}) == [], "removing from a table that is not there"


def test_system_log_fragment_renders(client):
    r = client.get("/admin/system/log", headers={"X-Admin-Token": "sekrit"})
    assert r.status_code == 200


def test_the_log_shows_a_clock_not_a_unix_time():
    # operator, 2026-11-15: "the timestamp is not human friendly" (the worker log read 1794761057)
    import time as _t
    from app.surfaces import web
    now = _t.mktime((2026, 11, 15, 17, 50, 0, 0, 0, -1))
    today = _t.mktime((2026, 11, 15, 17, 44, 17, 0, 0, -1))
    before = _t.mktime((2026, 11, 14, 9, 5, 3, 0, 0, -1))
    assert web._clock(today, now) == "17:44:17"
    assert web._clock(before, now) == "14 Nov 09:05:03"
    assert web._clock(None) == "" and web._clock("x") == ""
    assert web._full_time(today).startswith("2026-11-15 17:44:17")
    html = web.TEMPLATES.env.get_template("_fragments/log_rows.html").render(events=[
        {"ts": _t.time(), "level": "info", "stage": "embed", "message": "m", "collection": "c", "doc_uid": None}])
    assert '<span class="t" title="' in html
    assert str(int(_t.time()))[:6] not in html, "no unix time left in the row"


# ---------------- STATUS 5j: translated results and the reader ----------------


@pytest.fixture(autouse=True)
def _fresh_translation_cache():
    """`web._translation_cache` is process-global and keyed (lang, text), so
    one test's translation is served to the next for the same pair. Found
    by a test that passed alone and failed in the file — the same coupling
    a long-running node has, one test apart."""
    web._translation_cache.clear()
    yield
    web._translation_cache.clear()

def test_show_results_in_translates_content_only(client, monkeypatch):
    """The drop-down translates snippets and the answer — never titles,
    authors, ids or the page. One model call per page of results, cached
    per (chunk, language); a model failure degrades to the originals and
    says so."""
    _seed_one_book()
    calls = []

    def fake_translate(texts, lang):
        calls.append((tuple(texts), lang))
        return [f"<{lang}> {t}" for t in texts]
    monkeypatch.setattr(web.llm, "translate_texts", fake_translate)
    body = {"lang": "de", "items": [{"id": "gutenberg:1:0:1", "text": "the lighthouse"}]}
    d = client.post("/ask/translate", json=body).json()
    assert d["items"]["gutenberg:1:0:1"] == "<de> the lighthouse" and d["failed"] is False
    client.post("/ask/translate", json=body)
    assert len(calls) == 1, "cached: toggling back and forth never pays the model twice"
    assert client.post("/ask/translate", json={**body, "lang": "original"}).json()["items"] == {}
    monkeypatch.setattr(web.llm, "translate_texts", lambda texts, lang: [])
    d = client.post("/ask/translate", json={"lang": "fr", "items": [{"id": "x", "text": "y"}]}).json()
    assert d["failed"] is True and d["items"] == {}

    r = client.post("/ask/query", json={"query": "lighthouse keeper", "mode": "fts"})
    assert 'data-cid="gutenberg:1:0:1"' in r.text, "snippets carry the translation key"
    assert 'data-collection="gutenberg"' in r.text and 'data-book="1"' in r.text, "hits name their collection"
    page = client.get("/ask").text
    assert 'id="lang"' in page
    # EACH OPTION IN THE LANGUAGE IT SELECTS (operator, 2026-09-12): the
    # label used to read the English "show results in Deutsch" whatever it
    # switched to, which is a control an operator who reads only German
    # cannot use.
    assert "Ergebnisse auf Deutsch" in page
    assert "risultati in italiano" in page and "نتایج به فارسی" in page
    assert "show results in" not in page, "no English prefix survives"
    assert "results in their own language" in page, "the off switch stays in the chrome language"


def test_the_first_screen_is_the_highlighted_chunk_then_its_neighbours():
    """What the reader shows first when a hit is opened, to translate ahead
    of the click (operator, 2026-10-21): the title (it heads the panel),
    the highlighted chunk (the panel centres it), then below and above in
    turn — the strings reader.html renders, chapter headings included."""
    from app.ask import reader
    doc = {"header": {"title": "Book"},
           "chunks": [{"chunk_id": f"b:{i}:1", "chapter": "I" if i < 3 else "II", "text": f"c{i} " * 10}
                      for i in range(6)]}
    # units as rendered: I, c0, c1, c2, II, c3, c4, c5 — c3 at index 5
    assert reader.first_screen(doc, ["b:3:1"], 1) == ["Book", "c3 " * 10]
    assert reader.first_screen(doc, ["b:3:1"], 61) == ["Book", "c3 " * 10, "c4 " * 10, "II"]
    every = reader.first_screen(doc, ["b:3:1"], 10 ** 6)
    assert sorted(every) == sorted(["Book", "I", "II"] + [f"c{i} " * 10 for i in range(6)])
    assert reader.first_screen(doc, [], 31) == ["Book", "I", "c0 " * 10], "from the top when nothing is lit"


def test_the_screen_route_serves_it_and_refuses_what_read_refuses(client):
    _seed_one_book()
    name = collections_mod.default_collection().name
    r = client.get(f"/read/{name}/1/screen?hl=gutenberg:1:0:1&chars=50")
    assert r.status_code == 200
    body = r.json()
    assert body["lang"] == "en" and body["texts"][0] == "The Lighthouse Keeper"
    assert any("lighthouse keeper lit the lamp" in t for t in body["texts"])
    assert client.get(f"/read/{name}/999/screen").status_code == 404
    assert client.get("/read/nope/1/screen").status_code == 404


def test_the_answer_is_asked_in_the_chosen_language_not_translated_after():
    from app.ask import retrieval
    result = {"hits": [], "facts": [], "catalog": []}
    system = retrieval.build_answer_messages("q", result, answer_lang="it")[0]["content"]
    assert "ISO code 'it'" in system
    # none chosen: the question's own language, a name alone the node's default
    assert "ISO code 'it'" not in retrieval.build_answer_messages("q", result)[0]["content"]


def test_reader_opens_the_document_from_the_index_stores(client):
    """A click on a hit shows the WHOLE document — from the lexical index,
    never the corpus file — with the matched chunk highlighted, a
    reference line, the origin link, and a standalone-tab route."""
    _seed_one_book()
    name = collections_mod.default_collection().name
    r = client.get(f"/read/{name}/1?hl=gutenberg:1:0:1")
    assert r.status_code == 200
    assert "The Lighthouse Keeper" in r.text and "lighthouse keeper lit the lamp" in r.text
    assert 'class="reader-chunk hl"' in r.text
    assert "https://www.gutenberg.org/ebooks/1" in r.text
    assert "A. Author — The Lighthouse Keeper — (en) — gutenberg:1" in r.text
    assert "text from the lexical index" in r.text
    frag = client.get(f"/read/{name}/1?fragment=1&hl=gutenberg:1:0:1").text
    assert 'class="reader-doc"' in frag and "<title>" not in frag, "a fragment for the panel, no page chrome"
    assert client.get(f"/read/{name}/999").status_code == 404
    assert client.get("/read/nope/1").status_code == 404


def test_reader_falls_back_to_the_vector_store_and_says_when_nothing_is_indexed(client):
    import numpy as np
    import pyarrow as pa
    from app.engines import embeddings
    from app.ask import reader
    c = collections_mod.default_collection()
    con = db.connect(c)
    con.execute(
        "INSERT INTO documents(uid,source,native_id,path,lang,title,authors,rdf_done,fts_done,"
        "embed_done,updated_at) VALUES('gutenberg:2','gutenberg','2','/fake/2','en','Second Book',"
        "'B. Author',1,0,0,0)")
    con.execute(
        "INSERT INTO documents(uid,source,native_id,path,lang,title,authors,rdf_done,fts_done,"
        "embed_done,updated_at) VALUES('gutenberg:3','gutenberg','3','/fake/3','en','Third Book',"
        "'C. Author',1,0,1,0)")
    doc = reader.document(c, 2)
    assert doc["chunks"] == [] and doc["header"]["text_from"] is None
    assert "Not indexed yet" in client.get(f"/read/{c.name}/2").text

    # embedded (a bundle landed its vectors) but not indexed: Lance holds the text
    schema = pa.schema([
        pa.field("id", pa.string()), pa.field("book_id", pa.int64()), pa.field("lang", pa.string()),
        pa.field("seq", pa.int64()), pa.field("chapter", pa.string()), pa.field("text", pa.string()),
        pa.field("vector", pa.list_(pa.float16(), 4))])
    rows = [{"id": f"gutenberg:3:{i}:1", "book_id": 3, "lang": "en", "seq": i, "chapter": "Ch",
             "text": f"passage {i}", "vector": np.ones(4, dtype=np.float16)} for i in (1, 0)]
    embeddings._conn(c).create_table(embeddings.TABLE, data=rows, schema=schema)
    doc = reader.document(c, 3)
    assert [ch["text"] for ch in doc["chunks"]] == ["passage 0", "passage 1"], "seq order"
    assert doc["header"]["text_from"] == "vector store"


def test_origin_links_per_source():
    from app.ask import reader
    assert reader.ORIGIN["pubmed"]({"native_id": "123"}) == "https://pubmed.ncbi.nlm.nih.gov/123/"
    assert reader.ORIGIN["gutenberg"]({"native_id": "1342"}) == "https://www.gutenberg.org/ebooks/1342"
    assert reader.ORIGIN["wikipedia"]({"native_id": "x", "lang": "de", "title": "Albert Einstein"}) == \
        "https://de.wikipedia.org/wiki/Albert_Einstein"
    assert reader.ORIGIN["wikipedia"]({"native_id": "x", "lang": "de", "title": None}) is None


def test_reader_serves_a_document_mid_reindex_from_the_entries_still_in_the_index(client):
    """Live after the PubMed re-pin: fts_done was reset for every document
    while the old entries stayed searchable until rewritten — a hit that
    came from them must open, so the reader asks the index regardless of
    the mark."""
    from app.ask import reader
    _seed_one_book()
    c = collections_mod.default_collection()
    db.connect(c).execute("UPDATE documents SET fts_done=0 WHERE uid='gutenberg:1'")
    doc = reader.document(c, 1)
    assert doc["chunks"] and doc["header"]["text_from"] == "lexical index"
    assert "lighthouse keeper lit the lamp" in client.get(f"/read/{c.name}/1").text


def test_a_dropped_passage_is_never_cached_as_its_own_translation(client, monkeypatch):
    """THE DEFECT THAT DEFEATED "re-applying the switch must work".

    `llm.translate_texts` used to substitute the ORIGINAL for a passage the
    model dropped, and `/ask/translate` stored that as the translation for
    (chunk_id, lang). The client hides an unchanged passage, so nothing
    showed — and every later switch to that language was served from the
    cache, so the passage could never be translated again for the life of
    the process. Selecting the language a second time is exactly the
    repair the operator asked for.
    """
    _seed_one_book()
    attempts = []

    def drops_the_first(texts, lang):
        attempts.append(tuple(texts))
        # the model answered for the second passage only
        return [None, f"<{lang}> {texts[1]}"] if len(texts) > 1 else [None]
    monkeypatch.setattr(web.llm, "translate_texts", drops_the_first)
    body = {"lang": "de", "items": [{"id": "a", "text": "one"},
                                     {"id": "b", "text": "two"}]}
    d = client.post("/ask/translate", json=body).json()
    assert d["failed"] is False, "a partial result is not a failed call"
    assert d["items"] == {"b": "<de> two"}, "only what really came back"
    assert d["missed"] == ["a"], "and the page is told which did not"

    # the repair: a second pass reaches the model again for the missed one
    monkeypatch.setattr(web.llm, "translate_texts",
                        lambda texts, lang: [f"<{lang}> {t}" for t in texts])
    d = client.post("/ask/translate", json=body).json()
    assert d["items"]["a"] == "<de> one", "re-applying the switch repairs it"
    assert d["items"]["b"] == "<de> two", "and the one that worked is still cached"
    assert d["missed"] == []


def test_a_translation_equal_to_its_input_is_not_cached_either(client, monkeypatch):
    """Same permanent-miss shape by a different route: a model that echoes
    its input would otherwise pin that echo as the translation."""
    _seed_one_book()
    monkeypatch.setattr(web.llm, "translate_texts", lambda texts, lang: list(texts))
    body = {"lang": "de", "items": [{"id": "a", "text": "unchanged"}]}
    d = client.post("/ask/translate", json=body).json()
    assert d["items"] == {} and d["missed"] == ["a"]

    monkeypatch.setattr(web.llm, "translate_texts",
                        lambda texts, lang: [f"<{lang}> {t}" for t in texts])
    assert client.post("/ask/translate", json=body).json()["items"]["a"] == "<de> unchanged"


def test_the_translator_fence_cannot_collide_with_a_citation(monkeypatch):
    """`translate_texts` numbered its own batch `[1] …` while the Ask
    page's snippets began with their own rank marker `[1] `, so the model
    was handed "[1] [1] the lighthouse…" and had to guess which bracket
    was protocol. A passage lost that way came back as a silent drop,
    which the caching above then made permanent.

    The fence is `<<n>>` now, and a citation `[3]` inside a passage is
    content that must survive verbatim.
    """
    from app.engines import llm
    seen = {}

    def fake_chat(messages, **kw):
        seen["prompt"] = messages[0]["content"]
        return '{"1": "erste", "2": "zweite"}'
    monkeypatch.setattr(llm, "chat", fake_chat)

    out = llm.translate_texts(["[1] the lighthouse", "see [3] for more"], "de")
    assert out == ["erste", "zweite"]
    prompt = seen["prompt"]
    assert "<<1>>" in prompt and "<<2>>" in prompt, "the fence is unambiguous"
    assert "[1] the lighthouse" in prompt, "the passage travels verbatim"
    assert "see [3] for more" in prompt, "an inline citation is content"


def test_the_rank_marker_is_outside_the_translated_snippet(client):
    """It rode inside `.snip`, so the server cache — keyed (chunk_id,
    lang) — replayed a stale bracket number for the same chunk at a new
    rank, and it collided with the translator's own fence."""
    _seed_one_book()
    r = client.post("/ask/query", json={"query": "lighthouse keeper", "mode": "fts"})
    assert '<span class="rank">[1]</span>' in r.text
    snip = r.text.split('class="snip tr"', 1)[1]
    assert not snip.lstrip('"> ').startswith("[1]"), "the marker is not in the unit"


def test_withheld_collections_are_named_and_do_not_crash_the_page():
    """Invariant 9's whole point is that a withholding is VISIBLE.

    `query_service.withheld_from` computes the list "so the answer can say
    it is incomplete rather than quietly being so" — its own docstring —
    and nothing rendered it, so a licence gate that withheld a collection
    left no word on screen. Worse: when EVERY collection was withheld,
    `run_search` returns {hits, withheld} with no `timings` key, and
    `_ask_results.html` did `result.timings.items()` — UndefinedError, so
    /ask/query answered 500. The gate's message replaced by a crash, on
    the default all-collections scope.
    """
    tpl = web.TEMPLATES.env.get_template("_ask_results.html")
    # exactly what run_search returns when nothing may be searched
    result = {"hits": [], "withheld": [
        {"collection": "pubmed", "reason": "licence not acknowledged"}]}
    html = tpl.render(result=result)
    assert "pubmed" in html and "licence not acknowledged" in html
    assert "left out of this search" in html
    assert "this is not an empty result" in html,         "an empty page reads as 'nothing matched', which is a different claim"

    # and a withholding BESIDE real hits is still named
    partial = {"hits": [], "timings": {"fts": 3}, "facts": [], "catalog": [],
               "withheld": [{"collection": "wikivec", "reason": "no ack"}]}
    html = tpl.render(result=partial)
    assert "wikivec" in html and "fts 3 ms" in html

    # the ordinary case is unchanged and mentions nothing
    plain = {"hits": [], "timings": {"fts": 3}, "facts": [], "catalog": []}
    html = tpl.render(result=plain)
    assert "left out of this search" not in html


def test_the_target_language_is_named_in_the_prompt_not_only_coded(monkeypatch):
    """Asked to translate "into the language with ISO code 'it'", qwen3:8b
    answers {"1": "it", "2": "it", …} — it reads the code as the thing to
    emit. Measured on the node 2026-09-12: the code form returned 147
    bytes of 11 x "it" in 5.0 s; naming the language returned 4569 bytes
    of 11 real translations in 56.1 s.

    That is the dangerous shape, not a crash: eleven non-empty strings
    parse cleanly, so `/ask/translate` cached them and the Ask page
    painted the literal text "it" over every snippet.
    """
    from app.engines import llm
    seen = {}

    def fake_chat(messages, **kw):
        seen["prompt"] = messages[0]["content"]
        return '{"1": "il faro"}'
    monkeypatch.setattr(llm, "chat", fake_chat)

    llm.translate_texts(["the lighthouse"], "it")
    assert "Italian" in seen["prompt"], "the NAME is what the model acts on"
    assert "'it'" in seen["prompt"], "the code stays, to disambiguate the name"

    # a code we have no name for degrades to the code rather than inventing one
    llm.translate_texts(["the lighthouse"], "qq")
    assert "ISO code 'qq'" in seen["prompt"]


def test_a_language_code_echoed_back_is_never_content(monkeypatch):
    """Belt and braces behind the naming: if the echo happens anyway it
    must surface as a MISS — the page then shows the original and says
    so — never as the passage's new text."""
    from app.engines import llm

    monkeypatch.setattr(llm, "chat",
                        lambda messages, **kw: '{"1": "it", "2": "Italian", "3": "il faro"}')
    out = llm.translate_texts(["a", "b", "the lighthouse"], "it")
    assert out == [None, None, "il faro"], "the code and the name are not translations"


def test_every_picker_language_has_a_name_for_the_prompt():
    """The picker's table and the prompt's table are separate, so a
    language added to one silently regresses to the bare-code failure in
    the other. This is the pin that stops it."""
    from app.engines import llm
    missing = [code for code, _endonym, _phrase in web.RESULT_LANGUAGES
               if code not in llm.LANGUAGE_NAMES]
    assert not missing, f"no prompt name for {missing} — they would echo their code"


def test_a_truncated_batch_keeps_the_passages_that_did_arrive(monkeypatch):
    """One bad passage used to take the whole batch with it: the model
    ran out mid-value, `json.loads` raised, `translate_texts` returned []
    and `/ask/translate` answered failed=True with nothing translated —
    observed live, 11 passages lost to the first one. Losing only the
    tail is strictly better."""
    from app.engines import llm

    # valid pairs, then a value cut off mid-string
    monkeypatch.setattr(llm, "chat", lambda messages, **kw:
                        '{"1": "il faro", "2": "il guardiano", "3": "la temp')
    out = llm.translate_texts(["a", "b", "c"], "it")
    assert out == ["il faro", "il guardiano", None]

    # an escaped quote inside a value is content, not the end of the value
    monkeypatch.setattr(llm, "chat", lambda messages, **kw:
                        r'{"1": "dice \"ciao\" e parte", "2": "la temp')
    out = llm.translate_texts(["a", "b"], "it")
    assert out == ['dice "ciao" e parte', None]


def test_nothing_recovered_is_a_whole_batch_failure_not_n_misses(monkeypatch):
    """The two notes on the page say different things — "translation
    unavailable, showing the originals" vs "2 passage(s) could not be
    translated". Keep them truthful: nothing recovered is the first, a
    partial batch is the second."""
    from app.engines import llm
    monkeypatch.setattr(llm, "chat", lambda messages, **kw: "I cannot do that.")
    assert llm.translate_texts(["a", "b"], "it") == [], "whole-batch failure"

    # an all-echo batch parses, so it is N honest misses, not a failure
    monkeypatch.setattr(llm, "chat", lambda messages, **kw: '{"1": "it", "2": "it"}')
    assert llm.translate_texts(["a", "b"], "it") == [None, None]


def test_the_origins_page_layout_is_flattened_before_the_model_sees_it(monkeypatch):
    """A Gutenberg snippet carries the book's typesetting — centred title
    pages, indented verse, CRLF — and on that input qwen3:8b starts
    reproducing the whitespace and emits newlines until it stops, losing
    the batch. Measured on the node with the language NAMED either way:
    raw 1.6 s / 92 B / 0 of 11; cleaned 56.5 s / 4569 B / 11 of 11.
    """
    from app.engines import llm
    seen = {}

    def fake_chat(messages, **kw):
        seen["prompt"] = messages[0]["content"]
        seen["max_tokens"] = kw.get("max_tokens")
        return '{"1": "il faro"}'
    monkeypatch.setattr(llm, "chat", fake_chat)

    messy = "滌語開路\r\n\r\n\r\n\r\n      民國四年   \r\n\r\n\r\n"
    llm.translate_texts([messy], "it")
    body = seen["prompt"]
    assert "\r" not in body, "CRLF is the origin's, not the protocol's"
    assert "\n\n\n" not in body, "three or more blank lines collapse to one"
    assert "      " not in body, "runs of spaces collapse to one"
    assert "滌語開路" in body and "民國四年" in body, \
        "the WORDS travel untouched; only the layout goes"

    # the budget is taken over the PRE-CLEAN length — the cap covers the
    # output, and 3279 over the uncleaned batch is what the 11/11 run used
    assert seen["max_tokens"] == max(600, 2 * len(messy) // 3 + 200)


def test_flatten_whitespace_leaves_ordinary_prose_alone():
    from app.engines import llm
    plain = "The lighthouse keeper woke.\n\nHe lit the lamp."
    assert llm.flatten_whitespace(plain) == plain


def test_an_empty_badge_is_not_drawn(client):
    """`authors` and `chapter` rendered unconditionally, so every hit drew
    an empty pill for each. `chapter` is empty for EVERY pubmed hit — an
    abstract has no chapter — and the operator read that blank badge after
    `fts:en` as a fix still landing."""
    tpl = web.TEMPLATES.env.get_template("_ask_results.html")
    hit = {"chunk_id": "pubmed:1:0:1", "book_id": 1, "title": "A study",
           "authors": "", "lang": "en", "chapter": "", "text": "x",
           "sources": ["fts:en"], "source_collection": "pubmed"}
    html = tpl.render(result={"hits": [hit], "timings": {"fts": 1}})
    assert '<span class="badge"></span>' not in html, "no empty pills"
    assert 'fts:en' in html and 'pubmed' in html, "the real badges still show"

    # and when they DO have something to say, they are drawn
    full = dict(hit, authors="Curie M", chapter="Chapter I")
    html = tpl.render(result={"hits": [full], "timings": {"fts": 1}})
    assert "Curie M" in html and "Chapter I" in html


def test_a_hit_a_weight_moved_says_so(client):
    """CLAUDE.md invariant 4, rule 2 (operator, 2026-10-31): every result a
    weight moved shows what moved it and how far."""
    tpl = web.TEMPLATES.env.get_template("_ask_results.html")
    hit = {"chunk_id": "gutenberg:2701:0:1", "book_id": 2701, "title": "Moby Dick",
           "lang": "en", "text": "x", "source_collection": "gutenberg",
           "moved_by": [{"weight": "catalog_first", "from": 3, "to": 1}]}
    html = tpl.render(result={"hits": [hit], "timings": {"fts": 1}})
    assert "catalogue match: moved up from #3" in html
    plain = {k: v for k, v in hit.items() if k != "moved_by"}
    assert "moved up" not in tpl.render(result={"hits": [plain], "timings": {"fts": 1}})


def test_a_hit_links_to_the_origin_not_to_this_node(client):
    """`reader.html` has offered "open at the source" all along, but the Ask
    page's reader panel loads the FRAGMENT, which has no header — so the
    only link on an Ask result was `/read/<collection>/<book>`, this
    node's own path. Clicking a PubMed article took the reader to us."""
    _seed_one_book()
    r = client.post("/ask/query", json={"query": "lighthouse keeper", "mode": "fts"})
    assert "https://www.gutenberg.org/ebooks/1" in r.text
    assert "source ↗" in r.text


def test_the_origin_link_is_per_plugin_and_absent_when_unknown():
    from app.ask import reader as reader_mod
    tpl = web.TEMPLATES.env.get_template("_ask_results.html")

    assert reader_mod.ORIGIN["pubmed"]({"native_id": "35114297"}) == \
        "https://pubmed.ncbi.nlm.nih.gov/35114297/"

    # a plugin with no origin page draws no link at all, rather than one
    # pointing nowhere
    hit = {"chunk_id": "genome:1:0:1", "book_id": 1, "title": "chr1", "lang": "en",
           "text": "ACGT", "authors": "", "chapter": "", "origin_url": None}
    html = tpl.render(result={"hits": [hit], "timings": {"fts": 1}})
    assert "source ↗" not in html


def test_the_language_switch_says_it_is_working_before_the_wait(client):
    """One model call for a page of passages measured 78 s, and nothing on
    screen changed for the whole of it — so the switch read as doing
    nothing, reported twice by the operator."""
    r = client.get("/ask")
    js = r.text
    note = js.index("langNote('translating ")
    fetch = js.index("/ask/translate")
    assert note < fetch, "the note must be painted BEFORE the model call, not after"


def test_the_title_is_translatable_and_sent_once_per_text(client):
    """STATUS 5j, amended 2026-09-12 — "how am I supposed to understand a
    title in Arabic or Hindi?" Two passages of one book share its title
    and must not be translated twice or come back disagreeing: the page
    sends each distinct (source language, text) once and paints every
    element that carries it."""
    tpl = web.TEMPLATES.env.get_template("_ask_results.html")
    hits = [{"chunk_id": "gutenberg:76511:0:1", "book_id": 76511, "lang": "fi",
             "title": "Ties mikä lie!", "authors": "Malinen, Vilho", "chapter": "",
             "text": "a", "origin_url": None},
            {"chunk_id": "gutenberg:76511:7:1", "book_id": 76511, "lang": "fi",
             "title": "Ties mikä lie!", "authors": "Malinen, Vilho", "chapter": "",
             "text": "b", "origin_url": None}]
    html = tpl.render(result={"hits": hits, "timings": {"fts": 1}})
    assert html.count('class="doc-title tr" data-lang="fi"') == 2, \
        "both titles are translatable, and say what language they are in"
    js = client.get("/ask").text
    assert "const key=JSON.stringify([src,u.dataset.orig])" in js, "one item per distinct text"
    assert "g.els.push(u)" in js, "painted onto every element that carries it"


def test_authors_and_ids_are_not_given_a_translation_hook(client):
    """The amendment kept this half: a personal name is not translated in
    any language, and an id is not language at all."""
    tpl = web.TEMPLATES.env.get_template("_ask_results.html")
    hit = {"chunk_id": "pubmed:1:0:1", "book_id": 1, "lang": "en", "title": "T",
           "authors": "Curie M", "chapter": "", "text": "x", "origin_url": None}
    html = tpl.render(result={"hits": [hit], "timings": {"fts": 1}})
    authors_span = html.split("Curie M")[0].rsplit("<span", 1)[-1]
    assert "data-cid" not in authors_span and " tr" not in authors_span


def test_the_queue_translates_in_the_order_it_is_read(client):
    """Operator, 2026-10-21 (superseding "everything in one request"): the
    open reader's screen, its window, the answer box, the page's screen
    ahead, every entry's visible text, then what is behind each entry — one
    request at a time, planned in that order. The behaviour is checked in a
    browser (tests/test_ask_translation_order_browser.py); here, the plan's
    order in the page."""
    js = client.get("/ask").text
    plan = js[js.index("function tqPlan(lang){"):js.index("function screenKey(")]
    steps = ["rank:(plan.visible||bar)?0:1", "if(tq.hold)return null", "rank:2", "rank:3", "rank:4",
             "rank:5"]
    at = [plan.index(x) for x in steps]
    assert at == sorted(at), "reader, then the answer, then the page, then what is behind it"
    assert "document.querySelectorAll('#results .tr')" in js
    assert js.count("fetch('/ask/translate/stream'") == 1, "one place sends, for the page and the reader"


def test_original_restores_the_published_text(client):
    js = client.get("/ask").text
    assert "u.textContent=u.dataset.orig" in js, "switching back restores it exactly"
    assert "published as: " in js, "and the tooltip carries it while translated"


def test_translate_batches_by_source_language(client, monkeypatch):
    """A mixed batch of SHORT items comes back with some copied through
    untranslated — 11 titles across Chinese, Greek, French and English
    returned 7 unchanged on the node, while the same English titles in an
    English-only batch translated 3 of 3. Grouping removes the comparison
    that invites it."""
    from app.engines import llm
    calls = []

    def fake(texts, lang):
        calls.append(list(texts))
        return [f"{lang}:{t}" for t in texts]
    monkeypatch.setattr(llm, "translate_texts", fake)

    r = client.post("/ask/translate", json={"lang": "it", "items": [
        {"id": "a", "text": "one", "src": "en"},
        {"id": "b", "text": "two", "src": "en"},
        {"id": "c", "text": "three", "src": "el"},
        {"id": "d", "text": "four", "src": "zh"}]})
    assert r.status_code == 200
    body = r.json()
    assert body["items"] == {"a": "it:one", "b": "it:two",
                             "c": "it:three", "d": "it:four"}
    assert sorted(len(c) for c in calls) == [1, 1, 2], \
        "one call per source language, the two English items together"


def test_one_source_language_failing_is_not_everyones_failure(client, monkeypatch):
    """`failed` means "nothing came back". If Greek fails and English does
    not, the page shows the English and names the Greek — it does not
    discard good content for a uniform screen."""
    from app.engines import llm

    def fake(texts, lang):
        return [] if texts == ["three"] else [f"{lang}:{t}" for t in texts]
    monkeypatch.setattr(llm, "translate_texts", fake)

    body = client.post("/ask/translate", json={"lang": "it", "items": [
        {"id": "a", "text": "one", "src": "en"},
        {"id": "c", "text": "three", "src": "el"}]}).json()
    assert body["items"] == {"a": "it:one"}
    assert body["missed"] == ["c"]
    assert body["failed"] is False, "English came back; that is not a failure"


def test_every_source_language_failing_is_a_failure(client, monkeypatch):
    from app.engines import llm
    monkeypatch.setattr(llm, "translate_texts", lambda texts, lang: [])
    body = client.post("/ask/translate", json={"lang": "it", "items": [
        {"id": "a", "text": "one", "src": "en"},
        {"id": "c", "text": "three", "src": "el"}]}).json()
    assert body["items"] == {} and body["failed"] is True


def test_the_client_sends_each_items_source_language(client):
    js = client.get("/ask").text
    assert "const src=u.dataset.lang||'?'" in js, "every translatable element"
    assert "text:g.text,src:g.src" in js, "sent with its item"
    assert "src:answerLang" in js, "and the answer"


def test_an_item_returned_verbatim_is_retried_in_a_small_batch(client, monkeypatch):
    """The copy-through this endpoint keeps hitting: a batch comes back
    with short items identical to their input. Three attempts to predict
    it all missed (the prompt's "names" clause: no change; "every item
    must be translated": 7 unchanged became 9; grouping by source
    language: fixed latency, not this). A small batch IS measured to work
    — three English titles alone translated 3/3 where eleven returned
    them verbatim — so the detected misses go back in threes."""
    from app.engines import llm
    seen = []

    def fake(texts, lang):
        seen.append(list(texts))
        # first pass: the long one translates, the short ones come back as
        # they went in. second pass (small): everything translates.
        if len(texts) > 2:
            return [f"{lang}:{t}" if len(t) > 8 else t for t in texts]
        return [f"{lang}:{t}" for t in texts]
    monkeypatch.setattr(llm, "translate_texts", fake)

    body = client.post("/ask/translate", json={"lang": "it", "items": [
        {"id": "long", "text": "a passage long enough to be rewritten", "src": "en"},
        {"id": "s1", "text": "short a", "src": "en"},
        {"id": "s2", "text": "short b", "src": "en"}]}).json()

    assert body["items"] == {"long": "it:a passage long enough to be rewritten",
                             "s1": "it:short a", "s2": "it:short b"}
    assert body["missed"] == [], "the retry cleared them, so nothing is reported missed"
    assert len(seen) == 2, "one first pass, one retry — not a loop"
    assert len(seen[1]) <= 3, "and the retry is small, which is the whole point"


def test_what_the_retry_cannot_save_is_still_an_honest_miss(client, monkeypatch):
    from app.engines import llm
    monkeypatch.setattr(llm, "translate_texts", lambda texts, lang: list(texts))
    body = client.post("/ask/translate", json={"lang": "it", "items": [
        {"id": "a", "text": "stubborn", "src": "en"}]}).json()
    assert body["items"] == {} and body["missed"] == ["a"]
    assert body["failed"] is False, "the model answered; it just did not translate"


# ---------------- 2026-09-18: every language, entries in full, streamed ----------------


def _stream(client, body):
    import json as _json
    r = client.post("/ask/translate/stream", json=body)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/x-ndjson")
    return [_json.loads(ln) for ln in r.text.splitlines() if ln.strip()]


def test_an_entry_is_on_the_page_in_full_not_as_a_snippet(client):
    """"The returned entries have to be translated in full" (operator,
    2026-09-18). The page held the first 420 characters, and those were all
    that was ever sent to the model."""
    tpl = web.TEMPLATES.env.get_template("_ask_results.html")
    long_text = "word " * 400 + "THE END"
    hit = {"chunk_id": "gutenberg:1:0:1", "book_id": 1, "lang": "en", "title": "T",
           "authors": "", "chapter": "Chapter I", "text": long_text, "origin_url": None}
    html = tpl.render(result={"hits": [hit], "timings": {"fts": 1}})
    snip = html.split('class="snip tr"', 1)[1].split("</div>", 1)[0]
    assert "THE END" in snip, "the whole entry, to its last word"
    assert 'class="badge chap tr" data-lang="en"' in html, \
        "the chapter heading is the document's words, translated with it"
    assert "more / less" in html, "clamped on screen, opened by a click"


def test_the_stream_sends_short_items_first_then_streams_long_ones_in_order(client, monkeypatch):
    from app.engines import llm
    batched = []
    monkeypatch.setattr(llm, "translate_texts",
                        lambda texts, lang: batched.append(list(texts)) or
                        [f"<{lang}> {t}" for t in texts])
    streamed = []

    def fake_stream(text, lang):
        streamed.append(text[:6])
        yield f"<{lang}> "
        yield text

    monkeypatch.setattr(llm, "translate_stream", fake_stream)
    answer = "the answer, long enough to stream " * 20
    entry = "an entry in full, long enough to stream " * 20
    lines = _stream(client, {"lang": "it", "items": [
        {"id": "__answer__", "text": answer, "src": "en"},
        {"id": "t0", "text": "A Title", "src": "en"},
        {"id": "t1", "text": entry, "src": "en"}]})
    ids = [m.get("id") for m in lines if "text" in m]
    assert ids == ["t0", "__answer__", "t1"], \
        "the title first, then the long ones in the order the page sent"
    assert batched == [["A Title"]], "the short one batched, the long ones never"
    assert streamed == ["the an", "an ent"]
    deltas = [m for m in lines if m.get("id") == "t1" and "delta" in m]
    assert "".join(m["delta"] for m in deltas) == f"<it> {entry}", \
        "the words arrive as they are written"
    assert lines[-1] == {"done": True, "failed": False, "missed": []}

    # the second switch to the same language pays nothing
    monkeypatch.setattr(llm, "translate_stream",
                        lambda text, lang: (_ for _ in ()).throw(AssertionError("paid twice")))
    again = _stream(client, {"lang": "it", "items": [{"id": "x", "text": entry, "src": "en"}]})
    assert again[0] == {"id": "x", "text": f"<it> {entry}".strip()}


def test_the_cache_is_keyed_on_the_text_so_a_second_answer_is_not_served_the_first(
        client, monkeypatch):
    """It was keyed (id, lang), and the answer's id is one fixed string: a
    second question's answer switched into Italian came back as the FIRST
    answer's Italian."""
    from app.engines import llm
    monkeypatch.setattr(llm, "translate_stream", lambda text, lang: iter([f"<{lang}> {text}"]))
    first = "the first answer [1] " * 30
    second = "a different answer [2] " * 30
    _stream(client, {"lang": "it", "items": [{"id": "__answer__", "text": first}]})
    got = _stream(client, {"lang": "it", "items": [{"id": "__answer__", "text": second}]})
    final = [m for m in got if "text" in m][0]
    assert final["text"] == f"<it> {second}".strip()


def test_a_stream_that_echoes_or_breaks_is_a_miss_and_an_unreachable_model_is_asked_once(
        client, monkeypatch):
    from app.engines import llm
    long_a, long_b, long_c = ("alpha " * 100), ("bravo " * 100), ("charlie " * 100)
    monkeypatch.setattr(llm, "translate_stream", lambda text, lang: iter([text]))
    lines = _stream(client, {"lang": "it", "items": [{"id": "a", "text": long_a}]})
    assert {"id": "a", "missed": True} in lines, "the input handed back is not a translation"
    assert lines[-1]["failed"] is True, "nothing came back"

    calls = []

    def down(text, lang):
        calls.append(text)
        raise httpx.ConnectError("refused")
        yield  # pragma: no cover — a generator that fails on first use
    import httpx
    monkeypatch.setattr(llm, "translate_stream", down)
    lines = _stream(client, {"lang": "it", "items": [
        {"id": "a", "text": long_a}, {"id": "b", "text": long_b}, {"id": "c", "text": long_c}]})
    assert len(calls) == 1, "the rest are not queued behind the same failure"
    assert lines[-1] == {"done": True, "failed": True, "missed": ["a", "b", "c"]}


def test_original_through_the_stream_translates_nothing(client, monkeypatch):
    from app.engines import llm
    monkeypatch.setattr(llm, "translate_texts",
                        lambda *a: (_ for _ in ()).throw(AssertionError("called")))
    assert _stream(client, {"lang": "original", "items": [{"id": "a", "text": "x"}]}) == \
        [{"done": True, "failed": False, "missed": []}]


def test_the_page_and_the_server_agree_on_what_is_short(client):
    js = client.get("/ask").text
    assert f"const SHORT_ITEM={web._STREAM_OVER};" in js


def test_ask_writes_the_answer_before_translating_the_entries(client):
    """The model is one queue (OLLAMA_NUM_PARALLEL=1 on the node) and the
    entries are minutes of it: the queue holds the page while the answer is
    written (operator, 2026-10-21: the answer box first)."""
    js = client.get("/ask").text
    body = js[js.index("async function ask(pick)"):]
    hold = body.index("tq.hold=true")
    search = body.index("await search(pick)")
    answer = body.index("relayStart('answer'")         # through the relay (app/ask/relay.py)
    release = body.index("tq.hold=false")
    entries = body.index("tqPump();")
    assert hold < search < answer < release < entries


def test_a_new_search_or_switch_stops_the_translation_in_flight(client):
    js = client.get("/ask").text
    assert "langAbort.abort()" in js and "signal:ctl.signal" in js
    search = js[js.index("async function search(pick)"):js.index("async function ask(pick)")]
    assert search.index("stopTranslating()") < search.index("relayStart('search'"), \
        "the model is freed before the search needs it"


def test_the_page_names_a_language_restriction_and_a_failed_plan():
    tpl = web.TEMPLATES.env.get_template("_ask_results.html")
    base = {"hits": [], "timings": {"fts": 1}}
    html = tpl.render(result={**base, "language": {"core": "q", "only": ["de", "fr"],
                                                   "status": "ok"}})
    assert "only: de, fr" in html
    html = tpl.render(result={**base, "language": {"core": "q", "only": [],
                                                   "status": "unavailable"}})
    assert "query not translated" in html
    html = tpl.render(result={**base, "language": {"core": "q", "only": [], "status": "ok"}})
    assert "only:" not in html and "not translated" not in html


def test_the_reader_fragment_names_its_language():
    # the reader translates FROM the document's language; without it every
    # document read as unknown, and one already in the target was sent anyway
    tpl = web.TEMPLATES.env.get_template("reader.html")
    doc = {"header": {"title": "T", "reference": "r", "lang": "de", "origin_url": None,
                      "text_from": "lexical index"},
           "chunks": [{"seq": 0, "chunk_id": "b:0", "chapter": "", "text": "Ein Satz."}]}
    html = tpl.render(fragment=True, doc=doc, highlights=[], collection="c", book_id=1,
                      plugin_label="Gutenberg")
    assert 'data-lang="de"' in html and 'class="reader-chunk"' in html


def test_the_reader_is_translated_as_it_is_read(client):
    """"I want also that text to be translated, the visible part first, then
    the same amount of text on bottom and top, then as I scroll, more text is
    translated in the direction of the scrolling" (operator, 2026-09-18).
    The behaviour was checked in headless Chromium (STATUS); here, that the
    page is wired to do it."""
    js = client.get("/ask").text
    opener = js[js.index("async function openReader("):js.index("function closeReader(")]
    assert opener.index("fragment=1") < opener.index("readerOpen();"), "once the text is in"
    assert "readerStop()" in js[js.index("function closeReader("):js.index("function readerPlan(")]
    apply = js[js.index("function applyLanguage("):js.index("// ---- reader panel ----")]
    assert "readerTranslate();" in apply, "the drop-down reaches the open document"
    plan = js[js.index("function readerPlan("):js.index("function readerNote(")]
    assert "if(vis.length)return" in plan, "what is on screen first"
    assert "first?[1,-1]:[dir]" in plan, "both sides at first, then the scroll's side"
    assert "addEventListener('scroll',readerScrolled" in js
    assert "overflow-anchor:none" in js, "the view is held by the page alone"
    pump = js[js.index("function readerTranslate("):js.index("function readerScrolled(")]
    assert "tqKick()" in pump, "the reader's requests are the queue's first ranks"


def test_the_fan_out_badge_counts_in_good_english():
    # "fan-out: 1 main languages" was live for `Rilke lang:de` (2026-09-18)
    tpl = web.TEMPLATES.env.get_template("_ask_results.html")
    base = {"hits": [], "timings": {"fts": 1}}
    one = tpl.render(result={**base, "translations": {"de": "Rilke"},
                             "language": {"core": "Rilke", "only": ["de"], "status": "ok",
                                          "by": "translation model"}})
    assert "fan-out: 1 main language, by the translation model" in one
    two = tpl.render(result={**base, "translations": {"de": "a", "fr": "b"},
                             "language": {"core": "q", "only": [], "status": "ok",
                                          "every": True}})
    assert "fan-out: 2 languages, every one held" in two


def test_the_ask_page_sets_how_many_before_and_after_reranking(client, monkeypatch):
    """"I want to be able to set the maximum number of results a query
    returns before and after reranking, with as default the recommended
    amount" (operator, 2026-09-18): 05 §5.4's 10 and §5.6's 50. The depth
    reaches 300 since 2026-09-21 ("up to 300 per leg"); the results stay at
    most 100."""
    page = client.get("/ask").text
    assert 'id="limit" type="number" min="1" max="100" value="10"' in page
    assert 'id="rerank-depth" type="number" min="1" max="300" value="50"' in page
    assert page.count("...counts()") == 2, "the page's search AND the answer's search"

    seen = {}

    def fake_run_search(names, query, k, mode, translate, verify=False, rerank_depth=50,
                        all_languages=False, kind="all"):
        seen.update(k=k, rerank_depth=rerank_depth, all_languages=all_languages)
        return {"hits": [], "timings": {}, "facts": [], "catalog": []}
    monkeypatch.setattr(web.query_service, "run_search", fake_run_search)
    client.post("/ask/query", json={"query": "q", "limit": 25, "rerank_depth": 80,
                                    "all_languages": True})
    assert seen == {"k": 25, "rerank_depth": 80, "all_languages": True}
    client.post("/ask/query", json={"query": "q"})
    assert seen == {"k": 10, "rerank_depth": 50, "all_languages": False}, \
        "the defaults: the main languages only, unless asked"
    assert 'id="lang-scope"' in page and 'value="extended"' in page and "all_languages:" in page
    for bad in ({"limit": 0}, {"limit": 101}, {"rerank_depth": 0}, {"rerank_depth": 500}):
        assert client.post("/ask/query", json={"query": "q", **bad}).status_code == 422


def test_the_answers_search_takes_the_same_counts(client, monkeypatch):
    from app.surfaces import api
    seen = {}

    def fake_run_search(names, query, k, mode, translate, verify=False, rerank_depth=50,
                        all_languages=False, kind="all"):
        seen.update(k=k, rerank_depth=rerank_depth)
        return {"hits": [], "timings": {"total": 1.0}, "facts": [], "catalog": []}
    monkeypatch.setattr(api, "_run_search", fake_run_search)
    monkeypatch.setattr(api.llm, "chat", lambda *a, **k: "no sources")
    r = client.post("/v1/chat/completions", json={
        "messages": [{"role": "user", "content": "q"}], "limit": 30, "rerank_depth": 60})
    assert r.status_code == 200 and seen == {"k": 30, "rerank_depth": 60}


# ---------------- System: only what is global (operator, 2026-09-18) ----------------


def test_tier_one_shows_only_what_is_global(isolated_config, monkeypatch):
    """The page listed EMBED_MODEL, CHUNK_TOKENS, CHUNK_OVERLAP,
    CHUNK_VERSION and CLEANING_VERSION as the node's, while each
    collection's encoder comes from its own file and its chunker and
    cleaning from its Codex. EMBED_URL is gone too: there is no default
    encoder (operator, 2026-09-18)."""
    tier1 = web._effective_config()["tier1"]
    for gone in ("OLLAMA_URL", "EMBED_URL", "EMBED_MODEL", "CHUNK_TOKENS", "CHUNK_OVERLAP",
                 "CHUNK_VERSION", "CLEANING_VERSION"):
        assert gone not in tier1, gone
    for kept in ("CHAT_URL", "CHAT_MODEL", "TRANSLATE_URL", "RERANK_URL", "ADMIN_TOKEN"):
        assert kept in tier1, kept


def test_the_reranker_fallback_says_who_reaches_it(isolated_config, monkeypatch):
    import dataclasses
    c = collections_mod.default_collection()
    own = collections_mod.EmbedRecipe(url="http://gpu:30437", api="openai", model="qwen3-4b",
                                      dtype="f16", ctx=8192)
    rr = collections_mod.RerankRecipe(url="http://gpu:30447/v1/rerank", api="jina")
    monkeypatch.setattr(config, "RERANK_URL", "http://env/rerank")

    monkeypatch.setattr(collections_mod, "load_all", lambda **kw: [c])
    eff = web._effective_config()
    assert f"used by {c.name}" in eff["tier1"]["RERANK_URL"]

    named = dataclasses.replace(c, embed=own, reranker=rr)
    monkeypatch.setattr(collections_mod, "load_all", lambda **kw: [named])
    eff = web._effective_config()
    assert "used by no collection" in eff["tier1"]["RERANK_URL"]
    assert eff["tier2"][0]["embed_recipe"] == "qwen3-4b @ http://gpu:30437", \
        "the encoder the collection runs — its own file's, there is no other"


def test_chat_url_is_the_name_and_ollama_url_is_still_read(monkeypatch):
    """CHAT_URL is the name the documents give it (07 §7.8); a node whose
    environment still says OLLAMA_URL must keep its chat model."""
    monkeypatch.delenv("CHAT_URL", raising=False)
    monkeypatch.setenv("OLLAMA_URL", "http://old:11434/")
    assert config._chat_url() == "http://old:11434"
    monkeypatch.setenv("CHAT_URL", "http://new:30068")
    assert config._chat_url() == "http://new:30068", "the new name wins"
    assert not hasattr(config, "OLLAMA_URL")


def test_node_wide_lines_are_the_nodes_not_the_first_collections(isolated_config, capsys):
    """"Why is gutenberg logging about the other plugins?" (operator,
    2026-09-18). The fair-share lines cover every collection and are
    stored in the first collection's manifest, so the stdout line and the
    System log both named that collection as their subject."""
    c = collections_mod.default_collection()
    con = db.connect(c)
    db.log_event(con, "info", "sched", "index — a: 50%; b: 50%")
    db.log_event(con, "info", "fts", "indexed 3 documents")
    out = capsys.readouterr().out
    assert "[node info:sched]" in out
    assert f"[{c.name} info:fts]" in out, "a collection's own line still names it"
    tagged = {e["stage"]: e["collection"] for e in web._recent_events_all()}
    assert tagged["sched"] == "node" and tagged["fts"] == c.name


def test_the_answer_is_not_pushed_out_of_view_as_it_streams(client):
    """The answer grows ABOVE the results. With the browser's scroll anchoring
    a reader scrolled among the results had the page follow them down as each
    word arrived, and the answer's opening slid out of view — reported as an
    answer "chopped, the beginning missing" (2026-09-21); on the node the text
    reached the page whole every time. Scrolling itself needs a browser to
    check; these pin the two lines that fix it, so neither goes unnoticed."""
    page = client.get("/ask").text
    assert "#results{overflow-anchor:none}" in page, "the results must never be the anchor"
    assert "pane.scrollIntoView({block:'start'})" in page, "the answer starts where it is seen"


# ---------------- The answer's stream says how it ended (2026-10-13) ----------------


def _no_sources(monkeypatch):
    from app.surfaces import api
    monkeypatch.setattr(api, "_run_search", lambda *a, **k: {
        "hits": [], "timings": {"total": 1.0}, "facts": [], "catalog": []})


def _answer_text(sse: str) -> str:
    import json
    out = []
    for event in sse.split("\n\n"):
        if not event.startswith("data:") or event.endswith("[DONE]"):
            continue
        out.append(json.loads(event[5:])["choices"][0]["delta"].get("content") or "")
    return "".join(out)


def test_an_answer_the_endpoint_cut_is_said_to_the_reader_and_logged(client, monkeypatch, capsys):
    """"The answer was cut" (operator, 2026-10-13): the stream used to end a
    capped answer exactly like a whole one. Now the note is in the answer
    and a warn line names the size and the reason."""
    from app.surfaces import api
    from app.engines import llm
    _no_sources(monkeypatch)

    def capped(messages, temperature=0.3, **kw):
        yield "Il diritto all'"
        return llm.StreamEnd(finish_reason="length", done=True, error=None)
    monkeypatch.setattr(api.llm, "chat_stream", capped)
    r = client.post("/v1/chat/completions",
                    json={"messages": [{"role": "user", "content": "q"}], "stream": True})
    assert r.status_code == 200
    assert _answer_text(r.text) == "Il diritto all'\n[answer cut: the token limit was reached]"
    assert r.text.rstrip().endswith("data: [DONE]")
    assert "answer cut after 15 chars" in capsys.readouterr().out


def test_an_endpoint_that_fails_mid_answer_is_said(client, monkeypatch, capsys):
    from app.surfaces import api
    _no_sources(monkeypatch)

    def failing(messages, temperature=0.3, **kw):
        yield "Il "
        raise RuntimeError("slot gone")
    monkeypatch.setattr(api.llm, "chat_stream", failing)
    r = client.post("/v1/chat/completions",
                    json={"messages": [{"role": "user", "content": "q"}], "stream": True})
    assert _answer_text(r.text) == "Il \n[answer cut: the endpoint failed (RuntimeError: slot gone)]"
    assert "answer cut after 3 chars" in capsys.readouterr().out


def test_a_whole_answer_is_logged_and_the_stream_kept_alive_while_silent(client, monkeypatch, capsys):
    """Nothing reaches the page during the cold start, the prompt and a
    model's hidden reasoning (19–34 s measured): an SSE comment goes out
    every KEEPALIVE_S instead, which the page's reader skips."""
    import time as time_mod
    from app.surfaces import api
    from app.engines import llm
    _no_sources(monkeypatch)
    monkeypatch.setattr(api, "KEEPALIVE_S", 0.05)

    def slow(messages, temperature=0.3, **kw):
        time_mod.sleep(0.3)
        yield "Il diritto"
        return llm.StreamEnd(finish_reason="stop", done=True, error=None)
    monkeypatch.setattr(api.llm, "chat_stream", slow)
    r = client.post("/v1/chat/completions",
                    json={"messages": [{"role": "user", "content": "q"}], "stream": True})
    assert ": keepalive\n\n" in r.text
    assert _answer_text(r.text) == "Il diritto" and "[answer cut" not in r.text
    assert "answer: 10 chars in" in capsys.readouterr().out


def test_the_search_report_has_its_place_above_the_answer_box(client):
    """Operator, 2026-10-30: "the report of the time spent shall be before
    the answer box, otherwise it is buried among many other information"."""
    page = client.get("/ask").text
    assert page.index('id="report"') < page.index('id="answer-pane"') < page.index('id="results"')
    assert "placeReport()" in page
    _seed_one_book()
    r = client.post("/ask/query", json={"query": "lighthouse keeper", "mode": "fts"})
    html = r.json()["html"] if r.headers.get("content-type", "").startswith("application/json") else r.text
    assert 'id="search-report"' in html and " ms</span>" in html, "the timings are the report's"
    assert html.index('id="search-report"') < html.index('class="hit"')


def test_log_out_is_named_plainly_and_asks_first(client):
    """Operator, 2026-10-30: "admin log out" read as a page called admin, and
    an accidental touch logged the reader out without the key at hand."""
    page = client.get("/admin/library", headers={"X-Admin-Token": "sekrit"}).text
    assert ">Log out</a>" in page and "· log out" not in page
    assert 'onclick="confirmLogout(this.dataset.name);return false"' in page
    assert "fetch('/logout'" not in page.split("function confirmLogout", 1)[0], \
        "the link itself logs nobody out: the confirmation does"
    assert "you need your key" in page and "Stay logged in" in page


# ---------------- the node's mode of use: the System page's Mode panel ----------------

def _mode_row(html: str, mode: str) -> str:
    return re.search(rf'<tr data-node-mode="{mode}">.*?</tr>', html, re.S).group(0)


def _select(html: str, name: str) -> str:
    """One <select> of a piece of the page, its options included."""
    return re.search(rf'<select name="{name}".*?</select>', html, re.S).group(0)


def test_the_system_page_shows_the_mode_and_what_each_of_the_three_sets(models_page):
    # operator, 2026-11-25: embed mode and query mode, then "Add a 3rd mode custom"; "In both embed
    # and query modes you can choose to download and seed, seed only, no network"; "For both modes a
    # network budged shall be settable"
    client, path = models_page
    path.write_text(path.read_text(encoding="utf-8") + '\n[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n'
                    '\n[budget]\ndown_max = "10MB"\n\n[modes]\nchat_down_max = "2MB"\nembed_network = "seed"\n',
                    encoding="utf-8")
    html = client.get("/admin/system", headers={"X-Admin-Token": "sekrit"}).text
    assert 'id="sys-mode"' in html and "the node is in <b>custom mode</b>" in html, "a node never switched"
    assert html.index('id="sys-mode"') < html.index('id="sys-models"'), "above the models it chooses between"
    # ON TOP, the selection in sight, the per-mode settings collapsed (operator, 2026-12-01)
    assert html.index('id="sys-mode"') < html.index('id="gpu"'), "the first panel"
    head = html[html.index('id="sys-mode"'):html.index('<details class="more" id="sys-mode-settings"')]
    assert 'action="/admin/system/mode"' in head and "<details" not in head, "the mode buttons are not collapsed"
    settings = html[html.index('<details class="more" id="sys-mode-settings">'):]
    assert settings.index('action="/admin/system/modes"') < settings.index("</details>"), "the settings are"
    assert "every mode answers with" not in html
    embed, query, custom = _mode_row(html, "embed"), _mode_row(html, "query"), _mode_row(html, "custom")
    assert "chat-9b" in embed and "run everything" in embed, "embed mode switches to run all"
    assert "chat-35b" in query and "nothing is parsed, indexed or embedded" in query
    options = r'<option value="([a-z-]+)"( selected)?>([^<]+)</option>'
    assert 'name="query_network"' in query and re.findall(options, query) == [
        ("download-seed", " selected", "download and seed"), ("seed", "", "seed only"), ("none", "", "no network")]
    assert 'name="embed_network"' in embed and re.findall(options, _select(embed, "embed_network")) == [
        ("download-seed", "", "download and seed"), ("seed", " selected", "seed only"), ("none", "", "no network")], \
        "each mode its own"
    assert 'name="chat_down_max" value="2MB"' in query and 'name="chat_up_max" value=""' in query
    assert '''name="embed_down_max" value="" placeholder="10.0 MB/s ([budget]'s)"''' in embed, \
        "a mode that sets no budget shows [budget]'s, which is in force"
    assert "chat-env" in custom and "the run mode stays yours" in custom and "by the run mode" in custom
    assert "<select" not in custom and "<input" not in custom, "custom mode sets nothing of its own here"
    assert re.search(r'<button class="mode selected" name="mode" value="custom"\s+disabled', html)
    assert re.search(r'<button class="mode" name="mode" value="query"', html)
    assert re.search(r'<button class="mode" name="mode" value="embed"', html)


def test_the_mode_is_switched_from_the_system_page(models_page):
    from app.store import config, node_mode, node_state
    client, path = models_page
    # nothing named yet: the page says a switch would change no model, and what supplies it
    html = client.get("/admin/system", headers={"X-Admin-Token": "sekrit"}).text
    assert "every mode answers with <b>chat-env</b>" in html and "under Models" in html
    path.write_text(path.read_text(encoding="utf-8") + '\n[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n',
                    encoding="utf-8")
    r = client.post("/admin/system/mode", data={"mode": "query"}, headers={"X-Admin-Token": "sekrit"},
                    follow_redirects=False)
    # a switch keeps the per-mode settings collapsed (operator, 2026-12-08)
    assert r.status_code == 303 and "mode_switched=1" in r.headers["location"]
    page = client.get(r.headers["location"], headers={"X-Admin-Token": "sekrit"}).text
    assert '<details class="more" id="sys-mode-settings">' in page and "switched</span>" in page
    again = client.post("/admin/system/mode", data={"mode": "query"}, headers={"X-Admin-Token": "sekrit"},
                        follow_redirects=False)
    assert "mode_switched=0" in again.headers["location"], "the mode it was in: unchanged, not switched"
    page = client.get(again.headers["location"], headers={"X-Admin-Token": "sekrit"}).text
    assert "unchanged</span>" in page and "switched</span>" not in page
    assert node_mode.current() == "query" and node_state.worker_state() == "acquire-only"
    assert config.CHAT_MODEL == "chat-35b"
    assert "the System page" in node_mode.history()[-1]["by"]
    html = client.get("/admin/system", headers={"X-Admin-Token": "sekrit"}).text
    assert "the node is in <b>query mode</b>" in html
    large = re.search(r'<tr data-model-use="chat, large[^"]*">.*?</tr>', html, re.S).group(0)
    small = re.search(r'<tr data-model-use="chat, small[^"]*">.*?</tr>', html, re.S).group(0)
    own = re.search(r'<tr data-model-use="chat: custom[^"]*">.*?</tr>', html, re.S).group(0)
    assert "in force" in large and "in force" not in small and "in force" not in own, \
        "the Models panel says which of the three answers now"
    r = client.post("/admin/system/mode", data={"mode": "turbo"}, headers={"X-Admin-Token": "sekrit"},
                    follow_redirects=False)
    assert "mode_error=" in r.headers["location"] and node_mode.current() == "query"
    r = client.post("/admin/system/mode", data={"mode": "custom"}, headers={"X-Admin-Token": "sekrit"},
                    follow_redirects=False)
    assert node_mode.current() == "custom" and node_state.worker_state() == "acquire-only", \
        "custom mode: the run mode stays as it was"
    html = client.get("/admin/system", headers={"X-Admin-Token": "sekrit"}).text
    assert "in force" in re.search(r'<tr data-model-use="chat: custom[^"]*">.*?</tr>', html, re.S).group(0)
    assert client.post("/admin/system/mode", data={"mode": "embed"}).status_code in (401, 403), "the admin's only"


def test_the_modes_settings_are_written_into_the_file_and_taken_at_once(models_page):
    import tomllib
    from app.store import node_mode, node_state, platform_config
    client, path = models_page
    node_mode.switch("query", by="test")
    form = {"query_network": "seed", "embed_network": "download-seed", "embed_down_max": "400Mbit",
            "embed_up_max": "", "chat_down_max": "2MB", "chat_up_max": "500KB"}
    r = client.post("/admin/system/modes", data=form, headers={"X-Admin-Token": "sekrit"}, follow_redirects=False)
    assert r.status_code == 303 and "mode_saved=1" in r.headers["location"]
    text = path.read_text(encoding="utf-8")
    assert tomllib.loads(text)["modes"] == {"query_network": "seed", "embed_down_max": "400Mbit",
                                            "chat_down_max": "2MB", "chat_up_max": "500KB"}, \
        "a choice left as it was (embed's) is not written"
    assert text.startswith("# the node\n"), "the rest of the file kept"
    node_mode.forget()
    st = node_state.worker_state()
    assert st == "acquire-only", "query mode's run mode does not move with its network choice"
    assert node_state.runs(st, node_state.SEED) and not node_state.runs(st, node_state.FETCH), \
        "the node IS in query mode: its network choice is in force at once"
    assert platform_config.load().modes.budget("query") == (2_000_000, 500_000)
    # an empty budget: the key removed, [budget]'s in force; the same form again writes nothing
    r = client.post("/admin/system/modes", data={**form, "chat_up_max": ""}, headers={"X-Admin-Token": "sekrit"},
                    follow_redirects=False)
    assert "chat_up_max" not in tomllib.loads(path.read_text(encoding="utf-8"))["modes"]
    before = path.read_text(encoding="utf-8")
    r = client.post("/admin/system/modes", data={**form, "chat_up_max": ""}, headers={"X-Admin-Token": "sekrit"},
                    follow_redirects=False)
    assert "mode_saved" not in r.headers["location"] and path.read_text(encoding="utf-8") == before


def test_a_file_that_still_names_chat_run_loses_it_when_the_page_sets_query_modes_network(models_page):
    import tomllib
    client, path = models_page
    path.write_text(path.read_text(encoding="utf-8") + '\n[modes]\nchat_run = "paused"\n', encoding="utf-8")
    html = client.get("/admin/system", headers={"X-Admin-Token": "sekrit"}).text
    assert re.search(r'<option value="none" selected>no network</option>', _mode_row(html, "query")), \
        "the first name is read as the choice it was"
    r = client.post("/admin/system/modes", data={"query_network": "seed", "embed_network": "download-seed"},
                    headers={"X-Admin-Token": "sekrit"}, follow_redirects=False)
    assert "mode_saved=1" in r.headers["location"]
    assert tomllib.loads(path.read_text(encoding="utf-8"))["modes"] == {"query_network": "seed"}


def test_a_budget_that_does_not_read_changes_nothing(models_page):
    from app.store import node_state
    client, path = models_page
    before = path.read_text(encoding="utf-8")
    node_state.set_worker_state("running")
    r = client.post("/admin/system/modes", data={"query_network": "none", "chat_down_max": "fast"},
                    headers={"X-Admin-Token": "sekrit"}, follow_redirects=False)
    assert r.status_code == 303 and "mode_error=" in r.headers["location"]
    assert path.read_text(encoding="utf-8") == before and node_state.worker_state() == "running"
    assert "not saved" in client.get(r.headers["location"], headers={"X-Admin-Token": "sekrit"}).text


def test_the_system_page_offers_embed_modes_embedding_choice_on_its_row_only(models_page):
    # operator, 2026-11-25: "In embed mode you can also choose local/p2p embedding"
    client, path = models_page
    html = client.get("/admin/system", headers={"X-Admin-Token": "sekrit"}).text
    embed, query, custom = _mode_row(html, "embed"), _mode_row(html, "query"), _mode_row(html, "custom")
    options = r'<option value="([a-z0-9-]+)"( selected)?>([^<]+)</option>'
    assert re.findall(options, _select(embed, "embed_embedding")) == [
        ("collection", " selected", "each collection&#39;s own"), ("local", "", "all local"), ("p2p", "", "all p2p")], \
        "a file that says nothing: each collection's own"
    assert 'name="embed_embedding"' not in query and "nothing is embedded" in query
    assert 'name="embed_embedding"' not in custom and "each collection's own" in custom
    path.write_text(path.read_text(encoding="utf-8") + '\n[modes]\nembed_embedding = "p2p"\n', encoding="utf-8")
    html = client.get("/admin/system", headers={"X-Admin-Token": "sekrit"}).text
    assert '<option value="p2p" selected>all p2p</option>' in _select(_mode_row(html, "embed"), "embed_embedding")


def test_the_page_writes_the_embedding_choice_and_removes_the_key_for_each_collections_own(models_page):
    import tomllib
    client, path = models_page
    post = lambda value: client.post("/admin/system/modes", data={"embed_embedding": value},   # noqa: E731
                                     headers={"X-Admin-Token": "sekrit"}, follow_redirects=False)
    r = post("p2p")
    assert r.status_code == 303 and "mode_saved=1" in r.headers["location"]
    assert tomllib.loads(path.read_text(encoding="utf-8"))["modes"] == {"embed_embedding": "p2p"}
    assert "mode_saved" not in post("p2p").headers["location"], "the same choice again writes nothing"
    assert "mode_saved=1" in post("collection").headers["location"]
    assert "embed_embedding" not in tomllib.loads(path.read_text(encoding="utf-8")).get("modes", {}), \
        "each collection's own is the key's absence"
    before = path.read_text(encoding="utf-8")
    r = post("everything")
    assert "mode_error=" in r.headers["location"] and path.read_text(encoding="utf-8") == before, \
        "a word that is not one of the three is said, not written"


def test_a_card_says_what_embed_modes_choice_did_to_its_collection(client, monkeypatch):
    from app.store import node_mode
    note = ("embed mode's embedding choice is all p2p ([modes] embed_embedding = \"p2p\"): while the node "
            "is in embed mode this collection embeds its backlog that way")
    monkeypatch.setattr(collections_mod, "desired_embed_mode", lambda c, **kw: ("p2p", note))
    html = client.get("/admin/library", headers={"X-Admin-Token": "sekrit"}).text
    assert "data-embed-choice" in html and "embed mode&#39;s embedding choice is all p2p" in html
    monkeypatch.setattr(collections_mod, "desired_embed_mode", lambda c, **kw: ("all", None))
    assert "data-embed-choice" not in client.get("/admin/library", headers={"X-Admin-Token": "sekrit"}).text
    assert node_mode.current() == "custom"


def test_the_library_does_not_offer_run_everything_in_query_mode(client):
    from app.store import node_mode

    def buttons(html):
        return {label: bool(disabled) for disabled, label in re.findall(
            r'<button class="mode[^"]*"\s+(disabled)?[^>]*onclick="setWorkerState\([^)]*\)">([^<]+)</button>', html)}
    html = client.get("/admin/library", headers={"X-Admin-Token": "sekrit"}).text
    assert "query mode</span>" not in html and "embed mode</span>" not in html, "custom mode: no badge"
    node_mode.switch("query", by="test")
    html = client.get("/admin/library", headers={"X-Admin-Token": "sekrit"}).text
    assert "query mode</span>" in html
    got = buttons(html)
    assert got["run everything"] is True, "query mode never runs everything: grey, not a button that fails"
    assert got["download/seeding only"] is True, "the mode the node is in"
    assert got["seeding only"] is False and got["pause"] is False
    assert "embed mode runs everything" in html


def test_one_unreadable_manifest_never_takes_the_library_down(client, monkeypatch):
    """Operator, 2026-11-28: "Library tab now gives internal server error" —
    EUR-Lex5.next's manifest header overwritten ("file is not a database"),
    and every card was lost with it. The others render; it is named, with why."""
    import sqlite3
    from dataclasses import replace
    from app.engines import collections as collections_mod
    from app.surfaces import web
    from app.node import collection_card
    real = collections_mod.default_collection()
    broken = replace(real, name="EUR-Lex5.next")
    monkeypatch.setattr(collections_mod, "load_all", lambda *a, **k: [real, broken])
    monkeypatch.setattr(collections_mod, "load_public", lambda *a, **k: [real, broken])
    shelf = collection_card._collection_shelf

    def card(c, *a, **kw):
        if c.name == "EUR-Lex5.next":
            raise sqlite3.DatabaseError("file is not a database")
        return shelf(c, *a, **kw)
    monkeypatch.setattr(collection_card, "_collection_shelf", card)
    r = client.get("/admin/library", headers={"X-Admin-Token": "sekrit"})
    assert r.status_code == 200
    assert f'data-collection="{real.name}"' in r.text, "the other cards render"
    assert 'data-collection="EUR-Lex5.next" data-kind="refused"' in r.text
    assert "its manifest cannot be read (DatabaseError: file is not a database)" in r.text
    assert client.get("/library").status_code in (200, 303, 307, 401), "the users' Library renders too"


def test_the_chat_models_are_a_drop_down_of_the_servers_models(models_page):
    """Operator, 2026-11-28: "There is no drop down menu to select the other
    available models" (the four Lightning chat models to try). Each chat
    field is a select of the model server's models, the one in force
    selected and the default named first; the custom mode's `chat` is
    written too (the save ignored it)."""
    import tomllib
    client, path = models_page
    html = client.get("/admin/system", headers={"X-Admin-Token": "sekrit"}).text
    for field in ("chat_large", "chat_small", "chat"):
        sel = re.search(rf'<select name="{field}"[^>]*>(.*?)</select>', html, re.S)
        assert sel, field
        assert '<option value="chat-env" selected>chat-env — the default' in sel.group(1)
        assert '<option value="chat-a">chat-a</option>' in sel.group(1) and '<option value="chat-b">' in sel.group(1)
    assert '<input name="translate"' in html, "the other fields stay as they were"
    r = client.post("/admin/system/models", headers={"X-Admin-Token": "sekrit"}, follow_redirects=False,
                    data={"chat_large": "chat-env", "chat_small": "chat-env", "chat": "chat-a"})
    assert r.status_code == 303
    assert tomllib.loads(path.read_text(encoding="utf-8"))["models"] == {"chat": "chat-a"}
    html = client.get("/admin/system", headers={"X-Admin-Token": "sekrit"}).text
    assert _model_inputs(html)["chat"] == "chat-a"


def test_without_the_server_s_list_the_chat_fields_stay_typed(models_page, monkeypatch):
    from app.surfaces import api
    client, _ = models_page
    monkeypatch.setattr(api, "_models_at", lambda url, timeout=3.0: [])
    html = client.get("/admin/system", headers={"X-Admin-Token": "sekrit"}).text
    assert '<input name="chat_large"' in html and '<select name="chat_large"' not in html


def test_servers_that_do_not_answer_cost_the_system_page_one_timeout(monkeypatch):
    import threading
    together = threading.Barrier(3, timeout=20)          # broken, a BrokenBarrierError, where they are asked one by one
    monkeypatch.setattr(config, "CHAT_URL", "http://chat")
    monkeypatch.setattr(config, "TRANSLATE_URL", "http://translate")
    monkeypatch.setattr(config, "RERANK_URL", "http://rerank")
    monkeypatch.setattr(collections_mod, "load_all", lambda *a, **kw: [])
    monkeypatch.setattr(web, "_ping", lambda url: together.wait() >= 0 and url == "http://chat")
    assert [(h["names"], h["ok"]) for h in web._health_pings()] == [(["CHAT_URL"], True), (["TRANSLATE_URL"], False), (["RERANK_URL"], False)]
