"""The five peer messages (09 §9.9; 04 §4.2) — their bodies, the rules a
receiver applies before reading a field, and the answers to pulls.
Migration step 9c.

Every message is a signed envelope (09 §9.2, app/hold/envelope.py) carried
as the body of an HTTP POST under `/api/share/` (app/share/api.py); the
sender is identified by `body.key` and nothing else. A receiver verifies
the signature, drops a body whose `time` is more than one interval in the
future, and answers a pull with self-verifying objects — the exact stored
bytes, base64, each with its hash — which are therefore not signed again.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

from app.hold import shard as shard_mod, envelope as env, snapshot as sn
from app.hold.codex import SNAPSHOT_ID_FORM, CodexError, canonical_json
from app.share import peers

#: a pull's snapshot id (09 §9.4): checked before it names a file
_SNAPSHOT_ID_RE = re.compile(SNAPSHOT_ID_FORM)

DIGEST_KIND, EVENT_KIND, PULL_KIND = "louise-digest", "louise-event", "louise-pull"
DIGEST_VERSION, EVENT_VERSION, PULL_VERSION = 2, 1, 1
EVENT_TYPES = ("snapshot", "codex", "attestation", "flag", "bundle")
PULL_WHATS = ("codex", "snapshot", "attestations", "patch")


class MessageError(CodexError):
    """A message a receiver drops, and why."""


# ---- time ---------------------------------------------------------------------------

def time_text(now: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if now is None else now))


def parse_time(text: str) -> float:
    try:
        return time.mktime(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ")) - time.timezone
    except (TypeError, ValueError):
        raise MessageError(f"not a time of 09 §9.1: {text!r}") from None


def check_time(body: dict[str, Any], *, now: float, max_age_s: float | None = None) -> float:
    """The body's time as seconds; refused when more than one interval in
    the future, or — for an event — older than `max_age_s`."""
    t = parse_time(body.get("time"))
    if t > now + peers.FUTURE_S:
        raise MessageError(f"a message from the future ({body.get('time')}) is dropped (04 §4.2)")
    if max_age_s is not None and t < now - max_age_s:
        raise MessageError(f"an event older than seven days ({body.get('time')}) is dropped")
    return t


# ---- bodies -------------------------------------------------------------------------

def collection_entry(codex, snapshot: sn.Snapshot | None, members, *, codex_bytes: bytes,
                     lineage_id: str, coverage=(), deprecated_members=()) -> dict[str, Any]:
    """One digest entry (09 §9.9): the collection as THIS peer holds it.
    `deprecated_members`: bundles their producer deprecated, still served
    for a while and listed apart so nobody starts a fetch of one; present
    only when there are any (a reader that does not know the key sees the
    entry it always saw)."""
    out = {
        "collection_id": codex.collection_id,
        "lineage_id": lineage_id,
        "title": codex.descriptive.title,
        "snapshot_id": snapshot.snapshot_id if snapshot else None,
        "snapshot_hash": snapshot.hash if snapshot else None,
        "codex_hash": "sha256:" + hashlib.sha256(codex_bytes).hexdigest(),
        "license": codex.license.cls,
        "privacy": codex.privacy,
        "members": [m.to_dict() for m in members],
        "coverage": list(coverage),
    }
    if deprecated_members:
        out["deprecated_members"] = [m.to_dict() for m in deprecated_members]
    return out


def digest_body(*, key: str, address: str, neighbours: list[dict[str, str]],
                benchmarks: list[dict[str, Any]], collections: list[dict[str, Any]],
                now: float | None = None, peer_port: int | None = None) -> dict[str, Any]:
    """09 §9.9's digest body: who, where, how fast per space, what is held —
    and, when the sender shares, the port its swarm listens on."""
    body = {"kind": DIGEST_KIND, "version": DIGEST_VERSION, "key": key, "time": time_text(now),
            "address": address, "neighbours": neighbours[:peers.MAX_NEIGHBOURS_LISTED],
            "benchmarks": benchmarks, "collections": collections}
    if peer_port is not None:
        body["peer_port"] = int(peer_port)
    return body


def event_body(*, key: str, type_: str, payload: dict[str, Any],
               now: float | None = None) -> dict[str, Any]:
    if type_ not in EVENT_TYPES:
        raise MessageError(f"an event is one of {EVENT_TYPES}, not {type_!r}")
    return {"kind": EVENT_KIND, "version": EVENT_VERSION, "key": key, "time": time_text(now),
            "type": type_, "payload": payload}


def event_id(body: dict[str, Any]) -> str:
    """`H(canonical JSON of body)` — computed by the receiver, carried nowhere."""
    return env.body_id(body)


def pull_body(*, key: str, what: str, collection_id: str, snapshot_id: str | None = None,
              since: str | None = None, now: float | None = None,
              part: str | None = None, have: list[str] | None = None,
              kind: str = "records") -> dict[str, Any]:
    """`part` and `have` belong to a `patch` pull (app/share/patch.py): the
    part as `<slice>/<NNNNN>` and the hash of every line of the version the
    asker holds; every other pull carries neither. `part_kind: "figures"` asks
    for the part's plates container, `have` then naming its plates; a
    records patch carries no `kind`."""
    if what not in PULL_WHATS:
        raise MessageError(f"a pull is one of {PULL_WHATS}, not {what!r}")
    body = {"kind": PULL_KIND, "version": PULL_VERSION, "key": key, "time": time_text(now),
            "what": what, "collection_id": collection_id, "snapshot_id": snapshot_id,
            "since": since}
    if what == "patch":
        body.update(part=part, have=list(have or []))
        if kind != "records":
            body["part_kind"] = kind
    return body


# ---- receiving ----------------------------------------------------------------------

def open_digest(envelope: dict[str, Any], *, now: float) -> dict[str, Any]:
    body = env.verify(env.DIGEST, envelope)
    if body.get("kind") != DIGEST_KIND or body.get("version") not in (1, DIGEST_VERSION):
        raise MessageError("not a louise-digest this build reads (09 §9.9)")
    check_time(body, now=now)
    for field in ("address", "neighbours", "benchmarks", "collections"):
        if field not in body:
            raise MessageError(f"a digest carries {field!r} (09 §9.9)")
    return body


def open_event(message: dict[str, Any], *, now: float) -> tuple[dict[str, Any], int]:
    """The verified body and the hops left; the envelope is {body, sig, hops}."""
    if not isinstance(message, dict) or set(message) != {"body", "sig", "hops"}:
        raise MessageError("an event is exactly {body, sig, hops} (09 §9.9)")
    hops = message["hops"]
    if not isinstance(hops, int) or isinstance(hops, bool) or hops < 0 or hops > peers.HOPS:
        raise MessageError(f"hops is an integer from 0 to {peers.HOPS}, got {hops!r}")
    body = env.verify(env.EVENT, {"body": message["body"], "sig": message["sig"]})
    if body.get("kind") != EVENT_KIND or body.get("version") != EVENT_VERSION:
        raise MessageError("not a louise-event this build reads (09 §9.9)")
    if body.get("type") not in EVENT_TYPES or not isinstance(body.get("payload"), dict):
        raise MessageError("an event names one of the five types and carries a payload object")
    check_time(body, now=now, max_age_s=peers.EVENT_TTL_S)
    return body, hops


def open_pull(envelope: dict[str, Any], *, now: float) -> dict[str, Any]:
    body = env.verify(env.EVENT, envelope)
    if body.get("kind") != PULL_KIND or body.get("version") != PULL_VERSION:
        raise MessageError("not a louise-pull this build reads (09 §9.9)")
    if body.get("what") not in PULL_WHATS or not isinstance(body.get("collection_id"), str):
        raise MessageError("a pull names what it wants and the collection")
    if body["what"] == "patch":
        from app.share import patch as patch_mod
        have = body.get("have")
        if not isinstance(body.get("part"), str) or not patch_mod.PART_RE.match(body["part"])                 or not isinstance(body.get("snapshot_id"), str):
            raise MessageError("a patch pull names the part as <slice>/<NNNNN> and the snapshot")
        if not isinstance(have, list) or len(have) > patch_mod.MAX_HAVE                 or not all(isinstance(h, str) and patch_mod.HASH_RE.match(h) for h in have):
            raise MessageError(f"a patch pull's `have` is at most {patch_mod.MAX_HAVE} line hashes")
        if body.get("part_kind", "records") not in patch_mod.KINDS:
            raise MessageError(f"a patch pull's part is one of {patch_mod.KINDS}")
    check_time(body, now=now)
    return body


# ---- answering pulls ------------------------------------------------------------------

def item(path: str, data: bytes) -> dict[str, Any]:
    return {"path": path, "sha256": "sha256:" + hashlib.sha256(data).hexdigest(),
            "b64": base64.b64encode(data).decode("ascii")}


def verify_items(items: list[dict[str, Any]]) -> list[tuple[str, bytes]]:
    """The bytes of each item, once its hash is its own; a mismatch is a lie
    (04 §4.2) and raises naming the path."""
    out = []
    for it in items:
        data = base64.b64decode(it["b64"])
        got = "sha256:" + hashlib.sha256(data).hexdigest()
        if got != it.get("sha256"):
            raise MessageError(f"{it.get('path')}: the bytes hash {got}, the item says "
                               f"{it.get('sha256')} — a lie, dropped (04 §4.2)")
        out.append((it["path"], data))
    return out


def _chain(root: Path, codex, resolve) -> list:
    """The Codex and the ones it comes from, along `continues`, `derived_from`
    and `replaces`, back to the root (09 §9.9's codex event and pull)."""
    out, seen_ids, todo = [], set(), [codex]
    while todo:
        c = todo.pop(0)
        if c.collection_id in seen_ids:
            continue
        seen_ids.add(c.collection_id)
        out.append(c)
        for ref in (c.continues, c.derived_from,
                    getattr(c.replaces, "collection_id", None) if c.replaces else None):
            if ref:
                parent = resolve(ref)
                if parent is not None:
                    todo.append(parent)
    return out


def unserved(codex) -> bool:
    """A pull is never answered for a collection that is not public — a
    never-share one (04 §4.4: "not served"), or a restricted one, shared
    "only with peers on the local trust list" (04 §4.4; 09 §9.9: "only in
    digests sent to keys on the sender's allow list") where no such list
    exists, so the seeder and the digest share it with nobody (2026-12-11)
    — nor for one below half precision (04 §4.4, operator 2026-12-06;
    app/share/precision.py): the same empty answer as a collection not held,
    so the asker moves on to nothing. Found 2026-12-06: the answer served any
    held collection asked for by id."""
    from app.share import precision
    return getattr(codex, "privacy", "public") != "public" or precision.refusal(codex) is not None


def _shared_collection(name: str):
    """The collection `name` as this node shares it — one the worker runs,
    an annotations collection, an offline one, never a LOCKED one: the list
    the digest announces from (app/share/gossip.py) — or None."""
    from app.engines import collections as collections_mod
    try:
        c = collections_mod.by_name(name)
        if c is not None:
            return c
        for other in (*collections_mod.load_annotations(), *collections_mod.load_offline()):
            if other.name == name and not getattr(other, "locked", False):
                return other
    except Exception:   # noqa: BLE001 — a listing that fails answers nothing, never everything
        return None
    return None


def withheld(name: str, codex):
    """`(collection, why)`: the collection `name` as this peer gives it to
    others and None — or None and why a pull of it is answered with nothing.
    The Codex's own bar first (`unserved`), then THE resolution every path
    that hands a collection out asks (`seeder.refusal`: `share = true` in its
    file, its copy in use, its terms acknowledged on this peer), so what the
    digest announces, the seeder serves and a pull answers cannot differ
    (04 §4.2: "announcing what you do not serve would be a lie"; §4.3: served
    "unless the collection's TOML says `share = false`"; §4.4; invariant 9).

    Found 2026-12-18, filling in the table of what a peer is given: a pull of
    a Codex, of a snapshot — its parts, their roots and every uid of its
    delta — and of the attestations was answered to any neighbour that named
    the id, for a collection whose file says `share = false` and for one
    whose terms this peer never acknowledged. The digest (2026-12-11), the
    seeder and the part patch (2026-12-11) asked; these three were the pull
    answers the fixes of 2026-12-06 and 2026-12-11 left on the Codex's bar
    alone."""
    if unserved(codex):
        return None, "its Codex is not public, or its space is below half precision"
    from app.share import seeder
    c = _shared_collection(name)
    if c is None:
        return None, "no collection this node shares has that name"
    try:
        why = seeder.refusal(c)
    except Exception as e:   # noqa: BLE001 — a gate that fails withholds, never serves
        why = f"its share could not be read ({type(e).__name__})"
    return (None, why) if why is not None else (c, None)


def answer_pull(root: Path, body: dict[str, Any]) -> dict[str, Any]:
    """`{"items": [...]}` — the exact stored bytes of what was asked, or an
    empty list for a collection this peer does not hold, or holds and does
    not give to others (`withheld`): the same answer, so the asker moves on
    and learns nothing of what is held here."""
    from app.hold import collection as col
    root = Path(root)
    try:
        name = col.name_of(root, body["collection_id"])
        codex = col.read(root, name)
    except (CodexError, FileNotFoundError, OSError):
        return {"items": []}
    shared, _why = withheld(name, codex)
    if shared is None:
        return {"items": []}
    shard_tree = col.shard_dir_of(root, name)
    what = body["what"]
    if what == "codex":
        items = []
        for c in _chain(root, codex, col.resolver(root)):
            try:
                cname = col.name_of(root, c.collection_id)
                data = (col.shard_dir_of(root, cname) / shard_mod.CODEX_PATH).read_bytes()
            except (CodexError, FileNotFoundError, OSError):
                data = canonical_json(c.to_dict())
            items.append(item(f"codex/{shard_mod._hex(c.collection_id)}.json", data))
        return {"items": items}
    if what == "snapshot":
        sid = body.get("snapshot_id")
        if sid is not None and not (isinstance(sid, str) and _SNAPSHOT_ID_RE.fullmatch(sid)):
            return {"items": []}             # 09 §9.4's form only: never a path of the asker's
        if sid is None:
            from app.share import seeder
            snap = seeder.current_snapshot(shard_tree)
            sid = snap.snapshot_id if snap else None
        if not sid:
            return {"items": []}
        items = []
        for rel in (shard_mod.snapshot_path(sid), shard_mod.snapshot_sig_path(sid)):
            p = shard_tree / rel
            if p.is_file():
                items.append(item(rel, p.read_bytes()))
        return {"items": items}
    if what == "patch":
        return {"items": _answer_patch(root, name, shard_tree, body, shared)}
    since = parse_time(body["since"]) if body.get("since") else None
    d = root / name / "state" / "attestations" / shard_mod._hex(codex.collection_id)
    items = []
    for p in sorted(d.glob("*.json")) if d.is_dir() else []:
        data = p.read_bytes()
        if since is not None:
            try:
                t = parse_time(json.loads(data)["body"]["time"])
            except (KeyError, TypeError, ValueError, MessageError):
                continue
            if t <= since:
                continue
        items.append(item(f"attestations/{p.name}", data))
    return {"items": items}


def _answer_patch(root: Path, name: str, shard_tree: Path, body: dict[str, Any], c) -> list[dict[str, Any]]:
    """A `patch` pull (app/share/patch.py): the patch from the asker's lines
    to the part as the named snapshot lists it, from this peer's cache when
    another peer asked the same. Nothing when this peer does not hold that
    snapshot or that version of the part (the asker then fetches the part)."""
    from app.hold import snapshot as sn
    from app.share import patch as patch_mod
    from app.store import platform_config
    sid, part = body["snapshot_id"], body["part"]
    kind = body.get("part_kind", "records")
    if not _SNAPSHOT_ID_RE.fullmatch(sid):
        return []                            # 09 §9.4's form only: never a path of the asker's
    snap_path = shard_tree / shard_mod.snapshot_path(sid)
    if not snap_path.is_file():
        return []
    snap = sn.load(snap_path)
    if kind == "records":
        entry = next((s for s in snap.shards if s.path == f"records/{part}{pack_records_suffix()}"), None)
        make = patch_mod.make
    else:
        entry = next((s for s in snap.figures if patch_mod.figures_part_of(s.path) == part), None)
        make = patch_mod.make_figures
    if entry is None:
        return []
    # a patch IS the part's content: answered only where the part itself
    # is served — shared from here, the terms acknowledged, its member not
    # narrowed out (seeder.refusal; 04 §4.3, §4.4). An empty answer, as for
    # a part not held: the asker fetches the part, and the seeder decides.
    member = shard_mod.records_member(entry.slice) if kind == "records" \
        else f"figures-{shard_mod.check_slice(entry.slice)}"
    from app.share import seeder
    if seeder.refusal(c, member) is not None:
        return []
    target = shard_tree / entry.path
    try:
        if target.stat().st_size != entry.bytes:
            return []                     # this peer holds another version at that path
    except OSError:
        return []
    ttl = platform_config.load().share.patch_cache_s
    data = patch_mod.cached(root / name / "state" / "patches", entry.root, body["have"],
                            lambda: make(target, body["have"]), ttl_s=ttl)
    return [item(patch_mod.answer_path(kind, part), data)]


def pack_records_suffix() -> str:
    from app.pack import records as pack_records
    return pack_records.SUFFIX
