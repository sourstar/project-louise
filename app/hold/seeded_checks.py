"""A SEEDED snapshot's checks from what is already proved (RULE 1; 03 §3.4,
amended 2026-12-18).

A snapshot seeded from another collection's parts (`hold snapshot create
--shards-from`, `collection new` re-creating by carry) holds those parts
byte for byte — the seed hashed every one against its root before it
appeared (app/hold/seed.py `_copy`) — and its Codex decides records and
chunks exactly as the source's does (`seed.record_differences` is empty, or
nothing was seeded). Until today its checks were computed again from zero
all the same, and its copy waited in quarantine for the whole scheduled
plan (München, 2026-12-18, the SHARDs on tank):

    collection              roots                chunks
    gutenberg-nemo.next     1,643 parts, 250 s   83 parts, 9 s
    eurlex5-nemo-1024       26,177 parts, 96 s   1,309 parts, 734 s
    normattiva-nemo-1024    7,461 parts, 28 s    374 parts, 282 s

— beside eurlex5-nemo-1024's 12,126 s of records-vs-origin, which re-parsed
from the origin the very record lines EUR-Lex5's own check had re-parsed.

THREE THINGS, each an identical result kept rather than recomputed:

  - ROOTS FROM THE SEED'S OWN HASH (`attest_seeded`): the seed's
    `{path: root}` is handed to `roots` (`check.Ctx.verified`) and nothing it
    hashed is read again; the relations parts the new snapshot wrote for its
    own id, and any part the seed did not hash, are read as before.
  - THE SOURCE'S VERDICTS CARRIED (`carried`): `records`, `chunks` and
    `records-vs-origin` are functions of the parts' bytes, the
    record-deciding Codex fields, the seed and the image (and, for the origin
    check, of what the origin served when it ran). Where THIS PEER'S OWN
    passing attestation of the source draws, under its seed, exactly the
    parts that seed draws from the new snapshot, and every one of them is
    the same part (seed.SAME) the seed hashed, the new snapshot's
    attestation is that one's — the same check, seed, parts, detail, image
    and TIME (when it was computed: it counts for two cadences from then,
    like the source's) — signed by this key for the new collection. Never
    another key's: a verdict is carried only by the peer that computed it,
    so no signature is borrowed. Anyone can still recompute it from the seed.
  - KEPT BY THE FIRST SCHEDULED RUN (`kept`): the scheduled check's first
    run of a snapshot (`scheduled_checks.argv_for`, `hold check
    --keep-attested`) reports a check from this peer's own PASS attestation
    of that very snapshot, younger than one cadence, that covers what the
    plan would run — every part held for `roots`, the plan's draw under its
    seed for a sampled check — instead of running it again. Later runs of
    the same snapshot run in full, a fresh seed each, as before.

What is never carried: another key's verdict, a failure (it is checked
again), a check whose parts are not the very parts attested, anything once
the Codexes differ in what decides a record. THE STANDARD: a content-
addressed result cache (Bazel's action cache, Nix's store: the same inputs
by hash give the same output, kept rather than rebuilt); the inputs here are
named in the attestation itself, which is why no cache file is needed.
"""
from __future__ import annotations

import json
import os
import time
from calendar import timegm
from pathlib import Path
from typing import Any, Callable, Mapping

from . import check as chk, envelope as env, shard as shard_mod
from .codex import CodexError

#: a carried verdict's checks: functions of the parts' bytes, the
#: record-deciding fields, the seed and the image (`records-vs-origin` also of
#: the origin at its `time`, which the carried attestation keeps)
CARRIED = ("records", "chunks", "records-vs-origin")
#: what the first scheduled run of a snapshot may report from this peer's own
#: attestation of it; never a statistical check, whose vectors keep arriving
KEPT = ("roots", "records", "chunks", "records-vs-origin")
#: 09 §9.8's `time`
TIME_FORM = "%Y-%m-%dT%H:%M:%SZ"
#: 03 §3.6: a `time` further ahead of this clock than this is dropped
AHEAD_S = 3600.0


def utc_now() -> str:
    return time.strftime(TIME_FORM, time.gmtime())


def _epoch(text: Any) -> float | None:
    try:
        return float(timegm(time.strptime(str(text), TIME_FORM)))
    except (TypeError, ValueError):
        return None


