"""SISTERS HOLD A CHUNK'S TEXT ONCE AND CUT A DOCUMENT ONCE (B2 and W2 of
docs/notes/sisters-share-the-work.md; app/engines/chunk_text.py,
app/hold/chunk_text.py): a reading sister takes a document's chunks from her
writer's table, writes them with a NULL text, and every read of the column
resolves it there — strictly where a vector is reused, compared or copied,
leniently where a text is shown; her held table is migrated by Lance's own
operations, and given back by `restore`."""
from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.engines import chunk_text as reads, collections as collections_mod, embeddings
from app.format import layers as layers_mod
from app.hold import chunk_text
from app.store import db

ROOT = Path(__file__).resolve().parents[1]
CH1 = "11" * 16
CH2 = "22" * 16
SECTIONS = [("One", "First paragraph. " * 40), ("Two", "Second paragraph. " * 40),
            ("Three", "Third paragraph. " * 40)]
CHANGED = [("One", "Rewritten paragraph. " * 40)]


@pytest.fixture(autouse=True)
def _fresh():
    chunk_text.invalidate()
    yield
    chunk_text.invalidate()


@pytest.fixture
def calls(monkeypatch):
    seen: list = []

    def fake(texts, timeout=300, *, recipe=None, query=False):
        seen.extend(texts)
        return [[float(len(t) % 7), 1.0, 0.0, 0.5] for t in texts]

    monkeypatch.setattr(embeddings, "_embed_texts", fake)
    monkeypatch.setattr(embeddings, "embed_query", lambda c, q, **k: [1.0, 1.0, 0.0, 0.5])
    return seen


def _collection(root: Path, name: str):
    (root / f"{name}.toml").write_text("", encoding="utf-8")
    (root / name / "state").mkdir(parents=True, exist_ok=True)
    return collections_mod.Collection(
        name=name, plugin="gutenberg", profile=None, embed_mode_default=None,
        corpus_dir=root.parent / "corpus", manifest_path=root / name / "state" / "manifest.sqlite",
        fts_dir=root / name / "index", lance_dir=root / name / "lance", embed=None)


def _row(c, nid: int, ch: str | None, *, embedded: int = 0) -> dict:
    con = db.connect(c)
    con.execute("INSERT OR REPLACE INTO documents(uid, source, native_id, path, content_hash, embed_done) "
                "VALUES(?,?,?,?,?,?)", (f"gutenberg:{nid}", "gutenberg", str(nid), f"{nid}.txt", ch, embedded))
    con.commit()
    got = dict(con.execute("SELECT * FROM documents WHERE uid=?", (f"gutenberg:{nid}",)).fetchone())
    con.close()
    return got


def _cut(c, row, sections, ch):
    return layers_mod.with_source(layers_mod.chunks_for_document(c, row, sections), ch)


@pytest.fixture
def pair(tmp_path, isolated_config, calls):
    """`a` writes, `b` reads: one record embedded by `a`, marked embedded with
    its `content_hash`; `b` holds the same record."""
    root = tmp_path / "collections"
    root.mkdir()
    a, b = _collection(root, "a"), _collection(root, "b")
    ra = _row(a, 1, CH1, embedded=1)
    rb = _row(b, 1, CH1)
    embeddings.upsert_book(1, "en", _cut(a, ra, SECTIONS, CH1), a)
    chunk_text.write_record(root, "b", "a", chunk_text.chunk_key(b))
    return SimpleNamespace(root=root, a=a, b=b, ra=ra, rb=rb)


def _stored(c, book: int = 1) -> dict:
    tbl = embeddings._conn(c).open_table(embeddings.TABLE)
    return {r["id"]: r["text"] for r in tbl.search().where(f"book_id = {book}")
            .select(["id", "text"]).limit(10_000).to_list()}


# ---- W2: the cut taken, the text not stored twice ----------------------------

def test_the_reader_takes_the_writer_s_cut_and_stores_no_text(pair, monkeypatch):
    cut = _cut(pair.a, pair.ra, SECTIONS, CH1)
    import app.hold.record_source as record_source
    monkeypatch.setattr(record_source, "title_sections_and_source",
                        lambda *a, **k: pytest.fail("the reader parsed a record her writer holds cut"))
    taken = chunk_text.take(pair.b, [pair.rb])[pair.rb["uid"]]
    assert [(c["id"], c["text"], c["seq"]) for c in taken] == [(c["id"], c["text"], c["seq"]) for c in cut]
    assert all(c[reads.TEXT_AT] == "a" and c["source"] == CH1 for c in taken)
    from app.node import worker_embed
    assert [c["id"] for c in worker_embed._load_chunks(pair.rb, pair.b)] == [c["id"] for c in cut]
    embeddings.upsert_book(1, "en", taken, pair.b)
    assert set(_stored(pair.b).values()) == {None}, "her text is her writer's"
    held = embeddings.held_chunks(pair.b, [1])
    assert {i: r["text"] for i, r in held.of(1).items()} == {c["id"]: c["text"] for c in cut}


