#!/usr/bin/env python3
"""Qwen4-35B-A3B's comparison arm (the operator, 2026-12-04: "1 as default and prepare 2 for speed comparison";
docs/notes/qwen4.md): bartowski's Q4_K_M, byte for byte, but for its 160 hyper-connection tensors (`blk.N.hc_*`),
which it holds at Q8_0, here at F16 from bartowski's own BF16 conversion of Qwen's weights.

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

  python tools/qwen4_hc16.py --gguf-py <llama.cpp>/gguf-py BASE_Q4_K_M.gguf OUT.gguf \\
      --bf16-url https://huggingface.co/bartowski/Qwen4-35B-A3B-GGUF/resolve/<commit>/Qwen4-35B-A3B-bf16/...-0000N-of-00004.gguf ... \\
      --cache /data/louise-cache/qwen4-bf16-ranges
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import urllib.request
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

#: the hyper-connection tensors: blk.N.hc_attn_up, hc_attn_down_inject, hc_ffn_up, hc_ffn_down_inject
HC = re.compile(r"^blk\.\d+\.hc_[a-z_]+\.weight$")
#: Qwen4-35B-A3B: four hc tensors in each of its 40 layers (the MTP block, blk.40, has none)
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


def hc_names(names: Iterable[str]) -> list[str]:
    return sorted(n for n in names if HC.match(n))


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

def _range(url: str, start: int, end: int) -> bytes:
    """Bytes [start, end) of `url`."""
    req = urllib.request.Request(url, headers={"Range": f"bytes={start}-{end - 1}"})
    with urllib.request.urlopen(req, timeout=600) as r:      # a pinned https URL
        if r.status != 206:
            raise OSError(f"{url}: HTTP {r.status} for a range, not 206")
        data = r.read()
    if len(data) != end - start:
        raise OSError(f"{url}: {len(data)} bytes for a range of {end - start}")
    return data


def _size(url: str) -> int:
    req = urllib.request.Request(url, method="HEAD")
    with urllib.request.urlopen(req, timeout=120) as r:      # a pinned https URL
        n = r.headers.get("Content-Length") or r.headers.get("X-Linked-Size")
    if not n:
        raise OSError(f"{url}: no size")
    return int(n)


def remote_reader(gguf: Any, url: str, cache: Path, wanted: re.Pattern[str], head: int = 64 << 20) -> Any:
    """A GGUFReader over a sparse local file holding only the shard's header and the tensors `wanted` names: the
    header is fetched in growing ranges (`head` bytes first, doubled until gguf-py parses it), then each wanted
    tensor's bytes."""
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / url.rsplit("/", 1)[1]
    size = _size(url)
    done = path.with_suffix(path.suffix + ".fetched")
    if not done.exists():
        with open(path, "wb") as f:
            f.truncate(size)
        while True:
            n = min(head, size)
            with open(path, "r+b") as f:
                f.write(_range(url, 0, n))
            try:
                reader = gguf.GGUFReader(path)
                break
            except Exception:                                # noqa: BLE001 — the header is longer: fetch more
                if n == size:
                    raise
                head *= 2
        for t in reader.tensors:
            if wanted.match(t.name):
                with open(path, "r+b") as f:
                    f.seek(t.data_offset)
                    f.write(_range(url, t.data_offset, t.data_offset + t.n_bytes))
        done.write_text(url + "\n", encoding="utf-8")
    return gguf.GGUFReader(path)


def collect_swaps(gguf: Any, base: Any, sources: Sequence[tuple[str, Any]], expected: int = HC_COUNT) -> dict[str, Swap]:
    """Each hc tensor of `base`, from the BF16 source that holds it, as F16 - checked: the same shape, BF16 at the
    source, every one found, and as many as expected."""
    want = hc_names(t.name for t in base.tensors)
    if len(want) != expected:
        raise SystemExit(f"the base holds {len(want)} hc tensors, not {expected}")
    shapes = {t.name: [int(d) for d in t.shape] for t in base.tensors}
    swaps: dict[str, Swap] = {}
    for label, reader in sources:
        for t in reader.tensors:
            if t.name not in shapes or not HC.match(t.name):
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
        sources = [(u, remote_reader(gguf, u, args.cache, HC)) for u in args.bf16_url]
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
