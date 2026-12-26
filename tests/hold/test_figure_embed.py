"""tests/hold/test_figure_embed.py — figure embeddings step 5
(docs/notes/figure-embeddings.md D2, D3, D8): the figure side of a recipe,
the client carrying a figure, the CPU reference's key for the figures role,
the `figures` table, and the pass that fills it (app/hold/figure_embed.py).
"""
import hashlib
import inspect
import io
import signal
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from app.hold.codex import CodexError

from app.engines import collections as collections_mod, embeddings
from app.store import figure_vectors as fv
from app.hold import cpu_reference as files, describer, figure_embed as fe, figures as figs_mod
from app.vega import tag as vtag

DIM = 8


def _png(w: int, h: int, colour=(200, 30, 30)) -> bytes:
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (w, h), colour).save(out, format="PNG")
    return out.getvalue()


def _recipe(**kw):
    base = dict(url="http://localai:8080", api="vega", model="vega-nemo", dtype="f16", ctx=8191,
                query_model="vega-nemo", document_instruction="passage: ", cut="tokens")
    base.update(kw)
    return collections_mod.EmbedRecipe(**base)


# ---- the recipe's figure side ----------------------------------------------------

def test_the_figure_model_is_determined_from_the_encoder_name():
    r = _recipe()
    assert embeddings.figures_model_of(r) == "vega-nemo-figures"
    side = embeddings.figures_side(r)
    assert side.model == side.query_model == side.figures_model == "vega-nemo-figures"
    assert side.query_url is None and side.batch == 1 and side.concurrency == embeddings.FIGURES_LANES
    # the document side's function: its instruction and its cut
    assert side.document_instruction == "passage: " and side.cut == "tokens"
    assert embeddings.figures_side(side).model == "vega-nemo-figures"     # not -figures-figures


def test_the_file_may_name_the_figure_model():
    r = collections_mod.parse_recipe({"url": "http://localai:8080", "api": "vega",
                                      "embed_model": "a", "query_model": "a",
                                      "figures_model": "a-with-projector"}, where="t")
    assert r.figures_model == "a-with-projector"
    assert embeddings.figures_side(r).model == "a-with-projector"
    # a stated batch is the file's, for the figure side too
    r2 = collections_mod.parse_recipe({"url": "http://x", "api": "vega", "embed_model": "a",
                                       "query_model": "a", "batch": 4}, where="t")
    assert embeddings.figures_side(r2).batch == 4


@pytest.mark.parametrize("value", ["", 3])
def test_a_figure_model_that_names_nothing_is_refused(value):
    with pytest.raises(collections_mod.ModelKeys):
        collections_mod.parse_recipe({"url": "http://x", "embed_model": "a", "query_model": "a",
                                      "figures_model": value}, where="t")


def test_a_figure_model_beside_a_url_that_names_one_model_is_refused():
    with pytest.raises(collections_mod.ModelKeys, match="names one model"):
        collections_mod.parse_recipe({"url": "http://n:1/upstream/a", "embed_model": "a",
                                      "query_model": "a", "figures_model": "a-figures"}, where="t")


# ---- the client --------------------------------------------------------------------

def test_a_figure_is_never_cut_and_counts_its_text_only():
    img = vtag.Image(text="passage: ", png=_png(4, 4))
    assert embeddings._flat(img) == "passage: "
    assert embeddings._cut(img, 1) is img


def test_a_figure_goes_through_vega_only():
    r = _recipe(api="openai", cut="characters")
    with pytest.raises(embeddings.EndpointMisconfigured, match="through VeGa"):
        embeddings._embed_batch([vtag.Image(text="", png=_png(4, 4))], 5, r)


def test_embed_figures_takes_figures_only():
    with pytest.raises(embeddings.InputFormError):
        embeddings.embed_figures(["text"], recipe=_recipe())


def test_embed_figures_puts_the_document_instruction_before_each(monkeypatch):
    sent = []

    def send(texts, timeout, recipe, *, runs=None, raw=False):
        sent.extend(texts)
        return [[1.0] + [0.0] * (DIM - 1) for _ in texts]
    monkeypatch.setattr(embeddings, "_send_texts", send)
    png = _png(4, 4)
    got = embeddings.embed_figures([vtag.Image(text="", png=png)],
                                   recipe=embeddings.figures_side(_recipe()))
    assert len(got) == 1
    assert sent == [vtag.Image(text="passage: ", png=png)]


# ---- the CPU reference's key ---------------------------------------------------------

def test_the_text_keys_do_not_move_and_the_figure_key_names_its_preparation():
    before = files.node_key(weights="sha256:w", set_id="sha256:s", ctx=8191,
                            instruction="passage: ", role="document", cut="tokens")
    assert "input" not in before
    from app.rage import reference as rage_reference
    space = SimpleNamespace(
        calibration=SimpleNamespace(set="sha256:text"), ctx=8191, cut="tokens",
        document_instruction="passage: ", query=SimpleNamespace(instruction="query: "),
        figures=SimpleNamespace(calibration={"set": "sha256:figs", "vectors": "sha256:v"},
                                input={"max_side": 1120, "format": "png", "resizer": "pillow-x"}))
    codex = SimpleNamespace(space=space)
    doc = rage_reference.key(codex, "document", "sha256:w")
    fig = rage_reference.key(codex, "figures", "sha256:wf")
    assert doc == files.node_key(weights="sha256:w", set_id="sha256:text", ctx=8191,
                                 instruction="passage: ", role="document", cut="tokens")
    assert fig["set"] == "sha256:figs" and fig["instruction"] == "passage: "
    assert fig["input"]["max_side"] == 1120 and fig["role"] == "figures"
    smaller = dict(space.figures.input, max_side=560)
    codex2 = SimpleNamespace(space=SimpleNamespace(**{**vars(space), "figures": SimpleNamespace(
        calibration=space.figures.calibration, input=smaller)}))
    assert rage_reference.key(codex2, "figures", "sha256:wf") != fig


