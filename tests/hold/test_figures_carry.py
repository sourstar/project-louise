"""A part's figures container CARRIED when its plates are unchanged (RULE 1).

The Met's weekly snapshot rewrote its twelve containers (~280 GB) and kept
~0.86 TB of plates on the fast cache to change a few hundred records. A
container's bytes are a pure function of its plate set and of the writer
(app/hold/figures.py, "CARRIED WHERE ITS BYTES WOULD NOT CHANGE"); the
first half of this file proves that on the writer itself, the second holds
the records build to it: an unchanged part writes nothing and its snapshot
entry is the previous one, a part whose plates moved is written again (from
the SHARD's frames where they are this writer's), a stopped build resumes
right, the parse keeps no plate it would throw away, and a collection with
no containers yet builds exactly as before.
"""
from __future__ import annotations

import hashlib
import json
import random
import threading
from pathlib import Path

import pytest

from app.hold import check as chk
from app.hold import collection as col
from app.hold import figures as fig
from app.hold import records as rec
from app.hold import shard as shard_mod
from app.hold import snapshot as snap
from tests.hold.conftest import KEY, NOW, PLATFORM, fake_query_embed
from tests.hold.test_vectors_export import fake_embed, recipe
from tests.test_plugins_gutenberg_epub import build as build_epub
from tests.test_plugins_gutenberg_epub import page

SEED = b"\x07" * 32


def _text_plate(seed: int, words: int = 6000) -> bytes:
    """JPEG-shaped bytes that COMPRESS, and differently at each zstd level —
    a writer change shows in their frames (a run of one byte would not:
    every level writes it the same)."""
    r = random.Random(seed)
    vocab = [hashlib.sha256(bytes([seed % 256, i])).hexdigest()[:r.randint(2, 9)] for i in range(200)]
    return bytes([0xFF, 0xD8, 0xFF, 0xE0]) + " ".join(r.choice(vocab) for _ in range(words)).encode()


PLATES = {f"plate{i}.jpg": _text_plate(i) for i in range(1, 6)}


# ---- the precondition: a container is a function of its plates and its writer ----

def _plates(*seeds: int) -> dict[str, bytes]:
    out = {}
    for s in seeds:
        data = _text_plate(s, 800) if s % 2 else hashlib.sha256(bytes([s])).digest() * 300
        out[hashlib.sha256(data).hexdigest()] = data
    return out


def test_a_containers_bytes_are_its_plate_set_in_any_order_through_either_writer(tmp_path):
    plates = _plates(1, 2, 3, 4, 5, 6)
    keys = list(plates)
    one = fig.write_container(tmp_path / "a" / "00001.fig.zst", plates)
    other = fig.write_container(tmp_path / "b" / "00009.fig.zst",
                                {("sha256:" + h): plates[h] for h in reversed(keys)})
    spool = fig.FrameSpool(tmp_path / "spool")
    for h in keys[3:] + keys[:3] + keys[:2]:          # another arrival order, two plates twice
        spool.add(h, plates[h])
    spooled = spool.write(tmp_path / "c" / "00002.fig.zst")
    # half the plates taken verbatim as frames from the first container
    taken = fig.FrameSpool(tmp_path / "spool2")
    index = fig.read_index(one.path)
    for h, length, frame in fig.reproduced(one.path, sorted(index.items())[:3], threads=3):
        taken.add_frame(h, length, frame)
    for h in keys:
        taken.add(h, plates[h])
    mixed = taken.write(tmp_path / "d" / "00003.fig.zst")
    first = one.path.read_bytes()
    for info in (other, spooled, mixed):
        assert info.path.read_bytes() == first, "no order, path or name in the bytes"
        assert info.sha256 == one.sha256
    assert fig.differs(one.path, keys) is None
    assert fig.differs(one.path, ["sha256:" + h for h in keys], threads=4, budget=1) is None


def test_another_plate_set_is_another_container(tmp_path):
    plates = _plates(1, 2, 3, 4)
    path = fig.write_container(tmp_path / "00001.fig.zst", plates).path
    keys = list(plates)
    assert "1 new, 0 gone" in fig.differs(path, keys + [hashlib.sha256(b"x").hexdigest()])
    assert "0 new, 1 gone" in fig.differs(path, keys[1:])
    assert "1 new, 1 gone" in fig.differs(path, keys[1:] + [hashlib.sha256(b"x").hexdigest()])


