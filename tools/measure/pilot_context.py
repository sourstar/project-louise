"""THE HEDGE FLAG BY ConText (the operator, 2026-12-02, "A+C", then "I agree"):
a hedging word flags a statement only where the statement lies in its SCOPE.

The algorithm is ConText's (Harkema, Dowling, Thornblade & Chapman, "ConText:
an algorithm for determining negation, experiencer, and temporal status from
clinical reports", J. Biomed. Inform. 42(5), 2009; NegEx before it, Chapman
et al. 2001), applied to a statement's evidence sentence:
  1. TRIGGERS are marked — the words of `HEDGES`, unchanged, each with its
     class (offer, condition, negation, hearsay, attempt, doubt, conditional,
     imminent)
     — and PSEUDO-TRIGGERS, phrases holding a trigger that do not hedge
     ("non solo", "se ne", "no doubt", "not only"): a trigger inside one is
     not a trigger;
  2. each trigger's scope runs FORWARD (or backward, for a trigger that
     follows what it hedges: "come si dice", "so they say"; both ways, within
     its clause, for a verb in the conditional) until a TERMINATION term
     ("ma", "però", "but", "however"), a clause mark (`BREAKS`: a comma, a
     semicolon, a colon, a bracket, the sentence's end — never a line break,
     which wraps the text) or `MAX_SCOPE` words
     (NegEx's window, widened for long literary clauses);
  3. the statement is hedged where a scope covers one of its ends — its
     subject, its object, or its literal value, as placed in the sentence.
The old flag (any hedging word anywhere in the sentence) is kept beside it
as `hedge_sentence`, so one run measures both: the second reading reads the
statements the scope left out too (`OUT_OF_SCOPE`).

CHOICES OF OURS, said so they can be measured and revisited: the clause marks
as scope ends (ConText ends a scope at the sentence; Italian prose of the
16th–19th century runs a sentence over many clauses, and «Il duca, che non
aveva figli, prese Milano» is no negated capture), and MAX_SCOPE = 8.

The standard, written down: medspaCy's ConTextComponent (pyConText) is the
maintained implementation — its rules as TRIGGER/PSEUDO/TERMINATE with a
direction and a max scope, the same shape as `TRIGGERS` below. Adopting it
means spaCy and a language model's tokenizer for it and Italian rules written
in its format; it would pay if the flag moved out of the pilot into a stage.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

#: a scope's words at most (NegEx: five; long clauses here)
MAX_SCOPE = 8
#: the marks that end a scope: a clause or a sentence ends there
BREAKS = re.compile(r"[,;:.!?()\[\]«»\"]")     # a line break is no end: the text is wrapped
#: the flag kept for the old reading, any trigger anywhere in the sentence
OUT_OF_SCOPE = "hedge_sentence"

#: triggers that FOLLOW what they hedge, by language
BACKWARD = {
    "it": {"hearsay": ("come si dice", "come si narra", "come dicono", "come pare", "a quanto si dice")},
    "en": {"hearsay": ("so they say", "as they say", "as it is said", "as is said")}}
#: the classes whose triggers hedge both ways within their clause: a verb form
BOTH_WAYS = frozenset({"conditional"})
#: phrases holding a trigger that do not hedge
PSEUDO = {
    "it": ("non solo", "non soltanto", "non pure", "non meno", "non poco", "non pochi", "non poche",
           "non appena", "non prima", "non già", "nonché", "né più né meno",
           "se non", "se stesso", "se stessa", "se stessi", "se stesse", "se medesimo", "se medesima",
           "se ne", "se lo", "se la", "se li", "se le", "se gli",
           "senza dubbio", "non v'ha dubbio", "pare che no",
           # «prossimo» after or before a time is the NEXT one, and it came
           # («l'anno prossimo morì»); a «parente prossimo» is a close one
           "anno prossimo", "prossimo anno", "mese prossimo", "prossimo mese", "giorno prossimo",
           "prossimo giorno", "settimana prossima", "prossima settimana", "secolo prossimo",
           "prossimo secolo", "prossima volta", "parente prossimo", "parenti prossimi", "prossimo parente",
           "prossimi parenti", "prossimo congiunto", "prossimi congiunti"),
    "en": ("not only", "not merely", "no doubt", "no less", "not less", "no sooner", "not a few", "not long",
           "nothing but", "no longer", "not until", "none the less", "nonetheless", "no more than",
           "if not", "as if", "even if", "could not but", "no one but")}
#: the words that end a scope, by language (ConText's termination terms)
TERMINATE = {
    "it": ("ma", "però", "tuttavia", "invece", "eppure", "bensì", "nondimeno", "mentre", "sebbene", "benché",
           "quantunque", "eccetto", "tranne", "fuorché", "il quale", "la quale", "i quali", "le quali"),
    "en": ("but", "however", "nevertheless", "yet", "though", "although", "whereas", "except", "apart from",
           "aside from", "which")}


@dataclass(frozen=True)
class Hit:
    cls: str
    word: str
    start: int
    end: int
    direction: str          # forward | backward | both

    def said(self) -> str:
        return f"{self.cls}: {self.word}"


def _pattern(phrase: str) -> re.Pattern:
    return re.compile(r"(?<!\w)" + r"\s+".join(map(re.escape, phrase.split())) + r"(?!\w)", re.I)


def triggers(sentence: str, lang: str | None) -> list[Hit]:
    """Step 1: every trigger in the sentence not inside a pseudo-trigger, by position."""
    from tools.measure import gutenberg_data_pilot as pilot
    lang = lang or ""
    pseudo = [(m.start(), m.end()) for p in PSEUDO.get(lang, ()) for m in _pattern(p).finditer(sentence)]
    back = {(c, w) for c, ws in BACKWARD.get(lang, {}).items() for w in ws}
    found: list[Hit] = []
    words = [(c, w) for c, ws in pilot.HEDGES.get(lang, {}).items() for w in ws] + sorted(back)
    for cls, w in words:
        for m in _pattern(w).finditer(sentence):
            way = "backward" if (cls, w) in back else "both" if cls in BOTH_WAYS else "forward"
            found.append(Hit(cls, w, m.start(), m.end(), way))
    cond = pilot.CONDITIONAL.get(lang)
    for m in (cond.finditer(sentence) if cond else ()):
        found.append(Hit("conditional", m.group(0), m.start(), m.end(), "both"))
    # a longer trigger over a shorter one at the same place ("si dice" over "dice")
    found.sort(key=lambda h: (h.start, -(h.end - h.start)))
    out: list[Hit] = []
    for h in found:
        if any(a <= h.start and h.end <= b for a, b in pseudo):
            continue
        if any(o.start <= h.start and h.end <= o.end and (o.start, o.end) != (h.start, h.end) for o in out):
            continue
        if any((o.start, o.end, o.cls) == (h.start, h.end, h.cls) for o in out):
            continue
        out.append(h)
    return out


def _ends(sentence: str, lang: str) -> list[int]:
    """The positions a scope stops at: each clause mark, each termination term."""
    at = [m.start() for m in BREAKS.finditer(sentence)]
    for t in TERMINATE.get(lang, ()):
        at += [m.start() for m in _pattern(t).finditer(sentence)]
    return sorted(set(at))


def scope(sentence: str, hit: Hit, lang: str | None) -> tuple[int, int]:
    """Step 2: the stretch of the sentence a trigger hedges."""
    ends = _ends(sentence, lang or "")
    words = [m for m in re.finditer(r"\w+", sentence)]
    lo, hi = hit.start, hit.end
    if hit.direction in ("forward", "both"):
        stop = min([e for e in ends if e >= hit.end] or [len(sentence)])
        after = [m for m in words if m.start() >= hit.end and m.end() <= stop][:MAX_SCOPE]
        hi = max(hi, after[-1].end() if after else hit.end)
    if hit.direction in ("backward", "both"):
        stop = max([e + 1 for e in ends if e < hit.start] or [0])
        before = [m for m in words if m.start() >= stop and m.end() <= hit.start][-MAX_SCOPE:]
        lo = min(lo, before[0].start() if before else hit.start)
    return lo, hi


def hedged(sentence: str, spans: list[tuple[int, int]], lang: str | None) -> list[str]:
    """Step 3: the triggers whose scope covers one of `spans` (offsets in
    `sentence`: the statement's subject, object or value), "class: word" each."""
    out = []
    for h in triggers(sentence, lang):
        lo, hi = scope(sentence, h, lang)
        if any(a < hi and lo < b for a, b in spans) and h.said() not in out:
            out.append(h.said())
    return out


def spans_of(st: dict, items: dict[str, dict], ev: list[int], sentence: str) -> list[tuple[int, int]]:
    """A statement's ends placed in its evidence (offsets in the evidence
    text): the occurrences the evidence was cut around (`evidence_ends`),
    else, in a run before them, each end's first occurrence."""
    from tools.measure import gutenberg_data_pilot as pilot
    if st.get("evidence_ends"):
        return [(a - ev[0], b - ev[0]) for a, b in st["evidence_ends"] if ev[0] <= a and b <= ev[1]]
    out = []
    for x in (st.get("subject"), st.get("object")):
        it = items.get(x) or {}
        if it.get("start") is not None and ev[0] <= it["start"] and it["end"] <= ev[1]:
            out.append((it["start"] - ev[0], it["end"] - ev[0]))
    v = st.get("value") if isinstance(st.get("value"), str) else st.get("value_given")
    at = pilot.place(v, sentence) if isinstance(v, str) and v.strip() else None
    if at is not None:
        out.append(at)
    return out


# ---- the old run's flags read again by scope, no model call -------------------

REHEDGE_FILE = "rehedge.json"


def rehedge(out: Path) -> dict:
    """OUT's books' hedge flags (any word in the sentence) split by ConText's
    scope, each side with what OUT/flags.json's second reading said of it:
    "yes" (the sentence states it: the flag was noise), "no", "partly". The
    books stay as they were; OUT/rehedge.json holds the split. A run before
    `evidence_ends` cut its evidence at each end's first occurrence, so some
    of its sentences are not the statement's: the split reads them as given."""
    from tools.measure import gutenberg_data_pilot as pilot
    doc = json.loads((out / pilot.FLAGS_FILE).read_text(encoding="utf-8")) if (out / pilot.FLAGS_FILE).is_file() else {}
    sides = {s: dict.fromkeys(("flagged", "yes", "no", "partly", "unread"), 0) for s in ("in scope", "out of scope")}
    samples: dict[str, list[dict]] = {"in scope": [], "out of scope": []}
    for p in pilot._book_paths(out):
        b = json.loads(p.read_text(encoding="utf-8"))
        rows = (doc.get("books") or {}).get(str(p.relative_to(out))) or []
        i = -1
        for ch in b["chunks"]:
            items = {it["id"]: it for it in ch["items"]}
            for st in ch["statements"]:
                i += 1
                if not (st.get("flags") or {}).get("hedge") or not st.get("evidence_text"):
                    continue
                sentence = st["evidence_text"]
                got = hedged(sentence, spans_of(st, items, st["evidence"], sentence), b.get("lang"))
                side = "in scope" if got else "out of scope"
                row = rows[i] if i < len(rows) and rows[i] else {}
                reading = row.get("reading")
                sides[side]["flagged"] += 1
                if reading:
                    sides[side][reading] += 1
                if len(samples[side]) < 20:
                    samples[side].append({"book": str(p.relative_to(out)), "statement": pilot.said(st, items),
                                          "sentence": sentence[:400], "words": st["flags"]["hedge"],
                                          "in_scope": got, "reading": reading})
    res = {"max_scope": MAX_SCOPE, "sides": sides, "samples": samples}
    (out / REHEDGE_FILE).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    return res


def rehedge_lines(res: dict) -> list[str]:
    lines = ["| hedge flag | flagged | second reading: yes (noise) | no | partly | unread |", "|---|---|---|---|---|---|"]
    lines += [f"| {k} | {c['flagged']} | {c['yes']} | {c['no']} | {c['partly']} | {c['unread']} |"
              for k, c in res["sides"].items()]
    return lines