def test_a_document_her_writer_holds_for_another_record_is_cut_by_her(pair):
    other = _row(pair.b, 1, CH2)
    assert chunk_text.take(pair.b, [other]) == {}
    _row(pair.a, 1, CH1, embedded=0)                     # not embedded whole
    assert chunk_text.take(pair.b, [pair.rb]) == {}


def test_a_reader_reuses_her_vectors_without_asking_the_encoder(pair, calls):
    taken = chunk_text.take(pair.b, [pair.rb])[pair.rb["uid"]]
    embeddings.upsert_book(1, "en", taken, pair.b)
    before = len(calls)
    embeddings.upsert_book(1, "en", chunk_text.take(pair.b, [pair.rb])[pair.rb["uid"]], pair.b)
    assert len(calls) == before, "strictly resolved texts reuse every stored vector"


# ---- the read: strict and lenient --------------------------------------------

def test_every_read_resolves_her_null_texts(pair):
    taken = chunk_text.take(pair.b, [pair.rb])[pair.rb["uid"]]
    embeddings.upsert_book(1, "en", taken, pair.b)
    want = {c["id"]: c["text"] for c in taken}
    hits = embeddings.search("paragraph", k=10, collection=pair.b)
    assert hits and all(h["text"] == want[h["chunk_id"]] for h in hits)
    scanned = {i: t for batch in embeddings.scan_columns(pair.b, ("id", "text"))
               for i, t in zip(batch.column("id").to_pylist(), batch.column("text").to_pylist())}
    assert scanned == want
    assert {i: t for i, (t, _v) in embeddings._by_chunk_id(list(want), pair.b, with_text=True).items()} == want
    from app.ask import reader
    assert {c["chunk_id"]: c["text"] for c in reader._chunks_from_lance(pair.b, 1)} == want


def test_a_writer_that_moved_on_resolves_strictly_nothing_and_shows_her_current_text(pair, monkeypatch):
    taken = chunk_text.take(pair.b, [pair.rb])[pair.rb["uid"]]
    embeddings.upsert_book(1, "en", taken, pair.b)
    ra2 = _row(pair.a, 1, CH2, embedded=1)
    embeddings.upsert_book(1, "en", _cut(pair.a, ra2, CHANGED, CH2), pair.a)
    held = embeddings.held_chunks(pair.b, [1]).of(1)
    assert held and all(r["text"] is None for r in held.values()), "strict: not the text her vector was made for"
    monkeypatch.setattr(reads, "RECUT", None)
    hits = embeddings.search("paragraph", k=10, collection=pair.b)
    assert any(h["text"] and "Rewritten" in h["text"] for h in hits), "lenient: her writer's current text"
    # and her next embed of the changed record works (nothing carried from an unknown text)
    rb2 = _row(pair.b, 1, CH2)
    embeddings.upsert_book(1, "en", chunk_text.take(pair.b, [rb2])[rb2["uid"]], pair.b)
    assert set(_stored(pair.b).values()) == {None}


def test_a_shown_text_her_writer_no_longer_holds_is_cut_again_from_her_record(pair, monkeypatch):
    taken = chunk_text.take(pair.b, [pair.rb])[pair.rb["uid"]]
    embeddings.upsert_book(1, "en", taken, pair.b)
    embeddings.delete_book(1, pair.a)
    monkeypatch.setattr(reads, "RECUT", lambda c, by_book: {
        x["id"]: (x["text"], embeddings.source_bytes(CH1)) for x in _cut(pair.b, pair.rb, SECTIONS, CH1)})
    hits = embeddings.search("paragraph", k=10, collection=pair.b)
    assert hits and all(h["text"] for h in hits)
    assert embeddings.held_chunks(pair.b, [1]).of(1)[taken[0]["id"]]["text"] is None, "strict never re-cuts"


def test_a_collection_that_reads_no_one_is_read_as_before(pair):
    assert reads.record(pair.a) is None and reads.resolve(pair.a, {"x:1:0:1": None}) == {}


