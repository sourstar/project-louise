"""WHAT A COLLECTION READS ELSEWHERE SURVIVES EVERY REMAKE (operator,
2026-12-19: "ensure that the new design covers it"; docs/notes/architecture-layout.md,
stage 4).

gutenberg-nemo, 2026-12-17: remade through `gutenberg-nemo.next` (case F),
it READ gutenberg's text index (`state/text-index.json`). The carry took its
own `index/` — a catalogue, no language group — and not the note of where it
read; the proof compared the two folders, byte for byte equal; the swapped
collection searched nothing by text for two days under 79,866 marks that
said "indexed".

The rule is on the RESULT, never on a list of verbs (app/hold/change.py,
"a mark is a claim about a place"): after a verb that remakes, swaps,
renames or re-creates a collection, what its marks say is where it reads it
(`change.broken` is empty), and whoever read something of it still does.
The files that make a collection read elsewhere are the rows of
app/collection_files.toml that say `elsewhere = "another"`; each is in
`MATRIX` below with the tests that remake a collection holding it, and a row
added without them fails `test_every_row_that_reads_another_collection_is_remade_here`.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys

import pytest

from app.store import collection_files as cf
from app.surfaces import louise
from app.hold import text_index
from app.hold import held_file
from app.hold import chunk_text
from app.engines import embeddings
from app.store import db
from app.hold import carry as carry_mod, change, collection as col, forget as forget_mod, \
    records as rec, recreate, rename as rename_mod, snapshot as sn
from app.hold.codex import CodexError
from tests.hold.conftest import KEY, NOW, PLATFORM, fake_embed, fake_query_embed
from tests.hold.test_collection_recreate import (  # noqa: F401 — `held` and `steps` are fixtures
    OLD_SPACE, SWAP_WAITS, URL, _new, _new_recipe, held, steps)
from tests.hold.test_template import recipe

quiet = lambda *_a, **_k: None                       # noqa: E731

#: every row that says `elsewhere = "another"`, with the tests below that
#: remake a collection holding it
MATRIX = {
    "state/text-index.json": (
        "test_a_re_creation_of_a_reader_reads_the_index_it_read_through_the_swap",
        "test_a_re_creation_that_cannot_tell_the_identities_holds_the_groups_itself_proven_as_read",
        "test_a_re_creation_of_the_writer_leaves_its_reader_whole",
        "test_a_renamed_reader_reads_the_index_it_read",
        "test_a_writer_read_by_a_sister_is_not_renamed_from_under_her",
        "test_a_forgotten_writer_hands_its_index_to_its_reader",
        "test_a_forgotten_reader_leaves_the_writer_whole",
    ),
    "origin/": (
        "test_a_renamed_heir_still_reads_the_origin_it_read",
        "test_a_forgotten_owner_hands_its_origin_to_its_heir",
    ),
    "state/chunk-text.json": (
        "test_a_re_creation_of_a_chunk_text_reader_reads_where_she_read_through_the_swap",
        "test_a_re_creation_of_her_chunk_text_writer_waits_for_her_texts_and_leaves_her_whole",
        "test_a_renamed_chunk_text_reader_reads_where_she_read",
        "test_a_chunk_text_writer_is_not_renamed_from_under_her_reader",
        "test_a_forgotten_chunk_text_writer_is_refused_until_her_reader_holds_her_texts",
        "test_a_forgotten_chunk_text_reader_leaves_the_writer_whole",
    ),
}


def test_every_row_that_reads_another_collection_is_remade_here():
    rows = {r.path for r in cf.rows() if r.elsewhere == "another"}
    assert rows == set(MATRIX), (
        "a file that makes a collection read ANOTHER collection's data is dropped by the first remake "
        "that does not know it: add the row to MATRIX with the tests that remake a collection holding it")
    here = sys.modules[__name__]
    assert all(callable(getattr(here, t, None)) for ts in MATRIX.values() for t in ts)


def test_the_rows_say_where_else_in_two_words_and_why():
    for r in cf.rows():
        assert r.elsewhere in (None, *cf.ELSEWHERE), f"{r.path}: elsewhere = {r.elsewhere!r}"
        assert not r.elsewhere or r.elsewhere_why, f"{r.path}: `elsewhere` without `elsewhere_why`"


# ---- a reader and its writer ----------------------------------------------------------------

def _manifest(root, name):
    return root / name / "state" / "manifest.sqlite"


def _marks(root, name) -> int:
    con = sqlite3.connect(_manifest(root, name))
    try:
        return con.execute("SELECT count(*) FROM documents WHERE fts_done=1").fetchone()[0]
    finally:
        con.close()


def _group(index_dir, group: str, payload: bytes = b"the words") -> None:
    g = index_dir / group
    g.mkdir(parents=True, exist_ok=True)
    (g / "meta.json").write_text("{}", encoding="utf-8")
    (g / "seg.store").write_bytes(payload)


#: the index identity the two sisters share. A test's held files lie beside
#: its root and not in the node's CONFIG_DIR, where `carry._identities` reads
#: them, so the answer is stood in for (as tests/hold/test_carry.py does)
IDENT = "id1"


def _whole(root, *names) -> None:
    """THE POST-CONDITION, the same after every verb: nothing a mark says is
    missing where the collection reads it, and a collection with marks reads
    language groups."""
    text_index.invalidate()
    chunk_text.invalidate()
    for name in names:
        assert change.broken(root, name, every_group=True) == {}, name
        if _marks(root, name):
            assert text_index.group_dirs(text_index.base(root / name / "index")), \
                f"{name}: marked indexed, and no language group where it reads"


@pytest.fixture
def reader(held, tmp_path, corpus_dir, monkeypatch):
    """`old` READS `w`'s text index, as gutenberg-nemo read gutenberg's: `w`
    a sister on the same records and layers (another tolerance: another id,
    the same index identity) holding the language groups, `old`'s own
    `index/` a catalogue; every document of both marked indexed. Formed by
    the real share (`text_index.share`)."""
    root, old, chunks = held
    monkeypatch.setattr(carry_mod, "_identities", lambda r, a, b: (IDENT, IDENT))
    w = col.create_from_recipe(root, "gutenberg", recipe(space={**OLD_SPACE, "tolerance": "0.998"}),
                               platform_image=PLATFORM, embed=fake_embed, embed_query=fake_query_embed,
                               name="w", key=KEY, now=NOW)
    held_file._write_held_file(root, w, URL, api="vega", embed_model="vega-m", share=True, embed="all")
    assert w.collection_id != old.collection_id
    rec.build(root, "w", corpus_dir=corpus_dir, records_per_shard=2, log=quiet)
    rec.write_validation(root, "w")
    sn.create(root, "w", snapshot_id="2026-08", log=quiet)
    con = sqlite3.connect(_manifest(root, "old"))
    con.execute("UPDATE documents SET rdf_done=1, fts_done=1, chunks=3")
    con.commit()
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.close()
    (root / "w" / "state").mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(_manifest(root, "old"))
    dst = sqlite3.connect(_manifest(root, "w"))
    src.backup(dst)
    src.close(), dst.close()
    for lang in ("en", "fr"):
        _group(root / "w" / "index", lang)
    (root / "old" / "index" / "_catalog").mkdir(parents=True, exist_ok=True)
    (root / "old" / "index" / "_catalog" / "c.store").write_bytes(b"cat")
    text_index.share(root, "w", "old", IDENT, log=quiet)
    assert text_index.placement(root, "old")["dir"] == "w/index" and _marks(root, "old") == 3
    _whole(root, "old", "w")
    return root, old, chunks


# ---- re-creation (case F): the carry, its proof, the swap ----------------------------------

def test_a_re_creation_of_a_reader_reads_the_index_it_read_through_the_swap(reader, steps, tmp_path):
    """THE DEFECT OF 2026-12-17, end to end: `hold collection new --re-create`
    of a reader, the operator's forget, the swap."""
    root, old, _chunks = reader
    recipe_path = _new_recipe(tmp_path)
    assert _new(root, recipe_path) == SWAP_WAITS
    assert text_index.placement(root, "old.next")["dir"] == "w/index", "the successor of a reader reads what it read"
    assert _marks(root, "old.next") == 3, "its marks are of the index it reads: none reset"
    assert not text_index.group_dirs(root / "old.next" / "index"), "read where they lie, never copied"
    _whole(root, "old.next", "old", "w")
    assert sorted(text_index.readers(root, "w")) == ["old", "old.next"]
    forget_mod.forget(root, "old")
    _whole(root, "old.next", "w")
    assert _new(root, recipe_path) == 0
    assert text_index.placement(root, "old")["dir"] == "w/index" and _marks(root, "old") == 3
    assert text_index.base(root / "old" / "index") == root / "w" / "index"
    assert text_index.readers(root, "w") == ["old"] and change.pointed_from(root, "w") == ["old"]
    _whole(root, "old", "w")


