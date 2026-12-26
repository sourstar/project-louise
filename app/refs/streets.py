"""THE STREET MAP (docs/notes/client-interfaces.md §9; operator, 2026-12-26:
"add the streets from OpenStreetMap"): the streets and waters of the whole
world, held by the node, so that nobody else is asked where a reader is.

THE ORIGIN FORM, and why: Protomaps' daily basemap, one PMTiles archive of
vector tiles made from OpenStreetMap, levels 0 to 15, ~140 GB. Not
OpenStreetMap's own planet file: the tiles would have to be cut here, hours of
work for the same streets. Not a region: which one says where the reader is,
and a journey leaves it.
THE LEVELS HELD are 0 to 14 (~70 GB). Counted on 2026-12-25's build: every
street a car drives is on level 14; 15 draws it finer. The archive keeps its
tiles in the order of their numbers, so these are its first bytes: one
download, resumed where it stopped.

REFERENCE DATA (06 §6.5): looked up by position, never ranked, embedded or
exchanged. The licence is the ODbL's (yellow): acknowledged before the first
byte. Each tile and each directory is gzip, whose CRC-32 is checked at every
read; the archive's own checksum is of all 140 GB and says nothing of a part.

    <base>/TERMS.txt, ack.json      the licence and its acknowledgement
    <base>/<build>/tiles, leaves    the archive's first bytes; its directories
    <base>/<build>/built.json       what is held, written last: whole once it is there

PMTiles 3 and Mapbox Vector Tile 2.1 are read here, the little of them that is
needed; the libraries (`pmtiles`, `mapbox-vector-tile`) would be two new
dependencies for ~100 lines of a fixed format.
"""
from __future__ import annotations

import fcntl
import functools
import gzip
import json
import os
import shutil
import struct
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from app import APP_DIR
from app.acquire.spec import Endpoint, RemoteFile, Transport
from app.acquire.transport_https import HttpsTransport
from app.engines import licensing

SOURCE_ID = "streets"
BUILDS = "https://build-metadata.protomaps.dev"
TILES = "https://build.protomaps.com"
#: the archive's own version whose layers and fields are read here
VERSION = "4."
LEVEL = 14
CREDIT = "© OpenStreetMap"
BUILT = "built.json"
_HEAD = 16_384                       # the header and the root directory are within it (PMTiles 3, §4)
#: left free on the disk after the download
SPARE = 20_000_000_000
LEAVES_KEPT = 16


class NotHeld(RuntimeError):
    """In words: why there is no map, or why it is not fetched."""


# ---- PMTiles 3 (github.com/protomaps/PMTiles, spec/v3/spec.md)

@dataclass(frozen=True)
class Header:
    root: tuple[int, int]
    metadata: tuple[int, int]
    leaves: tuple[int, int]
    tiles: tuple[int, int]
    levels: tuple[int, int]


def header(head: bytes) -> Header:
    if head[:8] != b"PMTiles\x03":
        raise NotHeld("the map's archive is not PMTiles version 3")
    f = struct.unpack_from("<11Q", head, 8)
    clustered, inner, outer, kind, low, high = head[96:102]
    if (clustered, inner, outer, kind) != (1, 2, 2, 1):
        raise NotHeld("the map's archive is not vector tiles in order, in gzip")
    return Header(f[0:2], f[2:4], f[4:6], f[6:8], (low, high))


def _varints(b: bytes) -> np.ndarray:
    a = np.frombuffer(b, np.uint8)
    ends = np.flatnonzero(a < 128)
    starts = np.r_[0, ends[:-1] + 1]
    long = ends - starts + 1
    out = np.zeros(len(ends), np.int64)
    for k in range(int(long.max(initial=0))):
        m = long > k
        out[m] |= (a[starts[m] + k].astype(np.int64) & 127) << (7 * k)
    return out


@dataclass(frozen=True)
class Directory:
    ids: np.ndarray
    runs: np.ndarray
    lengths: np.ndarray
    offsets: np.ndarray