def test_a_shown_text_of_another_version_is_marked_and_her_own_version_is_not(pair, monkeypatch):
    """LENIENT IS SAID: her writer's current text for an older vector is
    shown with `text_version_differs`, never passed off as the text matched;
    her record cut again AS her vector was made is her own text, unmarked."""
    taken = chunk_text.take(pair.b, [pair.rb])[pair.rb["uid"]]
    embeddings.upsert_book(1, "en", taken, pair.b)
    hits = embeddings.search("paragraph", k=10, collection=pair.b)
    assert hits and not any(h.get(reads.DIFFERS) for h in hits), "her writer holds her version: nothing to say"
    ra2 = _row(pair.a, 1, CH2, embedded=1)
    embeddings.upsert_book(1, "en", _cut(pair.a, ra2, CHANGED, CH2), pair.a)
    monkeypatch.setattr(reads, "RECUT", None)
    hits = embeddings.search("paragraph", k=10, collection=pair.b)
    later = [h for h in hits if h["text"] and "Rewritten" in h["text"]]
    assert later and all(h[reads.DIFFERS] is True for h in later)
    from app.ask import reader
    shown = reader._chunks_from_lance(pair.b, 1)
    assert any(c.get(reads.DIFFERS) for c in shown)
    monkeypatch.setattr(reads, "RECUT", lambda c, by_book: {
        x["id"]: (x["text"], embeddings.source_bytes(CH1)) for x in _cut(pair.b, pair.rb, SECTIONS, CH1)})
    hits = embeddings.search("paragraph", k=10, collection=pair.b)
    assert hits and all("Rewritten" not in h["text"] and not h.get(reads.DIFFERS) for h in hits), \
        "her record, cut again as her vector was made, wins over her writer's later text"


# ---- doubt 2: a taken text's hash is kept, its vector carried -----------------

UPDATED = SECTIONS[:2] + [("Three", "A third paragraph rewritten. " * 40)]


def test_a_taken_chunk_keeps_its_hash_so_her_next_version_carries_its_vector(pair, calls):
    """06 §6.3 for a reading sister: her writer embeds the record's new
    version FIRST, so her NULL rows no longer resolve strictly; her
    `chunk_hashes` still name the text each vector was made for, and her
    unchanged chunks are carried, never embedded again."""
    con = db.connect(pair.b)
    taken = chunk_text.take(pair.b, [pair.rb])[pair.rb["uid"]]
    embeddings.upsert_book(1, "en", taken, pair.b, lock_con=con)
    hashes = dict(con.execute("SELECT chunk_id, text_hash FROM chunk_hashes WHERE native_id=1").fetchall())
    assert hashes == {c["id"]: embeddings.chunk_text_hash(c["text"]) for c in taken}, "recorded at the take"
    assert set(_stored(pair.b).values()) == {None}
    ra2 = _row(pair.a, 1, CH2, embedded=1)
    v2 = _cut(pair.a, ra2, UPDATED, CH2)
    embeddings.upsert_book(1, "en", v2, pair.a)              # the writer moves first
    assert all(r["text"] is None for r in embeddings.held_chunks(pair.b, [1]).of(1).values())
    old = {embeddings.chunk_text_hash(c["text"]) for c in taken}
    changed = [c for c in v2 if embeddings.chunk_text_hash(c["text"]) not in old]
    assert changed and len(changed) < len(v2)
    rb2 = _row(pair.b, 1, CH2)
    again = chunk_text.take(pair.b, [rb2])[rb2["uid"]]
    before = len(calls)
    counts = embeddings.EmbedCounts()
    embeddings.upsert_book(1, "en", again, pair.b, lock_con=con, counts=counts)
    assert calls[before:] == [c["text"] for c in changed], "only the changed chunks reached the encoder"
    assert set(_stored(pair.b).values()) == {None}
    assert dict(con.execute("SELECT chunk_id, text_hash FROM chunk_hashes WHERE native_id=1").fetchall()) == {
        c["id"]: embeddings.chunk_text_hash(c["text"]) for c in again}
    con.close()


def test_a_reader_s_hashes_are_written_with_her_rows_never_before(pair):
    """The batch path: her entries go when her rows of the document are about
    to change, and come back in the write that adds them (`write_pending`)."""
    con = db.connect(pair.b)
    taken = chunk_text.take(pair.b, [pair.rb])[pair.rb["uid"]]
    sink = embeddings.PendingWrites()
    con.execute("INSERT INTO chunk_hashes(text_hash, chunk_id, native_id) VALUES(?,?,1)",
                (b"x" * 16, "gutenberg:1:0:1"))
    embeddings.upsert_book(1, "en", taken, pair.b, lock_con=con, sink=sink)
    assert con.execute("SELECT count(*) FROM chunk_hashes WHERE native_id=1").fetchone()[0] == 0, \
        "nothing names a text her table does not hold yet"
    embeddings.write_pending(sink.take([1]), pair.b, lock_con=con)
    assert con.execute("SELECT count(*) FROM chunk_hashes WHERE native_id=1").fetchone()[0] == len(taken)
    con.close()


# ---- strict where anything is shipped or checked ------------------------------

def _moved_on(pair) -> list[str]:
    """`b` took book 1, then her writer embedded another version of it."""
    taken = chunk_text.take(pair.b, [pair.rb])[pair.rb["uid"]]
    embeddings.upsert_book(1, "en", taken, pair.b)
    ra2 = _row(pair.a, 1, CH2, embedded=1)
    embeddings.upsert_book(1, "en", _cut(pair.a, ra2, CHANGED, CH2), pair.a)
    return [c["id"] for c in taken]


