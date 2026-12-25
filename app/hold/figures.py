"""09 §9.5's figures containers — the plate bytes, beside the shards.

A figure is named in the record by `hash` and carried here; its CAPTION
stays in `sections` and stays indexed. So `content_hash` never covers a
figure, and a collection that gains plates keeps every text vector it had
(02 §2.3).

ONE CONTAINER PER RECORD SHARD, not one file per plate:
`figures/<slice>/<NNNNN>.fig.zst`, the same slice and number as the shard
whose records name them. 09 §9.16 makes every FILE of a member its own
BitTorrent v2 torrent, and the measured corpus holds ~275,000 plates over
~1,600 record shards — one file each is two orders of magnitude more swarm
state for the same bytes and the same integrity, since the per-figure
hashes on the record lines are what verify a plate either way. It also
keeps §9.1's "path segments from digests" rule away from figures entirely:
no directory is ever named after one.

ADDRESSED BY HASH INSIDE the container, stored once each, entries ordered
by hash. A plate used twice is two entries in the record and one here —
39% of Gutenberg's illustrated books repeat a plate, one of them 703 times
over 66 distinct images.

RESUMABLE AT CONTAINER GRANULARITY (invariant 2). A container is written
whole, to a `.tmp` and renamed, exactly like its shard: the two are
re-issued together because a plate arriving rewrites the record line and
so moves the shard's own root.

CARRIED WHERE ITS BYTES WOULD NOT CHANGE (RULE 1, 2026-12-12: a weekly
snapshot of the Met rewrote its twelve containers, ~280 GB, and cached
~0.86 TB of plates, to change a few hundred records). A container's bytes
are a pure function of its plate SET and of the writer — `write_frames`
lays out `(hash, length, zstd frame)` in hash order and the index those
fix; no time, no path, no arrival order, no setting but `ZSTD_LEVEL`; the
frame is pyarrow's one-shot zstd (`_codec`), deterministic for one library
build, which the platform image pins (`records.WRITER`, `pyarrow==` in
requirements.txt). So the container a build holds is the one it would
write exactly when `differs` finds nothing: the same plates by their
digests, laid out as `write_frames` lays them, and every frame the one THIS
writer makes from its bytes (decompressed, hashed, compressed again and
compared) — the writer is checked on the bytes themselves, never assumed
from a label. tests/hold/test_figures_carry.py writes one plate set in two
orders and through both writers and compares the files byte for byte.

WRITTEN IN A SECOND PASS, not in the parse pool. `_record_of` runs in a
child that has the epub open and could hand the bytes over for free, but
it receives neither the pack directory nor the slice, and threading both
through the pool's contract to save one re-read of a file that is still in
the page cache is the wrong trade — the pool's contract is what makes a
failed child one skipped row instead of a failed build.

THE LAYOUT is the record shard's (09 §9.5: "its layout is that of the
record shard above"), with its own magic:

    <zstd frame per figure, in hash order> <zstd skippable frame: the index>

    payload = TAG (16 bytes) | count u32 | entries | frame_len u32 | FOOTER (4)
    entry   = hash (32 bytes) | offset u64 | length u64          (48 bytes)

`offset` is where that figure's own zstd frame starts, so one plate is one
pread and one decompress; `length` is the length OF ITS BYTES — the size
the origin ships, the same number the record line carries as `bytes`. The
COMPRESSED extent needs no field: frames are written in the index's order,
so one runs to the next frame's offset and the last to the start of the
index frame. Two numbers per entry, exactly as §9.5 says, and the reader
never has to trust a third that could disagree with the other two.

The entry table is NOT itself compressed: it is 32 bytes of digest per 48,
and a digest does not compress — measured or not, that one is arithmetic.

`frame_len` counts the WHOLE skippable frame, its 8-byte header included,
which is `app/pack/records.py`'s convention byte for byte. The reader
takes the last 8 bytes, seeks back `frame_len`, and checks the header it
lands on before trusting anything after it. One convention, two members:
a reader that can walk a shard's trailer can walk this one.

ZSTD LEVEL 1, where the record shard uses 9. Measured on 506 real plates
(42.2 MB) from this corpus, 2026-09-12: level 1 leaves 99.507% of the
bytes at 1,190 MB/s, level 9 leaves 99.334% at 487 MB/s, level 19 leaves
98.801% at 24 MB/s. A JPEG is already compressed; the frame is here for
the structure — per-figure addressing that standard zstd tooling can
still walk — and not for the ratio. Over the projected 51 GB member that
is 43 seconds against 105 for 0.17 percentage points.
"""
from __future__ import annotations

