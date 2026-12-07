"""A STATEMENT CHECKED AGAINST ITS PROPERTY'S OWN CONSTRAINTS, from our own
wikidata collection (München, 2026-12-01, the operator's "A"): the
gutenberg-data pilot's Italian book linked rightly and stated wrongly —
P570 "date of death" → Milano (an item where a date is due), P106
"occupation" → "80 years old", P1344 "participant in" → a town, P577
"publication date" on people. A statement that fails is DROPPED and counted
with its reason, never repaired; one that cannot be checked is counted as
unchecked, never dropped.

What is read, and only that: the property's own record in the wikidata
collection — its `datatype`, and its property-constraint claims (P2302)
with their qualifiers (P2308 class, P2309 relation, P2303 exceptions) —
and, for a type constraint, the linked items' P31/P279 claims, walked up.
Every wikidata record keeps the dump's entity whole in `extra`
(app/plugins/wikidata/source.py `parse`), so nothing outside the
collection is asked (CLAUDE.md, the fundamental rule).

THE CHECKS, Wikidata's own meaning of each:
  * DATATYPE: an item property takes an item; a `time` property a date (a
    year of 3-4 digits, or a century or year word); a `quantity` a number;
    a string-like one (string, external-id, monolingualtext, url, ...) a
    literal, never an item;
  * VALUE TYPE (Q21510865) and SUBJECT TYPE (Q21503250): the linked value,
    or the subject, reaches one of the constraint's classes (P2308) by its
    relation (P2309: instance of — P31 then P279*; subclass of — P279*,
    itself included; instance or subclass of — either), unless it is one
    of the constraint's exceptions (P2303). The walk is bounded
    (`MAX_CLASSES`): one cut short, or through a class this node does not
    hold, is unchecked, never a failure.

WHAT A PASS RESTED ON (München, 2026-12-03): "ok" said only that every type
constraint passed, not how — P921 "main subject" on «clero milanese» and
P8324 "funder" on «Svizzeri» read "ok" with nothing to show for it. Each
constraint passed now says so in `Verdict.via`: the class path the walk took
(the item, its P31 or P279, each P279 up to the constraint's class, labelled)
or the exception it is. A walk cut short or through a class not held was, and
stays, "unchecked" — it never reads "ok".

  * PROPERTY SCOPE (Q53869507, its scopes in P5314): a property whose own
    record allows it only as a qualifier or a reference ("start time", "end
    time", …) is no main statement (München's hand judgment of the ab2e08de
    rerun, 2026-12-03: «Beltrame Cristiani assumed office» → P580 kept as a
    statement). Checked on what the pilot keeps — main statements — and in the
    pick's filter (`type_fit`).

THE STANDARD, written down: Wikibase's own WikibaseQualityConstraints
extension (the `wbcheckconstraints` API) runs these and the rest of the
constraint types against live Wikidata — an outside source, which a
collection's derived work may not read; this reads the same claims from
the dump we hold. Its other constraint types (single value, one-of,
allowed qualifiers, …) are not checked here.
"""
from __future__ import annotations

import concurrent.futures
import os
import re
import threading
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

#: this check's version, in the pilot's constraints file (2: property scope)
RULE_VERSION = 2

