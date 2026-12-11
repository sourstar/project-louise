"""RAGE'S ORIGIN-ONLY GATE: content a collection may fetch from its origin and
hold, but never hand to a peer (operator, 2026-12-11: "Extend the specs to
include contents that can be downloaded from the source but not re-shared";
04 §4.4, 09 §9.3 `license.origin_only`, docs/notes/origin-only-content.md).

Enforced HERE, not in a collection's code (operator, 2026-12-11, on the guard
"every path handing content to a peer asks the gate": "This must be enforced
by RAGE, it cannot be a check in the collection's code"). What more than one
collection does with its origin is RAGE's (docs/notes/rage.md §1, the
ingestion rule), and so is what none of them may hand on. A plugin only
DECLARES what is origin-only (`origin_only = ("figures",)`, written into its
Codex by the template); every decision about it is taken by this module:

  * `refusal(collection, member)` — why a SHARD member never leaves this
    node. The seeder's served tree (`seeder.serves`), the digest and the
    pull answer (`seeder.refusal`, asked by app/share/gossip.py and
    app/share/messages.py) ask it, before any narrowing;
  * `derived_privacy(source_codex)` — the privacy a derived work of such a
    source takes ("never-share"; `step_create.codex_dict` asks it);
  * `figures_line(shard_dir, codex, shards)` — the snapshot's line: an
    origin-only collection's snapshot lists no figures part, and a record
    naming figures or a container beside a shard is refused at build, never
    published quietly (`snapshot._figures_shards` asks it first).

The gate's guard test (test_origin_only_gate.py, with RAGE's tests) holds the
code to this: every peer path reaches `refusal`, the snapshot reaches `figures_line`, and no module outside
app/rage/ decides on the mark itself.
"""
from __future__ import annotations

from pathlib import Path


def marked(codex) -> tuple[str, ...]:
    """What `codex` marks origin-only (09 §9.3): `()` when nothing. The Codex
    states the mark; reading it for a decision is this module's."""
    from app.hold import codex as codex_mod
    return codex_mod.origin_only(codex)


def from_origin(codex, kind: str = "figures") -> bool:
    """Whether `codex`'s `kind` is origin-only: each node holds its own,
    fetched from the origin, under RAGE's store (app/rage/origin_figures.py).
    What display, the bytes route and the figures check ask before they look."""
    return kind in marked(codex)


#: privacy, loosest first (09 §9.3 `privacy`)
_PRIVACY = ("public", "restricted", "never-share")


def derived_privacy(source_codex, asked: str | None = None) -> str | None:
    """The privacy a DERIVED WORK of `source_codex` must take (a step-sister
    reading its pictures; docs/notes/origin-only-content.md §6, Architecture's
    D1, 2026-12-11): "never-share" where the source marks content
    origin-only — what is made from pictures that never travel does not
    travel either: no SHARD, no digest, no announcement, no serving — and
    None where the source leaves it free. `asked`, a looser privacy, is
    refused in plain words (a CodexError), never quietly tightened."""
    if not marked(source_codex):
        return None
    if asked is not None and asked in _PRIVACY and _PRIVACY.index(asked) < _PRIVACY.index("never-share"):
        from app.hold.codex import CodexError
        raise CodexError(f"privacy {asked!r} refused: its source's pictures are fetched from the origin by "
                         f"each node and never shared, so what is made from them is never shared either "
                         f"(privacy \"never-share\", 04 §4.4)")
    return "never-share"


def refusal(collection, member_name: str) -> str | None:
    """Why `member_name` of `collection` never leaves this node, or None.
    Read from the Codex, so the same on every node; each node fetches such
    content from the origin itself and no peer path hands it on."""
    from app.share import holdings
    oo = marked(getattr(collection, "codex", None))
    if oo and holdings.kind_of(member_name) in oo:
        return (f"{member_name} is origin-only content: each node fetches it from the origin, "
                f"none hands it on (04 §4.4)")
    return None


def figures_line(shard_dir, codex, shards, names_no_figures) -> tuple | None:
    """The snapshot's figures parts for an origin-only collection: `()` once
    every shard is checked, None when its figures are not origin-only (the
    caller lists its containers as for any collection). `names_no_figures`
    is the snapshot's own reading of a shard's records."""
    from app.hold import shard as shard_mod
    from app.hold.codex import CodexError
    if "figures" not in marked(codex):
        return None
    for s in shards:
        if not names_no_figures(Path(shard_dir) / s.path):
            raise CodexError(f"{s.slice}/{s.n:05d}: a record names figures, and this collection's "
                             f"figures are origin-only (04 §4.4): `figures: []` on every line "
                             f"(09 §9.5). Rebuild the records")
        if (Path(shard_dir) / shard_mod.figures_path(s.slice, s.n)).is_file():
            raise CodexError(f"{s.slice}/{s.n:05d}: {shard_mod.figures_path(s.slice, s.n)} exists, and "
                             f"this collection's figures are origin-only (04 §4.4): no part carries "
                             f"one. Rebuild the records (`figures: []` on every line, 09 §9.5)")
    return ()