def test_a_re_creation_that_cannot_tell_the_identities_holds_the_groups_itself_proven_as_read(
        reader, steps, tmp_path, monkeypatch):
    """Identities unknown or different: the successor holds a copy of the
    groups, from where they lie. Its own folder then holds what its
    predecessor's never did, and the proof is of the index AS EACH READS IT
    (`recreate.prove_copy`) — the two folders compared refused this copy."""
    root, _old, _chunks = reader
    monkeypatch.setattr(carry_mod, "_identities", lambda r, a, b: ("one", "another"))
    assert _new(root, _new_recipe(tmp_path)) == SWAP_WAITS
    assert text_index.placement(root, "old.next") is None
    assert {g.name for g in text_index.group_dirs(root / "old.next" / "index")} == {"en", "fr"}
    assert text_index.index_digest(root, "old.next") == text_index.index_digest(root, "old")
    _whole(root, "old.next", "old", "w")


def test_a_carry_that_loses_what_the_predecessor_read_ends_in_words_and_records_nothing(
        reader, steps, tmp_path, monkeypatch, capsys):
    """LOSING IT FAILS, whichever code loses it: the carry as it was until
    2026-12-19 (the source's own folder taken, the note of the sister's not).
    The carry says so at its end (`change.held_to`), and the step is not
    recorded: the swap never takes a copy that searches nothing."""
    root, _old, _chunks = reader
    monkeypatch.setattr(carry_mod, "_reader_join", lambda r, a, b: (False, None))
    capsys.readouterr()
    rc = _new(root, _new_recipe(tmp_path))
    err = capsys.readouterr().err
    assert rc not in (0, SWAP_WAITS)
    assert "what a collection's marks say is not where it reads it" in err
    assert "old.next's manifest marks documents indexed and its own index holds no language group" in err
    from app.hold import workflow as wf
    kept = json.loads(wf.progress_path("old").read_text())["steps"]
    assert "carry" not in kept or not kept["carry"].get("result"), "nothing recorded: the swap cannot follow"


