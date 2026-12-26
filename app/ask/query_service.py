"""Collection-resolution + search-running helpers shared by the JSON API
(app/surfaces/api.py) and the server-rendered Ask page (app/surfaces/web.py) — one code path,
two front ends. Split out from api.py so web.py can reuse it without a
circular import (api.py mounts web.py's routers).
"""
from pathlib import Path

from fastapi import HTTPException

from . import cancel, question_kind, retrieval
from ..engines import collections as collections_mod
from ..store import db
from ..rage import dispatch


#: what the boot check refused in THIS process (`refuse_at_start`), by the
#: collection's state directory — its physical identity, never its name
_refused_at_start: dict[str, str] = {}


def _state_of(collection) -> str:
    from pathlib import Path
    return str(Path(collection.manifest_path).parent)


def refuse_at_start(collections) -> list[tuple]:
    """THE WEB'S BOOT CHECK, the worker's own (`spaces.refuse_boot`,
    invariant 1): each collection it refuses is not served — left out of the
    federated set and refused by name (`withheld_reason`) — and the others
    are (the third read of 141b1d2e, 3: the web only printed it)."""
    from ..engines import spaces
    refused = spaces.refuse_boot(collections)
    _refused_at_start.clear()
    _refused_at_start.update({_state_of(c): why for c, why in refused})
    return refused


def withheld_reason(collection) -> str | None:
    """Why this collection may not be SEARCHED, or None.

    Invariant 9 gates a yellow/red source "before its data is USED",
    however it arrived — and the gate covered acquisition, scan and
    archive but never search. A collection whose ack is missing was not
    discovered and not imported, yet anything already in its manifest
    answered queries. `app/engines/licensing.py` is THE resolution; this only
    reads it.
    """
    # NO MANIFEST YET, in a process that makes none (the web,
    # `db.never_make_manifests`, München 2026-12-16): a sister being made is
    # left out and said so, never opened as an empty manifest. A process
    # that makes manifests (the worker, the CLI) makes it, as before
    if not db.makes_manifests() and not Path(collection.manifest_path).exists():
        return ("being made: no manifest yet (a sister's make carries one in, or the worker makes "
                "it when it holds the collection)")
    from ..engines import licensing
    try:
        if licensing.state_for(collection) == licensing.MISSING:
            return ("license not acknowledged: this source's terms require "
                    "an acknowledgement before its data is used (invariant 9)")
    except Exception as e:  # noqa: BLE001
        # FAIL CLOSED (audit, 2026-09-13). This returned None — searchable —
        # when the gate itself raised, so every search, chat and verify
        # opened on an error. A collection whose license cannot be judged
        # is withheld until it can.
        return (f"license state cannot be judged ({type(e).__name__}: {e}); "
                f"withheld until it can (invariant 9)")
    # invariant 1: what the boot check refused is not served — and a refit
    # begun since, read now (the check's own function, app/hold/refit.py) —
    # FAIL CLOSED, as the licence gate above: a state that cannot be read
    # withholds (the fourth read of caa9fd8f, 2)
    try:
        why = _refused_at_start.get(_state_of(collection))
        if why is None:
            from ..hold import refit
            why = refit.boot_refusal(_state_of(collection))
    except Exception as e:  # noqa: BLE001
        why = f"whether it is served cannot be judged ({type(e).__name__}: {e})"
    if why:
        return f"not served: {why}"
    # 03 §3.6: a copy in quarantine — not yet tested on THIS peer — enters no
    # list, in either leg. Only once the node enforces it (copy_state.enforced:
    # the first deploy computes and shows the states and withholds nothing).
    from ..hold import copy_state
    try:
        return copy_state.withholds(collection)
    except Exception as e:  # noqa: BLE001
        # a state that cannot be derived withholds nothing by accident: the
        # licence gate above has already failed closed on its own
        return None if not copy_state.enforced() else (
            f"quarantine: this copy's state cannot be derived "
            f"({type(e).__name__}: {e})")


