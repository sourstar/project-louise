"""THE ARCHIVE TAB (operator, 2026-12-07, verbatim: "Make an archive tab with
the offline collections, shelved and archived. The online collections shall
have an "shelf" button moving the collection in shelved state. The collection
is not visible anymore in library but in archive. There the collection has
"unshelf" and "box" buttons in shelved state, and unbox only in boxed state.
Both unshelf and unbox bring the collection back to the online state and the
library tab. Any change of state must be confirmed."; app/hold/archive.py)."""
import pytest

from app.hold import archive, collection_lock, shelf
from app.engines import collections as collections_mod
from app.store import vector_place as vp
from tests.test_collection_lock import client  # noqa: F401 — the fixture


def _plan(c, to):
    return c.get(f"/admin/library/gutenberg/state/plan?to={to}")


def _to(c, to):
    return c.post("/admin/library/gutenberg/state", json={"to": to})


def _archive_card(page: str) -> str:
    assert 'data-kind="archived"' in page
    return page.split('data-collection="gutenberg" data-kind="archived"', 1)[1].split("</div>\n</div>", 1)[0]


def test_an_online_card_has_its_shelf_button_and_the_archive_is_empty(client):  # noqa: F811
    page = client.get("/admin/library").text
    assert "changeState('gutenberg', 'shelved')" in page and "function changeState(" in page
    assert 'href="/admin/archive"' in page, "the tab is in the menu"
    page = client.get("/admin/archive").text
    assert "No collection is offline" in page and 'data-kind="archived"' not in page


def test_the_confirmation_says_what_shelving_does_and_writes_nothing(client):  # noqa: F811
    r = _plan(client, "shelved")
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["act"] == "shelf" and p["go"] == "Shelf" and p["refusal"] is None
    assert p["title"].startswith("Shelf ") and p["title"].endswith("?")
    said = " ".join(p["lines"])
    assert "offline" in said and "nobody searches it" in said and "still seeds" in said
    assert "no archive root" in said, "this node names none: its folder stays where it is"
    assert collections_mod.state_in_file("gutenberg") is None, "a plan writes nothing"
    assert [c.name for c in collections_mod.load_all()] == ["gutenberg"]


def test_shelf_then_box_then_unbox(client):  # noqa: F811
    r = _to(client, "shelved")
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "shelved" and "shelved" in r.json()["says"]
    assert collections_mod.state_in_file("gutenberg") == "shelved"
    # gone from the Library — not even among its locked cards — and on the Archive
    page = client.get("/admin/library").text
    assert "changeState('gutenberg', 'shelved')" not in page and 'data-kind="locked"' not in page
    card = _archive_card(client.get("/admin/archive").text)
    assert 'data-state="shelved"' in client.get("/admin/archive").text
    assert 'data-act="unshelf"' in card and 'data-act="box"' in card and 'data-act="unbox"' not in card
    assert "changeState('gutenberg', 'online')" in card and "changeState('gutenberg', 'boxed')" in card
    # boxed: unbox only
    p = _plan(client, "boxed").json()
    assert p["act"] == "box" and p["go"] == "Box" and p["refusal"] is None
    assert _to(client, "boxed").status_code == 200
    card = _archive_card(client.get("/admin/archive").text)
    assert 'data-act="unbox"' in card and 'data-act="unshelf"' not in card and 'data-act="box"' not in card
    # unbox: back online and in the Library
    p = _plan(client, "online").json()
    assert p["act"] == "unbox" and p["to"] == "ready" and "back in the Library" in " ".join(p["lines"])
    r = _to(client, "online")
    assert r.status_code == 200 and r.json()["state"] == "ready"
    assert [c.name for c in collections_mod.load_all()] == ["gutenberg"]
    assert "changeState('gutenberg', 'shelved')" in client.get("/admin/library").text
    assert "No collection is offline" in client.get("/admin/archive").text


def test_unshelf_brings_it_back(client):  # noqa: F811
    assert _to(client, "shelved").status_code == 200
    assert _plan(client, "online").json()["act"] == "unshelf"
    r = _to(client, "online")
    assert r.status_code == 200 and r.json()["act"] == "unshelf"
    assert [c.name for c in collections_mod.load_all()] == ["gutenberg"]


@pytest.mark.parametrize("frm, to", [(None, "boxed"), (None, "online"), ("shelved", "shelved"),
                                     ("boxed", "shelved"), ("boxed", "boxed")])
def test_an_act_not_offered_is_refused(client, frm, to):  # noqa: F811
    if frm is not None:
        collection_lock.set_state("gutenberg", frm)
    before = collections_mod.state_in_file("gutenberg")
    assert _plan(client, to).status_code == 400
    r = _to(client, to)
    assert r.status_code == 400 and "gutenberg is" in r.json()["detail"]
    assert collections_mod.state_in_file("gutenberg") == before


