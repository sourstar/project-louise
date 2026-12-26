"""A MODEL SERVER'S ENTRY RENAMED, ON THIS NODE'S SIDE (docs/notes/nemotron-served-names.md;
the operator, 2026-12-26: "vega-nemotron-3-embed-1b-figures shall be named
vega-nemotron-3.5.1-embed-1b-figures and the version without the figures
vega-nemotron-3.5.1-embed-1b for consistency").

A served name is in no identity: a run id is driver, engine and weights
(app/vega/runs.py), so no statement, receipt or vector moves. What names it
is desired state (the collection files, the recipes, platform.toml: a quoted
value) and three records keyed by `server|model` (the gated loads text_load
reads, the pins, our own unloads). `plan` finds them; `apply` rewrites them,
byte for byte otherwise, each file replaced whole. Any other record under
`state/` that names an old name is listed and left alone (`mentions`).

Standard: none fits. A quoted-token replace is `sed`'s; the refusal and the
node-wide lock are ours. A TOML round-trip editor (tomlkit, a new dependency)
would pay only if a name sat inside a structure a token replace cannot see.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import admission

#: the state records keyed by `server|model`, under <LOUISE_ROOT>/state (the
#: budget's sizes and rest since 2026-12-26: left behind, the renamed models read
#: as unmeasured until each was seen again — the first rename, on the node)
KEYED = ("gate-twin/loads.json", "model-pins.json", "model-unloads.json", "resident-budget.json")
#: a record under state/ larger than this is not read for mentions
MENTION_MAX_BYTES = 8 << 20
#: a served name: what LocalAI takes as a configuration's `name:`
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class RenameError(ValueError):
    """A rename that cannot be made as asked; nothing was written."""


@dataclass
class Edit:
    path: Path
    before: bytes
    after: bytes
    #: what changes, for people: "model = 2", "key gate|x"
    what: list[str] = field(default_factory=list)


@dataclass
class Plan:
    pairs: list[tuple[str, str]]
    edits: list[Edit]
    #: files under state/ that name an old name and are left as they are
    mentions: list[Path]


def pairs_of(args: list[str]) -> list[tuple[str, str]]:
    """`OLD=NEW` arguments, each a served name, no name twice."""
    out: list[tuple[str, str]] = []
    for a in args:
        old, sep, new = a.partition("=")
        if not sep or not NAME.match(old) or not NAME.match(new) or old == new:
            raise RenameError(f"{a!r}: give OLD=NEW, two different served names")
        out.append((old, new))
    olds = [o for o, _ in out]
    news = [n for _, n in out]
    if len(set(olds)) != len(olds) or set(olds) & set(news):
        raise RenameError("each old name once, and no name both old and new")
    return out


def _quoted(text: str, pairs: list[tuple[str, str]]) -> tuple[str, list[str]]:
    """Every quoted value `"OLD"` (or 'OLD') becomes NEW; a name inside a
    longer string or a comment is left alone."""
    what: list[str] = []
    for old, new in pairs:
        pat = re.compile(r"""(["'])""" + re.escape(old) + r"\1")
        text, n = pat.subn(lambda m: m.group(1) + new + m.group(1), text)
        if n:
            what.append(f"{old} -> {new} ({n})")
    return text, what


def _rekey(node: Any, pairs: dict[str, str], what: list[str], at: str = "") -> Any:
    """Every dict key that is OLD, or ends in `|OLD`, renamed, and every
    `server|OLD` entry of the budget's `elsewhere` list (a set of loads, not a
    history); other values kept."""
    if isinstance(node, list):
        out_list = []
        for v in node:
            if (at.endswith("/elsewhere") and isinstance(v, str) and "|" in v
                    and v.rpartition("|")[2] in pairs):
                head, bar, tail = v.rpartition("|")
                nv = f"{head}{bar}{pairs[tail]}"
                if nv in node:
                    raise RenameError(f"{at or '/'}: both {v!r} and {nv!r} are held; nothing was written")
                what.append(f"entry {v} -> {nv}")
                out_list.append(nv)
            else:
                out_list.append(_rekey(v, pairs, what, at))
        return out_list
    if not isinstance(node, dict):
        return node
    out: dict[str, Any] = {}
    for k, v in node.items():
        nk = k
        if isinstance(k, str):
            head, bar, tail = k.rpartition("|")
            if tail in pairs and (bar or not head):
                nk = f"{head}{bar}{pairs[tail]}"
        if nk != k:
            if nk in node or nk in out:
                raise RenameError(f"{at or '/'}: both {k!r} and {nk!r} are held; nothing was written")
            what.append(f"key {k} -> {nk}")
        out[nk] = _rekey(v, pairs, what, f"{at}/{nk}")
    return out


def _toml_files(config_dir: Path) -> list[Path]:
    files = [config_dir / "platform.toml"]
    for sub in ("collections", "recipes"):
        d = config_dir / sub
        if d.is_dir():
            files.extend(sorted(p for p in d.iterdir() if p.suffix == ".toml" and p.is_file()))
    return [p for p in files if p.is_file()]


def plan(pairs: list[tuple[str, str]], *, config_dir: Path, louise_root: Path) -> Plan:
    """What `apply` would write, and what it would leave that names an old name."""
    edits: list[Edit] = []
    for p in _toml_files(Path(config_dir)):
        before = p.read_bytes()
        text, what = _quoted(before.decode("utf-8"), pairs)
        if what:
            edits.append(Edit(p, before, text.encode("utf-8"), what))
    state = admission.state_dir(Path(louise_root) / "collections")   # the node's own, beside collections/
    mapping = dict(pairs)
    keyed = {state / k for k in KEYED}
    for p in sorted(keyed):
        if not p.is_file():
            continue
        before = p.read_bytes()
        try:
            got = json.loads(before)
        except ValueError as e:
            raise RenameError(f"{p}: not JSON ({e}); nothing was written") from None
        what: list[str] = []
        after = _rekey(got, mapping, what)
        if what:
            edits.append(Edit(p, before, json.dumps(after, sort_keys=True).encode("utf-8"), what))
    mentions: list[Path] = []
    olds = [o.encode("utf-8") for o, _ in pairs]
    roots = [state, Path(louise_root) / "collections"]
    for root in roots:
        if not root.is_dir():
            continue
        found = root.glob("*.json") if root == state else root.glob("*/state/*.json")
        deeper = state.glob("*/*.json") if root == state else ()
        for p in sorted({*found, *deeper}):
            if p in keyed or not p.is_file() or p.stat().st_size > MENTION_MAX_BYTES:
                continue
            body = p.read_bytes()
            if any(re.search(rb'[|"]' + re.escape(o) + rb'"', body) for o in olds):
                mentions.append(p)
    return Plan(pairs, edits, mentions)


def apply(p: Plan) -> list[Path]:
    """Each edit written to a temporary file beside it and put in its place; a
    file changed since `plan` read it is refused, and none after it written."""
    done: list[Path] = []
    for e in p.edits:
        if e.path.read_bytes() != e.before:
            raise RenameError(f"{e.path} changed since it was read; written so far: "
                              f"{', '.join(map(str, done)) or 'nothing'}")
        tmp = e.path.with_name(f".{e.path.name}.rename.{os.getpid()}.tmp")
        tmp.write_bytes(e.after)
        try:
            os.chmod(tmp, e.path.stat().st_mode & 0o7777)
        except OSError:
            pass
        os.replace(tmp, e.path)
        done.append(e.path)
    return done
