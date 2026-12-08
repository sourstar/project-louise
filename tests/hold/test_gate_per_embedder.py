"""tests/hold/test_gate_per_embedder.py — THE GATE IS PER EMBEDDER, NOT PER
COLLECTION (operator, 2026-12-05, verbatim; 03 §3.3 as amended that day).

An engine swap gated the same Nemotron run in full once per collection on it,
the truncated sisters included — whose vectors are the full run's, cut. The
run's own measurements (fresh loads, fresh contexts, park cycles: nearly all
of a gate's time) are now made once per run and role and CARRIED into every
other space's statement of the run; each collection measures only what its
space changes — the set against its own reference, the sixteen, its batching
(`runs.carrier`, `runs.validate(carried=)`)."""
from __future__ import annotations

from dataclasses import replace

import pytest

from app.hold import codex as cx, embedder as emb, runs as hold_runs
from app.hold.codex import Chunker, Layer
from tests.hold.conftest import fake_embed
from tests.hold.test_embedder import a_key, codex_768, perturbed, reference
from tests.hold.test_near_exact import _nudged
from tests.hold.test_park_cycles import Parking, _parking_run, _who

A = codex_768(version=5)
#: another space on the SAME run: another chunker (inside `space_id`), the same
#: encoder, engine and set — a sister of another cut, a collection of another plugin
B = codex_768(version=5, layers=(Layer(Chunker("abstract", 2, {}), "default"),))
CPU = ("sha256:" + "44" * 32, perturbed(reference(), indices=(3,), to=0.9995))


def _held(tmp_path, name: str, codex) -> None:
    d = tmp_path / name / "shard"
    d.mkdir(parents=True, exist_ok=True)
    (d / "codex.json").write_bytes(cx.dumps(codex))


def _full(tmp_path, name: str, codex, model: Parking, *, at: str = "2026-12-05T10:00:00Z", park: bool = True,
          embed=None, exactness: str = "exact", reload: bool = True) -> dict:
    """A gate in full, as every collection's was before the amendment."""
    _held(tmp_path, name, codex)
    ref = reference()
    return hold_runs.validate(tmp_path, name, codex, role="document", reference=ref,
                              embed=embed or (lambda t: ref), embed_one=model.one, contribute=model.one,
                              stated=_parking_run(codex), key=a_key(), now=at,
                              reload=model.reload if reload else None, park=model if park else None,
                              cpu_reference=CPU, exactness=exactness)


def _light(tmp_path, name: str, codex, model: Parking, carried, *, embed_one=None,
           at: str = "2026-12-05T11:00:00Z") -> dict:
    """The pass a collection makes when the run's measurements are carried:
    no reload, no fresh contexts, no park cycles asked."""
    _held(tmp_path, name, codex)
    ref = reference()
    return hold_runs.validate(tmp_path, name, codex, role="document", reference=ref, embed=lambda t: ref,
                              embed_one=embed_one or model.one, contribute=model.one,
                              stated=_parking_run(codex), key=a_key(), now=at,
                              reload=None, park=None, cpu_reference=CPU, carried=carried)


def _carrier(tmp_path, name: str, codex, run_id: str, *, loads_wanted: int = emb.NEAR_LOADS, signer=None):
    return hold_runs.carrier(tmp_path, name, codex, "document", run_id, signer=signer or _who(),
                             loads_wanted=loads_wanted)


def test_a_second_space_on_the_run_carries_its_loads_and_cycles_and_measures_its_own_set(tmp_path):
    a = _full(tmp_path, "a", A, Parking())
    run_id = a["run"]
    assert A.space_id != B.space_id and _parking_run(B).run_id == run_id, "two spaces, one run"
    carried = _carrier(tmp_path, "b", B, run_id)
    assert (carried.collection, carried.loads, carried.parks["cycles"]) == ("a", emb.NEAR_LOADS, 64)
    assert carried.statement == hold_runs.statement_digest(a)
    model = Parking()
    b = _light(tmp_path, "b", B, model, carried)
    assert (model.loads, model.attempts) == (0, 0), "no fresh load, no park cycle asked of the run again"
    assert b["space_id"] == B.space_id and b["run"] == run_id and b["loads"] == emb.NEAR_LOADS
    assert b["exactness"] == emb.EXACT and b["load_variation"] == "1" and hold_runs.passing(b, B)
    assert set(b) == set(a), "NO WIRE CHANGE: the body a full gate writes, key for key"
    assert b["fingerprint"] == a["fingerprint"] and b["cpu_reference"] == a["cpu_reference"], \
        "its own sixteen and its own 512 against the CPU reference, measured here"
    # where its run's measurements were made, beside the statement
    said = hold_runs.carried_measured(tmp_path, "b", "document", run_id)
    assert said == {"from": "a", "statement": carried.statement, "loads": emb.NEAR_LOADS, "contexts": 0,
                    "parks": 64, "at": "2026-12-05T11:00:00Z"}
    parks = hold_runs.parks_measured(tmp_path, "b", "document", run_id)
    assert parks["statement"] == hold_runs.statement_digest(b) and parks["cycles"] == 64
    assert parks["from"] == {"collection": "a", "statement": carried.statement, "carried": True}
    # and it is written from as any gated collection is, its model parking
    hold_runs.check(tmp_path, "b", B, {run_id}, signer=_who(), batched=False, parks=True)


def test_without_counted_cycles_the_light_pass_counts_them_itself(tmp_path):
    a = _full(tmp_path, "a", A, Parking(), park=False)
    carried = _carrier(tmp_path, "b", B, a["run"])
    assert carried is not None and carried.parks is None, "the loads carry; there were no cycles to carry"


