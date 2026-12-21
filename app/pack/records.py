"""Record shards — pack-format.md §3.

One shard = JSON Lines, one record per line, UTF-8, keys in RECORD_KEYS
order, compressed as INDEPENDENT zstd frames of FRAME_RECORDS records so
that one record costs one frame (measured 1.0 ms), followed by a zstd
SKIPPABLE frame holding the frame table and the uid index. Standard zstd
tooling ignores skippable frames, so

    zstd -d shard.jsonl.zst | less

is the whole inspection, and no dependency beyond pyarrow's bundled zstd
codec is needed to read or write one.

Layout of the trailing skippable frame (all integers little-endian):

    magic u32 = 0x184D2A5E   size u32   payload[size]
    payload = TAG (16 bytes) | raw_len u32 | zstd(json index) | frame_len u32 | FOOTER (4 bytes)

The reader takes the last 8 bytes (frame_len + FOOTER), seeks back
frame_len bytes to the payload start, and decodes the index. The index:

    {"records": N, "frames": [[offset, csize, rsize, n, first_uid], ...],
     "uids": {uid: [frame, line], ...}}

Frame offsets are absolute in the file, so a frame is one pread.

THE OTHER CONTAINER (09 §9.5 "The file (B): Parquet", operator 2026-10-20;
docs/notes/wiki-gutenberg-amendments.md A-K4). A part whose path ends in
`.parquet` is one Parquet file: one row per record in record order, one
STRING column per key of the record line in the line's key order — a
scalar (`uid`, `title`, `date`, …) as the string or null, a nested value
(`creators`, `subjects`, `keys`, `sections`, `extra`, `figures`) as its
compact JSON text — so that the §9.5 LINE is a pure function of the row
(`line_of_row`, byte for byte `canonical_line`); zstd columns, row groups
of FRAME_RECORDS, no statistics, the record and chunk counts in the
schema metadata. The row group is the frame: `read_index` lists them as
`[group, 0, 0, n, first_uid]` with the uid map built from the `uid`
column, `read_frame` renders a row group's lines, and everything above
them — `iter_records`, `read_record`, the caches, `dump_jsonl` — reads
either container unchanged. `records_root` is over the records'
`content_hash` values and so the same for both; `root` is the file's.
The container is the Codex's to say (`slicing.container`, Codex version
9) and the path's suffix to tell.
"""
import hashlib
import io
import json
import os
import re
import struct
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, Sequence

import pyarrow as pa

from app.engines import backend
from app.format import single_flight
from app.engines.backend import read_cache

FRAME_RECORDS = 1000
ZSTD_LEVEL = 9
SKIPPABLE_MAGIC = 0x184D2A5E
TAG = b"LOUISE-PACK-IDX1"          # 16 bytes
FOOTER = b"LPK1"
SUFFIX = ".jsonl.zst"
#: the Parquet container's suffix (09 §9.5 "The file (B)")
PARQUET_SUFFIX = ".parquet"
#: the record line's nested values: JSON text in their column
NESTED_KEYS = frozenset({"creators", "subjects", "keys", "sections", "extra", "figures", "origin_gaps"})
#: the schema metadata a Parquet part carries (the JSONL index's counts)
_META_RECORDS, _META_CHUNKS = b"louise.records", b"louise.chunks"
#: who compresses a part's bytes: the zstd pyarrow bundles (statically
#: linked, its own version not exported), so the wheel's version names it.
#: A snapshot's part entry carries it (09 §9.4 `writer`): a peer rebuilding
#: a part from a patch matches the root for certain only under the same one.
WRITER = f"pyarrow {pa.__version__}"

# The record's keys, in the order they are written (a fixed order is what
# makes two writers produce byte-identical lines for the same record).
#: `origin` landed 2026-09-10, by operator decision, and it is 09 §9.5's
#: order: after `extra`, before the two hashes. It is HALF OF INVARIANT 11
#: — `origin_hash` is the hash of the origin unit and `origin` locates
#: that unit — and without it a peer that RECEIVED a shard could never
#: re-fetch its source, which is what 03 §3.4 and two rows of §3.6's level
#: table rest on. Adding it changes each line's bytes and so each shard
#: file's transport root; it changes NO `records_root` (over `content_hash`
#: values), no `chunks_root`, no chunk id and no vector.
#:
#: `layer` and `chunks` ARE GONE, 2026-09-12. They were in NEITHER §9.5's
#: table nor 03 §3.2 — which says the layer is derived "from the Codex's
#: rules, never reading it from the record, which carries none" — and
#: §9.5 admits "exactly these keys", so a line carrying two more was not a
#: compliant line. They stayed for the legacy pack verifier; that verifier
#: reads them with `.get(...) or 0`, which is the right answer for a
#: single-layer collection and is now what it gets.
#:
#: They are still PUT on the in-memory record by `pack/build.py`, and
#: `write_shard` still totals a shard's chunks from there — `canonical_line`
#: takes only the keys below and ignores the rest, so nothing internal had
#: to move to stop publishing them.
RECORD_KEYS = ("uid", "native_id", "lang", "title", "creators", "date",
               "subjects", "keys", "sections", "extra",
               "origin", "content_hash", "origin_hash")

