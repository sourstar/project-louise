"""A SPACE BELOW HALF PRECISION IS NOT SHAREABLE (operator, 2026-12-06:
"anything below half precision is not shareable").

Why: for quantized weights llama.cpp's CPU path rounds the activations to 8
bits before the dot product and a card's path does not, so a correct card
vector of a 4-bit space sits about 0.009 from its CPU twin
(docs/notes/near-exact-runs.md §2, measured: 0.991184 on gutenberg's
Qwen3-Embedding-4B Q4_K_M). Between peers, numerical verification cannot tell
a correct vector from a slightly wrong one at that distance
(docs/notes/vector-correction-amendment.md). So a space whose weights are 16-
or 32-bit is shared, and a space at any lower level, Q8_0 included, is held
and searched where it was made. It is never seeded, announced, led, bundled
for peers or taken from one.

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

#: the levels that are half precision or better (embedder.FULL_PRECISION)
SHAREABLE_LEVELS = embedder.FULL_PRECISION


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
    """`(role, level)` of the first encoder of the space stored below half
    precision (`document`, then `query`); None for a space that may be shared,
    or a Codex with no space (an annotations collection)."""
    space = getattr(codex, "space", None)
    if space is None:
        return None
    query = getattr(space, "query", None)
    for role, encoder in (("document", getattr(space, "encoder", None)),
                          ("query", getattr(query, "encoder", None) if query is not None else None)):
        level = level_of(encoder)
        if level is not None and level not in SHAREABLE_LEVELS:
            return role, level
    return None


def refusal(codex: Any) -> str | None:
    """Why this Codex's collection is not shared, in plain words; None when it
    may be."""
    found = below_half(codex)
    if found is None:
        return None
    role, level = found
    side = "its encoder" if role == "document" else "its query encoder"
    return (f"not shareable: {side}'s weights are {level}, below half precision (operator, "
            f"2026-12-06). It is held and searched here, and never seeded, announced or taken from a "
            f"peer. Re-embedding it with a 16-bit encoder makes it shareable.")


def shares(collection: Any) -> bool:
    """The collection's file says `share = true` AND its space may be shared."""
    if not getattr(collection, "share", False):
        return False
    return refusal(getattr(collection, "codex", None)) is None