def resolve_collections(names: list[str] | None, *,
                        private: bool = False) -> list[collections_mod.Collection]:
    """None = all enabled (collections.load_all()) — P0.5's federation
    default. An explicit list is resolved by name; unknown names 400.

    Withheld collections are dropped from the federate-all branch and
    REFUSED when named: silently returning nothing for a collection the
    caller asked for by name is a lie, and a silently narrower federation
    is "did work is not progress" one layer up. The caller learns which
    were dropped from `withheld_from(...)`.
    """
    # A deposit collection is invisible to an open route (07 §7.4): left out
    # of "all" without being named as withheld, and, when named, unknown —
    # the same answer as a name nothing holds, so the route does not even
    # say that it exists.
    # A HIDDEN collection (07 §7.8 `hidden`, 2026-11-28) the same way, to a
    # viewer who is not an admin (app/ask/viewing.py): it does not exist for them.
    # A deposit collection on its depositor's own route stays the depositor's
    # (02 §2.9): hiding is about readers, and it is never on an open route
    visible = (lambda c: collections_mod.is_private(c) or not collections_mod.hidden_here(c)) \
        if private else \
        (lambda c: not collections_mod.is_private(c) and not collections_mod.hidden_here(c))
    if names is None:
        return [c for c in collections_mod.load_all()
                if visible(c) and withheld_reason(c) is None]
    resolved, missing = [], []
    for n in names:
        c = collections_mod.by_name(n)
        c = c if c is not None and visible(c) else None
        (resolved if c else missing).append(c or n)
    if missing:
        # a LOCKED one is held and said so, where it may be seen (07 §7.8 `locked`)
        locked = [n for n in missing if isinstance(n, str)
                  and (lc := collections_mod.locked_by_name(n)) is not None and visible(lc)]
        offline = [n for n in locked if collections_mod.state_in_file(n) in collections_mod.OFFLINE_STATES]
        if offline:
            raise HTTPException(409, f"{', '.join(offline)}: offline — searched by nobody; bring it "
                                     f"online to search it (07 §7.8 `state`)")
        if locked:
            raise HTTPException(409, f"{', '.join(locked)}: locked — kept as it is and not searched; "
                                     f"unlock it to search it (07 §7.8 `locked`)")
        raise HTTPException(400, f"unknown collection(s): {missing}")
    if not resolved:
        raise HTTPException(400, "collections must be non-empty when provided")
    # NAMED AND WITHHELD: refused only when it is ALL that was named — a
    # search of nothing but a collection that cannot be searched is answered
    # with why. Named BESIDE others (the Ask page names its whole scope), it
    # is left out and said so (`withheld_from`), and the rest are searched:
    # one copy in quarantine dropped the operator's whole search (2026-11-30:
    # "met: quarantine: roots and chunks not yet run on this peer")
    reasons = {c.name: withheld_reason(c) for c in resolved}
    served = [c for c in resolved if not reasons[c.name]]
    if not served:
        c = resolved[0]
        raise HTTPException(403, f"{c.name}: {reasons[c.name]}")
    return served


def resolve_annotations(names: list[str] | None) -> list | None:
    """Which annotations collections a search consults (05 §5.3, amended
    2026-10-19): None = every one held here, as before; a list = those, by
    local name — `[]` consults none. They are not search legs (invariant 4):
    what the choice changes is whether a collection's work claims group a
    work's editions into one hit, and whether its claims are attached beside
    the hits. An unknown name is the caller's error, said at once."""
    if names is None:
        return None
    served, left_out = collections_mod.annotations_and_refusals()
    # a hidden one (07 §7.8 `hidden`) is unknown to a viewer who is not an
    # admin — named, it is the name nothing holds
    hidden = collections_mod.hidden_names_here()
    held = {a.name: a for a in served if a.name not in hidden}
    refused = {r.name: r.reason for r in left_out if r.name not in hidden}
    named = [n for n in names if n in refused]
    if named:
        raise HTTPException(403, "; ".join(f"{n}: not served: {refused[n]}" for n in named))
    unknown = [n for n in names if n not in held]
    if unknown:
        raise HTTPException(400, f"unknown annotations collection(s): {', '.join(unknown)}; "
                                 f"held here: {', '.join(sorted(held)) or 'none'}")
    return [held[n] for n in dict.fromkeys(names)]


