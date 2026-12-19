"""What names a collection from OUTSIDE its folder: the table, and the one
call the verbs that change a collection's id make to carry what an upper
layer owns (app/collection_refs.toml; docs/notes/architecture-layout.md
§5.2, stage 4).

    rows()                       the table
    row("hide lists")            one row
    naming(ids)                  {row: what of it names an old id} — read only
    left(ids, root=…)            the post-condition: what STILL names an old id
    named(name, root=…, path=…)  {row: what of it names the collection by name or path}
    left_named(name, verb, …)    the post-condition of a rename and of a forget
    follow(ids, beside=False)    every followed row re-pointed old id -> new;
                                 {row: what changed}
    path_of("hide lists")        where the row's file is, by its owner's word
    undecided()                  the (row, verb) cells nobody decided

`ids` is {old collection id: new collection id}.

WHY A CALL BY NAME. The users tab's hide lists are the `ask` layer's
(app/ask/users.py), and the verbs that change an id are `hold`, below it: `hold`
may not import `users` (app/layout.toml). The row names its reader and its
follower as `module:attr` strings and this module, in `store`, resolves them
when asked — dependency inversion by a declared table. A registration made
when the owner is imported would not do: a command that never imports
`app.ask.users` would follow nothing and say nothing, which is the defect this
table is for (the node, 2026-12-19: three readers hiding seven ids nothing
held). The table is loaded on demand, so every process that changes an id
calls every follower.

THE STANDARD (CLAUDE.md, "do not reinvent the wheel"): the `module:attr`
object reference is the entry-point syntax of Python packaging (PyPA "Entry
points specification"; `importlib.metadata.EntryPoint.load`), resolved here
the same way. NOT ADOPTED: declaring them as installed entry points
(`[project.entry-points]`), which needs the app installed as a distribution
— there is no pyproject.toml; it would pay if plugins outside this
repository owned state that names a collection.

Every `follower` and `naming` here is a call UP the layers, by design, and
tests/test_collection_refs.py names each: none is added without a row.
"""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from functools import lru_cache
from importlib import import_module
from pathlib import Path
from typing import Any, Callable, Mapping

from .. import APP_DIR

TABLE = APP_DIR / "collection_refs.toml"
BY = ("name", "id", "path", "space")
VERBS = ("rename", "id_change", "successor", "forget")
WORDS: dict[str, tuple[str, ...]] = {
    "rename": ("move", "keep", "refuse", "expire", "unknown"),
    "id_change": ("follow", "drop", "keep", "past", "refuse", "expire", "unknown"),
    "successor": ("carry", "new", "past", "expire", "unknown"),
    "forget": ("drop", "aside", "hand", "keep", "refuse", "past", "expire", "unknown"),
}
#: the words that DO something: each names the function that does it and the
#: tests that fail without it
DOING = frozenset({"move", "follow", "drop", "refuse", "carry", "aside", "hand"})
UNKNOWN = "unknown"
#: the users tab's hide lists (07 §7.4): the row the verbs' own words name
HIDE_LISTS = "hide lists"


class Unreadable(Exception):
    """A row's thing does not read, so whether it names an old id is not
    known: the verb refuses before it changes anything (`naming`), or stops
    at its step and continues there when run again (`follow`)."""

    def __init__(self, row: str, where: str, why: str):
        super().__init__(f"{where} does not read ({why})")
        self.row, self.where, self.why = row, where, why


@dataclass(frozen=True)
class Word:
    does: str
    why: str | None = None
    how: tuple[str, ...] = ()
    test: tuple[str, ...] = ()


@dataclass(frozen=True)
class Row:
    name: str
    where: str
    what: str
    writer: str
    by: tuple[str, ...]
    words: Mapping[str, Word] = field(compare=False)
    files: tuple[str, ...] = ()
    keys: tuple[str, ...] = ()
    tables: tuple[str, ...] = ()
    naming: str | None = None
    naming_under: str | None = None
    named_under: str | None = None
    follower: str | None = None
    at: str | None = None
    expires: str | None = None

    def word(self, verb: str) -> Word:
        return self.words[verb]

    @property
    def file(self) -> str:
        """The file's short name, as a message says it: `users.toml`."""
        return self.files[0].rsplit("/", 1)[-1] if self.files else self.name


@lru_cache(maxsize=None)
def rows() -> tuple[Row, ...]:
    data = tomllib.loads(TABLE.read_text(encoding="utf-8"))
    out = []
    for r in data["ref"]:
        words = {v: Word(does=r[v]["does"], why=r[v].get("why"), how=tuple(r[v].get("how", ())),
                         test=tuple(r[v].get("test", ()))) for v in VERBS}
        out.append(Row(name=r["name"], where=r["where"], what=r["what"], writer=r["writer"],
                       by=tuple(r["by"]), words=words, files=tuple(r.get("files", ())),
                       keys=tuple(r.get("keys", ())), tables=tuple(r.get("tables", ())), naming=r.get("naming"), naming_under=r.get("naming_under"),
                       named_under=r.get("named_under"),
                       follower=r.get("follower"),
                       at=r.get("at"), expires=r.get("expires")))
    return tuple(out)


def row(name: str) -> Row:
    for r in rows():
        if r.name == name:
            return r
    raise KeyError(name)


def resolve(ref: str) -> Callable[..., Any]:
    """The object a `module:attr` reference names (the entry-point syntax)."""
    module, _, attr = ref.partition(":")
    obj: Any = import_module(module)
    for piece in attr.split("."):
        obj = getattr(obj, piece)
    return obj


