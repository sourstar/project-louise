"""hold.change — A COLLECTION'S ID CHANGES IN PLACE: what is done with each
file that names it, answered once (docs/notes/architecture-layout.md §5.2,
stage 4).

Two verbs give a held collection another id without making a second
collection: a REFIT (app/hold/refit.py: the Codex's layers or weights
change, the old copy is kept aside) and THE PINNED RUN (app/hold/pin_run.py:
an unpublished Codex gains its run, nothing of the old one is kept). Each
had its own list of the files that name the id and what to do with each —
`refit.disposition` with `_set_aside_rel` and `_skipped`, `pin_run._known`
— and each list was somebody's reading of the code on the day it was
written: the pinned run refused every collection acknowledged by its own
record until 2026-12-18, and refused a collection once refit, for the
journal the refit left (`state/refit.json` names the id it gave); a refit
never saw the pinned run's journal at all — the sweep skips it by name — so
it would have run over a pin left half done.

THE ANSWER IS THE TABLE'S. app/collection_files.toml says, for every row
that names the id, what a change of id does with it (`id_change`):

    rewrite  written again for the new Codex by the verb itself
    rekey    the id it states re-pointed to the new one
    resign   signed again by this node's key
    keep     kept byte for byte, the old id in it
    retire   true of the old id alone: SET ASIDE by a verb that keeps the
             old copy, REMOVED by one that does not — the verb's manner
    refuse   the change is refused while such a file names the id
    past     names an id the collection had, by design: never swept
    unknown  nobody decided: refused, and counted

`word(rel)` is that answer for a path. `left(...)` is THE POST-CONDITION
every such verb ends on: no file of `shard/` or `state/` still names the
old id, but what names it by design. What a verb does that the table cannot
say — whether an acknowledgement's terms are still the Codex's, whose key
signed a settings file, which attestation is signed again — stays in the
verb, and may only REFUSE where the table says to act, never act otherwise.

Not a new mechanism: the sweep is the pinned run's (`pin_run._sweep`, which
the refit already ended on); this names what it may leave.

THE STANDARD ALTERNATIVE (CLAUDE.md, "do not reinvent the wheel"). A change
of identity over a tree of files with a journal is a schema migration:
Alembic's or Flyway's versioned steps, each with its own up and down. They
order changes of ONE store's schema; here the thing migrated is a folder of
ninety kinds of file under one id, and the step is the same for every kind
of change. Adopting one would pay if the changes themselves became many and
ordered; today there are two.
"""
from __future__ import annotations

from pathlib import Path

from app import collection_files as cf

REWRITE, REKEY, RESIGN, KEEP, RETIRE, REFUSE, PAST, UNKNOWN = cf.ID_CHANGES


def word(rel: str) -> tuple[str | None, str]:
    """(what a change of id does with the file at `rel`, why) — `rel` from the
    collection's folder. (None, "") for a path no row claims, or whose row
    names no id: a file found naming the id there is one the table does not
    know, and the verb refuses it as it refuses `unknown`."""
    row = cf.row_for(rel)
    if row is None or row.id_change is None:
        return None, ""
    return row.id_change, row.id_change_why or row.what


def by_design(rel: str) -> bool:
    """Does the file name an id the collection HAD, by design (`past`)? A
    sweep for the old id passes over it."""
    return word(rel)[0] == PAST


def left(root: Path, name: str, old_id: str, *, kept: tuple[str, ...] | set[str] = ()) -> list[str]:
    """THE POST-CONDITION of a change of id: the files of `name`'s `shard/`
    and `state/` that still name `old_id`, less what names it by design
    (`past`) and less `kept` — the `keep` rows the verb established it may
    keep (an acknowledgement of the terms the new Codex pins too). Empty
    after a change that is whole."""
    from . import pin_run
    kept = set(kept)
    out = []
    for rel in pin_run._sweep(Path(root), name, old_id):
        if by_design(rel) or (rel in kept and word(rel)[0] == KEEP):
            continue
        out.append(rel)
    return out


def under_way(root: Path, name: str, *, but: str | None = None) -> list[str]:
    """Every change of `name` begun and not finished, in words, by its own
    journal — read only. A verb that changes what a collection is asks
    before its first write and refuses on any: two changes at once are each
    other's unknown state, and their journals are `past` rows a sweep passes
    over, so nothing else would say so.

      a refit, a weights refit, its target's   `refit.boot_refusal`
      the pinned run                           `pin_run.under_way`
      a rename                                 its plan, `state/rename.json`

    `but`: the verb asking — "refit" (either kind), "pin-run", "rename" —
    whose own journal is its to resume. An update under way is each verb's
    own rule (`state/update.json`: retired where it had done nothing,
    refused otherwise)."""
    from . import pin_run, refit, rename
    root = Path(root)
    marker = cf.at(root / name, f"state/{rename.MARKER}")
    out: list[str] = []
    if but != "refit":
        why = refit.boot_refusal(marker.parent)
        if why:
            out.append(why)
    if but != "pin-run":
        try:
            pin = pin_run.under_way(root, name)
        except Exception:   # noqa: BLE001 — a name that does not resolve has no pin under way
            pin = None
        if pin is not None:
            out.append(f"a pinned run is under way (state/{pin_run.MARKER}: step {pin.get('step')!r}, to "
                       f"{str(pin.get('to'))[:23]}…): run `louise dev pin-run {name} --yes` again to finish it")
    if but != "rename" and marker.is_file():
        out.append(f"a rename is under way (state/{rename.MARKER}): run `louise hold collection rename` again "
                   f"to finish it")
    return out
