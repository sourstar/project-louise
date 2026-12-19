"""The Codex, BY ASPECT: which question each of its fields answers, said
once (docs/notes/architecture-layout.md §5.3).

WHY. Two Codexes are compared wherever a collection is carried, derived,
re-created, refitted or reweighed, and each of those comparisons listed the
fields it thought mattered. A list of fields ALLOWS BY DEFAULT: a field it
does not name is a field it does not see, and nothing fails when the Codex
gains one. wikipedia-nemo's chunks FAIL (2026-12-18) was that: an input of
the cut — the archive coverage a layer's rule reads, in the credits — that
no comparison named.

WHAT IS HERE.
  `HOME`       every field of the Codex, by its path, in exactly ONE aspect.
               A field added to the Codex without a row fails
               tests/hold/test_aspects.py, and so does a row whose field is
               gone.
  `READS`      what an aspect reads that is another aspect's field, computed
               (the cut reads the credits through `layers.rule_input`).
  `differing`  the paths that differ between two Codexes, per aspect, the
               computed inputs with them. A caller asks for an aspect; a
               field it never heard of is in the answer.
  `in_space_id`, `in_collection_id`
               which fields each identity is a function of, stated from the
               aspects and tested by moving every field in turn.

A PATH is the dataclass path: `space.encoder.engine.args`,
`layers[0].chunker.version`; its PATTERN is the path with the index left out
(`layers[].chunker.version`). The object as it is written (09 §9.3) spells a
few of them otherwise — `license.class`, `space.document.instruction`,
`space.calibration.quorum` — and writes one not at all
(`space.query.encoder.label`).

THE STANDARD ALTERNATIVE (CLAUDE.md, "do not reinvent the wheel"): a schema
language with field annotations (JSON Schema's own keywords, or pydantic's
`Field(json_schema_extra=…)`) would carry the aspect beside each field's
type. Adopting it means moving the Codex's 25 dataclasses onto it, a rewrite
of the module every byte of identity is computed in; it would pay when the
Codex is validated from a published schema. Until then the fields are read
from the dataclasses with `dataclasses.fields` and `typing.get_type_hints`,
the standard library's own calls.
"""
from __future__ import annotations

import dataclasses
import re
import typing
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Callable, Iterator

from . import codex as cx
from .codex import Codex

#: The aspects, in the order a difference is told in.
ASPECTS = ("records", "cut", "space", "engine", "travel", "lineage", "credits", "description")

WHAT = {
    "records": "what decides a record byte (02 §2.7's list, and `record_line`)",
    "cut": "which chunks a record is cut into: each layer's chunker and the rule that gives it "
           "its documents",
    "space": "the function from a chunk to its vector: the weights and the settings, how the "
             "window is measured and the form a chunk reaches the encoder in (09 §9.3's "
             "`space_id`, less the cut and the cleaning)",
    "engine": "how the reference vectors were computed, and those vectors: the engine, the "
              "calibration set and its hashes, the envelope",
    "travel": "the contract around the data between peers: the format, the cadence, the work "
              "rate, the checks, the tolerance, who may publish and embed",
    "lineage": "the collections this one stands on, and how: a mother, a sister, a replaced "
               "Codex, a derivation, the targets of an annotations collection, a step-sister's "
               "source and method",
    "credits": "who is credited, and for what coverage (02 §2.7)",
    "description": "what is said about the collection and decides no record, chunk or vector: "
                   "its title, the filters, the plugin's descriptor, a label, a claimed score, "
                   "the reliability index",
}

