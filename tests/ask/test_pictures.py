"""Pictures on a hit (app/ask/pictures.py; stage (e)): the Met's own small
image as the preview, the full images as downloads of the held files, the
object's page as a link; a step-sister's hit showing her source record, her
thumbnail where the source has no small image, "described by", "source not
available here", stale; one hit per source record."""
from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

from app.ask import pictures as pc
from app.plugins.met import SOURCE as MET

FULL, EXTRA, SMALL, THUMB = "sha256:" + "1" * 64, "sha256:" + "2" * 64, "sha256:" + "3" * 64, "sha256:" + "4" * 64


def _met(uid="met:9", small=True, content_hash="c" * 32):
    extra = {"primaryImage": "https://images.metmuseum.org/CRDImages/x/original/a.jpg",
             "additionalImages": ["https://images.metmuseum.org/CRDImages/x/original/b.jpg"],
             "primaryImageSmall": "https://images.metmuseum.org/CRDImages/x/web-large/a.jpg" if small else "",
             "objectURL": "https://www.metmuseum.org/art/collection/search/9"}
    figs = [{"hash": FULL, "seq": 0, "bytes": 9, "media_type": "image/jpeg", "carried": True},
            {"hash": EXTRA, "seq": 1, "bytes": 8, "media_type": "image/jpeg", "carried": True}]
    if small:
        figs.append({"hash": SMALL, "seq": 2, "bytes": 1, "media_type": "image/jpeg", "carried": True})
    return {"uid": uid, "title": "Wheat Field", "content_hash": content_hash, "extra": extra, "figures": figs}


def _q(url):
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


def test_a_met_hit_previews_the_mets_small_image_and_downloads_the_full_ones():
    p = pc.of_record("met", MET, _met())
    assert p["preview"]["hash"] == SMALL and "download" not in _q(p["preview"]["url"])
    assert [d["hash"] for d in p["downloads"]] == [FULL, EXTRA]
    assert all(_q(d["url"]) == {"collection": "met", "uid": "met:9", "hash": d["hash"], "download": "1"}
               for d in p["downloads"])
    assert p["link"] == "https://www.metmuseum.org/art/collection/search/9"
    # the Met gives no small image: a VIEW of the first full image, rendered
    # by the node for display only (the operator, 2026-11-30)
    v = pc.of_record("met", MET, _met(small=False))["preview"]
    assert v["by"] == "view" and v["hash"] == FULL and _q(v["url"]).get("view") == "1"
    assert "download" not in _q(v["url"])


def _her(fig=EXTRA, plate=True, content_hash="c" * 32):
    return {"uid": "step:5", "extra": {"source": {"uid": "met:9", "content_hash": content_hash,
                                                  "snapshot": "2026-11"}},
            "figures": [{"hash": THUMB, "seq": 0, "bytes": 3, "media_type": "image/png"}] if plate else []}


def test_her_hit_shows_the_sources_preview_never_hers():
    d = pc.of_step("met-described", "Qwen3.6-35B-A3B", _her(), "met", MET, _met())
    assert d["by"] == "Qwen3.6-35B-A3B" and d["title"] == "Wheat Field" and not d["stale"]
    assert d["pictures"]["preview"]["hash"] == SMALL and d["pictures"]["preview"]["by"] == "source"
    viewed = pc.of_step("met-described", "Q", _her(plate=False), "met", MET, _met(small=False))
    assert viewed["pictures"]["preview"]["by"] == "view" and _q(viewed["pictures"]["preview"]["url"])["collection"] == "met"


def test_a_source_not_held_or_hidden_shows_none_of_its_fields_and_a_moved_one_is_stale():
    d = pc.of_step("met-described", "Q", _her(), None, None, None)
    assert d == {"by": "Q", "source_uid": "met:9", "says": pc.NOT_HERE}
    stale = pc.of_step("met-described", "Q", _her(content_hash="0" * 32), "met", MET, _met())
    assert stale["stale"]


