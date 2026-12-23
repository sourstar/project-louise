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

THE SPACE IS AN IDENTITY TOO. A change of the layers or of the weights gives
another SPACE, and a file may name the space and no id: a gate statement,
the measured tolerance, the seeder's served copy of the calibration set
name their space and their run (app/hold/runs.py states no collection). A
sweep for the old id never sees them — gutenberg, refit on 2026-11-27, kept
its old space's statements in place until München read them on 2026-12-19,
while the dry run said "set aside". So the same question is asked of the
space: `space_word(rel)` — the row's `space_change` where it says one, the
id's word otherwise (a change of space is a change of id) — and
`left_space(...)`, the post-condition a verb that changes the space ends on
beside `left`.

Not a new mechanism: the sweep is the pinned run's (`pin_run._sweep`, which
the refit already ended on) read as the weights refit read it — every file
ONCE, by threads, for every identity asked (`naming`); this names what it
may leave.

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
(app/hold/text_index.py `marks_without_index`), and by every TEST that leaves a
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

from contextlib import contextmanager
from pathlib import Path
from typing import Iterable

from app.store import collection_files as cf

REWRITE, REKEY, RESIGN, KEEP, RETIRE, REFUSE, PAST, UNKNOWN = cf.ID_CHANGES
#: the sweep's readers, and the piece each reads at a time (a snapshot can be
#: a gigabyte; a match across two pieces is found by the tail kept)
READERS = 8
PIECE = 8 << 20


def _unreadable():
    from .codex import CodexError

    class Unreadable(CodexError):
        """A file of the sweep could not be read: (its path, why). A verb
        that has its own words for it catches this; otherwise it is a
        refusal in words, as every `CodexError` — nothing is concluded on a
        doubt."""

        def __init__(self, path: Path, why: str):
            super().__init__(f"{path} could not be read ({why}), so whether it names an old identity is "
                             f"not known")
            self.path, self.why = path, why
    return Unreadable


Unreadable = _unreadable()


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


def space_word(rel: str) -> tuple[str | None, str]:
    """(what a change of the SPACE does with the file at `rel`, why): the
    row's `space_change` where it says one, else — on a row that names the
    space — the id's word: the space is inside the Codex, so a change of
    space is a change of id and what is true of the old id alone is true of
    the old space alone. (None, "") for a path no row claims, or whose row
    names no space."""
    row = cf.row_for(rel)
    if row is None or "space" not in row.names:
        return None, ""
    if row.space_change is not None:
        return row.space_change, row.space_change_why or row.what
    return row.id_change, row.id_change_why or row.what


def naming(root: Path, name: str, olds: Iterable[str], *, subs: tuple[str, ...] = ("shard", "state"),
           with_skipped: bool = False):
    """THE SWEEP: {identity: the files of `name`'s `shard/` and `state/` (or
    `subs`) naming it, paths from its folder}, for every identity of `olds`
    — an id or a space — each file read ONCE, by threads, for all of them
    (CLAUDE.md, "multi-threading is a must": a refit read the collection
    three times in one thread, and once more per identity). What no writer
    puts an identity in as text is not read (`pin_run._not_swept`: record
    parts, binary members, databases), nor the pinned run's own journal.
    With `with_skipped`, also {kind: how many} of the files not read. A file
    that cannot be read raises `Unreadable`: whether it names an identity is
    not known, and "could not tell" is never "nothing names it"."""
    from concurrent.futures import ThreadPoolExecutor

    from . import pin_run
    olds = list(dict.fromkeys(olds))
    hexes = {o: o.split(":", 1)[-1].encode() for o in olds}
    keep = max((len(h) for h in hexes.values()), default=1) - 1
    base = Path(root) / name
    paths: list[Path] = []
    skipped: dict[str, int] = {}
    for sub in subs:
        d = base / sub
        if not d.is_dir():
            continue
        for p in d.rglob("*"):
            if p.is_dir() or p.name == pin_run.MARKER:
                continue
            kind = pin_run._not_swept(str(p.relative_to(base)))
            if kind is not None:
                skipped[kind] = skipped.get(kind, 0) + 1
                continue
            paths.append(p)

    def names(p: Path) -> set[str]:
        found: set[str] = set()
        tail = b""
        try:
            with open(p, "rb") as f:
                for piece in iter(lambda: f.read(PIECE), b""):
                    window = tail + piece
                    found |= {o for o, h in hexes.items() if h in window}
                    if len(found) == len(hexes):
                        break
                    tail = window[-keep:] if keep else b""    # of the window: a piece may be shorter
        except OSError as e:
            raise Unreadable(p, f"{type(e).__name__}: {e}") from None
        return found
    out: dict[str, list[str]] = {o: [] for o in olds}
    if hexes and paths:
        with ThreadPoolExecutor(max_workers=READERS, thread_name_prefix="change-sweep") as ex:
            for p, found in zip(paths, ex.map(names, paths)):
                for o in found:
                    out[o].append(str(p.relative_to(base)))
    out = {o: sorted(v) for o, v in out.items()}
    return (out, dict(sorted(skipped.items()))) if with_skipped else out