def directory(packed: bytes) -> Directory:
    v = _varints(gzip.decompress(packed))
    n = int(v[0])
    if len(v) != 4 * n + 1:
        raise ValueError("a directory of the map is cut short")
    lengths, said = v[2 * n + 1:3 * n + 1], v[3 * n + 1:]
    # 0: right after the one before; so each is the last one stated and the lengths since
    before = np.cumsum(lengths) - lengths
    last = np.maximum.accumulate(np.where(said > 0, np.arange(n), 0))
    return Directory(np.cumsum(v[1:n + 1]), v[n + 1:2 * n + 1], lengths, said[last] - 1 + before - before[last])


def first_of(z: int) -> int:
    return (4 ** z - 1) // 3


def tile_id(z: int, x: int, y: int) -> int:
    """Its place on the Hilbert curve of its level, after all the levels above."""
    n = 1 << z
    d, s = first_of(z), n >> 1
    while s:
        rx, ry = int(bool(x & s)), int(bool(y & s))
        d += s * s * ((3 * rx) ^ ry)
        if not ry:
            if rx:
                x, y = n - 1 - x, n - 1 - y
            x, y = y, x
        s >>= 1
    return d


class Map:
    """One build held: a tile by its number. Read by many threads at once."""

    def __init__(self, folder: Path) -> None:
        self.about: dict[str, Any] = json.loads((folder / BUILT).read_text(encoding="utf-8"))
        self._tiles, self._leaves = (os.open(folder / f, os.O_RDONLY) for f in ("tiles", "leaves"))
        head = os.pread(self._tiles, _HEAD, 0)
        h = header(head)
        self.level: int = self.about["level"]
        self._from = h.tiles[0]
        self._root = directory(head[h.root[0]:sum(h.root)])
        self._kept: OrderedDict[int, Directory] = OrderedDict()
        self._lock = threading.Lock()

    def __del__(self) -> None:
        for fd in (getattr(self, "_tiles", None), getattr(self, "_leaves", None)):
            if fd is not None:
                os.close(fd)

    def _leaf(self, offset: int, length: int) -> Directory:
        with self._lock:
            if (d := self._kept.get(offset)) is not None:
                self._kept.move_to_end(offset)
                return d
        d = directory(os.pread(self._leaves, length, offset))
        with self._lock:
            self._kept[offset] = d
            while len(self._kept) > LEAVES_KEPT:
                self._kept.popitem(last=False)
        return d

    def tile(self, z: int, x: int, y: int) -> bytes | None:
        """Unpacked; None where the map has nothing."""
        if not 0 <= z <= self.level:
            raise ValueError(f"level {z} is not held")
        n, d = tile_id(z, x, y), self._root
        while True:
            k = int(np.searchsorted(d.ids, n, "right")) - 1
            if k < 0:
                return None
            run, length, offset = int(d.runs[k]), int(d.lengths[k]), int(d.offsets[k])
            if run:
                return gzip.decompress(os.pread(self._tiles, length, self._from + offset)) if n < int(d.ids[k]) + run else None
            d = self._leaf(offset, length)


# ---- Mapbox Vector Tile 2.1 (github.com/mapbox/vector-tile-spec), protobuf's wire format

def _fields(b: bytes) -> Iterator[tuple[int, Any]]:
    i, n = 0, len(b)

    def varint() -> int:
        nonlocal i
        x = s = 0
        while True:
            c = b[i]
            i += 1
            x |= (c & 127) << s
            if c < 128:
                return x
            s += 7
    while i < n:
        key = varint()
        wire = key & 7
        if wire == 0:
            yield key >> 3, varint()
            continue
        long = varint() if wire == 2 else {1: 8, 5: 4}[wire]
        yield key >> 3, b[i:i + long]
        i += long


def _packed(b: bytes) -> list[int]:
    out: list[int] = []
    x = s = 0
    for c in b:
        x |= (c & 127) << s
        if c < 128:
            out.append(x)
            x = s = 0
        else:
            s += 7
    return out


def _value(b: bytes) -> str | None:
    """A text: what kind of thing it is. No number or flag is asked for."""
    return next((v.decode("utf-8", "replace") for f, v in _fields(b) if f == 1), None)


