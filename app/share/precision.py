"""A SPACE BELOW HALF PRECISION IS NOT SHAREABLE (operator, 2026-12-06:
"anything below half precision is not shareable"; the same day, choice B:
"anyone if free to create a local sister with a lower quantization, but only
half precision and above can be shared in p2p. Nodes can still export/import
selved/boxed collections with any quantization.that stay local").

Why: for quantized weights llama.cpp's CPU path rounds the activations to 8
bits before the dot product and a card's path does not, so a correct card
vector of a 4-bit space sits about 0.009 from its CPU twin
(docs/notes/near-exact-runs.md §2, measured: 0.991184 on gutenberg's
Qwen3-Embedding-4B Q4_K_M). Between peers, numerical verification cannot tell
a correct vector from a slightly wrong one at that distance
(docs/notes/vector-correction-amendment.md). So a space whose weights are 16-
or 32-bit is shared, and a space at any lower level, Q8_0 included, is held
and searched where it was made. It is never seeded, announced, led, bundled
for peers or taken from one. The STORED vectors count as the weights do
(choice B): a space whose `dtype` is below 16 bits (09 §9.6's i8, i5, i4) is
local too, however it was derived.

LOCAL STAYS OPEN. Anyone may make a lower-precision sister (02 §2.7) and use
it here; a shelved or boxed collection is exported and imported at any
precision, and `hold vectors export|import` move bundles by hand. None of
those is p2p, so none of them asks here (tests/share/test_precision.py names
the modules that may).

THE LEVEL IS THE CODEX'S. It is the weights file its reference engine loaded
(`space.encoder.engine.options.Model`), read by the gate's own
`embedder.quant_level`, and the query encoder's likewise. Where no file is
named, the encoder's `label` is read with the same tag rule. A Codex with no
tag anywhere is full precision, as the gate reads it: a Python backend's
weights. The level is never read from the model server's YAML: the Codex is
what peers share, and what they judge.

`refusal` is THE resolution. Every place that would let a collection leave
the node or come into it asks here (seeder.wants_serving, gossip.leads, the
worker's publisher and attest beat, collections.effective_embed_mode, the
bundle take, share fetch), and the Library shows the same words.
"""
from __future__ import annotations

from typing import Any

from app.hold import embedder

#: the weights levels that are half precision or better (embedder.FULL_PRECISION)
SHAREABLE_LEVELS = embedder.FULL_PRECISION
#: the stored vector types that are (09 §9.3 `dtype`); i8, i5 and i4 are not
SHAREABLE_DTYPES = frozenset({"f16", "f32"})


def level_of(encoder: Any) -> str | None:
    """An encoder's weights level as its Codex states it: the engine's loaded
    file, else its label; None where neither carries a tag."""
    if encoder is None:
        return None
    engine = getattr(encoder, "engine", None)
    if engine is not None:
        found = embedder.quant_level(engine.to_dict() if hasattr(engine, "to_dict") else engine)
        if found:
            return found
    label = getattr(encoder, "label", None)
    if isinstance(label, str) and label:
        tags = embedder._LEVEL.findall(label)
        if tags:
            return tags[-1].upper()
    return None


def below_half(codex: Any) -> tuple[str, str] | None:
    """`(role, level)` of the first part of the space below half precision:
    the `document` encoder's weights, the `query` encoder's, then the stored
    `vectors`' dtype; None for a space that may be shared, or a Codex with no
    space (an annotations collection)."""
    space = getattr(codex, "space", None)
    if space is None:
        return None
    query = getattr(space, "query", None)
    for role, encoder in (("document", getattr(space, "encoder", None)),
                          ("query", getattr(query, "encoder", None) if query is not None else None)):
        level = level_of(encoder)
        if level is not None and level not in SHAREABLE_LEVELS:
            return role, level
    dtype = getattr(space, "dtype", None)
    if isinstance(dtype, str) and dtype and dtype not in SHAREABLE_DTYPES:
        return "vectors", dtype
    return None


def refusal(codex: Any) -> str | None:
    """Why this Codex's collection is not shared, in plain words; None when it
    may be."""
    found = below_half(codex)
    if found is None:
        return None
    role, level = found
    what = {"document": f"its encoder's weights are {level}",
            "query": f"its query encoder's weights are {level}",
            "vectors": f"its vectors are stored as {level}"}[role]
    return (f"not shareable: {what}, below half precision (operator, 2026-12-06). It is held and "
            f"searched here, exported and imported as any collection, and never seeded, announced or "
            f"taken from a peer. A 16-bit sister is shareable.")


def shares(collection: Any) -> bool:
    """The collection's file says `share = true` AND its space may be shared."""
    if not getattr(collection, "share", False):
        return False
    return refusal(getattr(collection, "codex", None)) is None