def _may_stay(rel: str, of_word, kept: set[str]) -> bool:
    return by_design(rel) or (rel in kept and of_word(rel)[0] == KEEP)


def left(root: Path, name: str, old_id: str, *, kept: tuple[str, ...] | set[str] = ()) -> list[str]:
    """THE POST-CONDITION of a change of id: the files of `name`'s `shard/`
    and `state/` that still name `old_id`, less what names it by design
    (`past`) and less `kept` — the `keep` rows the verb established it may
    keep (an acknowledgement of the terms the new Codex pins too). Empty
    after a change that is whole."""
    kept = set(kept)
    return [rel for rel in naming(Path(root), name, [old_id])[old_id] if not _may_stay(rel, word, kept)]


def left_space(root: Path, name: str, old_space: str, *, kept: tuple[str, ...] | set[str] = ()) -> list[str]:
    """THE POST-CONDITION of a change of SPACE, beside `left`: the files of
    `name`'s `shard/` and `state/` that still name `old_space`, less what
    names it by design (`past`), less what a change of space keeps by the
    table (`space_word` says `keep`: the signed calibration statement, which
    names the space it was first made for) and less `kept` rows the verb
    established. Empty after a change that is whole."""
    kept = set(kept)
    return [rel for rel in naming(Path(root), name, [old_space])[old_space]
            if not (_may_stay(rel, space_word, kept) or space_word(rel)[0] == KEEP)]


def whole(root: Path, name: str, *, old_id: str, old_space: str | None = None,
          kept: tuple[str, ...] | set[str] = ()) -> dict[str, list[str]]:
    """`left` and `left_space` in ONE read of the collection: {the old id:
    what still names it, the old space: what still names it}, each as its own
    post-condition says. A verb that changed both ends here."""
    kept = set(kept)
    olds = [old_id] + ([old_space] if old_space and old_space != old_id else [])
    hits = naming(Path(root), name, olds)
    out = {old_id: [rel for rel in hits[old_id] if not _may_stay(rel, word, kept)]}
    if len(olds) == 2:
        out[old_space] = [rel for rel in hits[old_space]
                          if not (_may_stay(rel, space_word, kept) or space_word(rel)[0] == KEEP)]
    return out


def outside_left(root: Path, ids, *, word: str = "id_change") -> list[str]:
    """THE POST-CONDITION OUTSIDE THE FOLDER of a change of id, in words: what
    still names an old id of `ids` ({old: new}) from outside the collections'
    folders — a collection file's `codex` line, the users tab's hide lists,
    platform.toml's quarantine list: every row of app/collection_refs.toml
    that names by id and says `follow` or `drop` (`collection_refs.left`).
    [] after a change that is whole. A row that does not read is never
    "nothing names it": it is said. `word` "successor": the same question
    after a re-creation's swap, of the predecessor's id, over the rows that
    say `carry`."""
    from app.store import collection_refs as refs
    try:
        left = refs.left(ids, root=root, verb=word)
    except refs.Unreadable as e:
        return [f"{e}: whether it still names the old id is not known"]
    return [f"{refs.row(name).file} ({name}): {', '.join(got[:5])}"
            + (" — `louise user hides --repair` re-points them" if name == refs.HIDE_LISTS else "")
            for name, got in left.items()]