def withheld_from(names: list[str] | None, *, private: bool = False) -> list[dict]:
    """The collections a federate-all search left out, so the answer can
    say it is incomplete rather than quietly being so. With `names`, the
    named ones left out (`resolve_collections`: withheld beside others that
    are searched)."""
    if names is not None:
        pool = [c for c in (collections_mod.by_name(n) for n in dict.fromkeys(names)) if c is not None]
    else:
        pool = collections_mod.load_all()
    out = []
    for c in pool:
        if collections_mod.is_private(c) and not private:
            continue
        if collections_mod.hidden_here(c):
            continue                    # 07 §7.8 `hidden`: never named to a viewer who is not an admin
        reason = withheld_reason(c)
        if reason:
            entry = {"collection": c.name, "reason": reason}
            codex = getattr(c, "codex", None)
            if codex is not None:
                # 05 §5.3's shape: a copy withheld whole names its id, and
                # `shards` is "all" rather than a list
                entry.update(collection_id=codex.collection_id, shards="all")
            out.append(entry)
    return out


#: the records tagged with an identifier (05 §5.2's `keys` filter), read
#: from `doc_keys` alone. Joined to `documents` for `in_scope` it cost a
#: random lookup into pubmed's 40 M rows per tagged record: BRCA2's 12,053
#: took 12.8 s cold and 2.4 s warm, and HGNC:5172 paid 20,001 lookups
#: before it could be refused (München, 2026-10-25). The native id is the
#: uid's (`<plugin>:<native_id>`), and an out-of-scope id in the prefilter
#: admits nothing the legs could return. The count comes first, from the
#: entity index alone, so a refusal reads no row.
TAGGED_COUNT_SQL = "SELECT count(*) FROM (SELECT 1 FROM doc_keys WHERE entity_id = ? LIMIT ?)"
TAGGED_SQL = "SELECT uid FROM doc_keys WHERE entity_id = ? LIMIT ?"


def book_ids_for(filters: dict | None):
    """05 §5.2's restriction per collection, as a callable the legs take:
    None for no filter; for a collection with a Codex, the records its
    facets admit (app/ask/filters.py); a collection without a Codex has no
    facets and admits nothing under a filter."""
    if not filters:
        return None
    from contextlib import closing
    from . import filters as filters_mod
    from ..hold import collection as col
    from ..share import seeder

    def resolve(collection) -> set[int] | None:
        codex = getattr(collection, "codex", None)
        if codex is None:
            return set()
        root = collections_mod.louise_root() / "collections"
        try:
            snap = seeder.cached_snapshot(col.shard_dir_of(root, collection.name))
        except Exception:   # noqa: BLE001 — a SHARD that cannot be read names no snapshot
            snap = None

        def all_ids() -> list[int]:
            with closing(db.connect(collection)) as con:
                return [int(r[0]) for r in con.execute(
                    "SELECT native_id FROM documents WHERE in_scope=1") if str(r[0]).isdigit()]
        def tagged(identifier: str, limit: int) -> tuple[int, list[int]]:
            # 05 §5.2 (amended 2026-10-25): the records tagged with an
            # identifier the reader asked for; (count up to `limit`, ids —
            # none read when the count reaches the limit)
            with closing(db.connect(collection)) as con:
                n = con.execute(TAGGED_COUNT_SQL, (identifier, limit)).fetchone()[0]
                if n >= limit:
                    return n, []
                ids = (str(r[0]).partition(":")[2] for r in con.execute(TAGGED_SQL, (identifier, limit)))
                return n, [int(i) for i in ids if i.isdigit()]
        return filters_mod.book_ids_for(codex, root / collection.name / "index", filters,
                                        snapshot_id=snap.snapshot_id if snap else None, all_ids=all_ids,
                                        tagged=tagged)
    return resolve