def own_bodies(root, name: str, codex, key_text: str, checks: tuple[str, ...]) -> list[dict[str, Any]]:
    """This key's attestations of `checks` held for the collection, VERIFIED,
    newest first. The fields are read before the signature is, so only the
    candidates pay a verification; one that does not verify is not one."""
    d = Path(root) / name / "state" / "attestations" / shard_mod._hex(codex.collection_id)
    try:
        names = sorted(e.name for e in os.scandir(d) if e.name.endswith(".json"))
    except OSError:
        return []
    out = []
    for fname in names:
        try:
            doc = json.loads((d / fname).read_bytes())
            body = doc.get("body") or {}
            if body.get("key") != key_text or body.get("check") not in checks \
                    or body.get("collection_id") != codex.collection_id:
                continue
            body = env.verify(env.ATTESTATION, doc)
        except Exception:                               # noqa: BLE001 — not an attestation
            continue
        out.append(body)
    out.sort(key=lambda b: str(b.get("time") or ""), reverse=True)
    return out


def _name(s) -> str:
    return f"{s.slice}/{s.n:05d}"


def _names(ids) -> set[str] | None:
    got = {chk.shard_name(x) for x in ids or ()}
    return None if None in got else got


# ---- the source's verdicts carried ---------------------------------------------

def carried(root, name: str, codex, snapshot, *, source: str, key_text: str,
            verified: Mapping[str, str]) -> tuple[list[tuple[chk.Outcome, str, str, str]], dict[str, str]]:
    """The source's own verdicts this key may sign for `name`'s seeded
    `snapshot`: `[(outcome, platform_image, time, the source's attestation
    id)]`, and per check not carried, why."""
    from . import collection as col, seed as seed_mod
    src_name, src_codex = col.resolve(root, source)
    diff = seed_mod.record_differences(src_codex, codex)
    if diff:
        return [], {c: f"{src_name} differs in {', '.join(diff)}" for c in CARRIED}
    mine = {_name(s): s for s in snapshot.shards}
    theirs: dict[tuple[str, str], dict[str, Any] | None] = {}

    def source_parts(body) -> dict[str, Any] | None:
        k = (str(body.get("snapshot_id")), str(body.get("snapshot_hash")))
        if k not in theirs:
            try:
                s = seed_mod.latest_snapshot(root, src_name, k[0])
                theirs[k] = {_name(x): x for x in s.shards} if s.hash == k[1] else None
            except (CodexError, OSError, ValueError):
                theirs[k] = None
        return theirs[k]

    def refusal(c: str, body) -> str | None:
        if body.get("result") != chk.PASS:
            return f"its latest is a {body.get('result')}"
        try:
            sigma = bytes.fromhex(str(body.get("seed") or ""))
        except ValueError:
            sigma = b""
        if len(sigma) != 32:
            return "it names no seed"
        want = _names(body.get("shards"))
        if not want:
            return "it names no part"
        drawn = {_name(s) for s in chk.sampled_shards(codex, snapshot, c, seed=sigma)}
        if drawn != want:
            return "its seed draws other parts from this snapshot (a reproduced claim, or another sample)"
        src = source_parts(body)
        if src is None:
            return f"{src_name} no longer holds its snapshot {body.get('snapshot_id')} as it was"
        for n in sorted(want):
            a, b = mine.get(n), src.get(n)
            if a is None or b is None:
                return f"part {n} is not in both snapshots"
            bad = [f for f in seed_mod.SAME if getattr(a, f) != getattr(b, f)]
            if bad:
                return f"part {n} differs in {', '.join(bad)}"
            if verified.get(a.path) != a.root:
                return f"part {n} was not hashed by this seed"
        return None

    bodies = own_bodies(root, src_name, src_codex, key_text, CARRIED)
    out: list[tuple[chk.Outcome, str, str, str]] = []
    why: dict[str, str] = {}
    for c in CARRIED:
        cands = [b for b in bodies if b.get("check") == c]
        if not cands:
            why[c] = f"{src_name} holds no {c} attestation by this key"
            continue
        first = None
        for body in cands:
            reason = refusal(c, body)
            if reason is None:
                parts = [mine[n] for n in sorted(_names(body["shards"]) or ())]
                o = chk.Outcome(c, chk.PASS, dict(body.get("detail") or {}),
                                bytes.fromhex(body["seed"]), chk._shard_ids(codex, parts),
                                why=f"carried from {src_name}'s attestation "
                                    f"{env.body_id(body)[:19]}… ({body.get('time')})")
                out.append((o, str(body["platform_image"]), str(body["time"]), env.body_id(body)))
                break
            first = first or reason
        else:
            why[c] = f"{src_name}'s newest {c} attestation by this key is not carried: {first}"
    return out, why