def test_another_writers_frames_are_found_on_the_bytes(tmp_path, monkeypatch):
    """The writer is part of the equality: the same plates compressed by
    another zstd (here another level) are another container, and the check
    finds it on the frames themselves, with no label to trust."""
    plates = _plates(1, 3, 5)
    monkeypatch.setattr(fig, "ZSTD_LEVEL", 3)
    path = fig.write_container(tmp_path / "00001.fig.zst", plates).path
    assert fig.differs(path, plates) is None, "its own writer reproduces it"
    monkeypatch.setattr(fig, "ZSTD_LEVEL", 1)
    assert "not the frame this writer makes" in fig.differs(path, plates)
    got = list(fig.reproduced(path, sorted(fig.read_index(path).items())))
    assert [f for _h, _n, f in got] == [None, None, None]


def test_a_damaged_or_foreign_container_is_never_carried(tmp_path):
    plates = _plates(1, 2, 3)
    path = fig.write_container(tmp_path / "00001.fig.zst", plates).path
    good = path.read_bytes()
    index = fig.read_index(path)
    e = index[sorted(index)[1]]
    damaged = bytearray(good)
    damaged[e.offset + e.frame_bytes // 2] ^= 0x40
    path.write_bytes(bytes(damaged))
    assert fig.differs(path, plates) is not None
    path.write_bytes(b"\0" * 7 + good)                 # bytes before the first frame
    assert fig.differs(path, plates) is not None
    path.write_bytes(good + b"\0")                     # after the index
    assert fig.differs(path, plates) is not None
    path.write_bytes(good[: len(good) // 2])
    assert "does not read as a container" in fig.differs(path, plates)
    path.write_bytes(good)
    assert fig.differs(path, plates) is None


# ---- the records build --------------------------------------------------------

def _book(root: Path, book_id: int, plate_names, lang: str = "en") -> None:
    d = root / str(book_id)
    d.mkdir(parents=True, exist_ok=True)
    for old in d.glob("*.epub"):
        old.unlink()
    body = "<p>Before the plates.</p>" + "".join(
        f'<p><img src="{n}" alt="Plate {i}"/></p>' for i, n in enumerate(plate_names, 1)) + "<p>After them.</p>"
    build_epub(d / f"pg{book_id}-images.epub", [("c1.xhtml", page(body))],
               images=[(n, PLATES[n]) for n in dict.fromkeys(plate_names)])
    (d / f"pg{book_id}.rdf").write_text(
        '<?xml version="1.0"?><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
        'xmlns:dcterms="http://purl.org/dc/terms/">'
        f'<pgterms:ebook rdf:about="ebooks/{book_id}" xmlns:pgterms="http://www.gutenberg.org/2009/pgterms/">'
        # every real pg<N>.rdf states its release date (a gutenberg period
        # snapshot is cut on it, 06 §6.2 record-date)
        '<dcterms:issued rdf:datatype="http://www.w3.org/2001/XMLSchema#date">2003-11-01</dcterms:issued>'
        f'<dcterms:title>Book {book_id}</dcterms:title>'
        f'<dcterms:language><rdf:Description><rdf:value>{lang}</rdf:value></rdf:Description></dcterms:language>'
        '</pgterms:ebook></rdf:RDF>', encoding="utf-8")


def _recipe_2() -> dict:
    r = json.loads(json.dumps(recipe()))
    r["record_line"] = 2
    r["cleaning_version"] = 2
    v = r.setdefault("validation", {})
    v["checks"] = sorted(set(v.get("checks") or []) | {"roots", "records", "figures"})
    v.setdefault("sample", {})["figures"] = {"shards": "1"}
    v["sample"].setdefault("records", {"shards": "1"})
    return r


@pytest.fixture
def corpus(tmp_path) -> Path:
    root = tmp_path / "plates-corpus"
    _book(root, 20001, ["plate1.jpg", "plate2.jpg"])
    # another language, another slice: a stop between the two is seen (a
    # slice's first page), where two parts of one page close unseen
    _book(root, 20002, ["plate3.jpg", "plate3.jpg", "plate4.jpg"], lang="fr")
    return root


@pytest.fixture
def made(isolated_config, tmp_path, monkeypatch) -> Path:
    monkeypatch.delenv("EMBED_URL", raising=False)
    root = tmp_path / "collections"
    col.create_from_recipe(root, "gutenberg", _recipe_2(), platform_image=PLATFORM, embed=fake_embed,
                           embed_query=fake_query_embed, name="plates", key=KEY, now=NOW)
    return root


def _build(root: Path, corpus: Path, said: list | None = None, **kw):
    out = rec.build(root, "plates", corpus_dir=corpus, records_per_shard=1,
                    log=(said.append if said is not None else (lambda *_: None)), **kw)
    rec.write_validation(root, "plates")
    return out


def _freeze(root: Path, snapshot_id: str):
    return snap.create(root, "plates", snapshot_id=snapshot_id, log=lambda *_: None)


def _rescan(root: Path, corpus: Path) -> None:
    from app.store import db
    from app.engines import discovery
    src = rec.local_collection(root, "plates", col.read(root, "plates"), corpus_dir=corpus)
    con = db.connect(src)
    try:
        discovery.sync_collection(con, src)
    finally:
        con.close()


def _entries(s) -> list[tuple]:
    return [(f.slice, f.n, f.root, f.bytes, f.figures) for f in s.figures]


def _containers(root: Path) -> dict[str, tuple[bytes, int]]:
    d = root / "plates" / "shard" / fig.FIGURES_DIR
    return {p.relative_to(d).as_posix(): (p.read_bytes(), p.stat().st_ino) for p in sorted(d.rglob("*" + fig.SUFFIX))}


def _counting(monkeypatch):
    """Every container written, and every part handed to the writer."""
    from app.pack import build as pack_build
    calls = {"write_frames": 0, "write_figures": 0}
    real_frames, real_write = fig.write_frames, pack_build._write_figures

    def frames(*a, **k):
        calls["write_frames"] += 1
        return real_frames(*a, **k)

    def write(*a, **k):
        calls["write_figures"] += 1
        return real_write(*a, **k)
    monkeypatch.setattr(fig, "write_frames", frames)
    monkeypatch.setattr(pack_build, "_write_figures", write)
    return calls


def test_an_unchanged_rebuild_writes_no_container_and_its_snapshot_lists_the_same(made, corpus, monkeypatch):
    root = made
    _build(root, corpus)
    first = _freeze(root, "2026-09")
    assert len(first.figures) == 2
    held = _containers(root)
    calls = _counting(monkeypatch)
    said: list[str] = []
    again = _build(root, corpus, said)
    assert not again.interrupted and again.records == 2
    assert calls == {"write_frames": 0, "write_figures": 0}, "no container written, none read"
    assert sum("container carried" in m for m in said) == 2, said
    assert _containers(root) == held, "the SHARD's files, untouched (bytes and inode)"
    staged = root / "plates" / "state" / "build" / fig.FIGURES_DIR
    assert not (staged.is_dir() and list(staged.rglob("*" + fig.SUFFIX))), "nothing staged to promote"
    second = _freeze(root, "2026-10")
    assert _entries(second) == _entries(first), "the figures entries (root, size, count) are the previous ones"
    out = chk.check_figures(chk.Ctx(root=root, name="plates", codex=col.read(root, "plates"),
                                    snapshot=second, seed=SEED))
    assert out.result == chk.PASS, out.why


def test_a_part_whose_plates_moved_by_one_is_written_again_from_the_shards_frames(made, corpus, monkeypatch):
    from app.engines import plugin_io
    root = made
    _build(root, corpus)
    first = _freeze(root, "2026-09")
    before = _containers(root)
    _book(corpus, 20001, ["plate1.jpg", "plate2.jpg", "plate5.jpg"])      # one plate more
    _rescan(root, corpus)
    calls = _counting(monkeypatch)
    read: list[str] = []
    real = plugin_io.figure_items

    def items(plugin, row, hrefs):
        read.extend(hrefs.values())
        return real(plugin, row, hrefs)
    monkeypatch.setattr(plugin_io, "figure_items", items)
    said: list[str] = []
    _build(root, corpus, said)
    assert calls["write_frames"] == 1, "the changed part alone is written"
    assert [Path(h).name for h in read] == ["plate5.jpg"], \
        "its two held plates come from the SHARD's container, the new one from the origin"
    assert any("2 taken from the SHARD's container, 1 read" in m for m in said), said
    second = _freeze(root, "2026-10")
    changed = [(a, b) for a, b in zip(_entries(first), _entries(second)) if a != b]
    assert len(changed) == 1 and changed[0][1][4] == 3, "one entry moved: its part now holds three plates"
    after = _containers(root)
    moved = [k for k in after if after[k][0] != before[k][0]]
    assert len(moved) == 1
    # the container written is the one a build by the book writes for its three plates
    want = {hashlib.sha256(PLATES[n]).hexdigest(): PLATES[n] for n in ("plate1.jpg", "plate2.jpg", "plate5.jpg")}
    fresh = fig.write_container(root.parent / "book" / "x.fig.zst", want)
    assert after[moved[0]][0] == fresh.path.read_bytes()
    out = chk.check_figures(chk.Ctx(root=root, name="plates", codex=col.read(root, "plates"),
                                    snapshot=second, seed=SEED))
    assert out.result == chk.PASS, out.why


def test_a_container_another_writer_made_is_written_again(made, corpus, monkeypatch):
    """A deploy that moved the zstd (another pyarrow): the same plates are
    other bytes now, so nothing is carried and nothing is taken from them."""
    root = made
    monkeypatch.setattr(fig, "ZSTD_LEVEL", 3)
    _build(root, corpus)
    first = _freeze(root, "2026-09")
    monkeypatch.setattr(fig, "ZSTD_LEVEL", 1)
    calls = _counting(monkeypatch)
    said: list[str] = []
    _build(root, corpus, said)
    assert calls["write_frames"] == 2 and not any("carried" in m or "taken from" in m for m in said), said
    second = _freeze(root, "2026-10")
    assert all(a[2] != b[2] for a, b in zip(_entries(first), _entries(second)))


def test_a_stopped_rebuild_resumes_and_its_carried_parts_stay_the_shards(made, corpus, monkeypatch):
    """Invariant 2. The rebuild stops after its first part (carried); a
    container of the second part an earlier run left in staging — other
    plates — must not be promoted over the SHARD's when that part is carried
    on resume. Promotion stays one step, at the end."""
    from app.pack import build as pack_build
    root = made
    _build(root, corpus)
    first = _freeze(root, "2026-09")
    held = _containers(root)
    stop = threading.Event()
    real = pack_build.writer_submit

    def submit(pool, what, fn, *args):
        got = real(pool, what, fn, *args)
        stop.set()                            # a SIGTERM as the first part closes
        return got
    monkeypatch.setattr(pack_build, "writer_submit", submit)
    stopped = _build(root, corpus, stop=stop)
    assert stopped.interrupted and stopped.shards == 1
    monkeypatch.setattr(pack_build, "writer_submit", real)
    staging = root / "plates" / "state" / "build"
    second_part = first.figures[1]                     # the other slice's: not reached before the stop
    stale = fig.path_for(staging, second_part.slice, second_part.n)
    fig.write_container(stale, {hashlib.sha256(PLATES["plate1.jpg"]).hexdigest(): PLATES["plate1.jpg"]})
    assert _containers(root) == held, "a stopped build promotes nothing"
    said: list[str] = []
    resumed = _build(root, corpus, said)
    assert not resumed.interrupted
    assert sum("container carried" in m for m in said) == 1, said
    assert not stale.exists(), "the stale container went: the SHARD's is the part's"
    assert _containers(root) == held
    assert _entries(_freeze(root, "2026-10")) == _entries(first)


def _keeping(monkeypatch, tmp_path):
    """The Met's and the Louvre's setting on this fixture's plugin: the parse
    keeps each record's plates on the fast cache."""
    from app.store import config
    from app.pack import plate_cache
    from app.plugins.gutenberg import SOURCE
    monkeypatch.setattr(config, "CACHE_DIR", str(tmp_path / "fast"))
    monkeypatch.setattr(plate_cache, "FREE", 0.0)
    monkeypatch.setattr(type(SOURCE), "PLATE_CACHE", True, raising=False)
    kept: list[str] = []
    real = plate_cache.put

    def put(d, digest, data):
        kept.append(digest)
        return real(d, digest, data)
    monkeypatch.setattr(plate_cache, "put", put)
    return kept


def test_a_fresh_collection_keeps_its_plates_and_writes_every_container_as_before(made, corpus, monkeypatch,
                                                                               tmp_path):
    kept = _keeping(monkeypatch, tmp_path)
    calls = _counting(monkeypatch)
    said: list[str] = []
    _build(made, corpus, said)
    assert calls == {"write_frames": 2, "write_figures": 2}
    assert sorted({fig.bare(h) for h in kept}) == sorted({hashlib.sha256(PLATES[f"plate{i}.jpg"]).hexdigest() for i in range(1, 5)}), \
        "the parse kept every plate, as before"
    assert not any("carried" in m or "taken from" in m or "written again" in m for m in said), said
    assert len(_freeze(made, "2026-09").figures) == 2


def test_the_parse_keeps_no_plate_where_the_containers_are_carried(made, corpus, monkeypatch, tmp_path):
    root = made
    _build(root, corpus)
    _freeze(root, "2026-09")
    kept = _keeping(monkeypatch, tmp_path)
    said: list[str] = []
    _build(root, corpus, said)
    assert kept == [], "no plate written to the fast cache only to be thrown away"
    assert sum("container carried" in m for m in said) == 2, said


def test_a_part_rewritten_without_the_cache_reads_its_new_plates_from_the_origin(made, corpus, monkeypatch,
                                                                              tmp_path):
    root = made
    _build(root, corpus)
    first = _freeze(root, "2026-09")
    _book(corpus, 20002, ["plate3.jpg", "plate5.jpg"], lang="fr")       # plate4 gone, plate5 new
    _rescan(root, corpus)
    kept = _keeping(monkeypatch, tmp_path)
    said: list[str] = []
    _build(root, corpus, said)
    assert kept == [], said
    assert any("1 taken from the SHARD's container, 1 read" in m for m in said), said
    second = _freeze(root, "2026-10")
    assert [a == b for a, b in zip(_entries(first), _entries(second))] == [True, False]
    out = chk.check_figures(chk.Ctx(root=root, name="plates", codex=col.read(root, "plates"),
                                    snapshot=second, seed=SEED))
    assert out.result == chk.PASS, out.why


def test_the_snapshot_hashes_the_carried_file_where_the_shard_holds_it(made, corpus):
    """`snapshot create` takes a figures entry from the SHARD's file at the
    part's path (`_figures_shards`), never from the build database: the
    carried container is the file it hashes."""
    root = made
    _build(root, corpus)
    _freeze(root, "2026-09")
    _build(root, corpus)
    second = _freeze(root, "2026-10")
    for f in second.figures:
        p = root / "plates" / "shard" / shard_mod.figures_path(f.slice, f.n)
        assert (f.root, f.bytes) == shard_mod.file_root(p)


def test_a_part_whose_records_lost_every_plate_retires_its_container(made, corpus):
    """Found by the carry's review (2026-12-12, on main too): a part whose
    records name no plate any more writes no container, so the SHARD's old
    one stayed at the part's path, the next snapshot listed it, and the
    figures check failed on plates no record names. Its promotion retires it
    as a part's replaced version is retired (`shard.keep_superseded`, until
    the next snapshot is frozen): the snapshot lists no container there and
    the check passes."""
    root = made
    _build(root, corpus)
    first = _freeze(root, "2026-09")
    en = next(f for f in first.figures if f.slice == "lang=en")
    live = root / "plates" / "shard" / shard_mod.figures_path(en.slice, en.n)
    assert live.is_file()
    _book(corpus, 20001, [])                                   # its plates withdrawn
    _rescan(root, corpus)
    said: list[str] = []
    _build(root, corpus, said)
    assert not live.exists(), "the part's container left its path at promotion"
    assert any("no longer name a plate" in m for m in said), said
    second = _freeze(root, "2026-10")
    assert [(f.slice, f.n) for f in second.figures] == [(f.slice, f.n) for f in first.figures if f.slice == "lang=fr"]
    out = chk.check_figures(chk.Ctx(root=root, name="plates", codex=col.read(root, "plates"),
                                    snapshot=second, seed=SEED))
    assert out.result == chk.PASS, out.why
    # the plates come back: the part has a container again, written afresh
    _book(corpus, 20001, ["plate1.jpg", "plate2.jpg"])
    _rescan(root, corpus)
    _build(root, corpus)
    third = _freeze(root, "2026-11")
    assert _entries(third) == _entries(first)
