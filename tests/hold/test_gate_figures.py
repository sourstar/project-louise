"""The gate on a space's FIGURE run (operator, 2026-12-13: "adapt VeGa to
certify the image embedding"; 03 §3.3, 09 §9.12 amended 2026-12-13;
docs/notes/figure-embeddings.md D5): as on text — the figure set's 32
prepared by `figures.input`, a quorum of 16 at the space's tolerance, the
sixteen fingerprint figures by size, single and reversed passes, fresh loads,
the stored CPU reference — and one statement per run for role `figures`."""
from __future__ import annotations

import hashlib

import numpy as np
import pytest

from app.hold import calibration as cal, codex as cx, describer, embedder as emb
from app.hold import fingerprint, runs as hold_runs
from app.vega import tag as vtag
from tests.hold.test_backend_engine import _vega_run
from tests.hold.test_codex_figures import _v16
from tests.hold.test_embedder import a_key

NOW = "2026-12-13T00:00:00Z"
SET_ID, FIGURES = cal.load_images()
INPUT = {"max_side": 560, "format": "png", "resizer": describer.resizer_name()}


def figure_codex(**over):
    c = cx.from_dict(_v16(input=dict(INPUT),
                          calibration={"set": SET_ID, "vectors": "sha256:" + "c2" * 32}, **over))
    cx.validate(c)
    return c


def vector(item, dim):
    """A figure run's answer: a function of the image's bytes and its text."""
    assert isinstance(item, vtag.Image), "the figure gate sends images"
    h = hashlib.sha256(item.text.encode() + item.png).digest()
    v = np.random.default_rng(int.from_bytes(h[:8], "little")).standard_normal(dim)
    return (v / np.linalg.norm(v)).astype("float32").tolist()


class FigureRun:
    def __init__(self, dim, *, off=()):
        self.dim, self.off, self.asked, self.loads = dim, set(off), [], 0

    def one(self, items):
        self.asked.append(list(items))
        return [vector(i, self.dim) for i in items]

    def embed(self, items):
        out = self.one(items)
        for k in self.off:           # these answers point elsewhere
            out[k] = vector(vtag.Image(text="elsewhere", png=items[k].png), self.dim)
        return out

    def reload(self):
        self.loads += 1


def reference_for(codex):
    return [vector(i, codex.space.dim) for i in emb.gate_texts(codex, emb.FIGURES)]


def gate(codex, run, **kw):
    return emb.run_gate(codex, reference=reference_for(codex), embed=run.embed,
                        role=emb.FIGURES, seed=b"\x07" * 32, stated=_vega_run(codex),
                        embed_one=run.one, contribute=run.one, **kw)


def test_the_figure_items_are_the_set_prepared_by_the_spaces_input():
    codex = figure_codex()
    items = emb.gate_texts(codex, emb.FIGURES)
    assert len(items) == cal.IMAGE_SIZE
    assert all(isinstance(i, vtag.Image) and i.text == "" for i in items), \
        "the client prefixes the document instruction, as for every document"
    want = [describer.prepare(f, max_side=560).encoded for f in FIGURES]
    assert [i.png for i in items] == want
    assert max(max(cal.png_size(i.png)) for i in items) == 560


def test_a_space_without_figures_has_no_figure_run_to_gate():
    from tests.hold.test_codex_document_instruction import _v11
    with pytest.raises(emb.GateError, match="embeds no figures"):
        emb.gate_texts(cx.from_dict(_v11()), emb.FIGURES)


def test_the_fingerprint_figures_are_ranked_by_pixels():
    items = emb.gate_texts(figure_codex(), emb.FIGURES)
    idx = fingerprint.indices(items)
    pixels = [cal.item_size(items[i]) for i in idx]
    assert len(set(idx)) == 16, "sixteen distinct of 32: ranks k x 31 / 15"
    assert pixels == sorted(pixels)
    assert pixels[0] == min(map(cal.item_size, items))
    assert pixels[-1] == max(map(cal.item_size, items))