def attest_seeded(root, name: str, codex, snapshot, *, source: str,
                  verified: Mapping[str, str], key, platform_image: str | None,
                  log: Callable[[str], None] = print) -> dict[str, Any]:
    """Right after a seeded snapshot is created, held to its source's parts
    and signed: `roots` attested from the seed's own hashes, and the
    source's carried verdicts attested for this collection. What cannot be
    carried is left to the scheduled plan, as before. Returns `{roots:
    attestation id or None, carried: {check: id}, not_carried: {check: why},
    why}`; nothing is written without a key and a known image (09 §9.8)."""
    out: dict[str, Any] = {"roots": None, "carried": {}, "not_carried": {}, "why": ""}
    if key is None:
        out["why"] = "this peer has no key: nothing attested (07 §7.8)"
        return out
    if platform_image is None:
        out["why"] = ("this process does not know its image (LOUISE_PLATFORM_IMAGE): "
                      "nothing attested (09 §9.8)")
        return out
    began = time.monotonic()
    report = chk.run(root, name, codex, snapshot, seed=os.urandom(32), checks=("roots",),
                     verified=verified)
    roots = report.outcome("roots")
    if roots is not None and roots.attestable:
        written = chk.write_attestations(root, name, report, codex, snapshot, key,
                                         platform_image=platform_image, now=utc_now())
        out["roots"] = written.get("roots")
    log(f"[seeded checks] {name}: roots {roots.result if roots else 'not run'} — "
        f"{roots.why if roots else ''} ({time.monotonic() - began:.1f} s)")
    if roots is None or roots.result != chk.PASS:
        out["why"] = "roots did not pass: nothing carried"
        return out
    key_text = env.key_text(key.verify_key)
    got, why = carried(root, name, codex, snapshot, source=source, key_text=key_text,
                       verified=verified)
    for o, image, when, src_id in got:
        doc = chk.attestation(o, codex, snapshot, key, platform_image=image, now=when)
        aid = chk.write_attestation(root, name, codex, doc)
        out["carried"][o.check] = aid
        log(f"[seeded checks] {name}: {o.check} PASS carried — {len(o.shards)} part(s), the source's "
            f"seed {o.seed.hex()[:12]}…, image {image[:19]}…, {when} (from {src_id[:19]}…); "
            f"attestation {aid[:19]}…")
    out["not_carried"] = why
    for c, w in why.items():
        log(f"[seeded checks] {name}: {c} not carried — {w}; the scheduled plan runs it")
    return out


# ---- the first scheduled run keeps what is attested ----------------------------

def kept(root, name: str, codex, snapshot, *, key_text: str, period_s: float,
         now: float | None = None) -> Callable[[str], chk.Outcome | None]:
    """`check.run`'s `keep`: for a KEPT check, this key's newest PASS
    attestation of this very snapshot (its hash), at most `period_s` old,
    that covers what the plan runs — for `roots` every part held here, for a
    sampled check exactly the held parts its seed draws from this snapshot
    under the plan's fraction — as an Outcome naming it; else None. A newer
    verdict of the check that is not a pass (a later run found a part
    changed) keeps nothing: the plan runs. A pass that covers less (a landed
    copy's parts) neither keeps nor blocks; at one second, a non-pass is
    read first."""
    t = time.time() if now is None else now
    bodies = [b for b in own_bodies(root, name, codex, key_text, KEPT)
              if b.get("snapshot_hash") == snapshot.hash]
    bodies.sort(key=lambda b: (str(b.get("time") or ""), b.get("result") != chk.PASS), reverse=True)
    tree = Path(root) / name / "shard"
    held_cache: list[set[str]] = []

    def held() -> set[str]:
        if not held_cache:
            held_cache.append({_name(s) for s in snapshot.shards if (tree / s.path).is_file()})
        return held_cache[0]

    def covers(c: str, body) -> bool:
        names = _names(body.get("shards"))
        if not names:
            return False
        if c == "roots":
            return body.get("seed") is None and held() <= names
        try:
            sigma = bytes.fromhex(str(body.get("seed") or ""))
        except ValueError:
            return False
        if len(sigma) != 32:
            return False
        drawn = {_name(s) for s in chk.sampled_shards(codex, snapshot, c, seed=sigma)} & held()
        return bool(drawn) and drawn == names

    def keep(c: str) -> chk.Outcome | None:
        if c not in KEPT:
            return None
        for body in bodies:
            if body.get("check") != c:
                continue
            when = _epoch(body.get("time"))
            if when is None or when > t + AHEAD_S or t - when > period_s:
                continue
            if body.get("result") != chk.PASS:
                return None
            if not covers(c, body):
                continue
            aid = env.body_id(body)
            seed = body.get("seed")
            return chk.Outcome(
                c, chk.PASS, dict(body.get("detail") or {}),
                bytes.fromhex(seed) if seed else None, tuple(body.get("shards") or ()),
                why=f"kept: this peer's attestation {aid[:19]}… of this snapshot ({body.get('time')}, "
                    f"image {str(body.get('platform_image'))[:19]}…) covers the plan's parts — not run "
                    f"again within the cadence (03 §3.4, amended 2026-12-18)",
                kept=aid)
        return None
    return keep
