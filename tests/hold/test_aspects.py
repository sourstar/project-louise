"""tests/hold/test_aspects.py — the Codex, by aspect (app/hold/aspects.py;
docs/notes/architecture-layout.md §5.3).

THE METHOD: MOVE EVERY FIELD IN TURN AND SEE WHO NOTICES. `everything()` is
a Codex in which every field holds a value; `moved(codex, path)` is the same
Codex with that one field given another. An identity, or a function that
compares two Codexes, either notices the move or does not — and what it
notices is compared here with what the aspects say it should.

So a field ADDED to the Codex fails in order, until each is answered:
  1. it has no row in `aspects.HOME`;
  2. `everything()` does not hold it;
  3. the identities and every comparison of `HEARS` either notice it, or
     the table here says why not.

Two defects were found this way the day it was written (2026-12-18, branch
`carry-figures-side`): `dev carry` moved figure vectors into a space with
another projector, and a sister took a calibration member without the figure
reference her Codex pins. Neither comparison named the figures side.
"""
from __future__ import annotations

import ast
import dataclasses
import re
from pathlib import Path

import pytest

from app.hold import aspects as A
from app.hold import carry, codex as cx, collection, recreate, refit, seed
from app.hold.codex import (Annotates, Certifier, Chunker, Defect, Derivation, Encoder, Figures,
                            Layer, License, Query, Replaces, Select, Toolchain)
from tests.hold import conftest as F

APP = Path(__file__).resolve().parents[2] / "app"


# ---- the fixture: every field, and each one moved ----------------------------

def everything() -> cx.Codex:
    """A Codex in which every field holds a value. It is not a Codex any
    collection could have (a mother AND a sister, a space AND targets):
    nothing here validates it, every function here only reads it."""
    eng = dataclasses.replace(F.ENGINE, options={"flash_attn": True})
    fig = Figures(projector="sha256:" + "5" * 64, engine=eng, input={"max_side": 1024, "format": "png"},
                  calibration={"set": "figures-1", "vectors": "sha256:" + "6" * 64})
    base = F.pubmed()
    space = dataclasses.replace(
        base.space,
        encoder=Encoder("sha256:" + "1" * 64, base.space.encoder.weights, "label", eng),
        query=Query(Encoder("sha256:" + "2" * 64, F.Q_WEIGHTS, "qlabel", eng), "query: "),
        evaluation={"metric": "ndcg@10", "value": "0.5"}, cut="tokens", exactness="near",
        document_instruction="passage: ", figures=fig)
    return dataclasses.replace(
        base, space=space, version=cx.RELIABILITY_VERSION,
        toolchain=Toolchain(F.PLATFORM, "sha256:" + "3" * 64),
        origin=dataclasses.replace(base.origin, jurisdiction="US"),
        layers=(Layer(Chunker("fixed", 2, {"size": 500}), "archive:wikipedia-bge-m3", {"form": "text"}),
                Layer(Chunker("abstract", 1, {}), "default", {"form": "text"})),
        license=License("red", F.TERMS, ({"of": "source", "sha256": "0" * 64},), ("figures",)),
        certifier=Certifier("ed25519:" + "a" * 64, "https://example.org/key", True),
        publication="certified", embedding="endorsed", succession={"open-after": "P1Y"},
        content="manifest-only", continues="sha256:" + "7" * 64, continues_through="2026-01",
        origin_reachable_until="2027-01", derived_from="sha256:" + "8" * 64,
        space_from="sha256:" + "9" * 64,
        derivation=Derivation("sha256:" + "a" * 64, "truncate", {"dim": 256}),
        replaces=Replaces("sha256:" + "b" * 64,
                          Defect("records", "sha256:" + "c" * 64, ("w",), "e", "o", "r")),
        facets=(F.a_facet(),), credits=F.with_credits(F.a_credit()),
        profile={"eli": {"jurisdiction": "it"}}, record_line=2,
        annotates=(Annotates("sha256:" + "d" * 64, "2026-01", Select("sel", 1, "f" * 64)),),
        step_of={"source": "sha256:" + "e" * 64, "method": {"kind": "model"}},
        reliability=({"author": "x", "counts": {"n": 1}},))