CONSTRAINT, CLASS, RELATION, EXCEPTIONS = "P2302", "P2308", "P2309", "P2303"
INSTANCE_OF, SUBCLASS_OF = "P31", "P279"
#: a property's "inverse property" (P1696), on the property's own record
INVERSE = "P1696"
VALUE_TYPE, SUBJECT_TYPE = "Q21510865", "Q21503250"
#: the property scope constraint, its qualifier, and its scopes
SCOPE, SCOPE_OF = "Q53869507", "P5314"
AS_MAIN, AS_QUALIFIER, AS_REFERENCE = "Q54828448", "Q54828449", "Q54828450"
REL_INSTANCE, REL_SUBCLASS, REL_EITHER = "Q21503252", "Q21514624", "Q30208840"
#: the classes one type check walks at most
MAX_CLASSES = 3000
#: "Wikidata property example" (P1855), on the property's own record
EXAMPLE = "P1855"
#: the classes one end of a property's text names at most, the rest counted
TEXT_CLASSES = 4
#: how many WHOLE entity records one checker holds at most (the items, the
#: properties and the candidates a chunk asks about), the oldest let go
#: first. The class walk keeps none: only each class's P279 (`_up`). WHY
#: (München, 2026-12-03): the #1175 retest was OOM-killed at 8 GiB on its
#: 17th chunk, growing chunk after chunk from ~6.1 GiB — the pre-pick filter
#: walks every linked item's class closure (up to MAX_CLASSES) for each
#: candidate's type constraints, and every class on it was kept as its whole
#: record (all labels, all claims), for the run's life
ENTITIES_HELD = 2048
#: records read at once (CLAUDE.md: multi-threading is a must). WHY (München,
#: py-spy on gdata-it8, 2026-12-06 17:3xZ): the type check walked wikidata's
#: class tree one record at a time, each a pread and a zstd frame decompressed
#: (both release the GIL), one process at ~80 % of ONE core, 14.1 GB read in
#: 6 minutes while the card waited. A walk's frontier and a chunk's candidates
#: are now read together; the walk's order, and so every answer, is unchanged.
READ_THREADS = max(1, min(12, len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity")
                          else (os.cpu_count() or 1)))
#: the classes of one frontier read ahead at most
PREFETCH = 4 * READ_THREADS

ITEM_TYPES = frozenset({"wikibase-item", "wikibase-property", "wikibase-lexeme", "wikibase-form",
                        "wikibase-sense"})
LITERAL_TYPES = frozenset({"string", "external-id", "monolingualtext", "url", "commonsMedia", "math",
                           "musical-notation", "tabular-data", "geo-shape", "globe-coordinate"})
_DATE = re.compile(r"\d{3,4}|century|centuries|secolo|siècle|siglo|século|jahrhundert|eeuw|århundrade|"
                   r"vuosisata|század|segle|αιώνας|saeculum|jarcento|世紀|世纪|年", re.I)
_NUMBER = re.compile(r"\d|[〇零一二三四五六七八九十百千万萬億亿]")


@dataclass
class Verdict:
    """True: every check passed; False: one failed (DROPPED); None: what could
    not be checked (unchecked). `why`: each failure, or each unchecked part."""
    ok: bool | None
    why: list[str] = field(default_factory=list)
    #: each type constraint passed, and on what: the class path, or the exception
    via: list[str] = field(default_factory=list)

    @property
    def word(self) -> str:
        return {True: "ok", False: "dropped", None: "unchecked"}[self.ok]


def _best(statements: Iterable[dict]) -> list[dict]:
    """The statements but the deprecated ones."""
    return [s for s in statements or () if isinstance(s, dict) and s.get("rank") != "deprecated"]


def _item(snak: dict | None) -> str | None:
    v = ((snak or {}).get("datavalue") or {}).get("value")
    return v.get("id") if isinstance(v, dict) and isinstance(v.get("id"), str) else None


def _values(entity: dict, pid: str) -> list[str]:
    return [q for s in _best((entity.get("claims") or {}).get(pid)) if (q := _item(s.get("mainsnak")))]


def _label(entity: dict | None) -> str | None:
    """An entity's label to show beside its QID: English, else Italian, else
    the first it has."""
    labels = (entity or {}).get("labels") or {}
    for lang in ("en", "it", *sorted(labels)):
        v = (labels.get(lang) or {}).get("value")
        if isinstance(v, str) and v:
            return v
    return None


def _qualifier_items(statement: dict, pid: str) -> list[str]:
    return [q for snak in (statement.get("qualifiers") or {}).get(pid) or () if (q := _item(snak))]


@dataclass(frozen=True)
class TypeConstraint:
    kind: str                       # VALUE_TYPE | SUBJECT_TYPE
    classes: frozenset[str]
    relation: str
    exceptions: frozenset[str]


