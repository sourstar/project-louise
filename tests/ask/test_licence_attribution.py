"""What a licence makes a condition, on every hit and every picture
(docs/notes/collection-fields.md §1.4, D2; the operator, 2026-12-12, "B";
app/ask/pictures.py `attributions`, the Louvre's `attribution`,
`figure_credits` and `extra_at`): "Musée du Louvre", the notice's date of
last update and its permalink on every Louvre hit, her described source and
the reader; each picture's credit beside it — read from the notice this node
indexed, else the snapshot's record, else the provider and licence alone;
never from another source, and nothing on a collection whose plugin
declares none."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

from app.acquire import louvre as al
from app.ask import pictures as pc
from app.plugins.louvre import source as ls
from app.plugins.met import SOURCE as MET

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "tests" / "fixtures" / "louvre"
SRC = ls.LouvreSource()
ARK = "cl010062370"
UID = f"louvre:{al.native_id_of(ARK)}"


def _obj(ark: str = ARK) -> dict:
    return json.loads((FIX / f"{ark}.json").read_bytes())


def _record(ark: str = ARK, *, modified: str | None = "keep") -> dict:
    """A Louvre record as the snapshot holds it: the parsed `extra`, one
    figure entry per picture at its seq (the hashes stand in)."""
    obj = _obj(ark)
    extra = ls._listed(obj)
    if modified != "keep":
        extra["modified"] = modified
    pics = al.picture_names(obj)
    figs = [{"hash": "sha256:" + f"{i:064x}", "seq": i, "bytes": 10 + i, "media_type": "image/jpeg",
             "carried": True} for i in range(len(pics))]
    return {"uid": f"louvre:{al.native_id_of(ark)}", "title": obj.get("title"), "extra": extra,
            "figures": figs, "content_hash": "c" * 32}


# ---- the plugin declares what its licence names ------------------------------

def test_the_louvre_names_its_provider_the_notices_date_and_its_permalink():
    a = SRC.attribution(_record())
    assert a == {"by": "Musée du Louvre", "updated": "2026-08-11",
                 "link": "https://collections.louvre.fr/ark:/53355/cl010062370",
                 "license": "Licence Ouverte 2.0 (Etalab)"}
    # a notice that states no date shows none: the corpus does not say it
    assert SRC.attribution(_record(modified=None))["updated"] is None
    assert SRC.attribution({}) == {"by": "Musée du Louvre", "updated": None, "link": None,
                                   "license": "Licence Ouverte 2.0 (Etalab)"}


def test_each_pictures_credit_is_its_images_copyright_at_its_seq():
    obj = _obj()
    credits = SRC.figure_credits(_record())
    pics = al.picture_names(obj)
    images = sorted(obj["image"], key=lambda im: im["position"])
    assert credits[0] == images[0]["copyright"] == credits[1], "the image and its thumbnail share the credit"
    assert set(credits) == set(range(len(pics))), "every picture the notice credits"
    assert all(p.credit == credits[i] for i, p in enumerate(pics))


def test_extra_at_reads_the_notice_this_node_indexed(tmp_path):
    unit = tmp_path / "object.json"
    obj = _obj()
    obj["modified "] = "2026-12-01"                 # revised since the snapshot
    unit.write_text(json.dumps(obj), encoding="utf-8")
    assert SRC.extra_at(unit)["modified"] == "2026-12-01"
    assert SRC.extra_at(tmp_path / "missing.json") is None
    (tmp_path / "bad.json").write_text("{", encoding="utf-8")
    assert SRC.extra_at(tmp_path / "bad.json") is None


# ---- the pictures carry their credit ----------------------------------------

def test_a_louvre_pictures_preview_and_downloads_carry_each_credit_and_the_mets_carry_none():
    rec = _record()
    credit = _obj()["image"][0]["copyright"]
    p = pc.of_record("louvre", SRC, rec)
    assert p["preview"]["by"] == "source" and p["preview"]["credit"] == credit
    assert all("credit" in d for d in p["downloads"]) and p["downloads"][0]["credit"] == credit
    assert p["link"] == "https://collections.louvre.fr/ark:/53355/cl010062370" and p["at"] == "the Louvre"
    met = {"uid": "met:9", "extra": {"objectURL": "https://www.metmuseum.org/x"},
           "figures": [{"hash": "sha256:" + "1" * 64, "seq": 0, "media_type": "image/jpeg", "carried": True}]}
    m = pc.of_record("met", MET, met)
    assert all("credit" not in d for d in m["downloads"]) and "credit" not in (m["preview"] or {})


# ---- read from the notice indexed, else the record, else the bare line -------

def _manifest(tmp_path: Path, rows: dict[str, str]) -> Path:
    from app.store import db
    path = tmp_path / "manifest.sqlite"
    con = sqlite3.connect(path)
    con.executescript(db.SCHEMA)
    for uid, unit in rows.items():
        con.execute("INSERT INTO documents(uid, source, native_id, path) VALUES (?,?,?,?)",
                    (uid, "louvre", uid.split(":", 1)[1], unit))
    con.commit()
    con.close()
    return path


def _ro(path: Path):
    def connect(collection):
        con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        return con
    return connect


def test_the_notice_indexed_wins_then_the_record_then_the_bare_line(tmp_path, monkeypatch):
    from app.store import db
    obj = _obj()
    obj["modified "] = "2026-12-01"
    unit = tmp_path / "objects" / "object.json"
    unit.parent.mkdir(parents=True)
    unit.write_text(json.dumps(obj), encoding="utf-8")
    other = f"louvre:{al.native_id_of('cl010000780')}"
    third = f"louvre:{al.native_id_of('cl010254414')}"
    monkeypatch.setattr(db, "read_only_connect", _ro(_manifest(tmp_path, {UID: str(unit),
                                                                          other: str(tmp_path / "gone.json")})))
    got = pc.attributions(SimpleNamespace(name="louvre"), SRC,
                          {UID: _record(), other: _record("cl010000780"), third: None})
    assert got[UID]["updated"] == "2026-12-01", "the notice this node indexed, newer than the snapshot"
    assert got[other]["updated"] == "2026-08-11" and got[other]["link"].endswith("/cl010000780"), \
        "its notice unreadable: the snapshot's record"
    assert got[third] == SRC.attribution({}), "neither: the provider and licence alone"
    # a plugin that declares none: nothing
    assert pc.attributions(SimpleNamespace(name="met"), MET, {"met:9": {}}) == {}


def test_a_manifest_that_cannot_be_read_falls_back_to_the_records(monkeypatch):
    from app.store import db

    def boom(collection):
        raise sqlite3.OperationalError("unable to open database file")
    monkeypatch.setattr(db, "read_only_connect", boom)
    got = pc.attributions(SimpleNamespace(name="louvre"), SRC, {UID: _record()})
    assert got[UID]["updated"] == "2026-08-11"


def test_the_manifest_read_is_one_primary_key_probe_per_uid():
    from app.store import db
    con = sqlite3.connect(":memory:")
    con.executescript(db.SCHEMA)
    plan = " ".join(str(r[-1]) for r in con.execute(
        "EXPLAIN QUERY PLAN " + pc.PATH_OF_SQL.format("?,?,?"), ["a", "b", "c"]))
    assert "USING INDEX sqlite_autoindex_documents_1 (uid=?)" in plan, plan
    assert "SCAN" not in plan and "TEMP B-TREE" not in plan, plan


# ---- wired on the page's hits and the API's lists ----------------------------

def _wire(monkeypatch, tmp_path, *, held: bool = True):
    from app.engines import collections as collections_mod
    from app.store import db
    from app.hold import collection as col
    yellow = SimpleNamespace(cls="yellow")
    lv_codex = SimpleNamespace(collection_id="sha256:" + "a" * 64, license=yellow, step_of=None, plugin="louvre")
    her_codex = SimpleNamespace(collection_id="sha256:" + "b" * 64, license=yellow, plugin="step",
                                step_of={"collection_id": lv_codex.collection_id, "snapshot": "2026-11",
                                         "method": {"model": {"label": "Q"}}})
    lv = SimpleNamespace(name="louvre", plugin="louvre", codex=lv_codex)
    her = SimpleNamespace(name="louvre-described", plugin="step", codex=her_codex)
    monkeypatch.setattr(collections_mod, "load_all", lambda **k: [lv, her])
    monkeypatch.setattr(col, "name_of", lambda root, cid: "louvre")
    her_rec = {"uid": "step:5", "extra": {"source": {"uid": UID, "content_hash": "c" * 32}}, "figures": []}
    recs = {("louvre", UID): _record() if held else None, ("louvre-described", "step:5"): her_rec}
    monkeypatch.setattr(pc, "_record", lambda root, name, codex, uid: recs.get((name, uid)))
    monkeypatch.setattr(db, "read_only_connect", lambda c: None)       # no manifest: the record answers
    return lv, her


def test_every_louvre_hit_and_her_described_source_carry_the_attribution(monkeypatch, tmp_path):
    _wire(monkeypatch, tmp_path)
    result = {"hits": [{"chunk_id": f"{UID}:0:1", "uid": UID, "source_collection": "louvre"},
                       {"chunk_id": "step:5:0:1", "uid": "step:5", "source_collection": "louvre-described"}]}
    pc.attach(result, root=tmp_path, visible={"louvre", "louvre-described"})
    [one] = result["hits"]
    assert one["attribution"]["by"] == "Musée du Louvre" and one["attribution"]["updated"] == "2026-08-11"
    assert one["pictures"]["downloads"][0]["credit"]
    # her hit first: the source she describes carries it inside `described`
    result = {"hits": [{"chunk_id": "step:5:0:1", "uid": "step:5", "source_collection": "louvre-described"}]}
    pc.attach(result, root=tmp_path, visible={"louvre", "louvre-described"})
    d = result["hits"][0]["described"]
    assert d["attribution"]["link"].endswith("/cl010062370") and d["pictures"]["preview"]["credit"]
    # merged under her hit, the record's attribution rides along
    result = {"hits": [{"chunk_id": "step:5:0:1", "uid": "step:5", "source_collection": "louvre-described"},
                       {"chunk_id": f"{UID}:0:1", "uid": UID, "source_collection": "louvre"}]}
    pc.attach(result, root=tmp_path, visible={"louvre", "louvre-described"})
    [kept] = result["hits"]
    assert kept["uid"] == "step:5" and kept["attribution"]["updated"] == "2026-08-11"


def test_a_hit_with_no_snapshot_record_still_carries_the_provider(monkeypatch, tmp_path):
    _wire(monkeypatch, tmp_path, held=False)
    result = {"hits": [{"chunk_id": f"{UID}:0:1", "uid": UID, "source_collection": "louvre"}]}
    pc.attach(result, root=tmp_path, visible={"louvre"})
    h = result["hits"][0]
    assert h["attribution"] == SRC.attribution({}) and "pictures" not in h


def test_the_api_lists_carry_the_same_attribution(monkeypatch, tmp_path):
    lv, _her = _wire(monkeypatch, tmp_path)
    a = {"chunk_id": f"{UID}:0:1", "uid": UID, "rank": 1}
    lists = [{"hits": [a]}]
    assert pc.attach_lists(lists, {id(a): lv}, root=tmp_path, visible={"louvre"}) == []
    [one] = lists[0]["hits"]
    assert one["attribution"]["updated"] == "2026-08-11" and one["pictures"]["downloads"][0]["credit"]
    assert not any(k.startswith("_") for k in one)


# ---- shown on the page and the reader ----------------------------------------

def test_the_ask_page_shows_the_attribution_and_each_pictures_credit():
    from app.surfaces import web
    rec = _record()
    credit = _obj()["image"][0]["copyright"]
    louvre = {"chunk_id": f"{UID}:0:1", "book_id": 1, "uid": UID, "title": "Mona Lisa", "lang": "fr",
              "text": "Portrait", "source_collection": "louvre", "pictures": pc.of_record("louvre", SRC, rec),
              "attribution": SRC.attribution(rec)}
    met = {"chunk_id": "met:9:0:1", "book_id": 9, "uid": "met:9", "title": "Wheat Field", "lang": "en",
           "text": "x", "source_collection": "met"}
    html = web.TEMPLATES.env.get_template("_ask_results.html").render(
        result={"hits": [louvre, met], "catalog": [], "facts": [], "timings": {}})
    assert html.count("data-attribution") == 1, "on the Louvre's hit, not the Met's"
    assert "Musée du Louvre · last updated 2026-08-11 · Licence Ouverte 2.0 (Etalab)" in html
    assert 'href="https://collections.louvre.fr/ark:/53355/cl010062370"' in html
    assert f'<span class="picture-credit">{credit}</span>' in html, "the preview's credit under it"
    assert f"— {credit}" in html, "each download names its credit"


def test_the_reader_shows_the_attribution(monkeypatch):
    from app.surfaces import web
    doc = {"header": {"uid": UID, "title": "Mona Lisa", "lang": "fr", "reference": "", "origin_url": None},
           "chunks": []}
    monkeypatch.setattr(pc, "_record", lambda root, name, codex, uid: _record())
    from app.store import db
    monkeypatch.setattr(db, "read_only_connect", lambda c: None)
    c = SimpleNamespace(name="louvre", plugin="louvre", codex=SimpleNamespace())
    web._reader_attribution(c, doc)
    assert doc["header"]["attribution"]["updated"] == "2026-08-11"
    html = web.TEMPLATES.env.get_template("reader.html").render(
        collection="louvre", book_id=1, doc=doc, highlights=[], fragment=True, plugin_label="Louvre")
    assert "Musée du Louvre · last updated 2026-08-11" in html and "data-attribution" in html
    # a collection whose plugin declares none: nothing added
    plain = {"header": {"uid": "gutenberg:1"}, "chunks": []}
    web._reader_attribution(SimpleNamespace(name="gutenberg", plugin="gutenberg", codex=None), plain)
    assert "attribution" not in plain["header"]


# ---- in the answer's PDF -----------------------------------------------------

def test_the_answers_pdf_shows_each_louvre_references_attribution(monkeypatch, tmp_path):
    from datetime import datetime, timezone

    from app.ask import ask_pdf
    from app.engines import collections as collections_mod
    _wire(monkeypatch, tmp_path)
    monkeypatch.setattr(collections_mod, "hidden_here", lambda c: False)
    doc = ask_pdf.AskPdf(question="La Joconde ?", answer="See [1].", references=[
        ask_pdf.PdfReference(n=1, title="Mona Lisa", collection="louvre", book="1", chunk=f"{UID}:0:1"),
        ask_pdf.PdfReference(n=2, title="Wheat Field", collection="met", book="9", chunk="met:9:0:1")])
    html = ask_pdf.build_html(doc, base_url="https://n.example/", node="n",
                              when=datetime(2026, 12, 12, tzinfo=timezone.utc))
    assert html.count("data-attribution") == 1, "on the Louvre's entry, not the Met's"
    assert "Musée du Louvre · last updated 2026-08-11 · Licence Ouverte 2.0 (Etalab)" in html
    assert 'href="https://collections.louvre.fr/ark:/53355/cl010062370"' in html
    # hidden from the viewer: nothing said about it
    monkeypatch.setattr(collections_mod, "hidden_here", lambda c: c.name == "louvre")
    assert "data-attribution" not in ask_pdf.build_html(
        doc, base_url="https://n.example/", node="n", when=datetime(2026, 12, 12, tzinfo=timezone.utc))
    # a lookup that fails leaves the entry as it was, never the PDF
    monkeypatch.setattr(collections_mod, "load_all", lambda **k: 1 / 0)
    assert "Mona Lisa" in ask_pdf.build_html(
        doc, base_url="https://n.example/", node="n", when=datetime(2026, 12, 12, tzinfo=timezone.utc))


def test_a_link_that_is_not_http_is_never_carried(monkeypatch, tmp_path):
    """München's review, 2026-12-12: autoescaping does not stop a
    `javascript:` URL in an href."""
    for bad in ("javascript:alert(1)", "file:///etc/passwd", "//no-scheme", "https://x y", " "):
        rec = _record()
        rec["extra"]["url"] = bad
        assert pc.attribution(SRC, rec)["link"] is None, bad
        assert pc.attributions(None, SRC, {UID: rec})[UID]["link"] is None, bad
    ok = _record()
    assert pc.attribution(SRC, ok)["link"] == "https://collections.louvre.fr/ark:/53355/cl010062370"
    # nothing to render: the line keeps its provider, date and licence, no href
    from app.surfaces import web
    rec = _record()
    rec["extra"]["url"] = "javascript:alert(1)"
    html = web.TEMPLATES.env.get_template("_ask_results.html").render(result={"hits": [
        {"chunk_id": f"{UID}:0:1", "book_id": 1, "uid": UID, "title": "Mona Lisa", "lang": "fr", "text": "x",
         "source_collection": "louvre", "attribution": pc.attribution(SRC, rec)}],
        "catalog": [], "facts": [], "timings": {}})
    assert "javascript:" not in html and "Musée du Louvre · last updated 2026-08-11" in html
