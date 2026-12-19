"""A Library card: status in sight, its prose under Details, its buttons
under Options, and what discards work asks first (operator, 2026-11-02:
"Interface changes: library tab, in each model card hide all the
descriptive text in a Details expandable section and all the buttons in a
Options section, keep embed mode and share check box visible; for the
buttons reprocess/rescan/remove add a confirmation step with a warning on
the effect, to prevent accidental clicks").

The page is read as a browser builds it (html.parser), card by card: which
drawer every control sits in, whether each drawer is closed, what each
confirmation says. tests/test_library_confirm_browser.py clicks through
the same dialogs in a real browser.
"""
from __future__ import annotations

import html as html_mod
import re
import time
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient

from app.engines import collections as collections_mod, spaces
from app.store import config, db, node_state
from app.surfaces import web
from app.node import collection_card
from app.surfaces.api import app


@pytest.fixture
def client(isolated_config, monkeypatch):
    monkeypatch.setattr(spaces, "resolve_embed_model_hash", lambda *a: ("abc123", False))
    monkeypatch.setattr(web, "_ping", lambda url: True)
    monkeypatch.setattr(config, "ADMIN_TOKEN", "sekrit")
    node_state.set_worker_state("running")          # a scan parses: rescan is live
    with TestClient(app) as c:
        c.headers["X-Admin-Token"] = "sekrit"
        yield c