#: 09 §9.5's OTHER shape. A line has no version field of its own: its shape
#: is its Codex's `record_line`, 1 without `figures` and 2 with it, and the
#: key sits between `sections` and `extra` because that is where the table
#: puts it. A collection whose records gain plates is a NEW collection (02
#: §2.7) — `record_line` is inside `collection_id` — so a shard never
#: mixes the two, and the writer takes the line as an argument rather than
#: sniffing a record for a `figures` key: a record_line-2 book with no
#: plates carries `"figures": []` and must still be written as shape 2.
RECORD_KEYS_2 = tuple(
    k for key in RECORD_KEYS
    for k in ((key, "figures") if key == "sections" else (key,)))

#: 09 §9.5's THIRD shape (2026-11-28): line 2 with `origin_gaps` — what the
#: origin did not give for the record — before `origin`, where the table
#: puts it. `[]` on a record given whole, never null.
RECORD_KEYS_3 = tuple(
    k for key in RECORD_KEYS_2
    for k in (("origin_gaps", key) if key == "origin" else (key,)))

RECORD_KEYS_BY_LINE = {1: RECORD_KEYS, 2: RECORD_KEYS_2, 3: RECORD_KEYS_3}

#: a gap's `why` (09 §9.5 `origin_gaps`): the part absent at the origin, served
#: unreadable, or holding another entity's bytes ("another's: <its key>")
#: 09 §9.5's `why`s: "unplaced" (operator, 2026-11-28: "if there is no mark
#: there is no mark, consider the article degraded"): a part the origin gives
#: and its text places nowhere — an image no marker stands for
#: 09 §9.5 `origin_gaps` `why` (with "another's: <key>"): "not-admitted" added
#: 2026-12-11 with the spec (the Louvre's withheld pictures) and missed here
#: until 2026-12-12, when every Louvre record holding one was skipped
GAP_WHYS = ("absent", "unreadable", "unplaced", "not-admitted")
GAP_ANOTHERS = "another's: "


def origin_gaps(value) -> list[dict]:
    """`value` as 09 §9.5's `origin_gaps`: a list of `{"part", "why"}`, each
    part named once, sorted by its bytes; `[]` for None. ShardFormatError for
    any other shape: a gap the format cannot say is never written."""
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise ShardFormatError(f"origin_gaps is a list of {{part, why}} (09 §9.5), got {value!r}")
    out: dict[str, str] = {}
    for g in value:
        if not isinstance(g, dict) or set(g) != {"part", "why"}:
            raise ShardFormatError(f"origin_gaps: an entry is {{part, why}} (09 §9.5), got {g!r}")
        part, why = g["part"], g["why"]
        if not isinstance(part, str) or not part or not isinstance(why, str) or not (
                why in GAP_WHYS or (why.startswith(GAP_ANOTHERS) and len(why) > len(GAP_ANOTHERS))):
            raise ShardFormatError(f"origin_gaps: part is a name, why is absent | unreadable | unplaced | "
                                   f"not-admitted | another's: <key> (09 §9.5), got {g!r}")
        if part in out:
            raise ShardFormatError(f"origin_gaps: {part!r} named twice (09 §9.5)")
        out[part] = why
    return [{"part": p, "why": out[p]} for p in sorted(out, key=lambda s: s.encode("utf-8"))]


class ShardFormatError(RuntimeError):
    """The file is not a record shard this reader understands."""


@dataclass(frozen=True)
class ShardInfo:
    path: Path
    records: int
    chunks: int
    bytes: int
    sha256: str
    first_uid: str | None
    last_uid: str | None
    id_min: int | None
    id_max: int | None


def _codec(level: int | None = None):
    return pa.Codec("zstd", compression_level=level) if level else pa.Codec("zstd")


def keys_for_line(record_line: int) -> tuple[str, ...]:
    try:
        return RECORD_KEYS_BY_LINE[int(record_line)]
    except (KeyError, TypeError, ValueError):
        raise ShardFormatError(
            f"record_line is 1, 2 or 3 (09 §9.5), got {record_line!r}") from None


def is_parquet(path) -> bool:
    """Which container a part's path names (09 §9.5)."""
    return str(path).endswith(PARQUET_SUFFIX)


def _ordered(record: dict, record_line: int) -> dict:
    keys = keys_for_line(record_line)
    ordered = {k: record.get(k) for k in keys}
    if int(record_line) >= 2 and ordered["figures"] is None:
        # `[]` when it has none, never null: §9.5 makes the key required in
        # shape 2, and a reader distinguishing "no plates" from "the writer
        # forgot" is a distinction the format does not offer.
        ordered["figures"] = []
    if int(record_line) >= 3:
        # the same for the gaps (09 §9.5, line 3): `[]` when whole, and always
        # in the one shape and order the format says
        ordered["origin_gaps"] = origin_gaps(ordered["origin_gaps"])
    return ordered