import hashlib
import threading
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, Mapping

import pyarrow as pa

FIGURES_DIR = "figures"
#: 08 §8.7: at most 65,536 figures per record — what a RECORD may name, so a
#: hostile record cannot make itself a container. Refused at build and failed
#: by `hold check`'s `figures` row. The cap's own rule is that it refuses no
#: real record (08 §8.7, amended 2026-11-19): measured over the WHOLE gutenberg
#: corpus at parser 12 ("every plate"), the most is gutenberg:61985, "Harrods
#: for Everything", 17,167 figures (16,994 distinct); 4,096 until 2026-11-18,
#: 16,384 for a night, each set from one book.
MAX_PER_RECORD = 65_536
SUFFIX = ".fig.zst"
TAG = b"LOUISE-FIGURES-1"          # 16 bytes, like LOUISE-PACK-IDX1
FOOTER = b"LFG1"
SKIPPABLE_MAGIC = 0x184D2A5E
ZSTD_LEVEL = 1
ENTRY = struct.Struct("<32sQQ")    # hash, offset, length — 48 bytes


class FigureError(ValueError):
    """A plate that cannot be carried as the record says it is."""


def _codec():
    return pa.Codec("zstd", compression_level=ZSTD_LEVEL)


def container_dir(pack_dir: Path, slice_name: str) -> Path:
    return Path(pack_dir) / FIGURES_DIR / slice_name


def container_name(shard_n: int) -> str:
    """`<NNNNN>.fig.zst` — the shard's own number, zero-padded to five as
    every other member of a slice is."""
    return f"{shard_n:05d}{SUFFIX}"


def path_for(pack_dir: Path, slice_name: str, shard_n: int) -> Path:
    return container_dir(pack_dir, slice_name) / container_name(shard_n)


def bare(sha256: str) -> str:
    """The hex, with or without 09 §9.2's `sha256:` prefix. A record line
    carries the prefixed form and a 32-byte index entry cannot, so one
    function knows about the difference instead of every call site."""
    h = sha256[len("sha256:"):] if sha256.startswith("sha256:") else sha256
    if len(h) != 64 or any(c not in "0123456789abcdef" for c in h):
        raise FigureError(f"a figure is addressed by its sha256, got {sha256!r}")
    return h


@dataclass(frozen=True)
class Entry:
    """Where one plate is, and how big it is both ways. `bytes` is what the
    index carries — the size the origin ships — and `frame_bytes` is the
    compressed extent the layout implies."""
    offset: int
    frame_bytes: int
    bytes: int


@dataclass(frozen=True)
class ContainerInfo:
    path: Path
    figures: int          # distinct plates stored
    bytes: int            # their size as the origin ships them
    stored: int           # the container's own size on disk
    sha256: str           # over the container file, for the snapshot


def write_container(path: Path, plates: Mapping[str, bytes]) -> ContainerInfo:
    """Write one container holding `plates` — {hash: bytes}, hash in either
    form. Atomically (tmp + rename), entries ordered by hash.

    Every plate is VERIFIED against the name it is stored under before
    anything lands. This is the one place the two can disagree, and a
    container whose entry does not hash to its own key would fail every
    check downstream with nothing pointing back here.
    """
    codec = _codec()
    ordered: list[tuple[str, bytes]] = []
    for key, data in plates.items():
        want = bare(key)
        actual = hashlib.sha256(data).hexdigest()
        if actual != want:
            raise FigureError(
                f"figure bytes hash to {actual[:12]}… but the record names "
                f"{want[:12]}… — the plate and the record line disagree")
        ordered.append((want, data))
    ordered.sort(key=lambda kv: kv[0])
    return write_frames(path, ((h, len(data), codec.compress(data, asbytes=True))
                               for h, data in ordered))