@pytest.mark.parametrize("why", ["near-exact", "a shorter window", "another set", "another key",
                                 "fewer loads", "another role"])
def test_what_is_not_carried(tmp_path, why):
    """Only BYTES, measured over every length the space asks, under a
    statement this node signed: anything else and the run is gated in full."""
    b_codex = B
    loads_wanted = emb.NEAR_LOADS
    if why == "near-exact":
        a = _full(tmp_path, "a", A, Parking(bad=7, wrong=lambda v: _nudged(v, 0.999995)), exactness="near")
        assert a["exactness"] == emb.NEAR and hold_runs.passing(a, A)
    else:
        a = _full(tmp_path, "a", A, Parking(),
                  reload=why != "fewer loads")
    if why == "a shorter window":
        b_codex = replace(B, space=replace(B.space, ctx=A.space.ctx * 2))
    elif why == "another set":
        b_codex = replace(B, space=replace(B.space, calibration=replace(B.space.calibration,
                                                                        set="sha256:" + "5e" * 32)))
    signer = "ed25519:someone-else" if why == "another key" else None
    if why == "another role":
        assert hold_runs.carrier(tmp_path, "b", b_codex, "query", a["run"], signer=_who(),
                                 loads_wanted=loads_wanted) is None
        return
    assert _carrier(tmp_path, "b", b_codex, a["run"], loads_wanted=loads_wanted, signer=signer) is None


@pytest.mark.parametrize("why", ["failed against its own reference", "its codex gone"])
def test_the_run_is_carried_whatever_the_other_space_s_verdict(tmp_path, why):
    """THE GATE IS PER EMBEDDER (operator, 2026-12-06): a statement that
    failed against ITS space's reference measured the run's loads, contexts
    and parks all the same, and exact; this space judges its own answers."""
    a = _full(tmp_path, "a", A, Parking(),
              embed=(lambda t: perturbed(reference(), indices=range(400), to=0.5))
              if why.startswith("failed") else None)
    if why.startswith("failed"):
        assert not hold_runs.passing(a, A)
    else:
        (tmp_path / "a" / "shard" / "codex.json").unlink()
    carried = _carrier(tmp_path, "b", B, a["run"], loads_wanted=emb.NEAR_LOADS)
    assert carried is not None and carried.collection == "a" and carried.loads == emb.NEAR_LOADS


def test_a_runner_that_cannot_reload_carries_what_its_own_gate_would_measure(tmp_path):
    """No reload (an endpoint that is not VeGa's): a full gate measures one
    load, and one load is what is carried."""
    a = _full(tmp_path, "a", A, Parking(), reload=False, park=False)
    assert a["loads"] == 1
    assert _carrier(tmp_path, "b", B, a["run"], loads_wanted=1).loads == 1


def test_a_space_whose_own_sixteen_are_not_the_runs_bytes_carries_nothing_and_keeps_nothing(tmp_path):
    a = _full(tmp_path, "a", A, Parking())
    carried = _carrier(tmp_path, "b", B, a["run"])
    calls = []

    def one(texts):
        calls.append(1)
        out = fake_embed(texts)
        return out if len(calls) == 1 else [_nudged(v, 0.9999999) for v in out]

    with pytest.raises(hold_runs.CarryRefused, match="not one byte string"):
        _light(tmp_path, "b", B, Parking(), carried, embed_one=one)
    assert not hold_runs.path_for(tmp_path, "b", a["run"], "document").exists(), "nothing kept"
    assert hold_runs.carried_measured(tmp_path, "b", "document", a["run"]) is None


def test_a_later_refusal_of_the_run_withdraws_the_cycles_carried_into_another_space(tmp_path):
    a = _full(tmp_path, "a", A, Parking())
    run_id = a["run"]
    _light(tmp_path, "b", B, Parking(), _carrier(tmp_path, "b", B, run_id))
    marked = hold_runs.refuse_parks(tmp_path, "a", A, "document", run_id, signer=_who(),
                                    why="park cycle 3: the weights did not come back", at="2026-12-05T12:00:00Z")
    assert sorted(marked) == ["a", "b"]
    with pytest.raises(hold_runs.RunUnvalidated, match="counted no park cycles"):
        hold_runs.check(tmp_path, "b", B, {run_id}, signer=_who(), batched=False, parks=True)
    assert _carrier(tmp_path, "c", B, run_id).parks is None, "a refused record carries nothing on"


def test_a_carried_record_is_neither_carried_nor_lent_on(tmp_path):
    """Cycles go from where they were counted, never from a copy of them."""
    a = _full(tmp_path, "a", A, Parking())
    run_id = a["run"]
    _light(tmp_path, "b", B, Parking(), _carrier(tmp_path, "b", B, run_id))
    __import__("shutil").rmtree(tmp_path / "a")
    got = _carrier(tmp_path, "c", A, run_id)
    assert got is not None and got.collection == "b" and got.parks is None


def test_a_full_gate_after_a_carry_says_it_measured_here(tmp_path):
    a = _full(tmp_path, "a", A, Parking())
    _light(tmp_path, "b", B, Parking(), _carrier(tmp_path, "b", B, a["run"]))
    _full(tmp_path, "b", B, Parking(), at="2026-12-05T13:00:00Z")
    assert not hold_runs.carried_measured(tmp_path, "b", "document", a["run"])
    assert "from" not in hold_runs.parks_measured(tmp_path, "b", "document", a["run"])