def test_a_check_never_passes_a_chunk_whose_text_does_not_resolve_strictly(pair, monkeypatch):
    from app.bundles import verify_on_use
    ids = _moved_on(pair)
    monkeypatch.setattr(reads, "RECUT", lambda c, by_book: pytest.fail("a check never re-cuts"))
    assert verify_on_use._texts_and_vectors(pair.b, ids) == {}
    monkeypatch.setattr(verify_on_use, "pending", lambda con, cids: list(cids))
    got = verify_on_use.verify_chunks(None, pair.b, ids, embed_fn=lambda t: pytest.fail("embedded"))
    assert got["verified"] == 0 and got["failed"] == 0 and got["inconclusive"] == len(ids)


def test_a_comparison_never_takes_another_version_s_text_for_hers(pair):
    """genesis `unchanged_books`: a document compared on a text that does not
    resolve strictly is never "unchanged" — it is written again."""
    from app.bundles import genesis
    ids = _moved_on(pair)
    tbl = embeddings._conn(pair.b).open_table(embeddings.TABLE)
    stored = tbl.search().where("book_id = 1").select(["id", "vector", "lang", "seq", "chapter"]).to_list()
    cut = {c["id"]: c for c in _cut(pair.b, pair.rb, SECTIONS, CH1)}
    rows = [dict(r, book_id=1, text=cut[r["id"]]["text"]) for r in stored]
    assert set(r["id"] for r in rows) == set(ids)
    assert genesis.unchanged_books(tbl, rows, [1], pair.b) == set()


def test_a_bundle_carries_vectors_and_never_a_text(pair, monkeypatch):
    """A bundle is chunk ids and vectors (09 §9.7; app/bundles/export.py
    `_read_vectors`): no text of a reader is read to make one, so none can
    ship unresolved or of another version. A SHARD is records, built from
    the corpus: its builders never open a vector table."""
    from app.bundles import export
    ids = _moved_on(pair)
    monkeypatch.setattr(reads, "resolve_marked", lambda *a, **k: pytest.fail("a bundle read a text"))
    rows, _dim, _dtype = export._read_vectors(pair.b, [1])
    assert sorted(r[0] for r in rows) == sorted(ids) and all(len(r) == 3 for r in rows)
    for rel in ("app/hold/shard.py", "app/hold/snapshot.py", "app/hold/records.py"):
        body = (ROOT / rel).read_text(encoding="utf-8")
        assert "embeddings" not in body and "lancedb" not in body, rel


# ---- the table says what it holds; a lost record is said -----------------------

def test_a_table_holding_texts_read_elsewhere_says_so_and_a_lost_record_is_broken(pair):
    from app.hold import change
    assert not reads.marked(pair.b.lance_dir)
    taken = chunk_text.take(pair.b, [pair.rb])[pair.rb["uid"]]
    embeddings.upsert_book(1, "en", taken, pair.b)
    assert reads.marked(pair.b.lance_dir) and not reads.marked(pair.a.lance_dir)
    assert chunk_text.lost(pair.root, "b") is None
    rec = chunk_text.record_at(pair.root, "b")
    body = rec.read_bytes()
    assert sorted(chunk_text.record(pair.root, "b")["reads"]) == ["a/lance", "a/state/manifest.sqlite"]
    from app.store import collection_files as cf
    assert change.pointed_from(pair.root, "a") == ["b"] and dict(cf.pointing(pair.root / "b", pair.root))
    rec.unlink()
    chunk_text.invalidate()
    assert "no state/chunk-text.json says whose" in change.broken(pair.root, "b")["chunk-text"]
    rec.write_bytes(body)
    chunk_text.invalidate()
    import shutil
    shutil.rmtree(pair.a.lance_dir)
    assert "is not there" in change.broken(pair.root, "b")["chunk-text"]
    pair.a.lance_dir.mkdir()



# ---- the key and the writer ----------------------------------------------------

def _codex(layers, **kw):
    space = SimpleNamespace(encoder=kw.get("encoder", "e1"))
    return SimpleNamespace(plugin="gutenberg", cleaning_version=kw.get("cleaning", 1), space=space,
                           layers=layers, origin={"url": kw.get("origin", "u")})


def test_the_chunk_key_is_the_cut_and_never_the_encoder():
    L = layers_mod.Layer(chunker="fixed", version=2, rule="default", params={"tokens": 256, "overlap": 32})
    k = chunk_text.chunk_key(SimpleNamespace(codex=_codex([L])))
    assert k == chunk_text.chunk_key(SimpleNamespace(codex=_codex([L], encoder="nemotron")))
    assert k != chunk_text.chunk_key(SimpleNamespace(codex=_codex(
        [layers_mod.Layer(chunker="fixed", version=2, rule="default", params={"tokens": 512, "overlap": 32})])))
    assert k != chunk_text.chunk_key(SimpleNamespace(codex=_codex([L], cleaning=2)))
    assert chunk_text.chunk_key(SimpleNamespace(codex=None)) is None