_codecs = threading.local()


def frame_of(key: str, data: bytes) -> tuple[str, int, bytes]:
    """A plate VERIFIED against its name and compressed: (its bare hash, its
    length, the frame `FrameSpool.add` spools for it) — the same codec and
    level, so the same bytes on any thread. Safe to call from several
    threads at once, each with its own codec (`_codecs`): hashlib and the
    Arrow codec release the GIL, so plates read in threads are hashed and
    compressed in them too (München, 2026-12-24: the Louvre's update packed
    on one thread, 0.15 of a core and 26 MB/s, while eight readers waited)."""
    want = bare(key)
    actual = hashlib.sha256(data).hexdigest()
    if actual != want:
        raise FigureError(
            f"figure bytes hash to {actual[:12]}… but the record names "
            f"{want[:12]}… — the plate and the record line disagree")
    codec = getattr(_codecs, "codec", None)
    if codec is None:
        codec = _codecs.codec = _codec()
    return want, len(data), codec.compress(data, asbytes=True)


class FrameSpool:
    """A container's plates COMPRESSED AS THEY ARE READ, kept on disk until
    the container is written in hash order (RAGE's plates, 2026-11-28:
    EUR-Lex's acts hold up to ~10 GB of TIFFs each, its largest plate 565
    MB). `write_container` takes every plate of a shard in memory at once;
    this holds ONE plate at a time and writes exactly the same bytes — the
    same codec, the same frames, the same order (`write_frames`).

    `add` verifies each plate against its name before it is spooled, as
    `write_container` does; a hash given twice is stored once.

    STANDARD NOT ADOPTED, written down: a streamed zstd frame
    (pyarrow `CompressedOutputStream`) would bound the memory to a buffer
    rather than one plate, but its frames are not `write_container`'s bytes,
    so a container would differ by how it was built. It pays if a plate ever
    outgrows the web's and the pass's memory (08 §8.7's caps bound display,
    not storage)."""

    def __init__(self, directory: Path) -> None:
        import tempfile
        Path(directory).mkdir(parents=True, exist_ok=True)
        self._file = tempfile.TemporaryFile(dir=directory)
        self._at: dict[str, tuple[int, int, int]] = {}     # hash -> (raw length, offset, frame length)
        self._codec = _codec()

    def add(self, key: str, data: bytes) -> None:
        want = bare(key)
        if want in self._at:
            return
        _w, length, frame = frame_of(key, data)
        self.add_frame(want, length, frame)

    def add_frame(self, key: str, length: int, frame: bytes) -> None:
        """A plate's frame taken VERBATIM, `length` its bytes' size: one a
        container already holds and `reproduced` has proven is the frame
        `add` writes for the same bytes (RULE 1: the SHARD's container of a
        part re-issued with plates it already held). Spooled without
        decompressing or compressing it again; a hash given twice is stored
        once, as in `add`."""
        want = bare(key)
        if want in self._at:
            return
        offset = self._file.seek(0, 2)
        self._file.write(frame)
        self._at[want] = (int(length), offset, len(frame))

    def __contains__(self, key: str) -> bool:
        return bare(key) in self._at

    def __len__(self) -> int:
        return len(self._at)

    def write(self, path: Path) -> ContainerInfo:
        def frames():
            for h in sorted(self._at):
                length, offset, flen = self._at[h]
                self._file.seek(offset)
                yield h, length, self._file.read(flen)
        try:
            return write_frames(path, frames())
        finally:
            self._file.close()

    def close(self) -> None:
        self._file.close()