def test_a_carry_answers_for_what_it_lost_not_for_what_it_met(held, steps, tmp_path):
    """A predecessor whose marks were already over an empty index (a test's
    fixture, or a collection already in that state) is carried as it is: the
    kinds broken before the first byte moved are kept in the carry's marker
    (`carry.BROKEN_BEFORE`), and only a NEW one ends the verb."""
    root, _old, _chunks = held
    con = sqlite3.connect(_manifest(root, "old"))
    con.execute("UPDATE documents SET rdf_done=1, fts_done=1, chunks=3")
    con.commit()
    con.close()
    assert set(change.broken(root, "old")) == {"text-marks"}
    assert _new(root, _new_recipe(tmp_path)) == SWAP_WAITS
    marker = json.loads((root / "old.next" / "state" / carry_mod.MARKER).read_text())
    assert marker[carry_mod.BROKEN_BEFORE] == ["text-marks"] and marker["done"] is True
    assert set(change.broken(root, "old.next")) == {"text-marks"}, "carried as it was, and said by `show`"


def test_a_re_creation_of_the_writer_leaves_its_reader_whole(reader, steps, tmp_path):
    """The other side: `w`, whose index `old` reads, is re-created. Its copy
    holds the groups; the forget of the predecessor hands ITS groups to the
    one reader (`text_index.hand_over`), who writes them from then on."""
    root, _old, _chunks = reader
    args = ["hold", "collection", "new", "gutenberg", "--root", str(root), "--recipe", _new_recipe(tmp_path),
            "--name", "w", "--re-create", "--cpu-model", "vega-m-cpu", "--sample", "4"]
    assert louise.main(args) == SWAP_WAITS, "`w` holds no vector: carried without a sample (A1h)"
    assert text_index.placement(root, "w.next") is None
    assert {g.name for g in text_index.group_dirs(root / "w.next" / "index")} == {"en", "fr"}
    _whole(root, "w.next", "w", "old")
    forget_mod.forget(root, "w")
    _whole(root, "w.next", "old")
    assert louise.main(args) == 0
    _whole(root, "w", "old")


