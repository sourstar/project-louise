"""THE DEFAULT ENCODER (02 §2.4, 06 §6.6, 07 §7.8; *amended 2026-11-29*).

The operator, verbatim: "Nemotron is the default embedder now"; asked
whether for every new collection or the git ones only, choice "A": every
NEW collection that names no encoder gets Nemotron, with the recipe as
Normattiva runs it, its document prefix included. It replaces 2026-09-18's
"A default embedder is wrong" for CREATION only:

- A recipe that states no `space` block, and copies none with
  `--space-from`, is given `SPACE` whole by `hold collection new` (case
  A): the space the legal collections run (Normattiva was made into
  legi_F's by `--space-from legi`, case J), as docs/notes/legi-recipe.toml
  states it. Its layers stay the plugin's, so its `space_id` is its own
  (02 §2.4).
- What is not the recipe's to type is determined where `new` runs
  (RULE 2): the engine is the one the card's run of these weights states
  (`engine_from_run`; 09 §9.3, the tested build the Codex freezes), the
  tolerance the one `new` measures. Neither is inside `space_id`. A plain
  `create` measures no tolerance, so it refuses such a recipe in plain
  words, naming `new` (`refuse_create`; the Library's route too).
- It is written into the Codex and the file's `[encoder]`, so the
  collection names its encoder from then on like any other, and a later
  change of this default re-pins nothing (invariant 1). A collection FILE
  that names no `[encoder]` is still refused at load (07 §7.8,
  tests/test_no_default_encoder.py): there is no default at run time.
- A recipe that states a `space` is the creator's, never merged with this
  one: half a space under another encoder's weights would be neither.
- D8 (docs/notes/figure-embeddings.md): where the recipe's records carry
  figures (`record_line` ≥ `codex.FIGURES_FROM_LINE`), `apply` gives the
  space the platform's figures side too (`FIGURES`), and its line says so
  (RULE 2: nothing to type). Its engine is the node's figure load, read by
  `new` as the text engine is; its input the image embedder's own
  (`template.figure_input`). A recipe that states its own `space` under
  these weights is given the figures side too (`add_figures`; operator,
  2026-12-17: "it shall be part of the collections' default template"),
  unless it states its own.

Not touched: a held collection keeps its encoder; a re-creation keeps its
predecessor's space, a sister and a step-sister their source's; an
annotations collection has none; a deposit collection's is `[deposit]`'s
(02 §2.9). A re-creation whose recipe states no space takes this default
too (amended 2026-12-15, D7) and is held to its predecessor's space by
`recreate.refusal`: it goes on only where this IS that space, or that space
with the figures side added (A1m).

Kept as a Python literal, not a file: it ships in the release, which is
what fixes it (`tests/hold/test_default_space.py` holds it to the legal
recipe byte for byte, so the two cannot drift)."""
from __future__ import annotations

import copy
from typing import Any

from .codex import FIGURES_FROM_LINE, RECORD_LINE_BUILT, CodexError

#: the decision this module is
AMENDED = "2026-11-29"
NAME = "Nemotron"

#: docs/notes/legi-recipe.toml's [space], without its comments: the space
#: legi_F was created in and Normattiva, NeuRIS and EUR-Lex5 copied
SPACE: dict[str, Any] = {
    "dim": 2048,
    "dtype": "f16",
    # 8191, not 8192: llama.cpp embeds at most context_size - 1 tokens
    "ctx": 8191,
    "cut": "tokens",
    "pooling": "mean",
    "normalise": True,
    "exactness": "exact",
    "epoch": "0",
    "evaluation": "",
    "calibration": {
        "set": "sha256:7d06a2f6a4a773da01a517cb30571cac421753df3e30b20fca4716e5441fbf0f",
        "quorum": {"n": 16, "min_pass": 12},
    },
    "document": {"instruction": "passage: "},
    "query": {"instruction": "query: "},
    "encoder": {
        "weights": "sha256:4674136052a25acb2e9aeaf6f6deaeefe9a5504224f696fba56aacd404c38bce",
        # Nemotron 3.5.1 (operator, 2026-12-14): the GGUF above is 09596ced…'s
        # tensors byte for byte, its descriptive keys renamed
        # (tools/gguf_rename.py) — the same space, adopted by the weights
        # refit (`hold collection refit-weights`, RULE 1).
        "label": "Nemotron 3.5.1 Embed 1B (the tensors of nvidia/Nemotron-3-Embed-1B-BF16 c0c9fea9; "
                 "f16 GGUF, llama.cpp 3f8af15a; vega-nemotron-3-embed-1b)",
    },
}


#: D8 (docs/notes/figure-embeddings.md, 2026-12-13): the figures side the
#: platform gives a space whose records carry figures — the text weights above
#: with Nemotron-3.5-Embed's projector (the transplant measured on the B70,
#: #93), the figure reference over the platform's figure set (09 §9.12). Its
#: engine is the node's figure load, read there as the text engine is. A space
#: with this side is still the default: the side makes figure vectors and no
#: document vector (A1m). The projector is Nemotron 3.5.1's (2026-12-14):
#: 646fcaf1…'s tensors byte for byte, its descriptive keys renamed. No `input`:
#: the IMAGE EMBEDDER carries its own (operator, 2026-12-15; D10) — 1,120 px
#: (D9), bicubic, on its 28-pixel grid — given by `template.figure_input`
#: from app/hold/image_embedders.py.
FIGURES: dict[str, Any] = {
    "projector": "sha256:4f0eace17a7ad68f10dfd65970ded4980a02a3f8f3ef715186e374ba049a34bf",
    "calibration": {"set": "sha256:2922d3dd6328a7326c09c75df34c574c2120553777ba049c1acc84ba217b69fa"},
}