def test_sisters_share_an_origin_and_the_record_keeps_the_chunk_key():
    """München's dry run of 2026-12-21: louvre-described was elected
    met-described's writer — one plugin, one cut, two corpora."""
    L = layers_mod.Layer(chunker="fixed", version=2, rule="default", params={"tokens": 256, "overlap": 32})
    met, louvre = (SimpleNamespace(codex=_codex([L], origin=o)) for o in ("met", "louvre"))
    assert chunk_text.chunk_key(met) == chunk_text.chunk_key(louvre), "the same cut"
    assert chunk_text.group_key(met) != chunk_text.group_key(louvre), "never sisters"
    assert chunk_text.group_key(met) == chunk_text.group_key(SimpleNamespace(codex=_codex([L], origin="met",
                                                                                           encoder="nemotron")))
    assert chunk_text.group_key(SimpleNamespace(codex=None)) is None


def test_a_collection_of_another_origin_is_never_her_writer_and_nothing_is_written(held_reader, monkeypatch):
    monkeypatch.setattr(chunk_text, "_origin", lambda c: {"a": "met", "b": "louvre"}[c.name])
    got = chunk_text.survey(held_reader.root)
    assert got["readers"] == {} and sorted(got["own"]) == ["a", "b"], got
    assert chunk_text.writer_for(held_reader.b) is None
    out = chunk_text.migrate(held_reader.root, "b", dry_run=False)
    assert "own" in out and chunk_text.record(held_reader.root, "b") is None, out
    chunk_text.write_record(held_reader.root, "b", "a", "k")    # a record written before the rule
    assert chunk_text.migrate(held_reader.root, "b", dry_run=True)["own"] == "a holds another origin: OWN"


def test_the_writer_is_one_answer_for_every_member(tmp_path):
    root = tmp_path / "collections"
    root.mkdir()
    for n in ("zeta", "alpha", "mid", "alone"):
        (root / f"{n}.toml").write_text("", encoding="utf-8")
        (root / n).mkdir()
    members = [("zeta", "k"), ("alpha", "k"), ("mid", "k"), ("alone", "other")]
    assert chunk_text.elect(root, members) == {"k": "alpha"}
    chunk_text.write_record(root, "alpha", "mid", "k")     # a reader already reads `mid`
    assert chunk_text.elect(root, members) == {"k": "mid"}
    assert chunk_text.readers(root, "mid") == ["alpha"]


def test_a_writer_is_not_renamed_forgotten_carried_or_refit_from_under_her_reader(pair):
    for verb in ("rename", "forget", "carry", "refit"):
        why = chunk_text.depends(pair.root, "a", verb)
        assert why and "b reads its chunk texts" in why and verb in why
    assert chunk_text.depends(pair.root, "b", "forget") is None
    from app.hold import rename
    assert "chunk texts" in rename._reads_where_it_lies(pair.root, "a")


def test_a_carry_of_a_reader_carries_the_record_of_where_her_texts_are(pair):
    (pair.root / "b2" / "state").mkdir(parents=True)
    assert chunk_text.carry_record(pair.root, "b", "b2")
    assert chunk_text.record(pair.root, "b2")["writer"] == "a"
    assert not chunk_text.carry_record(pair.root, "a", "a2"), "a writer has no record to carry"


# ---- the migration of a held reader ------------------------------------------

@pytest.fixture
def held_reader(tmp_path, isolated_config, calls, monkeypatch):
    """`a` and `b` both embedded on their own (each with its texts), as the
    node holds them today: book 1 the same record, book 2 another record of
    `b`'s, book 3 held by `b` alone."""
    root = tmp_path / "collections"
    root.mkdir()
    a, b = _collection(root, "a"), _collection(root, "b")
    for nid, ch_a, ch_b, secs_b in ((1, CH1, CH1, SECTIONS), (2, CH1, CH2, CHANGED), (3, None, CH1, SECTIONS)):
        rb = _row(b, nid, ch_b, embedded=1)
        embeddings.upsert_book(nid, "en", _cut(b, rb, secs_b, ch_b), b)
        if ch_a:
            ra = _row(a, nid, ch_a, embedded=1)
            embeddings.upsert_book(nid, "en", _cut(a, ra, SECTIONS, ch_a), a)
    embeddings._conn(b).open_table(embeddings.TABLE).create_scalar_index("book_id")
    monkeypatch.setattr(chunk_text, "chunk_key", lambda c: "k")
    monkeypatch.setattr(chunk_text, "LOAD", lambda r, n: {"a": a, "b": b}[n])
    monkeypatch.setattr(chunk_text, "LOAD_HELD", lambda r: [a, b])
    return SimpleNamespace(root=root, a=a, b=b)


def _all(c) -> dict:
    out = {}
    for batch in embeddings._conn(c).open_table(embeddings.TABLE).to_lance().to_batches(columns=["id", "text"]):
        out.update(zip(batch.column("id").to_pylist(), batch.column("text").to_pylist()))
    return out