def _paths(said: list[int]) -> list[list[tuple[int, int]]]:
    out: list[list[tuple[int, int]]] = []
    x = y = i = 0
    while i < len(said):
        what, times = said[i] & 7, said[i] >> 3
        i += 1
        if what == 7:                                # close the ring
            if out:
                out[-1].append(out[-1][0])
            continue
        for _ in range(times):
            dx, dy = said[i], said[i + 1]
            i += 2
            x += (dx >> 1) ^ -(dx & 1)
            y += (dy >> 1) ^ -(dy & 1)
            if what == 1:
                out.append([])
            out[-1].append((x, y))
    return out


POINT, LINE, AREA = 1, 2, 3


def features(tile: bytes, wanted: dict[str, Callable[[int, dict[str, str]], Any]]) -> Iterator[tuple[Any, list[list[tuple[float, float]]]]]:
    """What `wanted[layer](type, its texts)` gives something for, with its
    lines: 0 to 1 across the tile, a little past its edges."""
    for field, layer in _fields(tile):
        if field != 3:
            continue
        name, keys, values, extent, found = "", [], [], 4096, []
        for f, v in _fields(layer):
            if f == 1:
                name = v.decode("utf-8")
                if name not in wanted:
                    break
            elif f == 2:
                found.append(v)
            elif f == 3:
                keys.append(v.decode("utf-8", "replace"))
            elif f == 4:
                values.append(_value(v))
            elif f == 5:
                extent = v
        if name not in wanted:
            continue
        for raw in found:
            f = dict(_fields(raw))
            t = _packed(f.get(2, b""))
            texts = {keys[k]: values[v] for k, v in zip(t[::2], t[1::2]) if values[v] is not None}
            kind = wanted[name](f.get(3, 0), texts)
            if kind is not None:
                yield kind, [[(x / extent, y / extent) for x, y in p] for p in _paths(_packed(f.get(4, b"")))]


# ---- held, and fetched

def base_of(louise_root: Path) -> Path:
    """`<LOUISE_ROOT>/streets`: a link to a larger disk is as good."""
    return Path(louise_root) / SOURCE_ID


def _builds(base: Path) -> list[Path]:
    """Those held whole, the newest last."""
    return sorted(p.parent for p in Path(base).glob(f"*/{BUILT}"))


@functools.lru_cache(maxsize=2)
def _open(folder: Path, _written: int) -> Map:
    return Map(folder)


def held(base: Path) -> Map:
    """The newest build held whole, once its terms are acknowledged; else NotHeld says why."""
    found = _builds(base)
    if not found:
        raise NotHeld("This node holds no street map (louise node streets get).")
    if (why := licensing.ref_held_back(Path(base), SOURCE_ID)) is not None:
        raise NotHeld(why)
    return _open(found[-1], (found[-1] / BUILT).stat().st_mtime_ns)


def lay_terms(base: Path) -> Path:
    """The ODbL 1.0, byte for byte as the node ships it (app/plugins/step/TERMS.txt)."""
    to = Path(base) / licensing.REF_TERMS
    if not to.is_file():
        to.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(APP_DIR / "plugins" / "step" / "TERMS.txt", to)
    return to


def acknowledge(base: Path) -> dict:
    lay_terms(base)
    return licensing.make_ref_ack(Path(base))


def _span(transport: HttpsTransport, build: str, dest: Path, start: int, length: int, said=None) -> Path:
    if not (dest.is_file() and dest.stat().st_size == length):
        transport.fetch_span(Endpoint(Transport.HTTPS, TILES), RemoteFile(f"{build}.pmtiles"), dest, start, start + length - 1, said=said)
    return dest