# ---- the `figures` table -------------------------------------------------------------

def _collection(tmp_path: Path):
    return SimpleNamespace(name="t", lance_dir=tmp_path / "lance")


def _row(uid: str, seq: int, sha: str = "aa", v=None):
    return {"id": fv.figure_id(uid, seq), "book_id": int(uid.split(":")[1]), "seq": seq,
            "figure": sha, "chunk": f"{uid}:0:1", "vector": v or [float(seq + 1)] + [0.0] * (DIM - 1),
            embeddings.SOURCE_COLUMN: None}


def test_the_table_is_written_read_replaced_and_dropped(tmp_path):
    c = _collection(tmp_path)
    assert fv.held(c) == {} and fv.count(c) == 0
    fv.write(c, [_row("g:1", 0), _row("g:1", 2), _row("g:2", 0)], dim=DIM, dtype="f16")
    assert fv.held(c) == {"g:1:f0": ("aa", None), "g:1:f2": ("aa", None), "g:2:f0": ("aa", None)}
    # delete-then-insert on the id: the row is replaced, not doubled
    fv.write(c, [dict(_row("g:1", 2, "bb"), **{embeddings.SOURCE_COLUMN: b"\x01" * 16})],
             dim=DIM, dtype="f16", replace=["g:1:f2"])
    assert fv.held(c)["g:1:f2"] == ("bb", "01" * 16) and fv.count(c) == 3
    assert fv.drop(c, ["g:2:f0"]) == 1
    assert set(fv.held(c)) == {"g:1:f0", "g:1:f2"}
    hits = fv.search(c, [1.0] + [0.0] * (DIM - 1), limit=1)
    assert hits[0]["id"] == "g:1:f0" and hits[0]["book_id"] == 1 and hits[0]["chunk"] == "g:1:0:1"
    # the prefilter (05 §5.2) and the kept vectors of a moved row
    assert [h["id"] for h in fv.search(c, [1.0] + [0.0] * (DIM - 1), limit=5, book_ids=[9])] == []
    kept = fv.vectors_of(c, ["g:1:f2", "g:9:f0"])
    assert set(kept) == {"g:1:f2"} and kept["g:1:f2"][0] == 3.0


def test_a_row_of_another_width_or_id_is_refused(tmp_path):
    c = _collection(tmp_path)
    with pytest.raises(fv.FigureVectorsError):
        fv.write(c, [_row("g:1", 0, v=[1.0])], dim=DIM, dtype="f16")
    with pytest.raises(fv.FigureVectorsError):
        fv.write(c, [dict(_row("g:1", 0), id="g:1:7")], dim=DIM, dtype="f16")
    with pytest.raises(fv.FigureVectorsError):
        fv._quoted(["g:1:f0' OR 1=1 --"])


# ---- the pass --------------------------------------------------------------------------

class _Codex:
    def __init__(self, max_side=64):
        self.space = SimpleNamespace(
            dim=DIM, dtype="f16",
            figures=SimpleNamespace(input={"max_side": max_side, "format": "png",
                                           "resizer": describer.resizer_name()}))


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


@pytest.fixture
def part(tmp_path):
    red, blue, green = _png(80, 40), _png(30, 30, (0, 0, 200)), _png(10, 10, (0, 200, 0))
    bad = b"not an image at all"
    container = tmp_path / "00000.fig.zst"
    figs_mod.write_container(container, {_sha(x): x for x in (red, blue, green, bad)})
    records = [
        {"uid": "g:1", "native_id": 1, "content_hash": "ab" * 16, "figures": [
            {"hash": "sha256:" + _sha(red), "seq": 0, "carried": True},
            {"hash": "sha256:" + _sha(red), "seq": 1, "carried": True},       # the same bytes again
            {"hash": "sha256:" + _sha(blue), "seq": 2, "carried": False},     # not carried here
            {"hash": "sha256:" + _sha(green), "seq": 3, "carried": True}]},   # a smaller rendition
        {"uid": "g:2", "native_id": 2, "content_hash": "cd" * 16, "figures": [
            {"hash": "sha256:" + _sha(blue), "seq": 0, "carried": True},
            {"hash": "sha256:" + _sha(bad), "seq": 1, "carried": True}]},
        {"uid": "g:3", "native_id": 3, "content_hash": "ef" * 16},
    ]
    return SimpleNamespace(records=records, container=container, red=red, blue=blue, bad=bad,
                           slice="all", n=0)


def _figures_for(p, placed=None):
    def place(rec):
        if placed is not None:
            placed.append(rec["uid"])
        # g:1 carries a marker for its figure 0 in chunk 3; g:2's figures are placed nowhere
        return ({0: f"{rec['uid']}:3:1"} if rec["uid"] == "g:1" else {}), f"{rec['uid']}:0:1"
    return lambda _s, held: fe.figures_of(p.records, p.container, renditions=lambda rec: (
        {3} if rec["uid"] == "g:1" else set()), place=place, held=held)


class _Store:
    def __init__(self):
        self.rows: dict[str, dict] = {}
        self.writes: list[tuple[list[str], list[str]]] = []

    def held(self):
        return {i: (r["figure"], (r[embeddings.SOURCE_COLUMN] or b"").hex() or None)
                for i, r in self.rows.items()}

    def kept(self, ids):
        return {i: self.rows[i]["vector"] for i in ids if i in self.rows}

    def write(self, rows, replace):
        self.writes.append(([r["id"] for r in rows], list(replace)))
        for i in replace:
            self.rows.pop(i, None)
        for r in rows:
            self.rows[r["id"]] = r

    def drop(self, ids):
        for i in ids:
            self.rows.pop(i, None)


