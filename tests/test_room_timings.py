"""EVERY TIMING OF THE CARD'S ROOM IS THE FILE'S (operator, 2026-12-23: "make
any hard coded timing configurable (i.e. K4 120s) for future tuning";
docs/notes/room-order.md §4.7, 07 §7.8 `[room]`, app/engines/room_timings.py)."""
from __future__ import annotations

import importlib
import io
import re
import tokenize
from pathlib import Path

import pytest

from app.engines import room_timings
from app.store import platform_config
from app.transfer.schedule import ScheduleError

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def platform_file(tmp_path, monkeypatch):
    path = tmp_path / "platform.toml"
    monkeypatch.setattr(platform_config, "platform_path", lambda: path)
    room_timings.forget()
    yield path
    room_timings.forget()


def test_the_keys_are_one_list():
    assert set(platform_config.ROOM_KEYS) == set(room_timings.TIMINGS)
    assert len(platform_config.ROOM_KEYS) == len(set(platform_config.ROOM_KEYS))


@pytest.mark.parametrize("key", sorted(room_timings.TIMINGS))
def test_every_default_is_a_module_constant(key):
    module, name = room_timings.TIMINGS[key]
    value = getattr(importlib.import_module(module), name)
    assert isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


def test_a_file_value_reaches_the_rule(platform_file, monkeypatch):
    """K4's 120 s set to 30 s: a chain idle 31 s is dropped (app/ask/question_chain.py)."""
    from app.ask import question_chain
    assert room_timings.get("chain_idle_s") == question_chain.CHAIN_IDLE_S == 120.0
    platform_file.write_text("[room]\nchain_idle_s = 30\n")
    room_timings.forget()
    assert room_timings.get("chain_idle_s") == 30.0
    monkeypatch.setattr(question_chain, "_chains", {})
    monkeypatch.setattr(question_chain, "_quiet_s", lambda: 1e9)   # nothing writes in this process
    question_chain._chains["kept"] = question_chain.Chain(owner="kept", touched=1010.0)
    question_chain._chains["reader"] = question_chain.Chain(owner="reader", touched=1000.0)
    question_chain._live(1031.0)
    assert "reader" not in question_chain._chains and "kept" in question_chain._chains


def test_a_key_left_out_keeps_the_code_default(platform_file, monkeypatch):
    from app.engines import model_evict
    platform_file.write_text("[room]\nchain_idle_s = 30\n")
    room_timings.forget()
    monkeypatch.setattr(model_evict, "CONVERSATION_S", 42.0)
    assert room_timings.get("conversation_s") == 42.0


@pytest.mark.parametrize("bad", ["chain_idle_s = 0", "chain_idle_s = -5", 'chain_idle_s = "120"',
                                 "chain_idle_s = true", "no_such_timing_s = 10"])
def test_a_bad_value_refuses_the_file(platform_file, bad):
    platform_file.write_text(f"[room]\n{bad}\n")
    with pytest.raises(ScheduleError):
        platform_config.load()


def test_an_unknown_key_is_refused_by_get():
    with pytest.raises(KeyError):
        room_timings.get("no_such_timing_s")


def test_07_lists_every_key_with_its_default():
    text = (ROOT / "docs" / "07-commands.md").read_text()
    block = text[text.index("[room]       #"):text.index("[speaker]    threshold")]
    for key in room_timings.TIMINGS:
        got = re.search(rf"^\s+{key} = ([0-9.]+)\s", block, re.M)
        assert got, f"07 §7.8 [room] does not list {key}"
        assert float(got.group(1)) == room_timings.default(key), key


def _code_names(path: Path) -> list[tuple[int, str, str | None, int, str]]:
    """(line, name, the attribute owner or None) of every NAME token in code."""
    src = path.read_text()
    toks = list(tokenize.generate_tokens(io.StringIO(src).readline))
    out = []
    for i, t in enumerate(toks):
        if t.type != tokenize.NAME:
            continue
        owner = toks[i - 2].string if i > 1 and toks[i - 1].string == "." else None
        out.append((t.start[0], t.string, owner, t.start[1], toks[i + 1].string))
    return out


def test_no_code_reads_a_room_constant_but_through_get():
    """The constant is the default; the rule reads `room_timings.get`. Its
    definition, and a module constant computed from another's default, are
    the only other places it is named in code."""
    by_module: dict[str, dict[str, str]] = {}
    by_attr: dict[tuple[str, str], str] = {}
    for key, (module, name) in room_timings.TIMINGS.items():
        by_module.setdefault(module, {})[name] = key
        by_attr[(module.rsplit(".", 1)[1], name)] = key
    bad = []
    for path in sorted((ROOT / "app").rglob("*.py")):
        rel = path.relative_to(ROOT)
        module = ".".join(rel.with_suffix("").parts)
        if module == "app.engines.room_timings":
            continue
        own = by_module.get(module, {})
        lines = path.read_text().splitlines()
        for line, name, owner, col, nxt in _code_names(path):
            hit = (owner, name) in by_attr if owner else name in own
            if not hit:
                continue
            text = lines[line - 1]
            if re.match(r"^[A-Z][A-Z0-9_]* *(:[^=]*)?=", text):
                continue                       # a module constant's definition (its default)
            bad.append(f"{rel}:{line}: {text.strip()}")
    assert not bad, "read through room_timings.get:\n" + "\n".join(bad)


def test_every_timing_of_the_rooms_modules_is_in_one_table_or_the_other():
    """A new `*_S` constant in a module of the room is either a `[room]` key
    or named, with its reason, as not the room's."""
    known = {f"{m}.{n}" for m, n in room_timings.TIMINGS.values()} | set(room_timings.NOT_THE_ROOMS)
    modules = sorted({m for m, _ in room_timings.TIMINGS.values()})
    new = []
    for module in modules:
        path = ROOT / (module.replace(".", "/") + ".py")
        for i, line in enumerate(path.read_text().splitlines(), 1):
            got = re.match(r"^([A-Z][A-Z0-9_]*_S)\b *(:[^=]*)?=", line)
            if got and f"{module}.{got.group(1)}" not in known:
                new.append(f"{module}.{got.group(1)} (line {i})")
    assert not new, "a timing of the room's modules in neither table:\n" + "\n".join(new)
    for name, why in room_timings.NOT_THE_ROOMS.items():
        module, const = name.rsplit(".", 1)
        assert hasattr(importlib.import_module(module), const), f"{name} is gone: drop it from NOT_THE_ROOMS"
        assert why