def write_frames(path: Path, frames: Iterable[tuple[str, int, bytes]]) -> ContainerInfo:
    """Write a container from its plates' zstd frames, already compressed:
    `(hash hex, raw length, frame)` in hash order. `write_container`'s
    layout from the frames up — the part a plates patch rebuilds with
    (app/share/patch.py): the frames travel verbatim, so the container's
    bytes come back without recompressing anything."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    sha = hashlib.sha256()
    raw_total = 0
    entries = bytearray()
    offset = 0
    count = 0
    last = ""
    with open(tmp, "wb") as f:
        for h, length, frame in frames:
            if h <= last:
                raise FigureError("a container's frames come in hash order, once each")
            last = h
            f.write(frame)
            sha.update(frame)
            entries += ENTRY.pack(bytes.fromhex(h), offset, length)
            offset += len(frame)
            raw_total += length
            count += 1
        frame = _index_frame(count, bytes(entries))
        f.write(frame)
        sha.update(frame)
        stored = offset + len(frame)
    tmp.replace(path)          # atomic: a reader never sees a half container
    return ContainerInfo(path=path, figures=count, bytes=raw_total,
                         stored=stored, sha256="sha256:" + sha.hexdigest())


def _index_frame(count: int, entries: bytes) -> bytes:
    """The frame a container ends with: `count` entries (`ENTRY`, in hash
    order) in a zstd skippable frame — `write_frames`'s, and what `differs`
    holds a container's own tail against."""
    body = TAG + struct.pack("<I", count) + entries
    # frame_len = the whole skippable frame: 8-byte header + payload,
    # where payload = body + this u32 + FOOTER (pack/records.py:162)
    payload = body + struct.pack("<I", len(body) + 16) + FOOTER
    return struct.pack("<II", SKIPPABLE_MAGIC, len(payload)) + payload


#: the plates' bytes `reproduced` checks at once, a plate at least: each is
#: held three times while it is (its frame, its bytes, those compressed again),
#: as the container pass holds `PLATE_READERS` plates (app/pack/build.py)
REPRODUCE_BUDGET = 128 << 20


def _pread_all(fd: int, size: int, offset: int) -> bytes:
    """`size` bytes of `fd` from `offset` (one `pread` may return fewer: Linux
    caps a read at ~2 GiB); fewer only at the end of the file."""
    import os
    parts, got = [], 0
    while got < size:
        piece = os.pread(fd, size - got, offset + got)
        if not piece:
            break
        parts.append(piece)
        got += len(piece)
    return parts[0] if len(parts) == 1 else b"".join(parts)


def reproduced(path: Path, entries: Iterable[tuple[str, Entry]], *, threads: int = 1,
               budget: int = REPRODUCE_BUDGET) -> Iterator[tuple[str, int, bytes | None]]:
    """For each `(hash hex, Entry)` of the container at `path`, in the order
    given: `(hash, length, frame)` where its frame is the one THIS writer
    writes for its plate — it decompresses to `length` bytes hashing to
    `hash`, and `_codec` compresses those bytes back to the same frame, byte
    for byte — and `(hash, length, None)` where it is not (another writer's,
    or damaged). The writer is judged on the bytes, never from a label.

    IN THREADS (CLAUDE.md, "multi-threading is a must"): pyarrow's zstd and
    hashlib leave the GIL (measured on this branch's sandbox, 4 cpus, 32 MB
    incompressible plates: 298 MB/s on one thread, 693 MB/s on eight), and
    `os.pread` reads one descriptor from every thread without a shared seek.
    At most `threads` plates in flight and `budget` of their bytes — one at
    least, however large."""
    import os
    import threading
    from collections import deque
    from concurrent.futures import ThreadPoolExecutor

    local = threading.local()

    def codec():
        c = getattr(local, "codec", None)
        if c is None:
            c = local.codec = _codec()
        return c

    fd = os.open(path, os.O_RDONLY)

    def one(h: str, e: Entry) -> bytes | None:
        try:
            frame = _pread_all(fd, e.frame_bytes, e.offset)
            if len(frame) != e.frame_bytes:
                return None
            c = codec()
            data = c.decompress(frame, decompressed_size=e.bytes, asbytes=True)
            if len(data) != e.bytes or hashlib.sha256(data).hexdigest() != h:
                return None
            return frame if c.compress(data, asbytes=True) == frame else None
        except Exception:                                    # noqa: BLE001 — a frame zstd refuses is not this writer's
            return None

    todo = iter(entries)
    ahead: deque = deque()
    held = 0
    try:
        with ThreadPoolExecutor(max_workers=max(1, int(threads)), thread_name_prefix="plate-check") as ex:
            def submit() -> bool:
                nonlocal held
                nxt = next(todo, None)
                if nxt is None:
                    return False
                h, e = nxt
                ahead.append((h, e, ex.submit(one, h, e)))
                held += e.bytes
                return True
            try:
                while True:
                    while (not ahead or (len(ahead) < max(1, int(threads)) and held < budget)) and submit():
                        pass
                    if not ahead:
                        return
                    h, e, fut = ahead.popleft()
                    got = fut.result()
                    held -= e.bytes
                    yield h, e.bytes, got
            finally:
                for _h, _e, fut in ahead:
                    fut.cancel()
    finally:
        os.close(fd)