# ---- rename ----------------------------------------------------------------------------------

def test_a_renamed_reader_reads_the_index_it_read(reader):
    root, _old, _chunks = reader
    rename_mod.rename(root, "old", "older")
    assert text_index.placement(root, "older")["dir"] == "w/index" and _marks(root, "older") == 3
    assert text_index.readers(root, "w") == ["older"] and change.pointed_from(root, "w") == ["older"]
    _whole(root, "older", "w")


def test_a_writer_read_by_a_sister_is_not_renamed_from_under_her(reader):
    root, _old, _chunks = reader
    with pytest.raises(CodexError, match="reads its text index where it lies"):
        rename_mod.rename(root, "w", "v")
    assert (root / "w").is_dir() and not (root / "v").exists()
    _whole(root, "old", "w")


def test_a_rename_that_drops_what_the_collection_read_ends_in_words(reader, monkeypatch):
    """Whichever act drops it: here the rename's walk of the manifest's
    paths, stood in for by one that forgets the note on its way."""
    root, _old, _chunks = reader
    real = rename_mod._rewrite_paths

    def lossy(*a, **k):
        out = real(*a, **k)
        text_index.placement_file(root, "older").unlink()
        return out
    monkeypatch.setattr(rename_mod, "_rewrite_paths", lossy)
    with pytest.raises(CodexError, match="older's manifest marks documents indexed and its own index holds"):
        rename_mod.rename(root, "old", "older")


# ---- forget ----------------------------------------------------------------------------------

def test_a_forgotten_writer_hands_its_index_to_its_reader(reader):
    root, _old, _chunks = reader
    assert change.pointed_from(root, "w") == ["old"]
    forget_mod.forget(root, "w")
    assert text_index.placement(root, "old") is None
    assert {g.name for g in text_index.group_dirs(root / "old" / "index")} == {"en", "fr"}
    assert _marks(root, "old") == 3
    _whole(root, "old")


def test_a_forgotten_reader_leaves_the_writer_whole(reader):
    root, _old, _chunks = reader
    forget_mod.forget(root, "old")
    assert text_index.readers(root, "w") == [] and change.pointed_from(root, "w") == []
    assert {g.name for g in text_index.group_dirs(root / "w" / "index")} == {"en", "fr"}
    _whole(root, "w")


def test_a_forget_that_cuts_a_reader_off_ends_in_words(reader, monkeypatch):
    """The hand-over stood in for by one that does nothing: the index goes
    with its writer, and the forget says whose text leg it took."""
    root, _old, _chunks = reader
    monkeypatch.setattr(text_index, "hand_over", lambda *a, **k: None)
    with pytest.raises(CodexError, match="forget w: done, and what a collection's marks say"):
        forget_mod.forget(root, "w")


# ---- the origin read through a link --------------------------------------------------------

@pytest.fixture
def heir(tmp_path):
    """`q` reads `p`'s origin directory through its own link, as a
    re-creation does (`recreate.share_origin`; tests/hold/test_origin_handover.py)."""
    root = tmp_path / "collections"
    origin = root / "p" / "origin"
    origin.mkdir(parents=True)
    (origin / "a.txt").write_text("a book", encoding="utf-8")
    (root / "q").mkdir()
    for n in ("p", "q"):
        (root / f"{n}.toml").write_text('codex = "sha256:00"\n')
    recreate.share_origin(root, "p", "q")
    assert (root / "q" / "origin").is_symlink() and change.pointed_from(root, "p") == ["q"]
    return root


