"""Near-exact runs (operator, 2026-10-31, choice C; amended 2026-11-01, choice
B: near-exact is the rule; docs/notes/near-exact-runs.md §3): the gate
measures several fresh loads itself; a run whose answers vary — across
orders, loads or batches — is admitted within 0.99999 and against a stored
CPU reference at 0.999, unless its collection asks for "exact"."""
from __future__ import annotations

import numpy as np
import pytest

from app.hold import embedder as emb, runs as hold_runs
from tests.hold.conftest import fake_embed
from tests.hold.test_backend_engine import _vega_run
from tests.hold.test_embedder import a_key, codex_768, perturbed, reference


def _nudged(v, cos):
    """`v` turned to cosine `cos` of itself."""
    x = np.asarray(v, dtype="float64")
    x /= np.linalg.norm(x)
    u = np.zeros_like(x)
    u[0], u[1] = -x[1], x[0]
    u /= np.linalg.norm(u)
    return list((cos * x + np.sqrt(max(0.0, 1 - cos * cos)) * u).astype("float32"))


class Card:
    """A model that answers like `fake_embed` but, on load `flip_on`, answers
    `flip_text` slightly otherwise (cosine `cos`) — flash attention's flips."""

    def __init__(self, *, flip_on=None, cos=0.999999):
        self.loads, self.flip_on, self.cos = 0, flip_on, cos
        self.flipped = []

    def reload(self):
        self.loads += 1

    def one(self, texts):
        out = fake_embed(texts)
        if self.flip_on == self.loads:
            k = max(range(len(texts)), key=lambda i: len(texts[i]))   # a long one
            out[k] = _nudged(out[k], self.cos)
            self.flipped.append(texts[k])
        return out


def _gate(card, *, exactness, cpu=True):
    codex = codex_768(version=5)
    ref = reference()
    return codex, emb.run_gate(
        codex, reference=ref, embed=lambda t: ref, seed=b"\x09" * 32,
        stated=_vega_run(codex), embed_one=card.one, contribute=card.one,
        cpu_reference=("sha256:" + "44" * 32, perturbed(ref, indices=(3,), to=0.9995)) if cpu else None,
        reload=card.reload, exactness=exactness)


def test_the_gate_measures_fresh_loads_and_an_exact_model_stays_exact():
    card = Card()
    _codex, run = _gate(card, exactness="exact")
    assert card.loads == emb.NEAR_LOADS, "every gate reloads the model NEAR_LOADS times"
    assert run.ok and run.exactness == "exact" and run.loads == emb.NEAR_LOADS
    assert run.load_variation == 1.0


def test_a_flip_across_loads_fails_a_run_its_collection_holds_to_bytes():
    card = Card(flip_on=2)
    _codex, run = _gate(card, exactness="exact")
    assert card.flipped, "the flip happened on a fresh load, not within one"
    assert run.reproducible is True, "within one load it gave back its own bytes"
    assert not run.ok and run.exactness == "exact"
    assert 'exactness = "exact"' in run.why() and run.load_variation < 1.0


def test_a_near_run_within_the_bounds_is_admitted_and_its_statement_says_so():
    card = Card(flip_on=2, cos=0.999995)
    codex, run = _gate(card, exactness="near")
    assert run.ok and run.exactness == "near" and run.loads == emb.NEAR_LOADS
    assert emb.NEAR_VARIATION <= run.load_variation < 1.0
    body = emb.read_statement(emb.statement(run, codex, a_key(), now="2026-10-31T00:00:00Z"))
    assert body["exactness"] == "near" and body["loads"] == emb.NEAR_LOADS
    assert body["load_variation"] != "1" and not body["load_variation"].startswith("1")
    assert hold_runs.passing(body, codex)


