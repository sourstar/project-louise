"""The licence acknowledgement (09 §9.13; 04 §4.4; CLAUDE.md invariant 9).

`hold collection ack` and the Library's button record it through this one
module: the terms texts read from the copy, each checked against the pin the
Codex holds for it, and `state/ack.json` written. WHETHER one is owed, and
whether the one held is valid, is `app/engines/licensing.py`'s alone.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

from ..store import collection_files as cf
from . import codex as cx, shard as shard_mod
from .codex import Codex, CodexError


def texts(root: Path, name: str, codex: Codex) -> list[tuple[str, bytes]]:
    """Every terms text the Codex pins, `(member, bytes)` in order
    (`shard.terms_members`): one, or a step-sister's two — her source's and
    her own, ODbL 1.0. [] where it pins none: nothing to acknowledge. Raises
    CodexError where one is missing here or is not the text pinned."""
    if not codex.license.terms_sha256:
        return []
    out: list[tuple[str, bytes]] = []
    for member, pin in shard_mod.terms_members(codex):
        if not pin:
            continue
        terms = cf.at(Path(root) / name, f"shard/{member}")
        if not terms.is_file():
            raise CodexError(
                f"{name}: the Codex pins terms {pin[:23]}… and this copy has no "
                f"shard/{member}. It is one of the members fetchable BEFORE an "
                f"acknowledgement (04 §4.4), so a copy without it cannot be "
                f"acknowledged — fetch it first")
        body = terms.read_bytes()
        got = "sha256:" + hashlib.sha256(body).hexdigest()
        if got != pin:
            raise CodexError(
                f"{name}: shard/{member} hashes to {got[:23]}… and the Codex "
                f"pins {pin[:23]}…. Terms are byte-exact and never converted — a "
                f"CRLF checkout silently invalidates every recorded ack (09 §9.13). "
                f"Nothing is recorded")
        out.append((member, body))
    return out


def record(root: Path, name: str, codex: Codex, *, read: str, now: str) -> Path:
    """Write `state/ack.json`: the acknowledgement of the text `read` — the
    `terms_sha256` of what the person was shown (over both texts, for a
    step-sister) — made at `now` (09 §9.1's time, the caller's). Refused
    (CodexError, nothing written) where the Codex pins none, where `read` is
    not what it pins, and where the copy's texts are not what it pins."""
    want = codex.license.terms_sha256
    if not want:
        raise CodexError(f"{name} is {codex.license.cls}-class and names no terms text; "
                         f"there is nothing to acknowledge (09 §9.13)")
    if read != want:
        raise CodexError(f"{name}: the terms read are not the ones its Codex pins ({want[:23]}…): "
                         f"read them again. Nothing is recorded")
    texts(root, name, codex)
    out = cf.at(Path(root) / name, "state/ack.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name("ack.json.tmp")
    tmp.write_bytes(cx.canonical_json({
        "kind": "louise-ack", "version": 1,
        "terms_sha256": want, "time": now,
        "collection_id": codex.collection_id,
    }))
    os.replace(tmp, out)
    return out