def outside_named(root: Path, name: str, word: str) -> list[str]:
    """THE POST-CONDITION OUTSIDE THE FOLDER of a rename (`word` "rename":
    `name` is the OLD name) and of a forget ("forget"), in words: what still
    names the collection by `name`, or by its folder's path, among the rows
    of app/collection_refs.toml whose word for that verb is `move`, or `drop`,
    `aside`, `hand` (`collection_refs.left_named`) — its collection file, its
    pause and freeze, the publisher's record, a fetch trial's outcome, the
    run that made it. [] after a verb that is whole (the publisher's record
    outlived both until 2026-12-19)."""
    from app.store import collection_refs as refs
    try:
        left = refs.left_named(name, word, root=root, path=str(Path(root) / name))
    except refs.Unreadable as e:
        return [f"{e}: whether it still names {name} is not known"]
    return [f"{row} ({', '.join(got[:3])})" for row, got in left.items()]


def under_way(root: Path, name: str, *, but: str | Iterable[str] | None = None) -> list[str]:
    """Every change of `name` begun and not finished, in words, by its own
    journal — read only. A verb that changes what a collection is asks
    before its first write and refuses on any: two changes at once are each
    other's unknown state, and their journals are `past` rows a sweep passes
    over, so nothing else would say so.

      a refit, a weights refit, its target's   `refit.changes_under_way`
      the pinned run                           `pin_run.under_way`
      a rename                                 its plan, `state/rename.json`

    `but`: the verb asking — "refit" (of the layers), "refit-weights",
    "pin-run", "rename" — whose own journal is its to resume. Its own and no
    other: the two refits keep two journals (a refit of the layers ran over
    a weights refit left half done until this was asked), and the marker a
    refit leaves in the collections that ANNOTATE the one it changes is that
    other collection's refit — nobody's to resume from here, but that
    refit's own, which asks of them with `but=("target",)`. An update under
    way is each verb's own rule (`state/update.json`: retired where it had
    done nothing, refused otherwise)."""
    from . import pin_run, refit, rename
    root = Path(root)
    skip = {but} if isinstance(but, str) else set(but or ())
    marker = cf.at(root / name, f"state/{rename.MARKER}")
    out: list[str] = [why for kind, why in refit.changes_under_way(marker.parent).items() if kind not in skip]
    if "pin-run" not in skip:
        try:
            pin = pin_run.under_way(root, name)
        except Exception:   # noqa: BLE001 — a name that does not resolve has no pin under way
            pin = None
        if pin is not None:
            out.append(f"a pinned run is under way (state/{pin_run.MARKER}: step {pin.get('step')!r}, to "
                       f"{str(pin.get('to'))[:23]}…): run `louise dev pin-run {name} --yes` again to finish it")
    if "rename" not in skip and marker.is_file():
        out.append(f"a rename is under way (state/{rename.MARKER}): run `louise hold collection rename` again "
                   f"to finish it")
    return out


def stranded(root: Path, name: str) -> list[str]:
    """The changes under way that FORGETTING `name` whole would leave nobody
    able to finish, in words — read only. A forget is the way out of a change
    that involves this collection alone (its own refit with nothing to
    re-target, its own pinned run): what is half done goes with the folder.
    It is no way out of one whose journal names ANOTHER collection, or lies
    under another name:

      the marker of its target's refit   the rerun re-targets it BY NAME
                                         (measured 2026-12-19: rc 2, "No such
                                         file … shard/codex.json", for good)
      its own refit, re-targeting others each of them is refused at boot until
                                         a rerun nobody can make ends it
      a weights refit                    its journal lists the family by name
      a rename                           half of it is under the other name

    A forget BY KIND leaves the collection held: it asks `under_way`, whole."""
    from . import refit, rename
    root = Path(root)
    marker = cf.at(root / name, f"state/{rename.MARKER}")
    ways = refit.changes_under_way(marker.parent)
    out = [why for kind, why in ways.items() if kind in ("target", "refit-weights")]
    if "refit" in ways:
        try:
            others = sorted((refit.read_marker(root, name) or {}).get("others") or ())
        except Exception:   # noqa: BLE001 — a journal that does not read names nobody we can clear
            others = ["?"]
        if others:
            out.append(f"{ways['refit']} — it re-targets {', '.join(others)}, refused at every boot until it ends")
    if marker.is_file():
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


#: the languages a manifest's documents are in, one seek each
#: (`idx_documents_lang`, a loose scan: never the documents one by one)
_LANGS = ("WITH RECURSIVE l(lang) AS (SELECT min(lang) FROM documents UNION ALL "
          "SELECT (SELECT min(lang) FROM documents WHERE lang > l.lang) FROM l WHERE l.lang IS NOT NULL) "
          "SELECT lang FROM l WHERE lang IS NOT NULL")