def differs(path: Path, plates: Iterable[str], *, threads: int = 1,
            budget: int = REPRODUCE_BUDGET) -> str | None:
    """Why the container at `path` is NOT, byte for byte, the one
    `write_container` (and the build's `FrameSpool`) writes for `plates` —
    their hashes, either form — on this platform; None when it is.

    The proof, in the order of its cost: its index names exactly `plates`
    (their digests: content, never a size or a time); its frames lie back to
    back from offset 0 in hash order and the file ends with exactly the index
    frame `write_frames` writes for them; and every frame is this writer's
    for its plate (`reproduced`). Those are `write_frames`' bytes for that
    set: the frames it would write, where it would write them, then its
    index. Reads the whole container once; writes nothing."""
    want = {bare(h) for h in plates}
    try:
        index = read_index(path)
        size = Path(path).stat().st_size
    except (OSError, ValueError, struct.error) as e:          # FigureError is a ValueError
        return f"it does not read as a container ({e})"
    if set(index) != want:
        return (f"its plates are not the part's ({len(want - set(index))} new, "
                f"{len(set(index) - want)} gone)")
    order = sorted(index.items())
    at = 0
    table = bytearray()
    for h, e in order:
        if e.offset != at:
            return "its frames are not laid out as the writer lays them"
        table += ENTRY.pack(bytes.fromhex(h), e.offset, e.bytes)
        at += e.frame_bytes
    tail = _index_frame(len(order), bytes(table))
    if size != at + len(tail):
        return "its index is not the one the writer writes"
    with open(path, "rb") as f:
        f.seek(at)
        if f.read() != tail:
            return "its index is not the one the writer writes"
    checked = reproduced(path, order, threads=threads, budget=budget)
    try:
        for h, _length, frame in checked:
            if frame is None:
                return (f"figure {h[:12]}… is not the frame this writer makes of its bytes "
                        f"(another writer's, or damaged)")
    finally:
        checked.close()
    return None


