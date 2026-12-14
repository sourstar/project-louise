#!/usr/bin/env python3
"""tools/gguf_rename.py — give a GGUF new descriptive metadata (its name, version,
base models), every tensor and every other key left byte for byte.

Made for Nemotron 3.5.1 Embed 1B (operator, 2026-12-14: "call it 3.5.1 bacause
that is what it is, a bug fix of the 3.5 that should have the same weights of 3
with an added image embedding leg"; "Rename inside"). The node's Nemotron-3
text GGUF and 3.5's projector, renamed, are the files the node adopts
(architecture's `hold collection refit --weights NEW --was OLD`) and the
files published on the operator's Hugging Face profile.

    python3 -I tools/gguf_rename.py show FILE.gguf
        # every general.* key: type and value (arrays by length)

    python3 -I tools/gguf_rename.py rename IN.gguf OUT.gguf \\
        --str general.name="Nemotron 3.5.1 Embed 1B" --str general.version=3.5.1 \\
        --u32 general.base_model.count=2 \\
        --str general.base_model.0.name="Nemotron 3 Embed 1B" \\
        --str general.base_model.0.organization=Nvidia \\
        --str general.base_model.0.repo_url=https://huggingface.co/nvidia/Nemotron-3-Embed-1B-BF16 \\
        --str general.base_model.1.name="Nemotron 3.5 Embed 1B" ... \\
        [--drop general.base_model.0.version]
        # OUT: IN's keys in IN's order, the named ones given their new values
        # in place, new ones appended, dropped ones left out; the tensor infos
        # and the data copied unchanged. OUT is never overwritten; IN is only read.
        # Prints OUT's sha256 after checking that its tensor infos and data
        # are IN's.

ONLY DESCRIPTIVE KEYS: `general.name`, `general.version`, `general.basename`,
`general.finetune`, `general.size_label`, `general.description`,
`general.author`, `general.organization`, `general.url`, `general.doi`,
`general.uuid`, `general.repo_url`, `general.tags`, `general.languages`, and
the `general.license*`, `general.datasets*`, `general.source.*` and
`general.base_model.*` families. No engine reads them to compute, so the
weights are the same weights. `general.architecture`, `general.alignment`,
`general.file_type`, `general.quantization_version` and `tokenizer.*` are
refused.

THE FORMAT is ggml's docs/gguf.md, versions 2 and 3. A GGUF file holds, in
order:
- the magic number, the version, the tensor count and the key count;
- the keys (name, type, value);
- the tensor infos (name, dims, type, and an offset relative to the data);
- zero padding to `general.alignment` (32 where absent);
- the data.
Only the header changes, and the offsets are relative, so the data is copied
as it is.

WHY NOT gguf-py. llama.cpp's own tool for this, `gguf_new_metadata.py`
(gguf-py), sets only `general.name` and `general.description` among the
`general.*` keys: no version, no base models. Its `GGUFWriter` would also need
the `gguf` package installed on the node. The standard alternative, once a
renamer is wanted beyond these keys, is to extend `gguf_new_metadata.py`
upstream with `--general-version` and the `general.base_model.*` keys. This
file holds no more than the standard library.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import struct
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Callable, Iterable, Mapping

MAGIC = b"GGUF"
VERSIONS = (2, 3)
DEFAULT_ALIGNMENT = 32
MIB = 1 << 20

DESCRIPTIVE_KEYS = frozenset({
    "general.name", "general.version", "general.basename", "general.finetune",
    "general.size_label", "general.description", "general.author",
    "general.organization", "general.url", "general.doi", "general.uuid",
    "general.repo_url", "general.tags", "general.languages",
})
DESCRIPTIVE_PREFIXES = ("general.license", "general.datasets", "general.source.",
                        "general.base_model.")

# gguf.md `gguf_metadata_value_type`
UINT8, INT8, UINT16, INT16, UINT32, INT32, FLOAT32, BOOL, STRING, ARRAY, UINT64, INT64, FLOAT64 = range(13)
TYPE_NAMES = {UINT8: "UINT8", INT8: "INT8", UINT16: "UINT16", INT16: "INT16",
              UINT32: "UINT32", INT32: "INT32", FLOAT32: "FLOAT32", BOOL: "BOOL",
              STRING: "STRING", ARRAY: "ARRAY", UINT64: "UINT64", INT64: "INT64",
              FLOAT64: "FLOAT64"}
_SCALAR = {UINT8: "<B", INT8: "<b", UINT16: "<H", INT16: "<h", UINT32: "<I", INT32: "<i",
           FLOAT32: "<f", BOOL: "<B", UINT64: "<Q", INT64: "<q", FLOAT64: "<d"}


class GGUFError(ValueError):
    """Not a GGUF this tool reads, or not a rename it makes."""


def is_descriptive(key: str) -> bool:
    return key in DESCRIPTIVE_KEYS or key.startswith(DESCRIPTIVE_PREFIXES)


class _Reader:
    """Reads a header forward, keeping every byte it read."""

    def __init__(self, f: BinaryIO) -> None:
        self.f, self.buf = f, bytearray()

    def take(self, n: int) -> bytes:
        got = self.f.read(n)
        if len(got) != n:
            raise GGUFError("the file ends inside its header")
        self.buf += got
        return got

    def unpack(self, fmt: str) -> Any:
        return struct.unpack(fmt, self.take(struct.calcsize(fmt)))[0]

    def string(self) -> bytes:
        return self.take(self.unpack("<Q"))


def _skip_value(r: _Reader, vtype: int, depth: int = 0) -> None:
    if vtype in _SCALAR:
        r.take(struct.calcsize(_SCALAR[vtype]))
    elif vtype == STRING:
        r.string()
    elif vtype == ARRAY:
        if depth:
            raise GGUFError("an array of arrays")
        items, count = r.unpack("<I"), r.unpack("<Q")
        if items in _SCALAR:
            r.take(struct.calcsize(_SCALAR[items]) * count)
        else:
            for _ in range(count):
                _skip_value(r, items, depth + 1)
    else:
        raise GGUFError(f"value type {vtype} is not GGUF's")


@dataclass(frozen=True)
class Entry:
    key: str
    vtype: int
    value: bytes            # the value's bytes after its type

    def to_bytes(self) -> bytes:
        k = self.key.encode("utf-8")
        return struct.pack("<Q", len(k)) + k + struct.pack("<I", self.vtype) + self.value


@dataclass(frozen=True)
class Header:
    version: int
    n_tensors: int
    entries: tuple[Entry, ...]
    tensors: bytes          # the tensor infos, byte for byte
    data_start: int

    @property
    def alignment(self) -> int:
        return alignment_of(self.entries)

    def get(self, key: str) -> Entry | None:
        return next((e for e in self.entries if e.key == key), None)


def alignment_of(entries: Iterable[Entry]) -> int:
    for e in entries:
        if e.key == "general.alignment":
            if e.vtype != UINT32:
                raise GGUFError("general.alignment is not a UINT32")
            a = struct.unpack("<I", e.value)[0]
            if a <= 0 or a & (a - 1):
                raise GGUFError(f"general.alignment {a} is not a power of two")
            return a
    return DEFAULT_ALIGNMENT


def read_header(path: Path) -> Header:
    with Path(path).open("rb") as f:
        r = _Reader(f)
        if r.take(4) != MAGIC:
            raise GGUFError(f"{path} is not a GGUF")
        version = r.unpack("<I")
        if version not in VERSIONS:
            raise GGUFError(f"{path}: GGUF version {version} (read: {VERSIONS})")
        n_tensors, n_kv = r.unpack("<Q"), r.unpack("<Q")
        entries = []
        for _ in range(n_kv):
            try:
                key = r.string().decode("utf-8")
            except UnicodeDecodeError:
                raise GGUFError(f"{path}: a key that is not UTF-8") from None
            vtype = r.unpack("<I")
            start = len(r.buf)
            _skip_value(r, vtype)
            entries.append(Entry(key, vtype, bytes(r.buf[start:])))
        start = len(r.buf)
        for _ in range(n_tensors):
            r.string()
            n_dims = r.unpack("<I")
            r.take(8 * n_dims + 4 + 8)
        tensors = bytes(r.buf[start:])
        end = len(r.buf)
    a = alignment_of(entries)
    return Header(version, n_tensors, tuple(entries), tensors, end + (-end) % a)


def header_bytes(version: int, n_tensors: int, entries: Iterable[Entry], tensors: bytes) -> bytes:
    """The header up to the data, its zero padding included."""
    entries = tuple(entries)
    out = (MAGIC + struct.pack("<I", version) + struct.pack("<Q", n_tensors)
           + struct.pack("<Q", len(entries)) + b"".join(e.to_bytes() for e in entries) + tensors)
    return out + b"\0" * ((-len(out)) % alignment_of(entries))


def shown(e: Entry) -> str:
    """A key's type and value, as `show` prints it."""
    v, t = e.value, e.vtype
    if t == STRING:
        n = struct.unpack("<Q", v[:8])[0]
        return f"STRING {v[8:8 + n].decode('utf-8', 'replace')!r}"
    if t == ARRAY:
        items, count = struct.unpack("<IQ", v[:12])
        return f"ARRAY of {count} {TYPE_NAMES.get(items, items)}"
    return f"{TYPE_NAMES[t]} {struct.unpack(_SCALAR[t], v)[0]!r}"