def _other(path: str, v):
    """Another value of the same shape."""
    if A.pattern(path) == "layers[].input":
        return {"form": "pair", "split": "first-section"}       # the FORM is what is read
    if isinstance(v, bool):
        return not v
    if isinstance(v, int):
        return v + 1
    if isinstance(v, str):
        if re.fullmatch(r"sha256:[0-9a-f]{64}", v):
            return v[:-1] + ("0" if v[-1] != "0" else "1")
        return v + "~"
    if isinstance(v, dict):
        return {**v, "~": "~"}
    if isinstance(v, tuple):
        return v + (({"~": "~"},) if v and isinstance(v[0], dict) else ("~",))
    if v is None:
        return "~"
    raise TypeError(f"{path}: {type(v).__name__}")


def moved(obj, path: str, whole: str | None = None):
    """`obj` with the one field at `path` given another value."""
    whole = whole or path
    head, _, rest = path.partition(".")
    name, i = re.fullmatch(r"(\w+)(?:\[(\d+)\])?", head).groups()
    v = getattr(obj, name)
    if i is not None:
        new = tuple(moved(x, rest, whole) if j == int(i) else x for j, x in enumerate(v))
    elif rest:
        new = moved(v, rest, whole)
    else:
        new = _other(whole, v)
    return dataclasses.replace(obj, **{name: new})


E = everything()
LEAVES = A.leaves(E)
#: `version` is never moved alone: it says which keys the object writes, and a
#: verb moves it with them (a Codex at 15 holding 14's `reliability` is refused)
PATHS = [p for p in LEAVES if p != "version"]


def _under(*aspects: str) -> set[str]:
    # a field with no row yet is the first test's to name, not an import error
    return {f for f in A.fields() if A.row_of(f) is not None and A.aspect_of(f) in aspects}


# ---- the table itself ---------------------------------------------------------

def test_every_field_of_the_codex_is_under_exactly_one_row():
    fields = A.fields()
    assert len(fields) == len(set(fields)) > 100
    none = [f for f in fields if A.row_of(f) is None]
    assert not none, (f"{none}: a field of the Codex with no aspect. Say in app/hold/aspects.py `HOME` "
                      f"which question it answers — and see which comparisons below must hear it")
    # exactly one: a row and the `x.*` above it never both claim a field unseen
    assert all(A.HOME[A.row_of(f)] == A.aspect_of(f) for f in fields)


def test_every_row_holds_a_field_and_every_aspect_is_said():
    holding = {A.row_of(f) for f in A.fields()}
    idle = [r for r in A.HOME if r not in holding]
    assert not idle, f"{idle}: a row of `HOME` whose field is gone, or that a longer row covers whole"
    assert set(A.HOME.values()) == set(A.ASPECTS) == set(A.WHAT)
    for r in A.READS:
        assert r.aspect in A.ASPECTS and r.why and all(h in A.HOME for h in r.homes)
        assert all(A.HOME[h] != r.aspect for h in r.homes), "it reads ANOTHER aspect's field"


def test_a_field_with_no_row_is_refused_by_name():
    with pytest.raises(KeyError, match="a field of the Codex with no aspect"):
        A.aspect_of("space.something_new")
    assert A.aspect_of("layers[3].chunker.params") == "cut"
    assert A.aspect_of("space.encoder.engine.env") == "engine", "the longest row"
    assert A.aspect_of("space.encoder.weights") == "space"


def test_the_fixture_holds_every_field():
    held = {A.pattern(p) for p, v in LEAVES.items() if v is not None}
    assert held == set(A.fields()), (
        f"`everything()` lacks {sorted(set(A.fields()) - held)}: a field nothing here moves is a "
        f"field no comparison is held to")


# ---- the identities -----------------------------------------------------------

def test_space_id_is_the_space_the_cut_and_the_cleaning():
    """09 §9.3, by moving each field: `space_id` moves for the fields of the
    `space` and `cut` aspects and for `cleaning_version`, and for no other."""
    for p in PATHS:
        does = moved(E, p).space_id != E.space_id
        assert does == A.in_space_id(A.pattern(p), E.version), (p, "moves it" if does else "does not")
    assert {f for f in A.fields() if A.in_space_id(f)} == _under("space", "cut") | {"cleaning_version"}