def space() -> dict[str, Any]:
    """A copy of the default space block: a caller's change never reaches
    the next collection's."""
    return copy.deepcopy(SPACE)


def apply(recipe: dict[str, Any], *, space_from: str | None = None) -> str | None:
    """Give `recipe` the default space where it states none and copies none.

    Returns the line to say (RULE 2: what the node decided, in plain words),
    or None where the recipe's own space, or `space_from`'s, stands."""
    if space_from or recipe.get("space") is not None:
        return None
    recipe["space"] = space()
    line = (f"space: the platform's default encoder, {NAME} "
            f"({SPACE['encoder']['weights'][:23]}…, ctx {SPACE['ctx']} by {SPACE['cut']}, "
            f"document instruction {SPACE['document']['instruction']!r}; operator, {AMENDED})")
    if _carries_figures(recipe):
        recipe["space"]["figures"] = copy.deepcopy(FIGURES)
        line += (f", with the platform's figures side (projector {FIGURES['projector'][:23]}…, "
                 f"figure set {FIGURES['calibration']['set'][:23]}…; D8), as the records carry "
                 f"figures (record_line {recipe.get('record_line')})")
    return line + ": the recipe states no [space]"


def add_figures(recipe: dict[str, Any]) -> str | None:
    """THE FIGURES SIDE IS PART OF THE DEFAULT TEMPLATE (operator, 2026-12-17:
    "It must be an architectural requirement, it shall be part of the
    collections' default template"). A recipe that states its OWN space —
    EUR-Lex's, gutenberg's, copied from the legal recipe — whose text weights
    are the platform's image embedder's ({NAME}) and whose records carry
    figures is given `FIGURES` too, as `apply` gives a defaulted space; a
    space that states its own figures side keeps it. Another encoder's space
    is left as it is: the platform has no image side for its weights, and
    the card says so. Returns the line to say (RULE 2), or None.

    It amends this module's earlier "a recipe that states its own `space`
    states its own figures side, or none": a collection whose records carry
    figures now gets their vectors unless its encoder cannot make them."""
    sp = recipe.get("space")
    if not isinstance(sp, dict) or "figures" in sp or not _carries_figures(recipe):
        return None
    if (sp.get("encoder") or {}).get("weights") != SPACE["encoder"]["weights"]:
        return None
    sp["figures"] = copy.deepcopy(FIGURES)
    return (f"space: the platform's figures side added (projector {FIGURES['projector'][:23]}…, "
            f"figure set {FIGURES['calibration']['set'][:23]}…; D8), as the records carry figures "
            f"(record_line {recipe.get('record_line')}) and the space's weights are {NAME}'s")


def _carries_figures(recipe: dict[str, Any]) -> bool:
    """Do the recipe's records carry figures (09 §9.3 `record_line`)? An
    unreadable line is not judged here: `template._record_line` refuses it."""
    try:
        return int(recipe.get("record_line", RECORD_LINE_BUILT)) >= FIGURES_FROM_LINE
    except (TypeError, ValueError):
        return False


def refuse_create(recipe: dict[str, Any], *, space_from: str | None = None) -> None:
    """`hold collection create` (and the Library's route, its client) for a
    recipe that would take the default: refused in plain words, before
    anything is asked or written. The default space states no tolerance —
    "measured by `new`, never typed", as the legal recipe it is says — and
    `create` measures none; `new`, the one workflow (case A of
    docs/notes/new-collection.md), measures it and takes the default whole."""
    if space_from or recipe.get("space") is not None:
        return
    raise CodexError(
        f"the recipe states no [space], so this collection takes the default encoder, {NAME} "
        f"(operator, {AMENDED}; 02 §2.4), whose tolerance is measured, never typed. `create` "
        f"measures none: create it with the one workflow, which does — `louise hold collection "
        f"new <plugin> --recipe FILE --name NAME --encoder URL --api vega --embed-model "
        f"vega-nemotron-3.5.1-embed-1b` (POST /api/hold/collection/new). Nothing was created")


def is_default(space_block: Any) -> bool:
    """Is this recipe space the default one, engine and tolerance aside — and
    the platform's figures side (`FIGURES`, its engine aside), where it has one?"""
    if not isinstance(space_block, dict):
        return False
    mine = copy.deepcopy(space_block)
    mine.pop("tolerance", None)
    if isinstance(mine.get("encoder"), dict):
        mine["encoder"].pop("engine", None)
    if "figures" in mine:
        side = mine.pop("figures")
        if not isinstance(side, dict):
            return False
        side.pop("engine", None)
        if side != FIGURES:
            return False
    return mine == SPACE


def engine_from_run(space_block: dict[str, Any], stated: Any, *, endpoint: str) -> bool:
    """Write the engine the node's run states into a default space that has
    none (09 §9.3: the engine the creator tested, frozen in the Codex).
    `stated` is `run_check.stated_run`'s answer for the card. Refused where
    that run loads other weights: the endpoint is not this encoder, and its
    engine would describe another function. Returns whether it wrote."""
    enc = space_block["encoder"]
    if isinstance(enc.get("engine"), dict):
        return False
    if stated.weights != enc["weights"]:
        raise CodexError(
            f"{endpoint} runs weights {str(stated.weights)[:23]}…, and the default encoder "
            f"({NAME}) is {enc['weights'][:23]}…: name the endpoint that serves {NAME}, or state "
            f"the recipe's own [space]")
    enc["engine"] = dict(stated.engine)
    return True