@pytest.mark.parametrize("cos,cpu,why", [
    (0.9999, True, "needs 3 loads within"),            # varies too much
    (0.999995, False, "needs a stored CPU reference"),  # nothing to stand against
])
def test_a_near_run_outside_the_bounds_fails(cos, cpu, why):
    card = Card(flip_on=2, cos=cos)
    _codex, run = _gate(card, exactness="near", cpu=cpu)
    assert not run.ok and why in run.why()


def test_a_near_collection_whose_model_measures_exact_is_stated_exact():
    _codex, run = _gate(Card(), exactness="near")
    assert run.ok and run.exactness == "exact", "never weaker than measured"


def test_the_sweep_reaches_every_length_band_and_a_variation_never_reads_as_1():
    texts = ["short", " ".join(f"w{i}" for i in range(600))]
    got = emb.sweep(texts, 32, 512)
    assert len(got) == 32 and len(got[0].split()) == 1 and len(got[-1].split()) == 512
    assert emb._decimal(1.0) == "1"
    assert emb._decimal(0.99999999999) == "0.999999999"
    assert emb._decimal(0.9999951) == "0.999995100"


def test_exactness_is_read_from_the_collections_encoder_block():
    from app.engines import collections as collections_mod
    base = {"url": "http://localai:8080", "embed_model": "m", "query_model": "m"}
    assert collections_mod.parse_recipe(base, where="t").exactness == "exact", \
        "bit-exact is the default again (operator, 2026-11-02: below 5 %, exact is the default)"
    assert collections_mod.parse_recipe(dict(base, exactness="near"), where="t").exactness == "near", \
        "near-exact is a collection's explicit opt-in"
    assert collections_mod.parse_recipe(dict(base, exactness="exact"), where="t").exactness == "exact"
    with pytest.raises(ValueError, match="exactness"):
        collections_mod.parse_recipe(dict(base, exactness="roughly"), where="t")


def test_only_a_vega_encoder_is_reloaded_by_the_gate():
    from types import SimpleNamespace
    from app.engines import run_check
    assert run_check._reloader(SimpleNamespace(api="openai"), query=False) is None
    assert callable(run_check._reloader(SimpleNamespace(api="vega"), query=False))


def test_a_nan_on_any_load_fails_the_run_however_often_it_repeats():
    """A NaN is a wrong answer, not a variation (P5 with FA on, 2026-10-31)."""
    class NanCard(Card):
        def one(self, texts):
            out = fake_embed(texts)
            k = max(range(len(texts)), key=lambda i: len(texts[i]))
            out[k] = [float("nan")] + list(out[k][1:])
            return out
    card = NanCard()
    loads, closest = emb.fresh_loads(["a", "bb", "ccc"], card.one, card.reload, b"s")
    assert closest == 0.0
    _codex, run = _gate(NanCard(), exactness="near")
    assert not run.ok



class BatchCard(Card):
    """Exact one text at a time; a batch answers the longest text at `cos`."""

    def __init__(self, *, cos):
        super().__init__()
        self.batch_cos = cos

    def batch(self, texts):
        out = fake_embed(texts)
        k = max(range(len(texts)), key=lambda i: len(texts[i]))
        out[k] = _nudged(out[k], self.batch_cos)
        return out


def _batched_gate(card, *, exactness, cpu=True):
    codex = codex_768(version=5)
    ref = reference()
    return codex, emb.run_gate(
        codex, reference=ref, embed=lambda t: ref, seed=b"\x09" * 32,
        stated=_vega_run(codex), embed_one=card.one, contribute=card.batch,
        cpu_reference=("sha256:" + "44" * 32, perturbed(ref, indices=(3,), to=0.9995)) if cpu else None,
        reload=card.reload, exactness=exactness)