def test_a_refused_change_is_shown_in_the_confirmation_and_never_written(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(collection_lock, "why_not_lock", lambda *a, **k: "a sister reads its text index")
    p = _plan(client, "shelved").json()
    assert p["refusal"] and "a sister reads its text index" in p["refusal"]
    r = _to(client, "shelved")
    assert r.status_code == 400 and "a sister reads its text index" in r.json()["detail"]
    assert collections_mod.state_in_file("gutenberg") is None


def test_the_online_state_is_where_its_table_is(tmp_path, monkeypatch):
    """A shelf and an unshelf with nothing moved between leave it as it was."""
    root = tmp_path / "collections"
    (root / "c" / vp.TABLE_DIR).mkdir(parents=True)
    assert archive.online_state(root, "c") == "ready", "no Lance root: ready and lazy are one place"
    monkeypatch.setattr(vp, "hot_applies", lambda r: True)
    assert archive.online_state(root, "c") == "lazy", "its table beside it"
    monkeypatch.setattr(vp, "tier", lambda p: vp.HOT)
    assert archive.online_state(root, "c") == "ready"
    monkeypatch.setattr(shelf, "where", lambda r, n: shelf.ARCHIVE)
    monkeypatch.setattr(vp, "tier", lambda p: vp.LAZY)
    assert archive.online_state(root, "c") == "ready", "a folder on the archive comes back ready"


def test_with_an_archive_root_the_bytes_owed_are_said(client, tmp_path, monkeypatch):  # noqa: F811
    """The move and a box's deletions are the worker's, in the background
    (operator, 2026-12-07, "C"): said in the confirmation, with their sizes,
    and on the card until the worker has done them."""
    from app.store import config
    arch = tmp_path / "tank1"
    arch.mkdir()
    monkeypatch.setattr(config, "ARCHIVE_ROOT", arch)
    base = archive.held_root() / "gutenberg"
    (base / "index").mkdir(parents=True, exist_ok=True)
    (base / "index" / "it.sqlite").write_bytes(b"x" * 3000)
    said = " ".join(_plan(client, "shelved").json()["lines"])
    assert f"moves to the archive root ({arch / 'gutenberg'})" in said
    assert "the worker moves it in the background" in said and "--apply" not in said
    r = _to(client, "shelved")
    assert r.status_code == 200 and "the worker moves its bytes in the background" in r.json()["says"]
    card = _archive_card(client.get("/admin/archive").text)
    assert "on the data pool" in card and "The worker owes it, in the background: its folder to move" in card
    assert "node stopped" not in card
    said = " ".join(_plan(client, "boxed").json()["lines"])
    assert "Its indexes are DELETED, 2.9 KiB" in said and "records, its vectors and its corpus are kept" in said
    assert "The worker deletes them in the background, before its folder moves" in said
    assert (base / "index" / "it.sqlite").is_file(), "the confirmation deletes nothing"
    assert _to(client, "boxed").status_code == 200
    card = _archive_card(client.get("/admin/archive").text)
    assert "its indexes to delete, 2.9 KiB; its folder to move" in card, "pruned first, then moved"
    # never deleted by the button: the worker does it
    assert (base / "index" / "it.sqlite").is_file()
    said = " ".join(_plan(client, "online").json()["lines"])
    assert "not deleted yet" in said and "nothing is rebuilt" in said


def test_a_collection_coming_back_is_on_the_archive_tab_not_the_library(client, monkeypatch):  # noqa: F811
    """Unshelved while its folder is on the archive root: KEPT — not
    searched, not run — until the worker's mover has brought it back; its
    card on the Archive tab says so, and the Library does not show it."""
    from app.hold import shelf_mover
    assert _to(client, "shelved").status_code == 200
    back = {"on": True}
    monkeypatch.setattr(shelf_mover, "coming_back", lambda root, name: back["on"] and name == "gutenberg")
    r = _to(client, "online")
    assert r.status_code == 200 and "once the worker has moved its folder back" in r.json()["says"]
    assert collections_mod.state_in_file("gutenberg") == "ready"
    assert collections_mod.load_all() == [], "kept while it comes back"
    assert "coming back online" in collections_mod.locked_says("gutenberg")
    page = client.get("/admin/library").text
    assert "changeState('gutenberg', 'shelved')" not in page and 'data-kind="locked"' not in page
    card = _archive_card(client.get("/admin/archive").text)
    assert "coming back" in card and "its folder to bring back to the data pool" in card
    assert "It is back in the Library once that is done" in card
    back["on"] = False
    assert [c.name for c in collections_mod.load_all()] == ["gutenberg"], "served once it is back"
    assert "No collection is offline" in client.get("/admin/archive").text


def test_indexes_counts_what_a_box_deletes_and_no_link_target(tmp_path):
    root = tmp_path / "collections"
    idx = root / "c" / "index"
    idx.mkdir(parents=True)
    (idx / "a.sqlite").write_bytes(b"x" * 10)
    other = tmp_path / "sister-index"
    other.mkdir()
    (other / "big").write_bytes(b"y" * 1000)
    (idx / "shared").symlink_to(other, target_is_directory=True)
    assert archive.indexes(root, "c") == {"text": 10, "lance": 0}


def test_an_offline_card_switches_its_seeding(client):  # noqa: F811
    """The operator, 2026-12-17: "Boxed collections can be seeded or not, it
    shall be selectable in the archive tab" (boxed EUR-Lex5 seeded 52,258
    torrents on the Network card while no card said so)."""
    from app.engines import collection_file
    collection_file.set_values("gutenberg", {"share": "true"})
    assert _to(client, "shelved").status_code == 200
    assert _to(client, "boxed").status_code == 200
    card = _archive_card(client.get("/admin/archive").text)
    assert "data-share" in card and "setShare('gutenberg', this.checked)" in card and "checked" in card
    r = client.post("/admin/library/gutenberg/share", json={"share": False})
    assert r.status_code == 200, r.text
    c = collections_mod.locked_by_name("gutenberg")
    assert c.share is False and c.state == "boxed", "seeding off, and still boxed"
    assert "it serves nothing" in _archive_card(client.get("/admin/archive").text)
    assert client.post("/admin/library/gutenberg/share", json={"share": True}).status_code == 200
    assert collections_mod.locked_by_name("gutenberg").share is True
    # anything else is still refused while offline
    import pytest as _pytest
    with _pytest.raises(collection_file.SetRefused):
        collection_file.set_values("gutenberg", {"embed": "all"})