def _embed(asked):
    def embed(images):
        assert all(isinstance(i, vtag.Image) and i.text == "" for i in images)
        asked.extend(images)
        return [[float(len(i.png))] + [0.0] * (DIM - 1) for i in images]
    return embed


def test_the_pass_embeds_each_carried_picture_once_and_faults_what_does_not_decode(part):
    store, asked, guarded, faults = _Store(), [], [], {}
    out = fe.build(_Codex(), parts=[part], figures_for=_figures_for(part), held=store.held(),
                   embed=_embed(asked), write=store.write, drop=store.drop, faults=faults,
                   before_write=lambda: guarded.append(1), threads=2)
    # g:1 f0 (f1 is the same bytes, f2 not carried, f3 a rendition); g:2 f0; g:2 f1 faulted
    assert set(store.rows) == {"g:1:f0", "g:2:f0"}
    assert out.written == 2 and out.seen == 3 and out.faulted == 1 and guarded
    assert faults["g:2:f1"]["figure"] == _sha(part.bad)
    # what the run was given is the prepared figure: the rule's size, as PNG
    from PIL import Image
    sizes = sorted(Image.open(io.BytesIO(i.png)).size for i in asked)
    assert sizes == [(30, 30), (64, 32)]
    row = store.rows["g:1:f0"]
    assert row["book_id"] == 1 and row["seq"] == 0 and row["figure"] == _sha(part.red)
    assert row[embeddings.SOURCE_COLUMN] == bytes.fromhex("ab" * 16)
    # placed: g:1's figure 0 by its marker's chunk, g:2's by the record's first chunk
    assert row["chunk"] == "g:1:3:1" and store.rows["g:2:f0"]["chunk"] == "g:2:0:1"


def test_a_second_pass_asks_nothing_places_nothing_and_an_old_fault_stays_skipped(part):
    store, faults = _Store(), {}
    fe.build(_Codex(), parts=[part], figures_for=_figures_for(part), held=store.held(),
             embed=_embed([]), write=store.write, drop=store.drop, faults=faults)
    asked, placed = [], []
    out = fe.build(_Codex(), parts=[part], figures_for=_figures_for(part, placed), held=store.held(),
                   embed=_embed(asked), write=store.write, drop=store.drop, faults=faults)
    assert asked == [] and out.written == 0 and out.skipped_faults == 1 and out.nothing_to_do
    # g:1 held as it is: not cut again; g:2 still has its faulted figure to try
    assert placed == ["g:2"]


def test_a_changed_record_with_the_same_figure_moves_its_row_and_keeps_its_vector(part):
    store = _Store()
    fe.build(_Codex(), parts=[part], figures_for=_figures_for(part), held=store.held(),
             embed=_embed([]), write=store.write, drop=store.drop, kept=store.kept)
    before = store.rows["g:1:f0"]["vector"]
    part.records[0]["content_hash"] = "11" * 16          # its text changed, its picture did not
    asked = []
    out = fe.build(_Codex(), parts=[part], figures_for=_figures_for(part), held=store.held(),
                   embed=_embed(asked), write=store.write, drop=store.drop, kept=store.kept)
    assert asked == [] and out.moved == 1 and out.written == 0 and not out.nothing_to_do
    row = store.rows["g:1:f0"]
    assert row["vector"] == before and row[embeddings.SOURCE_COLUMN] == bytes.fromhex("11" * 16)
    assert store.writes[-1] == (["g:1:f0"], ["g:1:f0"])


def test_a_changed_figure_is_replaced_and_a_vanished_one_dropped(part):
    store = _Store()
    fe.build(_Codex(), parts=[part], figures_for=_figures_for(part), held=store.held(),
             embed=_embed([]), write=store.write, drop=store.drop)
    # g:1's picture changes; g:2 loses its figures
    other = _png(50, 20, (9, 9, 9))
    figs_mod.write_container(part.container, {_sha(x): x for x in (other, part.blue, part.bad)})
    part.records[0]["figures"] = [{"hash": "sha256:" + _sha(other), "seq": 0, "carried": True}]
    part.records[1]["figures"] = []
    out = fe.build(_Codex(), parts=[part], figures_for=_figures_for(part), held=store.held(),
                   embed=_embed([]), write=store.write, drop=store.drop)
    assert out.replaced == 1 and out.dropped == 1
    assert store.rows["g:1:f0"]["figure"] == _sha(other) and "g:2:f0" not in store.rows
    assert store.writes[-1] == (["g:1:f0"], ["g:1:f0"])        # delete-then-insert on the id


def test_a_stop_writes_what_was_answered_and_says_interrupted(part):
    store, stop = _Store(), threading.Event()

    def embed(images):
        stop.set()                              # the signal lands during the request
        return _embed([])(images)
    out = fe.build(_Codex(), parts=[part], figures_for=_figures_for(part), held=store.held(),
                   embed=embed, write=store.write, drop=store.drop, stop=stop, threads=1)
    assert out.interrupted and out.written == 1 and len(store.rows) == 1


def test_a_refusing_guard_writes_nothing(part):
    store = _Store()

    def guard():
        raise RuntimeError("run not validated")
    with pytest.raises(RuntimeError):
        fe.build(_Codex(), parts=[part], figures_for=_figures_for(part), held=store.held(),
                 embed=_embed([]), write=store.write, drop=store.drop, before_write=guard)
    assert store.rows == {}