def test_below_version_3_the_engine_image_is_inside_space_id():
    two = F.pubmed_v2()
    for p in ("space.encoder.image", "space.query.encoder.image"):
        assert moved(two, p).space_id != two.space_id and A.in_space_id(p, two.version)
        assert not A.in_space_id(p)
    assert moved(two, "space.encoder.weights").space_id != two.space_id
    assert moved(two, "space.tolerance").space_id == two.space_id


#: An encoder is written as its ENGINE or as its image, never both (09 §9.3):
#: beside an engine the image is not in the object.
NOT_WRITTEN_BESIDE_AN_ENGINE = {"space.encoder.image", "space.query.encoder.image"}


def test_collection_id_is_everything_but_the_descriptive_block():
    for p in PATHS:
        pat = A.pattern(p)
        does = moved(E, p).collection_id != E.collection_id
        want = A.in_collection_id(pat) and pat not in NOT_WRITTEN_BESIDE_AN_ENGINE
        assert does == want, (p, "moves it" if does else "does not")
    outside = {f for f in A.fields() if not A.in_collection_id(f)}
    assert outside == {"descriptive.title", "descriptive.summary", "space.query.encoder.label"}
    two = F.pubmed_v2()
    for p in NOT_WRITTEN_BESIDE_AN_ENGINE:
        assert moved(two, p).collection_id != two.collection_id, "the version-2 shape writes it"


# ---- the comparison -----------------------------------------------------------

def test_the_same_codex_differs_in_nothing():
    assert A.differing(E, E) == {x: [] for x in A.ASPECTS}
    assert A.same(E, E, *A.ASPECTS)


def _rule_reads(p: str) -> bool:
    return A.READS[0].of(moved(E, p)) != A.READS[0].of(E)


def test_one_field_moved_is_told_under_its_aspect_and_nowhere_else():
    for p in PATHS:
        got = {(x, q) for x, qs in A.differing(E, moved(E, p)).items() for q in qs}
        want = {(A.aspect_of(p), p)}
        if _rule_reads(p):
            want.add(("cut", A.READS[0].name))
        assert got == want, p


def test_the_cut_reads_the_credits_through_its_rule():
    """wikipedia-nemo, 2026-12-18: one rule over two coverages is two cuts."""
    heard = {A.pattern(p) for p in PATHS if _rule_reads(p)}
    assert heard == {"layers[].rule", "credits[].kind", "credits[].archive", "credits[].coverage"}
    archive = next(p for p in PATHS if p.endswith(".coverage") and LEAVES[p.replace("coverage", "kind")] == "archive")
    other = moved(E, archive)
    assert A.differs(E, other, "cut") == [A.READS[0].name]
    assert A.differs(E, other, "credits") == [archive]
    assert A.same(E, other, "records", "space", "engine")
    # a rule that names no archive reads the record alone
    plain = dataclasses.replace(E, layers=(Layer(Chunker("abstract", 1, {}), "default", {"form": "text"}),))
    assert A.same(plain, moved(plain, archive), "cut")


def test_a_block_one_of_them_lacks_differs_field_by_field():
    spaceless = dataclasses.replace(E, space=None)
    d = A.differing(E, spaceless)
    lost = [p for p in LEAVES if p.startswith("space.")]
    assert sorted(q for qs in d.values() for q in qs) == sorted(lost)
    assert d["records"] == [] and len(d["engine"]) > 20 and d["space"]
    more = dataclasses.replace(E, layers=E.layers + (Layer(Chunker("fixed", 1, {}), "x", {"form": "text"}),))
    d = A.differing(E, more)
    assert d["cut"] == ["layers[2].chunker.id", "layers[2].chunker.version", "layers[2].chunker.params",
                        "layers[2].rule", A.READS[0].name], "a rule more is an input more"
    assert d["space"] == ["layers[2].input"]