def test_the_dry_run_says_per_table_what_is_freed_and_the_peak_and_writes_nothing(held_reader):
    before = _all(held_reader.b)
    got = chunk_text.migrate(held_reader.root, "b", dry_run=True)
    assert got["writer"] == "a" and got["record"] == "would be written" and "unsized" not in got
    [t] = got["tables"]
    n1 = sum(1 for i in before if i.startswith("gutenberg:1:"))
    assert t["drop_rows"] == n1 and t["kept_text_bytes"] > 0 and t["freed_bytes"] > 0
    assert 0 < t["peak_extra_bytes"] <= t["disk_bytes"]
    assert _all(held_reader.b) == before and chunk_text.record(held_reader.root, "b") is None
    survey = chunk_text.survey(held_reader.root)
    assert survey["writers"] == {"a": "k"} and set(survey["readers"]) == {"b"}


def test_the_migration_drops_only_what_her_writer_holds_and_every_text_still_reads(held_reader):
    before = _all(held_reader.b)
    got = chunk_text.migrate(held_reader.root, "b", dry_run=False)
    [t] = got["tables"]
    assert t["fragments_rewritten"] > 0 and t["rows"] == len(before)
    after = _all(held_reader.b)
    assert {i for i, x in after.items() if x is None} == {i for i in before if i.startswith("gutenberg:1:")}
    assert {i: x for i, x in after.items() if x is not None} == {
        i: x for i, x in before.items() if not i.startswith("gutenberg:1:")}
    ds = embeddings._conn(held_reader.b).open_table(embeddings.TABLE).to_lance()
    assert chunk_text._dropped_fields(ds) == set(), "no fragment carries the dropped column's bytes"
    assert ds.list_indices(), "the index was remapped by the compaction, not lost"
    assert {i: r["text"] for b in (1, 2, 3) for i, r in embeddings.held_chunks(held_reader.b, [b]).of(b).items()} \
        == before
    assert not (held_reader.root / "b" / "state" / chunk_text.JOURNAL).exists()
    # again: nothing more to drop, nothing changes
    chunk_text.migrate(held_reader.root, "b", dry_run=False)
    assert _all(held_reader.b) == after


def test_a_migration_cut_short_is_finished_by_the_next_run(held_reader, monkeypatch):
    before = _all(held_reader.b)
    monkeypatch.setattr(chunk_text, "_compact", lambda ds, frags: (_ for _ in ()).throw(RuntimeError("killed")))
    with pytest.raises(RuntimeError):
        chunk_text.migrate(held_reader.root, "b", dry_run=False)
    assert chunk_text._steps(held_reader.root, "b"), "the journal says where it stopped"
    monkeypatch.undo()
    monkeypatch.setattr(chunk_text, "chunk_key", lambda c: "k")
    monkeypatch.setattr(chunk_text, "LOAD", lambda r, n: {"a": held_reader.a, "b": held_reader.b}[n])
    chunk_text.migrate(held_reader.root, "b", dry_run=False)
    assert {i for i, x in _all(held_reader.b).items() if x is None} == {
        i for i in before if i.startswith("gutenberg:1:")}


def test_restore_gives_her_texts_back_and_removes_her_record(held_reader):
    before = _all(held_reader.b)
    chunk_text.migrate(held_reader.root, "b", dry_run=False)
    assert chunk_text.restore(held_reader.root, "b", dry_run=True)["tables"][0]["null_rows"] > 0
    got = chunk_text.restore(held_reader.root, "b", dry_run=False)
    assert got["record"] == "removed" and _all(held_reader.b) == before
    assert chunk_text.depends(held_reader.root, "a", "forget") is None


def test_a_writer_without_source_hash_is_named_unsized_by_the_dry_run(held_reader):
    """The node, 2026-12-21: wikipedia's and gutenberg's tables predate the
    column, so none of their readers' texts matched and B2 counted 0 — the
    dry run names them instead of stating a size it cannot know."""
    ds = embeddings._conn(held_reader.a).open_table(embeddings.TABLE).to_lance()
    ds.drop_columns([embeddings.SOURCE_COLUMN])
    got = chunk_text.migrate(held_reader.root, "b", dry_run=True)
    assert got["freed_bytes"] == 0 and list(got["unsized"]) == ["a"]


def test_a_reader_without_a_writer_keeps_her_own_texts(held_reader, monkeypatch):
    monkeypatch.setattr(chunk_text, "LOAD_HELD", lambda r: [held_reader.b])
    assert "OWN" in chunk_text.migrate(held_reader.root, "b", dry_run=True)["own"]


# ---- the migration of a table in several fragments, cut short ----------------

def _own(nid: int) -> list:
    """A book's own sections: no text two books share (`chunk_hashes` names
    one holder per text, 06 §6.3)."""
    return [(t, f"Book {nid}. " + body) for t, body in SECTIONS]