def test_batches_within_the_bound_are_admitted_and_counted_in_the_variation():
    """Operator, 2026-11-01, choice B: batching is checked against the run's
    bound, not bytes — and the batch's distance is part of the run's own."""
    codex, run = _batched_gate(BatchCard(cos=0.999995), exactness="near")
    assert run.ok and run.batch_invariant is True and run.exactness == "near"
    assert emb.NEAR_VARIATION <= run.load_variation < 1.0
    body = emb.read_statement(emb.statement(run, codex, a_key(), now="2026-11-01T00:00:00Z"))
    assert body["batch_invariant"] is True and hold_runs.passing(body, codex)


def test_batches_further_apart_are_refused_and_bytes_stay_bytes_where_asked():
    _codex, far = _batched_gate(BatchCard(cos=0.9999), exactness="near")
    assert far.batch_invariant is False, "a batching fault is refused as before"
    assert far.ok and far.exactness == "exact", "and the run stays valid for one text a request"
    _codex, strict = _batched_gate(BatchCard(cos=0.999995), exactness="exact")
    assert strict.batch_invariant is False and strict.exactness == "exact", \
        "a collection that asks for exact holds batches to bytes"
    _codex, nocpu = _batched_gate(BatchCard(cos=0.999995), exactness="near", cpu=False)
    assert not nocpu.ok, "a near-exact run stands against a stored CPU reference"


# THE FIRST MISSED REPRODUCTION ENDS THE MEASURING (operator, 2026-12-19: "It
# shall stop at the first missed reproduction")

class CountingCard(Card):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.asked = 0

    def one(self, texts):
        self.asked += len(texts)
        return super().one(texts)


def test_fresh_loads_stop_at_the_first_answer_past_the_bound():
    texts = ["a", "bb", "ccc", "dddd"]
    card = CountingCard(flip_on=2, cos=0.999999)
    loads, closest = emb.fresh_loads(texts, card.one, card.reload, b"s", stop_below=1.0)
    assert loads == 2 and closest < 1.0
    assert card.loads == 2, "no third load after the miss"
    assert card.asked == len(texts) + 1, "the first answer of load 2 missed: nothing after it"
    # without a bound every load runs, as before
    card = CountingCard(flip_on=2, cos=0.999999)
    assert emb.fresh_loads(texts, card.one, card.reload, b"s")[0] == emb.NEAR_LOADS
    assert card.asked == emb.NEAR_LOADS * len(texts)


def test_fresh_loads_go_on_while_a_near_run_stays_within_its_bound():
    card = CountingCard(flip_on=2, cos=0.999999)
    loads, closest = emb.fresh_loads(["a", "bb", "ccc"], card.one, card.reload, b"s",
                                     stop_below=emb.NEAR_VARIATION)
    assert loads == emb.NEAR_LOADS and emb.NEAR_VARIATION <= closest < 1.0


def test_an_exact_collection_skips_the_passes_after_its_first_miss():
    """A flip on load 2 fails an exact run there: no third load is made."""
    card = Card(flip_on=2)
    _codex, run = _gate(card, exactness="exact")
    assert not run.ok and run.load_variation < 1.0
    assert card.loads == 2 and run.loads == 2


def test_an_exact_run_that_misses_within_one_load_makes_no_fresh_load():
    class Unstable(Card):
        def __init__(self):
            super().__init__()
            self.calls = 0

        def one(self, texts):
            self.calls += 1
            out = fake_embed(texts)
            if self.calls == 2:              # the second single-text pass
                out[0] = _nudged(out[0], 0.9999999)
            return out
    card = Unstable()
    _codex, run = _gate(card, exactness="exact")
    assert not run.ok and run.reproducible is False
    assert card.loads == 0, "the fresh loads are skipped once the run cannot be exact"


def test_the_reason_names_the_first_answer_that_missed():
    card = Card(flip_on=2)
    _codex, run = _gate(card, exactness="exact")
    assert run.first_miss and run.first_miss.startswith("the fresh loads: ")
    assert "on load 2" in run.first_miss
    assert "the first answer that missed: the fresh loads" in run.why()
    _codex, ok = _gate(Card(), exactness="exact")
    assert ok.ok and ok.first_miss is None