class _Cards(HTMLParser):
    """Every held collection's card (`.panel[data-collection]`, not the
    refused ones): its drawers, its controls with the drawer each sits in,
    and its confirmation <template>s with their text."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.cards: dict[str, dict] = {}
        self._card: dict | None = None
        self._depth = 0
        self._drawers: list[dict] = []
        self._summary: dict | None = None
        self._template: dict | None = None
        self._button: dict | None = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if self._card is None:
            if (tag == "div" and "data-collection" in a and "panel" in (a.get("class") or "")
                    and a.get("data-kind") != "refused"):
                self._card = {"name": a["data-collection"], "kind": a.get("data-kind"),
                              "drawers": [], "controls": [], "templates": {}}
                self._depth = 1
            return
        if tag == "div":
            self._depth += 1
        if tag == "details":
            d = {"drawer": a.get("data-drawer"), "class": a.get("class"), "open": "open" in a, "summary": ""}
            self._card["drawers"].append(d)
            self._drawers.append(d)
        elif tag == "summary":
            self._summary = self._drawers[-1]
        elif tag == "template":
            self._template = {"attrs": a, "text": ""}
        elif tag in ("button", "select", "input") and self._template is None:
            ctl = {"tag": tag, "attrs": a, "text": "",
                   "drawer": self._drawers[-1]["drawer"] if self._drawers else None}
            self._card["controls"].append(ctl)
            if tag == "button":
                self._button = ctl

    def handle_endtag(self, tag):
        if self._card is None:
            return
        if tag == "div":
            self._depth -= 1
            if self._depth == 0:
                self.cards[self._card["name"]] = self._card
                self._card = None
        elif tag == "details":
            self._drawers.pop()
        elif tag == "summary":
            self._summary = None
        elif tag == "template":
            t = self._template
            t["text"] = " ".join(t["text"].split())
            self._card["templates"][t["attrs"]["data-confirm"]] = t
            self._template = None
        elif tag == "button":
            self._button = None

    def handle_data(self, data):
        if self._summary is not None:
            self._summary["summary"] += data
        if self._template is not None:
            self._template["text"] += data
        if self._button is not None:
            self._button["text"] += data


def _cards(html: str) -> dict[str, dict]:
    p = _Cards()
    p.feed(html)
    return p.cards


def _buttons(card: dict) -> dict[str, dict]:
    return {" ".join(c["text"].split()): c for c in card["controls"] if c["tag"] == "button"}


def _function(html: str, name: str) -> str:
    """The body of `function name(` in the page's script, up to the next
    top-level function."""
    start = re.search(r"(async )?function " + re.escape(name) + r"\(", html).start()
    nxt = re.search(r"\n(async )?function |\n// ", html[start + 10:])
    return html[start:start + 10 + (nxt.start() if nxt else len(html))]


def _seed(con):
    """Five documents: three indexed, two of them embedded, two blocked."""
    rows = [(1, 1, 1, None), (2, 1, 1, None), (3, 1, 0, None), (4, 0, 0, "fts: boom"), (5, 0, 0, "rdf: bad")]
    for i, fts, emb, err in rows:
        con.execute("INSERT INTO documents(uid,source,native_id,path,lang,in_scope,rdf_done,fts_done,"
                    "embed_done,error) VALUES(?,?,?,?,?,1,1,?,?,?)",
                    (f"gutenberg:{i}", "gutenberg", str(i), f"/x/{i}", "en", fts, emb, err))


# ---- the two closed lines ---------------------------------------------------

def test_every_card_has_a_closed_details_and_a_closed_options_line(client):
    card = _cards(client.get("/admin/library").text)["gutenberg"]
    assert [(d["drawer"], d["summary"].strip()) for d in card["drawers"]] == [
        ("details", "Details"), ("options", "Options")]
    for d in card["drawers"]:
        assert d["class"] == "more", "the one look: details.more, the Ask tab's Settings line"
        assert not d["open"], f"{d['drawer']} is drawn open"


def test_embed_mode_and_share_stay_in_sight_and_every_button_is_under_options(client):
    card = _cards(client.get("/admin/library").text)["gutenberg"]
    select = [c for c in card["controls"] if c["tag"] == "select"]
    boxes = [c for c in card["controls"] if c["tag"] == "input" and c["attrs"].get("type") == "checkbox"]
    share = [c for c in boxes if "setShare(" in c["attrs"]["onchange"]]
    # the lock box beside it (operator, 2026-11-27: "a "lock" checkbox per collection")
    lock = [c for c in boxes if "setLocked(" in c["attrs"]["onchange"]]
    # and the hide box (operator, 2026-11-28: "a "hide" check per collection")
    hide = [c for c in boxes if "setHidden(" in c["attrs"]["onchange"]]
    assert len(select) == 1 and "setEmbedMode(" in select[0]["attrs"]["onchange"]
    assert len(share) == 1 and len(lock) == 1 and len(hide) == 1 and len(boxes) == 3
    assert select[0]["drawer"] is None and share[0]["drawer"] is None and lock[0]["drawer"] is None \
        and hide[0]["drawer"] is None, \
        "the controls stay in sight"
    buttons = _buttons(card)
    assert {"grow profile…", "clear errors & retry…", "reprocess lexical index…", "rescan…",
            "export bundle", "import bundle…", "remove…"} <= set(buttons)
    assert {label: b["drawer"] for label, b in buttons.items()} == {label: "options" for label in buttons}


def test_the_prose_is_under_details_and_the_status_in_sight(client):
    con = db.connect(collections_mod.default_collection())
    _seed(con)
    html = client.get("/admin/library").text
    card_html = html[html.index('data-collection="gutenberg"'):]
    card_html = card_html[:card_html.index('data-drawer="options"')]
    details_at = card_html.index('data-drawer="details"')
    in_sight, details = card_html[:details_at], card_html[details_at:]
    for status in ("parsed", "indexed", "embedded", "space: ", "Embed mode",
                   ">2 blocked</span>"):
        assert status in in_sight, status
    for prose in ("fetch stage: off", "delta freshness:", "on-demand queue:",
                  "failed a stage or exhausted retries —"):
        assert prose in details and prose not in in_sight, prose


# ---- what discards work asks first ------------------------------------------

def test_reprocess_rescan_clear_and_remove_go_through_a_confirmation(client):
    html = client.get("/admin/library").text
    buttons = _buttons(_cards(html)["gutenberg"])
    assert buttons["clear errors & retry…"]["attrs"]["onclick"] == "confirmAction('errors', 'gutenberg')"
    assert buttons["reprocess lexical index…"]["attrs"]["onclick"] == "confirmAction('reprocess', 'gutenberg')"
    assert buttons["rescan…"]["attrs"]["onclick"] == "confirmAction('rescan', 'gutenberg')"
    assert buttons["remove…"]["attrs"]["onclick"] == "removeCollection('gutenberg', 'origin')"
    # nothing on a card posts from its own click
    for name, card in _cards(html).items():
        for c in card["controls"]:
            on = c["attrs"].get("onclick") or ""
            for direct in ("libReset(", "libDiscover(", "doRemove(", "postJSON(", "rescanAll("):
                assert direct not in on, f"{name}: {c['text'].strip()!r} posts directly: {on}"
    # the top panel's rescan of every collection asks too
    assert re.search(r'<button onclick="confirmAction\(\'rescan-all\'\)"[^>]*>rescan all collections…</button>', html)
    # the confirmation posts only from its labelled button; Cancel has the focus
    confirm = _function(html, "confirmAction")
    assert "showModal(" in confirm and "postJSON" not in confirm
    assert "confirm-go').onclick=()=>{hideModal();CONFIRMED[what](name)}" in confirm
    assert "getElementById('confirm-cancel').focus()" in confirm
    table = html[html.index("const CONFIRMED={"):html.index("};", html.index("const CONFIRMED={"))]
    for what, call in (("errors", "libReset(name,'errors')"), ("reprocess", "libReset(name,'fts')"),
                       ("rescan", "libDiscover(name)"), ("'rescan-all'", "rescanAll()")):
        assert re.search(re.escape(what) + r":\(?\w*\)?=>" + re.escape(call), table), (what, table)
    remove = _function(html, "removeCollection")
    assert "showModal(" in remove and "postJSON" not in remove, "remove… opens its dialog and posts nothing"
    assert "getElementById('confirm-cancel').focus()" in remove
    assert "postJSON('/admin/library/'+name+'/remove'" in _function(html, "doRemove")


def test_each_warning_names_the_effect_and_the_cards_numbers(client):
    _seed(db.connect(collections_mod.default_collection()))
    html = client.get("/admin/library").text
    t = _cards(html)["gutenberg"]["templates"]
    assert set(t) == {"errors", "reprocess", "rescan", "remove"}
    assert t["reprocess"]["attrs"]["data-label"] == "Reprocess gutenberg"
    assert "The lexical index is rebuilt from the start: the 3 documents indexed now are chunked and indexed again" \
        in t["reprocess"]["text"]
    assert "The vectors are kept: nothing is embedded again." in t["reprocess"]["text"]
    assert "about as long as indexing them took the first time" in t["reprocess"]["text"], "no rate measured yet"
    assert t["rescan"]["attrs"]["data-label"] == "Rescan gutenberg"
    assert "Every file of its corpus folder is examined again, none skipped" in t["rescan"]["text"]
    assert "(5 documents known now)" in t["rescan"]["text"]
    assert "parsed, indexed and embedded again" in t["rescan"]["text"]
    assert "the page waits until the scan is done" in t["rescan"]["text"]
    assert t["errors"]["attrs"]["data-label"] == "Clear errors on gutenberg"
    assert "The 2 blocked documents lose the error recorded on them" in t["errors"]["text"]
    assert "the errors stay in the System log" in t["errors"]["text"]
    assert t["remove"]["text"] == "It holds 5 documents: 3 indexed, 2 embedded."
    remove = _function(html, "removeCollection")
    for effect in ("<b>It cannot be undone</b>", "deletes this node's copy now",
                   "Nothing on disk is deleted", "Remove ${esc(name)}</button>", "held.innerHTML"):
        assert effect in remove, effect
    top = html[html.index('<template data-confirm="rescan-all"'):]
    top = " ".join(top[:top.index("</template>")].split())
    assert 'data-label="Rescan all collections"' in top and "Rescan all 1 collection?" in top


def test_the_reprocess_warning_quotes_the_time_at_the_measured_rate(isolated_config):
    shelf = collection_card._collection_shelf(collections_mod.default_collection(), {}, "running")
    shelf.update(fts_done=30_000, stage_rates={**shelf["stage_rates"], "fts": 10_000})
    html = web.TEMPLATES.env.get_template("library.html").render(
        request=None, active="library", shelves=[shelf], counts_age=0, plugins=[],
        plugin_profiles={}, plugin_extras={}, corpus_mounts=[], corpus_mounts_dir="", worker_state="running")
    text = _cards(html)["gutenberg"]["templates"]["reprocess"]["text"]
    assert "the 30.000 documents indexed now" in text
    assert "At the indexing rate measured here (10.000 documents an hour) that takes ~3h." in text


def test_a_copy_taken_from_peers_defaults_its_removal_to_forget(isolated_config):
    """The shelf carries `source`, so the dialog's default matches the
    route's: a SHARD copy is forgotten, one built here retired. Without it
    every card called itself "built here from a corpus"."""
    shelf = collection_card._collection_shelf(collections_mod.default_collection(), {}, "running")
    assert shelf["source"] == "origin"
    shelf["source"] = "shard"
    html = web.TEMPLATES.env.get_template("library.html").render(
        request=None, active="library", shelves=[shelf], counts_age=0, plugins=[],
        plugin_profiles={}, plugin_extras={}, corpus_mounts=[], corpus_mounts_dir="", worker_state="running")
    assert _buttons(_cards(html)["gutenberg"])["remove…"]["attrs"]["onclick"] == "removeCollection('gutenberg', 'shard')"


# ---- what stops it embedding, in sight (RULE 2, 2026-11-06) ------------------

def _in_sight_text(html: str, name: str) -> str:
    """The card's text above its Details line, tags dropped, as read."""
    import html as html_mod
    card = html[html.index(f'data-collection="{name}"'):]
    card = card[:card.index('data-drawer="details"')]
    return " ".join(html_mod.unescape(re.sub(r"<[^>]+>", " ", card)).split())