class Checker:
    """The checks above over `record(entity_id) -> the entity (a record's
    extra) or None`, each entity read once."""

    def __init__(self, record: Callable[[str], dict | None], max_classes: int = MAX_CLASSES):
        self._record = record
        self._max = max_classes
        self._cache: OrderedDict[str, dict | None] = OrderedDict()
        #: a class -> its P279 parents (None: not held), all the walk needs of it
        self._up: dict[str, tuple[str, ...] | None] = {}
        #: a class -> its label, kept with its parents to show a pass's path
        self._names: dict[str, str | None] = {}
        self.reads = 0
        # one walk per (item, classes, relation): the pick's filter asks the
        # same walks for every candidate of every statement (2026-12-03);
        # each with the path that answered True, else ()
        self._walks: dict[tuple, tuple[bool | None, tuple[str, ...]]] = {}
        #: a property -> what the pick is told of it (`text_of`)
        self._texts: dict[str, dict] = {}
        # the caches above are shared by the read threads (`prefetch`)
        self._lock = threading.RLock()
        # two pools: a walk (on "walk") waits on its reads (on "read"), and a
        # read never waits on anything, so neither can starve the other
        self._pools: dict[str, concurrent.futures.ThreadPoolExecutor] = {}

    def entity(self, eid: str) -> dict | None:
        """The entity's whole record, ENTITIES_HELD of them kept (the least
        recently asked let go)."""
        with self._lock:
            if eid in self._cache:
                self._cache.move_to_end(eid)
                return self._cache[eid]
        got = self._read(eid)       # outside the lock: reads run side by side
        self._keep(eid, got)
        return got

    def _keep(self, eid: str, got: dict | None) -> None:
        with self._lock:
            self._cache[eid] = got
            self._cache.move_to_end(eid)
            while len(self._cache) > ENTITIES_HELD:
                self._cache.popitem(last=False)

    def _read(self, eid: str) -> dict | None:
        with self._lock:
            self.reads += 1
        try:
            return self._record(eid)
        except Exception:   # noqa: BLE001 — a record not to be read is not held
            return None

    def _map(self, fn: Callable, xs: list, kind: str = "read") -> list:
        """`fn` over `xs` on the `kind` pool's threads, answers in order. Only
        a "walk" task may wait on the "read" pool; a read task waits on none."""
        if len(xs) < 2 or READ_THREADS < 2:
            return [fn(x) for x in xs]
        with self._lock:
            pool = self._pools.get(kind)
            if pool is None:
                pool = self._pools[kind] = concurrent.futures.ThreadPoolExecutor(
                    READ_THREADS, thread_name_prefix=f"wd-{kind}")
        return list(pool.map(fn, xs))

    def prefetch(self, eids: Iterable[str | None]) -> None:
        """These entities' records read side by side and kept (`entity`)."""
        with self._lock:
            todo = list(dict.fromkeys(e for e in eids if e and e not in self._cache))[:ENTITIES_HELD]
        for eid, got in zip(todo, self._map(self._read, todo)):
            self._keep(eid, got)

    def _learn(self, cls: str, rec: dict | None) -> None:
        with self._lock:
            if cls not in self._up:
                self._up[cls] = None if rec is None else tuple(_values(rec, SUBCLASS_OF))
                self._names[cls] = _label(rec)

    def _parents(self, cls: str) -> tuple[str, ...] | None:
        """A class's P279 parents, read once and kept without its record."""
        with self._lock:
            if cls in self._up:
                return self._up[cls]
            held = cls in self._cache
            rec = self._cache.get(cls)
        self._learn(cls, rec if held else self._read(cls))
        return self._up[cls]

    def _parents_ahead(self, classes: Iterable[str]) -> None:
        """The parents of a walk's frontier read side by side, PREFETCH at most."""
        with self._lock:
            todo = [c for c in dict.fromkeys(classes) if c not in self._up and c not in self._cache][:PREFETCH]
        if len(todo) > 1:
            for c, rec in zip(todo, self._map(self._read, todo)):
                self._learn(c, rec)

    def _named(self, eid: str) -> str:
        name = self._names[eid] if eid in self._names else _label(self._cache.get(eid))
        return f"{eid} ({name})" if name else eid

    def held(self) -> dict[str, int]:
        """What the checker holds: whole records, classes (their parents
        only), walks, and the records read so far (the run log's memory line)."""
        return {"entities": len(self._cache), "classes": len(self._up), "walks": len(self._walks),
                "reads": self.reads}

    def type_constraints(self, prop: dict) -> list[TypeConstraint]:
        out = []
        for st in _best((prop.get("claims") or {}).get(CONSTRAINT)):
            kind = _item(st.get("mainsnak"))
            if kind not in (VALUE_TYPE, SUBJECT_TYPE):
                continue
            classes = frozenset(_qualifier_items(st, CLASS))
            if not classes:
                continue
            rel = next(iter(_qualifier_items(st, RELATION)), REL_INSTANCE)
            out.append(TypeConstraint(kind, classes, rel, frozenset(_qualifier_items(st, EXCEPTIONS))))
        return out

    def scope_of(self, prop: dict) -> frozenset[str] | None:
        """The scopes the property's own constraint allows (AS_MAIN, AS_QUALIFIER,
        AS_REFERENCE), or None: it states none."""
        for st in _best((prop.get("claims") or {}).get(CONSTRAINT)):
            if _item(st.get("mainsnak")) == SCOPE and (got := _qualifier_items(st, SCOPE_OF)):
                return frozenset(got)
        return None

    def reaches(self, qid: str, classes: frozenset[str], relation: str) -> bool | None:
        """`qid` reaches one of `classes` by `relation`: True, False (the walk
        exhausted), or None (cut short, or through an entity not held)."""
        return self.walk(qid, classes, relation)[0]

    def walk(self, qid: str, classes: frozenset[str], relation: str) -> tuple[bool | None, tuple[str, ...]]:
        """`reaches`, with the path that reached: the first step's property
        ("P31", "P279", or "" for the item itself) then each class, the one
        reached last; () where it did not reach."""
        key = (qid, classes, relation)
        with self._lock:
            if key in self._walks:
                return self._walks[key]
        got = self._walk(qid, classes, relation)
        with self._lock:
            return self._walks.setdefault(key, got)

    def reaches_all(self, asks: list[tuple[str, frozenset[str], str]]) -> list[bool | None]:
        """`reaches` for each (qid, classes, relation), the walks side by side
        on the read threads; each answer is the one `reaches` gives alone."""
        self.prefetch(q for q, _, _ in asks)
        return self._map(lambda a: self.reaches(*a), asks, kind="walk")

    def _walk(self, qid: str, classes: frozenset[str], relation: str) -> tuple[bool | None, tuple[str, ...]]:
        me = self.entity(qid)
        if me is None:
            return None, ()
        start: list[tuple[str, str]] = []
        if relation in (REL_INSTANCE, REL_EITHER):
            start += [(c, INSTANCE_OF) for c in _values(me, INSTANCE_OF)]
        if relation in (REL_SUBCLASS, REL_EITHER):
            start += [(qid, ""), *((c, SUBCLASS_OF) for c in _values(me, SUBCLASS_OF))]
        # breadth first, each class's first parent kept: the path back is a shortest one
        came: dict[str, str | None] = {}
        first: dict[str, str] = {}
        for c, how in start:
            if c not in came:
                came[c], first[c] = None, how
        seen, queue, complete = set(), deque(c for c, _ in start), True
        while queue:
            c = queue.popleft()
            if c in seen:
                continue
            if c in classes:
                path = [c]
                while came[path[-1]] is not None:
                    path.append(came[path[-1]])         # type: ignore[arg-type]
                return True, (first[path[-1]], *reversed(path))
            seen.add(c)
            if len(seen) > self._max:
                return None, ()
            if c not in self._up:
                # the whole frontier read at once: the BFS order is unchanged
                self._parents_ahead([c, *(q for q in queue if q not in seen)])
            up = self._parents(c)
            if up is None:
                complete = False
                continue
            for p in up:
                if p not in seen:
                    came.setdefault(p, c)
                    queue.append(p)
        return (False if complete else None), ()

    def path_words(self, qid: str, path: tuple[str, ...]) -> str:
        """A path from `walk`, as read: "Q1 (x) -P31-> Q2 (y) -P279-> Q3 (z)"."""
        how, *steps = path
        out = self._named(qid)
        if how == "" and steps and steps[0] == qid:
            steps = steps[1:]
            how = SUBCLASS_OF
            if not steps:
                return f"{out}, itself"
        for i, c in enumerate(steps):
            out += f" -{how if i == 0 else SUBCLASS_OF}-> {self._named(c)}"
        return out

    def check(self, pid: str | None, *, subject: str | None, obj: str | None,
              has_object: bool, value: object = None) -> Verdict:
        """One statement: its property, its subject's and its object's QIDs
        (None: not linked), whether it named an item, and its literal."""
        if not pid:
            return Verdict(None, ["the property is not known"])
        prop = self.entity(pid)
        if prop is None:
            return Verdict(None, [f"{pid}'s record is not held"])
        dt = str(prop.get("datatype") or "")
        text = "" if value is None else str(value)
        if dt in ITEM_TYPES and not has_object:
            return Verdict(False, [f"datatype: {pid} takes an item ({dt}), a literal {text[:60]!r} was given"])
        if dt not in ITEM_TYPES and has_object:
            return Verdict(False, [f"datatype: {pid} takes a {dt or 'literal'}, an item was given"])
        if dt == "time" and not _DATE.search(text):
            return Verdict(False, [f"datatype: {pid} takes a date, {text[:60]!r} reads as none"])
        if dt == "quantity" and not _NUMBER.search(text):
            return Verdict(False, [f"datatype: {pid} takes a quantity, {text[:60]!r} holds no number"])
        return self.type_fit(pid, subject=subject, obj=obj, has_object=has_object)

    def type_fit(self, pid: str, *, subject: str | None, obj: str | None, has_object: bool) -> Verdict:
        """The TYPE constraints alone — subject type, value type — on the
        linked ends (None: not linked, unchecked): what the pick's filter asks
        of every candidate before the pick (2026-12-03), and the verdict after
        its datatype check."""
        prop = self.entity(pid)
        if prop is None:
            return Verdict(None, [f"{pid}'s record is not held"])
        scope = self.scope_of(prop)
        if scope is not None and AS_MAIN not in scope:
            only = " or ".join(w for q, w in ((AS_QUALIFIER, "a qualifier"), (AS_REFERENCE, "a reference"))
                               if q in scope) or "no main value"
            return Verdict(False, [f"property scope: {pid} is used only as {only} ({pid}'s constraint)"])
        failed, unchecked, via = [], [], []
        for c in self.type_constraints(prop):
            if c.kind == SUBJECT_TYPE:
                who, what = subject, "subject"
            else:
                if not has_object:
                    continue
                who, what = obj, "value"
            if who is None:
                unchecked.append(f"{what} type: the {what} is not linked")
                continue
            if who in c.exceptions:
                via.append(f"{what} type: {self._named(who)} is one of {pid}'s exceptions")
                continue
            got, path = self.walk(who, c.classes, c.relation)
            if got is True:
                via.append(f"{what} type: {self.path_words(who, path)}")
            elif got is False:
                failed.append(f"{what} type: {who} is not {_rel_word(c.relation)} "
                              f"{', '.join(sorted(c.classes))} ({pid}'s constraint)")
            elif got is None:
                unchecked.append(f"{what} type: {who}'s classes not all held, or the walk cut short")
        if failed:
            return Verdict(False, failed, via)
        return Verdict(None, unchecked, via) if unchecked else Verdict(True, [], via)

    def text_of(self, pid: str) -> dict:
        """What the pick and the second reading are told of a property besides
        its label (the operator, 2026-12-03, "I agree, do it", fixes 1 and 2):
        which way it reads with its description in it (`reads`), the classes
        its subject and its value must belong to (`subject`, `value`: its type
        constraints' classes, labelled), and Wikidata's own example
        (`example`, P1855), all from its record in the dump held; {} where the
        record is not held. Read once per property."""
        if pid in self._texts:
            return self._texts[pid]
        prop = self.entity(pid)
        out: dict = {}
        if prop is not None:
            desc = _en(prop, "descriptions")
            out["reads"] = reads(desc)
            for kind, key in ((SUBJECT_TYPE, "subject"), (VALUE_TYPE, "value")):
                classes = sorted({q for c in self.type_constraints(prop) if c.kind == kind for q in c.classes},
                                 key=_qid_order)
                if classes:
                    named = [self._class_name(q) for q in classes[:TEXT_CLASSES]]
                    more = len(classes) - TEXT_CLASSES
                    out[key] = named + ([f"+{more} more"] if more > 0 else [])
            ex = self._example(prop, pid)
            if ex:
                out["example"] = ex
        self._texts[pid] = out
        return out

    def _class_name(self, qid: str) -> str:
        """A class's label (its QID where the record is not held), read as the
        walk reads a class: its parents and its name kept, never its record."""
        self._parents(qid)
        return self._names.get(qid) or qid

    def _example(self, prop: dict, pid: str) -> str | None:
        """Wikidata's own example of the property (P1855 on its record: the
        example's subject the main value, the property's own value its
        qualifier), "SUBJECT → VALUE" by their labels; the first whose ends
        both read."""
        for st in _best((prop.get("claims") or {}).get(EXAMPLE)):
            subj = _item(st.get("mainsnak"))
            vals = (st.get("qualifiers") or {}).get(pid) or ()
            if not subj or not vals:
                continue
            value = _snak_words(vals[0], self._class_name)
            if value:
                return f"{self._class_name(subj)} → {value}"
        return None

    def inverse_of(self, pid: str) -> str | None:
        """The property's "inverse property" (P1696), as its own record names
        it, or None."""
        prop = self.entity(pid)
        got = [q for q in _values(prop, INVERSE) if q.startswith("P")] if prop else []
        return got[0] if got else None

    def label_of(self, pid: str) -> str | None:
        prop = self.entity(pid) or {}
        return ((prop.get("labels") or {}).get("en") or {}).get("value")

    def datatype_of(self, pid: str) -> str | None:
        prop = self.entity(pid)
        return str(prop.get("datatype") or "") or None if prop else None