_NO_LANG = "SELECT 1 FROM documents WHERE lang IS NULL LIMIT 1"
#: is a document of that language marked indexed, with text? Its first
#: documents only (`text_index.MARKED_PROBE`): bounded, so it can say less
#: than there is and never more
_MARKED_OF = ("SELECT 1 FROM (SELECT fts_done, chunks FROM documents WHERE lang IS ? LIMIT ?) "
              "WHERE fts_done=1 AND chunks>0 LIMIT 1")


def _marked_not_held(manifest: Path, held: set[str]) -> list[str]:
    """The language groups the manifest marks indexed that are not in `held`:
    a language is asked only where its group is missing, so a whole
    collection costs one seek per language and no read of its documents. A
    multilingual record claims no group for certain (`text_index._marked_groups`,
    which reads every document and is hand-over's)."""
    import sqlite3

    from app.store import fts
    from app.hold import text_index
    if not manifest.is_file():
        return []
    out: set[str] = set()
    try:
        con = sqlite3.connect(f"file:{manifest}?mode=ro", uri=True, timeout=30)
        try:
            langs: list = [r[0] for r in con.execute(_LANGS)]
            if con.execute(_NO_LANG).fetchone() is not None:
                langs.append(None)
            for lang in langs:
                group = fts.group_for(lang)
                if (lang or "") == fts.MULTILINGUAL or group in held or group in out:
                    continue
                if con.execute(_MARKED_OF, (lang, text_index.MARKED_PROBE)).fetchone() is not None:
                    out.add(group)
        finally:
            con.close()
    except sqlite3.Error:
        return []
    return sorted(out)


def broken(root: Path, name: str, *, every_group: bool = False) -> dict[str, str]:
    """What `name`'s marks say that is not where the collection reads it, and
    what it keeps or reads elsewhere that is not there — {kind: the words},
    read only. Empty for a collection that is whole.

      link:<path>   a link at a row's path that leads nowhere (the table's
                    `elsewhere` rows: `lance`, `origin`, `state/bundles`)
      text-index    a text index read at a sister's, withheld or gone
                    (`text_index.withheld_at`)
      text-marks    documents marked indexed, and no language group where
                    the collection reads them (`text_index.marks_without_index`)
      text-groups   with `every_group`: a language group the marks name that
                    is not among those held (`_marked_not_held`)
      vectors       documents marked embedded, and no row in its vector
                    table (`spaces.known_lance_rows`)
      chunk-text    chunk texts read at a sister's (B2, 09 §9.6): her
                    record names a writer whose vector table is not there,
                    or her table says it holds texts read elsewhere and no
                    record names whose (app/hold/chunk_text.py `lost`)

    Bounded: a directory listing, index seeks, the table's row count. A KIND
    is what a verb compares before and after (`held_to`): the words name the
    collection, the kind does not."""
    from types import SimpleNamespace

    from app.engines import spaces
    from app.hold import text_index
    root, out = Path(root), {}
    folder = root / name
    for rel, row in cf.walk(folder):
        p = folder / rel.rstrip("/")
        if row is not None and p.is_symlink() and not p.exists():
            out[f"link:{rel.rstrip('/')}"] = (
                f"{name}/{rel.rstrip('/')} is a link to {p.readlink()}, which is not there "
                f"({row.elsewhere_why or row.what})")
    manifest = cf.at(folder, "state/manifest.sqlite")
    index = cf.at(folder, "index")
    c = SimpleNamespace(name=name, fts_dir=index, manifest_path=manifest)
    text_index.invalidate()
    why = text_index.withheld_at(root, name)
    pl = text_index.placement(root, name) if why is None else None
    if pl is not None and not (root / pl["dir"]).is_dir():
        why = f"{pl['dir']}, the index it reads, is gone"
    if why:
        out["text-index"] = f"{name}'s text index: {why}"
    else:
        nothing = text_index.marks_without_index(c)
        if nothing:
            out["text-marks"] = nothing
        elif every_group:
            held = {g.name for g in text_index.group_dirs(text_index.base(index))}
            missing = _marked_not_held(manifest, held)
            if missing:
                out["text-groups"] = (f"{name}'s manifest marks documents of {', '.join(missing)} indexed and "
                                      f"the index it reads holds no such language group")
    if _one(manifest, _ANY_EMBEDDED):
        lance = cf.at(folder, "lance")
        try:
            rows = spaces.known_lance_rows(lance)
        except Exception:   # noqa: BLE001 — a table that cannot be counted is not proven empty
            rows = None
        if rows == 0:
            out["vectors"] = (f"{name}'s manifest marks documents embedded and its vector table holds no row "
                              f"({lance}{' → ' + str(lance.readlink()) if lance.is_symlink() else ''})")
    from app.hold import chunk_text
    lost = chunk_text.lost(root, name)
    if lost:
        out["chunk-text"] = lost
    return out