def _paused_badge(html: str, name: str) -> str:
    """The card's "paused" badge, beside its name, tag and title as served."""
    card = html[html.index(f'data-collection="{name}"'):]
    head = card[:card.index("</h2>")]
    return head[head.index("data-paused"):]


def test_a_paused_collection_says_who_paused_it_and_resume_is_under_options(client):
    """wikidata was turned on in the Library and sat paused on its own for
    hours, carried over by a rename; the card never said so."""
    html = client.get("/admin/library").text
    assert "resume" not in _buttons(_cards(html)["gutenberg"])
    assert "paused" not in _in_sight_text(html, "gutenberg")
    node_state.set_paused("gutenberg", True, by="rename g -> gutenberg")
    at = node_state.pause_history()[-1]["at"]
    when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(at))
    html = client.get("/admin/library").text
    # its setting embeds (on-demand): a "paused" badge beside the name, what
    # stops it in its title, no sentence on the card (operator, 2026-12-01)
    sight = _in_sight_text(html, "gutenberg")
    badge = _paused_badge(html, "gutenberg")
    assert (f'gutenberg is paused on its own, by &#34;rename g -&gt; gutenberg&#34; on {when}' in badge
            or f'gutenberg is paused on its own, by "rename g -> gutenberg" on {when}' in html_mod.unescape(badge)), badge
    assert "nothing embeds" not in sight and "the worker runs nothing" not in sight and sight.count("paused") == 1
    resume = _buttons(_cards(html)["gutenberg"])["resume"]
    assert resume["drawer"] == "options" and resume["attrs"]["onclick"] == "resumeCollection('gutenberg')"
    assert "postJSON('/admin/library/'+name+'/resume'" in _function(html, "resumeCollection")
    # its setting off: the pause is said on its own, once
    assert client.post("/admin/library/gutenberg/embed-mode", json={"mode": "off"}).status_code == 200
    html = client.get("/admin/library").text
    sight = _in_sight_text(html, "gutenberg")
    assert (f"paused by rename g -> gutenberg on {when} — Options › resume"
            in html_mod.unescape(_paused_badge(html, "gutenberg"))), "who paused it and when, in its title"
    assert "nothing embeds" not in sight and "the worker runs nothing" not in sight and sight.count("paused") == 1


