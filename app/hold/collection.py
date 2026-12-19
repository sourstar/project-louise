"""hold.collection — create a Codex and read it back. docs/07-commands.md §7.3.

    hold collection create   → a root Codex
    hold collection derive   → a sister (her sister's corpus; a new space, layers,
                               schedule or work)
    hold collection continue → a daughter (a new toolchain, the same space)
    hold collection replace  → a corrective sister (with its defect)
    hold collection show     → what a Codex says, and the ids derived from it

On disk a collection is a directory named by the 64 hexadecimal digits of
its `collection_id` (09 §9.3); `codex.json` inside is the canonical bytes
and nothing else. A file whose inner hash does not equal the id its
directory claims is refused.
"""
from __future__ import annotations

import json
import re
from dataclasses import replace as _replace
from pathlib import Path
from typing import Any, Iterable

from . import codex as cx
from .codex import (Codex, CodexError, Credit, Defect, Descriptive, Layer,
                    License, Origin, Parser, Replaces, Space, Update, Work,
                    encoder_field)


#: A local name: the collection's directory under
#: `<LOUISE_ROOT>/collections/` (07 §7.7's third form, §7.8's tree). It is
#: this peer's own word for the collection and is NOT derived from the id
#: — a name holds one collection for its life, and another collection is
#: another name.
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

CODEX_FILE = "codex.json"
SHARD_DIR = "shard"


def check_name(name: str) -> str:
    if not _NAME_RE.match(name or ""):
        raise CodexError(f"{name!r} is not a collection name: letters, digits, "
                         f"then any of . _ - (07 §7.8)")
    return name


def dir_of(root: Path, name: str) -> Path:
    """`<LOUISE_ROOT>/collections/<name>/` — the collection's whole
    directory: the SHARD, the state, the index and the vector table."""
    return root / check_name(name)


def shard_dir_of(root: Path, name: str) -> Path:
    """`<name>/shard/` — the copy, exactly the tree of 02 §2.6, which is
    what `share` serves and nothing else (07 §7.8). `codex.json` is the
    first line of that tree, so it lives HERE and not a level up: it is a
    member, and one of the three fetchable before an acknowledgement."""
    return dir_of(root, name) / SHARD_DIR


def default_name(root: Path, codex: Codex) -> str:
    """07 §7.8: the plugin's name, or the plugin's name and the first 12 hex
    characters of the id when that is taken."""
    if not (root / codex.plugin).exists():
        return codex.plugin
    return f"{codex.plugin}-{codex.collection_id.split(':', 1)[1][:12]}"


def write(root: Path, codex: Codex, predecessor: Codex | None = None, *,
          name: str | None = None) -> Path:
    cx.validate(codex, predecessor)
    # A CODEX WHOSE RECORDS NAME A KEYED UNIT NAMES THE RUN IT IS READ IN
    # (09 §9.5, §9.17; München, 2026-11-17: wikidata's parser-3 Codex named
    # none, and its snapshot could never be checked against the source).
    # Every create, derive, continue and replace writes through here
    from . import origin_run
    origin_run.refuse_without_run(codex, "create")
    root.mkdir(parents=True, exist_ok=True)
    # Idempotence is by IDENTITY, not by name: writing a Codex this root
    # already holds is nothing to do, whatever it is called here. Only a
    # genuinely new collection reaches the naming rule, so re-running
    # `create` with the same recipe never makes a second directory.
    for held_name, held in _held(root):
        if held.collection_id == codex.collection_id:
            if name and name != held_name:
                raise CodexError(
                    f"{codex.collection_id} is already held here as {held_name!r} (its directory "
                    f"under collections/ — if its file was retired, restore it, or `louise hold "
                    f"collection forget {held_name}` removes this node's copy so it can be taken "
                    f"again under any name); a collection has one local name (07 §7.8)")
            return shard_dir_of(root, held_name)
    name = check_name(name) if name else default_name(root, codex)
    d = shard_dir_of(root, name)
    p = d / CODEX_FILE
    if p.exists():
        # Idempotent, but only for the SAME collection: a name holds one
        # collection for its life (07 §7.8), so re-using it for another is
        # refused rather than silently rebinding what every local reference
        # already points at.
        held = cx.loads(p.read_bytes())
        if held.collection_id != codex.collection_id:
            raise CodexError(
                f"the name {name!r} already holds {held.collection_id}; a name "
                f"holds one collection for its life, and another collection is "
                f"another name (07 §7.8)")
        return d
    if not link_shared_roots(root, name):
        d.mkdir(parents=True, exist_ok=False)
    p.write_bytes(codex.canonical())
    return d


def link_shared_roots(root: Path, name: str) -> bool:
    """ONE MOUNT PER KIND, A FOLDER PER COLLECTION (operator, 2026-10-12).
    With `SHARDS_ROOT` set, `<name>/shard` is a symlink to
    `<SHARDS_ROOT>/<name>`, made here when the collection is first written;
    with `ORIGINS_ROOT` set, `<name>/origin` likewise points at
    `<ORIGINS_ROOT>/<name>` (left alone when it already exists: a custom
    origin, gutenberg's, is linked by hand). Every path a manifest stores
    stays `<root>/<name>/…`, so nothing is rescanned or relocated, and a new
    collection needs no new mount. Only for the node's own root
    (`<LOUISE_ROOT>/collections`): a `--root` elsewhere is untouched.
    Returns whether the SHARD directory was linked (and so exists)."""
    import os
    from app.store import config
    if Path(root).resolve() != (config.louise_root() / "collections").resolve():
        return False
    base = dir_of(root, name)
    linked = False
    shards = os.getenv("SHARDS_ROOT", "").strip()
    if shards:
        target = Path(shards) / name
        if target.exists() and any(target.iterdir()):
            raise CodexError(f"{target} already holds files: another collection's SHARD under "
                             f"this name? Nothing is linked over it")
        target.mkdir(parents=True, exist_ok=True)
        base.mkdir(parents=True, exist_ok=True)
        link = base / SHARD_DIR
        # ITS OWN LINK, LEFT BY A RUN THAT DIED AFTER IT (2026-12-08, München:
        # a rerun of a half-made create failed on FileExistsError): kept; a
        # link elsewhere, or a directory, is still refused by symlink_to
        if not (link.is_symlink() and os.readlink(link) == str(target)):
            link.symlink_to(target, target_is_directory=True)
        linked = True
    origins = os.getenv("ORIGINS_ROOT", "").strip()
    link = base / "origin"
    if origins and not link.exists() and not link.is_symlink():
        target = Path(origins) / name
        target.mkdir(parents=True, exist_ok=True)
        base.mkdir(parents=True, exist_ok=True)
        link.symlink_to(target, target_is_directory=True)
    # the bundles this peer makes and takes in (09 §9.7) are a second copy of
    # the vectors Lance holds — 5,206 B a chunk, ~55 GB for gutenberg — and
    # belong on the bulk storage with the SHARDs, not on the SSD that keeps
    # what queries read (operator, 2026-10-19): `<name>/state/bundles` ->
    # `<BUNDLES_ROOT>/<name>`; an existing collection's move there is
    # `adopt_bundles_root`
    bundles = os.getenv("BUNDLES_ROOT", "").strip()
    link = base / "state" / BUNDLES_DIR
    if bundles and not link.exists() and not link.is_symlink():
        target = Path(bundles) / name
        target.mkdir(parents=True, exist_ok=True)
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(target, target_is_directory=True)
    return linked


#: under a collection's state/: where its bundles rest (09 §9.7)
BUNDLES_DIR = "bundles"


def adopt_bundles_root(root: Path, name: str, *, log=None) -> dict:
    """`louise dev adopt-bundles <collection>`: an existing collection's
    `state/bundles` moved under `<BUNDLES_ROOT>/<name>` and replaced by the
    link `link_shared_roots` makes for a new one — copy (sizes and mtimes
    kept, so `state/share/bundle-roots.json` stays valid), verify every
    file by size and SHA-256, then the directory set aside as
    `state/bundles.moved-<time>` for the operator to delete once the node
    serves from the new place, and the link put in its place. Resumable:
    a file already there at its size and mtime is not copied again; a
    run interrupted before the link leaves the directory where it was."""
    import hashlib
    import os
    import shutil
    import time
    say = log or (lambda *_a: None)
    bundles = os.getenv("BUNDLES_ROOT", "").strip()
    if not bundles:
        raise CodexError("BUNDLES_ROOT is not set: nowhere to move the bundles to (07 §7.8)")
    base = dir_of(Path(root), name)
    if not base.is_dir():
        raise CodexError(f"{name!r} is not held under {root}")
    link = base / "state" / BUNDLES_DIR
    target = Path(bundles) / name
    if link.is_symlink():
        return {"collection": name, "status": "linked already", "target": os.readlink(link)}
    if not link.exists():
        target.mkdir(parents=True, exist_ok=True)
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(target, target_is_directory=True)
        return {"collection": name, "status": "linked", "target": str(target), "files": 0}
    files = [f for f in sorted(link.rglob("*"))
             if f.is_file() and not any(part.startswith(".export-") for part in f.parts)]
    copied = kept = 0
    moved_bytes = 0
    for f in files:
        rel = f.relative_to(link)
        dst = target / rel
        st = f.stat()
        try:
            there = dst.stat()
            if there.st_size == st.st_size and there.st_mtime_ns == st.st_mtime_ns:
                kept += 1
                continue
        except OSError:
            pass
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(f".{dst.name}.adopt")
        shutil.copy2(f, tmp)
        os.replace(tmp, dst)
        copied += 1
        moved_bytes += st.st_size
    for f in files:
        rel = f.relative_to(link)
        dst = target / rel
        if dst.stat().st_size != f.stat().st_size or _sha256(dst) != _sha256(f):
            raise CodexError(f"{dst} differs from {f} after the copy: nothing linked, nothing set aside")
    aside = link.with_name(f"{BUNDLES_DIR}.moved-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}")
    os.rename(link, aside)
    link.symlink_to(target, target_is_directory=True)
    say(f"[{name}] bundles: {len(files)} file(s) ({moved_bytes} bytes copied, {kept} already there) now under "
        f"{target}; the old directory kept at {aside} until the operator deletes it")
    return {"collection": name, "status": "moved", "target": str(target), "files": len(files),
            "copied": copied, "already_there": kept, "bytes_copied": moved_bytes, "kept_aside": str(aside)}


