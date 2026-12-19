"""THE IDS A HELD COLLECTION HAD, read from what the verbs that changed them
left in its own folder (2026-12-19).

A collection's id changes under it while it stays the same collection to
whoever uses it: a layers refit and a weights refit set the old id's files
aside under `shard/.replaced/<old hex>` and `state/.replaced/<old hex>`
(refit.py `aside_name`), a pinned run leaves `state/pin-run.json` naming
both, and a re-creation records the collection it re-creates in
`state/recreated-from.json` (recreate.py). Whatever named the collection BY
ID from outside its folder before one of those — the users tab's hide lists
(07 §7.4), which no verb followed until 2026-12-19 — is tied back to it here:
the proof is the collection's own folder, never a guess from a name.

Read only. A listing of folder names and two small files a collection: no
file of the collection is swept.

STANDARD NOT ADOPTED, written down: a lineage in the Codex itself (09 §9.3's
`replaces`, a daughter's mother) is what a peer could read; these changes
are made in place on a collection nothing official was published from
(RULE 1), so the Codex names none and the folder is the only record."""
from __future__ import annotations

import json
import re
from pathlib import Path

_HEX = re.compile(r"([0-9a-f]{64})(?:\.\d+)?")


def _json(p: Path) -> dict:
    try:
        got = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def of(root: Path, name: str) -> dict[str, str]:
    """{an id the collection held as `name` had: how that is known}, its own
    id of today left out by the caller (a refit back to an earlier Codex sets
    aside the id it returns to)."""
    from app.store import collection_files as cf
    from . import collection as col
    from . import pin_run, recreate, refit
    root = Path(root)
    out: dict[str, str] = {}
    for base, rel in ((col.shard_dir_of(root, name) / refit.ASIDE, f"shard/{refit.ASIDE}"),
                      (cf.at(root / name, f"state/{refit.ASIDE}"), f"state/{refit.ASIDE}")):
        try:
            folders = sorted(p.name for p in base.iterdir() if p.is_dir())
        except OSError:
            continue
        for folder in folders:
            m = _HEX.fullmatch(folder)
            if m:
                out.setdefault(f"sha256:{m.group(1)}", f"a refit set it aside ({name}/{rel}/{folder})")
    pin = _json(cf.at(root / name, f"state/{pin_run.MARKER}"))
    if pin.get("step") == "done" and isinstance(pin.get("from"), str) and pin["from"]:
        out.setdefault(pin["from"], f"a pinned run replaced it ({name}/state/{pin_run.MARKER})")
    was = recreate.predecessor_of(cf.at(root / name, f"state/{recreate.PREDECESSOR_FILE}").parent)
    if was:
        out.setdefault(was, f"{name} re-creates it ({name}/state/{recreate.PREDECESSOR_FILE})")
    return out


def held(root: Path) -> tuple[dict[str, tuple[str, str, str]], dict[str, list[str]]]:
    """`(known, ambiguous)` over every collection held under `root`:
    `known[past id] = (local name, its id now, how)` for an id exactly ONE
    held collection had and none holds now; `ambiguous[past id]` the names,
    where more than one had it — never resolved by a guess."""
    from . import collection as col
    root = Path(root)
    named = col.list_named(root)
    now = {c.collection_id for _n, c in named}
    seen: dict[str, list[tuple[str, str, str]]] = {}
    for name, codex in named:
        for cid, how in of(root, name).items():
            if cid not in now:
                seen.setdefault(cid, []).append((name, codex.collection_id, how))
    known = {cid: got[0] for cid, got in seen.items() if len(got) == 1}
    ambiguous = {cid: sorted(n for n, _c, _h in got) for cid, got in seen.items() if len(got) > 1}
    return known, ambiguous