# ---- a frozen collection: the badge, since when and by whom, Unfreeze ---------

def _details_text(html: str, name: str) -> str:
    """The card's Details line, opened, tags dropped, as read."""
    import html as html_mod
    card = html[html.index(f'data-collection="{name}"'):]
    card = card[card.index('data-drawer="details"'):card.index('data-drawer="options"')]
    return " ".join(html_mod.unescape(re.sub(r"<[^>]+>", " ", card)).split())


def test_a_frozen_collection_shows_its_badge_since_when_by_whom_and_unfreeze_under_options(client):
    """docs/notes/collection-freeze.md §11: the badge in sight, who froze it
    and when in the Details line — app/hold/status.py's sentence, not the
    template's — and Unfreeze behind the card's warning. Freeze itself is
    the operator's command-line choice: the card never offers it."""
    from app.hold import status
    html = client.get("/admin/library").text
    card = _cards(html)["gutenberg"]
    assert "data-frozen" not in html and "frozen" not in _in_sight_text(html, "gutenberg")
    assert "unfreeze…" not in _buttons(card) and "unfreeze" not in card["templates"]
    node_state.set_frozen("other", True, by="louise node freeze other")
    assert "data-frozen" not in client.get("/admin/library").text, "another collection's freeze is not this card's"

    node_state.set_frozen("gutenberg", True, by="louise node freeze gutenberg (from bash, user op)")
    when = node_state.frozen_since("gutenberg")["when"]
    html = client.get("/admin/library").text
    card = _cards(html)["gutenberg"]
    says = status.frozen("gutenberg")["says"]
    assert re.search(r'<span class="badge brass" data-frozen title="[^"]+">frozen</span>', html)
    assert "frozen" in _in_sight_text(html, "gutenberg").split() and says not in _in_sight_text(html, "gutenberg")
    details = _details_text(html, "gutenberg")
    assert says in details and f'since {when}, by "louise node freeze gutenberg (from bash, user op)"' in details
    unfreeze = _buttons(card)["unfreeze…"]
    assert unfreeze["drawer"] == "options" and unfreeze["attrs"]["onclick"] == "confirmAction('unfreeze', 'gutenberg')"
    warn = card["templates"]["unfreeze"]
    assert warn["attrs"]["data-label"] == "Unfreeze gutenberg"
    assert f"The version it holds, kept since {when}, stops being kept:" in warn["text"]
    assert "its origin is fetched and scanned again" in warn["text"] and "It is also paused" not in warn["text"]
    assert "louise node freeze gutenberg, on the node's command line" in warn["text"]
    table = html[html.index("const CONFIRMED={"):html.index("};", html.index("const CONFIRMED={"))]
    assert "unfreeze:name=>unfreezeCollection(name)" in table
    assert "postJSON('/admin/library/'+name+'/unfreeze'" in _function(html, "unfreezeCollection")
    assert not [b for b in _buttons(card) if b.startswith("freeze")] and "/freeze'" not in html, \
        "freeze is not offered in the Library"
    # paused as well: the warning says it catches up only once resumed
    node_state.set_paused("gutenberg", True, by="louise node pause gutenberg")
    warn = _cards(client.get("/admin/library").text)["gutenberg"]["templates"]["unfreeze"]
    assert "It is also paused: nothing runs for it until it is resumed, and then it catches up." in warn["text"]