def test_a_renamed_heir_still_reads_the_origin_it_read(heir):
    root = heir
    rename_mod.rename(root, "q", "r")
    assert (root / "r" / "origin" / "a.txt").read_text(encoding="utf-8") == "a book"
    assert change.pointed_from(root, "p") == ["r"] and change.broken(root, "r") == {}


def test_a_forgotten_owner_hands_its_origin_to_its_heir(heir):
    root = heir
    forget_mod.forget(root, "p")
    own = root / "q" / "origin"
    assert own.is_dir() and not own.is_symlink() and (own / "a.txt").read_text(encoding="utf-8") == "a book", \
        "the directory went to the collection that read it, never with its owner"
    assert change.broken(root, "q") == {}


def test_a_forget_that_leaves_an_heir_s_link_leading_nowhere_ends_in_words(heir, monkeypatch):
    root = heir
    monkeypatch.setattr(forget_mod, "hand_over_origin", lambda *a, **k: None)
    monkeypatch.setattr(forget_mod, "origin_heirs", lambda *a, **k: [])
    with pytest.raises(CodexError, match="q/origin is a link to .*, which is not there"):
        forget_mod.forget(root, "p", with_corpus=True)


# ---- chunk texts read at a sister's (B2) ----------------------------------------------------

def _texts_of(root, name) -> dict:
    """Every chunk text of `name` as the embed stage reads it: STRICT, her
    NULL ones from her writer's table (app/engines/chunk_text.py)."""
    c = rec.local_collection(root, name, col.read(root, name))
    out: dict = {}
    for batch in embeddings.scan_columns(c, ("id", "text")):
        out.update(zip(batch.column("id").to_pylist(), batch.column("text").to_pylist()))
    return out


def _nulls(root, name) -> int:
    import lance
    c = rec.local_collection(root, name, col.read(root, name))
    return lance.dataset(str(c.lance_dir / "chunks.lance")).count_rows(filter="text IS NULL")


@pytest.fixture
def texts(request, corpus_dir):
    """`old` READS HER CHUNK TEXTS from `w`'s vector table (B2, 09 §9.6):
    `w` a sister on the same records and layers holding every chunk's text,
    each row with its record's `source_hash`; `old`'s rows of them NULL, by
    the real migration (`chunk_text.migrate`), her record naming `w`."""
    root, old, chunks = request.getfixturevalue("held")
    chunk_text.invalidate()
    w = col.create_from_recipe(root, "gutenberg", recipe(space={**OLD_SPACE, "tolerance": "0.998"}),
                               platform_image=PLATFORM, embed=fake_embed, embed_query=fake_query_embed,
                               name="w", key=KEY, now=NOW)
    held_file._write_held_file(root, w, URL, api="vega", embed_model="vega-m", share=True, embed="all")
    rec.build(root, "w", corpus_dir=corpus_dir, records_per_shard=2, log=quiet)
    rec.write_validation(root, "w")
    sn.create(root, "w", snapshot_id="2026-08", log=quiet)
    mine = rec._local_collection(root, "old", old)
    hers = rec._local_collection(root, "w", w)
    con = db.connect(hers)
    try:
        con.execute("INSERT INTO space(id, space_id, dim, pinned_at) VALUES(1, ?, ?, 0)", (w.space_id, w.space.dim))
    finally:
        con.close()
    con = sqlite3.connect(_manifest(root, "old"))
    src = {int(n): embeddings.source_bytes(h) for n, h in
           con.execute("SELECT native_id, content_hash FROM documents WHERE content_hash IS NOT NULL")}
    con.close()
    tbl = embeddings._conn(mine).open_table(embeddings.TABLE)
    rows = [dict(r, **{embeddings.SOURCE_COLUMN: src[int(r["book_id"])]}) for r in
            tbl.search().select(["id", "book_id", "lang", "seq", "chapter", "text", "vector"])
            .limit(100_000).to_list()]
    rows = [{k: v for k, v in r.items() if not k.startswith("_")} for r in rows]
    tbl.delete("true")
    embeddings.upsert_chunks(rows, collection=mine, dtype=old.space.dtype)
    embeddings.upsert_chunks(rows, collection=hers, dtype=old.space.dtype)
    embeddings.forget(mine)
    texts_before = {r["id"]: r["text"] for r in rows}
    chunk_text.write_record(root, "old", "w", chunk_text.chunk_key(chunk_text.LOAD(root, "old")))
    got = chunk_text.migrate(root, "old", dry_run=False)
    assert got["writer"] == "w" and _nulls(root, "old") == chunks, got
    assert _texts_of(root, "old") == texts_before
    assert chunk_text.readers(root, "w") == ["old"] and change.pointed_from(root, "w") == ["old"]
    _whole(root, "old", "w")
    return root, old, texts_before


