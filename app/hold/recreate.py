"""Case F of the collection workflow: A RE-CREATION (docs/notes/new-collection.md;
CLAUDE.md RULE 1: "re-create a collection nothing official was published
from, instead of continuing it with a daughter — carrying what is
identical").

The new collection is made by case A's steps under an interim name
(`<name>.next`), held to its predecessor, and takes the predecessor's name
at the end. What it may change is what lies outside its records and its
space: the ENGINE above all (02 §2.4: "Not the engine either" — inside
`collection_id`, outside `space_id`), and with it the calibration the
engine's run measures. Normattiva, 2026-11-07, is the case: its Codex named
a backend whose files were lost (09 §9.3 keeps a Codex's engine for its
life), and the operator chose "B: re-create normattiva with a Codex naming
the archived current engine, and carry its vectors over unchanged".

NEW RECORDS where the predecessor holds no vector (the operator, 2026-12-02,
"A": the Met at record_line 3, 8,811 records at line 2, not one vector): the
recipe may change what decides a record byte (`rebuilt`) only when the
predecessor is PROVEN vector-free (`vectorless`), since nothing is then
carried. The carry step shares the origin and copies nothing else, so the
re-created collection discovers, parses and builds its own records from the
same corpus, never fetched again. The swap is the same, and the forget keeps
the corpus, which the new collection's origin now links (hold/forget.py
`shared_folders`).

What this module gives the workflow's two steps of its own:

  carry  `seed_parts` (the predecessor's parts, COPIED and checked against
         their roots, the snapshot frozen again: hold/seed.py's G3),
         `share_origin` (the origin read where it lies), `sample` (N chunks
         of the records re-encoded by the new engine's run and held to the
         stored vectors at the space's tolerance — BEFORE a byte is copied),
         then hold/carry.py's `carry` (manifest, text index, vector table,
         bundles: copied, the source left whole), `prove_copy` (every file of
         the vector table and the text index the source's, byte for byte, by
         digest, and the counts), `carry_ack` (this peer's record of the same
         terms text).
  swap   `forget_plan` (what `hold collection forget` would remove and free:
         the operator's yes, with the size, is asked in the session that
         deletes, and this step never deletes), then `carried_file` (the
         predecessor's collection file for the new collection: its codex and
         embed mode excepted).

Vectors are ADMISSIBLE in a space from any engine whose run passed the gate
(invariant 1, 03 §3.3), so carrying the space's vectors is copying them,
never re-encoding; the sample shows the new engine reproduces them, and the
gate that follows validates the run before any vector is written.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Sequence

from .codex import Codex, CodexError

#: the local name a re-created collection is made under until its swap
INTERIM = ".next"
#: the sample by default: the size of München's hand check of normattiva's
#: engine (2026-11-07: 196 of 200 byte-identical, 4 within cos 0.99999)
SAMPLE = 200
#: invariant 12's bound: an answer within it of the stored vector is near-exact
NEAR = 0.99999


class SampleFailed(CodexError):
    """The new engine's run does not reproduce the vectors to be carried:
    a failed check (07 §7.7, exit 1). Nothing was carried."""
    exit_code = 1


class CopyMismatch(CodexError):
    """A carried tree is not its source's, byte for byte (exit 1)."""
    exit_code = 1


def interim_name(name: str) -> str:
    return f"{name}{INTERIM}"


#: the collection file's DISPLAY keys (07 §7.8): what a page shows for the
#: collection on this peer and nothing else — `title` is the one there is
DISPLAY_KEYS = ("title",)


#: what a re-creation (case F) records of its predecessor, in its own state:
#: the family link app/rage/family.py reads (operator, 2026-11-28: an
#: annotation "applies to all sisters and daughters")
PREDECESSOR_FILE = "recreated-from.json"


def record_predecessor(root: Path, name: str, predecessor_id: str) -> None:
    """Case F's FAMILY LINK. A re-creation is a new collection by the format:
    it may change what a sister may not (its parser, its record line: EUR-Lex
    parser 5 → 6, 2026-11-28; "a sister keeps her sister's parser", 09 §9.3,
    codex._validate_against_predecessor), and it is no daughter (RULE 1: it
    is re-created INSTEAD of continued). So its Codex names no lineage, and
    this local record of the collection it re-creates is what links the two
    as one family. Written once at the make; idempotent.

    STANDARD NOT ADOPTED, written down: a published lineage for a
    re-creation — a fourth Codex relation, or `replaces` without a defect —
    is what a peer reading another peer's family would need; it pays once a
    re-created collection is published to peers (none today, operator:
    "there are no other peers")."""
    import json
    p = Path(root) / name / "state" / PREDECESSOR_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps({"from": predecessor_id}, sort_keys=True), encoding="utf-8")
    os.replace(tmp, p)