def test_a_mode_that_does_not_embed_is_said_beside_the_setting(client):
    node_state.set_worker_state("acquire-only")
    html = client.get("/admin/library").text
    sight = _in_sight_text(html, "gutenberg")
    assert "paused" in sight and "nothing embeds" not in sight, sight
    assert 'The node is in "download/seeding only" mode' in html_mod.unescape(_paused_badge(html, "gutenberg"))
    # turning it on where something blocks says so, and does not just toast "saved"
    set_mode = _function(client.get("/admin/library").text, "setEmbedMode")
    assert "(d.blocked||[]).length" in set_mode and "showModal(" in set_mode and "esc(d.note)" in set_mode


def test_a_cards_rescan_stays_grey_where_the_mode_parses_nothing(client):
    node_state.set_worker_state("paused")
    rescan = _buttons(_cards(client.get("/admin/library").text)["gutenberg"])["rescan…"]
    assert "disabled" in rescan["attrs"] and "parses nothing" in rescan["attrs"]["title"]


def test_an_annotations_card_has_the_same_two_lines(client, monkeypatch):
    from tests.test_web_collections import _an_annotations_collection
    _an_annotations_collection(monkeypatch)
    card = _cards(client.get("/admin/library").text)["pubmed-same-work"]
    assert card["kind"] == "annotations"
    assert [(d["drawer"], d["summary"].strip(), d["open"]) for d in card["drawers"]] == [
        ("details", "Details", False), ("options", "Options", False)]
    share = [c for c in card["controls"] if c["attrs"].get("type") == "checkbox"]
    # its share box, its lock box (operator, 2026-11-27) and its hide box (2026-11-28), all in sight
    assert len(share) == 3 and all(c["drawer"] is None for c in share)
    assert sorted(c["attrs"]["onchange"].split("(")[0] for c in share) == ["setHidden", "setLocked", "setShare"]
    others = [c for c in card["controls"] if c not in share]
    assert others and all(c["drawer"] == "options" for c in others), others
    assert _buttons(card)["remove…"]["attrs"]["onclick"] == "removeCollection('pubmed-same-work', 'shard')"
    assert card["templates"]["remove"]["text"] == "It holds 2 claims in snapshot 2026-09."