def _sha256(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _normalise(cid: str) -> str:
    return cid if cid.startswith("sha256:") else "sha256:" + cid


#: {name: reason} for every held directory whose Codex would not load,
#: filled by the last `_held` call. Module-level for the same reason
#: `collections._REFUSALS` is: the enumeration returns what it CAN serve,
#: and the caller that wants to report the rest asks afterwards.
_UNREADABLE: dict[str, str] = {}


def _held(root: Path) -> list[tuple[str, Codex]]:
    """Every Codex held here that can be READ.

    ONE UNREADABLE CODEX REFUSES ITSELF, NOT EVERY COMMAND — invariant
    1's doctrine ("the node keeps running its others"), which this
    function did not follow. It called `cx.loads` on every
    `<name>/shard/codex.json` under the root and let the exception out, so
    a single bad file took down `list`, `show`, `resolve` and `create`
    alike.

    Found 2026-09-13, and not hypothetically: the live node holds four
    Codexes — `gutenberg`, `pubmed`, and the retired
    `gutenberg.parser4-2026-09-12` and `gutenberg.retired-2026-09-12` —
    and NONE of them carries §9.3's `derivation`. Migrating the two the
    worker serves would have left every `hold` verb still raising on a
    retired directory that nothing reads and nobody would think to look
    at.

    What is skipped is not hidden: `unreadable()` returns it, and `list`
    prints it. The one caller that loses something real is `write`'s
    idempotence check, which cannot match an id it cannot read — and
    refusing every create because one retired directory is stale is the
    worse failure of the two, with the name collision below still caught.
    """
    out = []
    _UNREADABLE.clear()
    for d in sorted(root.iterdir()) if root.exists() else []:
        p = d / SHARD_DIR / CODEX_FILE
        if not p.is_file():
            continue
        try:
            out.append((d.name, cx.loads(p.read_bytes())))
        except Exception as e:          # noqa: BLE001 — its own refusal
            _UNREADABLE[d.name] = f"{type(e).__name__}: {e}"
    return out


def unreadable() -> dict[str, str]:
    """What the last `_held` could not load, {name: reason}."""
    return dict(_UNREADABLE)


def resolve(root: Path, ref: str, *, exact: bool = False) -> tuple[str, Codex]:
    """07 §7.7's four forms, in this order: a full collection id with or
    without its prefix; a unique prefix of at least 12 hex characters; a
    local name; a lineage id, which resolves to the leading daughter held
    here. Ambiguity is exit 2, naming the candidates.

    `exact`: the first three forms only — what every command that removes
    or overwrites resolves by (07 §7.7, amended 2026-12-16): `hold
    collection forget wikipedia`, run while a cut forget had left
    wikipedia's Codex unreadable, resolved "wikipedia" by the name a page
    shows and removed wikipedia.next (499 GB of vectors, restored from
    snapshots). A name that is neither is refused, naming the collection
    the looser forms would have chosen.

    Returns `(name, codex)` — the caller almost always needs both, since
    the name is where the SHARD and the state directory live.
    """
    held = _held(root)
    if not held:
        raise CodexError(f"no collections under {root}")
    return resolve_in(root, held, ref, exact=exact)


def resolve_in(root: Path, held: list, ref: str, *, exact: bool = False) -> tuple[str, Codex]:
    """`resolve` among `held` alone (`(name, codex)` pairs): what a reader
    route may see (`collections.resolve_seen`, 07 §7.8 `hidden`), refused in
    the same words as a name nothing holds."""
    by_id = [(n, c) for n, c in held if c.collection_id == _normalise(ref)]
    if by_id:
        return by_id[0]

    bare = ref[7:] if ref.startswith("sha256:") else ref
    if len(bare) >= 12 and all(ch in "0123456789abcdef" for ch in bare):
        hits = [(n, c) for n, c in held
                if c.collection_id.split(":", 1)[1].startswith(bare)]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            raise CodexError(f"{ref!r} is ambiguous: "
                             f"{', '.join(c.collection_id for _, c in hits)}")

    by_name = [(n, c) for n, c in held if n == ref]
    if by_name:
        return by_name[0]

    if exact:
        raise CodexError(_not_exact(root, held, ref))

    res = resolver(root)
    lineage = [(n, c) for n, c in held
               if cx.lineage_id(c, res) == _normalise(ref)]
    if len(lineage) == 1:
        return lineage[0]
    if len(lineage) > 1:
        # 04 §4.6's leading daughter: the longest `continues` chain held.
        def depth(c: Codex) -> int:
            return sum(1 for _ in cx.walk_lineage(c, res))
        best = max(lineage, key=lambda nc: depth(nc[1]))
        return best

    shown = _by_display_name(held, ref)
    if len(shown) == 1:
        return shown[0]
    if len(shown) > 1:
        raise CodexError(f"{ref!r} is the name of {len(shown)} collections here: "
                         f"{', '.join(n for n, _ in shown)}; give one of these local names")

    raise CodexError(f"no collection {ref!r} under {root}; it is not an id, a "
                     f"12-character prefix, a name held here, a lineage, or the name "
                     f"a page shows")


#: what `exact` refuses, and why — the words every writer's refusal carries
EXACT_FORMS = ("a full collection id, a unique prefix of at least 12 hex characters, or a local name "
               "held here — a command that removes or overwrites never resolves the name a page "
               "shows or a lineage (07 §7.7)")


def _not_exact(root: Path, held: list, ref: str) -> str:
    """The refusal of `exact`: what `ref` is not, and the collection the
    looser forms would have chosen, so the operator can give its local name
    on purpose. Never raises."""
    loose = None
    try:
        loose = resolve_in(root, held, ref)[0]
    except Exception:   # noqa: BLE001 — nothing names it: the plain refusal
        pass
    said = (f"; {ref!r} is how {loose!r} is shown or its lineage — give `{loose}` if that is the "
            f"collection meant" if loose else "")
    return f"no collection {ref!r} under {root} by {EXACT_FORMS}{said}"


def _by_display_name(held, ref: str) -> list:
    """The collections whose DISPLAY NAME is `ref` (app/store/display_names.py: the
    collection file's title, else the Codex's; operator, 2026-11-13: the
    pages' name is apart from the folders'), so `hold check Gutenberg` finds
    the collection the Library shows as Gutenberg. Never raises: a file that
    cannot be read gives no title."""
    import tomllib
    from app.engines import collections as collections_mod
    from app.store import display_names
    entries = []
    for n, c in held:
        path = collections_mod.config_toml_path(n)
        if not path.is_file():
            continue            # a retired copy: no page lists it, so no page names it
        title = None
        try:
            raw = tomllib.loads(path.read_text(encoding="utf-8"))
            title = raw.get("title") if isinstance(raw.get("title"), str) else None
        except Exception:  # noqa: BLE001 — an unreadable file gives no title
            pass
        entries.append(display_names.Entry(n, c.collection_id, title, c.descriptive.title))
    keys = set(display_names.resolve(ref, entries))
    return [(n, c) for n, c in held if n in keys]


def read(root: Path, ref: str, *, exact: bool = False) -> Codex:
    return resolve(root, ref, exact=exact)[1]


def name_of(root: Path, ref: str, *, exact: bool = False) -> str:
    return resolve(root, ref, exact=exact)[0]


def step_source(root: Path, codex: Codex) -> str:
    """The local name of a step-sister's SOURCE (02 §2.7, `step_of`): the
    collection holding `step_of.collection_id`, else the one holding its
    records BY A CARRY (`carry.records_twin_of`, 02 §2.4 A1f) — a source
    re-created (case F: a new engine, a new collection_id, the same records
    byte for byte) is still her source, as an annotations collection's
    claims follow their target's records twin. 2026-12-17: the Met
    re-created, met-described's card lost her figures row and her read stage
    its source, both resolving the old id alone. Her Codex is never
    rewritten for it (`step_of` is inside her collection_id). Raises
    CodexError when neither is held here."""
    from . import carry
    src_id = codex.step_of["collection_id"]
    try:
        return name_of(root, src_id)
    except CodexError:
        pass
    twins = sorted(n for n, _ in _held(root) if carry.records_twin_of(root / n / "state") == src_id)
    if twins:
        return twins[0]
    raise CodexError(f"her source {src_id} is held here under no name, and no collection holds its "
                     f"records by a carry")


def where_now(root: Path, name: str, collection_id: str) -> str | None:
    """The local name that holds `collection_id` NOW: `name` while it still
    does, the name it was renamed to, or None when it is held under none.
    A writer that runs for a long time resolves its collection BY IDENTITY
    when it writes, never by the name it started under (CLAUDE.md: key on
    physical identity, never a name). München, 2026-10-20: a 24-minute
    scheduled check started under `gutenberg-qi`, the re-pin renamed it to
    `gutenberg` meanwhile, and the check's end re-created
    `collections/gutenberg-qi/state/` by name — eight attestations, a run
    statement and its report in a folder no collection read."""
    try:
        if read(root, name).collection_id == collection_id:
            return name
    except Exception:   # noqa: BLE001 — renamed or removed: by identity below
        pass
    try:
        held, codex = resolve(root, collection_id)
    except Exception:   # noqa: BLE001 — held under no name
        return None
    return held if codex.collection_id == collection_id else None


def resolver(root: Path):
    def _resolve(cid: str) -> Codex | None:
        want = _normalise(cid)
        for _, c in _held(root):
            if c.collection_id == want:
                return c
        return None
    return _resolve


def list_all(root: Path) -> list[Codex]:
    return [c for _, c in _held(root)]


def list_named(root: Path) -> list[tuple[str, Codex]]:
    return _held(root)


def _merge_credits(kept: Iterable[Credit],
                   archives: Iterable[Credit]) -> tuple[Credit, ...]:
    """The corpus and community entries a relative keeps, plus whichever
    archive entries the space gives her, in 09 §9.3's order.

    Sorting here rather than trusting the caller is the point: `credits` is
    hashed into `collection_id`, so two peers deriving the same sister must
    produce the same list in the same order or they have made two
    collections out of one (02 §2.7).
    """
    return tuple(sorted(tuple(kept) + tuple(archives), key=cx.credit_order))


def archives_her_layers_read(her_sister: Codex, layers) -> tuple[Credit, ...]:
    """The archive entries a sister in a NEW space keeps from her sister:
    those her own layers' `archive:<id>` rules name (02 §2.7, amended
    2026-12-18, the operator's choice A for wikipedia-nemo).

    The rule reads the archive's coverage from the Codex's credits to decide
    which layer a document falls in (06 §6.3, `layers._codex_coverage`). A
    sister who keeps her sister's layers in a new space (`--encoder-from`,
    case J) and lost the entry cut her sister's archive-read articles by
    her last layer, while her records — her sister's, whose text stands on
    that archive (06 §6.4) — and her text index were her sister's: 7 of
    1,339 parts failed her chunks check. The entry is kept for the text and
    the coverage only. The archive's vectors are her sister's space's, not
    hers, and her file says so (`genesis_archive = ""`,
    `imported_archive`)."""
    named = {layer.rule[len("archive:"):] for layer in layers
             if str(layer.rule).startswith("archive:")}
    return tuple(c for c in cx.archive_credits(her_sister) if c.archive in named)


def _with_read(declared, read) -> tuple[Credit, ...]:
    """`--archives` plus the entries her layers read, each archive once (a
    declared one as the registry gives it now)."""
    have = {c.archive for c in declared}
    return tuple(declared) + tuple(c for c in read if c.archive not in have)


def imported_archive(sister: Codex, her_sister: Codex, *, declared=(),
                     space_from: Codex | None = None) -> str | None:
    """What a new sister's collection file says of `genesis_archive` (the
    archive this node imports vectors from into her), where the default
    would be wrong: None to say nothing — the default, the first archive
    her credits name (`collections.codex_defaults`) — `""` for none, or the
    declared archive's id.

    The default is right in her sister's space and with `--space-from`:
    their archives' vectors are admissible to her (03 §3.5). In a new space
    the entries `archives_her_layers_read` kept are not: those vectors were
    made by her sister's encoder, and an import would only meet the
    same-function proof's refusal after a shard's read. So she imports
    what she declared (`--archives`), or nothing."""
    if space_from is not None or sister.space_id == her_sister.space_id:
        return None
    credited = [c.archive for c in cx.archive_credits(sister)]
    if not credited:
        return None
    wanted = sorted({str(a) for a in declared} & set(credited))
    want = wanted[0] if wanted else ""
    return None if want == credited[0] else want


# ---- the four ways to make one -------------------------------------------

def create(root: Path, codex: Codex, *, name: str | None = None) -> Codex:
    """A root: no lineage fields, and `space.epoch` is "0"."""
    if codex.relation != "root":
        raise CodexError("create makes a root; use derive/continue/replace "
                         "for the others")
    write(root, codex, name=name)
    return codex


def create_from_recipe(root: Path, plugin: str, recipe: dict[str, Any], *,
                       platform_image: str, embed, credits: tuple = (),
                       name: str | None = None,
                       key: Any | None = None,
                       now: str | None = None,
                       embed_query=None,
                       space_version: int | None = None,
                       pairs: bytes | None = None,
                       calibration_from: Path | None = None,
                       slicing_member: bytes | None = None,
                       run: str | None = None,
                       embed_figures=None) -> Codex:
    """`hold collection create <plugin> --recipe FILE` (06 §6.6, 07 §7.3).

    `embed_figures`: the space's FIGURE run, required exactly when the
    recipe's space declares `figures` (Codex 16, 09 §9.3): it takes the
    figure set prepared by `figures.input` (`describer.Prepared`) and
    answers one vector each, `space.document.instruction` before each image
    where the space declares one; its answers are the figure reference
    (`calibration.build_figure_member`, 09 §9.12).

    `calibration_from`: a held collection's SHARD whose document-side
    reference vectors and envelope are reused (`_reused_calibration`, RULE
    1) — only the query side is embedded.

    `slicing_member`: the bytes of the map the recipe's slicing block names
    by sha256 (wikidata's family map, pack-format.md §2 amended
    2026-10-24), written as the SHARD member `slicing/<hex>.json`.

    `run`: for a plugin whose origin publishes dated dumps, the run the
    Codex names where the recipe's `origin.spec.files` name none (09 §9.17;
    template.pin_dated) — `create --run`.

    `pairs`: the bytes of a PAIR space's calibration set — 512 title-and-
    abstract pairs drawn from the collection's records by
    tools/build_pair_calibration_set.py, whose `H` the recipe names as
    `space.calibration.set` (09 §9.12, amended 2026-10-08). Required exactly
    when the recipe's layers feed the encoder pairs; the member carries it.

    Re-running with the same recipe prints the same id and exits 0: the hash
    is the identity, and writing it twice is nothing.

    THIS NEEDS AN ENCODER. 06 §6.6 step 2: "the calibration comes first and
    needs no record: the calibration set is a corpus-independent file
    shipped with the platform, `create` embeds it with the named encoder,
    writes the reference vectors' hash into `space.calibration` and their
    envelope into `space.envelope`, and stores the vectors as the SHARD
    member `calibration/<set>.safetensors`". So `embed` is required and has
    no offline default: those two hashes are what every peer's gate and
    every T0 admission are decided against, and a collection created with
    placeholders for them is one nobody else can ever join.

    It runs BEFORE the Codex is built, because the hashes are Codex fields —
    an encoder that cannot answer means no collection, not a collection
    with a hole in it.
    """
    from . import calibration as cal, shard as shard_mod, envelope as env, template

    space = recipe.get("space")
    if not isinstance(space, dict):
        raise CodexError("recipe: a space block is required (06 §6.6)")
    set_id = (space.get("calibration") or {}).get("set")
    if not set_id:
        raise CodexError(
            "recipe: space.calibration.set names the 512-text set the "
            "reference vectors are produced over (09 §9.12); without it "
            "there is nothing to embed")
    modality = recipe.get("modality") or template.source_for(plugin).modality.value
    # `verify` and not `load`: the recipe names a set by hash, and a
    # platform whose file for this modality is a different 512 texts would
    # produce a reference that measures something else entirely. A pair
    # space's set is the one given, bound by the same hash.
    texts, pairs = _calibration_items(modality, set_id,
                                      _form_of_recipe(plugin, recipe), pairs)

    # AN ASYMMETRIC SPACE HAS TWO FUNCTIONS, and the Codex pins a reference
    # for each (09 §9.12, `query_vectors`): a bi-encoder pair such as MedCPT's
    # embeds a query with another model, and a gate that compared only the
    # document side would leave every query vector on a peer unchecked.
    query = space.get("query") if isinstance(space.get("query"), dict) else {}
    query_vectors = query_hash = None
    # a version-2 space copied whole (`space_version`) pins no query reference:
    # its calibration is {set, vectors, quorum} (09 §9.12 before the engine
    # amendment), and a member no field names would be a stray SHARD file
    image_shaped = (space_version is not None and space_version < cx.ENGINE_VERSION
                    and "image" in (space.get("encoder") or {}))
    needs_query = bool(query.get("encoder")) and not image_shaped
    if needs_query and embed_query is None:
        raise CodexError(
            "recipe: this space names a query encoder (space.query.encoder), "
            "so its reference vectors are part of the Codex too "
            "(space.calibration.query_vectors, 09 §9.12). Name the query "
            "encoder's endpoint: `--query-encoder URL`")
    # THE SHAPE BEFORE THE CARD (München, 2026-10-20: the wikidata create was
    # refused twice AFTER embedding both calibration sets — a missing
    # --query-encoder, a `label` on the query encoder — 28 minutes of the
    # card for what a parse catches in a second). The Codex is built once
    # with placeholder hashes and read back through its own bytes, so every
    # refusal `from_recipe`, `validate` and `from_dict` would make is made
    # now; the placeholders never reach disk. RULE 1: the reference vectors
    # are the same bytes every time (invariant 12), so refusing before them
    # loses nothing and embedding before refusing gains nothing.
    figures = space.get("figures")
    if figures is not None and embed_figures is None:
        raise CodexError(
            "recipe: this space embeds figures (space.figures), so its figure "
            "reference vectors are part of the Codex too "
            "(space.figures.calibration.vectors, 09 §9.12). Name the figure run")
    _dry_build(plugin, recipe, platform_image=platform_image, credits=credits,
               space_version=space_version, needs_query=needs_query, run=run)
    # the figure set is checked before the card, as the text set is: a
    # platform whose set hashes otherwise would produce a reference of others
    figure_set = (cal.verify_images(figures["calibration"]["set"])
                  if figures is not None else None)

    reused = (_reused_calibration(Path(calibration_from), recipe, set_id)
              if calibration_from is not None else None)
    if reused is not None:
        vectors, envelope, vectors_hash, envelope_hash = reused
    else:
        vectors, envelope, vectors_hash, envelope_hash = cal.build_member(
            texts, embed, normalise=bool(space.get("normalise")),
            dim=int(space["dim"]))
    if needs_query:
        query_vectors, query_hash = cal.build_query_member(
            texts, embed_query, instruction=query.get("instruction") or None,
            normalise=bool(space.get("normalise")), dim=int(space["dim"]))

    figure_vectors = figures_hash = None
    if figures is not None:
        figure_vectors, figures_hash = cal.build_figure_member(
            figure_set, embed_figures, rule=template.figure_input(figures),
            normalise=bool(space.get("normalise")), dim=int(space["dim"]))

    codex = template.from_recipe(plugin, recipe, platform_image=platform_image,
                                 calibration=(vectors_hash, envelope_hash, query_hash,
                                              figures_hash),
                                 credits=credits, space_version=space_version, run=run)
    created = create(root, codex, name=name)
    d = shard_dir_of(root, name_of(root, created.collection_id))
    write_calibration(d, codex, vectors, envelope, key=key, now=now,
                      query_vectors=query_vectors, pairs=pairs,
                      figure_vectors=figure_vectors)
    write_terms(d, codex, plugin,
                terms_path=(recipe.get("license") or {}).get("terms_path"))
    write_slicing_map(d, codex, slicing_member)
    return created


def write_slicing_map(shard_dir_path: Path, codex: Codex, raw: bytes | None) -> None:
    """`slicing/<sha256 hex>.json`: the map the Codex's slicing block names
    (09 §9.4, amended 2026-10-24), byte for byte and checked against the
    sha256 the Codex pins; nothing for a slicing that names none. A Codex
    naming a map with no bytes to write is refused: its records could never
    be sliced, nor its slices checked."""
    import hashlib
    from app.pack import slicing
    want = slicing.family_map_of(codex.slicing)
    if want is None:
        return
    if raw is None or "sha256:" + hashlib.sha256(raw).hexdigest() != want:
        raise CodexError(f"the Codex's slicing names the family map {want[:23]}… and "
                         f"{'no map was given' if raw is None else 'the map given hashes otherwise'}: "
                         f"the member {slicing.map_member(want)} cannot be written")
    p = Path(shard_dir_path) / slicing.map_member(want)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_bytes(raw)
    tmp.replace(p)


def _document_side(space: dict[str, Any]) -> dict[str, Any]:
    """A space block without its query side and without what `create`
    computes: what a document's vector — and so the calibration's
    `vectors` and `envelope` — is a function of."""
    s = json.loads(json.dumps(space))
    for k in ("query", "envelope"):
        s.pop(k, None)
    for k in ("vectors", "query_vectors"):
        (s.get("calibration") or {}).pop(k, None)
    return s


def _reused_calibration(shard_dir: Path, recipe: dict[str, Any], set_id: str):
    """RULE 1 (2026-10-20; gutenberg's A1f twin, 02 §2.4): the document
    side's reference vectors and envelope of a held Codex, reused where the
    recipe's space is that Codex's in everything but its query side — the
    set, the document encoder's weights AND engine, the cut, every other
    field. Invariant 12 makes them the bytes `build_member` computes with
    that engine, so the Codex written is the one a by-the-book `create`
    running that engine writes; only the query side is embedded. Refused,
    naming the difference, otherwise: a reuse asked for never falls back to
    embedding unannounced, and never reuses another computation's vectors."""
    from . import calibration as cal, shard as shard_mod
    src = cx.loads((shard_dir / "codex.json").read_bytes())
    mine, theirs = _document_side(recipe["space"]), _document_side(src.to_dict()["space"])
    diff = sorted(k for k in set(mine) | set(theirs) if mine.get(k) != theirs.get(k))
    if diff or src.space.calibration.set != set_id:
        raise CodexError(
            f"--calibration-from {src.collection_id}: the document side differs in "
            f"{', '.join(diff) or 'calibration.set'} — its reference vectors are another "
            f"computation's, and nothing is reused (keep the document engine to reuse them)")
    if cal.form(src) == "pair":
        raise CodexError(f"--calibration-from {src.collection_id}: a pair space's member "
                         f"carries its pairs; reuse is for text spaces")
    member = shard_dir / shard_mod.calibration_paths(set_id)[0]
    v, e = cal.read_member(member, expect_vectors=src.space.calibration.vectors,
                           expect_envelope=src.space.envelope)
    return v, e, src.space.calibration.vectors, src.space.envelope


#: what stands in for the three reference hashes in a dry build: a digest in
#: shape, never written
_PLACEHOLDER = "sha256:" + "00" * 32


def _dry_build(plugin: str, recipe: dict[str, Any], *, platform_image: str, credits: tuple,
               space_version: int | None, needs_query: bool, run: str | None = None) -> None:
    """The recipe's Codex with placeholder hashes, validated and read back
    from its own bytes — every refusal the real build would make, before
    an encoder is called. Returns nothing: the dry Codex names no reference
    and is not a collection."""
    dry_codex(plugin, recipe, platform_image=platform_image, credits=credits,
              space_version=space_version, needs_query=needs_query, run=run)


def dry_codex(plugin: str, recipe: dict[str, Any], *, platform_image: str, credits: tuple = (),
              space_version: int | None = None, needs_query: bool | None = None,
              run: str | None = None) -> Codex:
    """The Codex the recipe WOULD make, its calibration hashes placeholders,
    validated and read back from its own bytes: what its `space_id` and its
    engine are before anything is measured or made (`hold collection new`
    holds a collection already made to the recipe by them, the workflow's
    step 2, docs/notes/new-collection.md). Not a collection: it names no
    reference, and nothing writes it. `needs_query` defaults to what the
    recipe's space says (a `space.query.encoder`)."""
    from . import template
    if needs_query is None:
        query = (recipe.get("space") or {}).get("query")
        needs_query = bool(isinstance(query, dict) and query.get("encoder"))
    figures = isinstance((recipe.get("space") or {}).get("figures"), dict)
    dry = template.from_recipe(plugin, recipe, platform_image=platform_image,
                               calibration=(_PLACEHOLDER, _PLACEHOLDER,
                                            _PLACEHOLDER if needs_query else None,
                                            _PLACEHOLDER if figures else None),
                               credits=credits, space_version=space_version, run=run)
    cx.validate(dry)
    return cx.from_dict(json.loads(dry.canonical()))


def _form_of_recipe(plugin: str, recipe: dict[str, Any]) -> str:
    """The form the recipe's layers feed the encoder (09 §9.3), read before
    the Codex exists — its calibration hashes are what it is built with."""
    from types import SimpleNamespace

    from . import calibration as cal, template
    if "layers" in recipe:
        layers = tuple(template._layer(d, i) for i, d in enumerate(recipe["layers"]))
    else:
        layers = template.default_layers(template.source_for(plugin))
    return cal.form(SimpleNamespace(layers=layers, name=plugin))


def _calibration_items(modality: str, set_id: str, form: str,
                       pairs: bytes | None) -> tuple[list, bytes | None]:
    """`(items, pairs)`: the set a new reference is embedded over, in the
    space's form (09 §9.12, amended 2026-10-08). A TEXT space's is the
    platform's file, exactly as ever, and a pair set given for it is
    refused. A PAIR space's is the pair set given — drawn from the
    collection's records, never shipped with the platform — bound by
    `set_id`; without one there is nothing to embed."""
    from . import calibration as cal
    if form == "pair":
        if pairs is None:
            raise CodexError(
                "this space's layers feed the encoder text PAIRS, so its calibration "
                "set is 512 title-and-abstract pairs drawn from the collection's own "
                "records (09 §9.12) — draw them with "
                "tools/build_pair_calibration_set.py and pass the file "
                "(`--calibration-set FILE`); the recipe names its sha256 as "
                "space.calibration.set")
        return cal.pairs_of(pairs, set_id), pairs
    if pairs is not None:
        raise CodexError(
            "a pair calibration set was given, and this space's layers feed the "
            "encoder text: a text space's set is the one the platform ships "
            "(09 §9.12)")
    return cal.verify(modality, set_id), None


def write_terms(shard_dir_path: Path, codex: Codex, plugin: str,
                terms_path: Any = None) -> None:
    """`LICENSE-TERMS` at the SHARD root — the origin's terms text, byte
    for byte (09 §9.13).

    A yellow or red collection's Codex PINS `license.terms_sha256`, and
    everything downstream needs the text those bytes hash to: `hold
    collection ack` cannot record an acknowledgement without it, `check`'s
    `license` compares against it, and 04 §4.4 makes it one of the three
    members a peer may fetch BEFORE acknowledging anything. Nothing wrote
    it until 2026-09-10, so `create` produced a yellow collection that
    could never be acknowledged and therefore never built — found taking
    `pubmed` through step 8.

    Copied from the plugin's own file and then CHECKED against the hash
    the Codex pins, because "byte-exact and never converted" is the whole
    property: a CRLF checkout that changed a line ending would silently
    invalidate every ack ever recorded against it.
    """
    import hashlib

    want = codex.license.terms_sha256
    if not want:
        return                       # green: no member, and none expected
    # The recipe's own file first, then the plugin's. A collection may
    # TIGHTEN its class (04 §4.4) — green to yellow — and its plugin then
    # ships no terms text at all, so the creator has to supply the one
    # they are tightening to. Without this the tightening is declarable
    # and unusable.
    src = terms_path
    if not src:
        from app.acquire.specs import ACQUIRE_REGISTRY
        spec = ACQUIRE_REGISTRY.get(plugin)
        src = getattr(spec, "terms_text_path", None) if spec else None
    if not src or not Path(src).is_file():
        raise CodexError(
            f"{codex.license.cls}-class: the Codex pins terms {want[:23]}… "
            f"and there is no terms text to write as LICENSE-TERMS (09 "
            f"§9.13) — plugin {plugin!r} ships none and the recipe names no "
            f"`license.terms_path`. The collection would be one nobody could "
            f"ever acknowledge")
    body = Path(src).read_bytes()
    got = "sha256:" + hashlib.sha256(body).hexdigest()
    if got != want:
        raise CodexError(
            f"the recipe pins license.terms_sha256 {want[:23]}… and "
            f"{Path(src).name} hashes to {got[:23]}…. Terms are byte-exact "
            f"and never converted (09 §9.13); nothing is written")
    (shard_dir_path / "LICENSE-TERMS").write_bytes(body)


def require_signer(key, now: str | None) -> None:
    """What signing a calibration reference needs, refused before any work."""
    if key is None:
        raise CodexError(
            "creating a collection needs the node's signing key: 09 §9.12 "
            "makes the calibration member's `key` header required and §9.4 "
            "lists its signature among a snapshot's files without allowing "
            "null. The reference records WHO produced it (invariant 8: the "
            "key is referenced by path, NODE_KEY_PATH)")
    if not now:
        raise CodexError(
            "signing the calibration reference needs the time to sign it "
            "at; nothing under `hold` reads the clock (the snapshots do the "
            "same), so a caller supplies it")


def write_calibration(shard_dir_path: Path, codex: Codex, vectors, envelope,
                      *, key, now: str | None, query_vectors=None,
                      pairs: bytes | None = None, figure_vectors=None) -> None:
    """The member and the signature beside it (09 §9.12).

    `figure_vectors`: the FIGURE reference of a space that embeds figures
    (`space.figures`, amended 2026-12-13) — given exactly when the Codex
    declares the figures side, and hashing to its
    `figures.calibration.vectors`. Its signature is then body version 4; a
    member of a space without figures is byte for byte what it was.

    `pairs`: a PAIR space's set, which its member carries (amended
    2026-10-08) — given exactly when the space's layers feed pairs. Its
    signature is then body version 3; a text space's member and body are
    byte for byte what they were.

    BOTH, ALWAYS — which is why `key` is required. §9.12 marks the member's
    `key` header required ("the creator's key"), and 09 §9.4's `files` lists
    `calibration/<set>.sig.json` without the "or null" it gives LICENSE-TERMS
    and seals. So a collection whose creator signed nothing has a member
    with an empty required header and a snapshot that cannot list what §9.4
    says it lists — and 07 §7.8 then refuses the whole SHARD, since `share`
    refuses a SHARD holding a file no snapshot names.
    """
    from . import calibration as cal, shard as shard_mod, envelope as env

    require_signer(key, now)

    set_id = codex.space.calibration.set
    member, sig_path = shard_mod.calibration_paths(set_id)
    key_text = env.key_text(key.verify_key)
    # The run the vectors came from: the engine, by its id, from Codex
    # version 3; the engine's image alone below it (09 §9.12).
    engine_key, engine = encoder_field(codex)
    pinned = codex.space.calibration.query_vectors
    if (pinned is None) != (query_vectors is None):
        raise CodexError(
            f"{codex.collection_id}: "
            + ("the Codex pins the query encoder's reference vectors "
               "(space.calibration.query_vectors) and none were given: an "
               "asymmetric space's member carries them (09 §9.12)" if pinned
               else "query reference vectors were given for a space whose Codex "
                    "pins none"))
    paired = cal.form(codex) == "pair"
    if paired != (pairs is not None):
        raise CodexError(
            f"{codex.collection_id}: "
            + ("the space's layers feed the encoder pairs, and its member carries "
               "the pair set its vectors were produced over (09 §9.12); none was "
               "given" if paired
               else "a pair set was given for a space whose layers feed text"))
    fi = codex.space.figures
    if (fi is None) != (figure_vectors is None):
        raise CodexError(
            f"{codex.collection_id}: "
            + ("the space embeds figures, and its member carries the figure "
               "reference vectors (09 §9.12); none were given" if fi is not None
               else "figure reference vectors were given for a space that embeds none"))
    figures = None
    if fi is not None:
        got = cal.tensor_hash(figure_vectors)
        if got != fi.calibration["vectors"]:
            raise CodexError(
                f"{codex.collection_id}: the figure reference vectors hash to {got}, "
                f"the Codex's space.figures.calibration.vectors is "
                f"{fi.calibration['vectors']}")
        figures = {"figures_set": fi.calibration["set"],
                   "figures_engine": fi.engine.engine_id,
                   "figures_weights": cx.figures_load_weights(codex.space)}
    cal.write_member(shard_dir_path / member, vectors, envelope, set_id_=set_id,
                     encoder_weights=codex.space.encoder.weights, key=key_text,
                     query_vectors=query_vectors, pairs=pairs,
                     figure_vectors=figure_vectors, figures=figures,
                     **{engine_key: engine})

    # 09 §9.12's body, field for field, under ITS OWN domain. Not the
    # attestation domain: §9.2's whole point is that a signature made under
    # one domain verifies under no other, so signing this as an attestation
    # would produce a file no conformant peer can check. Version 2 names the
    # engine; "version 1 of that body carried `encoder_image`". Version 3 is
    # the body of a member that carries `pairs` (amended 2026-10-08), and
    # only of one: a text space's stays 2, so no text space's signature moves.
    # Version 4 is the body of a member that carries `figure_vectors`
    # (amended 2026-12-13), with `figures` naming what they were produced
    # over and by; it is written for such a member alone.
    body = {"kind": "louise-calibration",
            "version": (4 if fi is not None else 3 if paired else 2)
            if engine_key == "encoder_engine" else 1,
            "set": set_id,
            "space_id": codex.space_id,
            "vectors": codex.space.calibration.vectors,
            "envelope": codex.space.envelope,
            engine_key: engine,
            "encoder_weights": codex.space.encoder.weights,
            "key": key_text, "time": now}
    if figures is not None:
        body["figures"] = {"set": figures["figures_set"],
                           "vectors": fi.calibration["vectors"],
                           "engine": figures["figures_engine"],
                           "weights": figures["figures_weights"]}
    (shard_dir_path / sig_path).write_text(
        json.dumps(env.sign(env.CALIBRATION, body, key),
                   ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def derive(root: Path, sister_id: str, *,
           space: Space | None = None,
           space_from: Codex | None = None,
           encoder_from: Codex | None = None,
           layers: Iterable[Layer] | None = None,
           update: Update | None = None,
           work: Work | None = None,
           credits: tuple[Credit, ...] | None = None,
           descriptive: Descriptive | None = None,
           embed=None, embed_query=None, key=None,
           now: str | None = None, pairs: bytes | None = None,
           name: str | None = None, plan_only: bool = False,
           truncate: int | None = None) -> Codex:
    """A sister: her sister's corpus, and at most `space`, `layers`, `update`
    and `work` changed (02 §2.7).

    `truncate` (02 §2.7, "a sister may DERIVE her vectors instead of
    embedding them"; Normattiva at 1,024, Legal 2026-12-03): her sister's
    space at `truncate` dimensions — a prefix of a Matryoshka encoder's — and
    `derivation` `{from: her sister's space_id, kind: "truncate", params:
    {keep}}` (09 §9.3). Her reference is her sister's, derived by the same
    function (`calibration.truncated_member`), so nothing is embedded; her
    encoder answers are cut to the same width wherever she embeds
    (`EmbedRecipe.keep`). Refused with any other change to the space or the
    layers, and with `embed`.

    `plan_only`: the Codex she would be, computed and returned with nothing
    embedded and nothing written (a dry run's `space_id`; refused with
    `embed`, which would embed).

    `pairs`: when she embeds a reference of her own in a PAIR space, the
    bytes of its calibration set (09 §9.12, amended 2026-10-08), as for
    `create_from_recipe`; a reference she inherits carries its set already.

    HER CODEX VERSION FOLLOWS HER SPACE. In her sister's space she keeps her
    sister's version: a version-2 sister's space_id has the engine's image in
    it (09 §9.3), so a version-3 sister would land in another space and
    could not share the vectors she is defined to inherit. In a NEW space
    she is written as new Codices are — CODEX_VERSION, naming the engine her
    reference vectors are computed with. An engine carrying load options
    needs version 4 (09 §9.3) wherever she is: the engine is outside
    `space_id`, so a sister in her sister's space may name a new one. A
    BACKEND engine makes her version 6, and only it (09 §9.3, amended
    2026-10-08): a `--space-from` copy of a version-6 space is 6, of a
    version-5 one 5 (02 §2.7), and a sister of a version-6 sister naming an
    argv engine is 5.

    `embed` IS REQUIRED WHEN THE SISTER'S ENCODER DIFFERS, and ignored when
    it does not. A new build needs its own reference vectors — her sister's
    were produced by another build, so comparing against them would compare
    nothing — and 06 §6.6 puts that embedding at collection creation. A
    sister who changes only her cadence, her layers or her work inherits
    her sister's member and needs no endpoint. `--space-from` inherits the
    SOURCE's, since her space was copied from it byte for byte.

    `cleaning_version` is never copied and never changed — changing it would
    re-derive the corpus she is defined to inherit. `space_from` copies
    another Codex's `space` and `layers` byte for byte and is refused when
    that Codex's `cleaning_version` differs from her sister's, because the
    resulting `space_id` could not then equal the source's.

    The ARCHIVE credits follow the space (02 §2.7): her sister's when
    `space_id` matches, the `space_from` Codex's when that supplied the
    space, and otherwise whatever `credits` names plus her sister's entries
    for the archives her own layers' `archive:` rules read
    (`archives_her_layers_read`, amended 2026-12-18) — none when she names
    nothing and her layers read no archive. The caller expands archive ids
    into `Credit`s from the platform's registry, exactly as `create` does;
    nothing here composes one by hand.

    The CORPUS and COMMUNITY credits do not follow the space and are kept
    on every path: a sister shares the corpus by definition, and a new
    encoder does not unwrite whose text it read.

    `encoder_from` (case J, a sister who changes only her ENCODER SIDE;
    operator, 2026-11-27, gutenberg-nemo: "Remember the indexing sharing
    between sisters"): another held Codex's `space` whole — its encoder and
    engine, dim, dtype, ctx, cut, pooling, instructions, query side,
    calibration set and reference, tolerance — with HER SISTER'S layers and
    epoch. Her chunks are her sister's, so her manifest and text index are
    too (the carry links them, docs/notes/sister-shared-index.md); her
    reference is that Codex's, carried (RULE 1: the calibration set is the
    platform's and no layer touches it), so nothing is embedded. Unlike
    `space_from`, the layers are not copied and `space_from` is not written:
    her space is no held space's.
    """
    her_sister = read(root, sister_id)

    if truncate is not None:
        if any(x is not None for x in (space, space_from, encoder_from, layers, embed, embed_query)):
            raise CodexError("derive: a truncation is her sister's space at fewer dimensions, "
                             "derived without an encoder (02 §2.7); do not also give a space, "
                             "space_from, encoder_from, layers or an endpoint")
        if getattr(her_sister, "space", None) is None:
            raise CodexError("derive: her sister embeds nothing; there is no vector to truncate")
        if not 0 < int(truncate) < her_sister.space.dim:
            raise CodexError(f"derive: a truncation keeps fewer dimensions than her sister's "
                             f"{her_sister.space.dim}, and at least one; got {truncate}")
        space = _replace(her_sister.space, dim=int(truncate))

    if encoder_from is not None:
        if space_from is not None or space is not None or layers is not None:
            raise CodexError("derive: encoder_from supplies the space and keeps her sister's layers; "
                             "do not also give space_from, space or layers")
        space = encoder_from.space

    if space_from is not None:
        if space is not None or layers is not None:
            raise CodexError("derive: --space-from supplies the space and the "
                             "layers; do not also give them")
        if space_from.cleaning_version != her_sister.cleaning_version:
            raise CodexError(
                f"derive: --space-from names a Codex whose cleaning_version is "
                f"{space_from.cleaning_version} and her sister's is "
                f"{her_sister.cleaning_version}. A sister keeps her sister's, so "
                f"the resulting space_id could not equal the source's — which "
                f"is the whole of what the flag promises")
        space, layers = space_from.space, space_from.layers

    new_layers = tuple(layers) if layers is not None else her_sister.layers
    if space_from is not None:
        new_space = space          # the source's space, epoch included
    elif space is not None:
        # A sister keeps her sister's epoch: only a corrective sister mints
        # one, and forcing "0" here would put the sister of a corrected
        # collection in a different space from her sister for no reason.
        new_space = _replace(space, epoch=her_sister.space.epoch)
    else:
        new_space = her_sister.space

    if new_space.has_engine:
        # In her sister's space she keeps her sister's version; in a new one
        # she is written as new Codices are. An engine carrying `options`
        # needs version 4 either way (09 §9.3): in her sister's space too,
        # since the engine is outside `space_id` and a sister may name a new
        # one there.
        in_her_sisters_space = (her_sister.version >= cx.ENGINE_VERSION
                                and _replace(her_sister, space=new_space,
                                             layers=new_layers).space_id == her_sister.space_id)
        version = her_sister.version if in_her_sisters_space else cx.CODEX_VERSION
        if (not in_her_sisters_space and space_from is not None
                and space_from.version < cx.INPUT_VERSION):
            # the source's layers carry no `input`; at version 5 they would,
            # and her space_id could not equal the source's (09 §9.3,
            # amended 2026-10-08) — the last version without it
            version = cx.INPUT_VERSION - 1
        if new_space.has_options:
            version = max(version, cx.OPTIONS_VERSION)
        if (new_space.has_backend and in_her_sisters_space
                and her_sister.version < cx.INPUT_VERSION):
            # A backend engine makes her version 6 (09 §9.3, amended
            # 2026-10-08), whose layers carry `input` — which her sister's,
            # below version 5, do not. So she could not keep her sister's
            # space_id, which is what staying in it promises.
            raise CodexError(
                f"derive: a backend engine is admitted from Codex version "
                f"{cx.BACKEND_VERSION}, whose layers carry `input`, and her sister is "
                f"version {her_sister.version}, whose layers do not — so a sister naming "
                f"one cannot stay in her sister's space (09 §9.3). An engine joins a "
                f"space by passing the gate, not by a new Codex (03 §3.3): validate "
                f"the run, or derive her in a new space")
        # version 6 for a space carrying a backend engine, and for it alone
        # (09 §9.3, amended 2026-10-08; 02 §2.7 for `--space-from`)
        version = cx.written_version(new_space, version)
        # the origin-only mark is a term of the ORIGIN: every space the
        # collection takes carries it (09 §9.3, Architecture 2026-12-11)
        version = cx.keeps_origin_only(her_sister, version)
    elif her_sister.version >= cx.ENGINE_VERSION:
        raise CodexError(
            "derive: a space is written with the ENGINE its reference vectors are "
            "computed with — {weights, engine, label} — not with an image alone "
            "(09 §9.3, the engine amendment)")
    else:
        version = her_sister.version

    sister = _replace(
        her_sister,
        version=version,
        slicing=_slicing_at(her_sister.slicing, version),
        descriptive=descriptive if descriptive is not None else her_sister.descriptive,
        space=new_space,
        layers=new_layers,
        update=update if update is not None else her_sister.update,
        work=work if work is not None else her_sister.work,
        derived_from=her_sister.collection_id,
        space_from=None if space_from is None else space_from.collection_id,
        continues=None, continues_through=None, origin_reachable_until=None,
        replaces=None,
        toolchain=_replace(her_sister.toolchain, mother_platform_image=None),
    )

    # Only the archive entries are in play. `kept` is what descends on every
    # path — the corpus entry (hers because the corpus is hers) and the
    # community entry (hers because her `embedding` is her sister's).
    kept = tuple(c for c in her_sister.credits if c.kind != cx.ARCHIVE)
    same_space = sister.space_id == her_sister.space_id
    if credits is not None:
        if same_space:
            raise CodexError("derive: a sister in her sister's space carries "
                             "that sister's archive credits; --archives is "
                             "refused here")
        if space_from is not None:
            raise CodexError("derive: --space-from brings that Codex's archive "
                             "credits; --archives is refused here")
        sister = _replace(sister, credits=_merge_credits(
            kept, _with_read(credits, archives_her_layers_read(her_sister, new_layers))))
    elif space_from is not None:
        sister = _replace(sister, credits=_merge_credits(
            kept, cx.archive_credits(space_from)))
    elif not same_space:
        sister = _replace(sister, credits=_merge_credits(
            kept, archives_her_layers_read(her_sister, new_layers)))

    if truncate is not None:
        sister = _replace(sister, derivation=cx.Derivation(her_sister.space_id, cx.TRUNCATE,
                                                           {"keep": int(truncate)}))
        derived, sister = _truncated_reference(root, her_sister, sister, pairs)
        if plan_only:
            return sister
        require_signer(key, now)          # before the Codex is written
        shard_dir_path = write(root, sister, her_sister, name=name)
        complete_terms(root, sister, shard_dir_path)
        vectors, envelope, extra = derived
        write_calibration(shard_dir_path, sister, vectors, envelope, key=key, now=now, **extra)
        return sister

    sources = (her_sister,) + tuple(s for s in (space_from, encoder_from) if s is not None)
    if plan_only:
        if embed is not None:
            raise CodexError("derive: plan_only computes the Codex and embeds nothing; no `embed`")
        return sister
    own = None
    if embed is not None and not any(_same_reference(sister, s) for s in sources):
        # A new build: embed ONCE, as `create` does, and let the new hashes
        # into the Codex BEFORE it is written, since they are Codex fields;
        # the member is written from these very vectors (2026-10-09: it
        # embedded the set a second time and required the same bytes back,
        # which an engine whose runs differ in the last bit could never give)
        from . import calibration as cal
        require_signer(key, now)          # before the embedding, before the Codex
        items, pairs = _calibration_items(her_sister.modality, sister.space.calibration.set,
                                          cal.form(sister), pairs)
        vectors, envelope, got_v, got_e = cal.build_member(
            items, embed, normalise=sister.space.normalise, dim=sister.space.dim)
        query_vectors, got_q = _query_member(sister.space, items, embed_query)
        sister = _replace(sister, space=_replace(
            sister.space, envelope=got_e,
            calibration=_replace(sister.space.calibration, vectors=got_v,
                                 query_vectors=got_q)))
        own = (vectors, envelope, query_vectors)
    shard_dir_path = write(root, sister, her_sister, name=name)
    complete_terms(root, sister, shard_dir_path)
    if any(_same_reference(sister, s) for s in sources):
        carry_calibration(root, sister, shard_dir_path, *sources)
    elif own is not None:
        write_calibration(shard_dir_path, sister, own[0], own[1], key=key, now=now,
                          query_vectors=own[2], pairs=pairs)
    else:
        _write_own_calibration(sister, shard_dir_path, embed, her_sister.modality,
                               key, now, embed_query, pairs=pairs)
    return sister


def _truncated_reference(root: Path, her_sister: Codex, sister: Codex,
                         pairs: bytes | None) -> tuple[tuple, Codex]:
    """A truncated sister's reference from her sister's member, derived
    (03 §3.3), and her Codex with its hashes — `((vectors, envelope,
    query_vectors=…, pairs=…), sister)` for `write_calibration`. Her sister's
    member is read under HER SISTER's hashes (09 §9.12: a member whose
    tensors hash otherwise is refused), so what is derived is the reference
    her sister's vectors were admitted against."""
    from . import calibration as cal, shard as shard_mod
    member, _sig = shard_mod.calibration_paths(her_sister.space.calibration.set)
    path = shard_dir_of(root, name_of(root, her_sister.collection_id)) / member
    if not path.is_file():
        raise CodexError(f"{her_sister.collection_id} has no calibration member at {member}: "
                         f"a truncated sister's reference is her sister's, derived (03 §3.3)")
    src, _env = cal.read_member(path, expect_vectors=her_sister.space.calibration.vectors,
                                expect_envelope=her_sister.space.envelope)
    keep, norm = sister.space.dim, sister.space.normalise
    vectors, envelope, got_v, got_e = cal.truncated_member(src, keep=keep, normalise=norm)
    query_vectors = got_q = None
    if her_sister.space.calibration.query_vectors is not None:
        q = cal.read_query_vectors(path, expect=her_sister.space.calibration.query_vectors)
        query_vectors, _qe, got_q, _ = cal.truncated_member(q, keep=keep, normalise=norm)
    if cal.form(sister) == "pair" and pairs is None:
        pairs = cal.read_pairs(path, expect=sister.space.calibration.set)
    sister = _replace(sister, space=_replace(
        sister.space, envelope=got_e,
        calibration=_replace(sister.space.calibration, vectors=got_v, query_vectors=got_q)))
    return (vectors, envelope, {"query_vectors": query_vectors,
                                "pairs": pairs if cal.form(sister) == "pair" else None}), sister


def _slicing_at(slicing: Any, version: int) -> Any:
    """Her sister's slicing, written at HER version (09 §9.3, §9.5):
    `slicing.container` is declared exactly from GRAPH_VERSION, and its
    absence below means JSONL — so a sister written at 9 or later of an older
    sister states "jsonl" (her parts are her sister's: normattiva-nemo, a
    version-11 sister of a version-4 sister, 2026-11-08), and one written
    below 9 of a JSONL sister leaves it out. The same parts either way
    (`seed.records_slicing`); a sister below 9 of a Parquet one is refused,
    since that version cannot say it."""
    has = isinstance(slicing, dict) and "container" in slicing
    if version >= cx.GRAPH_VERSION and not has:
        return {**(slicing if isinstance(slicing, dict) else {}), "container": cx.JSONL}
    if version < cx.GRAPH_VERSION and has:
        if slicing["container"] != cx.JSONL:
            raise CodexError(f"derive: her sister's parts are {slicing['container']!r}, and a sister "
                             f"written at version {version} cannot declare a container (09 §9.5)")
        return {k: v for k, v in slicing.items() if k != "container"} or None
    return slicing


def _names_encoder(codex: Codex) -> str:
    """How a message names a Codex's encoder: the engine, by its id, from
    version 3; the image below it."""
    key, value = encoder_field(codex)
    return f"{'engine' if key == 'encoder_engine' else 'encoder'} {value}"


def _query_member(space: Space, texts, embed_query):
    """The query side's reference vectors for an asymmetric version-3 space,
    `(vectors, hash)`; `(None, None)` where the space pins none."""
    from . import calibration as cal

    if not (space.has_engine and space.query.encoder is not None):
        return None, None
    if embed_query is None:
        raise CodexError(
            "this space has a query encoder of its own (space.query.encoder), and "
            "its reference vectors are pinned in the Codex too "
            "(space.calibration.query_vectors, 09 §9.12): an asymmetric space's "
            "query runs are validated against them. Name the query encoder's "
            "endpoint — pass `embed_query`")
    return cal.build_query_member(texts, embed_query,
                                  instruction=space.query.instruction,
                                  normalise=space.normalise, dim=space.dim)


def _write_own_calibration(codex: Codex, shard_dir_path: Path, embed,
                           modality: str, key, now: str | None,
                           embed_query=None, pairs: bytes | None = None) -> None:
    """The member and signature for a collection whose reference is its own
    and not a source's. Re-embeds rather than keeping the vectors from
    `recalibrate`, because the two hashes are already in the Codex and this
    must produce the file they name — the check below catches a
    disagreement, which is the point of doing it this way round."""
    from . import calibration as cal

    if embed is None:
        raise CodexError(
            f"{codex.collection_id} names {_names_encoder(codex)}, "
            f"which no source it derives from holds a reference for. A new "
            f"build needs its own reference vectors, embedded at an endpoint "
            f"(06 §6.6) — pass `embed`")
    texts, pairs = _calibration_items(modality, codex.space.calibration.set,
                                      cal.form(codex), pairs)
    vectors, envelope, got_v, got_e = cal.build_member(
        texts, embed, normalise=codex.space.normalise, dim=codex.space.dim)
    if (got_v, got_e) != (codex.space.calibration.vectors, codex.space.envelope):
        raise CodexError(
            f"the encoder produced reference vectors {got_v} and the Codex "
            f"names {codex.space.calibration.vectors}; the same build over "
            f"the same set must produce the same bytes twice")
    query_vectors, got_q = _query_member(codex.space, texts, embed_query)
    if got_q != codex.space.calibration.query_vectors:
        raise CodexError(
            f"the query encoder produced reference vectors {got_q} and the Codex "
            f"names {codex.space.calibration.query_vectors}")
    write_calibration(shard_dir_path, codex, vectors, envelope, key=key, now=now,
                      query_vectors=query_vectors, pairs=pairs)


def complete_terms(root: Path, codex: Codex, d: Path) -> str | None:
    """`LICENSE-TERMS` for a Codex that pins terms and whose SHARD lacks the
    member: copied from a held collection holding the very bytes (RULE 1),
    else from its plugin's own file, either one checked against the pin
    (`write_terms`). Where it came from, or None when nothing was written.

    A SISTER TOO (München, 2026-12-04, case J: `normattiva-nemo-1024`, a
    sister of yellow-class Normattiva): `derive` wrote her Codex and no
    terms, so `hold collection ack` refused her for want of them, and the
    carry that was to bring her sister's ack refused her for want of an ack.
    Her sister is not asked to hold the member: Normattiva held none.

    A step-sister's two texts are `complete_step_terms`'s: her
    `terms_sha256` is one hash over both, and no single text hashes to it."""
    import hashlib
    if getattr(codex.license, "terms", None):
        done = complete_step_terms(root, codex, d)
        return "; ".join(f"{m} from {src}" for m, src in done) or None
    want = codex.license.terms_sha256
    if not want or (d / "LICENSE-TERMS").is_file():
        return None
    for n, held in _held(root):
        if held.collection_id == codex.collection_id:
            continue
        t = shard_dir_of(root, n) / "LICENSE-TERMS"
        if t.is_file() and "sha256:" + hashlib.sha256(t.read_bytes()).hexdigest() == want:
            write_terms(d, codex, codex.plugin, terms_path=t)
            return n
    write_terms(d, codex, codex.plugin)
    return f"the {codex.plugin} plugin"


def write_terms_member(shard_dir_path: Path, path: str, want: str, src: Path) -> None:
    """One terms member of a step-sister (`shard.terms_members`: her
    source's `LICENSE-TERMS`, her own `LICENSE-TERMS-OWN`), copied from `src`
    and CHECKED against its own pin before a byte is written, as
    `write_terms` does for the one text of every other collection: terms are
    byte-exact and never converted (09 §9.13)."""
    import hashlib
    body = Path(src).read_bytes()
    got = "sha256:" + hashlib.sha256(body).hexdigest()
    if got != want:
        raise CodexError(
            f"the Codex pins {path} at {want[:23]}… and {src} hashes to {got[:23]}…. Terms "
            f"are byte-exact and never converted (09 §9.13); nothing is written")
    (shard_dir_path / path).write_bytes(body)


def complete_step_terms(root: Path, codex: Codex, d: Path) -> list[tuple[str, str]]:
    """A STEP-SISTER'S two terms members (09 §9.13, amended 2026-12-06), each
    where her Codex pins it and her SHARD lacks it: `LICENSE-TERMS`, her
    source's, copied from the held collection holding those very bytes
    (her source; RULE 1); `LICENSE-TERMS-OWN`, her own licence (ODbL 1.0),
    from the platform's text (`licensing.STEP_TERMS`). Each checked against
    its own pin. [(member, from)] for what was written."""
    import hashlib

    from app.engines.licensing import STEP_TERMS

    from . import shard as shard_mod
    done: list[tuple[str, str]] = []
    for path, want in shard_mod.terms_members(codex):
        if not want or (d / path).is_file():
            continue
        if path == shard_mod.TERMS_OWN_PATH:
            write_terms_member(d, path, want, STEP_TERMS)
            done.append((path, "the step plugin (ODbL 1.0)"))
            continue
        src = next((n for n, held in _held(root) if held.collection_id != codex.collection_id
                    and (t := shard_dir_of(root, n) / path).is_file()
                    and "sha256:" + hashlib.sha256(t.read_bytes()).hexdigest() == want), None)
        if src is None:
            raise CodexError(
                f"her Codex pins her source's terms {want[:23]}… and no held collection's "
                f"SHARD carries {path} with those bytes: hold her source (its terms are "
                f"one of the members fetched before an acknowledgement, 04 §4.4)")
        write_terms_member(d, path, want, shard_dir_of(root, src) / path)
        done.append((path, src))
    return done


def complete_members(root: Path, codex: Codex) -> list[tuple[str, str]]:
    """The SHARD members a whole Codex names, for one written as it is
    (`hold collection create --recipe codex.json`, 2026-11-08: pubmed's
    parser-9 re-creation, the live Codex with its parser and image changed):
    each copied from the held collection holding the same bytes (RULE 1) and
    checked against THIS Codex, as a derived collection's are — the
    calibration member (`carry_calibration`), LICENSE-TERMS (`write_terms`,
    checked against the pin) and the slicing map (`write_slicing_map`).
    A member already there is left. [(member, from)] for what was written;
    CodexError where a member is named and no held collection holds it."""
    from app.pack import slicing
    from . import shard as shard_mod
    d = shard_dir_of(root, name_of(root, codex.collection_id))
    others = [(n, held) for n, held in _held(root) if held.collection_id != codex.collection_id]
    done: list[tuple[str, str]] = []
    cal_set = getattr(getattr(getattr(codex, "space", None), "calibration", None), "set", None)
    if cal_set and not (d / shard_mod.calibration_paths(cal_set)[0]).is_file():
        # a held Codex with no space (an annotations collection) holds no
        # calibration member (München, 2026-11-08: gutenberg-book-editions)
        src = next((h for _n, h in others if getattr(h, "space", None) is not None
                    and _same_reference(codex, h)), None)
        carry_calibration(root, codex, d, *([src] if src is not None else []))
        done.append(("calibration", name_of(root, src.collection_id)))
    if getattr(codex.license, "terms", None):
        done += complete_step_terms(root, codex, d)        # a step-sister's two texts
    else:
        terms_from = complete_terms(root, codex, d)
        if terms_from:
            done.append(("LICENSE-TERMS", terms_from))
    fam = slicing.family_map_of(codex.slicing)
    if fam and not (d / slicing.map_member(fam)).is_file():
        src = next((n for n, _h in others if (shard_dir_of(root, n) / slicing.map_member(fam)).is_file()), None)
        write_slicing_map(d, codex, (shard_dir_of(root, src) / slicing.map_member(fam)).read_bytes()
                          if src else None)
        done.append(("slicing map", src))
    return done


def _same_reference(a: Codex, b: Codex) -> bool:
    """Whether two Codices name the same calibration reference — the same
    encoder build over the same set, with the same resulting hashes. Then
    one's member IS the other's and copying it is exact. The build is the
    engine, by its id, from version 3, and the image below it; a version-2
    Codex and a version-3 one never share a member, whose header names the
    run differently."""
    if getattr(a, "space", None) is None or getattr(b, "space", None) is None:
        return False                    # no space, no reference to share

    def reference(c: Codex):
        return (encoder_field(c), c.space.encoder.weights,
                c.space.calibration.set, c.space.calibration.vectors,
                c.space.calibration.query_vectors, c.space.envelope)
    return reference(a) == reference(b)


def carry_calibration(root: Path, child: Codex, shard_dir_path: Path,
                      *sources: Codex) -> None:
    """Copy a derived collection's calibration member from whichever source
    holds the same reference.

    The member is a member of EVERY snapshot (09 §9.4's `files`), and T0's
    envelope, T1's probe set, T2's goldens and the gate's reference are all
    read from it — so a daughter or sister without one cannot be checked,
    shared, or admitted from. Only `create` and a new-encoder `derive`
    embed; everything else INHERITS, because the reference is a property of
    the encoder build and re-embedding the same set with the same build to
    get bit-identical vectors is not something float arithmetic promises.

    `sources` is tried in order: the Codex she comes from (a daughter's
    mother, a sister's sister), and for `--space-from` the
    Codex that supplied the space — whose member is the one the sister's
    hashes name, since her space was copied from it byte for byte.
    """
    from . import calibration as cal, shard as shard_mod

    # A child that embeds FIGURES takes the member that holds her figure
    # reference too (2026-12-18): `_same_reference` is the text reference, so
    # a sister derived with `--space-from` took her own sister's member — the
    # first of the same text — which held no `figure_vectors`, and nothing
    # said so until a figure run was gated against it.
    fig = getattr(child.space, "figures", None)
    same = [s for s in sources if _same_reference(child, s)]
    if fig is not None:
        same.sort(key=lambda s: getattr(getattr(s.space, "figures", None), "calibration", None)
                  != fig.calibration)                       # stable: hers first, then as given
    src = same[0] if same else None
    if src is None:
        raise CodexError(
            f"{child.collection_id} names {_names_encoder(child)} "
            f"over calibration set {child.space.calibration.set}, and no "
            f"source it derives from holds that reference. A different build "
            f"needs its own reference vectors, which means embedding the set "
            f"at an endpoint (06 §6.6) — pass `embed`")

    src_shard = shard_dir_of(root, name_of(root, src.collection_id))
    for name in shard_mod.calibration_paths(src.space.calibration.set):
        origin = src_shard / name
        if not origin.is_file():
            if name.endswith(".sig.json"):
                continue                # optional: the hashes bind, not it
            raise CodexError(
                f"{src.collection_id} has no calibration member at {name}. "
                f"It is written by `hold collection create` (09 §9.12); a "
                f"collection derived from one that lacks it would inherit a "
                f"SHARD nothing can check")
        dst = shard_dir_path / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(origin.read_bytes())

    # The Codex's hashes bind the member (09 §9.12), so what was copied is
    # checked against the CHILD's Codex and not assumed from the source's.
    member, _ = shard_mod.calibration_paths(child.space.calibration.set)
    cal.read_member(shard_dir_path / member,
                    expect_vectors=child.space.calibration.vectors,
                    expect_envelope=child.space.envelope)
    if child.space.calibration.query_vectors is not None:
        cal.read_query_vectors(shard_dir_path / member,
                               expect=child.space.calibration.query_vectors)
    if cal.form(child) == "pair":
        # a pair space's member carries its set (09 §9.12, amended
        # 2026-10-08): a text space's member, however equal its hashes, is
        # not one a pair child can be gated with
        cal.read_pairs(shard_dir_path / member, expect=child.space.calibration.set)
    if fig is not None:
        # the figure reference is the Codex's as the text one is (09 §9.12):
        # a member without it, or with another, is refused HERE, in words
        try:
            cal.read_figure_vectors(shard_dir_path / member, expect=fig.calibration["vectors"])
        except cal.CalibrationError as e:
            raise CodexError(
                f"{child.collection_id} embeds figures, and no source it derives from holds its "
                f"figure reference ({e}). The figure set is embedded once, where the space is "
                f"first made (`hold collection new`, 09 §9.12); a sister takes a space that has "
                f"one with `--space-from`") from None


def recalibrate(space: Space, modality: str, embed, embed_query=None,
                items=None) -> Space:
    """`space` with the reference vectors THIS encoder produces.

    A sister in a new space has a new encoder build, and a new build needs
    its own reference: her sister's vectors were produced by another build
    and comparing against them would compare nothing. So `derive` embeds
    exactly as `create` does (06 §6.6), and the two hashes it writes are
    outputs here too — whatever the caller's `space` carried in those two
    fields is replaced, never trusted.

    Neither hash is inside `space_id` (02 §2.4), so this does not move the
    sister's space; it makes her SHARD checkable.

    `items`: the set in the space's form (`_calibration_items`); the
    platform's texts when not given.
    """
    from . import calibration as cal

    texts = items if items is not None else cal.verify(modality, space.calibration.set)
    _, _, vectors, envelope = cal.build_member(
        texts, embed, normalise=space.normalise, dim=space.dim)
    _, query_vectors = _query_member(space, texts, embed_query)
    return _replace(space, envelope=envelope,
                    calibration=_replace(space.calibration, vectors=vectors,
                                         query_vectors=query_vectors))


def continue_(root: Path, mother_id: str, *, platform_image: str,
              continues_through: str, origin: Origin | None = None,
              parser: Parser | None = None, license: License | None = None,
              origin_reachable_until: str | None = None,
              descriptive: Descriptive | None = None,
              slicing: dict[str, Any] | None = None, slicing_member: bytes | None = None) -> Codex:
    """A daughter: the outside world changed, the toolchain adapts, the space
    stays. The encoder is inherited and cannot be given here — an encoder
    change is a sister.

    The boundary is named from the mother's side: `continues_through` is her
    LAST snapshot, which exists and is content-addressed, rather than the
    daughter's first, which does not exist when her Codex is written.

    `slicing` (02 §2.7, amended 2026-10-24: a family added to wikidata): a
    daughter that re-slices — every record and vector of her mother reused
    (`hold records build --records-from`, `dev carry --resliced`), her parts
    those a collection created from scratch with this slicing would have,
    which needs her parts CUT BY CONTENT (02 §2.2). `slicing_member`: the
    map the block names, written into her SHARD; a block that keeps the
    mother's map takes the mother's member.
    """
    from app.pack import slicing as sl
    mother = read(root, mother_id)
    if slicing is not None and slicing != mother.slicing:
        from . import template
        template._check_slicing(dict(slicing))
        if sl.parts_rule_of(slicing) is None:
            raise CodexError(
                "a daughter that changes the slicing cuts her parts by content (02 §2.2, amended "
                "2026-10-24): only then are they the parts a collection created from scratch with "
                "that slicing would have")
    daughter = _replace(
        mother,
        descriptive=descriptive if descriptive is not None else mother.descriptive,
        toolchain=_replace(mother.toolchain, platform_image=platform_image,
                           mother_platform_image=mother.toolchain.platform_image),
        origin=origin if origin is not None else mother.origin,
        parser=parser if parser is not None else mother.parser,
        license=license if license is not None else mother.license,
        continues=mother.collection_id,
        continues_through=continues_through,
        origin_reachable_until=origin_reachable_until,
        derived_from=None, space_from=None, replaces=None,
        slicing=dict(slicing) if slicing is not None else mother.slicing,
    )
    d = write(root, daughter, mother)
    carry_calibration(root, daughter, d, mother)
    named = sl.family_map_of(daughter.slicing)
    if named is not None:
        if slicing_member is None and named == sl.family_map_of(mother.slicing):
            slicing_member = (shard_dir_of(root, name_of(root, mother.collection_id))
                              / sl.map_member(named)).read_bytes()
        write_slicing_map(d, daughter, slicing_member)
    return daughter


def replace(root: Path, sister_id: str, *, defect: Defect,
            platform_image: str | None = None, space: Space | None = None,
            descriptive: Descriptive | None = None) -> Codex:
    """A corrective sister: her sister's origin, a corrected toolchain, and a
    fresh space by construction — `space.epoch` is salted with the replaced
    Codex's id, so no vector of her sister's is admissible to her.

    The defect travels with her, and until a peer has reproduced it she has
    no right to mark anything superseded (02 §2.7, 03 §3.6).
    """
    her_sister = read(root, sister_id)
    tc = her_sister.toolchain
    if platform_image:
        tc = _replace(tc, platform_image=platform_image)
    tc = _replace(tc, mother_platform_image=None)
    base = space if space is not None else her_sister.space
    corrective = _replace(
        her_sister,
        # her space is fresh by construction (the salted epoch), so her
        # version is free to follow her engine: 6 with a backend engine and
        # only with one (09 §9.3, amended 2026-10-08)
        version=cx.written_version(base, her_sister.version),
        descriptive=descriptive if descriptive is not None else her_sister.descriptive,
        toolchain=tc,
        space=_replace(base, epoch=cx.corrective_epoch(her_sister.collection_id)),
        replaces=Replaces(her_sister.collection_id, defect),
        derived_from=None, space_from=None, continues=None,
        continues_through=None, origin_reachable_until=None,
        # No archive credit: a correction starts from zero and carries none
        # of her sister's vectors. It keeps the corpus and community entries,
        # which were never about the vectors it discarded — the text is the
        # same text, re-derived from the same origin (02 §2.7).
        credits=_merge_credits(
            (c for c in her_sister.credits if c.kind != cx.ARCHIVE), ()),
    )
    carry_calibration(root, corrective, write(root, corrective, her_sister), her_sister)
    return corrective


def show(root: Path, ref: str) -> dict[str, Any]:
    """What `hold collection show --json` prints (09 §9.3). The parts that
    need the SHARD on disk — snapshots, holdings, trust_level — arrive with
    the members they read; `refused` is the reason the collection is not
    served when refuse-to-start applies to it (07 §7.8)."""
    name, codex = resolve(root, ref)
    return {
        "name": name,
        "collection_id": codex.collection_id,
        "codex_hash": codex.codex_hash,
        "lineage_id": cx.lineage_id(codex, resolver(root)),
        "relation": codex.relation,
        "space_id": codex.space_id,
        "space": codex.space_segment,
        "publication": codex.publication,
        "license": {"class": codex.license.cls},
        # Every credit, not only the archives: a reader asking whom this
        # collection stands on is owed the corpus provider and the community
        # too, which is the entire reason those entries exist (02 §2.7).
        "credits": [{"kind": c.kind, "archive": c.archive,
                     "producer": c.producer, "attribution": c.attribution}
                    for c in codex.credits],
        "refused": None,
        # 02 §2.10: what an annotations collection makes claims about, and the
        # target snapshot they hold from; null on every other collection
        # the FIRST target as the 2026-10-09 object, `targets` every one in the
        # Codex's order (09 §9.3, amended 2026-10-20: a list at version 9)
        "annotates": (None if codex.annotates is None else
                      {**codex.annotates[0].to_dict(), "target": _target_names(root, codex)[0]}),
        "targets": [{**t.to_dict(), "target": n}
                    for t, n in zip(codex.annotates or (), _target_names(root, codex))],
        "codex": json.loads(codex.canonical()),
        # the encoder pin calls that failed for this collection's processing:
        # each a defect signal (app/engines/model_pins.py; operator, 2026-10-23)
        "model_pin_failures": _pin_failures(name),
        # sisters share one text index (app/hold/text_index.py): its own, or whose
        "text_index": _text_index(root, name),
    }


def _text_index(root: Path, name: str) -> dict:
    from app.hold import text_index
    try:
        return text_index.describe(root, name)
    except Exception as e:   # noqa: BLE001 — show never fails on it
        return {"shared": None, "says": f"unknown ({type(e).__name__}: {e})"}


def _pin_failures(name: str) -> list[dict]:
    from app.engines import model_pins
    try:
        return model_pins.failures_for(name)
    except Exception:   # noqa: BLE001 — `show` reports the rest
        return []


def _target_names(root: Path, codex: Codex) -> list[str | None]:
    """The local names of the collections an annotations Codex annotates,
    in its order — None for one this peer does not hold."""
    from .codex import targets_of
    wanted = [t.collection_id for t in targets_of(codex)]
    if not wanted:
        return []
    names: dict[str, str] = {}
    for name, held in _held(root):
        if held.collection_id in wanted:
            names[held.collection_id] = name
    return [names.get(cid) for cid in wanted]


def _target_name(root: Path, codex: Codex) -> str | None:
    """The local name of the (first) collection an annotations Codex
    annotates, when this peer holds it."""
    names = _target_names(root, codex)
    return names[0] if names else None


def migrate(root: Path, name: str, *, apply: bool = False) -> dict:
    """Bring a Codex written before a §9.3 field existed up to the schema.

    Adds every nullable §9.3 field the file predates (today:
    `derivation`), rewrites `codex.json` with the canonical bytes, and
    reports the identity change. `apply=False` is a dry run and writes
    nothing.

    The caller must then update the collection's TOML `codex = "…"` line,
    which is the `collection_id` and is refused on mismatch
    (`collections.py`). This does NOT do it, because the TOML is the
    operator's desired state (invariant 10) and a tool that edits it is a
    tool that edits config behind their back.

    Untouched: `space_id` (§2.4 excludes `derivation`), so every vector
    already computed stays admissible; records, chunks and snapshots,
    which are keyed on their own hashes and not on the collection's.
    """
    path = shard_dir_of(root, name) / CODEX_FILE
    raw = json.loads(path.read_bytes())
    before = cx.digest(cx.canonical_json(
        {k: v for k, v in raw.items() if k != "descriptive"}))
    migrated, added = cx.migrate_missing_nulls(raw)
    if not added:
        return {"name": name, "added": [], "before": before, "after": before,
                "written": False}
    codex = cx.from_dict(migrated)          # refuses if it is still not valid
    cx.validate(codex)
    result = {"name": name, "added": added, "before": before,
              "after": codex.collection_id, "written": False,
              "path": str(path), "carries_old_id": _carries_old_id(path.parent)}
    if apply:
        path.write_bytes(codex.canonical())
        result["written"] = True
    return result


def _carries_old_id(shard_tree: Path) -> list[str]:
    """SHARD members that name the collection by its CURRENT id, and so
    will refer to the old one after a migration.

    Not a reason to refuse — the identity change is the point, and the
    §9.3 field is missing whatever these say — but an operator who is
    told "collection_id moves" deserves to know WHAT ELSE says it.

    Two on the live pubmed SHARD:

      - `snapshots/*.json` carry `collection_id`. The chain check
        (`snapshot.verify_chain`) compares snapshot to snapshot, so one
        snapshot is fine; the NEXT one, written with the new id, would
        raise "collection changes mid-chain".
      - the signed attestations of `hold check` name their witnesses
        `"<collection_id>/<slice>/<n>"` (09 §9.8), so a fresh run
        produces different witness names than the ones already signed.

    Neither blocks a deploy and neither loses anything: `hold check`
    re-runs, and a snapshot chain that begins again is what a new
    identity means.
    """
    out: list[str] = []
    snaps = sorted((shard_tree / "snapshots").glob("*.json")) if shard_tree.is_dir() else []
    real = [p for p in snaps if not p.name.endswith(".sig.json")]
    if real:
        out.append(f"{len(real)} snapshot(s) — the chain restarts, because "
                   f"`verify_chain` refuses a collection that changes mid-chain")
    if (shard_tree / "validation.json").is_file():
        out.append("signed attestations name witnesses "
                   "`<collection_id>/<slice>/<n>` — re-run `hold check`")
    return out
