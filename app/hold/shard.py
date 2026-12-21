"""The SHARD on disk — what a peer fetches and shares.

docs/02-collections.md §2.6 gives the tree; docs/09-formats.md §9.16 fixes
the member names, the roots and the torrents. Pure functions over names and
bytes: nothing here reads a manifest, a cursor or an acknowledgement, all of
which sit BESIDE the SHARD and never travel (07 §7.8).

A collection on disk is a SHARD — *distributed RAG*. The SHARD is the copy:
`<LOUISE_ROOT>/collections/<name>/shard/`, exactly what a peer shares.
"""
from __future__ import annotations

import hashlib
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

from .codex import Codex, CodexError, canonical_json, digest

SHARD_DIR = "shard"

#: The kinds are closed (02 §2.6); `--kinds` takes these names (07 §7.3).
MEMBER_KINDS = ("records", "vectors", "buckets", "index", "relations",
                "bundle", "centres", "calibration", "terms", "seals", "origin",
                # 09 §9.5: the plates of a `record_line` 2 collection, one
                # container per slice, addressed by the record's sha256.
                "figures")

#: Leaves are SHA-256 of consecutive 16 KiB blocks of the file (09 §9.5).
BLOCK = 16 * 1024

#: Every file of a member is one BitTorrent v2 torrent (09 §9.16).
PIECE_LENGTH = 16 * 1024 * 1024

_SEGMENT = r"[A-Za-z0-9=_\-][A-Za-z0-9=_.\-]*"
_SLICE_RE = re.compile(rf"^{_SEGMENT}(/{_SEGMENT})*$")
_SPACE_SHAPED = re.compile(r"^[0-9a-f]{16}$")
_SPACE_RE = _SPACE_SHAPED


class ShardError(CodexError):
    """A name, a path or a member that the format does not allow."""


# --------------------------------------------------------------------------
# names

def check_slice(name: str) -> str:
    """A slice name is one or more path segments (09 §9.3).

    A segment of exactly 16 lowercase hexadecimal characters is refused: it
    is the shape of a `<space>` segment. It was the one collision of 09
    §9.16's table (`index-<slice>` against `index-<space>`) until the text
    index left the member list (2026-10-08); the refusal stays, since a
    slice that reads as a digest is ambiguous in every member name and no
    source needs one.
    """
    if not _SLICE_RE.match(name):
        raise ShardError(f"{name!r} is not a slice name (09 §9.3)")
    for seg in name.split("/"):
        if _SPACE_SHAPED.match(seg):
            raise ShardError(
                f"slice segment {seg!r} is sixteen lowercase hex characters, "
                f"which is the shape of a <space> segment; `index-{name}` "
                f"would collide with a vector index's member name (09 §9.16)")
    return name


def check_space(space: str) -> str:
    """The `<space>` segment: the first 16 hex digits of `space_id` (09 §9.3)."""
    if not _SPACE_RE.match(space):
        raise ShardError(f"{space!r} is not a <space> segment: sixteen "
                        f"lowercase hexadecimal characters")
    return space


def records_member(slice_: str) -> str:
    return f"records-{check_slice(slice_)}"


def relations_member(slice_: str) -> str:
    return f"relations-{check_slice(slice_)}"


def vectors_member(space: str, slice_: str) -> str:
    return f"vectors-{check_space(space)}-{check_slice(slice_)}"


def buckets_member(space: str, index_version: int, group: int) -> str:
    return f"buckets-{check_space(space)}-v{index_version}-g{group:02d}"


def bundle_member(space: str, bundle_id: str) -> str:
    return f"bundle-{check_space(space)}-{_hex(bundle_id)}"


def centres_member(space: str, index_version: int) -> str:
    return f"centres-{check_space(space)}-v{index_version}"


def vector_index_member(space: str) -> str:
    """`vectors/<space>/index.json`: the one `index-` member (09 §9.16)."""
    return f"index-{check_space(space)}"


def calibration_member(set_id: str) -> str:
    return f"calibration-{_segment(set_id)}"


def seals_member(snapshot_id: str) -> str:
    return f"seals-{snapshot_id}"