def _newest(base: Path, transport: HttpsTransport) -> str:
    """The build begun and still offered, else the newest: a day's build is offered for a week."""
    listing = Path(base) / "builds.json"
    transport.fetch_one(Endpoint(Transport.HTTPS, BUILDS), RemoteFile("builds.json"), listing, 0)
    offered = sorted(b["key"].removesuffix(".pmtiles") for b in json.loads(listing.read_text(encoding="utf-8"))
                     if str(b.get("version", "")).startswith(VERSION) and str(b["key"]).endswith(".pmtiles"))
    offered = [b for b in offered if b.isdigit()]                     # a day; it names a folder here
    if not offered:
        raise NotHeld(f"no build of version {VERSION}x is offered: this node reads no other")
    begun = [b for b in offered if (Path(base) / b).is_dir() and not (Path(base) / b / BUILT).is_file()]
    return begun[-1] if begun else offered[-1]


def _reaches(h: Header, root: Directory, leaves: bytes, leaf: np.ndarray, level: int) -> int:
    """How far into the tiles the levels up to `level` lie. Every directory is read, so checked."""
    past, end = first_of(level + 1), 0
    for k in range(len(root.ids)):
        if root.runs[k]:
            d, m = root, np.arange(len(root.ids)) == k
        elif leaf[k]:
            at = int(root.offsets[k])
            d = directory(leaves[at:at + int(root.lengths[k])])
            m = np.ones(len(d.ids), bool)
        else:
            continue
        m = m & (d.ids < past)
        if m.any():
            end = max(end, int((d.offsets + d.lengths)[m].max()))
    return end


def get(base: Path, *, say: Callable[[str], None] = print, transport: HttpsTransport | None = None, level: int = LEVEL) -> dict[str, Any]:
    """The newest map into `base`, then the ones before it removed. Resumed where it stopped."""
    base = Path(base)
    lay_terms(base)
    if (why := licensing.ref_held_back(base, SOURCE_ID)) is not None:
        raise NotHeld(why)
    transport = transport or HttpsTransport()
    with open(base / ".lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise NotHeld("the street map is being fetched already") from None
        build = _newest(base, transport)
        to = base / build
        if not (to / BUILT).is_file():
            head = _span(transport, build, to / "head", 0, _HEAD).read_bytes()
            h = header(head)
            if h.levels[1] < level:
                raise NotHeld(f"the map's archive ends at level {h.levels[1]}")
            root = directory(head[h.root[0]:sum(h.root)])
            leaf = (root.runs == 0) & (root.ids < first_of(level + 1))
            about = json.loads(gzip.decompress(_span(transport, build, to / "metadata", *h.metadata).read_bytes()))
            leaves = _span(transport, build, to / "leaves", h.leaves[0], int((root.offsets + root.lengths)[leaf].max(initial=0)) or 1).read_bytes()
            size = h.tiles[0] + _reaches(h, root, leaves, leaf, level)
            tiles = to / "tiles"
            have = next((p.stat().st_size for p in (tiles, to / "tiles.part") if p.is_file()), 0)
            free = shutil.disk_usage(to).free
            if have < size and free < size - have + SPARE:
                raise NotHeld(f"the street map needs {(size - have + SPARE) / 1e9:.0f} GB free at {base} ({SPARE / 1e9:.0f} of them left free), "
                              f"and {free / 1e9:.0f} are: {base} may be a link to a larger disk")
            say(f"[streets] {build}: {size / 1e9:.1f} GB, {have / 1e9:.1f} of them here")
            spoke = [time.monotonic()]

            def said(got: int, total: int) -> None:
                if time.monotonic() - spoke[0] >= 60:
                    spoke[0] = time.monotonic()
                    say(f"[streets] {build}: {got / 1e9:.1f} of {total / 1e9:.1f} GB")
            _span(transport, build, tiles, 0, size, said)
            built = {"build": build, "level": level, "bytes": size + len(leaves), "as_of": about.get("planetiler:osm:osmosisreplicationtime"), "origin": f"{TILES}/{build}.pmtiles"}
            tmp = to / f".{BUILT}"
            tmp.write_text(json.dumps(built), encoding="utf-8")
            os.replace(tmp, to / BUILT)
        for old in base.iterdir():                                    # those before it, and one begun that is offered no more
            if old.is_dir() and old.name.isdigit() and old.name != build:
                shutil.rmtree(old, ignore_errors=True)
        return json.loads((to / BUILT).read_text(encoding="utf-8"))