def read_index(path: Path) -> dict[str, Entry]:
    """{hash hex: Entry} — what the container holds and where."""
    path = Path(path)
    size = path.stat().st_size
    with open(path, "rb") as f:
        if size < 16:
            raise FigureError(f"{path.name}: too short to be a figures container")
        f.seek(size - 8)
        frame_len, footer = struct.unpack("<I4s", f.read(8))
        if footer != FOOTER:
            raise FigureError(f"{path.name}: not a figures container "
                              f"(footer {footer!r}, want {FOOTER!r})")
        start = size - frame_len
        if start < 0:
            raise FigureError(f"{path.name}: index frame length exceeds the file")
        f.seek(start)
        magic, declared = struct.unpack("<II", f.read(8))
        if magic != SKIPPABLE_MAGIC or declared != frame_len - 8:
            raise FigureError(f"{path.name}: index frame is not a zstd "
                              f"skippable frame")
        payload = f.read(declared)
    if payload[:16] != TAG:
        raise FigureError(f"{path.name}: not a figures container "
                          f"(magic {payload[:16]!r}, want {TAG!r})")
    (count,) = struct.unpack("<I", payload[16:20])
    table = payload[20:len(payload) - 8]
    if len(table) != count * ENTRY.size:
        raise FigureError(f"{path.name}: index declares {count} figures and "
                          f"carries {len(table) / ENTRY.size:.2f}")
    raw_entries = [ENTRY.unpack_from(table, i * ENTRY.size) for i in range(count)]
    # THE COMPRESSED EXTENT, from the layout and not from a third field:
    # frames sit back to back in this order, so one runs to the next
    # frame's offset and the last to the start of the index frame.
    out: dict[str, Entry] = {}
    for i, (raw, offset, length) in enumerate(raw_entries):
        end = raw_entries[i + 1][1] if i + 1 < count else start
        if not (0 <= offset < end <= start):
            raise FigureError(f"{path.name}: figure {raw.hex()[:12]}… is at "
                              f"{offset}..{end}, outside the container's data")
        out[raw.hex()] = Entry(offset=offset, frame_bytes=end - offset,
                               bytes=length)
    if len(out) != count:
        raise FigureError(f"{path.name}: index carries {count} entries over "
                          f"{len(out)} distinct hashes — figures are stored "
                          f"once each (09 §9.5)")
    return out


def read_figure(path: Path, sha256: str, index: dict[str, Entry] | None = None) -> bytes:
    """One plate's bytes, by hash. Raises FigureError when the container
    does not hold it, or when what it holds does not hash to its key —
    the check `hold check`'s `figures` row runs over every entry. `index`:
    the container's `read_index`, where the caller holds it already (the
    read stage reads a part's figures one by one, app/hold/read_stage.py)."""
    want = bare(sha256)
    entry = (read_index(path) if index is None else index).get(want)
    if entry is None:
        raise FigureError(f"{Path(path).name}: holds no figure {want[:12]}…")
    with open(path, "rb") as f:
        f.seek(entry.offset)
        frame = f.read(entry.frame_bytes)
    data = bytes(_codec().decompress(frame, decompressed_size=entry.bytes))
    actual = hashlib.sha256(data).hexdigest()
    if actual != want:
        raise FigureError(
            f"{Path(path).name}: figure {want[:12]}… hashes to {actual[:12]}…")
    return data


#: a plate is streamed in pieces of this size
STREAM_CHUNK = 1 << 20


class _Extent:
    """`size` bytes of a file from `offset`, as the file-like object pyarrow
    reads a compressed stream from."""

    def __init__(self, f, offset: int, size: int) -> None:
        self._f, self._left = f, size
        f.seek(offset)

    def read(self, n: int = -1) -> bytes:
        if self._left <= 0:
            return b""
        got = self._f.read(self._left if n is None or n < 0 else min(n, self._left))
        self._left -= len(got)
        return got

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return False

    def writable(self) -> bool:
        return False

    def close(self) -> None:
        """Nothing: the file is its opener's, and is closed by it."""

    @property
    def closed(self) -> bool:
        return self._f.closed