def origin_member(slice_: str) -> str:
    return f"origin-{check_slice(slice_)}"


TERMS_MEMBER = "terms"
#: the members fetched before an acknowledgement: the terms, and a
#: step-sister's own licence beside her source's (09 §9.13, amended 2026-12-06)
TERMS_MEMBERS = (TERMS_MEMBER, "terms-own")
VALIDATION_MEMBER = "validation"


def _hex(identity: str) -> str:
    return identity.split(":", 1)[1] if ":" in identity else identity


def _segment(identity: str) -> str:
    """09 §9.1: "where a digest names a directory — the `<space>` segment
    under `vectors/`, the `<set>` segment of the calibration member — the
    segment is the first 16 hexadecimal" digits. §9.12's worked example is
    `calibration/6b1a3f0e9c2d4b7f.safetensors`, which is those 16 and not
    the whole digest."""
    return _hex(identity)[:16]


# --------------------------------------------------------------------------
# paths

def shard_dir(collection_dir: Path) -> Path:
    return collection_dir / SHARD_DIR


#: the record parts' suffix per container (09 §9.5 "The file"; the Codex's
#: `slicing.container`, version 9, `codex.container_of`)
PART_SUFFIX = {"jsonl": ".jsonl.zst", "parquet": ".parquet"}


def shard_path(slice_: str, n: int, superseded_by: str | None = None, container: str = "jsonl") -> str:
    """`records/<slice>/NNNNN.jsonl.zst` — `.parquet` for a Parquet
    collection — and `records/<slice>/NNNNN.<snapshot id>.jsonl.zst` for a
    superseded version: a superseded shard keeps its old bytes beside the
    new ones, so every snapshot in the chain stays servable and checkable
    (02 §2.2, 09 §9.5)."""
    check_slice(slice_)
    tail = f".{superseded_by}" if superseded_by else ""
    try:
        suffix = PART_SUFFIX[container]
    except KeyError:
        raise ValueError(f"a record part's container is one of {', '.join(PART_SUFFIX)} (09 §9.5), "
                         f"got {container!r}") from None
    return f"records/{slice_}/{n:05d}{tail}{suffix}"


def relations_path(slice_: str, n: int) -> str:
    """One relations shard beside each record shard of the same slice and
    number (09 §9.14)."""
    check_slice(slice_)
    return f"relations/{slice_}/{n:05d}.jsonl.zst"


def figures_path(slice_: str, n: int) -> str:
    """One figures container beside each record shard of the same slice and
    number (09 §9.5). Named for the SHARD, never for a figure: a figure is
    addressed by hash INSIDE the container, so §9.1's "path segments from
    digests" rule never reaches one."""
    check_slice(slice_)
    return f"figures/{slice_}/{n:05d}.fig.zst"


def index_path(slice_: str, n: int) -> str:
    check_slice(slice_)
    return f"index/{slice_}/{n:05d}"


def snapshot_path(snapshot_id: str) -> str:
    return f"snapshots/{snapshot_id}.json"


def snapshot_sig_path(snapshot_id: str) -> str:
    return f"snapshots/{snapshot_id}.sig.json"


def centres_path(space: str, index_version: int) -> str:
    return f"vectors/{check_space(space)}/centres/v{index_version}.safetensors"


def vector_index_path(space: str) -> str:
    return f"vectors/{check_space(space)}/index.json"


def calibration_paths(set_id: str) -> tuple[str, str]:
    h = _segment(set_id)
    return f"calibration/{h}.safetensors", f"calibration/{h}.sig.json"


def seals_path(snapshot_id: str) -> str:
    return f"seals/{snapshot_id}.json"


def trusted_list_path(digest: str) -> str:
    """`seals/lists/<sha256 hex>.xml`: a trusted list the seals name, by its
    hash, travelling in the seals member (09 §9.16, amended 2026-10-08)."""
    return f"seals/lists/{_hex(digest)}.xml"


CODEX_PATH = "codex.json"
TERMS_PATH = "LICENSE-TERMS"
#: a step-sister's own licence, ODbL 1.0, beside her source's terms in
#: `LICENSE-TERMS` (09 §9.13, amended 2026-12-06; absent on every other
#: collection)
TERMS_OWN_PATH = "LICENSE-TERMS-OWN"
VALIDATION_PATH = "validation.json"