def test_a_dry_run_asks_and_writes_nothing(part):
    store, asked = _Store(), []
    out = fe.build(_Codex(), parts=[part], figures_for=_figures_for(part), held=store.held(),
                   embed=_embed(asked), write=store.write, drop=store.drop, dry_run=True)
    assert asked == [] and store.rows == {} and out.seen == 3
    # München, 2026-12-17: every dry run said "0 would embed"; it counts what a real pass asks
    real_store, real_asked = _Store(), []
    real = fe.build(_Codex(), parts=[part], figures_for=_figures_for(part), held=real_store.held(),
                    embed=_embed(real_asked), write=real_store.write, drop=real_store.drop)
    assert out.would_embed == real.written + real.faulted == 3 and out.written == 0


def test_the_next_group_is_prepared_while_this_one_is_asked(part, monkeypatch):
    """München, 2026-12-17: prepare and request alternated with the card ~95 % idle."""
    calls, second = [], threading.Event()
    real_prepare = describer.prepare_by_rule

    def counting(raw, rule):
        calls.append(1)
        if len(calls) >= 2:
            second.set()
        return real_prepare(raw, rule)
    monkeypatch.setattr(describer, "prepare_by_rule", counting)
    overlapped, asked = [], []
    inner = _embed(asked)

    def embed(images):
        if not overlapped:
            overlapped.append(second.wait(timeout=5))
        return inner(images)
    store = _Store()
    out = fe.build(_Codex(), parts=[part], figures_for=_figures_for(part), held=store.held(),
                   embed=embed, write=store.write, drop=store.drop, threads=1)
    assert overlapped == [True], "the second figure was prepared only after the first answer"
    # the same rows as the sequential pass: order and content unchanged
    seq_store = _Store()
    fe.build(_Codex(), parts=[part], figures_for=_figures_for(part), held=seq_store.held(),
             embed=_embed([]), write=seq_store.write, drop=seq_store.drop, threads=3)
    assert {i: r["vector"] for i, r in store.rows.items()} == \
        {i: r["vector"] for i, r in seq_store.rows.items()}
    assert out.written == len(store.rows)


def test_a_space_without_figures_or_another_resizer_is_refused():
    with pytest.raises(fe.FigureEmbedRefused, match="embeds no figures"):
        fe.rule_of(SimpleNamespace(space=SimpleNamespace(figures=None)))
    codex = _Codex()
    codex.space.figures.input["resizer"] = "pillow-0.0/lanczos"
    with pytest.raises(fe.FigureEmbedRefused, match="other pixels"):
        fe.rule_of(codex)


def test_faults_survive_on_disk(tmp_path):
    fe.write_faults(tmp_path, "c", {"g:1:f0": {"figure": "aa", "why": "x"}})
    assert fe.read_faults(tmp_path, "c") == {"g:1:f0": {"figure": "aa", "why": "x"}}
    assert fe.read_faults(tmp_path, "other") == {}


def test_the_id_names_its_book():
    assert fe.book_of("gutenberg:1342:f7") == 1342


# ---- the run checker's figures role ------------------------------------------------------

def test_the_checker_reads_the_figure_reference_and_the_figure_set(tmp_path):
    from app.engines import run_check
    from app.hold import calibration as cal, embedder as emb
    from tests.hold.test_calibration_figures import created
    codex, _ = created(tmp_path)
    ref = run_check.reference(tmp_path, "gutenberg", codex, "figures")
    assert len(ref) == cal.IMAGE_SIZE
    raws = run_check.calibration_items(tmp_path, "gutenberg", codex, "figures")
    assert raws == cal.load_images()[1]
    items = emb.gate_texts(codex, "figures", raws)
    assert all(isinstance(i, vtag.Image) and i.text == "" for i in items)
    # the text roles are what they were
    assert len(run_check.reference(tmp_path, "gutenberg", codex, "document")) == 512


def test_the_recheck_of_a_figure_statement_sends_the_prepared_figures(tmp_path):
    from app.engines import run_check
    from app.hold import embedder as emb, runs as hold_runs
    from tests.hold.test_calibration_figures import created
    codex, _ = created(tmp_path)
    ref = run_check.reference(tmp_path, "gutenberg", codex, "figures")
    items = emb.gate_texts(codex, "figures", None)
    by_png = {i.png: ref[k] for k, i in enumerate(items)}
    sampled = list(range(codex.space.calibration.n))
    ok, passed, median = hold_runs.recheck(
        codex, {"sampled": sampled}, reference=ref, role="figures",
        embed=lambda asked: [by_png[i.png] for i in asked])
    assert ok and passed == len(sampled) and median > 0.999


def test_the_table_is_compacted_by_the_vector_layer(tmp_path):
    c = _collection(tmp_path)
    for k in range(3):
        fv.write(c, [_row(f"g:{k + 1}", 0)], dim=DIM, dtype="f32")
    got = fv.compact(c)
    assert got["compacted"] and got["rows"] == 3
    assert fv.count(c) == 3 and set(fv.held(c)) == {"g:1:f0", "g:2:f0", "g:3:f0"}


def test_the_placer_names_each_marker_s_chunk_by_the_ask_s_rule_and_the_first_chunk_otherwise():
    """D6: a figure hit reads the chunk that places it. The placer cuts the
    record by its layer and places markers by app/ask/figures.py's own rule,
    so the stage and a result's plates agree chunk for chunk."""
    from app.format import layers
    from app.ask import figures as F
    from app.hold.codex import Chunker, Layer
    collection = SimpleNamespace(
        name="t", layers=(Layer(Chunker("fixed", 1, {"tokens": 12, "overlap": 4}), "default"),))
    text = ("Opening words here.\n\n[Illustration: The frontispiece]\n\nMore words follow in the first "
            "chapter.\n\n[Illustration: A map]\n\nClosing words.\n\n[Illustration]\n\nThe end.")
    rec = {"uid": "g:10", "native_id": "10", "lang": "en", "title": "A Book",
           "sections": [["I", text]],
           "figures": [{"hash": "sha256:" + "aa" * 32, "seq": 0, "carried": True},
                       {"hash": "sha256:" + "bb" * 32, "seq": 1, "carried": True},
                       {"hash": "sha256:" + "cc" * 32, "seq": 2, "carried": True},
                       {"hash": "sha256:" + "dd" * 32, "seq": 3, "carried": True}]}  # no marker
    at, first = fe.placer(collection)(rec)
    chunks = sorted(layers.chunks_for_document(collection, {"uid": "g:10", "native_id": "10", "lang": "en"},
                                               F._sections(rec), title="A Book"), key=lambda c: c["seq"])
    per_seq = F._seq_indices(collection, rec, F._sections(rec))
    want = {}
    for c in chunks:
        for i in per_seq[c["seq"]]:
            want.setdefault(i, c["id"])
    assert len(chunks) > 2 and at == want and set(at) == {0, 1, 2}
    assert first == chunks[0]["id"]
    figs, books = fe.figures_of([rec], Path("unused"), place=fe.placer(collection))
    assert books == {10} and [f.chunk for f in figs] == [want[0], want[1], want[2], first]


