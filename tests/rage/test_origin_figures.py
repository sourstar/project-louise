"""`figures_of` and the store of origin-only pictures (04 §4.4;
docs/notes/origin-only-content.md §3): what a node fetched from the origin
for itself, read by every figure reader through one resolution."""
import hashlib
from types import SimpleNamespace

import pytest

from app.hold import codex as cx, figures as fig
from app.rage import origin_figures as of
from tests.hold.test_origin_only import _v15

JPEG = b"\xff\xd8\xff" + b"louvre" * 100
THUMB = b"\xff\xd8\xff" + b"small" * 10


class Plugin:
    """A plugin's reading of the origin's own image list in `extra`."""
    def origin_figures(self, record):
        out = []
        for i, im in enumerate(record["extra"]["image"]):
            out.append(of.OriginFigure(seq=i, url=im["url"], credit=im["copyright"],
                                       admitted=im["copyright"].startswith("© Musée du Louvre")))
        return out


RECORD = {"uid": "louvre:cl010000780", "figures": [], "extra": {"image": [
    {"url": "https://collections.louvre.fr/media/a.JPG", "copyright": "© Musée du Louvre / X"},
    {"url": "https://collections.louvre.fr/media/b.JPG", "copyright": "© ADAGP, Paris"},
    {"url": "https://collections.louvre.fr/media/c.JPG", "copyright": "© Musée du Louvre / Y"},
]}}


@pytest.fixture
def louvre(tmp_path):
    return tmp_path / "collections", SimpleNamespace(name="louvre", codex=cx.from_dict(_v15()))


def test_a_picture_is_stored_by_its_hash_and_its_row_names_it(louvre):
    root, c = louvre
    row = of.record(root, "louvre", "https://x/a.JPG", JPEG, "image/jpeg", lastmod="2025-08-25", now=1)
    assert row.sha256 == hashlib.sha256(JPEG).hexdigest() and row.bytes == len(JPEG)
    assert of.path_of(root, "louvre", row.sha256).read_bytes() == JPEG
    assert of.read(root, "louvre", row.sha256) == JPEG
    assert of.held(root, "louvre")["https://x/a.JPG"] == row
    assert of.store_dir(root, "louvre") == root / "louvre" / "state" / "origin" / "figures"


def test_a_picture_fetched_again_replaces_its_row(louvre):
    root, _ = louvre
    of.record(root, "louvre", "https://x/a.JPG", JPEG, "image/jpeg", now=1)
    of.record(root, "louvre", "https://x/a.JPG", THUMB, "image/jpeg", now=2)
    rows = of.held(root, "louvre")
    assert len(rows) == 1 and rows["https://x/a.JPG"].sha256 == hashlib.sha256(THUMB).hexdigest()


def test_bytes_that_are_not_their_hash_are_caught_by_content(louvre):
    root, _ = louvre
    row = of.record(root, "louvre", "https://x/a.JPG", JPEG, "image/jpeg")
    p = of.path_of(root, "louvre", row.sha256)
    p.write_bytes(JPEG[:-1] + b"!")          # same size: size and mtime would not see it
    with pytest.raises(of.OriginFigureError):
        of.read(root, "louvre", row.sha256)
    n, failed = of.verify(root, "louvre")
    assert n == 1 and len(failed) == 1


def test_figures_of_joins_the_origins_list_to_the_ledger(louvre):
    root, c = louvre
    of.record(root, "louvre", RECORD["extra"]["image"][0]["url"], JPEG, "image/jpeg")
    got = of.figures_of(c, RECORD, root=root, plugin=Plugin())
    assert [f.state for f in got] == ["held", "not-admitted", "not-fetched"]
    assert got[0].sha256 == hashlib.sha256(JPEG).hexdigest() and got[0].media_type == "image/jpeg"
    assert got[1].sha256 is None and got[1].credit == "© ADAGP, Paris", "never fetched, still named"
    assert all(f.origin_only and f.url for f in got)


def test_figures_of_a_carried_collection_is_its_record_and_container():
    c = SimpleNamespace(name="met", codex=SimpleNamespace(license=cx.License("green", None)))
    h = "ab" * 32
    rec = {"figures": [{"hash": f"sha256:{h}", "media_type": "image/jpeg", "bytes": 3, "seq": 0},
                       {"hash": "sha256:" + "cd" * 32, "seq": 1, "carried": False}]}
    got = of.figures_of(c, rec, container_held={h})
    assert [f.state for f in got] == ["held", "not-carried"] and not got[0].origin_only


def test_the_figure_readers_read_and_stream_a_held_picture_checked(louvre):
    root, _ = louvre
    row = of.record(root, "louvre", "https://x/a.JPG", JPEG, "image/jpeg")
    p = of.path_of(root, "louvre", row.sha256)
    assert fig.is_origin_file(p, row.sha256)
    assert fig.read_figure(p, row.sha256) == JPEG
    assert b"".join(fig.stream_figure(p, row.sha256, chunk=64)) == JPEG
    p.write_bytes(JPEG[:-1] + b"!")
    with pytest.raises(fig.FigureError):
        list(fig.stream_figure(p, row.sha256, chunk=64))


def test_display_and_the_bytes_route_go_through_figures_of(louvre, monkeypatch):
    from app import collections as collections_mod, licensing
    from app.ask import figures as ask_fig
    from app.share import seeder
    root, c = louvre
    row = of.record(root, "louvre", RECORD["extra"]["image"][0]["url"], JPEG, "image/jpeg")
    monkeypatch.setitem(collections_mod.PLUGIN_REGISTRY, c.codex.plugin, Plugin())
    monkeypatch.setattr(collections_mod, "resolve_seen", lambda r, n: ("louvre", c.codex))
    monkeypatch.setattr(collections_mod, "by_name", lambda n: c)
    monkeypatch.setattr(licensing, "state_for", lambda col: "acknowledged")
    monkeypatch.setattr(seeder, "cached_snapshot", lambda t: object())
    monkeypatch.setattr(ask_fig, "record_of", lambda *a, **k: (RECORD, None))
    monkeypatch.setattr(collections_mod, "louise_root", lambda: root.parent)   # root = <louise>/collections
    path, want, entry, _ = ask_fig.figure_place("louvre", RECORD["uid"], row.sha256, root=root)
    assert ask_fig.placed_bytes(path, want) == JPEG and ask_fig.held_size(path, want) == len(JPEG)
    assert entry["media_type"] == "image/jpeg"
    with pytest.raises(ask_fig.FigureNotServed) as e:
        ask_fig.figure_place("louvre", RECORD["uid"], "ef" * 32, root=root)
    assert e.value.status == 404
    hits = [{"uid": RECORD["uid"], "chunk_id": f"{RECORD['uid']}:0:x", "figures": []}]
    ask_fig.place(SimpleNamespace(name="louvre", codex=c.codex), c.codex, root, object(), hits)
    assert [f["state"] for f in hits[0]["figures"]] == ["held", "not-admitted", "not-fetched"]
    assert hits[0]["figures"][0]["hash"] == f"sha256:{row.sha256}" and hits[0]["record_plates"] == 3