def stream_figure(path: Path, sha256: str, chunk: int = STREAM_CHUNK) -> Iterator[bytes]:
    """One plate's bytes, by hash, IN PIECES — for a plate too large to hold
    (EUR-Lex's largest is 565 MB; `read_figure` would hold it whole, twice
    while it decompresses). The container's frame is read through zstd's
    streaming decoder (pyarrow's `CompressedInputStream`: the library's own
    call), hashed as it goes. THE LAST PIECE IS HELD BACK until the whole
    hashes to its key and has the length its index states; where it does not,
    `FigureError` is raised in its place — so a receiver never holds a whole
    file that is not the plate: it is at least that piece short, and its
    transfer fails (an HTTP answer that declared the length is cut before
    it; the first cut handed every piece on and raised after the last, and a
    damaged plate of the right length arrived whole with status 200). One
    that decompresses PAST its length raises at the piece that passes it."""
    want = bare(sha256)
    entry = read_index(path).get(want)
    if entry is None:
        raise FigureError(f"{Path(path).name}: holds no figure {want[:12]}…")
    sha, sent = hashlib.sha256(), 0
    last: bytes | None = None
    with open(path, "rb") as f:
        with pa.CompressedInputStream(pa.PythonFile(_Extent(f, entry.offset, entry.frame_bytes), mode="r"),
                                      "zstd") as plain:
            while True:
                try:
                    piece = plain.read(chunk)
                except (pa.ArrowException, OSError) as e:
                    # zstd's own error names no plate (as in `walk`)
                    raise FigureError(f"{Path(path).name}: figure {want[:12]}… does not decompress "
                                      f"({str(e)[:120]})") from None
                if not piece:
                    break
                sent += len(piece)
                if sent > entry.bytes:
                    # a frame that decompresses to more than its index states is
                    # stopped HERE, not at its end: a few bytes of zstd can state
                    # gigabytes, and the receiver writes what it is handed
                    raise FigureError(f"{Path(path).name}: figure {want[:12]}… decompresses past the "
                                      f"{entry.bytes} bytes its index states")
                sha.update(piece)
                if last is not None:
                    yield last
                last = piece
    if sent != entry.bytes or sha.hexdigest() != want:
        raise FigureError(f"{Path(path).name}: figure {want[:12]}… streamed {sent} bytes hashing to "
                          f"{sha.hexdigest()[:12]}… (its index states {entry.bytes})")
    if last is not None:
        yield last


def walk(path: Path) -> Iterator[tuple[str, bytes]]:
    """Every plate in the container, in hash order. One open, one pass —
    the shape a check wants, where `read_figure` is the shape a reader
    serving one plate wants."""
    index = sorted(read_index(path).items())
    codec = _codec()
    with open(path, "rb") as f:
        for h, entry in index:
            f.seek(entry.offset)
            frame = f.read(entry.frame_bytes)
            try:
                data = bytes(codec.decompress(frame, decompressed_size=entry.bytes))
            except Exception as e:                       # noqa: BLE001
                # zstd's own errors say nothing about WHICH plate: the
                # module that knows the layout is the one that can name it,
                # and a caller checking a container must not have to catch
                # a codec exception to find out one picture is damaged.
                raise FigureError(
                    f"{Path(path).name}: figure {h[:12]}… does not "
                    f"decompress ({type(e).__name__}: {e})") from e
            yield h, data


def verify(path: Path) -> tuple[int, list[str]]:
    """(plates read, the hashes that failed) — one pass over a container.

    THE CHECK'S SHAPE, and it lives here because this module owns what a
    broken container looks like. A plate that will not decompress and a
    plate that decompresses to the wrong bytes are the same finding to
    whoever receives it, and neither may stop the pass: a container with
    one damaged picture must still report the other two hundred as sound.
    """
    index = sorted(read_index(path).items())
    codec = _codec()
    read, failed = 0, []
    with open(path, "rb") as f:
        for h, entry in index:
            f.seek(entry.offset)
            frame = f.read(entry.frame_bytes)
            try:
                data = bytes(codec.decompress(frame, decompressed_size=entry.bytes))
            except Exception:                                # noqa: BLE001
                failed.append(h)
                continue
            read += 1
            if hashlib.sha256(data).hexdigest() != h:
                failed.append(h)
    return read, failed


def held(pack_dir: Path, slice_name: str) -> set[str]:
    """Every hash the slice's containers hold. Used to answer "do we have
    this plate already" without re-reading a book."""
    d = container_dir(pack_dir, slice_name)
    if not d.is_dir():
        return set()
    out: set[str] = set()
    for p in sorted(d.iterdir()):
        if p.is_file() and p.name.endswith(SUFFIX):
            out |= set(read_index(p))
    return out


def containers(pack_dir: Path, slice_name: str) -> list[Path]:
    d = container_dir(pack_dir, slice_name)
    if not d.is_dir():
        return []
    return sorted(p for p in d.iterdir()
                  if p.is_file() and p.name.endswith(SUFFIX))