# ---- a missing container stops the pass and faults nothing (München, 2026-12-17) ------
# louvre's re-creation held no figures/: 36,635 FileNotFoundError were kept as faults, which every
# later pass would skip while the figures' bytes stayed the same.

def test_a_missing_container_stops_the_pass_and_faults_no_figure(part):
    store, faults, asked = _Store(), {}, []
    part.container.unlink()
    with pytest.raises(CodexError, match="00000.fig.zst, which this SHARD does not hold"):
        fe.build(_Codex(), parts=[part], figures_for=_figures_for(part), held=store.held(),
                 embed=_embed(asked), write=store.write, drop=store.drop, faults=faults)
    assert faults == {} and asked == [] and not store.rows


def test_a_fault_kept_for_a_missing_container_is_asked_again_once_it_is_back(part):
    store, faults, asked = _Store(), {}, []
    faults["g:1:f0"] = {"figure": _sha(part.red),
                        "why": f"FileNotFoundError: [Errno 2] No such file or directory: '{part.container}'"}
    out = fe.build(_Codex(), parts=[part], figures_for=_figures_for(part), held=store.held(),
                   embed=_embed(asked), write=store.write, drop=store.drop, faults=faults)
    assert "g:1:f0" in store.rows and "g:1:f0" not in faults and out.skipped_faults == 0


# ---- lanes: figure requests in flight at once (operator, 2026-12-17, "A") ----------

def test_the_figure_side_asks_three_at_once_unless_the_file_says_otherwise():
    side = embeddings.figures_side(_recipe())
    assert side.concurrency == embeddings.FIGURES_LANES == 3
    assert side.spends == "gpu", "its lanes say nothing of the device"
    assert _recipe().concurrency == 1, "the document side keeps its own"
    two = collections_mod.parse_recipe({"url": "http://localai:8080", "api": "vega",
                                        "embed_model": "vega-nemo", "query_model": "vega-nemo", "figures_concurrency": 2},
                                       where="t")
    assert embeddings.figures_side(two).concurrency == 2
    for bad in (0, "3", True):
        with pytest.raises(ValueError, match="figures_concurrency"):
            collections_mod.parse_recipe({"url": "http://localai:8080", "api": "vega",
                                          "embed_model": "vega-nemo", "query_model": "vega-nemo", "figures_concurrency": bad},
                                         where="t")


def test_the_gate_measures_the_figure_side_at_its_lanes():
    from app.engines import run_check
    got = run_check.contributing(embeddings.figures_side(_recipe()))
    assert got is not None and got["lanes"] == 3


def test_three_groups_are_asked_at_once_and_written_in_their_order(tmp_path):
    from PIL import Image as PILImage
    pngs = []
    for k in range(7):
        buf = io.BytesIO()
        PILImage.new("RGB", (10 + k, 10), (k * 30, 0, 0)).save(buf, format="PNG")
        pngs.append(buf.getvalue())
    container = tmp_path / "00000.fig.zst"
    figs_mod.write_container(container, {_sha(x): x for x in pngs})
    records = [{"uid": f"g:{k}", "native_id": k, "content_hash": "ab" * 16, "figures": [
        {"hash": "sha256:" + _sha(x), "seq": 0, "carried": True}]} for k, x in enumerate(pngs)]
    p = SimpleNamespace(slice="all", n=0, records=records, container=container)
    figures_for = lambda _s, held: fe.figures_of(records, container, renditions=lambda r: set(),  # noqa: E731
                                                 place=lambda r: ({}, f"{r['uid']}:0:1"), held=held)
    lock, in_flight, peak, three = threading.Lock(), [0], [0], threading.Event()

    def embed(images):
        with lock:
            in_flight[0] += 1
            peak[0] = max(peak[0], in_flight[0])
            if in_flight[0] >= 3:
                three.set()
        three.wait(timeout=5)
        with lock:
            in_flight[0] -= 1
        return [[float(len(i.png))] + [0.0] * (DIM - 1) for i in images]
    guards, store = [], _Store()
    out = fe.build(_Codex(), parts=[p], figures_for=figures_for, held=store.held(), embed=embed,
                   write=store.write, drop=store.drop, before_write=lambda: guards.append(1),
                   threads=1, lanes=3)
    assert peak[0] == 3, f"at most {peak[0]} asked at once"
    assert out.written == 7 and len(guards) == 7
    one = _Store()
    fe.build(_Codex(), parts=[p], figures_for=figures_for, held=one.held(),
             embed=_embed([]), write=one.write, drop=one.drop, threads=1, lanes=1)
    assert [i for w in store.writes for i in w[0]] == [i for w in one.writes for i in w[0]]
    assert {i: r["vector"] for i, r in store.rows.items()} == {i: r["vector"] for i, r in one.rows.items()}