@pytest.fixture
def fragmented(tmp_path, isolated_config, calls, monkeypatch):
    """`b` in six fragments (one write each), against `a`: books 1-2 TAKEN
    (NULL already), 3-4 embedded by her with the same record (dropped by the
    migration), 5 another record of hers (kept), 6 hers alone (kept)."""
    root = tmp_path / "collections"
    root.mkdir()
    a, b = _collection(root, "a"), _collection(root, "b")
    monkeypatch.setattr(chunk_text, "chunk_key", lambda c: "k")
    monkeypatch.setattr(chunk_text, "LOAD", lambda r, n: {"a": a, "b": b}[n])
    monkeypatch.setattr(chunk_text, "LOAD_HELD", lambda r: [a, b])
    for nid in range(1, 6):
        ra = _row(a, nid, CH1, embedded=1)
        embeddings.upsert_book(nid, "en", _cut(a, ra, _own(nid), CH1), a)
    con = db.connect(b)
    for nid in range(1, 7):
        ch, secs = (CH2, CHANGED) if nid == 5 else (CH1, _own(nid))
        rb = _row(b, nid, ch, embedded=1)
        taken = chunk_text.take(b, [rb]) if nid <= 2 else {}
        chunks = taken[rb["uid"]] if taken else _cut(b, rb, secs, ch)
        embeddings.upsert_book(nid, "en", chunks, b, lock_con=con)
    con.close()
    embeddings._conn(b).open_table(embeddings.TABLE).create_scalar_index("book_id")
    return SimpleNamespace(root=root, a=a, b=b)


def test_a_migration_of_many_fragments_cut_short_midway_is_finished_by_the_next_run(fragmented, monkeypatch):
    root, b = fragmented.root, fragmented.b
    ds = embeddings._conn(b).open_table(embeddings.TABLE).to_lance()
    assert len(ds.get_fragments()) >= 3
    before = _all(b)
    taken = {i for i, t in before.items() if t is None}
    assert taken and {i.split(":")[1] for i in taken} == {"1", "2"}
    texts = {i: r["text"] for n in range(1, 7) for i, r in embeddings.held_chunks(b, [n]).of(n).items()}
    real, done = chunk_text._compact, []

    def stopped(ds, frags):
        if done:
            raise RuntimeError("stopped midway")
        real(ds, frags)
        done.append(len(frags))
    monkeypatch.setattr(chunk_text, "_compact", stopped)
    with pytest.raises(RuntimeError, match="stopped midway"):
        chunk_text.migrate(root, "b", dry_run=False, batch_bytes=1)
    assert chunk_text._steps(root, "b") == {str(b.lance_dir): "rewriting"} and done == [1]
    survey = chunk_text.migrate(root, "b", dry_run=True)["tables"][0]
    assert survey["finishing_fragments"] >= 1 and survey["freed_bytes"] == 0, \
        "the dry run says what the cut run left, and counts nothing new"
    mid = embeddings._conn(b).open_table(embeddings.TABLE).to_lance()
    assert chunk_text._to_rewrite(mid), "fragments left to rewrite"
    assert {i: r["text"] for n in range(1, 7) for i, r in embeddings.held_chunks(b, [n]).of(n).items()} == texts, \
        "every text reads between two batches"
    monkeypatch.setattr(chunk_text, "_compact", real)
    got = chunk_text.migrate(root, "b", dry_run=False, batch_bytes=1)
    assert got["tables"][0]["fragments_rewritten"] >= 2
    after = _all(b)
    assert {i for i, t in after.items() if t is None} == {i for i in before if i.split(":")[1] in "1234"}
    assert {i: t for i, t in after.items() if t is not None} == {
        i: t for i, t in before.items() if i.split(":")[1] in "56"}
    ds = embeddings._conn(b).open_table(embeddings.TABLE).to_lance()
    assert chunk_text._dropped_fields(ds) == set() and ds.list_indices()
    assert {i: r["text"] for n in range(1, 7) for i, r in embeddings.held_chunks(b, [n]).of(n).items()} == texts
    assert reads.marked(b.lance_dir) and not (root / "b" / "state" / chunk_text.JOURNAL).exists()
    con = db.connect(b)
    named = dict(con.execute("SELECT chunk_id, text_hash FROM chunk_hashes").fetchall())
    con.close()
    assert {i: named.get(i) for i in after if after[i] is None} == {
        i: embeddings.chunk_text_hash(texts[i]) for i in after if after[i] is None}, \
        "every NULL text is named by its hash: taken ones at the take, migrated ones by the migration"
    got = chunk_text.restore(root, "b", dry_run=False)
    assert got["record"] == "removed" and not reads.marked(b.lance_dir)