def test_one_hit_per_source_record_found_by_both_shown_once_at_the_first_place():
    met_hit = {"source_collection": "met", "uid": "met:9", "pictures": pc.of_record("met", MET, _met())}
    her_a = {"source_collection": "met-described", "uid": "step:5",
             "described": pc.of_step("met-described", "Q", _her(), "met", MET, _met())}
    her_b = {"source_collection": "met-described", "uid": "step:6",
             "described": pc.of_step("met-described", "Q", _her(fig=FULL, plate=False), "met", MET, _met())}
    other = {"source_collection": "gutenberg", "uid": "gutenberg:1"}
    met_hit["text"], her_b["text"] = "Title: Wheat Field", "A cypress against the sky."
    got = pc.collapse([her_a, other, met_hit, her_b])
    assert [h["uid"] for h in got] == ["step:5", "gutenberg:1"], "the best-ranked keeps its place"
    assert got[0]["found_by"] == ["description", "record"] and got[0]["pictures"] is met_hit["pictures"]
    # NOTHING IS REMOVED (invariant 4 (4)): every merged hit, in rank order, whole in what it says
    merged = got[0]["merged"]
    assert [m["uid"] for m in merged] == ["met:9", "step:6"]
    assert merged[0]["text"] == "Title: Wheat Field" and merged[0]["collection"] == "met"
    assert merged[1]["text"] == "A cypress against the sky." and merged[1]["described"] is her_b["described"]


def test_the_ask_page_draws_the_preview_the_downloads_the_link_and_her_label():
    from app.surfaces import web
    pics = pc.of_record("met", MET, _met())
    d = pc.of_step("met-described", "Qwen3.6-35B-A3B", _her(), "met", MET, _met(content_hash="0" * 32))
    hits = [{"chunk_id": "step:5:0:1", "book_id": 5, "uid": "step:5", "title": "", "lang": "en",
             "text": "A wheat field under a swirling sky.", "source_collection": "met-described",
             "described": d, "found_by": ["description", "record"],
             "merged": [{"collection": "met", "uid": "met:9", "chunk_id": "met:9:0:1",
                         "text": "Title: Wheat Field, merged"}]},
            {"chunk_id": "met:9:0:1", "book_id": 9, "uid": "met:9", "title": "Wheat Field", "lang": "en",
             "text": "Title: Wheat Field", "source_collection": "met", "pictures": pics},
            {"chunk_id": "step:6:0:1", "book_id": 6, "uid": "step:6", "title": "", "lang": "en",
             "text": "x", "source_collection": "met-described",
             "described": pc.of_step("met-described", "Q", _her(), None, None, None)}]
    html = web.TEMPLATES.env.get_template("_ask_results.html").render(
        result={"hits": hits, "catalog": [], "facts": [], "timings": {}})
    assert "described by Qwen3.6-35B-A3B" in html and "Wheat Field" in html and "stale" in html
    assert "found by both" in html
    assert "full resolution 1 ↓" in html and "download=1" in html
    assert 'href="https://www.metmuseum.org/art/collection/search/9"' in html and "at the Met" in html
    assert pc.NOT_HERE in html
    assert "Title: Wheat Field, merged" in html, "a merged hit is shown, never removed"