# ---- the part cursor (operator, 2026-12-24: "Implement a cursor: avoid repetitive operations
# if the cost is small (i.e. implementing a cursor), anyway a rescan can be manually triggered") --

def _part_of(p, n, records_root="r1", root="p1"):
    return SimpleNamespace(records=p.records, container=p.container, slice="all", n=n,
                           records_root=records_root, root=root)


def _cursored(part, store, done, *, figures_for=None, asked=None, faults=None, parts=None):
    held = fe.HeldDigest(store.held())
    saved = []
    out = fe.build(_Codex(), parts=parts or [part], figures_for=figures_for or _figures_for(part),
                   held=held, embed=_embed([] if asked is None else asked), write=store.write,
                   drop=store.drop, faults={} if faults is None else faults, done=done,
                   on_checkpoint=lambda: saved.append((dict(done), held.digest())))
    return out, held, saved


def test_a_finished_part_is_not_read_again_while_its_content_and_the_table_are_the_same(part):
    p = _part_of(part, 1)
    store, done, faults = _Store(), {}, {}
    out, held, saved = _cursored(p, store, done, faults=faults)
    assert out.written == 2 and done["all/00001"] == {"id": "r1:p1", "figures": 3, "faults": 1}
    assert saved and saved[-1][1] == fe.HeldDigest(store.held()).digest(), \
        "the cursor is written beside the digest of the table as committed"
    placed = []
    out, _, _ = _cursored(p, store, done, figures_for=_figures_for(part, placed), faults=faults)
    assert placed == [] and out.from_cursor == 1, "not read: not even its records"
    assert out.seen == 3 and out.skipped_faults == 1, "its counts come from the cursor"
    # its content changed: read again
    p2 = _part_of(part, 1, records_root="r2")
    out, _, _ = _cursored(p2, store, done, figures_for=_figures_for(part, placed), faults=faults)
    assert out.from_cursor == 0 and placed


def test_the_cursor_stands_for_nothing_when_the_table_or_the_rule_changed(tmp_path, part):
    store, done = _Store(), {}
    _, held, _ = _cursored(_part_of(part, 1), store, done)
    rule = fe.rule_identity(_Codex())
    fe.write_cursor(tmp_path, "t", rule=rule, held=held.digest(), parts=done)
    assert fe.read_cursor(tmp_path, "t", rule=rule, held=held.digest()) == (done, None)
    store.rows.pop("g:1:f0")                                  # a row gone by another hand
    other = fe.HeldDigest(store.held()).digest()
    got, why = fe.read_cursor(tmp_path, "t", rule=rule, held=other)
    assert got == {} and "table changed" in why
    got, why = fe.read_cursor(tmp_path, "t", rule=fe.rule_identity(_Codex(max_side=32)), held=held.digest())
    assert got == {} and "rule changed" in why
    assert fe.read_cursor(tmp_path, "nobody", rule=rule, held=held.digest()) == ({}, "no cursor yet")


def test_the_digest_follows_every_change_by_its_entries_alone():
    a = fe.HeldDigest({"s:1:f0": ("aa", None), "s:2:f0": ("bb", "cc")})
    b = fe.HeldDigest({"s:2:f0": ("bb", "cc")})
    b["s:1:f0"] = ("zz", None)
    assert a.digest() != b.digest()
    b["s:1:f0"] = ("aa", None)
    assert a.digest() == b.digest(), "order and history do not count, content does"
    b.pop("s:2:f0"); a.pop("s:2:f0")
    assert a.digest() == b.digest() and a.of_books({2}) == [] and a.of_books({1}) == ["s:1:f0"]
    assert b.pop("none", None) is None
    with pytest.raises(KeyError):
        b.pop("none")


def test_an_interrupted_part_is_not_entered_and_a_dry_run_writes_no_cursor(part):
    store, done = _Store(), {}

    class _Stop:
        def __init__(self):
            self.n = 0

        def is_set(self):
            self.n += 1
            return self.n > 1                                  # the part is entered, then stopped
    held = fe.HeldDigest(store.held())
    out = fe.build(_Codex(), parts=[_part_of(part, 1)], figures_for=_figures_for(part), held=held,
                   embed=_embed([]), write=store.write, drop=store.drop, faults={}, done=done,
                   stop=_Stop(), threads=1)
    assert out.interrupted and done == {}
    saved = []
    fe.build(_Codex(), parts=[_part_of(part, 1)], figures_for=_figures_for(part),
             held=fe.HeldDigest(store.held()), embed=_embed([]), write=store.write, drop=store.drop,
             faults={}, done=done, on_checkpoint=lambda: saved.append(1), dry_run=True)
    assert done == {} and saved == []


def test_a_part_whose_container_fault_is_asked_again_is_not_done(part):
    store, done = _Store(), {}
    faults = {"g:2:f1": {"figure": _sha(part.bad), "why": "FileNotFoundError: gone"}}
    _cursored(_part_of(part, 1), store, done, faults=faults)
    # asked again (a kept container fault is never skipped); it faults as bytes now
    assert faults["g:2:f1"]["why"].startswith("FileNotFoundError") is False
    assert "all/00001" in done
    faults2 = {"g:2:f1": {"figure": _sha(part.bad), "why": "FileNotFoundError: gone"}}
    done2 = {}
    # where the figure is asked again and still names a missing container, the part is not done
    real = fe.figs_mod.read_figure
    try:
        fe.figs_mod.read_figure = lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("gone"))
        _cursored(_part_of(part, 1), _Store(), done2, faults=faults2)
    finally:
        fe.figs_mod.read_figure = real
    assert "all/00001" not in done2


def test_a_part_with_no_identity_is_never_entered(part):
    store, done = _Store(), {}
    _cursored(part, store, done)                                # the fixture's part names no roots
    assert done == {}