#: A field's path pattern -> its aspect. `x.*` is everything under `x`; a
#: longer row wins over a shorter. EVERY FIELD IS UNDER EXACTLY ONE ROW AND
#: EVERY ROW HOLDS A FIELD (tests/hold/test_aspects.py).
HOME: dict[str, str] = {
    # -- records: 02 §2.7, "everything that decides a record byte it keeps"
    "plugin": "records",
    "origin.*": "records",
    "toolchain.platform_image": "records",
    "parser.*": "records",
    "cleaning_version": "records",
    "slicing": "records",
    "license.*": "records",
    "privacy": "records",
    "erasure": "records",
    "modality": "records",
    "record_line": "records",
    # -- cut
    "layers[].chunker.*": "cut",
    "layers[].rule": "cut",
    # -- space
    "layers[].input": "space",              # the form the chunk is fed in: the same chunks
    "space.encoder.weights": "space",
    "space.dim": "space",
    "space.dtype": "space",
    "space.ctx": "space",
    "space.cut": "space",                   # how the window is measured at the encoder: the same chunks
    "space.pooling": "space",
    "space.normalise": "space",
    "space.query.encoder.weights": "space",
    "space.query.instruction": "space",
    "space.epoch": "space",
    "space.document_instruction": "space",
    "space.figures.projector": "space",
    "space.figures.input": "space",
    # -- engine: "how the reference was computed" (09 §9.3)
    "space.encoder.image": "engine",
    "space.encoder.engine.*": "engine",
    "space.query.encoder.image": "engine",
    "space.query.encoder.engine.*": "engine",
    "space.calibration.set": "engine",
    "space.calibration.vectors": "engine",
    "space.calibration.query_vectors": "engine",
    "space.envelope": "engine",
    "space.figures.engine.*": "engine",
    "space.figures.calibration": "engine",
    # -- travel: "the contract around the function" (09 §9.3), and around the data
    "version": "travel",
    "protocol_version": "travel",
    "space.tolerance": "travel",
    "space.calibration.n": "travel",
    "space.calibration.min_pass": "travel",
    "space.exactness": "travel",
    "work.*": "travel",
    "validation.*": "travel",
    "update.*": "travel",
    "publication": "travel",
    "certifier.*": "travel",
    "embedding": "travel",
    "succession": "travel",
    "content": "travel",
    # -- lineage
    "toolchain.mother_platform_image": "lineage",   # a daughter's statement about her mother
    "continues": "lineage",
    "continues_through": "lineage",
    "origin_reachable_until": "lineage",
    "derived_from": "lineage",
    "space_from": "lineage",
    "derivation.*": "lineage",
    "replaces.*": "lineage",
    "annotates[].*": "lineage",
    "step_of": "lineage",
    # -- credits
    "credits[].*": "credits",
    # -- description
    "descriptive.*": "description",
    "facets[].*": "description",
    "profile": "description",
    "space.encoder.label": "description",
    "space.query.encoder.label": "description",
    "space.evaluation": "description",
    "reliability": "description",
}


# --------------------------------------------------------------------------
# the fields, read from the dataclasses

def _held(tp: Any) -> tuple[type | None, bool]:
    """The dataclass a field's type holds and whether as a tuple of them:
    `Space | None` -> (Space, False), `tuple[Layer, ...]` -> (Layer, True),
    anything else -> (None, False), a leaf."""
    args = [a for a in typing.get_args(tp) if a is not type(None)]
    if dataclasses.is_dataclass(tp):
        return tp, False
    if typing.get_origin(tp) is tuple:
        inner = [a for a in args if a is not Ellipsis]
        return (inner[0], True) if len(inner) == 1 and dataclasses.is_dataclass(inner[0]) else (None, False)
    if args and typing.get_origin(tp) is not dict:          # a union: its one dataclass arm
        held = [h for h in map(_held, args) if h[0] is not None]
        return held[0] if len(held) == 1 else (None, False)
    return None, False


@lru_cache(maxsize=None)
def _shape(cls: type) -> tuple[tuple[str, type | None, bool], ...]:
    hints = typing.get_type_hints(cls, vars(cx))
    return tuple((f.name, *_held(hints[f.name])) for f in dataclasses.fields(cls))


def _patterns(cls: type, at: str) -> Iterator[str]:
    for name, sub, many in _shape(cls):
        here = f"{at}.{name}" if at else name
        if sub is None:
            yield here
        else:
            yield from _patterns(sub, here + "[]" if many else here)


@lru_cache(maxsize=None)
def fields() -> tuple[str, ...]:
    """Every field of the Codex, as a path pattern, in the dataclasses' order."""
    return tuple(_patterns(Codex, ""))


def pattern(path: str) -> str:
    return re.sub(r"\[\d+\]", "[]", path)


@lru_cache(maxsize=None)
def row_of(pat: str) -> str | None:
    """The row of `HOME` a pattern is under: itself, or the longest `x.*`."""
    if pat in HOME:
        return pat
    best = None
    for row in HOME:
        if row.endswith(".*") and pat.startswith(row[:-1]) and (best is None or len(row) > len(best)):
            best = row
    return best


