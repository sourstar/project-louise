"""PROPERTY MATCHING, the gutenberg-data pilot's step of 2026-12-03 (the
operator, own word "Do it", then "One retry and flag it, both if 2nd try is
accepted or not, for next improvement" and "The refused property might also
be the only option we had, flag it as well"). Measured on gdata-147c7687's
Italian book: 266 statements with a property, 91 kept, 92 refused by
Wikidata's constraints (subject type 38, value type 33, datatype 21).

1. CONSTRAINTS BEFORE THE PICK (`offers`). Where a statement's ends are
   linked, each candidate — its own and the core's — is set against the
   property's subject-type and value-type constraints with the checker the
   verdict uses (tools/measure/wikidata_constraints.py `type_fit`), before
   the pick. One that fails is not offered (`filtered`); an end not linked
   is not judged, so the candidate is offered as before. A statement left
   with nothing it may take is "none", a new relationship, never a
   constraint failure. The datatype stays the pick's own "takes".
2. DIRECTION. A candidate that fails on (subject, object) and fits on
   (object, subject) is offered the other way: as its inverse property
   (P1696) where its record names one that fits, else marked "reversed",
   the ends swapped when it is picked (`reversed` on the statement).
3. NUMBER WORDS (`read_number`). A quantity property's literal written in
   words ("centomila") is read as a number in the book's language,
   kept in `value` as the passage writes it and given in `quantity`; a
   fraction or a vague quantity ("metà delle persone", "migliaia") stays a
   quote, flagged, never a number.
4. ONE RETRY (gutenberg_data_pilot `_retry_refused`): a statement whose
   property is refused goes back to the pick once, that property removed;
   every retried statement is flagged `retried`, and one whose refused
   property was its only own candidate is flagged `refused_only_option`
   and not retried (the core is not counted: it is offered to every
   statement, so counting it would hide the thin searches the flag shows).

5. DEPTH (the operator, 2026-12-03, "B", after the Italian retest: the
   filter cut the 10 found to ~5 and 84 statements more ended with no
   property, 3 more with the right one). The search goes PROP_DEPTH (30)
   deep and the filter walks it in rank order until PROP_K (10) fit — the
   filter before the cut, as a filtered vector search does (Lance's
   prefilter, Elasticsearch's filtered kNN). A core property that fits
   counts among the 10, as it did in the top 10; a statement whose ends are
   not linked is offered its top 10, as before. Each offer from beyond the
   10th rank is flagged (`filtered.deeper`), a pick of one too
   (`picked_deeper`: the property and its rank), and the report lists those
   picks for the hand judgment.

6. WHAT A PROPERTY MEANS AND WHICH WAY IT READS (the operator, 2026-12-03,
   "I agree, do it", on München's hand judgment of the ab2e08de rerun: #51
   P921, #135 P2283, #403 P155 picked by a label that sounded right; #216
   P1393 "proxy" stated the wrong way round). Every candidate the pick reads
   — its own and the core's — comes with its text from the dump held
   (wikidata_constraints `text_of`): `reads`, "SUBJECT → VALUE: …" with the
   property's description in it; `subject` and `value`, the classes its type
   constraints name; `example`, Wikidata's own (P1855). Each statement
   keeps the text of the property it took (`property_text`), and the second
   reading is asked with it, its ends named SUBJECT and VALUE.

THE STANDARD, written down: Wikibase's WikibaseQualityConstraints runs the
type checks live against Wikidata, an outside source (see
wikidata_constraints.py); the number words are read with the word lists
num2words (pinned in requirements.txt) writes for the language — the reverse
of the job it was built for. text2num (`text_to_num.text2num`) reads number
words directly for a dozen languages and would replace `read_number`; it is
a new dependency, not worth it for one quantity property in one pilot.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from functools import cache

#: whole words that join the parts of a number, dropped before it is read
_JOINERS = {"it": {"e"}, "en": {"and"}, "es": {"y"}, "pt": {"e"}, "fr": {"et"}, "ca": {"i"}, "de": {"und"},
            "nl": {"en"}, "da": {"og"}, "sv": {"och"}}
#: fractions a number word may be followed by: the number then is no count
_HALVES = {"it": {"mezzo", "mezza", "metà"}, "en": {"half", "halves", "quarter", "quarters"},
           "es": {"medio", "media", "mitad"}, "fr": {"demi", "demie", "moitié", "quart", "quarts"},
           "pt": {"meio", "meia", "metade"}, "de": {"halb", "halbe", "hälfte", "viertel"}}
_SCALES = (1000, 10 ** 6, 10 ** 9)


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def _squash(words: list[str], lang: str) -> str:
    joiners = _JOINERS.get(lang, set())
    return "".join(w for w in words if w not in joiners)


def _words(text: str) -> list[str]:
    return [w for w in re.split(r"[\s,\-‐]+", _norm(text)) if w]


@cache
def _atoms(lang: str) -> dict[str, tuple[int, bool]] | None:
    """The language's number atoms, squashed: every number under a thousand
    as num2words writes it -> (value, False), and each scale word — its
    singular ("mille", "un milione") and the word after two ("mila",
    "milioni") -> (scale, True). None where num2words has no such language."""
    try:
        from num2words import num2words
        num2words(2, lang=lang)
    except (NotImplementedError, ImportError, OverflowError, KeyError):
        return None
    atoms: dict[str, tuple[int, bool]] = {}
    for n in range(1000):
        atoms.setdefault(_squash(_words(num2words(n, lang=lang)), lang), (n, False))
    two = _squash(_words(num2words(2, lang=lang)), lang)
    for s in _SCALES:
        atoms[_squash(_words(num2words(s, lang=lang)), lang)] = (s, True)
        plural = _squash(_words(num2words(2 * s, lang=lang)), lang)
        if plural.startswith(two) and len(plural) > len(two):
            atoms.setdefault(plural[len(two):], (s, True))
    return atoms


def _read_squashed(word: str, atoms: dict[str, tuple[int, bool]]) -> int | None:
    """One squashed run of number words, cut into atoms (fewest pieces) and
    added up the usual way: a scale multiplies what came before it."""
    best: dict[int, list | None] = {len(word): []}
    for i in range(len(word) - 1, -1, -1):
        ways = [[atoms[word[i:j]], *best[j]] for j in range(len(word), i, -1)
                if word[i:j] in atoms and best.get(j) is not None]
        best[i] = min(ways, key=len) if ways else None
    pieces = best[0]
    if not pieces:
        return None
    total = current = 0
    last: int | None = None
    for value, scale in pieces:
        if scale:
            total += (current or 1) * value
            current, last = 0, None
            continue
        if last is not None and not value < _place(last):
            return None                      # "two eight" is no number; "cento venti" is
        current += value
        last = value
    return total + current


def _place(n: int) -> int:
    """The largest power of ten dividing n: what may follow it in a number."""
    p = 1
    while n and n % (p * 10) == 0:
        p *= 10
    return p


def read_number(text: str, lang: str | None) -> tuple[int | None, str]:
    """A literal written in words, read as a number: (the number, "") where
    its leading words are one and no fraction follows; (None, why) else —
    "no number words for <lang>", "a fraction or a vague quantity"."""
    atoms = _atoms(lang or "")
    if atoms is None:
        return None, f"no number words for {lang or 'this language'}"
    words = _words(text)
    if words and words[0] in _HALVES.get(lang or "", set()):
        return None, "a fraction or a vague quantity"           # "metà delle persone", "mezzo milione"
    for k in range(len(words), 0, -1):
        n = _read_squashed(_squash(words[:k], lang or ""), atoms)
        if n is None:
            continue
        rest = words[k:]
        if rest and (rest[0] in _HALVES.get(lang or "", set()) or _ordinal_stem(rest[0], lang or "")):
            return None, "a fraction or a vague quantity"
        return n, ""
    return None, "not a count: a vague quantity or no number words"


@cache
def _ordinals(lang: str) -> tuple[str, ...]:
    try:
        from num2words import num2words
        return tuple({_norm(num2words(n, lang=lang, to="ordinal"))[:-1] for n in range(3, 13)})
    except (NotImplementedError, ImportError, OverflowError, KeyError, TypeError):
        return ()


def _ordinal_stem(word: str, lang: str) -> bool:
    """"tre quarti", "two thirds": a count followed by an ordinal is a fraction."""
    return any(len(s) >= 4 and word.startswith(s) for s in _ordinals(lang))


def read_numbers(statements: list[dict], lang: str | None, datatype_of: Callable[[str], str | None]) -> None:
    """3: each statement whose property takes a quantity and whose literal
    holds no digit is read for number words — `quantity` the number,
    `number_words` what was read; or `quantity_quote` (kept as the passage
    writes it, never a number) with why. Read again on each pick (a retry)."""
    for st in statements:
        for k in ("quantity", "number_words", "quantity_quote"):
            st.pop(k, None)
        pid, value = st.get("property_resolved"), st.get("value")
        if not pid or value is None or re.search(r"\d", str(value)):
            continue
        if datatype_of(pid) != "quantity":
            continue
        n, why = read_number(str(value), lang)
        if n is not None:
            st["quantity"] = str(n)
            st["number_words"] = {"said": str(value), "number": n}
        else:
            st["quantity_quote"] = {"said": str(value), "why": why}


# ---- 1 and 2: what the pick is offered ---------------------------------------

def offers(st: dict, cands: list[dict], core: list[dict], items: dict[str, dict],
           constraints, *, k: int | None = None,
           order: Callable[[list[dict]], list[dict]] | None = None) -> tuple[list[dict], set[str], dict]:
    """A statement's candidates after its property's type constraints, judged
    only where every item end is linked (its subject, and its object where it
    has one; an unknown value is an end not linked): (its own offers — a
    reversed or inverse one among them, a core property moved there when only
    the other way fits —, the core properties it cannot take, what was
    filtered). Elsewhere the first `k` candidates are offered as before.

    `cands` is the search's ranked list, core properties among them; `k`: the
    candidates that FIT counted along it, a core one included (DEPTH, 5.),
    every one where None; `order`: how the offers are arranged (the pilot's
    `by_datatype`), the ranked order where None. A candidate with a `rank`
    past `k` that is offered is named in `filtered["deeper"]`."""
    core_ids = {c["pid"] for c in core}
    order = order or (lambda cs: cs)
    top = cands[:k] if k is not None else cands
    if constraints is None:
        return order([c for c in top if c["pid"] not in core_ids]), set(), {}
    subj = (items.get(st.get("subject")) or {}).get("qid")
    obj_id = st.get("object")
    obj = (items.get(obj_id) or {}).get("qid") if obj_id is not None else None
    if subj is None or st.get("somevalue") or (obj_id is not None and obj is None):
        return order([c for c in top if c["pid"] not in core_ids]), set(), {}
    has_object = obj_id is not None

    def fits(pid: str, s: str | None, o: str | None) -> bool | None:
        try:
            return constraints.type_fit(pid, subject=s, obj=o, has_object=has_object).ok
        except Exception:   # noqa: BLE001 — a record not to be read judges nothing
            return None

    def judged(c: dict) -> dict | None:
        """The candidate as offered (itself, its inverse, or itself reversed),
        or None: it fits neither way. Unchecked (None) is no failure."""
        pid = c["pid"]
        if fits(pid, subj, obj) is not False:
            return c
        if has_object and fits(pid, obj, subj) is True:
            inv = constraints.inverse_of(pid)
            if inv and fits(inv, subj, obj) is True:
                dt = constraints.datatype_of(inv)
                return {"pid": inv, "label": constraints.label_of(inv), "inverse_of": pid,
                        **({"datatype": dt} if dt else {}), **({"rank": c["rank"]} if c.get("rank") else {})}
            return {**c, "reversed": True}
        return None
    # walked in rank order until `k` candidates fit (a core one counted, as it
    # was in the top `k`; it is offered by the core's list): with nothing
    # failing, the top `k` as before. What fails on the way is filtered
    kept: list[dict] = []
    as_offered: dict[int, dict] = {}
    n_fit = 0
    removed: list[str] = []
    for c in cands:
        if k is not None and n_fit >= k:
            break
        j = judged(c)
        if j is None:
            if c["pid"] not in core_ids:
                removed.append(c["pid"])
            continue
        n_fit += 1
        if c["pid"] not in core_ids:
            kept.append(c)
            as_offered[id(c)] = j
    out: list[dict] = []
    for c in order(kept):
        j = as_offered[id(c)]
        if all(o["pid"] != j["pid"] for o in out):
            out.append(j)
    deeper = [o["pid"] for o in out if k is not None and int(o.get("rank") or 0) > k]
    excluded: set[str] = set()
    for c in core:
        j = judged(c)
        if j is c:
            continue
        excluded.add(c["pid"])
        if j is not None and all(o["pid"] != j["pid"] for o in out):
            out.append(j)                    # only the other way fits: offered so, among its own
    moved = {o.get("inverse_of") or o["pid"] for o in out}
    filtered = {key: v for key, v in (("candidates", removed),
                                      ("core", sorted(p for p in excluded if p not in moved)),
                                      ("deeper", deeper)) if v}
    return out, excluded, filtered


def text_of(constraints, pid: str) -> dict:
    """What the pick is told of a property besides its label (the checker's
    `text_of`: `reads`, `subject`, `value`, `example`), {} from a checker
    without it."""
    got = getattr(constraints, "text_of", None)
    try:
        return dict(got(pid)) if got is not None else {}
    except Exception:   # noqa: BLE001 — a record not to be read tells nothing
        return {}


def offer_shown(c: dict, constraints=None) -> dict:
    """A candidate as the pick reads it: with the property's text where the
    checker gives one (6., the operator's "I agree, do it": which way it
    reads, its description in it, its ends' classes, Wikidata's example) —
    `reads` holds the description then, said once."""
    text = text_of(constraints, c["pid"]) if constraints is not None else {}
    return {"pid": c["pid"], "label": c.get("label"),
            **(text if text.get("reads") else {"description": c.get("description"), **text}),
            **({"takes": c["datatype"]} if c.get("datatype") else {}),
            **({"reversed": True} if c.get("reversed") else {}),
            **({"inverse_of": c["inverse_of"]} if c.get("inverse_of") else {})}


# ---- the counts -----------------------------------------------------------------

def counts(statements: list[dict], chunks: list[dict] | None = None) -> dict:
    """What the five did in a book: filtered before the pick (statements,
    candidates, core), reversed (swapped, inverse), number words (converted,
    kept as a quote), retried (accepted on the 2nd try, refused again, became
    none), refused only option, the retry's seconds a chunk, and the depth
    (statements offered a candidate from beyond the top 10, those offers,
    the picks of one)."""
    f = [st.get("filtered") or {} for st in statements]
    rv = [st.get("reversed") or {} for st in statements]
    rt = [st.get("retried") for st in statements if st.get("retried")]
    retry_s = [sum(c.get("s", 0.0) for c in ch.get("calls") or [] if c.get("step") == "retry")
               for ch in chunks or []]
    return {"filtered": [sum(1 for x in f if x), sum(len(x.get("candidates") or ()) for x in f),
                         sum(len(x.get("core") or ()) for x in f)],
            "reversed": [sum(1 for x in rv if x.get("how") == "swapped"), sum(1 for x in rv if x.get("how") == "inverse")],
            "numbers": [sum(1 for st in statements if st.get("number_words")),
                        sum(1 for st in statements if st.get("quantity_quote"))],
            "retried": [len(rt), sum(1 for x in rt if x["second_verdict"] in ("ok", "unchecked")),
                        sum(1 for x in rt if x["second_verdict"] == "dropped"),
                        sum(1 for x in rt if x["second"] == "none")],
            "only_option": sum(1 for st in statements if st.get("refused_only_option")),
            "retry_s_chunk": (sum(retry_s) / len(retry_s)) if retry_s else 0.0,
            "deeper": [sum(1 for x in f if x.get("deeper")), sum(len(x.get("deeper") or ()) for x in f),
                       sum(1 for st in statements if st.get("picked_deeper"))]}


def compare_lines(rows: list[tuple[str, dict, dict]]) -> list[str]:
    """compare.md's section: per book (title, before's counts, after's)."""
    if not rows:
        return []
    out = ["", "## Property matching (2026-12-03)", "",
           ("| book | filtered before the pick: statements (candidates / core) | reversed: swapped / inverse "
            "| number words: converted / kept as a quote | retried → accepted on the 2nd try / refused again "
            "/ became none | refused, the only option | retry s/chunk "
            "| offered from beyond the top 10: statements / offers / picked |"), "|" + "---|" * 8]
    for title, _b, a in rows:
        f, rv, nw, rt = a["filtered"], a["reversed"], a["numbers"], a["retried"]
        d = a.get("deeper") or [0, 0, 0]
        out.append(f"| {title} | {f[0]} ({f[1]} / {f[2]}) | {rv[0]} / {rv[1]} | {nw[0]} / {nw[1]} | "
                   f"{rt[0]} → {rt[1]} / {rt[2]} / {rt[3]} | {a['only_option']} | {a['retry_s_chunk']:.1f} | "
                   f"{d[0]} / {d[1]} / {d[2]} |")
    return out