def test_a_figure_run_that_reproduces_the_reference_passes():
    codex = figure_codex()
    run_ = FigureRun(codex.space.dim)
    run = gate(codex, run_, reload=run_.reload)
    assert run.ok, run.why()
    assert run.role == "figures" and run.set_id == SET_ID
    assert len(run.all_cosines) == cal.IMAGE_SIZE and len(run.sampled) == 16
    assert set(run.sampled) <= set(range(cal.IMAGE_SIZE))
    assert run.reproducible and run.batch_invariant and run.exactness == "exact"
    assert run.loads == emb.NEAR_LOADS == run_.loads
    # each fresh load asks the sixteen and nothing more, one figure a request so
    # the pass can stop at its first missed reproduction (2026-12-19): a figure
    # has no prefix to sweep, and the set already spans its sizes
    singles = [a for a in run_.asked if len(a) == 1]
    assert len(singles) == 16 * emb.NEAR_LOADS
    # the batch check carries the largest figures too, as it carries the
    # longest texts
    batched = max(run_.asked, key=len)
    largest = sorted(emb.gate_texts(codex, emb.FIGURES), key=cal.item_size)[-emb.LONG_PROBE:]
    assert {i.png for i in largest} <= {i.png for i in batched}
    assert run.tokens_per_s > 0


def test_figures_that_point_elsewhere_fail_the_quorum():
    codex = figure_codex()
    run = gate(codex, FigureRun(codex.space.dim, off=range(cal.IMAGE_SIZE)))
    assert not run.ok and run.passed == 0


def test_a_text_reference_is_refused_for_the_figure_run():
    codex = figure_codex()
    with pytest.raises(emb.GateError, match="the set has 32"):
        emb.run_gate(codex, reference=[[0.0] * codex.space.dim] * cal.SIZE,
                     embed=FigureRun(codex.space.dim).embed, role=emb.FIGURES)


def test_the_figure_statement_is_kept_per_run_and_role(tmp_path):
    codex = figure_codex()
    run = gate(codex, FigureRun(codex.space.dim))
    body = emb.read_statement(emb.statement(run, codex, a_key(), now=NOW))
    assert body["role"] == "figures" and body["set"] == SET_ID
    assert body["space_id"] == codex.space_id and body["exactness"] == "exact"
    assert all(0 <= i < cal.IMAGE_SIZE for i in body["sampled"])
    assert hold_runs.passing(body, codex)
    name = "gutenberg"
    (tmp_path / name).mkdir()
    statement = emb.statement(run, codex, a_key(), now=NOW)
    p = hold_runs.keep(tmp_path, name, statement)
    assert p.name.startswith("figures-")
    signer = statement["body"]["key"]
    held = hold_runs.statements(tmp_path, name, codex, "figures", signer=signer)
    assert list(held) == [run.stated.run_id]
    assert hold_runs.statements(tmp_path, name, codex, "document", signer=signer) == {}, \
        "a figure run's pass validates figures, not documents"


def test_the_text_gate_is_what_it_was():
    """The roles grew; the document side's set, size and order did not."""
    codex = figure_codex()
    assert emb.gate_set(codex, "document") == codex.space.calibration.set
    assert emb.gate_set(codex, "figures") == SET_ID
    texts = emb.gate_texts(codex, "document")
    assert len(texts) == cal.SIZE
    assert [cal.item_size(t) for t in texts] == [cal.item_bytes(t) for t in texts]


def test_the_client_puts_the_document_instruction_before_each_image():
    """`_documents` is the one place a document is prefixed (app/engines/embeddings.py):
    a figure is a document, its input `"passage: "` + the image."""
    from app.engines import collections as collections_mod, embeddings
    recipe = collections_mod.EmbedRecipe(url="http://e", api="vega", model="m", dtype="f16",
                                         ctx=512, document_instruction="passage: ")
    png = describer.prepare(FIGURES[0], max_side=560).encoded
    got = embeddings._documents([vtag.Image(text="", png=png), "a text"], recipe)
    assert got == [vtag.Image(text="passage: ", png=png), "passage: a text"]
    bare = collections_mod.EmbedRecipe(url="http://e", api="vega", model="m", dtype="f16", ctx=512)
    assert embeddings._documents([vtag.Image(text="", png=png)], bare) == [
        vtag.Image(text="", png=png)], "no prefix where none is declared"
    with pytest.raises(embeddings.InputFormError, match="a text or a figure"):
        embeddings._documents([("a", "b")], recipe)