def test_attach_wires_both_collections_and_hides_a_hidden_source(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from app.engines import collections as collections_mod
    from app.hold import collection as col
    green = SimpleNamespace(cls="green")
    met_codex = SimpleNamespace(collection_id="sha256:" + "a" * 64, license=green, step_of=None, plugin="met")
    her_codex = SimpleNamespace(collection_id="sha256:" + "b" * 64, license=green, plugin="step",
                                step_of={"collection_id": met_codex.collection_id, "snapshot": "2026-11",
                                         "method": {"model": {"label": "Qwen3.6-35B-A3B"}}})
    cols = [SimpleNamespace(name="met", plugin="met", codex=met_codex),
            SimpleNamespace(name="met-described", plugin="step", codex=her_codex)]
    monkeypatch.setattr(collections_mod, "load_all", lambda **k: cols)
    monkeypatch.setattr(col, "name_of", lambda root, cid: "met")
    recs = {("met", "met:9"): _met(), ("met-described", "step:5"): _her()}
    monkeypatch.setattr(pc, "_record", lambda root, name, codex, uid: recs.get((name, uid)))
    result = {"hits": [{"chunk_id": "step:5:0:1", "uid": "step:5", "source_collection": "met-described"},
                       {"chunk_id": "met:9:0:1", "uid": "met:9", "source_collection": "met"}]}
    pc.attach(result, root=tmp_path, visible={"met", "met-described"})
    [one] = result["hits"]
    assert one["described"]["title"] == "Wheat Field" and one["found_by"] == ["description", "record"]
    assert one["pictures"]["link"].endswith("/search/9")
    hidden = {"hits": [{"chunk_id": "step:5:0:1", "uid": "step:5", "source_collection": "met-described"}]}
    pc.attach(hidden, root=tmp_path, visible={"met-described"})
    assert hidden["hits"][0]["described"]["says"] == pc.NOT_HERE
    assert "pictures" not in hidden["hits"][0]["described"]



def test_the_merge_keeps_both_legs_at_the_best_rank_and_the_order_otherwise():
    her = {"source_collection": "met-described", "uid": "step:5", "legs": {"text": 4, "vector": 1, "catalog": None},
           "described": pc.of_step("met-described", "Q", _her(), "met", MET, _met())}
    other = {"source_collection": "gutenberg", "uid": "gutenberg:1", "legs": {"text": 1}}
    rec = {"source_collection": "met", "uid": "met:9", "legs": {"text": 2, "vector": None, "catalog": 1},
           "pictures": pc.of_record("met", MET, _met())}
    got = pc.collapse([her, other, rec])
    assert [h["uid"] for h in got] == ["step:5", "gutenberg:1"]
    assert got[0]["legs"] == {"text": 2, "vector": 1, "catalog": 1}, "every leg that found either"


def test_the_api_lists_carry_the_same_and_are_renumbered(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from app.engines import collections as collections_mod
    from app.hold import collection as col
    green = SimpleNamespace(cls="green")
    met_codex = SimpleNamespace(collection_id="sha256:" + "a" * 64, license=green, step_of=None, plugin="met")
    her_codex = SimpleNamespace(collection_id="sha256:" + "b" * 64, license=green, plugin="step",
                                step_of={"collection_id": met_codex.collection_id, "snapshot": "2026-11",
                                         "method": {"model": {"label": "Q"}}})
    met_c = SimpleNamespace(name="met", plugin="met", codex=met_codex)
    her_c = SimpleNamespace(name="met-described", plugin="step", codex=her_codex)
    monkeypatch.setattr(collections_mod, "load_all", lambda **k: [met_c, her_c])
    monkeypatch.setattr(col, "name_of", lambda root, cid: "met")
    recs = {("met", "met:9"): _met(), ("met-described", "step:5"): _her()}
    monkeypatch.setattr(pc, "_record", lambda root, name, codex, uid: recs.get((name, uid)))
    a = {"chunk_id": "step:5:0:1", "uid": "step:5", "rank": 1, "legs": {"vector": 1}}
    b = {"chunk_id": "met:9:0:1", "uid": "met:9", "rank": 2, "legs": {"text": 1}}
    lists = [{"hits": [a, b]}]
    assert pc.attach_lists(lists, {id(a): her_c, id(b): met_c}, root=tmp_path,
                           visible={"met", "met-described"}) == []
    [one] = lists[0]["hits"]
    assert one["rank"] == 1 and one["found_by"] == ["description", "record"]
    assert one["legs"] == {"vector": 1, "text": 1} and one["pictures"]["link"]
    assert not any(k.startswith("_") for k in one), "nothing internal leaves"


def test_a_hidden_met_reads_exactly_like_one_not_held(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from app.engines import collections as collections_mod
    from app.hold import collection as col
    green = SimpleNamespace(cls="green")
    met_codex = SimpleNamespace(collection_id="sha256:" + "a" * 64, license=green, step_of=None, plugin="met")
    her_codex = SimpleNamespace(collection_id="sha256:" + "b" * 64, license=green, plugin="step",
                                step_of={"collection_id": met_codex.collection_id, "snapshot": "2026-11",
                                         "method": {"model": {"label": "Q"}}})
    her_c = SimpleNamespace(name="met-described", plugin="step", codex=her_codex)
    recs = {("met", "met:9"): _met(), ("met-described", "step:5"): _her()}
    monkeypatch.setattr(pc, "_record", lambda root, name, codex, uid: recs.get((name, uid)))

    def one(held):
        monkeypatch.setattr(collections_mod, "load_all", lambda **k: held)
        monkeypatch.setattr(col, "name_of", lambda root, cid: "met")
        r = {"hits": [{"chunk_id": "step:5:0:1", "uid": "step:5", "source_collection": "met-described"}]}
        pc.attach(r, root=tmp_path, visible={"met-described"})
        return r
    hidden = one([SimpleNamespace(name="met", plugin="met", codex=met_codex), her_c])
    not_held = one([her_c])
    assert hidden == not_held


def test_her_hit_shows_her_authors_accuracy_beside_described_by_and_it_orders_nothing(monkeypatch, tmp_path):
    """05 §5.3, amended 2026-12-13 (the operator: "Show accuracy beside the
    hit, measure the probability version later"): her Codex's index, the
    entry the SOURCE record takes, on the hit and on a merged one; "not
    measured" without a campaign; the order is the order without it."""
    import hashlib
    from types import SimpleNamespace
    from app.engines import collections as collections_mod
    from app.surfaces import web
    from app.hold import collection as col, reliability as rel
    method = {"kind": "model", "model": {"label": "Qwen3.6-35B-A3B", "weights": "sha256:" + "1" * 64},
              "prompt": {"sha256": hashlib.sha256(b"Describe.").hexdigest(), "text": "Describe."}}
    rubric = "Score each claim."
    entry = {"method": rel.author_digest(method), "stratum": {}, "units": [[3, 1, 0]] * 5 + [[2, 2, 0]] * 5,
             "sample": {"id": "c1", "seed": None},
             "rubric": {"sha256": hashlib.sha256(rubric.encode()).hexdigest(), "text": rubric},
             "scored": "2026-12-08", "carried_from": None}
    green = SimpleNamespace(cls="green")
    met_codex = SimpleNamespace(collection_id="sha256:" + "a" * 64, license=green, step_of=None, plugin="met")

    def run(reliability):
        her_codex = SimpleNamespace(collection_id="sha256:" + "b" * 64, license=green, plugin="step",
                                    reliability=reliability,
                                    step_of={"collection_id": met_codex.collection_id, "method": method})
        cols = [SimpleNamespace(name="met", plugin="met", codex=met_codex),
                SimpleNamespace(name="met-described", plugin="step", codex=her_codex)]
        monkeypatch.setattr(collections_mod, "load_all", lambda **k: cols)
        monkeypatch.setattr(col, "name_of", lambda root, cid: "met")
        recs = {("met", "met:9"): _met(), ("met-described", "step:5"): _her(),
                ("met", "met:8"): _met(uid="met:8"),
                ("met-described", "step:7"): {"uid": "step:7", "extra": {"source": {"uid": "met:8"}}}}
        monkeypatch.setattr(pc, "_record", lambda root, name, codex, uid: recs.get((name, uid)))
        result = {"hits": [{"chunk_id": "met:8:0:1", "uid": "met:8", "source_collection": "met", "text": "a"},
                           {"chunk_id": "step:5:0:1", "uid": "step:5", "source_collection": "met-described",
                            "text": "b"},
                           {"chunk_id": "step:7:0:1", "uid": "step:7", "source_collection": "met-described",
                            "text": "c"}]}
        pc.attach(result, root=tmp_path, visible={"met", "met-described"})
        return result
    got = run((entry,))
    assert [h["uid"] for h in got["hits"]] == ["met:8", "step:5"], "the order is the order without it"
    assert got["hits"][1]["described"]["accuracy"]["text"] == "accuracy 62.5 % (55.0–70.0 %, 10 units)"
    merged = got["hits"][0]["merged"][0]["described"]
    assert merged["accuracy"]["r"] == 0.625
    html = web.TEMPLATES.env.get_template("_ask_results.html").render(
        result={"hits": got["hits"], "catalog": [], "facts": [], "timings": {}})
    # each described text carries it: the folded hit, its merged row, the other hit
    assert html.count("accuracy 62.5 % (55.0–70.0 %, 10 units)") == 3 and "it orders nothing" in html
    none = run(())
    assert none["hits"][1]["described"]["accuracy"] == {"measured": False, "text": "accuracy not measured"}
    html = web.TEMPLATES.env.get_template("_ask_results.html").render(
        result={"hits": none["hits"], "catalog": [], "facts": [], "timings": {}})
    assert "accuracy not measured" in html