@pytest.mark.usefixtures("steps")
def test_a_re_creation_of_a_chunk_text_reader_reads_where_she_read_through_the_swap(texts, tmp_path):
    """`hold collection new --re-create` of a READER, the operator's forget,
    the swap: her successor reads her texts where she read them (her record
    carried, `chunk_text.carry_record`) or holds them itself — never a NULL
    that reads nothing."""
    root, _old, before = texts
    recipe_path = _new_recipe(tmp_path)
    assert _new(root, recipe_path) == SWAP_WAITS
    assert chunk_text.record(root, "old.next")["writer"] == "w", "the successor of a reader reads what she read"
    assert _texts_of(root, "old.next") == before
    _whole(root, "old.next", "old", "w")
    forget_mod.forget(root, "old")
    _whole(root, "old.next", "w")
    assert _new(root, recipe_path) == 0
    chunk_text.invalidate()
    assert chunk_text.record(root, "old")["writer"] == "w" and chunk_text.readers(root, "w") == ["old"]
    assert _texts_of(root, "old") == before
    _whole(root, "old", "w")


@pytest.mark.usefixtures("steps")
def test_a_re_creation_of_her_chunk_text_writer_waits_for_her_texts_and_leaves_her_whole(texts, tmp_path, capsys):
    """The other side: `w`, whose table `old` reads, is re-created. Her
    successor is made and proven; the swap's forget of the predecessor
    refuses while `old` reads its table (never a NULL left without the
    table it is read from), in words that name the repair. Her texts given
    back (`chunk_text.restore`), the re-creation goes on to the swap, and she
    holds every text herself."""
    root, _old, before = texts
    args = ["hold", "collection", "new", "gutenberg", "--root", str(root), "--recipe", _new_recipe(tmp_path),
            "--name", "w", "--re-create", "--cpu-model", "vega-m-cpu", "--sample", "4"]
    capsys.readouterr()
    assert louise.main(args) == 2
    assert "old reads its chunk texts from w's vector table" in capsys.readouterr().err
    assert (root / "w").is_dir() and chunk_text.record(root, "old")["writer"] == "w"
    assert _texts_of(root, "old") == before
    _whole(root, "w.next", "w", "old")
    with pytest.raises(CodexError, match="old reads its chunk texts from w's vector table"):
        forget_mod.forget(root, "w")
    assert chunk_text.restore(root, "old", dry_run=False)["record"] == "removed"
    assert louise.main(args) == SWAP_WAITS
    forget_mod.forget(root, "w")
    _whole(root, "w.next", "old")
    assert louise.main(args) == 0
    assert _nulls(root, "old") == 0 and _texts_of(root, "old") == before
    _whole(root, "w", "old")


def test_a_renamed_chunk_text_reader_reads_where_she_read(texts):
    root, _old, before = texts
    rename_mod.rename(root, "old", "older")
    chunk_text.invalidate()
    assert chunk_text.record(root, "older")["writer"] == "w" and chunk_text.readers(root, "w") == ["older"]
    assert change.pointed_from(root, "w") == ["older"] and _texts_of(root, "older") == before
    _whole(root, "older", "w")


def test_a_chunk_text_writer_is_not_renamed_from_under_her_reader(texts):
    root, _old, before = texts
    with pytest.raises(CodexError, match="old reads its chunk texts from w's vector table"):
        rename_mod.rename(root, "w", "v")
    assert (root / "w").is_dir() and not (root / "v").exists()
    assert _texts_of(root, "old") == before
    _whole(root, "old", "w")


