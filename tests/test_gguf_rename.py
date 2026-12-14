"""tools/gguf_rename.py: new descriptive metadata, every tensor and every other
key byte for byte. The expected files are written here by hand from ggml's
docs/gguf.md, independently of the tool: the renamed file must equal, byte
for byte, the file written directly with the new keys."""
from __future__ import annotations

import hashlib
import struct
from pathlib import Path

import pytest

from tools import gguf_rename as gr

STRING, UINT32, FLOAT32, ARRAY = 8, 4, 6, 9
DATA = bytes(range(256)) * 3


def _s(text: str) -> bytes:
    b = text.encode("utf-8")
    return struct.pack("<Q", len(b)) + b


def _kv(key: str, vtype: int, value: bytes) -> bytes:
    return _s(key) + struct.pack("<I", vtype) + value


def write_gguf(path: Path, kvs: list[bytes], *, alignment: int = 32, data: bytes = DATA) -> Path:
    tensors = (_s("token_embd.weight") + struct.pack("<I", 2) + struct.pack("<QQ", 8, 8)
               + struct.pack("<I", 0) + struct.pack("<Q", 0)
               + _s("output_norm.weight") + struct.pack("<I", 1) + struct.pack("<Q", 64)
               + struct.pack("<I", 0) + struct.pack("<Q", 512))
    head = b"GGUF" + struct.pack("<I", 3) + struct.pack("<Q", 2) + struct.pack("<Q", len(kvs))
    head += b"".join(kvs) + tensors
    head += b"\0" * ((-len(head)) % alignment)
    path.write_bytes(head + data)
    return path


def kvs(alignment: int | None = None, name: str = "Nemotron 3 Embed 1B") -> list[bytes]:
    out = [_kv("general.architecture", STRING, _s("llama")),
           _kv("general.name", STRING, _s(name)),
           _kv("general.base_model.count", UINT32, struct.pack("<I", 1)),
           _kv("general.base_model.0.name", STRING, _s("Ministral 3 3B Instruct 2512")),
           _kv("general.base_model.0.version", STRING, _s("2512")),
           _kv("llama.embedding_length", UINT32, struct.pack("<I", 2048)),
           _kv("tokenizer.ggml.tokens", ARRAY,
               struct.pack("<IQ", STRING, 3) + _s("<s>") + _s("a") + _s("b")),
           _kv("tokenizer.ggml.scores", ARRAY,
               struct.pack("<IQ", FLOAT32, 3) + struct.pack("<3f", 0.0, -1.5, -2.25))]
    if alignment is not None:
        out.insert(1, _kv("general.alignment", UINT32, struct.pack("<I", alignment)))
    return out


ARGS = ["--str", "general.name=Nemotron 3.5.1 Embed 1B", "--str", "general.version=3.5.1",
        "--u32", "general.base_model.count=2",
        "--str", "general.base_model.0.name=Nemotron 3 Embed 1B",
        "--str", "general.base_model.1.name=Nemotron 3.5 Embed 1B",
        "--drop", "general.base_model.0.version"]


@pytest.mark.parametrize("alignment", [None, 64])
def test_the_renamed_file_is_the_file_written_with_the_new_keys(tmp_path, alignment, capsys):
    src = write_gguf(tmp_path / "n3.gguf", kvs(alignment), alignment=alignment or 32)
    before = src.read_bytes()
    out = tmp_path / "n351.gguf"
    assert gr.main(["rename", str(src), str(out), *ARGS]) == 0
    want = kvs(alignment, name="Nemotron 3.5.1 Embed 1B")
    i = 2 if alignment is None else 3                       # general.base_model.count
    want[i] = _kv("general.base_model.count", UINT32, struct.pack("<I", 2))
    want[i + 1] = _kv("general.base_model.0.name", STRING, _s("Nemotron 3 Embed 1B"))
    del want[i + 2]                                          # .0.version dropped
    want += [_kv("general.version", STRING, _s("3.5.1")),
             _kv("general.base_model.1.name", STRING, _s("Nemotron 3.5 Embed 1B"))]
    expected = write_gguf(tmp_path / "expected.gguf", want, alignment=alignment or 32)
    assert out.read_bytes() == expected.read_bytes()
    assert src.read_bytes() == before, "the source is only read"
    sha = hashlib.sha256(out.read_bytes()).hexdigest()
    assert capsys.readouterr().out.strip() == f"{out} sha256:{sha}"
    assert not list(tmp_path.glob("*.partial"))


def test_show_lists_the_general_keys(tmp_path, capsys):
    src = write_gguf(tmp_path / "n3.gguf", kvs())
    assert gr.main(["show", str(src)]) == 0
    text = capsys.readouterr().out
    assert "general.name (descriptive) STRING 'Nemotron 3 Embed 1B'" in text
    assert "general.architecture STRING 'llama'" in text and "tokenizer" not in text


@pytest.mark.parametrize("args, why", [
    (["--str", "general.architecture=mistral3"], "not descriptive"),
    (["--str", "tokenizer.ggml.pre=x"], "not descriptive"),
    (["--drop", "general.alignment"], "not descriptive"),
    (["--drop", "general.version"], "holds no general.version"),
    (["--str", "general.name=x", "--drop", "general.name"], "both set and dropped"),
    (["--u32", "general.base_model.count=two"], "not a UINT32"),
    ([], "name a key"),
])
def test_what_would_change_the_weights_or_cannot_be_done_is_refused(tmp_path, capsys, args, why):
    src = write_gguf(tmp_path / "n3.gguf", kvs(64), alignment=64)
    out = tmp_path / "o.gguf"
    assert gr.main(["rename", str(src), str(out), *args]) == 2
    assert why in capsys.readouterr().err and not out.exists()


def test_an_existing_output_is_never_overwritten(tmp_path, capsys):
    src = write_gguf(tmp_path / "n3.gguf", kvs())
    out = tmp_path / "o.gguf"
    out.write_bytes(b"keep")
    assert gr.main(["rename", str(src), str(out), "--str", "general.name=x"]) == 2
    assert out.read_bytes() == b"keep" and "never overwrites" in capsys.readouterr().err


def test_a_file_that_is_not_a_gguf_is_refused(tmp_path, capsys):
    bad = tmp_path / "x.gguf"
    bad.write_bytes(b"GGML" + bytes(64))
    assert gr.main(["rename", str(bad), str(tmp_path / "o.gguf"), "--str", "general.name=x"]) == 2
    assert "not a GGUF" in capsys.readouterr().err