def entry(key: str, vtype: int, value: Any) -> Entry:
    """A STRING or UINT32 key, as `--str` and `--u32` give them."""
    if vtype == STRING:
        b = str(value).encode("utf-8")
        return Entry(key, STRING, struct.pack("<Q", len(b)) + b)
    if vtype == UINT32:
        try:
            return Entry(key, UINT32, struct.pack("<I", int(value)))
        except (ValueError, struct.error):
            raise GGUFError(f"{key}: {value!r} is not a UINT32") from None
    raise GGUFError(f"{key}: type {vtype}")


def _data_digest(path: Path, start: int, sinks: Iterable[Callable[[bytes], Any]] = ()) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        f.seek(start)
        for block in iter(lambda: f.read(MIB), b""):
            h.update(block)
            for sink in sinks:
                sink(block)
    return h.hexdigest()


def rename(src: Path, out: Path, changes: Mapping[str, Entry], drop: Iterable[str] = ()) -> str:
    """Write `out` (see the module's text) and return its sha256. Refused:
    a key that is not descriptive, a dropped key `src` does not hold, a key
    both changed and dropped, an `out` that exists."""
    drop = tuple(drop)
    bad = sorted(k for k in (*changes, *drop) if not is_descriptive(k))
    if bad:
        raise GGUFError(f"{', '.join(bad)}: not descriptive keys; the weights would change")
    if set(changes) & set(drop):
        raise GGUFError(f"{', '.join(sorted(set(changes) & set(drop)))}: both set and dropped")
    out = Path(out)
    if out.exists():
        raise GGUFError(f"{out} exists: a rename never overwrites")
    h = read_header(src)
    held = {e.key for e in h.entries}
    absent = sorted(set(drop) - held)
    if absent:
        raise GGUFError(f"{src} holds no {', '.join(absent)} to drop")
    entries = [changes.get(e.key, e) for e in h.entries if e.key not in drop]
    entries += [changes[k] for k in changes if k not in held]
    tmp = out.with_name(out.name + ".partial")
    whole = hashlib.sha256()
    try:
        with tmp.open("wb") as f:
            head = header_bytes(h.version, h.n_tensors, entries, h.tensors)
            f.write(head)
            whole.update(head)
            copied = _data_digest(src, h.data_start, (f.write, whole.update))
            f.flush()
            os.fsync(f.fileno())
        # what was written, read back: the same tensor infos, the same data
        back = read_header(tmp)
        if back.tensors != h.tensors or back.n_tensors != h.n_tensors:
            raise GGUFError("the tensor infos did not come back as written")
        if _data_digest(tmp, back.data_start) != copied:
            raise GGUFError("the data did not come back as written")
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    return whole.hexdigest()


