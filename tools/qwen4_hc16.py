#!/usr/bin/env python3
"""Qwen4-35B-A3B's comparison arm (the operator, 2026-12-04: "1 as default and prepare 2 for speed comparison";
docs/notes/qwen4.md): bartowski's Q4_K_M, byte for byte, but for its 160 hyper-connection matrices (`blk.N.hc_*`),
which it holds at Q8_0, here at F16 from bartowski's own BF16 conversion of Qwen's weights. Its hc norms stay F32.

The two arms then differ in nothing but the hyper-connections' precision: the speed comparison measures that alone.
Every other tensor keeps its type and its bytes; every metadata key is copied by gguf-py's own copier
(`gguf.scripts.gguf_new_metadata.copy_with_new_metadata`), with a reader whose tensor list carries the swap.

BF16 -> F16 is exact for every value in F16's normal range (F16 keeps 11 significant bits, BF16 8); a value under
it is counted (`inexact`), one over it refuses the swap. F16 because that is the 16-bit type the SYCL backend
multiplies natively: with oneDNN off (invariant 12) a BF16 weight takes a conversion path.

The BF16 tensors come from the four BF16 shards, either local (`--bf16 FILE ...`) or remote (`--bf16-url URL ...
--cache DIR`): then only each shard's header and the hc tensors' bytes are fetched with HTTP ranges, into sparse
files, about 1.1 GB instead of 113 GB. A range cannot be checked against the shard's sha256; each swapped tensor's
sha256 goes in the manifest written beside the output (OUT.json), with the base's and the output's.

The ranges are asked for in pieces of 8 MiB, eight in flight (`--workers`), each piece asked again from its first
missing byte when the connection drops; a ledger beside each sparse file (`<shard>.pieces`) names the pieces on
disk, so a rerun asks only for the rest. Measured on the node (2026-12-04): Hugging Face's CDN gave one connection
~3 MiB/s and eight ~16 MiB/s together, and dropped the first run's single 64 MB header range after 9.4 MB, with
nothing kept.

  python tools/qwen4_hc16.py --gguf-py <llama.cpp>/gguf-py BASE_Q4_K_M.gguf OUT.gguf \\
      --bf16-url https://huggingface.co/bartowski/Qwen4-35B-A3B-GGUF/resolve/<commit>/Qwen4-35B-A3B-bf16/...-0000N-of-00004.gguf ... \\
      --cache /data/louise-cache/qwen4-bf16-ranges
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

#: the hyper-connection tensors of a block: hc_attn_up, hc_attn_down_inject, hc_ffn_up, hc_ffn_down_inject, and
#: the 1-D hc_attn_norm, hc_ffn_norm
HC = re.compile(r"^blk\.\d+\.hc_[a-z_]+\.weight$")
#: what is swapped: the hc tensors the base holds at this type. In bartowski's file (its own header,
#: tests/fixtures/qwen4/...tensors.tsv) that is the four hc matrices of each of the 40 layers. Left as they are: the
#: 82 hc norms, at F32 (F16 would lose precision), and the MTP block's (blk.40, Q4_0), which only llama.cpp's MTP
#: graph reads and our model files do not ask for.
SWAP_FROM = "Q8_0"
HC_COUNT = 160
F16_MAX = 65504.0
F16_MIN_NORMAL = 2.0 ** -14


@dataclass
class Swap:
    """One tensor's conversion, said in the manifest."""
    name: str
    shape: list[int]
    source: str
    bf16_sha256: str
    f16_sha256: str
    max_abs: float
    inexact: int
    data: Any = field(default=None, repr=False)


def bf16_to_f16(raw: np.ndarray) -> tuple[np.ndarray, float, int]:
    """BF16 bit patterns (uint16) to F16: the values, their largest magnitude and how many are not exact (under
    F16's normal range). A value over F16's range raises: it would become inf."""
    f32 = (raw.astype(np.uint32) << 16).view(np.float32)
    if not np.all(np.isfinite(f32)):
        raise ValueError("a BF16 value is not finite")
    max_abs = float(np.max(np.abs(f32))) if f32.size else 0.0
    if max_abs > F16_MAX:
        raise ValueError(f"a value of {max_abs:g} is over F16's range")
    f16 = f32.astype(np.float16)
    inexact = int(np.count_nonzero(f16.astype(np.float32) != f32))
    return f16, max_abs, inexact