def predecessor_of(state_dir: Path) -> str | None:
    """The collection_id this collection re-creates (`record_predecessor`), or None."""
    import json
    try:
        got = json.loads((Path(state_dir) / PREDECESSOR_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    v = got.get("from") if isinstance(got, dict) else None
    return v if isinstance(v, str) and v else None


def predecessor_display(root: Path, name: str) -> dict[str, Any]:
    """THE PREDECESSOR'S DISPLAY KEYS, for a collection created under the
    interim name of a re-creation (`<pred>.next`) while `<pred>` is held: its
    collection file's `title` (07 §7.8; the operator's own label on this
    peer, the Library card's "rename…"). A re-created `wikipedia-articles`,
    made again from its own claims, lost `title = "Wikipedia - versions"`
    (München, 2026-11-17, restored by `hold config apply`): the create wrote a
    file of its own, the forget removed the predecessor's, and the rename
    moved the new one onto the name. Taken at the create, the one step where
    both files exist, the rename then carries it with the rest of the file.
    DESIRED STATE, never runtime state (invariant 10): a file's key into a
    file. Nothing else is taken here — sharing, slices, kinds, embedding and
    a method stay the create's until the operator sets them (case F's swap
    carries the whole file, `carried_file`). `{}` for any other name.

    AND `hidden = true` (2026-12-19): a re-creation of a collection hidden
    from the readers who are not admins (07 §7.8) is hidden as it is, from the
    file it is created with. Until this the interim was made visible — the
    very state `hidden` exists for (the operator, 2026-11-28: "collections
    whose embedding is in progress and still too low to produce results") —
    and stayed so until the swap carried the predecessor's file. Never
    `hidden = false`: only the hiding is taken, the create's default
    otherwise."""
    raw = _predecessor_file(root, name)
    out: dict[str, Any] = {k: raw[k] for k in DISPLAY_KEYS if isinstance(raw.get(k), str) and raw[k]}
    if raw.get("hidden") is True:
        out["hidden"] = True
    return out


def _predecessor_file(root: Path, name: str) -> dict[str, Any]:
    """The collection file of the collection `name` re-creates, where `name`
    is an interim name and that file reads; `{}` otherwise."""
    from .deposit import held_file
    if not name.endswith(INTERIM) or len(name) <= len(INTERIM):
        return {}
    path = held_file(Path(root), name[:-len(INTERIM)])
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def follow_hides(root: Path, name: str, collection_id: str, log=None, *,
                 predecessor_id: str | None = None) -> list[str]:
    """THE USERS TAB'S HIDES, for a collection created under the interim name
    of a re-creation while its predecessor is held (2026-12-19): every
    reader's hide list naming the predecessor's id names this one BESIDE it
    (app/store/collection_refs.py `follow`; 07 §7.4 hides by collection id) — called before the
    interim's own file is written, at the one step where both exist. The
    swap then leaves this id alone in the lists (`hides_after_swap`). The
    predecessor's id is its collection file's `codex` line — a file's key into
    a file — or `predecessor_id`, the run's own record of one forgotten since.
    A users file that does not read REFUSES the create (`CodexError`):
    whether a reader's hides name the predecessor is not known."""
    from app.store import collection_refs as refs
    pred = predecessor_id or _predecessor_file(root, name).get("codex")
    if not isinstance(pred, str) or not pred or pred == collection_id:
        return []
    try:
        got = refs.follow({pred: collection_id}, beside=True).get(refs.HIDE_LISTS, [])
    except refs.Unreadable as e:
        raise CodexError(f"{name}: {e}, so whether a reader's hide lists name "
                         f"the collection it re-creates is not known, and a re-creation is not shown to "
                         f"them by a guess; mend it first (`louise user list` reads it)") from None
    if got and log is not None:
        log(f"{name}: hidden from {', '.join(got)} as the collection it re-creates is (the users tab's "
            f"lists name both ids until the swap)")
    return got


def hides_after_swap(predecessor_id: str | None, collection_id: str, log=None) -> list[str]:
    """After the swap the predecessor is forgotten: the lists that named both
    ids name the re-created collection's alone (app/store/collection_refs.py
    `follow`, in place).
    Repeatable; a users file that does not read is said and left — the
    re-created collection is hidden already (`follow_hides`), and a stale id
    hides nothing."""
    from app.store import collection_refs as refs
    if not predecessor_id or predecessor_id == collection_id:
        return []
    try:
        got = refs.follow({predecessor_id: collection_id}).get(refs.HIDE_LISTS, [])
    except refs.Unreadable as e:
        if log is not None:
            log(f"{e}: its hide lists still name the forgotten "
                f"{predecessor_id[:23]}… beside {collection_id[:23]}…")
        return []
    return got


def display_lines(root: Path, name: str, log=None) -> str:
    """`predecessor_display` as the collection file's lines, said aloud."""
    keys = predecessor_display(root, name)
    if keys and log is not None:
        log(f"{name}: " + ", ".join(f"{k} {v!r}" for k, v in keys.items())
            + f" taken from {name[:-len(INTERIM)]}'s collection file (a re-creation under its interim name)")
    return "".join(f"{k} = {json.dumps(v, ensure_ascii=False)}\n" for k, v in keys.items())


# ---- check: what a re-creation may change -----------------------------------

#: what a re-creation never compares: the descriptive block (outside
#: `collection_id`) and what `create` computes from the engine's run
_COMPUTED = ("space.calibration.vectors", "space.calibration.query_vectors", "space.envelope")


def _paths(a: Any, b: Any, at: str, depth: int) -> list[str]:
    if isinstance(a, dict) and isinstance(b, dict) and depth > 0:
        out: list[str] = []
        for k in sorted(set(a) | set(b)):
            out += _paths(a.get(k), b.get(k), f"{at}.{k}" if at else k, depth - 1)
        return out
    return [] if a == b else [at]


def differences(pred: Codex, new: Codex) -> dict[str, list[str]]:
    """How `new` (the Codex the recipe makes, its reference hashes not yet
    computed) differs from its predecessor:

      `space`    what makes the function (hold/carry.py `space_differences`,
                 and the layers where `space_id` moves for them alone) —
                 a re-creation keeps it, or its vectors are another
                 function's;
      `records`  what decides a record byte (hold/seed.py
                 `record_differences`) — the parts are carried only when
                 they are the same parts;
      `changed`  every Codex field that differs, by its dotted path, the
                 descriptive block and the computed reference hashes left
                 out: `space.encoder.engine` for an engine's re-creation;
                 `[]` is the predecessor itself, nothing to re-create."""
    from .carry import figures_side_lost, space_differences
    from .seed import record_differences
    space = space_differences(pred, new)
    if not space and not same_text_space(pred.space_id, new):
        if figures_side_lost(pred, new):
            space = ["figures (the projector or the input rule its figure vectors were made with)"]
        else:
            space = ["layers (their chunkers, parameters, rules or input forms)"]
    a, b = pred.to_dict(), new.to_dict()
    for d in (a, b):
        d.pop("descriptive", None)
    changed = [p for p in _paths(a, b, "", 3) if not any(p == c or p.startswith(c + ".")
                                                         for c in _COMPUTED)]
    return {"space": space, "records": record_differences(pred, new), "changed": changed}


def text_space_id(c: Codex) -> str | None:
    """`c`'s `space_id` without its figures side (A1m, docs/notes/figure-
    embeddings.md D7): the space its DOCUMENT vectors are of. Its own where it
    has no figures side."""
    from dataclasses import replace
    sp = c.space
    if sp is None or getattr(sp, "figures", None) is None:
        return c.space_id
    return c._space_id_of(replace(sp, figures=None))


def same_text_space(pred_space_id: str | None, new: Codex) -> bool:
    """Whether a predecessor in `pred_space_id` keeps its vectors in `new`:
    the same space, or `new` is that space with a figures side ADDED (A1m —
    the side makes figure vectors and no document vector, so the text vectors
    cross and only the figures are embedded; D7's four re-creations). Never
    the other way: a side removed or changed leaves the predecessor's figure
    vectors another function's. The query instruction is not admitted here
    (A1f is `space_differences`' to name)."""
    return pred_space_id is not None and pred_space_id in (new.space_id, text_space_id(new))


def refusal(pred_name: str, pred: Codex, new: Codex, *, vectorless: bool = False) -> str | None:
    """Why the recipe cannot re-create `pred_name`, or None. `vectorless`:
    the predecessor is PROVEN to hold no vector (no row, no document marked
    embedded: carry.py `unembedded_why_not`) — then its records may differ
    (`rebuilt`): nothing of them is carried, and the re-created collection
    builds its own from the origin it shares (the operator, 2026-12-02, "A":
    the Met at record_line 3, 8,811 records at line 2 and not one vector)."""
    d = differences(pred, new)
    if d["space"]:
        return (f"the recipe's space is not {pred_name}'s: it differs in {', '.join(d['space'])}. A "
                f"re-creation keeps the space (02 §2.4) — its vectors are carried, and in another "
                f"space they would be another function's. A new space is case A, under another name")
    if d["records"] and not vectorless:
        return (f"the recipe's records are not {pred_name}'s: they differ in {', '.join(d['records'])} "
                f"(02 §2.7). Case F carries the same records' parts, chunks and vectors; new records "
                f"are admitted only where {pred_name} holds no vector, none being carried (`dev carry "
                f"--rebuilt` is the hand route for one that holds them, A1c)")
    if not d["changed"]:
        return (f"the recipe makes {pred_name} itself ({pred.collection_id[:23]}…): nothing differs "
                f"but what its engine's run computes, so there is nothing to re-create")
    return None


# ---- carry ------------------------------------------------------------------

def rebuilt(pred: Codex, new: Codex) -> list[str]:
    """The fields that make `new`'s records other than `pred`'s: `[]` where
    the re-creation carries them, else the ones it rebuilds from the origin."""
    return differences(pred, new)["records"]


def vectorless(root: Path, name: str) -> str | None:
    """Why `name` holds vectors, or None where it is proven to hold none (no
    row in its table, no document marked embedded; read-only)."""
    from .carry import _paths, unembedded_why_not
    sp = _paths(Path(root), name)
    return unembedded_why_not(sp["lance"], sp["manifest"])


def seed_parts(root: Path, pred_name: str, name: str, *, now: str,
               log: Callable[[str], None]) -> dict[str, Any]:
    """`name`'s SHARD seeded from the predecessor's latest snapshot (hold/
    seed.py's G3, what `hold snapshot create --shards-from` does): its parts
    COPIED (her own, never a link: operator, 2026-11-27, choice B) and
    checked against their
    roots, its build database a
    build's, the snapshot frozen again and its parts held to the source's
    (`same_parts_or_withdraw`), signed where this peer has a key. A target
    already holding a snapshot of the same records and figures parts
    (`seed.source_parts_of`: its relations are written for its own id) is
    nothing to do. The caller holds `name`'s write lock."""
    from . import seed, snapshot as sn
    src = seed.latest_snapshot(root, pred_name)
    try:
        # its own latest, whatever its id: a seeded snapshot takes its
        # source's id, or `P.01` where the records reach past P's record-date
        # cutoff (seed.seeded_snapshot_id)
        mine = seed.latest_snapshot(root, name)
    except CodexError:
        mine = None
    if mine is not None and sorted(seed.source_parts_of(mine)) == sorted(seed.source_parts_of(src)):
        return {"snapshot_id": mine.snapshot_id, "snapshot": mine.hash, "parts": len(seed.parts_of(mine)),
                "seeded": "present"}
    from . import records as rec
    out = seed.seed_shards(root, name, pred_name, from_snapshot=src.snapshot_id, log=log)
    # the Codex's validation block as the SHARD member every snapshot lists
    # (09 §9.4), `hold records validation`'s — this Codex's, never copied
    rec.write_validation(root, name)
    snap = sn.create(root, name, snapshot_id=out["snapshot_id"], log=log)
    bad = seed.same_parts_or_withdraw(root, name, snap, pred_name, src.snapshot_id)
    if bad:
        raise CopyMismatch(f"{name}: the seeded snapshot does not reproduce {pred_name}'s parts under "
                           f"this image, so it is withdrawn: {'; '.join(bad[:5])}")
    signed = 0
    try:
        from app.bundles import keys as node_keys
        key = node_keys.load_signing_key()
    except Exception as e:                              # noqa: BLE001 — an unsigned peer still works
        log(f"[carry] {name}: snapshot {snap.snapshot_id} unsigned — {e}")
    else:
        signed = len(sn.sign_snapshot(root, name, snap, key, now=now)["signatures"])
        # her checks from what the seed proved (03 §3.4, amended 2026-12-18):
        # roots from its own hashes, the predecessor's verdicts by this key
        # carried — so her quarantine ends here, not after the whole plan
        from . import collection as col, equivalence, seeded_checks
        seeded_checks.attest_seeded(root, name, col.resolve(root, name)[1], snap, source=pred_name,
                                    verified=out["verified"], key=key,
                                    platform_image=equivalence.running_image(),
                                    log=lambda m: log(f"[carry] {m}"))
    return {"snapshot_id": snap.snapshot_id, "snapshot": snap.hash, "parts": out["parts"],
            "build_db": out["build_db"], "signatures": signed, "seeded": "seeded"}


def share_origin(root: Path, pred_name: str, name: str) -> str:
    """The re-created collection reads its predecessor's origin where it
    lies (RULE 1: no byte fetched again). A predecessor whose `origin` is a
    link — the node's one mount per kind, `/corpora/normattiva` — gives its
    target to `name`'s link, so `forget` keeps the folder (another held
    collection links it) and the manifest's stored paths resolve after the
    swap; `name`'s own empty folder there goes. An origin that is a directory
    inside the predecessor is read WHERE IT LIES too: `name`'s `origin` is a
    symbolic link to it (it was hard-linked file by file, so that the
    predecessor's forget freed none of it; never a hard link now: operator,
    2026-11-27, app/format/file_copy.py), and the predecessor's forget HANDS the
    directory over to the collection whose link reads it instead of removing
    it (hold/forget.py `origin_heirs`). A target already holding a directory
    of files there (an earlier carry's) is left as it is."""
    src, dst = Path(root) / pred_name / "origin", Path(root) / name / "origin"
    if src.is_symlink():
        target = os.readlink(src)
        if dst.is_symlink() and os.readlink(dst) == target:
            return f"linked to {target} (already)"
        if dst.is_symlink():
            own = dst.resolve()
            if own.is_dir() and any(own.iterdir()):
                raise CodexError(f"{dst} links to {own}, which holds files: a re-created collection "
                                 f"reads its predecessor's origin, and nothing is linked over it")
            dst.unlink()
            if own.is_dir():
                own.rmdir()
        elif dst.exists():
            if not (dst.is_dir() and not any(dst.iterdir())):
                raise CodexError(f"{dst} holds files: a re-created collection reads its "
                                 f"predecessor's origin, and nothing is linked over it")
            dst.rmdir()
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name("origin.recreate")
        if tmp.is_symlink():
            tmp.unlink()
        tmp.symlink_to(target, target_is_directory=True)
        os.replace(tmp, dst)
        return f"linked to {target}"
    if src.is_dir():
        target = src.resolve()
        relative = os.path.relpath(src, dst.parent)        # moves with the root
        if dst.is_symlink():
            if dst.resolve() == target:
                return f"reads {target} (already)"
            raise CodexError(f"{dst} links to {dst.resolve()}: a re-created collection reads its "
                             f"predecessor's origin, and nothing is linked over another")
        if dst.is_dir():
            if any(dst.iterdir()):
                return "its own directory of files (an earlier carry's), left as it is"
            dst.rmdir()
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name("origin.recreate")
        if tmp.is_symlink():
            tmp.unlink()
        tmp.symlink_to(relative, target_is_directory=True)
        os.replace(tmp, dst)
        return f"reads {target} where it lies (handed over at {pred_name}'s forget)"
    return "none (the predecessor holds no origin)"


def sample(codex: Codex, snapshot, shard_tree: Path, *, n: int, seed: bytes,
           vectors_for: Callable[[list[str]], dict[str, list]],
           embed: Callable[[list], list[list[float]]]) -> dict[str, Any]:
    """N chunks drawn from the records, re-encoded with the new engine's run
    and held to the vectors stored for them — what München did by hand for
    normattiva (200 chunks: 196 byte-identical, 4 within cos 0.99999).

    The draw is 03 §3.2's seeded one, as `vectors-sample` draws it
    (hold/vectors_check.py): ⌈N / quorum.n⌉ parts of the snapshot, each cut
    in the parse pool (`picked_inputs`: the chunk's text, or a pair layer's
    `fields`), the chunks within each drawn by the same seed. Every cosine is
    in f32-or-wider, both sides unit-normed (03 §3.1); an answer is EXACT
    when it is stored as the very bytes held (the writer's cast, the space's
    dtype), NEAR within cos 0.99999 (invariant 12). It passes when at least
    one chunk was checked and the worst reaches the space's tolerance: a
    carry vouches for every vector it takes, so a quorum is not enough."""
    import numpy as np
    from app.engines import parallel
    from . import codex as cx, vectors_check
    tol = float(codex.space.tolerance)
    names = {f"{s.slice}/{s.n:05d}": s for s in snapshot.shards}
    if not names or n <= 0:
        return {"verdict": "inconclusive", "why": "no part to draw from", "asked": n, "checked": 0}
    k = min(len(names), max(1, math.ceil(n / int(codex.space.calibration.n or 16))))
    # every part in the draw's order (`cx.sample` returns the lowest scores
    # first, so its first k ARE the draw of k): parts too small to give
    # their share are followed by the next, until N chunks are checked
    order = [names[x] for x in cx.sample(seed, len(names), iter(sorted(names)))]
    per = math.ceil(n / k)
    prepared = parallel.each_part(vectors_check.picked_inputs,
                                  [(str(shard_tree), codex, e.path, seed, per) for e in order])
    ids: list[str] = []
    inputs: list[Any] = []
    stored: list[list[float]] = []
    drawn: list = []
    unembedded = 0
    try:
        for entry, (picked, got) in zip(order, prepared):
            if len(ids) >= n:
                break
            drawn.append(entry)
            held = vectors_for(list(picked)) if picked else {}
            for cid in picked:
                if len(ids) >= n:
                    break
                if cid not in held or got.get(cid) is None:
                    unembedded += 1
                    continue
                ids.append(cid)
                inputs.append(got[cid])
                stored.append(held[cid])
    finally:
        close = getattr(prepared, "close", None)
        if close:
            close()
    out: dict[str, Any] = {"asked": n, "checked": len(ids), "parts": sorted(f"{e.slice}/{e.n:05d}" for e in drawn),
                           "seed": seed.hex(), "tolerance": codex.space.tolerance,
                           "unembedded": unembedded, "dtype": codex.space.dtype}
    if not ids:
        out.update(verdict="inconclusive", why="not one drawn chunk is held with a vector: there is "
                                                "nothing to reproduce, which is not a pass")
        return out
    answers = embed(inputs)
    runs = sorted(r or "" for r in (getattr(embed, "runs", None) or ()))
    dt = np.float16 if codex.space.dtype == "f16" else np.float32
    mine = np.asarray(answers, dtype=np.float64)
    held_v = np.asarray(stored, dtype=np.float64)
    if mine.shape != held_v.shape:
        raise SampleFailed(f"the new engine answered {mine.shape} vectors for the {held_v.shape} held")
    unit = lambda m: m / np.clip(np.linalg.norm(m, axis=1, keepdims=True), 1e-12, None)  # noqa: E731
    cos = np.sum(unit(mine) * unit(held_v), axis=1)
    exact = [np.asarray(a, dtype=dt).tobytes() == np.asarray(s, dtype=dt).tobytes()
             for a, s in zip(answers, stored)]
    below = [cid for cid, c in zip(ids, cos) if not c >= tol]
    near = sum(1 for e, c in zip(exact, cos) if not e and c >= NEAR)
    out.update(exact=int(sum(exact)), near=near, within=int(len(ids) - sum(exact) - near - len(below)),
               below=len(below), below_ids=below[:10], worst=float(np.min(cos)),
               median=float(np.median(cos)), runs=runs,
               verdict="pass" if not below else "fail",
               why=(f"{len(ids)} chunk(s) reproduce at tolerance {codex.space.tolerance}" if not below else
                    f"{len(below)} of {len(ids)} chunk(s) below tolerance {codex.space.tolerance} "
                    f"(worst {float(np.min(cos)):.10f})"))
    return out


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(8 << 20), b""):
            h.update(block)
    return h.hexdigest()


def tree_digest(path: Path, *, threads: int | None = None, exclude: Sequence[str] = ()) -> dict[str, Any]:
    """`{files, bytes, sha256}` of every file under `path`: the sha256 of
    the sorted lines `<relative path> <size> <sha256 of its bytes>` (a link
    as `<relative path> -> <target>`). Two trees with one digest hold the
    same bytes at the same paths — how a copy is proven its source's, as
    `collection.adopt_bundles_root` proves its copy by size and SHA-256.
    Threads, since it is I/O and hashlib lets go of the GIL (the cores the
    node allows, CLAUDE.md: multi-threading is a must). An absent tree is
    `{files: 0, bytes: 0, sha256: None}`.

    THE STANDARD, NOT ADOPTED: a Merkle tree over the files (BitTorrent v2's
    piece layers, 09 §9.16's members) would prove a part of the tree without
    reading the rest; here both whole trees are read once anyway, and one
    flat digest is the whole proof.

    `exclude`: relative paths left out on purpose — a file the carry itself
    takes out of its copy (`prove_copy`), named, never a pattern."""
    from app.engines import parallel
    path = Path(path)
    skip = {str(x) for x in exclude}
    if not path.exists():
        return {"files": 0, "bytes": 0, "sha256": None}
    files: list[tuple[str, Path]] = []
    links: list[str] = []
    for base, dirs, names in os.walk(path):
        dirs.sort()
        for d in list(dirs):
            if (Path(base) / d).is_symlink():
                links.append(f"{(Path(base) / d).relative_to(path).as_posix()} -> {os.readlink(Path(base) / d)}")
                dirs.remove(d)
        for nm in sorted(names):
            p = Path(base) / nm
            rel = p.relative_to(path).as_posix()
            if rel in skip:
                continue
            if p.is_symlink():
                links.append(f"{rel} -> {os.readlink(p)}")
            elif p.is_file():
                files.append((rel, p))
    n = threads or max(4, parallel.processes())
    with ThreadPoolExecutor(max_workers=n) as ex:
        sums = list(ex.map(lambda rp: _file_sha256(rp[1]), files))
    sizes = [p.stat().st_size for _, p in files]
    lines = sorted([f"{rel} {size} {h}" for (rel, _), size, h in zip(files, sizes, sums)] + links)
    return {"files": len(files), "bytes": int(sum(sizes)),
            "sha256": "sha256:" + hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()}


def _bytes_under(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    total = 0
    for base, _dirs, names in os.walk(path):
        for nm in names:
            try:
                st = os.lstat(Path(base) / nm)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                total += st.st_size
    return total


#: what the carry copies and `room` counts, by its path in the collection
COPIED = ("lance", "index", "state/manifest.sqlite")
#: what a case-J sister's carry copies: no vector of her sister's — and her
#: SHARD's parts, seeded from her sister's (`seed_parts`, COPIED: choice B)
SHARD_PARTS = "shard"
SISTER_PARTS = (SHARD_PARTS, "index", "state/manifest.sqlite")
#: what a re-creation (case A) copies: its vector table, text index and
#: manifest, its SHARD's parts (seeded, copied: choice B) and its bundle tree
#: (copied in a same-space carry; counted always: the room is not short)
BUNDLES = "state/bundles"
RECREATE_PARTS = COPIED + (SHARD_PARTS, BUNDLES)
#: and a re-cut (relayered) sister's: no text index either, the worker builds hers
RECUT_SISTER_PARTS = ("state/manifest.sqlite",)


def sample_seed(request_digest: str, runs) -> bytes:
    """The carry's sample seed: THE SAME REQUEST ON THE SAME RUN DRAWS THE
    SAME CHUNKS, so a sample that failed is not drawn away by running again,
    and a re-calibrated run (the operator fixed the engine) draws anew. Its
    own check, no adversary to out-guess, so it needs no secrecy and is
    recorded either way. `runs`: the runs calibrate measured."""
    return hashlib.sha256("\0".join(("louise recreate sample", request_digest,
                                     *sorted(runs))).encode("utf-8")).digest()


def _tree(root: Path, name: str, rel: str) -> Path:
    """One of `COPIED` of a collection: its vector table at the one path
    every reader opens (app/store/vector_place.py `table_dir`), the rest beside it."""
    from app.store import vector_place
    return vector_place.table_dir(root, name) if rel == "lance" else Path(root) / name / rel


def to_copy(root: Path, pred_name: str, name: str, *, index_by_path: bool = False,
            parts: tuple[str, ...] = COPIED) -> dict[str, int]:
    """The bytes of each of `parts` (of `COPIED`) the target does not hold
    yet (a resumed carry counts only what is left), counted from the
    predecessor's files by their size. `index_by_path`: a sister's text
    index, whose language groups she reads where they lie (carry
    `_sister_index`, `text_index.share`; never a hard link): only
    the rest of it counts. `parts`: what the carry copies — a case-J
    sister copies no vector table (`SISTER_PARTS`), a re-cut one no text
    index either (`RECUT_SISTER_PARTS`); gutenberg-nemo's dry run counted
    gutenberg's 54-GB index and 19-GiB table it never copies (2026-11-27)."""
    from app.hold import text_index
    out: dict[str, int] = {}
    for rel in parts:
        if rel == SHARD_PARTS:
            out[rel] = _seed_bytes(root, pred_name, name)
            continue
        there, src = _tree(root, name, rel), _tree(root, pred_name, rel)
        if not there.exists() or (there.is_dir() and not any(there.iterdir())):
            out[rel] = _bytes_under(src) if src.exists() else 0
            if rel == "index" and src.is_dir():
                # her sister's language groups are where her placement puts
                # them — `<pred>/index` itself, or the sister's index her placement
                # names: read there by path (0), or copied from THERE
                here = sum(_bytes_under(g) for g in text_index.group_dirs(src))
                at = text_index.base(src)
                out[rel] -= here
                if not index_by_path:
                    out[rel] += here if at == src else sum(_bytes_under(g) for g in text_index.group_dirs(at))
    return out


def _seed_bytes(root: Path, pred_name: str, name: str) -> int:
    """The bytes the seed copies (`seed_parts`): every part her sister's
    latest snapshot names that her SHARD does not hold yet (a resumed seed
    counts only what is left) — none where her SHARD and her sister's share
    a store (B1, app/hold/part_store.py): each part is then a link."""
    from . import collection as col, part_store, seed
    try:
        snap = seed.latest_snapshot(root, pred_name)
    except CodexError:
        return 0
    dst = col.shard_dir_of(Path(root), name)
    if part_store.shares_store(col.shard_dir_of(Path(root), pred_name), dst):
        return 0
    return sum(int(b) for path, b, _r in seed.parts_of(snap) if not (dst / path).is_file())


def _lands(root: Path, name: str, rel: str) -> Path:
    """Where the copy of `rel` is written: beside the target, but its vector
    table where its bytes live — the build area for a re-created collection
    placed there (`vector_place.place_new`), and, before it is made (the dry
    run), where `new` will place it."""
    from app.store import vector_place
    for kind, sub, env in ((SHARD_PARTS, "shard", "SHARDS_ROOT"), (BUNDLES, BUNDLES, "BUNDLES_ROOT")):
        if rel == kind:
            # its own filesystem (a link to `<ROOT>/<name>`, the bulk
            # storage), and, before it is made, where `create` will link it
            link = Path(root) / name / sub
            if link.exists():
                return link.resolve()
            shared = os.getenv(env, "").strip()
            return Path(shared) / name if shared else link
    if rel != "lance":
        return Path(root) / name / rel
    link = vector_place.table_dir(root, name)
    if link.exists() or link.is_symlink():
        return vector_place.physical(link)
    if vector_place.applies(root):
        vector_place.mounted()                      # refused, not counted on the container's disk
    return vector_place.destination_for_new(root, name)


def rooms(root: Path, pred_name: str, name: str, *, make: bool = True,
          index_by_path: bool = False, parts: tuple[str, ...] = COPIED) -> list[dict[str, Any]]:
    """`[{where, need, free}]`, one per filesystem the carry writes to: the
    predecessor's vector table, text index and manifest, each counted only
    where the target does not hold it yet (a resumed carry), on the
    filesystem it lands on (the vector table in the build area, the rest on
    the data pool, `_lands`). A copy-on-write filesystem may need none of it
    (`cp --reflink`); it is not counted on. `make=False` (the dry run)
    makes nothing: the free space is read where the target would be made."""
    import shutil
    dst = Path(root) / name
    sizes = to_copy(root, pred_name, name, index_by_path=index_by_path, parts=parts)
    if make:
        dst.mkdir(parents=True, exist_ok=True)
    by_fs: dict[int, dict[str, Any]] = {}
    for rel in parts:
        where = _lands(root, name, rel)
        while not where.exists() and where != where.parent:
            where = where.parent
        row = by_fs.setdefault(where.stat().st_dev, {"where": str(where), "need": 0,
                                                     "free": shutil.disk_usage(where).free})
        row["need"] += sizes.get(rel, 0)
    return list(by_fs.values())


def room(root: Path, pred_name: str, name: str, *, make: bool = True,
         index_by_path: bool = False, parts: tuple[str, ...] = COPIED) -> tuple[int, int]:
    """`(bytes the carry's copy needs, bytes free where it writes)` on the
    filesystem with the least to spare (`rooms`): one that cannot hold its
    share refuses the whole carry."""
    worst = min(rooms(root, pred_name, name, make=make, index_by_path=index_by_path, parts=parts),
                key=lambda r: r["free"] - r["need"])
    return worst["need"], worst["free"]


def no_room(pred_name: str, name: str, need: int, free: int) -> str:
    """The carry's refusal when the copy does not fit (the run's and the dry
    run's one sentence)."""
    return (f"carry: copying {pred_name}'s SHARD parts, vector table, text index and manifest needs {human(need)} "
            f"and {human(free)} is free where {name} lives: nothing was copied. Free the space, then "
            f"run this again")


def vectorless_write_free(root: Path, name: str) -> bool:
    """The dry run's reading of `carry.unembedded_why_not` (what case F's
    carry asks before its sample): no row in `name`'s vector table and no
    document marked embedded, its manifest read so that not a file changes.
    False wherever either cannot be read: not proven vector-free."""
    from app.engines import spaces
    manifest = Path(root) / name / "state" / "manifest.sqlite"
    if not manifest.is_file() or spaces.known_lance_rows(_tree(root, name, "lance")) != 0:
        return False
    return _read_write_free(manifest, "SELECT COUNT(*) FROM (SELECT 1 FROM documents WHERE embed_done > 0 "
                                      "LIMIT 1)") == 0


def _documents_write_free(manifest: Path) -> int | None:
    return _read_write_free(manifest, "SELECT COUNT(*) FROM documents")


def _read_write_free(manifest: Path, sql: str) -> int | None:
    """`carry._documents`, writing nothing: a read-only SQLite open of a WAL
    database at rest CREATES its -wal and -shm files (and cannot remove
    them), so where neither exists — no connection is open, every commit is
    in the main file — it is read `immutable=1` (no -shm, no lock). Where
    they exist, a connection has it open: read `mode=ro`, whose only write
    is the read mark every reader takes in the -shm."""
    import sqlite3
    if not manifest.is_file():
        return None
    at_rest = not any(Path(f"{manifest}{s}").exists() for s in ("-wal", "-shm"))
    con = sqlite3.connect(f"file:{manifest.as_posix()}?mode=ro{'&immutable=1' if at_rest else ''}", uri=True)
    try:
        return int(con.execute(sql).fetchone()[0])
    except sqlite3.OperationalError:
        return 0                                    # no documents table: nothing held
    except sqlite3.DatabaseError:
        return None                                 # a checkpoint under an immutable read
    finally:
        con.close()


def counts(root: Path, name: str, *, write_free: bool = False) -> dict[str, int | None]:
    """The documents a collection's manifest holds and the rows its vector
    table holds (None where it cannot be read). `write_free` (the dry run):
    the manifest read so that not a file changes."""
    from app.engines import spaces
    from .carry import _documents
    from app.store import vector_place
    base = Path(root) / name
    manifest = base / "state" / "manifest.sqlite"
    return {"documents": _documents_write_free(manifest) if write_free else _documents(manifest),
            "vectors": spaces.known_lance_rows(vector_place.table_dir(root, name))}


def prove_copy(root: Path, pred_name: str, name: str, *, vectors: bool = True,
               dropped: Sequence[str] = ()) -> dict[str, Any]:
    """After the carry: the vector table and the text index are the
    predecessor's byte for byte (`tree_digest`, both sides), and the two
    manifests hold as many documents. The manifest itself is re-pinned by
    the carry and is held by its count, as hold/carry.py holds it. Raises
    `CopyMismatch` naming what differs. `vectors=False` (a predecessor
    holding none, `unembedded_why_not`): no vector table is carried, and
    both sides are held to 0 rows instead of to one tree (an absent table
    and an empty one hold the same nothing).

    `dropped`: the files the carry itself took out of its copy, as
    `<tree>/<relative path>` (`carry`'s `done["dropped"]`): left out on both
    sides, and only they. A re-creation whose facets differ drops the copied
    facet marker so the target counts its own (596fd18); until 2026-11-13 the
    proof then counted that very file and refused legi F's copy (242 files
    against 241)."""
    out: dict[str, Any] = {"from": counts(root, pred_name), "to": counts(root, name)}
    bad = [k for k in ("documents", "vectors") if out["from"][k] != out["to"][k]]
    if not vectors:
        bad += [f"{side} holds {out[side]['vectors']} vector(s)" for side in ("from", "to")
                if out[side]["vectors"] != 0]
        out["lance"] = {"files": 0, "bytes": 0, "sha256": None, "carried": False}
    for tree in (("lance", "index") if vectors else ("index",)):
        skip = [d.split("/", 1)[1] for d in dropped if d.startswith(f"{tree}/")]
        a_dir, b_dir = _tree(root, pred_name, tree), _tree(root, name, tree)
        if tree == "index" and _read_apart(a_dir, b_dir):
            # THE INDEX AS EACH ONE READS IT (`text_index.index_digest`, the
            # sister carry's proof): one of them reads its language groups at
            # a sister's and the other does not read them there. Their own two
            # folders byte for byte prove nothing of what a search reads —
            # gutenberg-nemo, 2026-12-17: the predecessor's `index/` held a
            # catalogue and no group, its copy was proven identical, and the
            # copy searched nothing for two days
            from app.hold import text_index
            a = text_index.index_digest(root, pred_name, exclude=skip)
            b = text_index.index_digest(root, name, exclude=skip)
        else:
            a = tree_digest(a_dir, exclude=skip)
            b = tree_digest(b_dir, exclude=skip)
        out[tree] = b
        if a != b:
            bad.append(f"{tree}/ ({a['files']} files {a['sha256']} against {b['files']} files {b['sha256']})")
    if bad:
        raise CopyMismatch(f"carry: {name} is not {pred_name}'s copy: {'; '.join(bad)}. Nothing is "
                           f"recorded; pause both and run the re-creation again")
    return out


def _read_apart(a_dir: Path, b_dir: Path) -> bool:
    """Whether the two collections read their language groups in different
    places while one of them reads a sister's (app/hold/text_index.py `base`).
    Both reading the SAME sister's are the same files, and each reading its
    own is what the two folders' digests compare."""
    from app.hold import text_index
    a_at, b_at = text_index.base(a_dir), text_index.base(b_dir)
    return a_at != b_at and (a_at != a_dir or b_at != b_dir)


def _ack_record(root: Path, pred_name: str, name: str, codex: Codex) -> tuple[Path | None, str | None]:
    """The record `carry_ack` would carry to `codex`, or (None, why not).

    Its predecessor's own first; else THIS PEER'S record of the same text
    under any held collection (04 §4.4: "an acknowledgement is of a text,
    identified by its hash"; 09 §9.13; München, 2026-12-04, case J: Normattiva
    holds no ack.json of its own, and her sister's carry refused). Only a
    record of the very terms the Codex pins is ever carried."""
    want = getattr(codex.license, "terms_sha256", None)
    if not want:
        return None, f"{name}'s Codex pins no terms text"
    own = Path(root) / pred_name / "state" / "ack.json"
    why = None
    for src in [own] + sorted(p for p in Path(root).glob("*/state/ack.json")
                              if p.parent.parent.name not in (pred_name, name)):
        if not src.is_file():
            continue
        try:
            body = json.loads(src.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            why = why or f"{src} does not read"
            continue
        if body.get("terms_sha256") == want:
            return src, None
        if src == own:
            why = (f"it acknowledges {str(body.get('terms_sha256'))[:23]}…, the Codex pins "
                   f"{str(want)[:23]}… — `louise hold collection ack {name}`")
    return None, why or (f"{pred_name} holds no acknowledgement, nor does any collection held here of "
                         f"the terms {str(want)[:23]}… — `louise hold collection ack {name}`")


def ack_not_carried(root: Path, pred_name: str, name: str, codex: Codex) -> str | None:
    """Why `carry_ack` would NOT carry an acknowledgement to `codex`, or None
    when it would — said without writing: `carry --rechunked --dry-run` reads
    its target under the ack its --yes carries before the re-key, and stops
    where the --yes would (invariant 9)."""
    return _ack_record(root, pred_name, name, codex)[1]


def carry_ack(root: Path, pred_name: str, name: str, codex: Codex) -> str:
    """This peer's acknowledgement of the terms, kept for the re-created
    collection or the sister when it pins the very terms text the record
    acknowledges (09 §9.13; invariant 9: "one ack covers corpus,
    pre-embeddings and SHARD"): her predecessor's own, else this peer's under
    any held collection (`_ack_record`). Copied byte for byte — it says when,
    and for which Codex, the operator acknowledged those bytes on this peer —
    so the record outlives the collection it came from. Another terms text is
    acknowledged again by the operator (`hold collection ack`), never carried."""
    dst = Path(root) / name / "state" / "ack.json"
    src, why = _ack_record(root, pred_name, name, codex)
    if src is None:
        return "none held" if not (Path(root) / pred_name / "state" / "ack.json").is_file() \
            else f"not carried: {why}"
    if dst.is_file() and dst.read_bytes() == src.read_bytes():
        return "present"
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".json.tmp")
    tmp.write_bytes(src.read_bytes())
    os.replace(tmp, dst)
    return "carried" if src.parent.parent.name == pred_name else f"carried from {src.parent.parent.name}"


# ---- swap -------------------------------------------------------------------

def human(n: int | None) -> str:
    if n is None:
        return "?"
    for unit, size in (("GiB", 1 << 30), ("MiB", 1 << 20), ("KiB", 1 << 10)):
        if n >= size:
            return f"{n / size:.1f} {unit}"
    return f"{n} B"


def forget_plan(root: Path, name: str) -> dict[str, Any]:
    """What `hold collection forget <name>` would remove (its own dry run,
    app/hold/forget.py) and its size: every inode counted once, and FREED
    only where every name it has is among what goes — a part an earlier
    carry hard-linked (before 2026-11-27; never since: app/format/file_copy.py)
    stays on disk — and never what its forget hands over to the collection
    that reads it: its origin directory (`forget.handed_inodes`)."""
    from .forget import CorpusInside, forget, handed_inodes
    # a corpus inside the predecessor, nobody else reading it, goes only with
    # --with-corpus (2026-12-02): the plan says so, for the operator's yes
    try:
        plan, with_corpus = forget(Path(root), name, dry_run=True), False
    except CorpusInside:
        plan, with_corpus = forget(Path(root), name, dry_run=True, with_corpus=True), True
    handed = handed_inodes(Path(root), name)
    seen: dict[tuple[int, int], list[int]] = {}
    for p in plan.get("would_remove") or ():
        p = Path(p)
        walk = [(str(p.parent), [], [p.name])] if not p.is_dir() or p.is_symlink() else os.walk(p)
        for base, dirs, names in walk:
            for nm in names:
                try:
                    st = os.lstat(Path(base) / nm)
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                key = (st.st_dev, st.st_ino)
                if key in handed:
                    continue                        # handed over to its reader, never freed
                if key in seen:
                    seen[key][2] += 1
                else:
                    seen[key] = [st.st_size, st.st_nlink, 1]
    total = sum(v[0] for v in seen.values())
    freed = sum(v[0] for v in seen.values() if v[2] >= v[1])
    return {"would_remove": list(plan.get("would_remove") or ()), "kept": list(plan.get("kept") or ()),
            "corpus_kept": [c["path"] for c in plan.get("corpus_kept") or ()], "with_corpus": with_corpus,
            "files": len(seen), "bytes": total, "freed": freed}


_CODEX_LINE = re.compile(r'^codex\s*=.*$', re.MULTILINE)
_EMBED_LINE = re.compile(r'^(embed|embed_mode)\s*=.*$', re.MULTILINE)


def carried_file(text: str, collection_id: str) -> tuple[str, str | None]:
    """`(the file, the predecessor's embed mode)`: the predecessor's
    collection file (07 §7.8) for the re-created collection, every key as
    the operator left it — its slices, kinds, sharing, encoder, reranker —
    but `codex`, the new collection's id, and `embed`, "off": embedding
    stays off until the operator turns it on (docs/notes/new-collection.md).
    Only the top-level lines before the first table are edited; the result
    is read back and must say exactly that, or nothing is written."""
    head_end = re.search(r'^\[', text, re.MULTILINE)
    head, tail = (text[:head_end.start()], text[head_end.start():]) if head_end else (text, "")
    if len(_CODEX_LINE.findall(head)) != 1:
        raise CodexError("the predecessor's collection file names its codex other than once on a "
                         "line of its own: it is carried by hand")
    before = tomllib.loads(text)
    mode = before.get("embed", before.get("embed_mode"))
    head = _EMBED_LINE.sub("", head)
    head = _CODEX_LINE.sub(f'codex = "{collection_id}"\nembed = "off"', head, count=1)
    head = re.sub(r'\n{3,}', "\n\n", head)
    out = head + tail
    after = tomllib.loads(out)
    want = {k: v for k, v in before.items() if k not in ("codex", "embed", "embed_mode")}
    if after.get("codex") != collection_id or after.get("embed") != "off" or \
            {k: v for k, v in after.items() if k not in ("codex", "embed")} != want:
        raise CodexError("the predecessor's collection file does not carry by its two lines: it is "
                         "carried by hand")
    return out, (str(mode) if mode is not None else None)