def terms_members(codex: Codex) -> tuple[tuple[str, str | None], ...]:
    """THE terms members a Codex names, `(path, "sha256:<hex>" or None)` in
    order (09 §9.13): `LICENSE-TERMS` pinned by `license.terms_sha256`; a
    step-sister's two texts, `LICENSE-TERMS` (her source's) and
    `LICENSE-TERMS-OWN` (her own, ODbL 1.0), each pinned by its entry of
    `license.terms`, her `terms_sha256` being the hash over both. A None pin
    is a green text: no member. Every reader of the terms members — create,
    `ack`, `check`'s `license`, the snapshot's `files`, the fetch before an
    acknowledgement — asks this, so a step-sister is never judged by one
    hash meant for two texts."""
    terms = getattr(codex.license, "terms", None)
    if terms:
        pins = {t["of"]: t["sha256"] for t in terms}
        return ((TERMS_PATH, pins.get("source")), (TERMS_OWN_PATH, pins.get("own")))
    return ((TERMS_PATH, codex.license.terms_sha256),)


# --------------------------------------------------------------------------
# what may be fetched before the acknowledgement

# Exactly these, for a yellow- or red-class collection, until the
# acknowledgement of 04 §4.4 is recorded (02 §2.6, 07 §7.3, 09 §9.13).
# `validation.json` is NOT among them: it is the Codex's own `validation`
# block written out, so a peer holding `codex.json` already has its bytes.
def fetchable_before_ack(codex: Codex) -> tuple[str, ...]:
    """A green collection has no terms to acknowledge and nothing is
    withheld; every other class is held, until the ack exists, to its Codex,
    its snapshots and the terms members it names (`terms_members`: a
    step-sister's own text too) — invariant 9, however the data arrived."""
    if codex.license.cls == "green":
        return ()          # nothing is gated
    return (CODEX_PATH, "snapshots/*", *(path for path, _pin in terms_members(codex)))


def gated_before_ack(codex: Codex, path: str) -> bool:
    if codex.license.cls == "green":
        return False
    if path == CODEX_PATH or path in (p for p, _pin in terms_members(codex)):
        return False
    return not path.startswith("snapshots/")


# --------------------------------------------------------------------------
# roots

def pieces_root(data: bytes) -> str:
    """The BitTorrent v2 pieces root of a file (BEP 52; 09 §9.5).

    Leaves are SHA-256 of consecutive 16 KiB blocks, the last block as long
    as it is; the leaf count is padded to the next power of two with leaves
    of 32 zero bytes; each parent is SHA-256 of its two children
    concatenated; a file of at most one block has its single leaf as root.

    Implemented here rather than taken from libtorrent because `roots` is a
    check (03 §3.2): a peer must be able to say what a file's root should be
    without a torrent session, and without trusting one.
    """
    leaves = [hashlib.sha256(data[i:i + BLOCK]).digest()
              for i in range(0, len(data), BLOCK)] or [hashlib.sha256(b"").digest()]
    if len(leaves) == 1:
        return "sha256:" + leaves[0].hex()
    width = 1
    while width < len(leaves):
        width *= 2
    leaves += [bytes(32)] * (width - len(leaves))
    while len(leaves) > 1:
        leaves = [hashlib.sha256(leaves[i] + leaves[i + 1]).digest()
                  for i in range(0, len(leaves), 2)]
    return "sha256:" + leaves[0].hex()