def to_swap(tensors: Iterable[tuple[str, str]]) -> list[str]:
    """Of (name, type name) pairs, the hc tensors held at SWAP_FROM: the ones that become F16."""
    return sorted(n for n, typ in tensors if HC.match(n) and typ == SWAP_FROM)


class SwappedReader:
    """A GGUFReader's fields, endianness and tensors, with the swapped tensors in their place: what
    `copy_with_new_metadata` reads."""

    def __init__(self, base: Any, swaps: dict[str, Swap], f16_type: Any) -> None:
        self.fields = base.fields
        self.endianess = base.endianess
        self.tensors = [_F16Tensor(t.name, f16_type, swaps[t.name].data) if t.name in swaps else t
                        for t in base.tensors]


@dataclass
class _F16Tensor:
    name: str
    tensor_type: Any
    data: np.ndarray

    @property
    def n_bytes(self) -> int:
        return int(self.data.nbytes)


# ------------------------------------------------------------------ reading the BF16 source

#: a range is asked for in pieces of this size, each its own request: a dropped connection costs at most a piece
PIECE = 8 << 20
#: pieces in flight (threads: the work is the network's)
WORKERS = 8
#: tries in a row that write no byte before a piece fails
STALLS = 6
READ = 1 << 20
#: what another try may cure: a dropped connection, a timeout, a short answer (`IncompleteRead`)
RETRY = (OSError, http.client.HTTPException)
_sleep = time.sleep

# Not reinvented: HTTP range requests (RFC 9110 §14) and a ledger of written pieces, which is aria2's control file
# and BitTorrent's piece map in small. aria2c itself resumes and splits whole files only, not a list of ranges;
# fsspec's HTTPFileSystem (huggingface_hub's HfFileSystem) reads ranges at random but neither keeps a sparse copy
# across runs nor asks in parallel, and would be a new dependency. Worth adopting if a second tool needs ranges.


class RangeRefused(OSError):
    """The server answered a range with something other than 206: another try cannot help."""


def _open_range(url: str, start: int, end: int) -> Any:
    """The open answer to a request for bytes [start, end) of `url`."""
    req = urllib.request.Request(url, headers={"Range": f"bytes={start}-{end - 1}"})
    r = urllib.request.urlopen(req, timeout=120)             # a pinned https URL
    if r.status != 206:
        r.close()
        raise RangeRefused(f"{url}: HTTP {r.status} for a range, not 206")
    return r


def _final(e: BaseException) -> bool:
    """A refused range, or an HTTP answer that is not a timeout, a throttle or a server's error."""
    if isinstance(e, RangeRefused):
        return True
    return isinstance(e, urllib.error.HTTPError) and e.code < 500 and e.code not in (408, 429)


def _read(r: Any, n: int) -> tuple[bytes, str]:
    try:
        chunk = r.read(n)
    except RETRY as e:
        return b"", f"{type(e).__name__}: {e}"
    return chunk, "" if chunk else "the answer ended early"


def _pwrite_all(fd: int, data: bytes, pos: int) -> None:
    view = memoryview(data)
    while view:
        n = os.pwrite(fd, view, pos)
        view, pos = view[n:], pos + n


def fetch_piece(url: str, fd: int, start: int, end: int, *, stalls: int = STALLS) -> None:
    """Bytes [start, end) of `url`, written at the same offsets of `fd`. A dropped connection or a short answer is
    asked again from the first byte not yet written; `stalls` tries in a row that write nothing fail the piece. A
    disk's error is not the network's: it is not retried."""
    pos, idle = start, 0
    while pos < end:
        before, why = pos, ""
        try:
            r = _open_range(url, pos, end)
        except RETRY as e:
            if _final(e):
                raise
            r, why = None, f"{type(e).__name__}: {e}"
        if r is not None:
            with r:
                while pos < end:
                    chunk, why = _read(r, min(READ, end - pos))
                    if not chunk:
                        break
                    _pwrite_all(fd, chunk, pos)
                    pos += len(chunk)
        if pos < end:
            idle = 0 if pos > before else idle + 1
            if idle >= stalls:
                raise OSError(f"{url}: bytes {pos}-{end - 1}: nothing written in {stalls} tries in a row ({why})")
            _sleep(min(2.0 ** idle, 30.0))


