"""`louise hold config show | apply` (07 §7.3, §7.8): each collection's
effective configuration, every value labelled with its tier, and the
reload of the files on demand.

THE SAME RESOLUTION THE NODE USES, never a second one (invariant 10): the
collection as `collections.load_all` loads it, its encoder through
`collections.recipe_for`, its reranker through `collections.reranker_for`,
its embed mode as the worker applies it (`db.apply_desired_embed_mode`)
against the override in its state database (`db.get_scope`). A value
shown here and a value the worker runs cannot disagree, because they are
read by the same functions.

The tiers are 07 §7.8's: `environment` (identity), `files` (desired state:
the collection's file, or the default when it says nothing) and `state
database` (a runtime override, until the node next applies the files).
What the Codex fixes — the space's width, dtype, context and query
instruction — is labelled `codex`: no tier changes it.
"""
from __future__ import annotations

import contextlib
import sys
from contextlib import closing
from typing import Any

FILES, ENV, STATE, CODEX = "files", "environment", "state database", "codex"


def _v(value: Any, tier: str | None, **more: Any) -> dict[str, Any]:
    return {"value": value, "tier": tier, **more}


def _embed_mode(collection) -> dict[str, Any]:
    from app.engines import collections as collections_mod
    from app.store import db
    own = collection.embed_mode_default or collections_mod.DEFAULT_EMBED_MODE
    # THE resolution the worker applies: embed mode's embedding choice
    # (platform.toml) stands in the collection's own word where it is in force
    desired, choice = collections_mod.desired_embed_mode(collection)
    set_in = (f"collections/{collection.name}.toml" if collection.embed_mode_default
              else "the default — the file sets none")
    if desired != own:
        set_in = f"platform.toml [modes] embed_embedding, while the node is in embed mode ({set_in}: {own})"
    try:
        with closing(db.connect(collection)) as con:
            effective = db.get_scope(con).get("embed_mode")
    except Exception as e:                              # noqa: BLE001
        return _v(desired, FILES, set_in=set_in,
                  note=f"state database not readable ({type(e).__name__}); the file's value shown")
    if effective is None or effective == desired:
        return _v(desired, FILES, set_in=set_in, **({"note": choice} if choice else {}))
    return _v(effective, STATE, files=desired, set_in=set_in,
              note="a runtime override: the node's next apply of the files "
                   "(start, `hold config apply`, an edit) puts the file's value back")


def _encoder(collection) -> dict[str, Any]:
    from app.engines import collections as collections_mod
    try:
        r = collections_mod.file_recipe_for(collection)
    except collections_mod.NoEncoder as e:
        return {"encoder": _v(None, FILES, note=str(e))}
    return {"encoder.url": _v(r.url, FILES), "encoder.api": _v(r.api, FILES),
            "encoder.embed_model": _v(r.model, FILES), "encoder.query_url": _v(r.query_url, FILES),
            "encoder.query_model": _v(r.query_model, FILES),
            "encoder.dtype": _v(r.dtype, CODEX), "encoder.ctx": _v(r.ctx, CODEX),
            "encoder.dim": _v(r.dim, CODEX),
            "encoder.query_instruction": _v(r.query_instruction, CODEX),
            "encoder.document_instruction": _v(r.document_instruction, CODEX)}


def _reranker(collection) -> dict[str, Any]:
    from app.engines import collections as collections_mod
    r = collections_mod.reranker_for(collection)
    if r is None:
        return _v(None, None, note="no [reranker] and no RERANK_URL: lists keep their fused order")
    tier = FILES if getattr(collection, "reranker", None) is not None else ENV
    more = {}
    # the one the reader's SPEED reranks with, where platform.toml's [ask]
    # speed_rerank names a stand-in (the resolution search uses)
    speed = collections_mod.reranker_used(collection, speed=True)
    if speed is not None and speed.model != r.model:
        more["speed"] = {"rerank_model": speed.model, "window": speed.window,
                         "from": "platform.toml [ask] speed_rerank"}
    return _v({"url": r.url, "api": r.api, "rerank_model": r.model, "window": r.window}, tier, **more)