def canonical_line(record: dict, *, record_line: int = 1) -> bytes:
    """The record as one JSON line: the shape's key order, compact, UTF-8.

    `record_line` defaults to 1 — the shape every collection that predates
    the figures amendment writes, and the one a caller that has no Codex to
    hand (a test fixture, `dev migrate pack`) means.
    """
    ordered = _ordered(record, record_line)
    return json.dumps(ordered, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"


def _cell(key: str, value) -> str | None:
    """A record value as its Parquet cell: nested values as the JSON text
    the line writes for them, scalars as the string or null."""
    if key in NESTED_KEYS:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if value is None:
        return None
    if not isinstance(value, str):
        raise ShardFormatError(f"{key}: a record line's scalar is a string or null (09 §9.5), "
                               f"got {type(value).__name__} {value!r}")
    return value


def line_of_row(keys: Sequence[str], row: dict) -> bytes:
    """09 §9.5's line from a Parquet row — the bytes `canonical_line` writes
    for the record, without the newline (as `read_frame` returns lines)."""
    parts = []
    for k in keys:
        v = row[k]
        frag = v if k in NESTED_KEYS else json.dumps(v, ensure_ascii=False)
        parts.append(json.dumps(k) + ":" + frag)
    return ("{" + ",".join(parts) + "}").encode("utf-8")


def content_hash(title: str, sections: list) -> str:
    """BLAKE2b-128 of the CANONICAL text — the fields the chunker sees, in
    a fixed encoding. Same hash → same chunks → same vectors, whatever the
    origin's version fields say (pack-format.md §6)."""
    blob = json.dumps([title or "", [[n or "", b or ""] for n, b in sections]],
                      ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.blake2b(blob, digest_size=16).hexdigest()


def write_shard(path: Path, records: Iterable[dict], *, level: int = ZSTD_LEVEL,
                frame_records: int = FRAME_RECORDS,
                record_line: int = 1, lines: Iterable[bytes | memoryview] | None = None) -> ShardInfo:
    """Write `records` (dicts with RECORD_KEYS) as one shard, atomically
    (tmp + rename). Records are written in the order given. A path ending
    in `.parquet` is written in the other container (09 §9.5 "The file (B)").

    `record_line` comes from the collection's Codex and is 1 or 2 (09
    §9.5); it is the SHARD's, not the record's, so every line in a file is
    the same shape.

    `lines`: each record's `canonical_line`, already encoded (by the build's
    pool, `pack.build.with_line`), in the records' order — any bytes-like,
    taken one at a time (a writer streams them, `pack.build._lines_streamed`);
    None encodes them here. A Parquet part encodes its own cells and ignores
    them.
    """
    keys_for_line(record_line)          # refuse a bad line before any bytes
    path = Path(path)
    if is_parquet(path):
        return _write_parquet(path, records, level=level, row_group=frame_records, record_line=record_line)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    codec = _codec(level)
    frames: list[list] = []
    uids: dict[str, list[int]] = {}
    n_records = n_chunks = 0
    first_uid = last_uid = None
    id_min = id_max = None
    sha = hashlib.sha256()

    def flush(buf: list[bytes], f) -> None:
        nonlocal n_records
        if not buf:
            return
        raw = b"".join(buf)
        comp = bytes(codec.compress(raw))
        offset = f.tell()
        f.write(comp)
        sha.update(comp)
        frames.append([offset, len(comp), len(raw), len(buf), first_in_frame[0]])
        buf.clear()

    try:
        with open(tmp, "wb") as f:
            buf: list[bytes] = []
            first_in_frame = [None]
            given = iter(lines) if lines is not None else None
            for record in records:
                uid = record["uid"]
                if uid in uids:
                    raise ShardFormatError(f"duplicate uid in shard: {uid}")
                if not buf:
                    first_in_frame[0] = uid
                uids[uid] = [len(frames), len(buf)]
                buf.append(next(given) if given is not None else canonical_line(record, record_line=record_line))
                n_records += 1
                n_chunks += int(record.get("chunks") or 0)
                first_uid = first_uid or uid
                last_uid = uid
                try:
                    nid = int(record.get("native_id"))
                    id_min = nid if id_min is None else min(id_min, nid)
                    id_max = nid if id_max is None else max(id_max, nid)
                except (TypeError, ValueError):
                    pass
                if len(buf) >= frame_records:
                    flush(buf, f)
            flush(buf, f)
            index = {"records": n_records, "chunks": n_chunks, "frames": frames, "uids": uids}
            raw_index = json.dumps(index, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            comp_index = bytes(codec.compress(raw_index))
            body = TAG + struct.pack("<I", len(raw_index)) + comp_index
            # frame_len = the WHOLE skippable frame: 8-byte header + payload,
            # where payload = body + this u32 + FOOTER
            payload = body + struct.pack("<I", len(body) + 16) + FOOTER
            frame = struct.pack("<II", SKIPPABLE_MAGIC, len(payload)) + payload
            f.write(frame)
            sha.update(frame)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return ShardInfo(path=path, records=n_records, chunks=n_chunks,
                     bytes=path.stat().st_size, sha256=sha.hexdigest(),
                     first_uid=first_uid, last_uid=last_uid, id_min=id_min, id_max=id_max)


def _write_parquet(path: Path, records: Iterable[dict], *, level: int, row_group: int,
                   record_line: int) -> ShardInfo:
    """09 §9.5 "The file (B)": the records as one Parquet file, atomically.
    The same bytes for the same records under the same pyarrow (the
    platform image pins it, as it pins the zstd of the frames), so honest
    peers agree on `root` here too."""
    import pyarrow.parquet as pq
    keys = keys_for_line(record_line)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    cols: dict[str, list] = {k: [] for k in keys}
    seen: set[str] = set()
    n_records = n_chunks = 0
    first_uid = last_uid = None
    id_min = id_max = None
    for record in records:
        uid = record["uid"]
        if uid in seen:
            raise ShardFormatError(f"duplicate uid in shard: {uid}")
        seen.add(uid)
        ordered = _ordered(record, record_line)
        for k in keys:
            cols[k].append(_cell(k, ordered[k]))
        n_records += 1
        n_chunks += int(record.get("chunks") or 0)
        first_uid = first_uid or uid
        last_uid = uid
        try:
            nid = int(record.get("native_id"))
            id_min = nid if id_min is None else min(id_min, nid)
            id_max = nid if id_max is None else max(id_max, nid)
        except (TypeError, ValueError):
            pass
    table = pa.table({k: pa.array(cols[k], type=pa.string()) for k in keys})
    table = table.replace_schema_metadata({_META_RECORDS: str(n_records).encode(),
                                           _META_CHUNKS: str(n_chunks).encode()})
    try:
        pq.write_table(table, tmp, compression="zstd", compression_level=level,
                       row_group_size=row_group, use_dictionary=False, write_statistics=False,
                       data_page_version="2.0", version="2.6")
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return ShardInfo(path=path, records=n_records, chunks=n_chunks, bytes=path.stat().st_size,
                     sha256=sha256_of(path), first_uid=first_uid, last_uid=last_uid,
                     id_min=id_min, id_max=id_max)


def _parquet_file(path: Path):
    import pyarrow.parquet as pq
    try:
        pf = pq.ParquetFile(path)
    except (pa.ArrowInvalid, pa.ArrowException, OSError) as e:
        raise ShardFormatError(f"{Path(path).name}: not a Parquet part ({e})") from None
    names = pf.schema_arrow.names
    if "uid" not in names or any(k not in names for k in RECORD_KEYS):
        raise ShardFormatError(f"{Path(path).name}: a Parquet part has one column per key of the "
                               f"record line (09 §9.5); this one has {', '.join(names)}")
    return pf


def _parquet_index(path: Path) -> "ShardIndex":
    """The row groups as frames — `[group, 0, 0, n, first_uid]` — and the
    uid map from the `uid` column alone, one small read per group."""
    path = Path(path)
    pf = _parquet_file(path)
    frames: list[list] = []
    uids: dict[str, list[int]] = {}
    n = 0
    for g in range(pf.metadata.num_row_groups):
        col = pf.read_row_group(g, columns=["uid"]).column("uid").to_pylist()
        frames.append([g, 0, 0, len(col), col[0] if col else None])
        for i, uid in enumerate(col):
            uids[uid] = [g, i]
        n += len(col)
    meta = pf.schema_arrow.metadata or {}
    if meta.get(_META_RECORDS) is not None and int(meta[_META_RECORDS]) != n:
        raise ShardFormatError(f"{path.name}: {n} rows, the file says {int(meta[_META_RECORDS])}")
    return ShardIndex(path=path, mtime_ns=path.stat().st_mtime_ns, records=n,
                      chunks=int(meta.get(_META_CHUNKS) or 0), frames=frames, uids=uids)


def _parquet_frame(path: Path, index: "ShardIndex", k: int) -> list[bytes]:
    """The lines of row group k, rendered from its rows."""
    return _parquet_group(path, k, index.frames[k][3])


def _parquet_group(path: Path, k: int, n: int) -> list[bytes]:
    pf = _parquet_file(path)
    table = pf.read_row_group(k)
    keys = table.schema.names
    lines = [line_of_row(keys, row) for row in table.to_pylist()]
    if len(lines) != n:
        raise ShardFormatError(f"{Path(path).name}: row group {k} holds {len(lines)} rows, index says {n}")
    return lines


def write_lines(path: Path, lines: Iterable[bytes], *, key_of, level: int = ZSTD_LEVEL,
                frame_records: int = FRAME_RECORDS, chunks: int = 0,
                frame_counts: list[int] | None = None) -> ShardInfo:
    """§9.5's framing over lines that are not records — 09 §9.14's edge
    lines — with the index's `uids` map keyed by `key_of(line)` (the frame
    and line of the first line of each key). The same frames, index and
    footer as `write_shard`, so `read_index`, `read_frame` and
    `iter_records` read the file; `chunks` is 0.

    A record part rebuilt from its lines (app/share/patch.py) passes the
    producer's `chunks` and `frame_counts` (the lines per frame, from its
    index): the same lines then give `write_shard`'s bytes exactly, so the
    rebuilt file's root is the snapshot's (tests/share/test_patch.py)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    codec = _codec(level)
    frames: list[list] = []
    uids: dict[str, list[int]] = {}
    n = 0
    first = last = None
    sha = hashlib.sha256()
    try:
        with open(tmp, "wb") as f:
            buf: list[bytes] = []
            first_in_frame = [None]

            def flush() -> None:
                if not buf:
                    return
                raw = b"".join(buf)
                comp = bytes(codec.compress(raw))
                frames.append([f.tell(), len(comp), len(raw), len(buf), first_in_frame[0]])
                f.write(comp)
                sha.update(comp)
                buf.clear()
            for line in lines:
                key = key_of(line)
                if not buf:
                    first_in_frame[0] = key
                uids.setdefault(key, [len(frames), len(buf)])
                buf.append(line if line.endswith(b"\n") else line + b"\n")
                n += 1
                first = first or key
                last = key
                limit = (frame_counts[len(frames)] if frame_counts and len(frames) < len(frame_counts)
                         else frame_records)
                if len(buf) >= limit:
                    flush()
            flush()
            index = {"records": n, "chunks": chunks, "frames": frames, "uids": uids}
            raw_index = json.dumps(index, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            comp_index = bytes(codec.compress(raw_index))
            body = TAG + struct.pack("<I", len(raw_index)) + comp_index
            payload = body + struct.pack("<I", len(body) + 16) + FOOTER
            frame = struct.pack("<II", SKIPPABLE_MAGIC, len(payload)) + payload
            f.write(frame)
            sha.update(frame)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return ShardInfo(path=path, records=n, chunks=chunks, bytes=path.stat().st_size, sha256=sha.hexdigest(),
                     first_uid=first, last_uid=last, id_min=None, id_max=None)


@dataclass
class ShardIndex:
    path: Path
    mtime_ns: int
    records: int
    chunks: int
    frames: list[list]                 # [offset, csize, rsize, n, first_uid]
    uids: dict[str, list[int]]         # uid -> [frame, line]


def read_index(path: Path) -> ShardIndex:
    """Parse the trailing skippable frame. Two small reads. A Parquet part's
    index is its row groups (09 §9.5 "The file (B)")."""
    path = Path(path)
    if is_parquet(path):
        return _parquet_index(path)
    st = path.stat()
    with open(path, "rb") as f:
        if st.st_size < 16:
            raise ShardFormatError(f"{path.name}: too short to be a shard")
        f.seek(st.st_size - 8)
        frame_len, footer = struct.unpack("<I", f.read(4))[0], f.read(4)
        if footer != FOOTER:
            raise ShardFormatError(f"{path.name}: no pack index footer")
        start = st.st_size - frame_len
        if start < 0:
            raise ShardFormatError(f"{path.name}: index frame length exceeds the file")
        f.seek(start)
        magic, size = struct.unpack("<II", f.read(8))
        if magic != SKIPPABLE_MAGIC or size != frame_len - 8:
            raise ShardFormatError(f"{path.name}: index frame is not a zstd skippable frame")
        payload = f.read(size)
    if payload[:16] != TAG:
        raise ShardFormatError(f"{path.name}: unknown index tag")
    raw_len = struct.unpack("<I", payload[16:20])[0]
    comp = payload[20:len(payload) - 8]
    raw = _codec().decompress(comp, decompressed_size=raw_len, asbytes=True)
    index = json.loads(raw.decode("utf-8"))
    return ShardIndex(path=path, mtime_ns=st.st_mtime_ns, records=int(index["records"]),
                      chunks=int(index.get("chunks") or 0), frames=index["frames"],
                      uids=index["uids"])


def read_frame(path: Path, index: ShardIndex, k: int) -> list[bytes]:
    """The lines of frame k (one pread + one decompress); of row group k
    for a Parquet part."""
    if is_parquet(path):
        return _parquet_frame(path, index, k)
    offset, csize, rsize, n, _first = index.frames[k]
    return read_frame_at(path, offset, csize, rsize, n, k)


def read_frame_entry(path: Path, k: int, entry: Sequence) -> list[bytes]:
    """`read_frame` from frame k's own row of the index (`index.frames[k]`),
    for a process that was handed the row rather than the index: a big
    part's index is its every uid, parsed again per frame otherwise."""
    path = Path(path)
    if is_parquet(path):
        return _parquet_group(path, k, int(entry[3]))
    offset, csize, rsize, n = (int(x) for x in entry[:4])
    return read_frame_at(path, offset, csize, rsize, n, k)


def read_frame_at(path: Path, offset: int, csize: int, rsize: int, n: int, k: int | None = None) -> list[bytes]:
    """The lines of the zstd frame at `offset` (`csize` bytes, `rsize`
    decompressed, `n` lines): one pread + one decompress, from a frame table
    held elsewhere (app/hold/claim_index.py's seek table) as from the part's
    own index."""
    path = Path(path)
    with open(path, "rb") as f:
        f.seek(offset)
        comp = f.read(csize)
    # DECODED STRAIGHT INTO ONE `bytes` (`asbytes=True`), under the process's
    # decode gate (app/engines/backend.py `DECODE_GATE`). Through an Arrow Buffer then
    # `bytes()` it was held twice, once in Arrow's own pool (mimalloc, which
    # keeps what it frees): 37 frames of ~173 MB decoded at once put 6.4 GB
    # there, and the worker was killed at 20.5 GB (2026-12-07, 00:26:42Z).
    # Measured (pyarrow 25.0.1, a 155 MB frame): Arrow's pool 155.5 MB -> 0,
    # 166 ms -> 62 ms, the same bytes
    gate = backend.DECODE_GATE
    held = gate.acquire(rsize)
    try:
        raw = _codec().decompress(comp, decompressed_size=rsize, asbytes=True)
        del comp
        lines = raw.split(b"\n")
        del raw
    finally:
        gate.release(held)
    if lines and lines[-1] == b"":
        lines.pop()
    if len(lines) != n:
        where = f"frame {k}" if k is not None else f"the frame at {offset}"
        raise ShardFormatError(f"{path.name}: {where} holds {len(lines)} lines, its table says {n}")
    return lines


def iter_records(path: Path) -> Iterator[dict]:
    """Stream every record of a shard, in order."""
    index = read_index(path)
    for k in range(len(index.frames)):
        for line in read_frame(path, index, k):
            yield json.loads(line)


_HEAD = b'{"uid":'
_ID = ',"native_id":'
_HASH = b',"content_hash":'
_ORIGIN_HASH = ',"origin_hash":'
_scan = json.JSONDecoder()


def line_keys(line: bytes) -> dict:
    """`{uid, native_id, content_hash}` of one record line WITHOUT decoding
    its body (München's py-spy, 2026-12-09: the publisher's `part_keys`
    decoded every wikidata record whole for three fields — JSON raw_decode
    9.9 % of the worker's wall, under its GIL, beside the embed lanes).

    09 §9.5's line is `canonical_line`'s: its keys in RECORD_KEYS order, so
    `uid` and `native_id` open it and `content_hash` is the next-to-last,
    `origin_hash` the last, in every shape (lines 2 and 3 add keys between).
    Inside a JSON string a quote is always escaped, so the bytes `,"content_hash":`
    with a bare quote are structural; the LAST of them is the top-level key,
    any nested one coming earlier. Each value is decoded alone. A line that
    does not have exactly this shape is decoded whole, so the answer is
    always `json.loads(line)`'s."""
    try:
        if line.startswith(_HEAD):
            text = line.decode("utf-8")
            uid, i = _scan.raw_decode(text, len(_HEAD))
            if text.startswith(_ID, i):
                nid, _ = _scan.raw_decode(text, i + len(_ID))
                j = line.rfind(_HASH)
                if j > 0:
                    # a byte offset: the text's is the same up to there only
                    # for ASCII, so the tail is decoded from the bytes
                    tail = line[j + len(_HASH):].decode("utf-8")
                    ch, m = _scan.raw_decode(tail, 0)
                    if (tail.startswith(_ORIGIN_HASH, m) and isinstance(uid, str)
                            and (ch is None or isinstance(ch, str))):
                        return {"uid": uid, "native_id": nid, "content_hash": ch}
    except (ValueError, UnicodeDecodeError):
        pass
    r = json.loads(line)
    return {"uid": r.get("uid"), "native_id": r.get("native_id"), "content_hash": r.get("content_hash")}


_ID_B = _ID.encode()
_ORIGIN = b',"origin":'


def line_origin(line: bytes) -> tuple[str | None, str | None]:
    """`(uid, origin)` of one record line WITHOUT decoding its body
    (München's py-spy, 2026-12-16: `hold check wikidata`'s records-vs-origin
    at 100 % of one core for 50+ min in `json.loads`, decoding every sampled
    record whole for its locator).

    `line_keys`'s argument: in every shape (RECORD_KEYS, _2, _3) `uid` opens
    the line, `native_id` follows it, and `origin` is the key just before
    `content_hash`. Inside a JSON string a quote is always escaped, so a key
    with bare quotes is structural. The uid is the value between the head
    and the first `,"native_id":`; the origin the value between the last
    `,"origin":` before the top-level `content_hash` and that key. Each is
    decoded alone and must be one whole string or null: a slice that starts
    inside a nested value ends at that value's closer, which no JSON value
    can, and a line whose keys stand otherwise leaves extra data in the
    slice — either way the line is decoded whole, so the answer is always
    `json.loads(line)`'s. Like `line_keys`, it reads no more of a line than
    those keys: a line broken elsewhere is the records check's finding."""
    try:
        if line.startswith(_HEAD):
            e = line.find(_ID_B, len(_HEAD))
            j = line.rfind(_HASH)
            if 0 < e < j:
                tail = line[j + len(_HASH):].decode("utf-8")
                ch, m = _scan.raw_decode(tail, 0)
                o = line.rfind(_ORIGIN, e, j)
                if tail.startswith(_ORIGIN_HASH, m) and (ch is None or isinstance(ch, str)) and o > 0:
                    uid = json.loads(line[len(_HEAD):e])
                    origin = json.loads(line[o + len(_ORIGIN):j])
                    if isinstance(uid, str) and (origin is None or isinstance(origin, str)):
                        return uid, origin
    except (ValueError, UnicodeDecodeError):
        pass
    r = json.loads(line)
    return r.get("uid"), r.get("origin")


def iter_keys(path: Path) -> Iterator[dict]:
    """`line_keys` of every record of a shard, in order: `iter_records`
    for three fields, one frame at a time."""
    index = read_index(path)
    for k in range(len(index.frames)):
        for line in read_frame(path, index, k):
            yield line_keys(line)


# ---- cached single-record access (the reader panel, the packed source) ----

_lock = threading.Lock()
_indexes: OrderedDict = OrderedDict()      # content key (`_cached`) -> ShardIndex
#: (content key, k) -> list[bytes], in the process's one read budget (app/engines/backend.py
#: `READ_CACHE`); it held 16 frames, then 64 MiB of its own
_frames = read_cache("records frames")
_MAX_INDEXES = 64
#: the index loads in flight, one per part file
_index_flights = single_flight.Group()


#: THE NODE'S PART STORE (B1, app/hold/part_store.py): a part two SHARD trees
#: hold rests once as `.parts/<64 hex of its pieces root><suffix>`, named by its
#: content and never written again; each tree names it by a symbolic link
PART_STORE = ".parts"
_STORED_LINK = re.compile(r"(?:^|/)\.parts/([0-9a-f]{64})(\.[A-Za-z0-9.]+)$")


def content_key(path: Path | str) -> tuple:
    """WHAT A CACHED READ OF A PART IS KEYED ON: its CONTENT, never its name
    nor its stat (CLAUDE.md: a file's change is judged by its content — an
    inode is reused, two files of one size land within one tick).

    - A link into the part store: `("root", hex, suffix)`, its pieces root
      read off the link itself (one `readlink`). The stored file is named by
      its content, hashed when it was stored, and never written again, so
      sisters naming one stored part share every entry (W5) and nothing
      needs checking on a hit.
    - Any other file: `("file", dev, ino)`, which only groups its entries;
      each entry's key adds the digest of the very bytes it was made from
      (`_index_anchor`, `_frame_anchor`), read again at every look. Sound,
      at the cost of reading those bytes (never of decoding them). After B1
      a SHARD's parts are links (`shard.promote`, `part_store.migrate`); a
      plain part is one on a filesystem the store does not reach."""
    try:
        m = _STORED_LINK.search(os.readlink(path))
    except OSError:                       # not a link (or gone: stat says so below)
        m = None
    if m:
        return ("root", m.group(1), m.group(2))
    st = os.stat(path)
    return ("file", st.st_dev, st.st_ino)


def _digest(path: Path | str, ranges: Iterable[tuple[int, int]], head: bytes = b"") -> bytes:
    """BLAKE2b-128 of `head` and the byte ranges `(offset, length)` of the file."""
    h = hashlib.blake2b(head, digest_size=16)
    with open(path, "rb") as f:
        for off, n in ranges:
            f.seek(off)
            while n > 0:
                b = f.read(min(n, 1 << 22))
                if not b:
                    break
                h.update(b)
                n -= len(b)
    return h.digest()


def _parquet_ranges(path: Path | str, group: int | None) -> tuple[bytes, list[tuple[int, int]]]:
    """(the footer's bytes, the column chunks' ranges): the uid column of
    every row group (`group` None: what the index is read from), or every
    column of one row group (what its lines are rendered from)."""
    size = os.stat(path).st_size
    with open(path, "rb") as f:
        f.seek(size - 8)
        n = struct.unpack("<I", f.read(4))[0]
        f.seek(size - 8 - n)
        footer = f.read(n + 8)
    md = _parquet_file(path).metadata
    ranges = []
    for g in range(md.num_row_groups) if group is None else (group,):
        rg = md.row_group(g)
        for c in range(rg.num_columns):
            col = rg.column(c)
            if group is None and col.path_in_schema != "uid":
                continue
            start = col.dictionary_page_offset if col.has_dictionary_page else col.data_page_offset
            ranges.append((int(start), int(col.total_compressed_size)))
    return footer, ranges


def _index_anchor(path: Path | str) -> bytes:
    """The digest of the bytes a part's index is read from: its trailing
    index frame (and the file's length, which places it), or a Parquet part's
    footer and `uid` column chunks."""
    if is_parquet(path):
        footer, ranges = _parquet_ranges(path, None)
        return _digest(path, ranges, footer)
    size = os.stat(path).st_size
    with open(path, "rb") as f:
        f.seek(max(0, size - 8))
        tail = f.read(8)
    frame_len = struct.unpack("<I", tail[:4])[0] if len(tail) == 8 else 0
    return _digest(path, [(max(0, size - frame_len), min(frame_len, size))], str(size).encode())


def _frame_anchor(path: Path | str, index: ShardIndex, k: int) -> bytes:
    """The digest of the bytes frame k's lines are decoded from: its zstd
    frame, or a Parquet part's footer and row group k's column chunks."""
    if is_parquet(path):
        footer, ranges = _parquet_ranges(path, k)
        return _digest(path, ranges, footer)
    offset, csize = index.frames[k][0], index.frames[k][1]
    return _digest(path, [(int(offset), int(csize))])


def cached_index(path: Path) -> ShardIndex:
    return _cached(path)[1]


def _cached(path: Path | str) -> tuple[tuple, ShardIndex]:
    """(the part's content key, its index): the key a stored part's, else
    `("file", dev, ino, digest of the index's bytes)`."""
    key = content_key(path)
    if key[0] == "file":
        key = key + (_index_anchor(path),)
    with _lock:
        hit = _indexes.get(key)
        if hit is not None:
            _indexes.move_to_end(key)
            return key, hit
    # ONE DECODE PER INDEX AT A TIME (app/format/single_flight.py): a part's index is
    # its every record's uid, decoded from JSON, and the embed stream's
    # threads miss it together as they miss its frames (2026-12-07)
    return key, _index_flights.do(key, lambda: _load_index(Path(path), key))


def _load_index(path: Path, key: tuple) -> ShardIndex:
    with _lock:
        hit = _indexes.get(key)               # loaded between the miss and the flight
        if hit is not None:
            _indexes.move_to_end(key)
            return hit
    index = read_index(path)
    if key[0] == "file" and _index_anchor(path) != key[-1]:
        # written between the digest and the read: keyed on nothing it was read from
        return index
    with _lock:
        _indexes[key] = index
        _indexes.move_to_end(key)
        while len(_indexes) > _MAX_INDEXES:
            _indexes.popitem(last=False)
    return index


def cached_frame(path: Path | str, k: int, *, key: tuple | None = None,
                 index: ShardIndex | None = None) -> list[bytes]:
    """Frame k's lines, from the cache when it holds them FOR THESE BYTES.
    `path` may be a str: the records build names a held part per record,
    and a Path built and rendered for each was ~4 % of its child
    (2026-11-02); it is made here only on a miss. `key`, `index`: the part's
    content key and index, as the caller just read them (`read_record`),
    else read here. A stored part's frame is keyed on its root; any other
    file's on the digest of the frame's own bytes (`_frame_anchor`)."""
    if key is None or index is None:
        key, index = _cached(path)
    fkey = key if key[0] == "root" else (key[:3] + (_frame_anchor(path, index, k),))

    def load() -> tuple[list[bytes], int]:
        lines = read_frame(Path(path), index, k)
        if fkey[0] == "file" and _frame_anchor(path, index, k) != fkey[-1]:
            raise OSError(f"{Path(path).name}: frame {k} changed while it was read; read it again")
        return lines, sum(len(x) for x in lines)
    # ONE DECODE PER FRAME AT A TIME (app/engines/backend.py `get_or_load`): the
    # embed stream's threads read neighbouring records, so they miss the
    # same frame together
    return _frames.get_or_load((fkey, k), load)


def read_record(path: Path, uid: str) -> dict:
    key, index = _cached(path)
    loc = index.uids.get(uid)
    if loc is None:
        raise KeyError(f"{Path(path).name}: no record {uid}")
    frame, line = loc
    return json.loads(cached_frame(path, frame, key=key, index=index)[line])


def read_fields(path: Path, uid: str, fields: Sequence[str]) -> dict:
    """Some of one record's fields, without the rest: from a Parquet part
    only those COLUMNS of its row group are decompressed — the edition facts
    of a hit (app/ask/works.py) need `title`, `date` and `extra`, and
    reading the whole row group decompressed whole books' `sections` for
    them (München, 2026-10-22: a median 967 ms a search against 25 ms
    before). A frame part has no columns: the record is read and cut."""
    if not is_parquet(path):
        record = read_record(path, uid)
        return {f: record.get(f) for f in fields}
    index = cached_index(path)
    loc = index.uids.get(uid)
    if loc is None:
        raise KeyError(f"{Path(path).name}: no record {uid}")
    group, row = loc
    pf = _parquet_file(path)
    names = set(pf.schema_arrow.names)
    cols = [f for f in fields if f in names]
    table = pf.read_row_group(group, columns=cols)
    out: dict = {}
    for f in fields:
        if f not in names:
            out[f] = None
            continue
        v = table.column(f)[row].as_py()
        out[f] = json.loads(v) if (f in NESTED_KEYS and v is not None) else v
    return out


def iter_fields(path: Path, fields: Sequence[str]) -> Iterator[dict]:
    """Stream every record's `fields`, in order, without the rest — what a
    pass over one field of every record held needs (a range facet's values,
    app/ask/ranges.py): from a Parquet part only those columns are
    decompressed, as `read_fields` does for one record; a frame part has no
    columns, so each record is read and cut."""
    if not is_parquet(path):
        for record in iter_records(path):
            yield {f: record.get(f) for f in fields}
        return
    pf = _parquet_file(path)
    names = set(pf.schema_arrow.names)
    cols = [f for f in fields if f in names]
    for g in range(pf.metadata.num_row_groups):
        table = pf.read_row_group(g, columns=cols)
        data = {c: table.column(c).to_pylist() for c in cols}
        for i in range(table.num_rows):
            out: dict = {}
            for f in fields:
                v = data[f][i] if f in data else None
                out[f] = json.loads(v) if (f in NESTED_KEYS and v is not None) else v
            yield out


#: orjson (Rust) PARSES held lines for the records build (operator,
#: 2026-11-02: "I want all the optimizations"; python-hot-spots.md "F"):
#: 1.6-2.1x json.loads on the hotspots' record lines, the guard below
#: included (0.7-40 KB; measured 2026-11-02). It never WRITES one: every
#: byte that is hashed, signed or stored is `canonical_line`'s json.dumps
#: (09 §9.5). Absent (a checkout without the image's packages), lines parse
#: with json.loads, as they always did.
try:
    import orjson as _orjson
except ImportError:                         # pragma: no cover — the image pins it
    _orjson = None

#: every byte to "0" if it is an ASCII digit, else to "."
_DIGIT_MASK = bytes(0x30 if 0x30 <= b <= 0x39 else 0x2E for b in range(256))
#: 19 digits in a row: the shortest integer that can fall outside the 64 bits
#: orjson parses exactly. Outside them orjson does NOT raise — it returns a
#: FLOAT (measured, 3.13.0: 18446744073709551616 -> 1.8446744073709552e+19,
#: -9223372036854775809 -> -9.223372036854776e+18) where json.loads returns
#: the int, and the line re-encoded would differ. Any integer of 18 digits
#: or fewer is inside the range, so a line with no such run cannot hold one.
_LONG_RUN = b"0" * 19


def loads_line(line) -> dict:
    """`json.loads(line)`, the same object, by orjson where orjson gives it.

    json.loads parses wherever orjson might differ: a line with a run of 19
    digits anywhere (a big integer, above; a run inside a string costs only
    the slower parse), a line that is not bytes, and a line orjson refuses
    for ANY reason — NaN and Infinity, a number that overflows a double,
    lone surrogates, invalid UTF-8, a BOM, nesting past 1,024 levels — and
    then json.loads gives its own answer or its own error, as before.
    Duplicate keys: both keep the last value at the first key's place.
    Proven equal on every fixture line and on generated ones
    (tests/pack/test_ship_batches.py)."""
    if _orjson is None or not isinstance(line, (bytes, bytearray)) \
            or line.translate(_DIGIT_MASK).find(_LONG_RUN) != -1:
        return json.loads(line)
    try:
        return _orjson.loads(line)
    except Exception:                       # noqa: BLE001 — json.loads decides, as before
        return json.loads(line)


def read_record_at(path: Path | str, frame: int, line: int) -> dict:
    return loads_line(cached_frame(path, frame)[line])


def reset_caches() -> None:
    with _lock:
        _indexes.clear()
        _frames.clear()


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def dump_jsonl(path: Path, out: io.RawIOBase | io.BufferedIOBase) -> int:
    """`pack dump`: the shard as plain JSONL — what `zstd -d` would print."""
    index = read_index(path)
    n = 0
    for k in range(len(index.frames)):
        for line in read_frame(path, index, k):
            out.write(line + b"\n")
            n += 1
    return n
