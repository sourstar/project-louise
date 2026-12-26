"""ONE LOAD SERVES TEXT AND FIGURES (operator, 2026-12-25, through München:
"it is a waste of space to have 2 models when we can have only one: the text
only model shall be used when no collection using images is in use";
docs/notes/one-nemotron-load.md).

THE SELECTION, PER ENCODER (its server and the model its file names): while
a held, served collection of that encoder has a figures side and its Images
box ticked (`collections.figures_embed_of`, the operator's choice 1 A), its
text — every collection of that encoder, document and query sides — is sent
to the figures load (`embeddings.figures_model_of`), and the text-only load is
not named, so the sweep unloads it. Otherwise the text-only load serves, and
the figures load is named by nobody.

GATED BEFORE IT IS CHOSEN (V1, V2). The figures load serving text is a run of
its own (its args carry the projector). It is chosen only once its run — the
one the gate last stated for that load (`runs.load_run`) — has a passing
statement for the space of every held collection of the encoder, for each
role the collection gates. A run not yet gated, or one that failed any space,
keeps every collection of the encoder on the text-only load: never one
collection on each, which would put both loads on the card. A run that
changes after it was chosen is the ordinary case of 03 §3.3: its answers
defer and the gate runs at once.

`collections.recipe_for` calls `apply`, so every reader — the request, the
query path, the sweep, the keeper, the gate and its twin, the card — names
what this decides (invariant 10: one resolution function). The selection is
looked at again at most every TEXT_LOAD_LOOK_S, keyed on the collections
directory's path (CLAUDE.md: physical identity).

STANDARD, WRITTEN DOWN: this is a blue/green switch between two deployments
of one model, the gate being the health check before traffic moves.
LocalAI's multi-model configs could carry both functions in one entry once a
request can choose a load's projector on or off; then this goes.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, replace
from typing import Any

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Choice:
    """What serves one encoder's text: `model`, and why, in words."""
    model: str
    figures: bool
    why: str


_lock = threading.Lock()
#: (collections directory) -> (when looked, {(server, text model): Choice})
_seen: dict[str, tuple[float, dict[tuple[str, str], Choice]]] = {}


def reset() -> None:
    with _lock:
        _seen.clear()


def _key(url: str | None, model: str | None) -> tuple[str, str] | None:
    from . import model_load
    if not url or not model:
        return None
    return model_load.server_of(url), model


def _roles(c) -> list[str]:
    space = c.codex.space
    return ["document"] + (["query"] if getattr(space.query, "encoder", None) is not None else [])


def _gated(root, c, server: str, figures_model: str, sign: str | None) -> str | None:
    """None when the figures load's last stated run passes every role of
    `c`'s space; else why not, in words."""
    from ..hold import runs as runs_mod
    from . import run_check
    if not runs_mod.applies(c.codex):
        return f"{c.name}'s Codex predates run statements"
    run = runs_mod.load_run(run_check.gate_loads_file(), server, figures_model)
    if run is None:
        return f"{figures_model} has not been gated for text"
    for role in _roles(c):
        body = runs_mod.statements_for_space(root, c.name, c.codex, role, signer=sign).get(run)
        if body is None:
            return f"{figures_model}'s run {run[:23]}… is not gated for {c.name}'s {role} side"
        if not runs_mod.passing(body, c.codex):
            return f"{figures_model}'s run {run[:23]}… FAILED {c.name}'s {role} gate"
    return None


def decide(held: list) -> dict[tuple[str, str], Choice]:
    """{(server, text model): Choice} for every encoder a held collection of
    `held` names. Pure over `held` and the statements on disk."""
    from . import collections as collections_mod, embeddings, run_check
    by_key: dict[tuple[str, str], list] = {}
    wanted: dict[tuple[str, str], tuple[str, str]] = {}
    for c in held:
        r = getattr(c, "embed", None)
        k = _key(getattr(r, "url", None), getattr(r, "model", None))
        if k is None:
            continue
        by_key.setdefault(k, []).append(c)
        try:
            on, _why = collections_mod.figures_embed_of(c)
        except Exception:   # noqa: BLE001 — a box unreadable is a box not ticked
            on = False
        if on and k not in wanted:
            try:
                wanted[k] = (embeddings.figures_model_of(r), c.name)
            except Exception:   # noqa: BLE001 — no figure load can be named
                continue
    out: dict[tuple[str, str], Choice] = {}
    if not by_key:
        return out
    root = run_check._root()
    try:
        sign = run_check.signer()
    except Exception:   # noqa: BLE001
        sign = None
    for k, cs in by_key.items():
        if k not in wanted:
            out[k] = Choice(k[1], False, "no collection of this encoder embeds images")
            continue
        fig, by = wanted[k]
        why_not = None
        for c in cs:
            try:
                why_not = _gated(root, c, k[0], fig, sign)
            except Exception as e:   # noqa: BLE001 — unreadable statements: not gated
                why_not = f"{c.name}'s statements unreadable ({type(e).__name__})"
            if why_not:
                break
        if why_not:
            out[k] = Choice(k[1], False, f"{by} embeds images, but {why_not}: the text-only load serves")
        else:
            out[k] = Choice(fig, True, f"{by} embeds images: {fig} serves text and figures")
    return out


def selection() -> dict[tuple[str, str], Choice]:
    """`decide` over the collections this node serves, looked at again at most
    every TEXT_LOAD_LOOK_S."""
    from ..store import config
    from . import collections as collections_mod
    where = str(collections_mod.collections_dir())
    now = time.monotonic()
    with _lock:
        got = _seen.get(where)
        if got is not None and now - got[0] < config.TEXT_LOAD_LOOK_S:
            return got[1]
    try:
        held = collections_mod.load_all()
        chosen = decide(held)
    except Exception as e:   # noqa: BLE001 — nothing known: the text-only loads, as before
        log.warning("text load: the selection could not be read (%s: %s); the text-only loads serve",
                    type(e).__name__, e)
        chosen = {}
    with _lock:
        before = _seen.get(where)
        _seen[where] = (now, chosen)
    if before is not None:
        for k, ch in chosen.items():
            was = before[1].get(k)
            if was is not None and was.model != ch.model:
                log.info("text load: %s on %s → %s (%s)", k[1], k[0], ch.model, ch.why)
    return chosen


def choice_for(recipe: Any) -> Choice | None:
    k = _key(getattr(recipe, "url", None), getattr(recipe, "model", None))
    return None if k is None else selection().get(k)


def apply(recipe: Any) -> Any:
    """`recipe` with its text sides on the chosen load: `model`, and
    `query_model` where it names the same model on the same server."""
    ch = choice_for(recipe)
    if ch is None or not ch.figures or ch.model == recipe.model:
        return recipe
    change: dict[str, Any] = {"model": ch.model}
    if getattr(recipe, "query_model", None) == recipe.model and \
            getattr(recipe, "query_url", None) in (None, recipe.url):
        change["query_model"] = ch.model
    return replace(recipe, **change)