def _pair(text: str) -> tuple[str, str]:
    key, sep, value = text.partition("=")
    if not sep or not key:
        raise argparse.ArgumentTypeError(f"{text!r}: KEY=VALUE")
    return key, value


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="verb", required=True)
    s = sub.add_parser("show", help="the general.* keys of a GGUF")
    s.add_argument("file", type=Path)
    r = sub.add_parser("rename", help="write a copy with new descriptive keys")
    r.add_argument("src", type=Path)
    r.add_argument("out", type=Path)
    r.add_argument("--str", type=_pair, action="append", default=[], metavar="KEY=VALUE")
    r.add_argument("--u32", type=_pair, action="append", default=[], metavar="KEY=N")
    r.add_argument("--drop", action="append", default=[], metavar="KEY")
    args = p.parse_args(argv)
    try:
        if args.verb == "show":
            h = read_header(args.file)
            print(f"GGUF v{h.version}, {h.n_tensors} tensors, {len(h.entries)} keys, "
                  f"alignment {h.alignment}, data at {h.data_start}")
            for e in h.entries:
                if e.key.startswith("general."):
                    print(f"  {e.key}{' (descriptive)' if is_descriptive(e.key) else ''} {shown(e)}")
            return 0
        changes = {k: entry(k, STRING, v) for k, v in args.str}
        changes.update({k: entry(k, UINT32, v) for k, v in args.u32})
        if not changes and not args.drop:
            raise GGUFError("name a key to set (--str, --u32) or drop (--drop)")
        sha = rename(args.src, args.out, changes, args.drop)
    except (GGUFError, OSError) as e:
        print(f"gguf_rename: {e}", file=sys.stderr)
        return 2
    print(f"{args.out} sha256:{sha}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