def _acquisition(collection) -> dict[str, Any]:
    """Whether the node fetches this collection's origin, and what: the value
    the worker uses — the file's, or the Codex's default where the file states
    none, through ONE ACQUIRER A FOLDER (02 §2.7, `collections._one_acquirer`,
    applied by `load_all`). `hold config show` printed neither, so who fetched
    the legal sisters' folders could not be read (München, 2026-12-04)."""
    on = bool(getattr(collection, "acquire_enabled", False))
    by = getattr(collection, "acquire_by", None)
    profile = getattr(collection, "profile", None)
    note = {}
    if by:
        note = {"note": f"off: {by} fetches the origin folder it reads (one acquirer a folder, 02 §2.7)"}
    elif on and not profile:
        note = {"note": "nothing to fetch: no profile (no slice the origin delivers whole)"}
    return {"acquire_enabled": _v(on, FILES, stated=bool(getattr(collection, "acquire_stated", False)),
                                  **note),
            "profile": _v(profile, FILES)}


def _fetch(collection) -> dict[str, Any]:
    """The file's `[fetch]` as the engine applies it (app/acquire/
    fetch_settings.py `applied`): a trial a refusal ended shows what ended
    it, and applies without its values."""
    from app.acquire import fetch_settings
    stated = getattr(collection, "fetch", None)
    if stated is None:
        return _v(None, FILES)
    applied = fetch_settings.applied(collection)
    state = fetch_settings.trial_state(collection) if stated.trial else None
    note = {}
    if state and state.get("tried") == stated.tried():
        if state.get("ended"):
            note = {"note": f"trial ended: refused ({state.get('status')}) on {state.get('endpoint')}"
                            + (f" after {state['ran_s']} s" if state.get("ran_s") is not None else "")
                            + "; the working logic applies until other values are stated"}
        else:
            note = {"note": "trial running: the first refusal reverts it"}
    return _v(applied.stated() if applied is not None else None, FILES, stated=stated.stated(), **note)


def of(collection) -> dict[str, Any]:
    """One collection's effective configuration."""
    from app.engines import collections as collections_mod
    codex = getattr(collection, "codex", None)
    values: dict[str, Any] = {"embed_mode": _embed_mode(collection)}
    values.update(_encoder(collection))
    values["reranker"] = _reranker(collection)
    for key in ("share", "share_slices", "share_kinds", "slices", "kinds", "source",
                "genesis_archive", "snapshot"):
        v = getattr(collection, key, None)
        values[key] = _v(list(v) if isinstance(v, tuple) else v, FILES)
    values["corpus_dir"] = _v(str(collection.corpus_dir) if collection.corpus_dir else None, FILES)
    values.update(_acquisition(collection))
    values["fetch"] = _fetch(collection)
    return {"name": collection.name,
            "collection_id": codex.collection_id if codex is not None else None,
            "file": str(collections_mod.config_toml_path(collection.name)),
            "values": values}


#: what applying an annotations collection's file does: nothing in a state
#: database (it has no embed mode); the worker's annotations keeper reads the
#: file at each pass (app/node/worker.py `_claim_index_keeper`, every
#: CLAIM_INDEX_INTERVAL_S and when a file changes)
ANNOTATIONS_PICKUP = ("an annotations collection: nothing to apply in a state database; the worker "
                      "reads its file at its next annotations pass (within 300 s, at once when a "
                      "file changes)")


def of_annotations(collection) -> dict[str, Any]:
    """An annotations collection's effective configuration (02 §2.10): its
    file's `method` and `share` — it has no space, encoder or embed mode."""
    from app.engines import collections as collections_mod
    codex = getattr(collection, "codex", None)
    return {"name": collection.name, "annotations": True,
            "collection_id": codex.collection_id if codex is not None else None,
            "file": str(collections_mod.config_toml_path(collection.name)),
            "values": {"method": _v(getattr(collection, "method", None), FILES),
                       "share": _v(getattr(collection, "share", None), FILES)}}