def pieces_root_of(path: Path) -> str:
    """`pieces_root` of a file, read a block at a time: the same root, in
    memory bounded by the tree's height rather than by the file — a torrent
    file is checked on disk before it is moved into place (2026-10-08), and
    those run to tens of GB. Leaves are folded as they come (a stack of
    complete subtrees); the padding to the next power of two is folded
    from precomputed all-zero subtrees, never leaf by leaf."""
    size = Path(path).stat().st_size
    if size <= BLOCK:
        return pieces_root(Path(path).read_bytes())
    leaves = -(-size // BLOCK)
    height = (leaves - 1).bit_length()          # width = 2 ** height
    zero = [bytes(32)]
    for _ in range(height):
        zero.append(hashlib.sha256(zero[-1] + zero[-1]).digest())
    stack: list[tuple[int, bytes]] = []

    def push(level: int, h: bytes) -> None:
        while stack and stack[-1][0] == level:
            h = hashlib.sha256(stack.pop()[1] + h).digest()
            level += 1
        stack.append((level, h))

    with open(path, "rb") as f:
        for _ in range(leaves):
            push(0, hashlib.sha256(f.read(BLOCK)).digest())
    while not (len(stack) == 1 and stack[0][0] == height):
        push(stack[-1][0], zero[stack[-1][0]])
    return "sha256:" + stack[0][1].hex()


@dataclass(frozen=True)
class MemberFile:
    path: str          # SHARD-relative
    root: str          # sha256:…
    bytes: int

    def to_list(self) -> list:
        return [self.path, self.root, self.bytes]


def member_root(files: Sequence[MemberFile]) -> str:
    """A member of one file has that file's pieces root as its root; a member
    of several has `H` over the canonical JSON of `[[path, root, bytes], …]`
    in path byte order (09 §9.16)."""
    if not files:
        raise ShardError("a member has at least one file")
    if len(files) == 1:
        return files[0].root
    ordered = sorted(files, key=lambda f: f.path.encode("utf-8"))
    return digest(canonical_json([f.to_list() for f in ordered]))


def member_files(shard_tree: Path, paths: Iterable[str]) -> tuple[MemberFile, ...]:
    out = []
    for p in paths:
        f = shard_tree / p
        if not f.is_file():
            raise ShardError(f"{p}: not in the SHARD at {shard_tree}")
        out.append(MemberFile(p, *file_root(f)))
    return tuple(out)


def file_root(path: Path) -> tuple[str, int]:
    """(pieces root, bytes) of a file ON DISK, never read whole: THE way
    RAGE fingerprints a member file (operator, 2026-12-11: "This snapshot fix
    must be integrated in RAGE"). The Met's figures containers run to 53 GB;
    `read_bytes` + `pieces_root` killed its snapshot at a 16 GiB cap. Every
    root of a file under a SHARD goes through here; `pieces_root(bytes)`
    stays for bytes already in memory (tests/hold/test_file_roots_streamed.py
    keeps it so)."""
    p = Path(path)
    return pieces_root_of(p), p.stat().st_size


# --------------------------------------------------------------------------
# torrents

def info_dict(member: str, file: MemberFile) -> dict:
    """The info dictionary of one file's torrent (09 §9.16), as a mapping
    ready to bencode. It contains exactly these keys, so the infohash is a
    function of the file's path, size and root alone and two honest
    publishers produce one infohash: no `private`, no `creation date`, no
    `created by`, no trackers inside `info`.
    """
    segments = file.path.split("/")
    tree: dict = {"": {"length": file.bytes,
                       "pieces root": bytes.fromhex(_hex(file.root))}}
    for seg in reversed(segments):
        tree = {seg: tree}
    return {"meta version": 2, "name": member,
            "piece length": PIECE_LENGTH, "file tree": tree}


# --------------------------------------------------------------------------
# the tree

#: Every directory the format defines, in the order 02 §2.6 lists them.
TREE = ("snapshots", "calibration", "seals", "records", "relations",
        "vectors")


def scaffold(shard_tree: Path) -> Path:
    """Make the SHARD's directories. Files arrive with the steps that write
    them; a directory that stays empty is not a member and is not served."""
    shard_tree.mkdir(parents=True, exist_ok=True)
    for d in TREE:
        (shard_tree / d).mkdir(exist_ok=True)
    return shard_tree


def superseded_name(target: Path, snapshot_id: str) -> Path:
    """`NNNNN.<snapshot id>.jsonl.zst` (or `.fig.zst`) beside `target`:
    02 §2.3's name for a version a re-issue replaced."""
    stem, dot, rest = target.name.partition(".")
    return target.with_name(f"{stem}.{snapshot_id}{dot}{rest}")


def last_listing(shard_dir: Path, rel: str, other_than: str | None = None) -> tuple[str, str, int] | None:
    """(snapshot id, root, bytes) of the newest snapshot held in `shard_dir`
    that lists `rel` under a root other than `other_than` — the version the
    SHARD holds at that path before the new one arrives — or None. A fetcher
    holds the NEW snapshot before its parts arrive, so the newest listing is
    the incoming version's own and is skipped.

    EACH SNAPSHOT'S LISTING IS BUILT ONCE (München, 2026-12-09: wikipedia's
    2026-11 update promoted ~46 parts a minute for 4.7 h at 96 % of a core,
    every promotion loading the 1.32 GB 2026-10.json again — a per-part cost
    that scaled with the snapshot). `_listing` keeps {path: [(root, bytes)]}
    per file, so a promotion is a dict lookup per held snapshot."""
    d = Path(shard_dir) / "snapshots"
    ids = sorted((p.stem for p in d.glob("*.json") if not p.name.endswith(".sig.json")),
                 reverse=True) if d.is_dir() else []
    for sid in ids:
        listing = _listing(d / f"{sid}.json")
        if listing is None:
            continue                                        # skip one unreadable file
        for root, size in listing.get(rel, ()):
            if root != other_than:
                return sid, root, size
    return None


#: snapshot file -> (its identity, {path: [(root, bytes)] in listing order});
#: a few files, the newest kept
_LISTINGS: "dict[str, tuple[tuple, dict[str, list[tuple[str, int]]]]]" = {}
_LISTINGS_MAX = 8
_listings_lock = threading.Lock()


def _listing(path: Path) -> "dict[str, list[tuple[str, int]]] | None":
    """Every path a snapshot file lists, with its roots and sizes, in the
    order `last_listing` read them (shards, relations, figures). Keyed by the
    file's full stat (inode, size, mtime_ns, ctime_ns): a snapshot is written
    once under its id and never edited, so the key only says WHEN to read
    again — a cache of something derived (CLAUDE.md, the content rule), and
    a file replaced under its name has another inode. None where it does not
    load."""
    from . import snapshot as sn
    try:
        st = path.stat()
    except OSError:
        return None
    ident = (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    key = str(path)
    with _listings_lock:
        hit = _LISTINGS.get(key)
    if hit is not None and hit[0] == ident:
        return hit[1]
    try:
        snap = sn.load(path)
    except Exception:                                       # noqa: BLE001 — the caller skips it
        return None
    out: dict[str, list[tuple[str, int]]] = {}
    for e in (*snap.shards, *snap.relations, *snap.figures):
        out.setdefault(e.path, []).append((e.root, int(e.bytes)))
    with _listings_lock:
        _LISTINGS[key] = (ident, out)
        while len(_LISTINGS) > _LISTINGS_MAX:
            _LISTINGS.pop(next(iter(_LISTINGS)))
    return out


_origin_versions: dict[tuple[str, int], str] = {}


def origin_versions_of(shard_dir: Path) -> str:
    """This SHARD's origin's `origin_versions` (06 §6.2), read from the
    Codex's `plugin` (`shard/codex.json`), cached on the file's path and
    mtime. A SHARD with no Codex, or a plugin this node does not register
    (annotations), keeps — `history`, the default."""
    from app.plugins import base
    codex = Path(shard_dir) / "codex.json"
    try:
        stamp = (str(codex), codex.stat().st_mtime_ns)
    except OSError:
        return base.ORIGIN_HISTORY
    got = _origin_versions.get(stamp)
    if got is None:
        plugin = _plugin_named(_codex_plugin(codex))
        got = base.ORIGIN_HISTORY if plugin is None else base.origin_versions(plugin)
        _origin_versions[stamp] = got
    return got


def _codex_plugin(codex: Path) -> str | None:
    import json
    try:
        return json.loads(codex.read_bytes()).get("plugin")
    except (OSError, ValueError, AttributeError):
        return None


def _plugin_named(name: str | None):
    if not name:
        return None
    try:
        from app.engines.collections import PLUGIN_REGISTRY
        return PLUGIN_REGISTRY.get(name)
    except (ImportError, AttributeError):
        return None


def origin_keeps_history(shard_dir: Path) -> bool:
    """Does this SHARD's origin keep earlier versions (06 §6.2's
    `origin_versions`)? `history`, and `history-until-baseline` within its
    period: a superseded version is kept at promotion under both, and the
    second drops it at the rollover (`drop_past_period`)."""
    from app.plugins import base
    return origin_versions_of(shard_dir) != base.ORIGIN_REPLACES


# --------------------------------------------------------------------------
# `history-until-baseline` (06 §6.2, amended 2026-11-07, operator: C)

#: a record line's `origin`, as 09 §9.5's fixed key order writes it: the key
#: after `extra` and before `content_hash`, so the match is the top-level
#: key, never one inside `extra` (a quote inside a string value is escaped)
_ORIGIN_IN_LINE = re.compile(rb',"origin":"((?:[^"\\]|\\.)*)","content_hash":')


def _origins(path: Path):
    """Each record's `origin` of a part, in record order, frame by frame —
    the column alone from a Parquet part."""
    import json
    from app.pack import records as pack_records
    if pack_records.is_parquet(path):
        pf = pack_records._parquet_file(path)
        for g in range(pf.metadata.num_row_groups):
            yield from pf.read_row_group(g, columns=["origin"]).column("origin").to_pylist()
        return
    index = pack_records.read_index(path)
    search = _ORIGIN_IN_LINE.search
    for k in range(len(index.frames)):
        for line in pack_records.read_frame(path, index, k):
            m = search(line)
            # a line whose origin is not a string (null) yields None: unknown
            yield json.loads(b'"' + m.group(1) + b'"') if m else None


def first_period(path: Path, period_of) -> int | None:
    """The period of a part's FIRST record's origin, or None."""
    for origin in _origins(path):
        return period_of(origin) if origin is not None else None
    return None


def names_a_period_from(path: Path, period_of, period: int) -> bool:
    """Does any record of the part name `period` or a later one — or an
    origin whose period the plugin cannot give (kept: unknown is never
    dropped)? Stops at the first such record: a version of the current
    period answers at its first line."""
    for origin in _origins(path):
        p = period_of(origin) if origin is not None else None
        if p is None or p >= period:
            return True
    return False


def superseded_versions(target: Path) -> list[tuple[str, Path]]:
    """(snapshot id, path) of every superseded version held beside the part
    at `target` (`NNNNN.<snapshot id>.<suffix>`), newest first."""
    stem, dot, rest = target.name.partition(".")
    out = []
    for p in target.parent.glob(f"{stem}.*{dot}{rest}"):
        sid = p.name[len(stem) + 1:len(p.name) - len(dot + rest)]
        if sid and "." not in sid:
            out.append((sid, p))
    return sorted(out, reverse=True)


def companions(shard_dir: Path, record_rel: str, snapshot_id: str) -> list[Path]:
    """The relations part and figures container of the same slice and number
    as the record part at `record_rel`, under their superseded names for
    `snapshot_id`: re-issued exactly with it (09 §9.5, §9.14), kept and
    dropped with it."""
    parts = Path(record_rel).parts
    if len(parts) != 3 or parts[0] != "records":
        return []
    slice_, n = parts[1], int(parts[2].split(".")[0])
    return [superseded_name(Path(shard_dir) / rel, snapshot_id)
            for rel in (relations_path(slice_, n), figures_path(slice_, n))]


def drop_past_period(target: Path, shard_dir: Path, period_of) -> list[Path]:
    """`history-until-baseline` at one record part (06 §6.2, amended
    2026-11-07, operator: C). The origin keeps a period's units — PubMed's
    baseline year: the baseline and every update file numbered on from it —
    until its next period begins, and removes them then (NLM empties both
    directories when it publishes the new baseline). So a superseded version
    every record of which names an EARLIER period than the part's current
    version can no longer be checked against the origin, and is dropped with
    its companions; any other is kept (01 promise 7, 02 §2.3).

    The current version is never touched, and neither is a version with one
    record of the current period or later, one the plugin cannot place, or
    one that cannot be read (nor anything beside a current version that
    cannot) — a promotion never fails for this rule.
    The current period is read from the current version's first record: a
    lower bound of its newest, so the rule errs only towards keeping.
    Idempotent (a dropped version is gone, a kept one is judged the same
    again), and a stop between two unlinks leaves the rest for the next call.
    The paths dropped."""
    target, shard_dir = Path(target), Path(shard_dir)
    if not target.is_file():
        return []
    try:
        current = first_period(target, period_of)
    except Exception:                       # noqa: BLE001 — a part it cannot read: nothing judged
        return []
    if current is None:
        return []
    dropped: list[Path] = []
    rel = target.relative_to(shard_dir).as_posix()
    for sid, version in superseded_versions(target):
        try:
            if names_a_period_from(version, period_of, current):
                continue
        except Exception:                   # noqa: BLE001 — unreadable: kept, never judged
            continue
        for p in (version, *companions(shard_dir, rel, sid)):
            if p.is_file():
                p.unlink()
                dropped.append(p)
    return dropped


def period_rule(shard_dir: Path):
    """The plugin's `origin_period` where this SHARD's origin keeps its
    history until its next period (`history-until-baseline`), else None."""
    from app.plugins import base
    if origin_versions_of(shard_dir) != base.ORIGIN_HISTORY_UNTIL_BASELINE:
        return None
    plugin = _plugin_named(_codex_plugin(Path(shard_dir) / "codex.json"))
    fn = getattr(plugin, "origin_period", None)
    return fn if callable(fn) else None


def _companion_of_held_version(target: Path, shard_dir: Path, sid: str) -> bool:
    """A relations part or figures container about to be superseded on a
    peer: is the record part version of the same snapshot held — under its
    superseded name, or still current at its path (the snapshot's size)? A
    companion is kept beside it and judged with it; without it, it serves no
    snapshot, and the period that judged its record version went with it."""
    parts = target.relative_to(shard_dir).parts
    if len(parts) != 3 or parts[0] not in ("relations", "figures"):
        return True
    from . import snapshot as sn
    n = int(parts[2].split(".")[0])
    try:
        snap = sn.load(shard_dir / "snapshots" / f"{sid}.json")
    except Exception:                                   # noqa: BLE001 — unreadable: keep
        return True
    for e in snap.shards:
        if e.slice == parts[1] and e.n == n:
            record = shard_dir / e.path
            return superseded_name(record, sid).is_file() or (
                record.is_file() and record.stat().st_size == int(e.bytes))
    return True


def keep_superseded(target: Path, shard_dir: Path | None, new_root: str, *,
                    until_next_snapshot: bool = False) -> Path | None:
    """Before a new version (`new_root`) replaces `target`: when the newest
    held snapshot listing that path names other bytes, and the file there is
    that version (its size), rename it to its superseded name and keep it
    (02 §2.3: "the version it supersedes is renamed with the id of the last
    snapshot that listed it and kept, so an old snapshot can still be served
    and checked") — where the origin keeps its history. Where it replaces
    in place (`origin_keeps_history`), the old version can no longer be
    checked against the source and is replaced (01 promise 7). Bytes no
    snapshot lists are nobody's version and are replaced. The old version's root comes from the snapshot, never from
    hashing the file: a monthly rebuild promotes every part and plate
    container, and re-reading them all (gutenberg: ~95 GB) per promotion
    would be the cost of the rule. The moved path, or None.

    Until 2026-10-12 nothing did this: the name existed
    (`shard_path(..., superseded_by=)`) and every promotion overwrote, on
    the producer and on every peer that fetched.

    `until_next_snapshot` — the PRODUCER's build: where the origin replaces
    in place the version is kept too, until the next snapshot is frozen
    (`snapshot.drop_replaced` removes it then). That snapshot's delta is
    computed against it, and until then it is still the newest snapshot's
    part. Overwritten at promotion, the delta read the NEW bytes at the old
    path and every later snapshot said nothing changed (found 2026-10-28)."""
    if shard_dir is None or not target.is_file():
        return None
    if not until_next_snapshot and not origin_keeps_history(Path(shard_dir)):
        return None                       # 02 §2.3: the origin replaces in place
    listed = last_listing(shard_dir, target.relative_to(shard_dir).as_posix(), other_than=new_root)
    if listed is None:
        return None                       # no other version listed: nothing to keep
    sid, old_root, old_bytes = listed
    if target.stat().st_size != old_bytes:
        return None                       # not that snapshotted version
    if not until_next_snapshot and period_rule(Path(shard_dir)) is not None \
            and not _companion_of_held_version(target, Path(shard_dir), sid):
        return None                       # its record version is gone: so is it
    dest = superseded_name(target, sid)
    if dest.exists():
        return dest
    target.replace(dest)
    return dest


def promote(src: Path, target: Path, *, shard_dir: Path | None = None,
            new_root: str | None = None, until_next_snapshot: bool = False,
            root_verified: bool = False) -> None:
    """Move one finished file into the SHARD; `target` only ever appears
    whole. With `shard_dir`, a different version already at `target` that a
    held snapshot lists is kept under its superseded name first
    (`keep_superseded`).

    A rename where `src` and `target` share a filesystem. Where they do not
    — the SHARD's bytes on other storage, mounted at `shard/` as `origin/`'s
    are (07 §7.8), while a build stages under `state/` — a rename cannot
    cross, so the bytes are copied to a hidden name beside `target`, synced,
    and renamed over it: the same all-or-nothing, as one sequential write.
    A failed copy removes its temporary and leaves `src` where it was.

    HELD ONCE (B1, app/hold/part_store.py): with `shard_dir` whose tree
    reaches the node's store, every part is held there, named by its pieces
    root, and `target` is a link to it — the bytes a sister holds already,
    or this file renamed in. The root is `new_root` where `root_verified`
    says the caller computed it from these very bytes (a fetched part,
    `holdings.promote`), else computed here from the bytes in place. Every
    part a link is what keys the record caches on content
    (app/pack/records.py `content_key`). A path is always REPLACED, never
    written through: a stored file behind a link never changes."""
    from . import part_store
    stored = (shard_dir is not None and part_store.is_part_name(Path(target).name)
              and part_store.reachable(Path(shard_dir)))
    root = new_root if (new_root and root_verified) else None
    if shard_dir is not None and Path(target).is_file():
        if root is None and new_root is None:
            root = pieces_root_of(Path(src))
        keep_superseded(Path(target), Path(shard_dir), new_root if new_root is not None else root,
                        until_next_snapshot=until_next_snapshot)
    if not (stored and root and part_store.place_new(Path(src), Path(target), Path(shard_dir), root)):
        renamed = _move(src, target)
        if stored:
            # the bytes in place hashed, unless a rename kept the ones `root` was read from
            part_store.store(Path(target), Path(shard_dir), hashed=root if (root and renamed) else None)
    # A PEER's promotion under `history-until-baseline`: the record part's
    # versions of a period the origin no longer keeps go now. The producer's
    # build keeps them until its snapshot is frozen (`until_next_snapshot`:
    # the delta reads the previous one), and the freeze drops them
    # (snapshot.drop_past_baseline)
    if shard_dir is not None and not until_next_snapshot:
        rule = period_rule(Path(shard_dir))
        if rule is not None and Path(target).relative_to(Path(shard_dir)).parts[0] == "records":
            drop_past_period(Path(target), Path(shard_dir), rule)


def _move(src: Path, target: Path) -> bool:
    """`src` onto `target`, whole (`promote`): True for a rename, False for
    a copy across filesystems."""
    import errno
    import os
    import shutil
    try:
        os.replace(src, target)
        return True
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
    tmp = target.with_name(f".{target.name}.promote")
    try:
        with open(src, "rb") as r, open(tmp, "wb") as w:
            shutil.copyfileobj(r, w, 16 << 20)
            w.flush()
            os.fsync(w.fileno())
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    Path(src).unlink()
    return False


def is_member_file(path: str, snapshot_files: Iterable[str],
                   shard_paths: Iterable[str]) -> bool:
    """A file that is neither in the snapshot's `files` nor named by a
    `shards` entry is not a member and is not served (09 §9.4)."""
    return path in set(snapshot_files) or path in set(shard_paths)