class Ledger:
    """The pieces of a sparse copy that are on disk, kept beside it (`<file>.pieces`): its URL on the first line,
    then one "start end" a line, each written only after its piece's bytes are synced. A line cut short by a crash
    (no newline) is not counted; a copy of another size or URL starts again."""

    def __init__(self, path: Path, url: str, size: int) -> None:
        self.path = Path(str(path) + ".pieces")
        self.lock = threading.Lock()
        self.done: set[tuple[int, int]] = set()
        lines = self.path.read_text(encoding="utf-8").split("\n") if self.path.exists() else []
        if path.exists() and path.stat().st_size == size and lines[:1] == [url]:
            for line in lines[1:-1]:                         # the last: "" after a newline, or a cut line
                a, b = line.split()
                self.done.add((int(a), int(b)))
            if lines[-1]:                                    # the cut line goes, or the next piece's would join it
                self.path.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
        else:
            with open(path, "wb") as f:
                f.truncate(size)
            self.path.write_text(url + "\n", encoding="utf-8")

    def add(self, piece: tuple[int, int]) -> None:
        with self.lock, open(self.path, "a", encoding="utf-8") as f:
            f.write(f"{piece[0]} {piece[1]}\n")
            f.flush()
            os.fsync(f.fileno())
            self.done.add(piece)


def pieces(start: int, end: int, size: int | None = None) -> list[tuple[int, int]]:
    size = size or PIECE
    return [(a, min(a + size, end)) for a in range(start, end, size)]


def fetch(url: str, fd: int, ledger: Ledger, ranges: Iterable[tuple[int, int]], workers: int = WORKERS) -> int:
    """Every piece of `ranges` the ledger does not hold, `workers` at a time: the bytes fetched. A piece that fails
    fails the call once the others in flight are done, and they stay in the ledger."""
    todo = sorted({p for a, b in ranges for p in pieces(a, b)} - ledger.done)

    def one(p: tuple[int, int]) -> int:
        fetch_piece(url, fd, *p)
        getattr(os, "fdatasync", os.fsync)(fd)
        ledger.add(p)
        return p[1] - p[0]

    with ThreadPoolExecutor(max(1, workers)) as pool:
        return sum(pool.map(one, todo))


def _size(url: str, tries: int = STALLS) -> int:
    for i in range(tries):
        try:
            req = urllib.request.Request(url, method="HEAD")
            with urllib.request.urlopen(req, timeout=120) as r:      # a pinned https URL
                n = r.headers.get("Content-Length") or r.headers.get("X-Linked-Size")
            break
        except RETRY as e:
            if _final(e) or i == tries - 1:
                raise
            _sleep(min(2.0 ** i, 30.0))
    if not n:
        raise OSError(f"{url}: no size")
    return int(n)


def remote_reader(gguf: Any, url: str, cache: Path, wanted: re.Pattern[str], head: int = PIECE,
                  workers: int = WORKERS) -> Any:
    """A GGUFReader over a sparse local file holding only the shard's header and the tensors `wanted` names: the
    header is fetched in growing ranges (`head` bytes first, doubled until gguf-py parses all of it), then each
    wanted tensor's bytes. A rerun asks only for the pieces not yet on disk."""
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / url.rsplit("/", 1)[1]
    done = path.with_suffix(path.suffix + ".fetched")
    if not done.exists():
        size = _size(url)
        ledger = Ledger(path, url, size)
        fd = os.open(path, os.O_RDWR)
        try:
            while True:
                n = min(head, size)
                fetch(url, fd, ledger, [(0, n)], workers)
                try:
                    reader = gguf.GGUFReader(path)
                except Exception:                            # cut short: the header is longer
                    if n == size:
                        raise
                    reader = None
                if reader is not None and reader.data_offset <= n:    # else it read on into the holes' zeros
                    break
                head *= 2
            fetch(url, fd, ledger, [(t.data_offset, t.data_offset + t.n_bytes)
                                    for t in reader.tensors if wanted.match(t.name)], workers)
        finally:
            os.close(fd)
        done.write_text(url + "\n", encoding="utf-8")
    return gguf.GGUFReader(path)