def _loaded(name: str | None):
    """(collections, refused, annotations) as the node loads them; one named,
    or all. The annotations collections are listed apart, as the node lists
    them (`collections.load_annotations`): `load_all` leaves them out, and
    `hold config apply wikipedia-articles --set method=…` wrote the file and
    then said "no such collection" (München, 2026-11-13)."""
    from app.engines import collections as collections_mod
    with contextlib.redirect_stdout(sys.stderr):      # the loader logs; stdout is the result
        served, unreadable = collections_mod.load_all(skip_unreadable=True)
        annotations, left_out = collections_mod.annotations_and_refusals()
    refused = [(n, str(why)) for n, why in unreadable]
    refused += [(r.name, r.reason) for r in [*collections_mod.refusals(), *left_out]
                if r.name not in {n for n, _ in refused}]
    if name is None:
        return served, refused, annotations
    got = [c for c in served if c.name == name]
    bad = [(n, why) for n, why in refused if n == name]
    ann = [c for c in annotations if c.name == name]
    if not got and not bad and not ann:
        from app.hold.codex import CodexError
        raise CodexError(f"{name}: no such collection on this node "
                         f"(its file is collections/{name}.toml)")
    return got, bad, ann


def show(name: str | None = None) -> dict[str, Any]:
    from app.node import node_show
    from app.store import node_state
    served, refused, annotations = _loaded(name)
    ov = node_show.overrides()
    return {"node": {"mode": _v(ov["mode"], STATE),
                     "paused_collections": _v(ov["paused_collections"], STATE),
                     # shelved or boxed: never reported as paused (operator, 2026-12-07)
                     "offline_collections": _v(ov.get("offline_collections", {}), STATE)},
            "collections": [of(c) for c in sorted(served, key=lambda c: c.name)]
                           + [of_annotations(c) for c in sorted(annotations, key=lambda c: c.name)],
            "refused": [{"name": n, "reason": why} for n, why in refused]}


def set_and_apply(name: str, values: dict[str, str]) -> dict[str, Any]:
    """`hold config apply <name> --set KEY=VALUE …` (07 §7.8 "Pickup"): the
    values written into the collection's file through its one writer
    (`collection_file.set_values`), then the files applied (`apply`). The
    one path a command changes desired state by — the CLI's and `node
    checkpoint restore`'s (app/node/working_state.py). `SetRefused` with nothing
    written when a value is refused."""
    from app.engines import collection_file
    written = collection_file.set_values(name, values)
    return {"written": written, **apply(name)}


def apply(name: str | None = None) -> dict[str, Any]:
    """The files applied now — what the node does at start and on an edit
    (07 §7.8 "Pickup"): each collection's Tier-3 embed-mode override
    replaced by its file's value, and the event log told so. A collection
    whose file the node refuses (no encoder, a bad key) is named with its
    reason: there is nothing of it to apply, and its file is what to fix."""
    from app.engines import collections as collections_mod
    from app.store import db
    served, refused, annotations = _loaded(name)
    applied = []
    for c in sorted(served, key=lambda c: c.name):
        desired = collections_mod.desired_embed_mode(c)[0]
        with closing(db.connect(c)) as con:
            con.execute("BEGIN IMMEDIATE")
            try:
                replaced = db.apply_desired_embed_mode(con, c, desired)
                if replaced is not None:
                    with contextlib.redirect_stdout(sys.stderr):
                        db.log_event(con, "info", "control",
                                     f"embed mode {replaced!r} -> {desired!r} on hold config "
                                     f"apply: the file wins")
                con.execute("COMMIT")
            except BaseException:
                con.execute("ROLLBACK")
                raise
        applied.append({"name": c.name, "embed_mode": desired,
                        "replaced": replaced, "encoder": "named in its file"})
    for c in sorted(annotations, key=lambda c: c.name):
        applied.append({"name": c.name, "annotations": True,
                        "method": getattr(c, "method", None), "picked_up": ANNOTATIONS_PICKUP})
    locked = [n for n, why in refused if why == collections_mod.locked_says(n)]
    return {"applied": applied,
            # LOCKED (07 §7.8 `locked`): kept as it is, not a file to repair —
            # so not among the refused, which `hold config apply` exits 1 for
            "locked": locked,
            "refused": [{"name": n, "reason": why} for n, why in refused if n not in locked]}
