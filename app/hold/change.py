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

A MARK IS A CLAIM ABOUT A PLACE (`claims`; the operator, 2026-12-19, after
gutenberg-nemo: "every path that remakes, swaps, renames or recreates a
collection must carry the sister's index placement, or re-form it from the
index identity. Losing it must fail a test"). The manifest says a document
is indexed and embedded; WHERE is said elsewhere — the vector table by its
folder or the link at it, the text index by `state/text-index.json`, which
may name a sister's. The marks travel in the manifest. A verb that carries
them without what they are about leaves a collection that reads as whole and
answers nothing: its index stage finds every document marked and does
nothing, its search walks the groups that exist and finds none. So the
post-condition is on the RESULT, whatever verb made it — the next verb
written is held to it without anyone remembering to list it:

    claims(root, name)   what its marks say that is not where it reads it,
                         and what it reads or keeps elsewhere that is gone

asked by every verb that changes what a collection is at its end (`held_to`),
by the worker's boot and every search for the text leg
(app/text_index.py `marks_without_index`), and by every TEST that leaves a
collection behind (tests/conftest.py). The table says which rows may lie or
point outside the folder (`elsewhere`), checked as `names` is.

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


# ---- a mark is a claim about a place ------------------------------------------------------

#: is a document marked embedded? `idx_documents_scope` on its four columns,
#: two seeks (a document is embedded with or without its text indexed)
_ANY_EMBEDDED = ("SELECT 1 FROM documents WHERE in_scope=1 AND rdf_done=1 AND fts_done IN (0, 1) "
                 "AND embed_done=1 LIMIT 1")


def _one(manifest: Path, sql: str, args: tuple = ()) -> bool | None:
    """Whether `sql` gives a row in the manifest, read-only; None where it
    cannot be read (its own refusal elsewhere, nothing said here)."""
    import sqlite3
    if not manifest.is_file():
        return None
    try:
        con = sqlite3.connect(f"file:{manifest}?mode=ro", uri=True, timeout=30)
        try:
            return con.execute(sql, args).fetchone() is not None
        finally:
            con.close()
    except sqlite3.Error:
        return None


def claims(root: Path, name: str, *, every_group: bool = False) -> list[str]:
    """What `name`'s marks say that is not where the collection reads it, and
    what it keeps or reads elsewhere that is not there — in words, read
    only. Empty for a collection that is whole.

      a link at a row's path that leads nowhere   (the table's `elsewhere`
                                                   rows: `lance`, `origin`,
                                                   `state/bundles`)
      a text index read at a sister's, withheld   `text_index.withheld_at`
        or gone
      documents marked indexed, and no language   `text_index.marks_without_index`
        group where the collection reads them
      documents marked embedded, and no row in    `spaces.known_lance_rows`
        its vector table

    Bounded: a directory listing, two index seeks, the table's row count.
    `every_group` adds the groups the marks NAME against the groups held
    (`text_index._marked_groups`: a scan of the documents — a pass's to ask,
    never a search's or a boot's)."""
    from types import SimpleNamespace

    from app import spaces, text_index
    root, out = Path(root), []
    folder = root / name
    for rel, row in cf.walk(folder):
        p = folder / rel.rstrip("/")
        if row is not None and p.is_symlink() and not p.exists():
            out.append(f"{name}/{rel.rstrip('/')} is a link to {p.readlink()}, which is not there "
                       f"({row.elsewhere_why or row.what})")
    manifest = cf.at(folder, "state/manifest.sqlite")
    index = cf.at(folder, "index")
    c = SimpleNamespace(name=name, fts_dir=index, manifest_path=manifest)
    why = text_index.withheld_at(root, name)
    pl = text_index.placement(root, name) if why is None else None
    if pl is not None and not (root / pl["dir"]).is_dir():
        why = f"{pl['dir']}, the index it reads, is gone"
    if why:
        out.append(f"{name}'s text index: {why}")
    else:
        nothing = text_index.marks_without_index(c)
        if nothing:
            out.append(nothing)
        elif every_group:
            held = {g.name for g in text_index.group_dirs(text_index.base(index))}
            missing = sorted(text_index._marked_groups(manifest) - held)
            if missing:
                out.append(f"{name}'s manifest marks documents of {', '.join(missing)} indexed and the index "
                           f"it reads holds no such language group")
    if _one(manifest, _ANY_EMBEDDED):
        lance = cf.at(folder, "lance")
        try:
            rows = spaces.known_lance_rows(lance)
        except Exception:   # noqa: BLE001 — a table that cannot be counted is not proven empty
            rows = None
        if rows == 0:
            out.append(f"{name}'s manifest marks documents embedded and its vector table holds no row "
                       f"({lance}{' → ' + str(lance.readlink()) if lance.is_symlink() else ''})")
    return out


def held_to(root: Path, names, *, verb: str, every_group: bool = True) -> None:
    """THE END OF A VERB that changes what a collection is: every collection
    it touched, and every one that reads it, holds what its marks say
    (`claims`), or the verb ends in words — never silently on a collection
    that reads as whole and answers nothing. Nothing is undone: the verb's
    own journal says where it is, and the words say what is missing."""
    from .codex import CodexError
    said: list[str] = []
    for name in dict.fromkeys(names):
        if (Path(root) / name).exists():
            said += claims(Path(root), name, every_group=every_group)
    if said:
        raise CodexError(f"{verb}: done, and what a collection's marks say is not where it reads it — "
                         + "; ".join(said))