def test_an_aspect_is_asked_by_its_name():
    other = moved(moved(E, "space.dim"), "parser.version")
    assert A.differs(E, other, "space") == ["space.dim"]
    assert A.differs(E, other, "space", "records") == ["parser.version", "space.dim"], "the aspects' order"
    assert A.same(E, other, "cut", "engine", "travel", "lineage", "credits", "description")
    for bad in ((), ("spaces",), ("space", "layers")):
        with pytest.raises(ValueError, match="an aspect is one of"):
            A.differs(E, other, *bad)


# ---- the comparisons of app/, held to the aspects ------------------------------
#
# What each one HEARS, measured by moving every field, against what it is
# stated to hear: aspects, less the fields named with the reason, plus the
# ones named with theirs. A comparison that stops hearing a field, and a new
# field of an aspect it compares, both fail here.

#: what the layer rule reads of the credits (`aspects.READS`)
THE_RULE_READS = {"credits[].kind", "credits[].archive", "credits[].coverage"}
#: the fields of `space_id` (tested above)
SPACE_ID = _under("space", "cut") | {"cleaning_version"}
FIGURES_SIDE = {"space.figures.projector", "space.figures.input"}
#: 02 §2.7: "a sister may change only what no record depends on" — five blocks
SISTER_BLOCKS = ("space.", "layers[].", "update.", "work.", "facets[].")
#: the text reference: the build, the weights, the set, both hashes, the envelope
TEXT_REFERENCE = ({f for f in A.fields() if f.startswith("space.encoder.engine.")}
                  | {"space.encoder.weights", "space.calibration.set", "space.calibration.vectors",
                     "space.calibration.query_vectors", "space.envelope"})

HEARS = {
    # 02 §2.7's list and the cut, the rule's input with it
    "seed:record_differences": (seed.record_differences, _under("records", "cut") | THE_RULE_READS),
    # A1: the text function. NOT the layers' input form, which A1 admits by
    # name; NOT the figures side, which `figures_side_lost` is asked beside it
    # (A1m admits a side added). The cleaning is inside `space_id`.
    "carry:space_differences": (carry.space_differences,
                                (_under("space") - {"layers[].input"} - FIGURES_SIDE) | {"cleaning_version"}),
    "carry:figures_side_lost": (carry.figures_side_lost, FIGURES_SIDE),
    # A1k and the refit: the layers whole, their input form with them
    "carry:layers_version_only": (carry.layers_version_only, _under("cut") | {"layers[].input"}),
    "refit:layers_refit_only": (refit.layers_refit_only, _under("cut") | {"layers[].input"}),
    # NOT the figure reference: `carry_calibration` reads it back after the
    # copy and takes first the source that holds it (2026-12-18)
    "collection:_same_reference": (collection._same_reference, TEXT_REFERENCE),
    "codex:_sister_changes": (cx._sister_changes, {f for f in A.fields() if f.startswith(SISTER_BLOCKS)}),
    # a re-creation's three answers
    "recreate:differences[space]": (lambda a, b: recreate.differences(a, b)["space"], SPACE_ID),
    "recreate:differences[records]": (lambda a, b: recreate.differences(a, b)["records"],
                                      _under("records", "cut") | THE_RULE_READS),
    # every written field but the title and what the engine's run computes
    "recreate:differences[changed]": (
        lambda a, b: recreate.differences(a, b)["changed"],
        {f for f in A.fields() if A.in_collection_id(f)} - NOT_WRITTEN_BESIDE_AN_ENGINE - {"version"}
        - {"space.calibration.vectors", "space.calibration.query_vectors", "space.envelope"}),
    "recreate:same_text_space": (lambda a, b: recreate.same_text_space(a.space_id, b), SPACE_ID),
    # the space a refit LEAVES (stage 4: what names it and no id is swept for, `change.naming`)
    "refit:_old_space": (lambda a, b: refit._old_space(a, b) is None, SPACE_ID),
}


@pytest.mark.parametrize("name", sorted(HEARS))
def test_a_comparison_hears_what_it_is_stated_to(name):
    fn, stated = HEARS[name]
    quiet = fn(E, E)
    heard = {A.pattern(p) for p in PATHS if fn(E, moved(E, p)) != quiet}
    assert heard == stated, (
        f"{name}: hears {sorted(heard - stated)} beyond what is stated and is deaf to "
        f"{sorted(stated - heard)}. A field of an aspect it compares is compared, or `HEARS` says "
        f"why not")