def test_the_migration_adds_source_hashes_first_where_a_table_has_none(held_reader, monkeypatch):
    """`prepare`: a table written before `source_hash` gets the column by
    `hold vectors source-hashes` (app/hold/vector_sources.py) before any text
    is weighed, so the saving is real."""
    from app.hold import vector_sources
    ds = embeddings._conn(held_reader.b).open_table(embeddings.TABLE).to_lance()
    ds.drop_columns([embeddings.SOURCE_COLUMN])
    embeddings.forget(held_reader.b)
    seen = []
    monkeypatch.setattr(vector_sources, "survey", lambda root, name, local, con: {"tables": [], "rows": 0})

    def apply(root, name, local, con, *, state_dir, log=None, stop=None):
        seen.append(name)
        return {"added": 1}
    monkeypatch.setattr(vector_sources, "apply", apply)
    dry = chunk_text.migrate(held_reader.root, "b", dry_run=True)
    assert "source_hashes" in dry["prepare"] and not seen
    assert "no source_hash" in dry["tables"][0]["says"]
    got = chunk_text.migrate(held_reader.root, "b", dry_run=False)
    assert seen == ["b"] and got["prepare"] == {"added": 1}
    ds = embeddings._conn(held_reader.b).open_table(embeddings.TABLE).to_lance()
    ds.add_columns({embeddings.SOURCE_COLUMN: "CAST(NULL AS BINARY)"})
    embeddings.forget(held_reader.b)
    assert chunk_text.prepare(held_reader.root, "b", held_reader.b) is None, "a table with the column: nothing"


# ---- every reader of the column is routed -------------------------------------

#: the modules that read the vector table's `text` column, each through
#: app/engines/chunk_text.py (or a read in embeddings that is)
ROUTED = {
    "app/engines/embeddings.py", "app/ask/reader.py", "app/bundles/verify_on_use.py",
    "app/bundles/genesis.py", "app/hold/truncate.py", "app/hold/chunk_text.py",
}
#: what reads the column and needs no resolving, with why
UNROUTED = {
    "app/store/vector_rewrite.py": "a byte copy compared with its source: a NULL is a NULL in both",
    "app/hold/carry.py": "its scan goes through embeddings.scan_columns, which resolves",
    "tools/medcpt_text_compare.py": "through embeddings.scan_columns, which resolves",
    "tools/encoder_bakeoff.py": "a measurement on a collection's own texts (a writer's; a reader is not measured)",
    "tools/legal_pilot.py": "copies a table for a stand-in search; embeddings.search resolves the hits",
    "tools/measure/wikidata_encoder_ab.py": "a measurement on wikidata's own table, which reads no one's texts",
}
READ = re.compile(r"""(select\(\[[^\]]*["']text["']|columns=[\[\(][^\]\)]*["']text["']|scan_columns\([^)]*["']text["']"""
                  r"""|_SAME_COLUMNS = \([^)]*"text")""")


def test_every_reader_of_the_text_column_goes_through_the_one_read():
    found = set()
    for top in ("app", "tools"):
        for p in (ROOT / top).rglob("*.py"):
            rel = p.relative_to(ROOT).as_posix()
            if "/plugins/" in rel or "/lexicon/" in rel:
                continue
            if READ.search(p.read_text(encoding="utf-8")):
                found.add(rel)
    assert found - ROUTED - set(UNROUTED) == set(), "route these through app/engines/chunk_text.py"
    for rel in ROUTED:
        assert "chunk_text" in (ROOT / rel).read_text(encoding="utf-8"), rel


def test_a_rewrite_never_puts_indexed_and_unindexed_fragments_in_one_compaction(fragmented):
    """The node, 2026-12-21 23:04Z, eurlex5-nemo-1024: fragments appended after
    the last index build sat in one rewrite group with indexed ones, and Lance
    refused the commit ("a split of indexed and non-indexed data"). Each
    compaction now holds fragments of one index coverage."""
    root, b = fragmented.root, fragmented.b
    con = db.connect(b)
    rb = _row(b, 7, CH1, embedded=1)
    embeddings.upsert_book(7, "en", _cut(b, rb, _own(7), CH1), b, lock_con=con)
    con.close()
    ds = embeddings._conn(b).open_table(embeddings.TABLE).to_lance()
    cover = chunk_text._coverage(ds)
    frags = [f.fragment_id for f in ds.get_fragments()]
    assert any(f in cover for f in frags) and any(f not in cover for f in frags), "indexed and appended both"
    texts = {i: r["text"] for n in range(1, 8) for i, r in embeddings.held_chunks(b, [n]).of(n).items()}
    got = chunk_text.migrate(root, "b", dry_run=False, batch_bytes=1 << 40)
    assert got["tables"][0]["fragments_rewritten"] >= 2
    ds = embeddings._conn(b).open_table(embeddings.TABLE).to_lance()
    assert chunk_text._dropped_fields(ds) == set() and ds.describe_indices()
    assert {i: r["text"] for n in range(1, 8) for i, r in embeddings.held_chunks(b, [n]).of(n).items()} == texts