def claims(root: Path, name: str, *, every_group: bool = False) -> list[str]:
    """`broken`, its words only."""
    return list(broken(root, name, every_group=every_group).values())


def known(root: Path, *names: str) -> frozenset[str]:
    """The kinds already broken before a verb starts, over the collections it
    starts from: what the verb found, never what it did."""
    out: set[str] = set()
    for name in names:
        if name and (Path(root) / name).exists():
            out |= set(broken(Path(root), name, every_group=True))
    return frozenset(out)


def held_to(root: Path, names, *, verb: str, known: frozenset[str] | set[str] = frozenset()) -> None:
    """THE END OF A VERB that remakes, swaps, renames or re-creates a
    collection: every collection it made or touched, and every one that
    reads it, holds what its marks say (`broken`) — or the verb ends in
    words, never silently on a collection that reads as whole and answers
    nothing (gutenberg-nemo, 2026-12-17: remade through `.next`, its
    placement at her sister's index not carried; two days of an empty text
    leg under 79,866 marks; operator, 2026-12-19: "ensure that the new
    design covers it").

    `known` is what was already broken where the verb started (`known()`,
    asked BEFORE its first write): a verb answers for what it lost, not for
    what it met. Nothing is undone: the verb's journal says where it is, and
    the words say what is missing and of which collection."""
    from .codex import CodexError
    said: list[str] = []
    for name in dict.fromkeys(n for n in names if n):
        if (Path(root) / name).exists():
            said += [words for kind, words in broken(Path(root), name, every_group=True).items()
                     if kind not in known]
    if said:
        raise CodexError(f"{verb}: done, and what a collection's marks say is not where it reads it — "
                         + "; ".join(said))


def pointed_from(root: Path, name: str) -> list[str]:
    """The other collections under `root` that keep or read something INSIDE
    `name`'s folder: a link of theirs, or a small file, names a place under
    it (`collection_files.pointing`: the table's `elsewhere` rows) — a
    sister reading its text index, a re-creation reading its origin through
    a link. Found from what is on disk, whichever file says it: a verb that
    moves or removes `name` asks this, never a list of the files it knows."""
    import os
    root = Path(root)
    here = os.path.realpath(root / name)
    out: list[str] = []
    try:
        folders = sorted(d for d in root.iterdir() if d.is_dir() and d.name != name and not d.name.startswith("."))
    except OSError:
        return out
    for d in folders:
        for _rel, place in cf.pointing(d, root):
            there = os.path.realpath(place if place.startswith("/") else root / place)
            if there == here or there.startswith(here + os.sep):
                out.append(d.name)
                break
    return out


@contextmanager
def holding(root: Path, verb: str, *, start: Iterable[str], end: Iterable[str],
            gone: Iterable[str] = (), word: str | None = None):
    """A verb's body between its two questions: what was broken where it
    STARTS (`start`: the names it reads from; and every collection that
    points into one of them, each for itself), asked before its first
    write; and `held_to` on what it ENDS with (`end`, and those same
    others) once the body returns. A body that raises keeps its own error:
    nothing is asked of a verb that did not finish."""
    root = Path(root)
    start, end = list(start), list(end)
    met = known(root, *start, *end)
    others = {o: known(root, o) for n in start for o in pointed_from(root, n) if o not in end}
    yield
    held_to(root, end, verb=verb, known=met)
    for other, was in others.items():
        held_to(root, [other], verb=verb, known=was)
    # `gone`: the names the verb moved the collection away from (`word`:
    # "rename", "forget") — nothing outside a folder still names one
    said = [f"{n}: {words}" for n in gone for words in outside_named(root, n, word)] if word else []
    if said:
        from .codex import CodexError
        raise CodexError(f"{verb}: done, and outside the collection's folder something still names what it "
                         f"was called — {'; '.join(said)}. Nothing is undone: end each by its own command")