def test_origin_only_adds_reads_the_origin_alone():
    """A1d is a statement about one block: with files added it holds, and no
    other field's move changes its answer."""
    spec = dict(E.origin.spec, files=["a"], filters=[])
    a = dataclasses.replace(E, origin=dataclasses.replace(E.origin, spec=spec))
    b = dataclasses.replace(E, origin=dataclasses.replace(E.origin, spec=dict(spec, files=["a", "b"])))
    assert carry.origin_only_adds(a, b) and not carry.origin_only_adds(a, a)
    for p in PATHS:
        if not p.startswith("origin."):
            assert carry.origin_only_adds(a, moved(b, p)), p
    assert not carry.origin_only_adds(a, moved(b, "origin.unit"))
    assert all(A.aspect_of(f) == "records" for f in A.fields() if f.startswith("origin."))


def test_what_a_weights_refit_may_change_is_named_in_the_aspects():
    """`reweigh.ALLOWED` is written in the object's own paths: each is a field
    here, of the space (the weights), the description (a label) or the
    lineage (an id that follows)."""
    from app.hold import reweigh
    written = {"replaces.codex": "replaces.codex", "derivation.from": "derivation.from_",
               "step_of.collection_id": "step_of", "step_of.method.model.weights": "step_of"}
    for path in reweigh.ALLOWED:
        assert A.aspect_of(written.get(path, path)) in ("space", "description", "lineage"), path


# ---- no comparison outside the table ------------------------------------------

#: Functions of app/ that take two Codexes and are NOT a comparison of their
#: fields: they move, write or build from both.
NOT_A_COMPARISON = {
    "hold.annotations:build_codex", "hold.carry:_carry_cpu_reference", "hold.carry:_carry_cursors",
    "hold.carry:derived_state", "hold.carry:_reconciled_by_proof", "hold.carry:_repin",
    "hold.codex:validate", "hold.codex:_validate_against_predecessor", "hold.collection:write",
    "hold.collection:imported_archive", "hold.collection:derive", "hold.collection:_truncated_reference",
    "hold.recreate:refusal", "hold.recreate:rebuilt", "hold.refit:with_archive_credits",
    "hold.refit:moved_holdings", "hold.refit:stored_cut_refusal", "hold.refit:_changed_of",
    "hold.refit:_replace_codex", "hold.refit:_steps", "hold.refit:_acts", "hold.refit:rekey",
    "hold.refit:_resign_attestations", "hold.refit:_spaces_of", "hold.seed:refuse_unless_same_records",
    "surfaces.louise:_inherited_encoder", "surfaces.louise:_acceptance",
}
#: The comparisons: `HEARS`, and the ones with a test of their own above.
COMPARISONS = ({"hold." + k.split("[")[0] for k in HEARS}
               | {"hold.aspects:differing", "hold.aspects:differs", "hold.aspects:same",
                  "hold.carry:origin_only_adds", "hold.recreate:differences"}) - {"hold.recreate:same_text_space"}


def _takes_two_codexes() -> set[str]:
    out = set()
    for path in sorted(APP.rglob("*.py")):
        module = ".".join(path.relative_to(APP).with_suffix("").parts)
        for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            args = n.args.posonlyargs + n.args.args + n.args.kwonlyargs
            typed = [ast.unparse(a.annotation) for a in args if a.annotation is not None]
            if sum("Codex" in t and "Callable" not in t for t in typed) >= 2:
                out.add(f"{module}:{n.name}")
    return out


def test_every_function_of_two_codexes_is_a_stated_comparison_or_named_as_none():
    found = _takes_two_codexes()
    unknown = found - COMPARISONS - NOT_A_COMPARISON
    assert not unknown, (
        f"{sorted(unknown)}: a function of two Codexes. If it compares their fields, ask "
        f"`aspects.differing` for an aspect, or add it to `HEARS` with what it hears; if it does "
        f"not, name it in NOT_A_COMPARISON")
    gone = (COMPARISONS | NOT_A_COMPARISON) - found
    assert not gone, f"{sorted(gone)}: named here and no longer a function of two Codexes"
