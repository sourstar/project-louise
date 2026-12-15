"""An engine that does not read its inputs gives every item ONE vector, and
reproducibly so (2026-12-15): a CPU twin on an engine built before
v520/engine/0060 is handed a figure's Images and embeds the instruction and
the media marker alone. Its bytes repeat, so the reproducibility test passes
it; nothing else stood between it and a kept CPU reference of 32 copies of
"passage: ". `calibration.ignored_inputs` refuses it wherever a reference or
a statement is made: the CPU reference, create's figure member, the gate."""
from __future__ import annotations

import pytest

from app.hold import calibration as cal
from app.hold import cpu_reference as cpu_ref
from app.hold import embedder as emb
from app.vega import tag as vtag
from tests.hold.test_calibration_figures import DIM, RULE, fake_embed_figures
from tests.hold.test_cpu_reference import CPU_RUN, _answers, _store, _vec
from tests.hold.test_gate_figures import FigureRun, figure_codex, gate, vector


def _figures():
    """The figure set as the figures role sends it: real PNGs, prepared."""
    return emb.figure_items(figure_codex())


def _blind(items, dim=DIM):
    """An engine without the image path: it reads the text, never the PNG."""
    return [vector(vtag.Image(text=i.text, png=b""), dim) for i in items]


def test_different_inputs_answered_by_one_vector_are_inputs_ignored():
    one = [0.25, 0.5]
    assert cal.ignored_inputs(["a", "b", "c"], [one, one, list(one)])
    assert cal.ignored_inputs([vtag.Image(text="passage: ", png=b"\x01"),
                               vtag.Image(text="passage: ", png=b"\x02")], [one, one])
    assert cal.ignored_inputs([b"\x01", b"\x02"], [one, one])
    assert cal.ignored_inputs([("q", "d1"), ("q", "d2")], [one, one])


def test_nothing_honest_is_refused():
    assert not cal.ignored_inputs(["a", "b"], [[0.25, 0.5], [0.25, 0.5000001]]), \
        "one differing value is a read input"
    assert not cal.ignored_inputs(["x", "x", "x"], [[1.0, 0.0]] * 3), \
        "the same input may give the same vector"
    assert not cal.ignored_inputs(["a"], [[1.0, 0.0]]), "one item says nothing"
    assert not cal.ignored_inputs([], [])
    assert not cal.ignored_inputs(["a", "b", "c"], [[1.0, 0.0]] * 2), "a count fault is the caller's"
    a, b = [0.1, 0.2], [0.3, 0.4]
    assert not cal.ignored_inputs(["a", "b", "c"], [a, a, b]), "two inputs may meet; not all"


def test_a_cpu_twin_that_reads_no_picture_keeps_no_reference(tmp_path):
    items = _figures()
    run_a = "sha256:" + "a" * 64
    with pytest.raises(cpu_ref.InputsIgnored, match="did not read them"):
        cpu_ref.obtain(_store("figures"), "figures", set_id="s", texts=items, run_id=run_a,
                       run=CPU_RUN, embed=_answers(_blind, run_a),
                       one=_answers(_blind, run_a))
    assert cpu_ref.node_find(_store("figures"), set_id="s", count=len(items)) is None, \
        "nothing is kept"
    assert issubclass(cpu_ref.InputsIgnored, cpu_ref.NotReproducible), \
        "every caller of obtain handles it as it handles a twin that does not reproduce"


def test_a_cpu_twin_that_reads_its_inputs_is_kept_as_before(tmp_path):
    texts = [f"t{i}" for i in range(20)]
    run_a = "sha256:" + "a" * 64
    got = cpu_ref.obtain(_store(), "document", set_id="s", texts=texts, run_id=run_a,
                         run=CPU_RUN, embed=_answers(lambda ts: [_vec(t) for t in ts], run_a),
                         one=_answers(lambda ts: [_vec(t) for t in ts], run_a))
    assert got.how == "computed"


def test_create_makes_no_figure_member_from_a_run_that_reads_no_picture():
    _, figures = cal.load_images()

    def blind(prepared):
        return [fake_embed_figures(prepared[:1])[0] for _ in prepared]
    with pytest.raises(cal.CalibrationError, match="did not read the pictures"):
        cal.build_figure_member(figures, blind, rule=RULE, normalise=True, dim=DIM)


def test_the_gate_fails_a_figure_run_that_reads_no_picture():
    codex = figure_codex()

    class Blind(FigureRun):
        def one(self, items):
            self.asked.append(list(items))
            return _blind(items, self.dim)
    with pytest.raises(emb.GateError, match="did not read them"):
        gate(codex, Blind(codex.space.dim))


def test_the_figures_role_is_journalled_and_resumed_by_each_figures_bytes(tmp_path):
    """The journal's digest took only JSON: the figures role's first window
    raised TypeError on a vega.tag.Image (found 2026-12-15 by the test above).
    A figure is its text and its PNG; another PNG is another input."""
    items = _figures()
    run_a = "sha256:" + "a" * 64
    read = lambda ts: [vector(i, 8) for i in ts]
    got = cpu_ref.obtain(_store("figures"), "figures", set_id="s", texts=items, run_id=run_a,
                         run=CPU_RUN, embed=_answers(read, run_a), one=_answers(read, run_a))
    assert got.how == "computed" and len(got.vectors) == len(items)
    d = _store("figures")
    first = cpu_ref.embed_resumable_in(d, "figures", run_id=run_a, set_id="t", texts=items,
                                       embed=_answers(read, run_a), window=4)
    asked: list = []

    def counting(ts):
        asked.extend(ts)
        return read(ts)
    again = cpu_ref.embed_resumable_in(d, "figures", run_id=run_a, set_id="t", texts=items,
                                       embed=_answers(counting, run_a), window=4)
    assert asked == [] and again == first, "every figure taken back from the journal"
    one = items[0]
    assert cpu_ref._digest(vtag.Image(text=one.text, png=one.png + b"\x00")) != cpu_ref._digest(one)
    assert cpu_ref._digest(vtag.Image(text="x", png=one.png)) != cpu_ref._digest(one)