# counted while it runs (`dispatch.searching`: no claim, no level) — the one
# sign, for every caller, that a person's search is in flight
@dispatch.searching()
def run_search(collection_names: list[str] | None, query: str, k: int, mode: str,
               translate: bool, verify: bool = False,
               rerank_depth: int = retrieval.RERANK_TOP_N,
               all_languages: bool | str = False, private: bool = False,
               filters: dict | None = None, show_in: str | None = None,
               as_of: int | None = None, annotations: list[str] | None = None,
               kind: str = "all", search_in: str = "text") -> dict:
    """`verify` opts this query into blocking verify-on-use: every imported
    chunk among the results is recomputed locally before the answer is given
    (architecture-v2.md §6 T4). Off by default — it costs an embed call per
    unverified chunk, and verified state is permanent, so the hot set settles
    quickly and cold chunks never cost anything. `filters` restricts the legs
    to the records the collections' facets admit (05 §5.2). `show_in`: the
    language the reader asked results in (the Ask page's "show results
    in"), which a work's one hit is shown in where it can be (05 §5.3).
    `annotations`: the annotations collections consulted for that grouping
    (`resolve_annotations`; None = all held). `kind`: facts | literature |
    all, or auto — the question's own, decided beside the legs
    (app/ask/question_kind.py; docs/notes/fact-fiction-search.md).
    `search_in`: text | images | both — what the search looks in
    (docs/notes/text-image-search.md)."""
    if kind not in ("facts", "literature", "all", "auto"):
        raise ValueError(f"kind must be auto, facts, literature or all, not {kind!r}")
    retrieval.check_search_in(search_in)
    shown = {"show_in": show_in} if show_in else {}
    if search_in != "text":
        shown["search_in"] = search_in
    if kind != "all":
        shown["kind"] = question_kind.pending(query) if kind == "auto" else kind
    if annotations is not None:
        shown["annotations"] = resolve_annotations(annotations)
    participants = resolve_collections(collection_names, private=private)
    withheld = withheld_from(collection_names, private=private)
    # resolved here, before any leg runs: a filter the collection cannot
    # answer is refused to the caller, never swallowed by the federation
    # pool as one collection's failed search
    restrict = book_ids_for(filters)
    admitted = {c.name: restrict(c) for c in participants} if restrict else {}
    if not participants:
        # Everything was withheld. Saying so beats an empty result set that
        # reads as "nothing matched your query". `timings` like every other
        # answer: every caller logs them, and this one raised KeyError in
        # /api/search — reached whenever everything was withheld, and on a
        # node whose only collections are deposit collections (07 §7.4).
        return {"hits": [], "withheld": withheld, "timings": {"total": 0}}
    if len(participants) == 1:
        # interrupted if the caller goes (app/ask/cancel.py): a statement running
        # on it ends then, not at its next row
        con = cancel.watch(db.connect(participants[0]))
        result = retrieval.search(con, query, k=k, mode=mode, translate=translate,
                                   collection=participants[0], rerank_depth=rerank_depth,
                                   all_languages=all_languages,
                                   book_ids=admitted.get(participants[0].name), **shown, **({"as_of": as_of} if as_of is not None else {}))
        if verify:
            cancel.checkpoint()            # an embed call per unverified chunk
            result["verification"] = _verify_hits(con, participants[0], result["hits"])
        if withheld:
            result["withheld"] = withheld
        return result
    result = retrieval.federated_search(participants, query, k=k, mode=mode,
                                         translate=translate, rerank_depth=rerank_depth,
                                         all_languages=all_languages,
                                         book_ids_for=(lambda c: admitted.get(c.name)) if restrict else None,
                                         **shown, **({"as_of": as_of} if as_of is not None else {}))
    if withheld:
        result["withheld"] = withheld
    if verify:
        summaries = []
        for participant in participants:
            hits = [h for h in result["hits"]
                    if h.get("source_collection") == participant.name]
            if hits:
                cancel.checkpoint()
                summaries.append(_verify_hits(cancel.watch(db.connect(participant)),
                                              participant, hits))
        result["verification"] = _merge_verification(summaries)
    return result


def _verify_hits(con, collection, hits: list[dict]) -> dict:
    from ..bundles import verify_on_use
    chunk_ids = [h["chunk_id"] for h in hits if h.get("chunk_id")]
    summary = verify_on_use.verify_chunks(con, collection, chunk_ids)
    verify_on_use.annotate(con, hits)      # refresh badges with the new verdicts
    return summary


def _merge_verification(summaries: list[dict]) -> dict:
    merged = {"checked": 0, "verified": 0, "failed": 0, "quarantined": []}
    for s in summaries:
        for key in ("checked", "verified", "failed"):
            merged[key] += s.get(key, 0)
        merged["quarantined"].extend(s.get("quarantined", []))
    return merged


def source_qualified_ids(hits: list[dict]) -> list[str]:
    """book_id alone is ambiguous across collections under federation —
    chunk_id is already uid-prefixed with the source plugin (app/format/chunking.py)."""
    return [f"{h.get('chunk_id', '?').split(':', 1)[0]}:{h['book_id']}" for h in hits]