def undecided() -> list[tuple[str, str]]:
    """The (row, verb) cells whose word is `unknown`, in the table's order."""
    return [(r.name, v) for r in rows() for v in VERBS if r.word(v).does == UNKNOWN]


def _clean(ids: Mapping[str, str]) -> dict[str, str]:
    return {str(a): str(b) for a, b in dict(ids or {}).items() if a and b and a != b}


def naming(ids: Mapping[str, str], *, only: str | None = None, root: Path | str | None = None
           ) -> dict[str, list[str]]:
    """{row: what of it names an old id of `ids`}, for every row that says who
    reads it (`naming`; `naming_under` for a thing that lies under a root of
    collections, asked only where `root` is given) — or for the row `only`.
    Read only. `Unreadable` where one does not read: whether it names the old
    id is then not known."""
    ids = _clean(ids)
    out: dict[str, list[str]] = {}
    if not ids:
        return out
    for r in rows():
        if only is not None and r.name != only:
            continue
        try:
            if r.naming:
                got = list(resolve(r.naming)(ids))
            elif r.naming_under and root is not None:
                got = list(resolve(r.naming_under)(Path(root), ids))
            else:
                continue
        except Exception as e:  # noqa: BLE001 — the owner's own refusal, said as the row's
            raise Unreadable(r.name, r.file, str(e)) from None
        if got:
            out[r.name] = got
    return out


#: the words after which nothing of the row names the old id: of `id_change`
#: (in place), and of `successor` (after the swap, the predecessor's)
GONE_AFTER = frozenset({"follow", "drop"})
GONE_AFTER_BY: dict[str, frozenset[str]] = {"id_change": GONE_AFTER, "successor": frozenset({"carry"})}


def left(ids: Mapping[str, str], *, root: Path | str | None = None, verb: str = "id_change"
         ) -> dict[str, list[str]]:
    """THE POST-CONDITION OUTSIDE THE FOLDER of a change of id: {row: what of
    it still names an old id}, over the rows that name a collection by id and
    whose word is `follow` or `drop`. Empty after a change that is whole —
    app/hold/change.py `left` is the same question inside the folder.
    `verb` "successor": after a re-creation's swap, of the predecessor's id,
    over the rows that say `carry` — carried to the successor, so naming the
    predecessor no more. `Unreadable` where a row does not read."""
    return {name: got for name, got in naming(ids, root=root).items()
            if "id" in row(name).by and row(name).word(verb).does in GONE_AFTER_BY[verb]}


#: the words after which nothing of a row names the collection's NAME, or its
#: folder's path, any more
MOVED: dict[str, frozenset[str]] = {"rename": frozenset({"move"}),
                                    "forget": frozenset({"drop", "aside", "hand"})}


def named(name: str, *, root: Path | str | None = None, path: str | None = None) -> dict[str, list[str]]:
    """{row: what of it names the collection called `name`, or lying at
    `path`}, read only: a row's keys of the node's `control` table (`keys`,
    app/store/node_state.py `control_naming`) and what its own reader finds under
    a root of collections (`named_under`, `f(root, name)`, asked where `root`
    is given). `Unreadable` where one does not read."""
    from app.store import node_state
    out: dict[str, list[str]] = {}
    for r in rows():
        got: list[str] = []
        try:
            if r.keys and ("name" in r.by or "path" in r.by):
                got += node_state.control_naming(r.keys, name=name if "name" in r.by else None,
                                                 folder=path if "path" in r.by else None)
            if r.named_under and root is not None:
                got += list(resolve(r.named_under)(Path(root), name))
        except Exception as e:  # noqa: BLE001
            raise Unreadable(r.name, r.file, str(e)) from None
        if got:
            out[r.name] = got
    return out


def left_named(name: str, verb: str, *, root: Path | str | None = None, path: str | None = None
               ) -> dict[str, list[str]]:
    """THE POST-CONDITION OUTSIDE THE FOLDER of a rename (`name`: the old one)
    and of a forget: {row: what still names it}, over the rows whose word for
    `verb` is one of `MOVED[verb]`. Empty after a verb that is whole."""
    return {n: got for n, got in named(name, root=root, path=path).items()
            if row(n).word(verb).does in MOVED[verb]}


def follow(ids: Mapping[str, str], *, beside: bool = False) -> dict[str, list[str]]:
    """Every row an upper layer owns re-pointed from each old id to its new
    one, through that row's own writer (`follower`): {row: what changed}.
    `beside`: the new id is named BESIDE the old one (a re-creation's interim,
    held next to its predecessor), not in its place. Repeatable: a thing
    naming the new id already is left, and nothing is written where nothing
    changes. `Unreadable` where one does not read."""
    ids = _clean(ids)
    out: dict[str, list[str]] = {}
    if not ids:
        return out
    for r in rows():
        if not r.follower:
            continue
        try:
            got = list(resolve(r.follower)(ids, beside=beside))
        except Exception as e:  # noqa: BLE001
            raise Unreadable(r.name, r.file, str(e)) from None
        if got:
            out[r.name] = got
    return out


def path_of(name: str) -> Path:
    """Where a row's file is, by its owner's word (`at`): what a verb's dry
    run lists among the datasets it writes."""
    r = row(name)
    if not r.at:
        raise KeyError(f"{name}: the row names no `at`")
    return Path(resolve(r.at)())