def test_the_command_reads_and_rescans_the_cursor():
    import inspect
    from app.surfaces import louise
    src = inspect.getsource(louise.cmd_figures_embed)
    assert "fe.read_cursor(" in src and '"rescan"' in src and "on_checkpoint=" in src
    p = louise.build_parser() if hasattr(louise, "build_parser") else None
    if p is not None:
        assert p.parse_args(["hold", "figures", "embed", "met", "--rescan"]).rescan is True


def test_the_pass_says_its_first_request_and_a_long_gate_with_their_times(part, monkeypatch):
    store, lines = _Store(), []
    monkeypatch.setattr(fe, "GATE_SAY_S", 0.0)
    fe.build(_Codex(), parts=[part], figures_for=_figures_for(part), held=store.held(),
             embed=_embed([]), write=store.write, drop=store.drop, faults={},
             before_write=lambda: None, log=lines.append)
    first = [x for x in lines if "first figure request" in x]
    gate = [x for x in lines if "the gate took" in x]
    assert len(first) == 1 and "1 part(s) walked" in first[0] and "s into the pass" in first[0]
    assert gate and gate[0][:4].isdigit() and gate[0][10] == "T"


# ---- THE MAIN PICTURE ONLY (operator, 2026-12-24: "The met and the louvre collection types: when
# images are embedded only the main one is. Delete the embeddings of the other ones.") ------------

def _main_for(p):
    return lambda _s, held: fe.figures_of(p.records, p.container, renditions=lambda rec: (
        {3} if rec["uid"] == "g:1" else set()), place=lambda rec: ({}, f"{rec['uid']}:0:1"),
        held=held, main=True)


def test_the_met_and_the_louvre_embed_their_main_picture_only():
    from app.plugins.met.source import MetSource
    from app.plugins.louvre.source import LouvreSource
    assert fe.main_only(MetSource) and fe.main_only(LouvreSource)
    from app.engines.collections import PLUGIN_REGISTRY
    others = [n for n, p in PLUGIN_REGISTRY.items() if fe.main_only(p)]
    assert sorted(others) == ["louvre", "met"], "every other type embeds every picture"


def test_only_the_first_picture_that_is_no_rendition_is_embedded(part):
    store, asked = _Store(), []
    out = fe.build(_Codex(), parts=[part], figures_for=_main_for(part), held=store.held(),
                   embed=_embed(asked), write=store.write, drop=store.drop, faults={})
    # g:2's second picture (the one that does not decode) is not asked at all
    assert set(store.rows) == {"g:1:f0", "g:2:f0"} and out.faulted == 0 and out.seen == 2
    got = _main_for(part)(part, {})
    assert got.left_out == {"g:1:f1", "g:2:f1"}, "the carried pictures past the main one"
    # a rendition first: the main picture is the next one
    rec = {"uid": "m:9", "native_id": 9, "figures": [
        {"hash": "sha256:" + _sha(part.red), "seq": 0, "carried": True},
        {"hash": "sha256:" + _sha(part.blue), "seq": 1, "carried": True}]}
    figs, _books = fe.figures_of([rec], part.container, renditions=lambda r: {0}, main=True)
    assert [f.seq for f in figs] == [1]
    # the main picture not carried here: nothing embedded, never another in its place
    rec["figures"][1]["carried"] = False
    figs, _books = fe.figures_of([rec], part.container, renditions=lambda r: {0}, main=True)
    assert figs == []


def test_the_rows_past_the_main_one_are_kept_until_their_deletion_is_asked(part):
    store = _Store()
    fe.build(_Codex(), parts=[part], figures_for=_figures_for(part), held=store.held(),
             embed=_embed([]), write=store.write, drop=store.drop, faults={})
    store.rows["g:2:f1"] = dict(store.rows["g:2:f0"], id="g:2:f1", seq=1, figure=_sha(part.bad))
    out = fe.build(_Codex(), parts=[part], figures_for=_main_for(part), held=store.held(),
                   embed=_embed([]), write=store.write, drop=store.drop, faults={})
    assert out.left_out == 1 and out.left_out_dropped == 0 and "g:2:f1" in store.rows
    dry = fe.build(_Codex(), parts=[part], figures_for=_main_for(part), held=store.held(),
                   embed=_embed([]), write=store.write, drop=store.drop, faults={}, dry_run=True,
                   drop_left_out=True)
    assert dry.left_out == 1 and "g:2:f1" in store.rows, "a dry run deletes nothing"
    out = fe.build(_Codex(), parts=[part], figures_for=_main_for(part), held=store.held(),
                   embed=_embed([]), write=store.write, drop=store.drop, faults={}, drop_left_out=True)
    assert out.left_out_dropped == 1 and set(store.rows) == {"g:1:f0", "g:2:f0"}


def test_the_main_picture_rule_is_part_of_the_cursors_rule():
    codex = SimpleNamespace(space=SimpleNamespace(figures=SimpleNamespace(
        input={"max_side": 64, "format": "png", "resizer": "x"}, calibration=None)))
    import unittest.mock as um
    with um.patch.object(fe, "rule_of", lambda c: {"max_side": 64}):
        assert fe.rule_identity(codex) != fe.rule_identity(codex, main=True)


# THE DELETION IS ITS OWN VERB (operator, 2026-12-26, through München: tied to the
# embedding pass it "is fucking wrong"): `hold figures drop-left-out`, no encoder -------------

