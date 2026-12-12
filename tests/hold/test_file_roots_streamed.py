"""A file's pieces root is never taken by reading the file whole (operator,
2026-12-11: "This snapshot fix must be integrated in RAGE").

The Met's figures containers run to 53 GB; `snapshot._figures_shards` read
each with `read_bytes` and the snapshot was killed at its 16 GiB cap. Every
root of a file goes through `shard.file_root` (`pieces_root_of`, a block at a
time); `pieces_root(bytes)` is called nowhere in app/, tools/ or deploy/ but
inside app/hold/shard.py itself.
"""
from __future__ import annotations

import ast
from pathlib import Path

from app.hold import shard as shard_mod

ROOT = Path(__file__).resolve().parents[2]
ALLOWED = {Path("app/hold/shard.py")}


def _calls(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", None)
            if name == "pieces_root":
                yield node.lineno


def test_no_module_takes_a_root_from_a_whole_file():
    found = []
    for top in ("app", "tools", "deploy"):
        for p in (ROOT / top).rglob("*.py"):
            rel = p.relative_to(ROOT)
            if rel in ALLOWED:
                continue
            found += [f"{rel}:{n}" for n in _calls(ast.parse(p.read_text(encoding="utf-8")))]
    assert not found, ("pieces_root(bytes) on a file's contents: use shard.file_root(path), "
                       f"which streams it: {found}")


def test_file_root_equals_the_whole_file_root(tmp_path):
    for size in (0, 1, shard_mod.BLOCK, shard_mod.BLOCK + 1, 5 * shard_mod.BLOCK + 7, 64 * shard_mod.BLOCK):
        p = tmp_path / f"f{size}"
        data = bytes((i * 31 + size) % 251 for i in range(size))
        p.write_bytes(data)
        assert shard_mod.file_root(p) == (shard_mod.pieces_root(data), size), size


def test_member_files_never_read_a_large_file_whole(tmp_path, monkeypatch):
    big = tmp_path / "figures" / "all"
    big.mkdir(parents=True)
    f = big / "00001.fig.zst"
    data = bytes(range(256)) * (4 * shard_mod.BLOCK // 256 + 3)
    f.write_bytes(data)
    real = Path.read_bytes

    def guarded(self):
        assert self.stat().st_size <= shard_mod.BLOCK, f"read whole: {self}"
        return real(self)
    monkeypatch.setattr(Path, "read_bytes", guarded)
    (m,) = shard_mod.member_files(tmp_path, ["figures/all/00001.fig.zst"])
    assert (m.root, m.bytes) == (shard_mod.pieces_root(data), len(data))
