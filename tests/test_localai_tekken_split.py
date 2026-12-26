"""Patch 0068 / llama.cpp 1063: the tekken / pixtral split runs without std::regex.

2026-12-23, 18:19-18:22Z: Nemotron 3.5.1 Embed 1B (tokenizer.ggml.pre "pixtral") died eight times on one
wikipedia-nemo chunk holding a run of 65,536 spaces. Its pre-tokenizer regex had no custom split, and
libstdc++'s std::regex recursed once per character (_Executor::_M_dfs, 32,698 frames) past the gRPC worker's
8 MB stack. The split must stay byte for byte the fallback's, or the space moves (invariant 1): check.sh beside
the patch compares every offset on 404,681 inputs.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCHES = ROOT / "deploy" / "localai" / "patches"
MAIL = "v520/engine/0068-fix-llama-cpp-the-tekken-pixtral-split-runs-without-.patch"
INNER = "backend/cpp/llama-cpp/patches/1063-tekken-split-without-std-regex.patch"
#: LLAMA_VOCAB_PRE_TYPE_TEKKEN's regex in llama.cpp 7c02357 src/llama-vocab.cpp:440, as C++ source
TEKKEN = ('"[^\\\\r\\\\n\\\\p{L}\\\\p{N}]?((?=[\\\\p{L}\\\\p{M}])([^a-z]))*((?=[\\\\p{L}\\\\p{M}])([^A-Z]))+'
          '|[^\\\\r\\\\n\\\\p{L}\\\\p{N}]?((?=[\\\\p{L}\\\\p{M}])([^a-z]))+((?=[\\\\p{L}\\\\p{M}])([^A-Z]))*'
          '|\\\\p{N}| ?[^\\\\s\\\\p{L}\\\\p{N}]+[\\\\r\\\\n/]*|\\\\s*[\\\\r\\\\n]+|\\\\s+(?!\\\\S)|\\\\s+"')


def _added() -> list[str]:
    """The lines the inner patch adds to unicode.cpp."""
    mail = (PATCHES / MAIL).read_text(encoding="utf-8")
    return [l[2:] for l in mail.splitlines() if l.startswith("++") and not l.startswith("+++")]


def test_the_one_series_carries_it() -> None:
    entries = [l.strip() for l in (PATCHES / "series").read_text(encoding="utf-8").splitlines()]
    assert entries[-1] == MAIL


def test_the_mail_creates_the_inner_patch_on_unicode_cpp_only() -> None:
    mail = (PATCHES / MAIL).read_text(encoding="utf-8")
    assert f"+++ b/{INNER}" in mail
    assert "++++ b/src/unicode.cpp" in mail and mail.count("++++ b/") == 1


def test_it_is_dispatched_on_the_tekken_regex_byte_for_byte() -> None:
    body = "\n".join(_added())
    assert f"}} else if (regex_expr == {TEKKEN}) {{" in body
    assert "bpe_offsets = unicode_regex_split_custom_tekken(text, offsets);" in body


def test_the_split_neither_recurses_nor_uses_std_regex() -> None:
    added = _added()
    start = next(i for i, l in enumerate(added) if l.startswith("static std::vector<size_t> unicode_regex_split_custom_tekken("))
    end = next(i for i in range(start, len(added)) if added[i] == "}")
    fn = "\n".join(added[start + 1:end])
    assert "unicode_regex_split_custom_tekken(" not in fn, "no recursion: the stack stays flat at any length"
    assert "std::regex" not in fn and "regex_search" not in fn


def test_the_check_beside_it_is_kept() -> None:
    here = ROOT / "deploy" / "localai" / "llama-cpp" / "tekken-split-check"
    assert {"check.sh", "inputs.py", "split.cpp"} <= {p.name for p in here.iterdir()}
