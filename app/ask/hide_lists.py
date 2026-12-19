"""THE USERS TAB'S HIDE LISTS AGAINST WHAT IS HELD: `louise user hides`
(2026-12-19).

The tab hides by collection id (07 §7.4). Until 2026-12-19 no verb that
changes an id re-pointed the lists (app/ask/users.py `follow` does now), so a
list can name an id nothing holds: it hides nothing, and the collection it
was written for is shown to that reader. On the node that day three readers
each hid seven such ids (München's read-only check).

`report` says, for every id of every reader's lists, what it is today:
  held        a collection held now has it — the hide works;
  was         one held collection HAD it (its own folder proves it:
              app/hold/past_ids.py) and has another id now — the hide was
              lost at that change, and `repair` re-points it;
  ambiguous   more than one held collection had it — left, and named;
  gone        nothing held ever had it here: a forgotten collection's. Whether
              what replaced it under another name should be hidden is the
              operator's to say, in the users tab — never guessed.
`repair` follows the `was` ids through the lists' one writer and nothing
else. Read-only without it."""
from __future__ import annotations

from pathlib import Path
from typing import Any


def report(root: Path) -> list[dict[str, Any]]:
    """One row for each id of each reader's two lists, in the file's order."""
    from app.ask import users
    from app.hold import collection as col
    from app.hold import past_ids
    named = {c.collection_id: n for n, c in col.list_named(Path(root))}
    known, ambiguous = past_ids.held(Path(root))
    users_, guest = users._load_all()
    out: list[dict[str, Any]] = []
    for reader, row in [(users.GUEST_ENTRY, guest), *((u.name, u) for u in users_)]:
        for key in users.HIDES:
            for cid in getattr(row, key):
                base = {"reader": reader, "list": key, "id": cid}
                if cid in named:
                    out.append({**base, "state": "held", "collection": named[cid]})
                elif cid in known:
                    name, now, how = known[cid]
                    out.append({**base, "state": "was", "collection": name, "now": now, "how": how})
                elif cid in ambiguous:
                    out.append({**base, "state": "ambiguous", "collections": ambiguous[cid]})
                else:
                    out.append({**base, "state": "gone"})
    return out


def repair(root: Path) -> tuple[list[str], list[dict[str, Any]]]:
    """`(the readers whose lists changed, the report BEFORE)`: every `was` id
    re-pointed to the id its collection has now (`users.follow`, at its
    place). Repeatable: a second run finds nothing to re-point."""
    from app.ask import users
    rows = report(root)
    ids = {r["id"]: r["now"] for r in rows if r["state"] == "was"}
    return users.follow(ids), rows