def test_a_forgotten_chunk_text_writer_is_refused_until_her_reader_holds_her_texts(texts):
    root, _old, before = texts
    with pytest.raises(CodexError, match="old reads its chunk texts from w's vector table"):
        forget_mod.forget(root, "w")
    _whole(root, "old", "w")
    chunk_text.restore(root, "old", dry_run=False)
    assert chunk_text.record(root, "old") is None and change.pointed_from(root, "w") == []
    forget_mod.forget(root, "w")
    assert _nulls(root, "old") == 0 and _texts_of(root, "old") == before
    _whole(root, "old")


def test_a_forgotten_chunk_text_reader_leaves_the_writer_whole(texts):
    root, _old, _before = texts
    forget_mod.forget(root, "old")
    chunk_text.invalidate()
    assert chunk_text.readers(root, "w") == [] and change.pointed_from(root, "w") == []
    _whole(root, "w")


def test_a_reader_whose_record_a_remake_lost_is_said(texts):
    """Whichever act loses the record: her table still says it holds texts
    read elsewhere (`chunk_text.MARK`), and `broken` says so."""
    root, _old, _before = texts
    body = chunk_text.record_at(root, "old").read_bytes()
    chunk_text.record_at(root, "old").unlink()
    chunk_text.invalidate()
    assert set(change.broken(root, "old")) == {"chunk-text"}
    chunk_text.record_at(root, "old").write_bytes(body)
    chunk_text.invalidate()
    _whole(root, "old", "w")


# ---- the two questions, alone ----------------------------------------------------------------

def test_who_points_into_a_collection_is_read_from_the_disk(reader):
    root, _old, _chunks = reader
    assert change.pointed_from(root, "w") == ["old"] and change.pointed_from(root, "old") == []
    assert dict(cf.pointing(root / "old", root)) == {"state/text-index.json": "w/index"}
    assert cf.pointing(root / "w", root) == []


def test_what_is_broken_is_said_by_kind(reader):
    root, _old, _chunks = reader
    assert change.broken(root, "old", every_group=True) == {}
    # one group gone under marks that name it
    import shutil
    shutil.rmtree(root / "w" / "index" / "fr")
    text_index.invalidate()
    got = change.broken(root, "old", every_group=True)
    assert set(got) == {"text-groups"} and "marks documents of fr indexed" in got["text-groups"]
    assert change.broken(root, "old") == {}, "the groups are a pass's question (`every_group`)"
    # every group gone
    shutil.rmtree(root / "w" / "index" / "en")
    text_index.invalidate()
    assert set(change.broken(root, "old")) == {"text-marks"}
    # the place itself gone
    shutil.rmtree(root / "w" / "index")
    text_index.invalidate()
    assert set(change.broken(root, "old")) == {"text-index"}


def test_a_link_that_leads_nowhere_is_said(held):
    root, _old, _chunks = held
    import shutil
    lance = root / "old" / "lance"
    shutil.rmtree(lance)
    os.symlink(root / "nowhere" / "old", lance)
    got = change.broken(root, "old")
    assert "link:lance" in got and "is not there" in got["link:lance"]


def test_a_pointer_is_a_link_or_a_path_into_another_collection_never_any_path_that_exists(reader, tmp_path):
    """The check is narrow on purpose: a Codex field holding "/" or an
    engine's binary is a path that exists and no data of a collection."""
    root, _old, _chunks = reader
    note = root / "old" / "state" / "text-index.json"
    was = note.read_text(encoding="utf-8")
    outside = tmp_path / "elsewhere.bin"
    outside.write_bytes(b"x")
    note.write_text(json.dumps({"dir": "/", "other": str(outside), "third": str(tmp_path)}), encoding="utf-8")
    assert cf.pointing(root / "old", root) == []
    note.write_text(json.dumps({"dir": str(root / "w" / "index")}), encoding="utf-8")
    assert cf.pointing(root / "old", root) == [("state/text-index.json", str(root / "w" / "index"))], "absolute too"
    note.write_text(json.dumps({"dir": "old/index"}), encoding="utf-8")
    assert cf.pointing(root / "old", root) == [], "its own folder is no other place"
    note.write_text(was, encoding="utf-8")
    assert cf.pointing(root / "old", root) == [("state/text-index.json", "w/index")]