def test_left_out_rows_counts_what_the_pass_counts(part):
    store = _Store()
    fe.build(_Codex(), parts=[part], figures_for=_figures_for(part), held=store.held(),
             embed=_embed([]), write=store.write, drop=store.drop, faults={})
    store.rows["g:2:f1"] = dict(store.rows["g:2:f0"], id="g:2:f1", seq=1, figure=_sha(part.bad))
    ids, cut = fe.left_out_rows([part], figures_for=_main_for(part), held=store.held())
    assert ids == ["g:2:f1"] and not cut
    out = fe.build(_Codex(), parts=[part], figures_for=_main_for(part), held=store.held(),
                   embed=_embed([]), write=store.write, drop=store.drop, faults={}, dry_run=True)
    assert out.left_out == len(ids), "one reading for the count and the deletion"
    stop = threading.Event()
    stop.set()
    assert fe.left_out_rows([part], figures_for=_main_for(part), held=store.held(), stop=stop) == ([], True)


def _drop_cli(monkeypatch, ids, *, stop_after=None):
    from app.surfaces import louise
    from app.engines import collections as collections_mod, embeddings
    from app.hold import collection as col, land, read_run, records as rec
    from app.store import db, figure_vectors as fv
    codex = SimpleNamespace(space=SimpleNamespace(figures=object(), dim=4, dtype="f32"), plugin="met")
    monkeypatch.setattr(col, "resolve", lambda root, c, exact=True: ("met", codex))
    monkeypatch.setattr(col, "shard_dir_of", lambda root, name: Path("/nowhere"))
    monkeypatch.setattr(fe, "rule_of", lambda c: None)
    monkeypatch.setattr(collections_mod, "PLUGIN_REGISTRY", {"met": SimpleNamespace(FIGURES_EMBEDDED="main")})
    monkeypatch.setattr(rec, "local_collection", lambda root, n, c: SimpleNamespace(name="met"))
    monkeypatch.setattr(read_run, "_hooks", lambda p: (None, None))
    monkeypatch.setattr(fe, "placer", lambda local: None)
    monkeypatch.setattr(louise, "_latest_snapshot", lambda root, name, s: SimpleNamespace(
        snapshot_id="s1", shards=[SimpleNamespace(slice="all", n=0)]))
    leased = []
    monkeypatch.setattr(louise, "_take_figures_lease", lambda root, name: leased.append(name))

    def no_model(*_a, **_k):
        raise AssertionError("a deletion asks no encoder and no embed setting")
    monkeypatch.setattr(db, "model_work_off", no_model)
    monkeypatch.setattr(fe, "figures_work_off", no_model)
    monkeypatch.setattr(embeddings, "figures_side", no_model)
    monkeypatch.setattr(embeddings, "embed_figures", no_model)
    monkeypatch.setattr(fe, "left_out_rows", lambda parts, **k: (list(ids), False))
    table = {i: 1 for i in ids} | {"kept:f0": 1}
    drops: list[list[str]] = []

    def drop(local, batch):
        drops.append(list(batch))
        for i in batch:
            table.pop(i)
        if stop_after is not None and len(drops) == stop_after:
            signal.raise_signal(signal.SIGTERM)
        return len(batch)
    monkeypatch.setattr(fv, "held", lambda local: {})
    monkeypatch.setattr(fv, "drop", drop)
    monkeypatch.setattr(fv, "compact", lambda local: "ok")
    monkeypatch.setattr(fv, "count", lambda local: len(table))
    return louise, leased, drops, table


def test_without_rows_it_only_counts(monkeypatch, capsys):
    louise, leased, drops, _t = _drop_cli(monkeypatch, ["m:1:f1", "m:2:f1"])
    assert louise.cmd_figures_drop_left_out(SimpleNamespace(root="/x", collection="met", rows=None)) == 0
    out = capsys.readouterr().out
    assert "2 held row(s) of pictures past the main one (~0.0 MB of vectors)" in out
    assert "drop-left-out met 2" in out and drops == [] and leased == ["met"]


def test_a_count_that_is_not_the_one_found_drops_nothing(monkeypatch, capsys):
    louise, _l, drops, _t = _drop_cli(monkeypatch, ["m:1:f1", "m:2:f1"])
    assert louise.cmd_figures_drop_left_out(SimpleNamespace(root="/x", collection="met", rows=3)) == 2
    assert "holds 2 row(s)" in capsys.readouterr().err and drops == []


def test_the_confirmed_count_is_dropped_in_commits_with_no_model_work(monkeypatch, capsys):
    louise, _l, drops, table = _drop_cli(monkeypatch, [f"m:{i}:f1" for i in range(5)])
    monkeypatch.setattr(louise, "DROP_LEFT_OUT_BATCH", 2)
    assert louise.cmd_figures_drop_left_out(SimpleNamespace(root="/x", collection="met", rows=5)) == 0
    assert [len(b) for b in drops] == [2, 2, 1] and set(table) == {"kept:f0"}
    assert "5 row(s) of pictures past the main one dropped" in capsys.readouterr().out


def test_a_stop_finishes_its_commit_and_says_how_many_went(monkeypatch, capsys):
    louise, _l, drops, table = _drop_cli(monkeypatch, [f"m:{i}:f1" for i in range(5)], stop_after=1)
    monkeypatch.setattr(louise, "DROP_LEFT_OUT_BATCH", 2)
    old = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    try:
        assert louise.cmd_figures_drop_left_out(SimpleNamespace(root="/x", collection="met", rows=5)) == 130
    finally:
        for s, h in old.items():
            signal.signal(s, h)
    assert [len(b) for b in drops] == [2] and len(table) == 4
    assert "2 of 5 row(s) dropped, 3 kept" in capsys.readouterr().err


def test_the_embedding_pass_no_longer_deletes():
    from app.surfaces import louise
    src = inspect.getsource(louise.cmd_figures_embed)
    refusal = src.index("--drop-left-out is its own verb now")
    assert refusal < src.index("embeddings.figures_side("), "refused before any model work"
    assert refusal < src.index("figures_work_off("), "and before the embed setting: the Met's embed is off"
    assert "drop_left_out=" not in src, "the pass is never asked to delete"