def collect_swaps(gguf: Any, base: Any, sources: Sequence[tuple[str, Any]], expected: int = HC_COUNT) -> dict[str, Swap]:
    """Each hc tensor `base` holds at SWAP_FROM, from the BF16 source that holds it, as F16 - checked: the same
    shape, BF16 at the source, every one found, and as many as expected."""
    want = to_swap((t.name, t.tensor_type.name) for t in base.tensors)
    if len(want) != expected:
        raise SystemExit(f"the base holds {len(want)} hc tensors at {SWAP_FROM}, not {expected}")
    wanted = set(want)
    shapes = {t.name: [int(d) for d in t.shape] for t in base.tensors if t.name in wanted}
    swaps: dict[str, Swap] = {}
    for label, reader in sources:
        for t in reader.tensors:
            if t.name not in shapes:
                continue
            if t.tensor_type != gguf.GGMLQuantizationType.BF16:
                raise SystemExit(f"{t.name} is {t.tensor_type.name} in {label}, not BF16")
            if [int(d) for d in t.shape] != shapes[t.name]:
                raise SystemExit(f"{t.name}: shape {list(t.shape)} in {label}, {shapes[t.name]} in the base")
            np_dims = tuple(reversed([int(d) for d in t.shape]))
            raw = np.frombuffer(np.ascontiguousarray(t.data).tobytes(), dtype=np.uint16).reshape(np_dims)
            f16, max_abs, inexact = bf16_to_f16(raw)
            swaps[t.name] = Swap(t.name, shapes[t.name], label, hashlib.sha256(raw.tobytes()).hexdigest(),
                                 hashlib.sha256(f16.tobytes()).hexdigest(), max_abs, inexact, f16)
    missing = sorted(set(want) - set(swaps))
    if missing:
        raise SystemExit(f"not in the BF16 source: {', '.join(missing[:5])}{' ...' if len(missing) > 5 else ''}")
    return swaps


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(64 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--gguf-py", type=Path, help="llama.cpp's gguf-py directory, when gguf is not installed")
    ap.add_argument("base", type=Path, help="bartowski's Qwen4-35B-A3B-Q4_K_M.gguf")
    ap.add_argument("out", type=Path)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--bf16", type=Path, nargs="+", help="the BF16 shards, local")
    src.add_argument("--bf16-url", nargs="+", help="the BF16 shards' pinned URLs: only header and hc bytes fetched")
    ap.add_argument("--cache", type=Path, help="where the sparse remote shards are kept (with --bf16-url)")
    ap.add_argument("--workers", type=int, default=WORKERS, help="ranges in flight (with --bf16-url)")
    ap.add_argument("--expected", type=int, default=HC_COUNT)
    args = ap.parse_args(argv)
    if args.gguf_py:
        sys.path.insert(0, str(args.gguf_py))
    import gguf
    from gguf.scripts.gguf_new_metadata import copy_with_new_metadata

    base = gguf.GGUFReader(args.base)
    if args.bf16_url:
        if args.cache is None:
            raise SystemExit("--bf16-url needs --cache")
        sources = [(u, remote_reader(gguf, u, args.cache, HC, workers=args.workers)) for u in args.bf16_url]
    else:
        sources = [(str(p), gguf.GGUFReader(p)) for p in args.bf16]
    swaps = collect_swaps(gguf, base, sources, args.expected)

    arch = base.fields["general.architecture"].contents()
    writer = gguf.GGUFWriter(args.out, arch=arch, endianess=base.endianess)
    alignment = base.fields.get("general.alignment")
    if alignment is not None:
        writer.data_alignment = alignment.contents()
    copy_with_new_metadata(SwappedReader(base, swaps, gguf.GGMLQuantizationType.F16), writer, {}, [])

    manifest = {
        "base": {"path": str(args.base), "sha256": sha256_file(args.base)},
        "out": {"path": str(args.out), "sha256": sha256_file(args.out), "bytes": args.out.stat().st_size},
        "swapped": [{k: v for k, v in vars(s).items() if k != "data"} for s in swaps.values()],
        "inexact": sum(s.inexact for s in swaps.values()),
    }
    Path(str(args.out) + ".json").write_text(json.dumps(manifest, indent=1) + "\n", encoding="utf-8")
    print(f"{len(swaps)} hc tensors at F16; {manifest['inexact']} values not exact; out sha256 {manifest['out']['sha256']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