# ---- the encoder check, while it runs (operator, 2026-11-12) -----------------

def test_a_running_encoder_check_is_shown_on_its_card_and_on_the_cards_that_wait(client, monkeypatch):
    """'IT SHOULD BE CLEARLY SHOWN IN THE COLLECTION CARD': the gated
    collection says the check runs, its run, since when and its expected end
    (from the last check on the model); another collection on the same model
    says it waits for it — or, with a gate twin, that it keeps embedding."""
    from app.engines import run_check
    html = client.get("/admin/library").text
    assert "data-gate-running" not in html and "data-gate-waiting" not in html
    recipe = collections_mod.recipe_for(next(c for c in collections_mod.load_all()
                                              if c.name == "gutenberg"))
    server, model = run_check._who(recipe, False)
    node_state.clear_gate("x", "document", server=server, model=model, seconds=645.0)
    since = time.time() - 120
    node_state.publish_gate("gutenberg", {"role": "document", "server": server, "model": model,
                                          "run": "sha256:" + "e9" * 32, "since": since,
                                          "expected_end": since + 645.0, "took_last": 645.0,
                                          "alone": True})
    sight = _in_sight_text(client.get("/admin/library").text, "gutenberg")
    assert "encoder check running document side, run sha256:e9e9e9e9e9e9e9e9" in sight, sight
    assert "(2 min ago)" in sight and "the last check on this model took 10 min 45 s" in sight
    # the same check seen from another collection on the model
    node_state.clear_gate("gutenberg", "document")
    node_state.publish_gate("legi", {"role": "document", "server": server, "model": model,
                                     "run": None, "since": since, "expected_end": None,
                                     "took_last": None, "alone": True})
    sight = _in_sight_text(client.get("/admin/library").text, "gutenberg")
    assert f"waiting for legi's encoder check on {model}" in sight, sight
    node_state.publish_gate("legi", {"role": "document", "server": server, "model": model,
                                     "run": None, "since": since, "expected_end": None,
                                     "took_last": None, "alone": False})
    sight = _in_sight_text(client.get("/admin/library").text, "gutenberg")
    assert "waiting" not in sight and "this collection keeps embedding" in sight, sight
    node_state.clear_gate("legi", "document")
    assert "data-gate" not in client.get("/admin/library").text


def test_a_check_older_than_the_stale_bound_is_not_shown_as_running(client, monkeypatch):
    node_state.publish_gate("gutenberg", {"role": "document", "server": "s", "model": "m",
                                          "run": None, "since": time.time() - node_state.GATE_STALE_S - 5,
                                          "expected_end": None, "took_last": None, "alone": True})
    assert [g["stale"] for g in node_state.gates_running()] == [True]
    assert "data-gate-running" not in client.get("/admin/library").text
    node_state.clear_all_gates()
    assert node_state.gates_running() == []