def summary(books: list[dict]) -> list[str]:
    """report.md's section: the counts, then every retried statement (its
    phrase, the first property and why it was refused, the second and its
    verdict) and every refused only option, for the next improvement."""
    sts = [st for b in books for ch in b.get("chunks") or [] for st in ch.get("statements") or []]
    c = counts(sts, [ch for b in books for ch in b.get("chunks") or []])
    rt = [st for st in sts if st.get("retried")]
    only = [st for st in sts if st.get("refused_only_option")]
    # each deeper pick with its chunk's items, so the hand judgment reads the ends by name
    deep = [(st, {str(it.get("id")): it for it in ch.get("items") or []})
            for b in books for ch in b.get("chunks") or [] for st in ch.get("statements") or []
            if st.get("picked_deeper")]
    if not (any(c["filtered"]) or any(c["reversed"]) or any(c["numbers"]) or rt or only or deep):
        return []
    f, rv, nw, r, d = c["filtered"], c["reversed"], c["numbers"], c["retried"], c["deeper"]
    lines = ["", "## Property matching (2026-12-03)", "",
             (f"Filtered before the pick: {f[0]:,} statements ({f[1]:,} of their own candidates, {f[2]:,} core "
              f"properties). Reversed: {rv[0]:,} swapped, {rv[1]:,} by the inverse property. Number words: "
              f"{nw[0]:,} converted, {nw[1]:,} kept as a quote. Retried: {r[0]:,} — accepted on the 2nd try "
              f"{r[1]:,}, refused again {r[2]:,}, became none {r[3]:,}. Refused, the only option: "
              f"{c['only_option']:,}. Retry {c['retry_s_chunk']:.1f} s a chunk. Offered from beyond the "
              f"top 10: {d[0]:,} statements, {d[1]:,} offers, {d[2]:,} picked.")]
    if rt:
        lines += ["", "| phrase | first (why refused) | second | its verdict |", "|---|---|---|---|"]
        for st in rt:
            x = st["retried"]
            lines.append(f"| {st.get('relation')} | {x['first']} ({'; '.join(x.get('first_why') or [])[:160]}) | "
                         f"{x['second']} | {x['second_verdict']} |")
    if deep:
        # the hand judgment's list (the operator's "B"): is the deeper pick the right property?
        lines += ["", "| phrase | subject | picked from beyond the top 10 (rank) | object or value | its verdict |",
                  "|---|---|---|---|---|"]
        def end(i, items: dict) -> str:
            it = items.get(str(i)) or {}
            return f"{it.get('surface') or i}" + (f" ({it['qid']})" if it.get("qid") else "")
        for st, items in deep:
            x = st["picked_deeper"]
            other = end(st["object"], items) if st.get("object") is not None else st.get("value")
            lines.append(f"| {st.get('relation')} | {end(st.get('subject'), items)} | {x['property']} "
                         f"(rank {x['rank']}) | {other} | {(st.get('constraints') or {}).get('verdict')} |")
    if only:
        lines += ["", "| phrase | the only option, refused | why |", "|---|---|---|"]
        for st in only:
            x = st["refused_only_option"]
            lines.append(f"| {x['phrase']} | {x['property']} | {'; '.join(x.get('why') or [])[:160]} |")
    return lines