def aspect_of(path: str) -> str:
    row = row_of(pattern(path))
    if row is None:
        raise KeyError(f"{path}: a field of the Codex with no aspect (app/hold/aspects.py `HOME`)")
    return HOME[row]


def _leaves(obj: Any, at: str) -> Iterator[tuple[str, Any]]:
    for name, sub, many in _shape(type(obj)):
        here = f"{at}.{name}" if at else name
        v = getattr(obj, name)
        if sub is None:
            yield here, v
        elif v is None:
            continue                                # an absent block: none of its fields
        elif many:
            for i, x in enumerate(v):
                yield from _leaves(x, f"{here}[{i}]")
        else:
            yield from _leaves(v, here)


def leaves(codex: Codex) -> dict[str, Any]:
    """`codex`'s fields by path, in order. A block that is absent (`space`
    on an annotations Codex, no `certifier`) contributes none."""
    return dict(_leaves(codex, ""))


# --------------------------------------------------------------------------
# what an aspect reads beyond its own fields

@dataclass(frozen=True)
class Reads:
    aspect: str                              # the aspect that reads
    name: str                                # how a difference is told
    of: Callable[[Codex], Any]               # what it reads, computed
    homes: tuple[str, ...]                   # the rows it is computed from
    why: str


def _rule_inputs(c: Codex) -> list[Any]:
    from app.format import layers as layers_mod
    return [layers_mod.rule_input(c, l.rule) for l in c.layers]


READS: tuple[Reads, ...] = (
    Reads("cut", "layers[].rule (what it reads of the credits)", _rule_inputs, ("credits[].*",),
          "an `archive:<id>` rule puts a document in its layer by that archive's coverage, which "
          "the credits declare: one rule over two coverages is two cuts (wikipedia-nemo, "
          "2026-12-18; `layers.rule_input`)"),
)


# --------------------------------------------------------------------------
# the comparison

_ABSENT = object()


def differing(a: Codex, b: Codex) -> dict[str, list[str]]:
    """The paths at which `a` and `b` differ, per aspect, in order; a field
    one of them does not have (a layer more, no `space`) differs. Each
    aspect's computed inputs (`READS`) are with it, by their name. Every
    aspect is a key; `[]` is "the same in this"."""
    la, lb = leaves(a), leaves(b)
    out: dict[str, list[str]] = {x: [] for x in ASPECTS}
    for path in [*la, *(p for p in lb if p not in la)]:
        if la.get(path, _ABSENT) != lb.get(path, _ABSENT):
            out[aspect_of(path)].append(path)
    for r in READS:
        if r.of(a) != r.of(b):
            out[r.aspect].append(r.name)
    return out


def differs(a: Codex, b: Codex, *aspects: str) -> list[str]:
    """The differing paths of the aspects asked, in the aspects' order."""
    unknown = [x for x in aspects if x not in ASPECTS]
    if unknown or not aspects:
        raise ValueError(f"an aspect is one of {', '.join(ASPECTS)}; asked {aspects!r}")
    d = differing(a, b)
    return [p for x in ASPECTS if x in aspects for p in d[x]]


def same(a: Codex, b: Codex, *aspects: str) -> bool:
    return not differs(a, b, *aspects)


# --------------------------------------------------------------------------
# the identities, from the aspects

def in_space_id(pat: str, version: int = cx.CODEX_VERSION) -> bool:
    """Is `space_id` a function of this field (09 §9.3)? The function and
    what is fed to it: the `space` and `cut` aspects and `cleaning_version`;
    below version 3 the encoders' images too."""
    if pat == "cleaning_version" or aspect_of(pat) in ("space", "cut"):
        return True
    return version < cx.ENGINE_VERSION and pat in ("space.encoder.image", "space.query.encoder.image")


#: The fields `collection_id` is NOT a function of: the descriptive block
#: ("the one key outside `collection_id`", 09 §9.3) and the one field the
#: object does not write.
OUTSIDE_COLLECTION_ID = ("descriptive.*", "space.query.encoder.label")


def in_collection_id(pat: str) -> bool:
    return row_of(pat) not in OUTSIDE_COLLECTION_ID and pat not in OUTSIDE_COLLECTION_ID