def _en(entity: dict | None, key: str) -> str | None:
    v = (((entity or {}).get(key) or {}).get("en") or {}).get("value")
    return v if isinstance(v, str) and v else None


def _qid_order(qid: str) -> tuple[int, str]:
    return (int(qid[1:]), qid) if qid[1:].isdigit() else (1 << 62, qid)


#: a description's own sentence about the subject: it says both ends itself
_ABOUT_SUBJECT = re.compile(r"^(?:the\s+)?subject\b|^this\b", re.IGNORECASE)
#: where a description's definition ends and its usage advice begins: a ";", or
#: a full stop before a capital ("…belongs. Different from P279 …")
_DEFINITION_END = re.compile(r";|\.\s+(?=[A-Z])")


def definition(description: str | None) -> str | None:
    """A description's definition, its words as Wikidata wrote them: what
    comes before its usage advice ("location of the object, structure or
    event; use P131 to indicate …" -> "location of the object, structure or
    event")."""
    if not description:
        return None
    return _DEFINITION_END.split(description, maxsplit=1)[0].strip() or None


def reads(description: str | None) -> str:
    """Which way a property reads, its definition in it, Wikidata's words
    untouched: "SUBJECT → VALUE: the VALUE is <definition>". Wikidata's
    descriptions describe the VALUE as it stands to the subject ("person
    authorized to act for another", P1393; "location of the object, structure
    or event", P276, where "object" is the subject itself); one that is a
    sentence about the subject says both ends itself ("subject currently or
    formerly holds the object position", P39) and is given as it is.

    WHY NO WORD IS REPLACED (München's check of d34c673c, 2026-12-03): the
    first version turned "subject" and "object" into SUBJECT and VALUE, and
    P276 read "location of the VALUE" — the property turned round, and the
    second reading said "no" to two right statements on it."""
    said = definition(description)
    if not said:
        return "SUBJECT → VALUE"
    return f"SUBJECT → VALUE: {said}" if _ABOUT_SUBJECT.match(said) else f"SUBJECT → VALUE: the VALUE is {said}"


def _snak_words(snak: dict, name: Callable[[str], str]) -> str | None:
    """A snak's value as words: an item by its label, a date by its day, an
    amount by its number, a string or a text as it is."""
    v = ((snak or {}).get("datavalue") or {}).get("value")
    if isinstance(v, dict):
        if isinstance(v.get("id"), str):
            return name(v["id"])
        if isinstance(v.get("time"), str):
            return v["time"].lstrip("+")[:10]
        if v.get("amount") is not None:
            return str(v["amount"]).lstrip("+")
        if isinstance(v.get("text"), str):
            return v["text"]
        return None
    return str(v) if isinstance(v, str) and v else None


def _rel_word(rel: str) -> str:
    return {REL_INSTANCE: "an instance of", REL_SUBCLASS: "a subclass of",
            REL_EITHER: "an instance or subclass of"}.get(rel, "an instance of")


def kind_of_reason(why: str) -> str:
    """A reason's kind, for counting: "datatype", "property scope", "subject
    type", "value type"."""
    return why.split(":", 1)[0]
