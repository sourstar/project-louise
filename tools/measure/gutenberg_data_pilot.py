"""gutenberg-data's PILOT (operator, 2026-11-30: "take 5 non fictional books
for each one of the main languages and process them to extract the same
kind of information contained in wikidata, do it with the system unloaded
for a consistent speed benchmarking"; docs/notes/wiki-gutenberg-amendments.md,
"The mention method, designed").

THE BOOKS: five per main language — the languages of the summary-model
table (2026-11-30, `LANGS`) — selected by the book rule
(app/ask/gutenberg_data.py `select`, its wave the pilot's languages) and picked
by a fixed seed (`pick`: the five lowest sha256(seed + uid)), so another run
picks the same books. Taken ROUND-ROBIN: the first book of every language,
then the second…, so a night cut short still covers every language.

WHAT IS EXTRACTED, PER CHUNK — each book WHOLE, cut by gutenberg's own
chunker (`annotations.chunks_of`, invariant 1), so a chunk end is the
target's own `{uid, chunk_id, text_hash}`:
1. one call: the passage's ITEMS (a label as written in the passage, a type,
   a short description) and its STATEMENTS (subject item, a Wikidata
   property id and its label, an object item or a literal value), only what
   the passage states — Wikidata's own shape;
2. each item's offsets FOUND in the chunk's text by us (the first
   occurrence; an item whose label is not in the text is dropped and
   counted, never guessed);
3. each item's candidates: the node's `wikidata` collection searched by its
   own query encoder and vectors (the decided linking), top `K`;
4. one call: each item's QID among its candidates, or "none" (an answer
   outside the list is "none");
5. each statement's property checked against wikidata-refs (it exists, and
   is a property).
THE OPERATOR'S DECISIONS OF 2026-12-02, on top: the previous chunk's items
come with a passage read right after it (PRONOUNS, `context_of`; `--runs-of`
keeps a capped book's chunks in consecutive runs, `--no-context` is the
baseline); an action is an EVENT item with its class and Wikidata's event
properties, and we write the reverse links (`_event_links`) and "renounced
an office" as the office held, ended by abdication (`_renounced`); a literal
given where the property takes an item is searched and linked as an item,
or made one in the passage (`_values_as_text`). Each is counted in
`compare`. Then, the same day: the hedge flag by ConText's scope
(tools/measure/pilot_context.py); the implied kinds' fates
(tools/measure/pilot_implied.py); the candidates of another kind than the
item's type REMOVED (tools/measure/pilot_types.py) and those the period
cannot admit — the period the book's narrative clock is at
(tools/measure/pilot_clock.py), the side of a life it must fall on included
(tools/measure/periods.py, tools/measure/pilot_lifetime.py: the operator,
"remove the not plausible candidates"); a literal the passage's own words or
dropped (`_quote_literals`); a year a time, never an item; an item id in a
literal through the leaked-id retry.

The model is the language's of the decided table (Qwen3.6-35B-A3B, or
Qwen3.8-27B for fr la de hu ca sv da), at temperature 0 and seed 0.

THE SPEED, consistent: the run says the node's run mode and the models on
the card when it starts (`state`); it is meant to run with the node paused
and nothing else on the card (the operator). Every call's wall time, prompt
and generated tokens are kept; a model's load is timed apart.

READ ONLY for the node's collections: it writes only under `--out` — one
JSON per book (`<lang>/<native_id>.json`, a book already written is not
done again: the run resumes) and `summary.json`; `--report` writes the
Markdown report from them.

    python -m tools.measure.gutenberg_data_pilot --out /root/measure/gutenberg-data-pilot
    python -m tools.measure.gutenberg_data_pilot --out … --report
"""
from __future__ import annotations

import argparse
import bisect
import concurrent.futures
import functools
import hashlib
import itertools
import json
import os
import re
import statistics
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from itertools import zip_longest
from pathlib import Path
from typing import Any

from app.plugins.gutenberg import notes as gnotes

#: the main languages: the summary-model table of 2026-11-30
LANGS = ("en", "zh", "it", "es", "pt", "grc", "el", "nl", "fi", "eo", "fr", "la", "de", "hu", "ca", "sv", "da")
#: the languages the 27B answers for (the same table); every other one the 35B
LANGS_27B = frozenset(("fr", "la", "de", "hu", "ca", "sv", "da"))
MODEL_35B = "louise-chat-qwen3.6-35b-a3b"
MODEL_27B = "louise-chat-qwen3.8-27b"


def model_for(lang: str, override: str | None = None) -> str:
    """The chat model a language's passages are read by: the decided table
    (the 27B for LANGS_27B, the 35B otherwise), or `override` for every
    language — `--model`, to read the same chunks with another model and
    `--compare` the two runs (the operator, 2026-12-06: the Italian test
    book again on Qwen4, against the current logic on the 35B). The book's
    JSON names the model that read it."""
    return override or (MODEL_27B if lang in LANGS_27B else MODEL_35B)
BOOKS = 5
SEED = "gutenberg-data-pilot-1"
#: candidates per item from the wikidata collection
K = 8
#: a chunk's items are searched at once, this many at a time (CLAUDE.md:
#: multi-threading; the 06:09Z run sat on one core while the card waited)
SEARCH_THREADS = min(8, os.cpu_count() or 1)
MAX_TOKENS = 4096
#: items one link call asks about: their candidate lists (K each, label and
#: 200 characters of description) and the passage share the chat model's
#: 16,384-token context with MAX_TOKENS of answer (München, 2026-12-01
#: 13:22Z: the whole chunk's items in one call, HTTP 400). A group the model
#: still refuses is halved.
LINK_ITEMS = 8


class ChatRefused(RuntimeError):
    """The chat model's server refused a request: its status and body."""

    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}: {body}")
        self.status, self.body = status, body

EXTRACT = (
    "You read one passage of a book and write down, in Wikidata's form, the facts the passage itself states.\n"
    "Answer with one JSON object and nothing else:\n"
    '{"items": [{"id": "e1", "label": "<the name exactly as written in the passage>", '
    '"type": "person|place|organization|work|event|concept|other", "description": "<a few words>"}],\n'
    ' "statements": [{"subject": "e1", "property": "<Wikidata property id, e.g. P19>", '
    '"property_label": "<its English label>", "object": "e2"} or with "value": "<a literal: a date, a number, '
    'a string>" in place of "object"]}\n'
    "Only named things the passage mentions, only facts it states, no knowledge from outside it. "
    "Empty lists when there are none.")
#: COMPOUND NAMES (the operator, 2026-12-01: "the whole point is to find new
#: entities and relationships"): the whole an item, each part an item, the
#: statements joining them; the whole's kind the one item the passage may
#: imply without naming it ("implied": true, kept only as such a kind)
COMPOUND = (
    "\nA compound name — a place, a building or a body named after other things, e.g. "
    "\"Cappuccini di porta Vercellina\" or \"Contrada de' Due Muri\" — is an item, and so is each named thing "
    "it is made of (\"Cappuccini\", \"porta Vercellina\"), with the statements that join them: what the whole is, "
    "whom it belongs to, where it is. What the whole is (a monastery, a district) may be an item the passage "
    "implies without naming it: give that item \"implied\": true, and use it only as what a named whole is.")
#: DATES (the operator, 2026-12-02, "ok"): a statement's time as the passage
#: itself states it, as qualifiers — P585 point in time, P580 start, P582 end
WHEN = (
    "\nA statement may carry \"when\": {\"point\": \"<date>\"} or {\"start\": \"<date>\", \"end\": \"<date>\"} — "
    "only a date the passage itself gives for that fact (\"in questo stesso anno 1523\" -> 1523), never one "
    "from outside it.")
QUALIFIER_OF = {"point": "P585", "start": "P580", "end": "P582"}
#: LEAKED IDS (the operator, 2026-12-02, "I agree"): a statement that uses an
#: item id the passage's items never define gets ONE retry for all of them
RESOLVE = (
    "Some statements use item ids that the passage's items do not define. For each such id, name the item "
    "from the passage — its name exactly as written there — or say it cannot be named from the passage. "
    'Answer with one JSON object: {"e36": {"label": "<name as written>", "type": "person|place|organization|'
    'work|event|concept|other", "description": "<a few words>"}, "e8": "unnamed"}.')
_ID = re.compile(r"\be\d+\b")
#: LISTS AND AGREEMENTS (the operator, 2026-12-02, "Add it to the next run":
#: the Treaty of Aachen passage kept Piacenza and lost Parma, Guastalla and
#: the treaty itself): each member of a list an item with the statement, a
#: named treaty or agreement an item with its parties and what it settled
LISTS = (
    "\nEach member of a list is an item, and the statement is made for each one: \"i ducati di Parma, "
    "Piacenza e Guastalla\" is three items, each with the statement. A named treaty or agreement (the Treaty of "
    "Aachen, a peace, an alliance) is an item, with the statements the passage makes about it: who signed it, "
    "what it ceded or settled, and when.")
#: PRONOUNS (the operator, 2026-12-02, "2. I agree"): the items the previous
#: chunk named come with the passage, so a pronoun or a relative clause at its
#: start can take its subject from them; A checks the result as usual
PRONOUNS = (
    "\nThe passage may come with the items named just before it (ids p1, p2, …). A pronoun or a relative clause "
    "(\"il quale\", \"egli\", \"costui\", \"he\", \"which\") takes its subject from the passage or from that "
    "list: use the listed item's id, never a new item for it.")
#: THE EVENT FORM (the operator, 2026-12-02, "6. Build the event form now"):
#: an action the passage states is an event item, Wikidata's own shape for it
#: — its class (P31), participants, winner, place, date and war; the reverse
#: links on its place and its participants are written by us (`_event_links`)
EVENTS = (
    "\nAn action the passage states — a capture or seizure, a siege, a defeat or a victory, a signing, a "
    "renunciation or abdication, a sack, an occupation, an execution — is an EVENT: an item with \"type\": \"event\" "
    "and \"kind\": \"siege|battle|capture|treaty|abdication|sack|occupation|execution|other\". Its label is its name "
    "as written where the passage names it (\"la battaglia di Pavia\"), else the words that state it, exactly as "
    "written (\"prese Fonterabia\"). Its statements have the event as subject: its participants (P710), the winner "
    "where stated (P1346), its place (P276), its date (P585, or start P580 and end P582) and the war it was part of "
    "where stated (P361).")
#: DISPUTED CLAIMS (the operator, 2026-12-02, "Italian only", on München's
#: proposal): a statement the passage disputes, corrects or calls a legend is
#: written as the claim it is, with who or what disputes it (P1310 "statement
#: disputed by") and its nature (P5102: disputed, legend, …) as qualifiers —
#: never a free phrase about the facts. Chunk 27: Verri's two facts on the
#: arti lombarde, "per prove emerse posteriormente" unfounded
DISPUTED = (
    "\nA statement the passage disputes, corrects or calls a legend (a fact a source reported and the passage "
    "says is unfounded) is still written as the claim, with \"disputed\": {\"by\": \"<id of the item that "
    "disputes it: the author, a later proof, another source>\", \"nature\": \"disputed|legend|false|doubtful\"}"
    " — never as a relation about the facts.")
#: AN ITEM'S OWN YEAR (the operator, 2026-12-02, "A + B", then "Go and test it"):
#: the passage's own words that place THIS item in a year, quoted and found in the
#: passage, the one date besides a statement's own that removes candidates
#: (`one_chunk`); every other date only orders them. München's 49 removals of the
#: 9ce2bb44 rerun took a date from where a name sat: an index entry, an aside
#: («un teatro … che durò fino al 1708»), a preface's list, a cited writer
ITEM_WHEN = (
    "\nAn item may carry \"when\": the words of the passage, copied exactly, that place THIS item in a year — "
    "the year of what it does or undergoes in the passage (\"nel 1524 il duca Francesco II entrò\" -> \"nel 1524\"). "
    "Never a year that dates something else near it, never for an author or a work the passage cites, never in "
    "an index or a table of contents; leave it out where the passage places the item in no year.")
EXTRACT += COMPOUND + WHEN + LISTS + PRONOUNS + EVENTS + DISPUTED + ITEM_WHEN
LINK = (
    "For each item, choose the Wikidata entity it is, among ITS candidates only, from the passage's context. "
    'Answer with one JSON object mapping each item id to a QID from its list, or "none": {"e1": "Q42", "e2": "none"}.')
#: B (operator, 2026-12-01, "A+B"): each relation in the model's own words,
#: a property never written from memory — it is chosen from a candidate list
#: as an item is (`PICK`)
EXTRACT_B = (
    "You read one passage of a book and write down, in Wikidata's form, the facts the passage itself states.\n"
    "Answer with one JSON object and nothing else:\n"
    '{"items": [{"id": "e1", "label": "<the name exactly as written in the passage>", '
    '"type": "person|place|organization|work|event|concept|other", "description": "<a few words>"}],\n'
    ' "statements": [{"subject": "e1", "relation": "<the relation in a short English phrase, e.g. \'died in\', '
    '\'was born on\', \'was the author of\'>", "object": "e2"} or with "value": "<a literal: a date, a number, '
    'a string>" in place of "object"]}\n'
    "Only named things the passage mentions, only facts it states, no knowledge from outside it. "
    "Empty lists when there are none." + COMPOUND + WHEN + LISTS + PRONOUNS + EVENTS + DISPUTED)
EXTRACT_B += ITEM_WHEN
PICK = (
    "For each statement, choose the Wikidata property that states its relation, among ITS candidates or the "
    "core properties only, from the statement and the passage; a property must take the statement's object "
    '("takes"). Answer with one JSON object mapping each statement id to a property id from those lists, or '
    '"none": {"s1": "P20", "s2": "none"}.')
#: PROPERTY MATCHING (2026-12-03, tools/measure/pilot_props.py): what the
#: type filter marks on a statement's candidates, said to the pick
PICK_MARKS = (
    ' A candidate marked "reversed" states the relation the other way round: the statement\'s object is its '
    'subject. One marked "inverse_of" is the inverse of that property, stated the statement\'s way. A '
    'statement\'s "not" lists the core properties it cannot take.')
#: WHAT A PROPERTY MEANS AND WHICH WAY IT READS (the operator, 2026-12-03, "I
#: agree, do it"; tools/measure/pilot_props.py 6.): each property's text, said
#: to the pick and to the second reading alike (READS)
READS = (
    ' Every property reads SUBJECT → VALUE: the statement\'s subject is its SUBJECT, its object or value its '
    'VALUE. Its "reads" says what the VALUE is to the SUBJECT, in Wikidata\'s own description; "subject" and '
    '"value" name the classes each must belong to, and "example" is Wikidata\'s own, SUBJECT → VALUE. A '
    'property states a statement only where its subject and its object stand in it that way round and the '
    'property means what the statement says, not only what its label sounds like.')
PICK_MARKS += READS
PICK += PICK_MARKS
#: LINK AND PICK IN ONE CALL (the operator, 2026-12-02, "8. Measure it",
#: behind `--merged`): the passage read once for both choices
MERGED = (
    "Two choices on one passage. ITEMS: for each item, choose the Wikidata entity it is, among ITS candidates "
    "only, from the passage's context. STATEMENTS: for each statement, choose the Wikidata property that states "
    "its relation, among ITS candidates or the core properties only; a property must take the statement's object "
    '("takes"). Answer with one JSON object mapping each item id to a QID from its list or "none", and each '
    'statement id to a property id from those lists or "none": {"e1": "Q42", "e2": "none", "s1": "P20", "s2": "none"}.')
MERGED += PICK_MARKS
#: the calls that link or pick, counted together in compare.md — a set, never a
#: list or tuple of words: one that begins "link" reads as the coreutils command
#: that makes a hard link (tests/test_no_hard_links.py; staging of 6d3ab6b4)
LINKING_STEPS = frozenset({"link", "pick", "link+pick"})
#: the merged call's items and statements, as JSON characters, at most (one
#: call a chunk where they fit; a group the server refuses is halved)
MERGED_CHARS = 24_000
#: datatypes a statement read from a book never takes: an identifier in an
#: outside database, a file, a link, a shape (München, 2026-12-02: "was duke
#: of" filled with DUC ID, INDUCKS character ID…; "was minister of" with
#: regjeringen.no ministry ID…) — left out of B's candidates
EXCLUDED_DATATYPES = frozenset({"external-id", "commonsMedia", "url", "geo-shape", "tabular-data", "math",
                                "musical-notation", "wikibase-lexeme", "wikibase-form", "wikibase-sense",
                                "wikibase-property", "entity-schema"})
#: THE CORE: the general properties Wikidata models roles and events with,
#: which a relation phrase never names ("was duke of" -> P39 position held,
#: "came to the service of" -> P108 employer, "defeated … at Bicocca" -> P607
#: conflict): offered to every pick beside the ones found (München's sample of
#: 30 "none" in the Italian book, 2026-12-02: most were never offered)
CORE_PROPERTIES = ("P31", "P39", "P97", "P108", "P463", "P607", "P1344", "P710", "P793", "P276", "P131", "P17",
                   "P19", "P20", "P569", "P570", "P26", "P22", "P25", "P40", "P3373", "P50", "P571", "P576",
                   "P1891", "P361", "P527",
                   # München, 2026-12-02: end cause, killed by, manner of death, residence
                   "P1534", "P157", "P1196", "P551",
                   # the event form (2026-12-02): winner, point in time, start and end time
                   "P1346", "P585", "P580", "P582")
#: the event form's classes: an event's kind -> the class its P31 links to,
#: searched and linked as any item (never a QID written here)
EVENT_KINDS = {"siege": "siege", "battle": "battle", "capture": "capture", "treaty": "treaty",
               "abdication": "abdication", "sack": "sack", "occupation": "military occupation",
               "execution": "execution"}
#: the kinds whose participants take P607 "conflict"; the others P1344 "participant in"
MILITARY = frozenset({"siege", "battle", "capture", "sack", "occupation"})
#: the properties the forms write themselves, with their labels
FORM_LABELS = {"P31": "instance of", "P793": "significant event", "P607": "conflict",
               "P1344": "participant in", "P39": "position held"}
#: a disputed claim's nature -> the class its P5102 links to, searched and linked as any item
NATURES = {"disputed": "disputed", "legend": "legend", "false": "false statement", "doubtful": "doubt"}
#: "renounced X" -> P39 X ended (P582) by abdication (P1534), X an office
RENOUNCED = re.compile(r"\b(renounc|abdicat|rinunci|abdic)", re.I)
#: the previous chunk's items shown with a passage, at most
BEFORE_ITEMS = 12
#: POTENTIAL-ERROR FLAGS (the operator, 2026-12-02, "5. I agree"): words in a
#: statement's evidence sentence that make it less than a plain fact — an
#: offer, a condition, a negation, hearsay, an attempt, a doubt, the
#: conditional — by language; «gli offerse la libertà mediante il pagamento di
#: ventimila ducati» is no "Morone paid ransom". A flag, never a removal.
#: IMMINENT (München's hand judgment of #1179, 2026-12-03): an event the
#: passage says is coming has not happened — «la prossima estinzione» of the
#: Farnese and the Medici, negotiated in 1729, became "Farnesi extinct 1729"
#: (the lines ended in 1731 and 1737); `pilot_context.PSEUDO` keeps "l'anno
#: prossimo" (the next year: it did happen) and "parente prossimo" out.
HEDGES: dict[str, dict[str, tuple[str, ...]]] = {
    "it": {"offer": ("offerse", "offrì", "offrirono", "offerto", "propose", "proposero", "proposta"),
           "condition": ("se", "qualora", "mediante", "purché", "a patto che", "a condizione che"),
           "negation": ("non", "né", "mai", "nessuno"),
           "hearsay": ("si disse", "dicesi", "si dice", "si narra", "pare", "sembra", "dicono", "corse voce"),
           "attempt": ("voleva", "volle", "tentò", "tentarono", "cercò di", "cercarono di"),
           "doubt": ("forse", "probabilmente", "verosimilmente"),
           "imminent": ("prossimo", "prossima", "prossimi", "prossime", "imminente", "imminenti",
                        "stava per", "stavano per", "in procinto di", "sul punto di",
                        "futuro", "futura", "futuri", "future")},
    "en": {"offer": ("offered", "offers", "proposed", "proposes"),
           "condition": ("if", "unless", "provided that", "on condition", "in exchange for"),
           "negation": ("not", "never", "nor", "no"),
           "hearsay": ("it is said", "is said to", "was said to", "reportedly", "rumoured", "rumored",
                       "allegedly", "seems", "seemed", "appears", "appeared"),
           "attempt": ("tried", "attempted", "sought to", "wanted to", "intended to"),
           "doubt": ("perhaps", "probably", "possibly", "maybe"),
           "conditional": ("would", "could", "might"),
           "imminent": ("imminent", "impending", "about to", "on the point of", "on the verge of",
                        "forthcoming", "future")}}
#: the conditional mood by its ending, where a language marks it so (avrebbe, sarebbero)
CONDITIONAL = {"it": re.compile(r"\b\w+(?:rebbe|rebbero)\b", re.I)}
#: a property Wikidata says takes one value (single-value, single-best-value):
#: only there is another value in our record a DISAGREEMENT, not an addition
SINGLE_VALUE = frozenset({"Q19474404", "Q52060874"})
#: DESCRIPTIVE, never dropped (the operator, 2026-12-02, "Option 1, they can
#: be scrubbed later"): a statement whose phrase is only a verb of having or
#: being, both ends unlinked, no date — «la mula … con li stafferi» -> "mula |
#: had | stafferi" — is marked, kept with its evidence, counted apart from facts.
#: The phrases are English (B's relations, A's labels), the passage's own
#: words where the model kept them
GENERIC = frozenset({"had", "has", "have", "having", "is", "was", "were", "are", "be", "been", "being",
                     "had a", "has a", "was a", "is a", "were a",
                     "ebbe", "aveva", "avevano", "ha", "hanno", "è", "era", "erano", "fu", "furono", "avere", "essere"})
#: the second reading (5d) asks about the flagged statements of a chunk at once
SECOND = (
    "For each statement, say whether its sentence states it. Answer with one JSON object mapping each id to "
    '"yes", "no" or "partly": {"f1": "yes", "f2": "partly"}.'
    # the property's text, its ends named (the operator, 2026-12-03, "the same
    # text goes into the second reading's question"): the way round is read too
    ' A statement may come with its "property", its ends named "SUBJECT" and "VALUE".' + READS
    + ' A sentence that states the relation the other way round does not state it.')
#: the read-back cosine under which a statement is flagged: this share of the run's own
READBACK_QUANTILE = 0.10
#: flagged statements a second-reading call carries
SECOND_BATCH = 16
FLAGS_FILE = "flags.json"
#: the second reading of EVERY statement (`--second-reading --every`), beside it
EVERY_FILE = "reading-every.json"
#: B: the properties a relation phrase is offered, of them named by it at most
PROP_K = 10
PROP_BY_NAME = 5
#: B: how deep the search goes for them (the operator, 2026-12-03, "B"): the
#: type filter walks this ranked list until PROP_K fit (pilot_props, DEPTH)
PROP_DEPTH = 30

_QID = re.compile(r"\bQ[1-9]\d*\b")
_PID = re.compile(r"^P[1-9]\d*$")


# ---- the books ---------------------------------------------------------------

def pick(uids: Iterable[str], n: int = BOOKS, seed: str = SEED) -> list[str]:
    """The `n` uids with the lowest sha256(seed + uid): fixed, whatever the order read."""
    return sorted(uids, key=lambda u: hashlib.sha256(f"{seed}{u}".encode()).hexdigest())[:n]


def spread(n: int, cap: int | None, runs_of: int = 1) -> list[int]:
    """The chunk indices read of a book of `n`: all of them, or `cap` spread
    evenly from the first to the last (the 2026-12-01 morning pass: ~19 s a
    chunk on the 35B made whole books a matter of days). `runs_of` K: the
    cap read as runs of K consecutive chunks, their starts spread — so a
    chunk's previous one is read before it (PRONOUNS)."""
    if cap is None or cap >= n:
        return list(range(n))
    if runs_of > 1:
        k = min(runs_of, n)
        return sorted({s + j for s in spread(n - k + 1, max(1, cap // k)) for j in range(k)})
    if cap <= 1:
        return [0]
    return sorted({round(i * (n - 1) / (cap - 1)) for i in range(cap)})


def section_chunks(codex, record: dict) -> list[list[str]]:
    """Each section's chunk texts, as the collection's chunker cuts it alone
    (the book chunker restarts at every section)."""
    from app.format import layers
    row = {"uid": record["uid"], "native_id": record["native_id"]}
    return [[c["text"] for c in layers.chunks_for_document(codex, row, [(str(h or ""), str(t or ""))],
                                                            title=record.get("title"))]
            for h, t in (tuple(x) for x in record.get("sections") or [])]


def chapter_periods(record: dict, per_section: list[list[str]], roles: list[str],
                    cut: list[tuple[str, str]]) -> dict[int, Any]:
    """Each chapter's period (tools/measure/pilot_clock.py `chapter_period`)
    keyed by its first chunk: its heading's years and its summary chunks'
    (role `argument`). Only a section holding a body chunk is a chapter (a
    title page's "Milano 1884" is its printing, not a time the text is at);
    none where the sections' chunks are not the record's."""
    from tools.measure import pilot_clock
    if [t for _, t in cut] != [t for texts in per_section for t in texts] or len(roles) != len(cut):
        return {}
    out, k = {}, 0
    for (h, _t), texts in zip((tuple(x) for x in record.get("sections") or []), per_section):
        mine = range(k, k + len(texts))
        k += len(texts)
        if not texts or not any(roles[j] == "body" for j in mine):
            continue
        got = pilot_clock.chapter_period(str(h or ""), [cut[j][1] for j in mine if roles[j] == "argument"])
        if got is not None:
            out[mine.start] = got
    return out


#: the roles whose chunks move the narrative clock (`pilot_clock.Clock`)
CLOCK_ROLES = frozenset({"body"})


def chunk_roles(codex, record: dict, cut: list[tuple[str, str]], book_dir: Path | None = None,
                per_section: list[list[str]] | None = None) -> tuple[list[str], dict]:
    """Each chunk's role (app/plugins/gutenberg/structure.py: title page,
    contents, a chapter's summary, a byline, Gutenberg's header, or body), and
    the book's structure. The record's chunks are its sections' chunks one
    after the other (the book chunker restarts at each section); where cutting
    section by section does not give the same texts, every chunk is "body" and
    the structure says why. The book's own marks come from the record
    (`extra.marks`, parser 13) or, read at read time, from its EPUB in
    `book_dir` (structure.marks_at_read); with neither, the rules alone.
    `per_section`: `section_chunks`, where the caller already cut them."""
    from app.plugins.gutenberg import structure
    sections = [tuple(x) for x in record.get("sections") or []]
    per = per_section if per_section is not None else section_chunks(codex, record)
    cuts = iter(per)
    marks = (record.get("extra") or {}).get("marks")
    source = "record" if marks else None
    if marks is None and book_dir is not None:
        marks = structure.marks_at_read(book_dir, record["native_id"], sections)
        source = "epub" if marks else None
    def one(h: str, t: str) -> list[str]:
        return next(cuts)           # structure.chunk_roles asks each section once, in order
    r = structure.roles(sections, marks)
    got = structure.chunk_roles(sections, one, r)
    said = {"version": structure.VERSION, "collection": r.collection, "authors": list(r.authors),
            "marks": source or "none", "marked": list(r.marked)}
    if [t for _, t in cut] != [t for texts in per for t in texts]:
        return ["body"] * len(cut), {**said, "unaligned": "the sections' chunks are not the record's: all read"}
    said["chunks"] = {k: got.count(k) for k in structure.ROLES if got.count(k)}
    return got, said


def read_with_notes(codex, record: dict, cut: list[tuple[str, str]]):
    """The passages read: each chunk with its notes at their markers
    (app/plugins/gutenberg/notes.py), and the notes found. A section's
    HEADING calls notes too ("GOETHE E DIDEROT[15]"), so the headings are
    pieces, before their sections' chunks, where the chunks are the
    sections' (as `chunk_roles` checks); the extraction reads no heading, so
    a note a heading calls stays where the book put it. `found`'s pieces are
    then headings and chunks: `notes_read` is given each chunk's own piece."""
    from app.format import layers
    sections = [tuple(x) for x in record.get("sections") or []]
    row = {"uid": record["uid"], "native_id": record["native_id"]}
    texts = [t for _, t in cut]
    per = [[c["text"] for c in layers.chunks_for_document(codex, row, [(h, t)], title=record.get("title"))]
           for h, t in sections] if sections else []
    if not per or [t for cs in per for t in cs] != texts:
        found = gnotes.find(texts)
        return found, gnotes.inline(texts, found), list(range(len(texts)))
    pieces: list[str] = []
    heads: set[int] = set()
    of_chunk: list[int] = []
    for (h, _), cs in zip(sections, per):
        heads.add(len(pieces))
        pieces.append(str(h or ""))
        for t in cs:
            of_chunk.append(len(pieces))
            pieces.append(t)
    found = gnotes.find(pieces, frozenset(heads))
    read = gnotes.inline(pieces, found, frozenset(heads), unread=frozenset(heads))
    return found, [read[j] for j in of_chunk], of_chunk


def notes_read(found, i: int, text: str, passage: str) -> dict:
    """What a chunk's passage owes to its notes (app/plugins/gutenberg/notes.py):
    nothing where it is the chunk; else how many notes it carries at their
    markers and the hash of the text read."""
    if passage == text:
        return {}
    from app.engines.embeddings import chunk_text_hash
    return {"notes_inlined": sum(1 for m in found.markers if m.piece == i),
            "read_hash": chunk_text_hash(passage).hex(), "read_chars": len(passage)}


def body_indices(roles: list[str], cap: int | None, runs_of: int, key: str) -> list[int]:
    """The chunks a fact is read from: the body's alone (the operator,
    2026-12-07: a contents, a title page, a summary are not prose). `cap`:
    that many, as runs of `runs_of` consecutive body chunks whose starts are
    drawn by `key` (a seed and the book) anywhere in the body — never the
    book's first chunks by construction, which read only front matter in the
    first blind test."""
    body = [i for i, r in enumerate(roles) if r == "body"]
    if cap is None or cap >= len(body):
        return body
    k = max(1, min(runs_of, cap))
    inside = set(body)
    starts = [i for i in body if all(i + j in inside for j in range(k))] or body
    starts.sort(key=lambda i: hashlib.sha256(f"{key}{i}".encode()).hexdigest())
    taken: set[int] = set()
    for i in starts:
        run = set(range(i, i + k)) & inside
        if not run & taken:
            taken |= run
        if len(taken) >= cap:
            break
    return sorted(taken)


def chunk_indices(n: int, cap: int | None, runs_of: int, wanted: list[int] | None) -> tuple[list[int], list[int]]:
    """(the chunk indices read of a book of `n`, the asked ones beyond it):
    `wanted` alone where chunks were asked by index (--chunks), else `spread`."""
    if wanted is None:
        return spread(n, cap, runs_of), []
    return [i for i in wanted if 0 <= i < n], [i for i in wanted if i >= n]


def round_robin(by_lang: dict[str, list[Any]], langs: Iterable[str] = LANGS) -> list[tuple[str, Any]]:
    """The first of every language, then the second…: a run cut short covers every language."""
    out, i = [], 0
    langs = [lang for lang in langs if by_lang.get(lang)]
    while any(i < len(by_lang[lang]) for lang in langs):
        out += [(lang, by_lang[lang][i]) for lang in langs if i < len(by_lang[lang])]
        i += 1
    return out


# ---- one chunk ----------------------------------------------------------------

@dataclass
class Call:
    """One model call: its answer's text and what it cost."""
    text: str
    seconds: float
    prompt_tokens: int = 0
    completion_tokens: int = 0


@dataclass
class ChunkResult:
    items: list[dict] = field(default_factory=list)
    statements: list[dict] = field(default_factory=list)
    dropped_items: int = 0
    #: implied items the model gave, and of them dropped by the guard (no
    #: placed whole points at them) — München, 2026-12-02: none kept, cause unread
    implied_seen: int = 0
    implied_dropped: int = 0
    #: C (2026-12-02): what became of each implied item (tools/measure/pilot_implied.py)
    implied_fates: dict = field(default_factory=lambda: {"placed": 0, "kept": 0, "no statement": 0,
                                                          "only as subject": 0})
    #: item ids statements used and the passage's items never defined: how
    #: many, named on the retry, and left open (an unknown value)
    leaked: dict = field(default_factory=lambda: {"ids": 0, "named": 0, "open": 0})
    #: literals that held an item id: mended from the passage's items
    #: (`_defined_in_values`), or sent through the leaked-id retry
    ids_in_values: int = 0
    #: items whose label is a year or a date: made the statements' time values (bug 6)
    dates_as_values: int = 0
    #: LITERALS AS THE PASSAGE WRITES THEM (bug 3, `_quote_literals`): not found
    #: in the passage, found once re-asked, and dropped ("literal not in the passage")
    literals: dict = field(default_factory=lambda: {"not_in_passage": 0, "quoted": 0, "dropped": 0})
    dropped_literals: list[dict] = field(default_factory=list)
    #: the candidates the period left out (bug 4), and the passage's own period
    period_removed: int = 0
    passage_period: Any = None
    #: the candidates removed as of another kind than the item's type
    type_removed: int = 0
    #: ITEM_WHEN: items' own years given, kept, not in the passage, stating no year
    item_when: dict = field(default_factory=lambda: {"given": 0, "kept": 0, "not_in_passage": 0, "no_year": 0})
    #: statements whose object is their own subject, dropped
    self_statements: int = 0
    #: THE NARRATIVE CLOCK (tools/measure/pilot_clock.py): the chunk's dates in
    #: text order, and the clock it started from
    timeline: list = field(default_factory=list)
    clock_start: Any = None
    #: VALUES AS TEXT: literals given where the property takes an item, and of
    #: them linked, made a new item placed in the passage, or not in the passage
    values: dict = field(default_factory=lambda: {"literals": 0, "linked": 0, "new": 0, "not_placed": 0})
    #: POTENTIAL ENTITIES (9c): the items whose label the passage does not
    #: hold — dropped from the statements, kept here with their words
    unplaced: list[dict] = field(default_factory=list)
    calls: list[dict] = field(default_factory=list)
    search_s: float = 0.0
    #: the type order's seconds (tools/measure/pilot_types.py)
    type_s: float = 0.0
    #: AN UNLINKED OBJECT (tools/measure/pilot_objects.py): asked, titles named
    #: from the passage, proper names kept as new entities, waiting
    objects: dict = field(default_factory=lambda: {"asked": 0, "named": 0, "new": 0, "waits": 0})
    error: str | None = None


def parse_json(text: str) -> dict:
    """The answer's JSON object (llm's own readers: thinking stripped, the last object kept)."""
    from app.engines import llm
    got = llm._last_json_object(llm.strip_think(text or ""))
    return got if isinstance(got, dict) else {}


def place(label: str, text: str) -> tuple[int, int] | None:
    """The code-point offsets of `label`'s first occurrence in `text` (exact,
    else ignoring case), or None."""
    if not label:
        return None
    i = text.find(label)
    if i < 0:
        i = text.casefold().find(label.casefold())
        if i < 0 or len(text.casefold()) != len(text):
            return None
    return i, i + len(label)


def one_chunk(text: str, *, ask: Callable[[list[dict]], Call],
              search: Callable[[str], list[dict]],
              prop_ok: Callable[[str, str | None], tuple[str | None, str]],
              find_props: Callable[[str], list[dict]] | None = None,
              check=None, entity: Callable[[str], dict | None] | None = None,
              book=None, before: list[dict] | None = None, lang: str | None = None,
              readback: Callable[[list[str]], list[list[float]]] | None = None,
              merged: bool = False, reaches: Callable[..., bool | None] | None = None,
              narrative=None, quote: bool = False, constraints=None) -> ChunkResult:
    """Steps 1–5 on one chunk. `find_props` (B): each statement's relation
    phrase searched among the properties, one call picks among them.
    `check` (A, tools/measure/wikidata_constraints.py): each statement's
    verdict against its property's constraints. `entity` and `book`
    (tools/measure/periods.py): each item's candidates ordered by the
    period it is spoken of in — the passage's date, else the book's.
    `before` (PRONOUNS): the previous chunk's items, `context_of` of its
    result — shown with the passage, their QIDs carried, never searched again.
    `lang` and `readback` (POTENTIAL-ERROR FLAGS, `_flag`): the book's
    language for the hedging words, and the collection's encoder for the
    read-back cosine. `merged` (B only, "8. Measure it"): the link and the
    pick in one call (`_merged_call`). `reaches` (the constraint checker's
    class walk): each item's candidates ordered by its type after the period
    (tools/measure/pilot_types.py, DELICATE's type consistency). `narrative`
    (tools/measure/periods.py): the period the chunks before last stated, for
    a passage that states none — the book's clock at the chunk's start
    (tools/measure/pilot_clock.py `Clock.to`). `quote` (bug 3): every literal value the
    passage's own words, re-asked once where it is not (`_quote_literals`).
    `constraints` (the checker, B: PROPERTY MATCHING, tools/measure/pilot_props.py):
    the candidates set against their type constraints before the pick, the
    other way round where only that fits, a quantity's number words read, and
    one retry of a refused property."""
    r = ChunkResult()
    shown_before = {f"p{n}": it for n, it in enumerate(before or [], 1)}
    lines = "\n".join(f"{pid}: {it['label']} ({it.get('type') or 'item'}"
                      + (f", {it['qid']}" if it.get("qid") else "") + ")" for pid, it in shown_before.items())
    first = ask([{"role": "system", "content": EXTRACT_B if find_props is not None else EXTRACT},
                 {"role": "user", "content": (f"Items named just before this passage:\n{lines}\n\nPassage:\n{text}"
                                              if lines else text)}])
    r.calls.append({"step": "extract", "s": first.seconds, "prompt": first.prompt_tokens,
                    "generated": first.completion_tokens})
    got = parse_json(first.text)
    items: dict[str, dict] = {}
    from tools.measure import periods as periods_mod
    dates: dict[str, str] = {}
    for it in got.get("items") or []:
        if not isinstance(it, dict) or not it.get("id") or not isinstance(it.get("label"), str):
            continue
        if periods_mod.reads_as_date(it["label"]):
            dates[str(it["id"])] = it["label"].strip()      # bug 6: a time, never an item
            continue
        at = place(it["label"], text)
        implied = it.get("implied") in (True, 1) or str(it.get("implied")).strip().lower() in ("true", "yes")
        r.implied_seen += bool(implied)
        if at is not None and implied:
            r.implied_fates["placed"] += 1   # C: its label is in the passage, an ordinary item
        if at is None and implied:
            # the kind of a compound named in the passage (COMPOUND): unplaced,
            # kept only if a placed item's statement points at it (below)
            items[str(it["id"])] = {"id": str(it["id"]), "surface": it["label"].strip(), "start": None, "end": None,
                                    "type": it.get("type"), "description": it.get("description"), "qid": None,
                                    "implied": True}
            continue
        if at is None:
            r.dropped_items += 1
            r.unplaced.append({"label": it["label"], "type": it.get("type"), "description": it.get("description")})
            continue
        items[str(it["id"])] = {"id": str(it["id"]), "surface": text[at[0]:at[1]], "start": at[0], "end": at[1],
                                "type": it.get("type"), "description": it.get("description"), "qid": None,
                                **({"kind": str(it["kind"]).strip().lower()}
                                   if str(it.get("type")) == "event" and it.get("kind") else {}),
                                **_item_when(it.get("when"), text, r)}
    for st in got.get("statements") or []:
        if not isinstance(st, dict):
            continue
        if str(st.get("object")) in dates:
            st["value"], st["object"] = dates[str(st["object"])], None
            r.dates_as_values += 1
        elif isinstance(st.get("value"), str) and any(x in dates for x in _ID.findall(st["value"])):
            st["value"] = _ID.sub(lambda m: dates.get(m.group(0), m.group(0)), st["value"])
            r.dates_as_values += 1
    # PRONOUNS: a previous-chunk item a statement uses, carried as it was
    used = {str(x) for st in got.get("statements") or [] if isinstance(st, dict)
            for x in (st.get("subject"), st.get("object")) if x is not None}
    for pid, it in shown_before.items():
        if pid in used and pid not in items:
            items[pid] = {"id": pid, "surface": it["label"], "start": None, "end": None, "type": it.get("type"),
                          "description": it.get("description"), "qid": it.get("qid"), "before": True}
    unnamed = _resolve_leaks(text, got, items, ask=ask, r=r)
    # THE EVENT FORM: each placed event an instance of its kind's class, an
    # implied item linked as any other
    for iid, it in list(items.items()):
        cls = EVENT_KINDS.get(it.get("kind") or "")
        if cls and it.get("start") is not None:
            kid = _class_item(items, it["kind"], cls)
            got.setdefault("statements", []).append(
                {"subject": iid, "property": "P31", "property_label": FORM_LABELS["P31"],
                 "relation": FORM_LABELS["P31"], "object": kid, "_form": "event"})
    _keep_implied_as_objects(items, got.get("statements") or [], r)
    # DISPUTED CLAIMS: the nature's class, an implied item linked as any other
    for st in got.get("statements") or []:
        d = st.get("disputed") if isinstance(st, dict) else None
        if isinstance(d, dict):
            word = str(d.get("nature") or "disputed").strip().lower()
            label = NATURES.get(word, NATURES["disputed"])
            kid = _class_item(items, f"nature_{label.replace(' ', '_')}", label, "the nature of a statement")
            st["_disputed"] = {"by": str(d.get("by")) if d.get("by") is not None else None, "nature": kid}
    if any(RENOUNCED.search(str(st.get("relation") or st.get("property_label") or ""))
           for st in got.get("statements") or [] if isinstance(st, dict)):
        _class_item(items, "abdication", EVENT_KINDS["abdication"])     # the end cause "renounced" may take
    t0 = time.monotonic()
    cands: dict[str, list[dict]] = {}
    from app.ask import retrieval

    def one(iid: str) -> tuple[str, list[dict], str | None]:
        it = items[iid]
        try:
            return iid, search(it["surface"], it.get("description") or None)[:K_HYBRID], None
        except retrieval.CandidatesUnavailable:
            raise                         # no candidate search here at all: the run stops, saying why
        except Exception as e:   # noqa: BLE001 — said in the book's result
            return iid, [], f"search: {type(e).__name__}: {e}"[:300]
    with concurrent.futures.ThreadPoolExecutor(max_workers=SEARCH_THREADS) as pool:
        for iid, found, err in pool.map(one, [i for i in items if not items[i].get("before")]):
            cands[iid] = found
            r.error = r.error or err
    r.search_s = time.monotonic() - t0
    listed = {iid: c for iid, c in cands.items() if c}
    # every candidate's record read side by side before the period and type
    # steps ask for them one by one (München's py-spy, 2026-12-06: the card idle
    # while one core read wikidata's records in turn); same records, same answers
    if hasattr(constraints, "prefetch"):
        constraints.prefetch(c.get("qid") for cs in listed.values() for c in cs)
    stated = [st for st in got.get("statements") or [] if isinstance(st, dict)]
    from tools.measure import periods, pilot_clock, pilot_lifetime
    r.passage_period = periods.period_of([text], "the passage")
    r.timeline, r.clock_start = pilot_clock.walk(text, narrative), narrative
    judged: dict[str, tuple] = {}
    if entity is not None:
        for iid in listed:
            # A: a statement's date as the PASSAGE writes it — never one the model
            # computed (the 33335d85 rerun: Orozco removed by "1670", 1668 + «Due anni
            # dopo», a year the passage never states)
            own = periods.period_of(
                [str(v) for st in stated if iid in (str(st.get("subject")), str(st.get("object")))
                 for v in [*(_when(st).values()), *([st.get("value")] if str(st.get("subject")) == iid else [])]
                 if v and _in_passage(v, text)], "the statement")
            it = items[iid]
            # A + B (the operator, 2026-12-02): a candidate is REMOVED only by a date the
            # text ties to this item — a statement's own (A, `own`) or the item's own year
            # (B, ITEM_WHEN); any other date — the clock, a year elsewhere in the passage,
            # the book's catalogue — ORDERS the candidates and removes none
            mine = it.get("when_given")
            strong = own or (periods.Period(mine["years"][0], mine["years"][1], "the item's year in the passage")
                             if mine else None)
            sent = _sentence(text, it["start"]) if it.get("start") is not None else [0, 0]
            period = (strong or pilot_clock.at(r.timeline, sent[0], sent[1], it.get("start") or 0, narrative)
                      or book)
            removed: list[dict] = []
            rule = pilot_lifetime.rule_of(iid, stated)
            judged[iid] = (period, rule)
            listed[iid] = periods.by_period(listed[iid], period, entity, removed,
                                            rule=rule if strong is not None else "mixed")
            r.period_removed += len(removed)
            if period is not None:
                items[iid]["period"] = {"years": period.said(), "source": period.source,
                                        "removes": strong is not None,
                                        **({"rule": rule} if rule != "alive" else {}),
                                        **({"removed": [{"qid": c["qid"], "dates": c.get("dates")} for c in removed]}
                                           if removed else {})}
        listed = {iid: c for iid, c in listed.items() if c}
    typed: dict[str, dict] = {}
    if reaches is not None:
        from tools.measure import pilot_types
        t1 = time.monotonic()
        if hasattr(constraints, "reaches_all"):
            # the walks by_type asks, all at once on the checker's threads; by_type
            # then reads each from the checker's walk cache, in its own order
            constraints.reaches_all(pilot_types.asks(listed, items))
        for iid in listed:
            listed[iid], said_t = pilot_types.by_type(listed[iid], items[iid].get("type"), reaches, entity)
            if said_t is not None:
                typed[iid] = said_t
                r.type_removed += len(said_t.get("removed") or ())
        listed = {iid: c for iid, c in listed.items() if c}
        r.type_s = time.monotonic() - t1
    # THE LOOKUP (tools/measure/pilot_lookup.py): what the removals left decides
    # alone where it can, the model still asked and its answer recorded
    lookups: dict[str, dict] = {}
    if entity is not None and reaches is not None:
        from tools.measure import pilot_lookup
        for iid, c_list in listed.items():
            period_i, rule_i = judged.get(iid, (None, "alive"))
            got_l = pilot_lookup.decide(items[iid]["surface"], c_list, period_i, rule_i, entity, reaches,
                                        typed.get(iid))
            if got_l is not None:
                lookups[iid] = got_l
    # a statement ABOUT an implied item is knowledge from outside the passage;
    # one whose object is its own subject states nothing (München, the 9ce2bb44
    # rerun: "Prospero Colonna — None — Prospero Colonna", five of them): dropped, counted
    stated_all = [st for st in got.get("statements") or [] if isinstance(st, dict)]
    r.self_statements = sum(1 for st in stated_all
                            if st.get("object") is not None and str(st.get("object")) == str(st.get("subject")))
    raw = [st for st in stated_all
           if str(st.get("subject")) in items and not items[str(st.get("subject"))].get("implied")
           and not (st.get("object") is not None and str(st.get("object")) == str(st.get("subject")))]
    for st in raw:
        if str(st.get("object")) in unnamed:
            st["_open"] = str(st["object"])
            st["object"] = st["value"] = None
    shown = {iid: {"label": items[iid]["surface"], "description": items[iid].get("description"),
                   **({"period": f"{items[iid]['period']['years']} ({items[iid]['period']['source']})"}
                      if items[iid].get("period") else {}),
                   "candidates": [{"qid": c["qid"], "label": c.get("label"), "description": c.get("description"),
                                   **({"dates": c["dates"]} if c.get("dates") else {})}
                                  for c in c_list]}
             for iid, c_list in listed.items()}
    pre = (_prepare_b(raw, items, find_props=find_props, r=r, constraints=constraints)
           if merged and find_props is not None else None)
    if pre is not None and (shown or pre.shown):
        chosen = _merged_call(text, shown, pre.shown, pre.tail, ask=ask, calls=r.calls)
    else:
        chosen = link(text, shown, ask=ask, calls=r.calls) if shown else {}
    for iid, c_list in listed.items():
        q = str(chosen.get(iid) or "")
        if q in {c["qid"] for c in c_list}:
            items[iid]["qid"] = q
    for iid, lk in lookups.items():
        lk["model"] = items[iid].get("qid")
        if lk["on"]:
            items[iid]["qid"] = lk["qid"]
        items[iid]["lookup"] = lk
    if typed:
        from tools.measure import pilot_types
        for iid, said_t in typed.items():
            items[iid]["type_fit"] = pilot_types.chosen(said_t, items[iid].get("qid"))
    r.items = list(items.values())
    b = pre
    if pre is not None:
        r.statements = _apply_b(pre, chosen, items)
    elif find_props is not None:
        b = _prepare_b(raw, items, find_props=find_props, r=r, constraints=constraints)
        r.statements = _pick_b(text, b, items, ask=ask, r=r)
    else:
        for st in raw:
            pid = str(st.get("property") or "")
            obj = str(st.get("object")) if st.get("object") is not None else None
            resolved, how = (pid, "event form") if st.get("_form") else prop_ok(pid, st.get("property_label"))
            r.statements.append({
                "subject": str(st["subject"]), "property": pid, "property_label": st.get("property_label"),
                "property_resolved": resolved, "property_known_by": how,
                "property_known": how in ("id and label", "event form"),
                **({"form": st["_form"]} if st.get("_form") else {}),
                **({"object": obj} if obj in items else {"value": st.get("value") if obj is None else obj})})
    for st, src in zip(r.statements, raw):
        w = _when(src)
        q = {QUALIFIER_OF[k]: v for k, v in w.items() if _in_passage(v, text)}
        if q:
            st["qualifiers"] = q
        gone = [f"{QUALIFIER_OF[k]}: {v[:60]!r} is not in the passage" for k, v in w.items() if not _in_passage(v, text)]
        if gone:
            st["qualifiers_dropped"] = gone           # a date the model gave and the passage does not state
        if src.get("_disputed"):
            d = src["_disputed"]
            st["disputed"] = True
            st["qualifier_items"] = {**({"P1310": d["by"]} if d["by"] in items else {}), "P5102": d["nature"]}
        if src.get("_open"):
            # KEPT OPEN: Wikidata's "unknown value" (a somevalue snak), with
            # the sentence that states it — a later pass may fill it
            st.pop("value", None)
            st.update(object=None, somevalue=True,
                      open={"referent": src["_open"], "why": "referent not named in the passage",
                            "evidence": _sentence(text, items[st["subject"]].get("start") or 0),
                            **({"value_given": src["value_given"]} if src.get("value_given") else {})})
    r.statements += _event_links(r.statements, items)
    if check is not None:
        _renounced(r.statements, items, check)
    if entity is not None:
        _values_as_text(text, r.statements, items, ask=ask, search=search, entity=entity, r=r)
    if quote:
        _quote_literals(text, r, items, ask=ask)
    if constraints is not None:
        # AN UNLINKED OBJECT (the operator, 2026-12-03, "I agree, do it", fix 2,
        # refined the same day): a title named from the passage or waiting, a
        # proper name a new entity — before its flags and its verdict, which
        # read its ends as named
        from tools.measure import pilot_objects
        r.objects = pilot_objects.resolve(text, r.statements, items, ask=ask, calls=r.calls, sentence=_sentence,
                                          parse=parse_json)
    # an implied class no statement or qualifier came to use is not kept
    wanted = {st.get("object") for st in r.statements} | {
        v for st in r.statements for v in (st.get("qualifier_items") or {}).values()}
    for iid in [i for i, it in items.items() if it.get("implied") and i.startswith("k_") and i not in wanted]:
        del items[iid]
    r.items = list(items.values())
    _flag(text, r, items, lang=lang, entity=entity, readback=readback)
    if constraints is not None:
        from tools.measure import pilot_props
        pilot_props.read_numbers(r.statements, lang, _datatype_of(constraints))
    if check is not None:
        for st in r.statements:
            if st.get("new_relationship"):
                st["constraints"] = {"verdict": "relationship", "why": ["no Wikidata property: kept as a new relationship"]}
                continue
            _check_qualifiers(st)
            st["constraints"] = verdict_of(st, items, check)
        if b is not None and constraints is not None:
            _retry_refused(text, b, r, items, ask=ask, check=check, constraints=constraints, lang=lang)
    if constraints is not None:
        _property_texts(r.statements, constraints)
    return r


def _property_texts(statements: list[dict], constraints) -> None:
    """The text of the property each statement took, kept: what the pick was
    told, and what the second reading is asked with (pilot_props 6.). Not on a
    form's statement: it was not picked, its property is the form's own, and
    its text would only judge a choice nobody made (München's check of
    d34c673c: two event-form P31 read "no" against their sentence)."""
    from tools.measure import pilot_props
    for st in statements:
        pid = st.get("property_resolved")
        if pid and not st.get("form"):
            label = getattr(constraints, "label_of", lambda p: None)(pid) or st.get("property_label")
            st["property_text"] = {"pid": pid, **({"label": label} if label else {}),
                                   **pilot_props.text_of(constraints, pid)}


def _resolve_leaks(text: str, got: dict, items: dict[str, dict], *, ask, r: ChunkResult) -> set[str]:
    """LEAKED IDS: the ids the statements use — subject, object, or inside
    the relation's own words ("succeeded e1 in command") — that the
    extraction's items never define. One retry names them from the passage;
    a name placed in the passage is an item, linked as any other. What
    stays unnamed is returned: its statements are kept OPEN."""
    defined = {str(it.get("id")) for it in got.get("items") or [] if isinstance(it, dict) and it.get("id")}
    r.ids_in_values = _defined_in_values(got, items)
    r.leaked = {"ids": 0, "named": 0, "open": 0}
    leaked: list[str] = []
    using: list[dict] = []
    for st in got.get("statements") or []:
        if not isinstance(st, dict):
            continue
        rel = str(st.get("relation") or st.get("property_label") or "")
        in_rel = _ID.findall(rel)
        # an id inside a literal ("writing of e20", the Verri chunk 27) is one
        # too, and so is a defined item's id the passage does not hold (bug 1)
        in_value = [x for x in _ID.findall(str(st.get("value") or "")) if x not in items]
        if in_rel:
            if st.get("object") is None and st.get("value") is None:
                st["object"] = in_rel[0]
            key = "relation" if st.get("relation") is not None else "property_label"
            st[key] = " ".join(_ID.sub(" ", rel).split())
        by = (st.get("disputed") or {}).get("by") if isinstance(st.get("disputed"), dict) else None
        refs = [str(x) for x in (st.get("subject"), st.get("object"), by, *in_rel) if x is not None]
        new = [x for x in refs if _ID.fullmatch(x) and x not in defined] + in_value
        r.ids_in_values += bool(in_value)
        if new:
            using.append(st)
        for x in new:
            if x not in leaked:
                leaked.append(x)
    r.leaked["ids"] = len(leaked)
    if not leaked:
        return set()
    got2 = ask([{"role": "system", "content": RESOLVE},
                {"role": "user", "content": f"Passage:\n{text}\n\nItems defined:\n"
                                            + json.dumps({i: it["surface"] for i, it in items.items()}, ensure_ascii=False)
                                            + f"\n\nIds not defined:\n{json.dumps(leaked)}\n\nStatements using them:\n"
                                            + json.dumps(using, ensure_ascii=False)}])
    r.calls.append({"step": "resolve", "s": got2.seconds, "prompt": got2.prompt_tokens,
                    "generated": got2.completion_tokens})
    answer = parse_json(got2.text)
    unnamed: set[str] = set()
    for iid in leaked:
        a = answer.get(iid)
        label = a.get("label") if isinstance(a, dict) else None
        at = place(label, text) if isinstance(label, str) and label.strip() else None
        if at is None:
            unnamed.add(iid)
            r.leaked["open"] += 1
            continue
        items[iid] = {"id": iid, "surface": text[at[0]:at[1]], "start": at[0], "end": at[1],
                      "type": a.get("type"), "description": a.get("description"), "qid": None,
                      "named_on_retry": True}
        r.leaked["named"] += 1
    # a literal holding an id: the id alone, the item it names (bug 1); else
    # the name written in its place; or, unnamed, the literal's object kept
    # OPEN (below), what was given beside it
    for st in using:
        v = st.get("value")
        if not isinstance(v, str):
            continue
        ids = [x for x in _ID.findall(v) if x in leaked]
        alone = _bare(v)
        if alone in leaked and alone in items and st.get("object") is None:
            st["object"], st["value_given"], st["value"] = alone, v, None
        elif any(x in unnamed for x in ids):
            st["object"], st["value_given"] = next(x for x in ids if x in unnamed), v
            st["value"] = None
        elif ids:
            st["value"] = _ID.sub(lambda m: items[m.group(0)]["surface"] if m.group(0) in items else m.group(0), v)
    return unnamed


def _item_when(given, text: str, r: ChunkResult) -> dict:
    """ITEM_WHEN: the item's own year, kept only where its words are the
    passage's (found there as whole words) and state a year or a century
    (`periods.years_in`): a relative phrase alone ("due anni dopo") states
    none, so it removes nothing. Counted: given, kept, not in the passage, no year."""
    from tools.measure import periods
    if not isinstance(given, str) or not _bare(given) or _bare(given).casefold() == "none":
        return {}
    r.item_when["given"] += 1
    at = place_words(_bare(given), text)
    if at is None:
        r.item_when["not_in_passage"] += 1
        return {}
    ys = periods.years_in(text[at[0]:at[1]])
    if not ys:
        r.item_when["no_year"] += 1
        return {}
    r.item_when["kept"] += 1
    return {"when_given": {"words": text[at[0]:at[1]], "years": [min(ys), max(ys)]}}


def _in_passage(v, text: str) -> bool:
    """`v`'s words are the passage's (whole words, quotes stripped, case ignored)."""
    return place_words(_bare(str(v)), text) is not None


def _bare(v: str) -> str:
    """A literal without the quotes a model wraps it in."""
    return str(v).strip().strip("'\"«»“”‘’ ").strip()


def _defined_in_values(got: dict, items: dict[str, dict]) -> int:
    """An id of one of the PASSAGE'S ITEMS written as a literal value
    (München's report on the Italian run, 2026-12-02: 'e15', 'e26' as text
    values in chunks 53 and 66, none counted): a value that is the id alone
    takes the item as its object, the literal kept as `value_given`; an id
    inside a longer literal is replaced by the item's name. An id the
    passage's items do not hold goes through the leaked-id retry
    (`_resolve_leaks`). The statements so mended are counted."""
    mended = 0
    for st in got.get("statements") or []:
        v = st.get("value") if isinstance(st, dict) else None
        if not isinstance(v, str):
            continue
        ids = [x for x in _ID.findall(v) if x in items]
        if not ids:
            continue
        if _bare(v) in items and st.get("object") is None:
            st["object"], st["value_given"], st["value"] = _bare(v), v, None
        else:
            st["value"] = _ID.sub(lambda m: items[m.group(0)]["surface"] if m.group(0) in items else m.group(0), v)
            st["value_given"] = v
        mended += 1
    return mended


#: bug 3: a literal re-asked as the passage writes it
QUOTE = (
    "Each statement's value must be the passage's own words, copied exactly as written there, in the passage's "
    "language — never a translation, a paraphrase or a summary. For each id, give the value's words exactly as "
    'the passage writes them, or "none" where the passage does not state it. Answer with one JSON object: '
    '{"l1": "<the words as written>", "l2": "none"}.')


def place_words(label: str, text: str) -> tuple[int, int] | None:
    """`label` in `text` as WHOLE words (case ignored): "Milan" is not in
    "Milano" — `place`'s substring would find it there."""
    if not label or not label.strip():
        return None
    m = re.search(r"(?<!\w)" + r"\s+".join(map(re.escape, label.split())) + r"(?!\w)", text, re.I)
    return (m.start(), m.end()) if m else None


def _quote_literals(text: str, r: ChunkResult, items: dict[str, dict], *, ask) -> None:
    """LITERALS AS THE PASSAGE WRITES THEM (the operator, 2026-12-02, bug 3:
    "'Milan'", "'subjects vexed by the imperial army…'", "'something else
    (text cuts off)'"): a literal value is the passage's own words — or an
    item, linked or new (VALUES AS TEXT). One found in the chunk's text as
    whole words (quotes stripped, case ignored) takes the text's own words; the others
    are asked again in ONE call, quoting; a value still not in the passage is
    DROPPED with its statement, counted, and kept in `dropped_literals`."""
    want: list[dict] = []
    for st in r.statements:
        v = st.get("value")
        if v is None or st.get("somevalue") or isinstance(v, (dict, list)):
            continue
        at = place_words(_bare(str(v)), text)
        if at is not None:
            if text[at[0]:at[1]] != v:
                st.setdefault("value_given", v)
                st["value"] = text[at[0]:at[1]]
            continue
        want.append(st)
    r.literals["not_in_passage"] += len(want)
    if not want:
        return
    group = {f"l{n}": st for n, st in enumerate(want, 1)}
    got = ask([{"role": "system", "content": QUOTE},
               {"role": "user", "content": f"Passage:\n{text}\n\nStatements:\n" + json.dumps(
                   {k: {"statement": said(st, items), "value": str(st["value"])} for k, st in group.items()},
                   ensure_ascii=False)}])
    r.calls.append({"step": "quote", "s": got.seconds, "prompt": got.prompt_tokens,
                    "generated": got.completion_tokens, "statements": len(group)})
    answer = parse_json(got.text)
    drop: set[int] = set()
    for k, st in group.items():
        q = answer.get(k)
        at = place_words(_bare(q), text) if isinstance(q, str) and _bare(q) and _bare(q).casefold() != "none" else None
        if at is None:
            drop.add(id(st))
            r.literals["dropped"] += 1
            r.dropped_literals.append({"statement": said(st, items), "value": st["value"],
                                       "why": "literal not in the passage"})
            continue
        st.setdefault("value_given", st["value"])
        st["value"] = text[at[0]:at[1]]
        r.literals["quoted"] += 1
    if drop:
        # the forms' statements name their source by its index: renumbered
        index = {old: new for new, old in enumerate(i for i, st in enumerate(r.statements) if id(st) not in drop)}
        r.statements = [st for st in r.statements if id(st) not in drop]
        for st in r.statements:
            if "from_statement" in st and st["from_statement"] in index:
                st["from_statement"] = index[st["from_statement"]]


#: A SENTENCE ENDS where the legal chunker's version 4 ends one (app/format/chunking_legal.py
#: `_sentences_v4`, the 24 EU languages): white space after a full stop, a
#: semicolon or a colon, before a capital, a digit or an opening quote or bracket,
#: and never after an abbreviation (`after_abbreviation_v4`), with "?" and "!"
#: added for prose. A LINE BREAK IS NO END (the operator, 2026-12-02: "Sentence
#: cut must be fixed first"): Gutenberg's text is wrapped, and «Il Bascapè, nella
#: / vita di San Carlo» was cut in two, Bascapè's sentence the fragment «Il
#: Bascapè, nella»
def _sentence_end():
    from app.format import chunking_legal as cl
    return re.compile("(?<=[.;:!?])\\s+(?=[" + cl.CAPITALS_V4 + "0-9«\"„(])")


_SENTENCE_END = None


@functools.lru_cache(maxsize=16)
def sentence_bounds(text: str) -> tuple[tuple[int, int], ...]:
    """Every sentence of `text`, as (start, end) offsets, in order."""
    global _SENTENCE_END
    from app.format import chunking_legal as cl
    if _SENTENCE_END is None:
        _SENTENCE_END = _sentence_end()
    out: list[tuple[int, int]] = []
    start = 0
    for m in _SENTENCE_END.finditer(text):
        if cl.after_abbreviation_v4(text, start, m):
            continue
        out.append((start, m.start()))
        start = m.end()
    out.append((start, len(text)))
    return tuple(out)


def _sentence(text: str, at: int) -> list[int]:
    """The offsets of the sentence of `text` around `at` (`sentence_bounds`);
    an offset in the white space between two is the next one's."""
    bounds = sentence_bounds(text)
    i = max(0, bisect.bisect_right([a for a, _ in bounds], at) - 1)
    if at >= bounds[i][1] and i + 1 < len(bounds):
        i += 1
    return [bounds[i][0], bounds[i][1]]


def _when(st: dict) -> dict[str, str]:
    """A statement's "when" as the model gave it: point, start, end."""
    w = st.get("when")
    if isinstance(w, (str, int)):
        w = {"point": w}
    if not isinstance(w, dict):
        return {}
    return {k: str(w[k]).strip() for k in QUALIFIER_OF if w.get(k) not in (None, "")}


def _check_qualifiers(st: dict) -> None:
    """A on a statement's dates: a time qualifier that reads as no date is
    DROPPED, counted beside the statement (`qualifiers_dropped`); the
    statement itself stands or falls on its own check."""
    from tools.measure import wikidata_constraints as wc
    q = st.get("qualifiers") or {}
    bad = {p: v for p, v in q.items() if not wc._DATE.search(v)}
    if bad:
        st["qualifiers"] = {p: v for p, v in q.items() if p not in bad}
        st.setdefault("qualifiers_dropped", []).extend(f"{p}: {v[:60]!r} reads as no date" for p, v in bad.items())
        if not st["qualifiers"]:
            del st["qualifiers"]


def _keep_implied_as_objects(items: dict[str, dict], statements: list, r: ChunkResult) -> None:
    """An implied item stays only as the OBJECT of a statement whose subject
    is the passage's, not implied (what a named whole is); any other is
    dropped and counted, and so are the statements that would use it
    otherwise. C: each extraction-implied item's fate counted
    (tools/measure/pilot_implied.py `fate`)."""
    from tools.measure import pilot_implied
    used = {str(st.get("object")) for st in statements
            if isinstance(st, dict) and str(st.get("object")) in items
            and str(st.get("subject")) in items and not items[str(st.get("subject"))].get("implied")}
    for iid, it in items.items():
        if it.get("implied") and not it.get("event_class"):
            r.implied_fates[pilot_implied.fate(iid, items, statements)] += 1
    for iid in [i for i, it in items.items() if it.get("implied") and i not in used]:
        del items[iid]
        r.dropped_items += 1
        r.implied_dropped += 1


def context_of(r: ChunkResult) -> list[dict]:
    """PRONOUNS: what a chunk passes to the next — its items placed in the
    passage, the last BEFORE_ITEMS by position, each with its label, type,
    description and QID (a carried item is not passed on again)."""
    placed = sorted((it for it in r.items if it.get("start") is not None and not it.get("before")),
                    key=lambda it: it["start"])
    return [{"label": it["surface"], "type": it.get("type"), "description": it.get("description"),
             "qid": it.get("qid")} for it in placed[-BEFORE_ITEMS:]]


def _class_item(items: dict[str, dict], kind: str, label: str, description: str = "a kind of event") -> str:
    """A form's class for `kind`: one implied item a chunk, searched and
    linked as any other ("siege" -> the class siege, "legend" -> legend)."""
    kid = f"k_{kind}"
    items.setdefault(kid, {"id": kid, "surface": label, "start": None, "end": None, "type": "concept",
                           "description": description, "qid": None, "implied": True, "event_class": True})
    return kid


def _form_statement(subject: str, pid: str, obj: str, form: str, source: int) -> dict:
    return {"subject": subject, "relation": None, "property": pid, "property_label": FORM_LABELS[pid],
            "property_resolved": pid, "property_known_by": "event form", "property_known": True,
            "object": obj, "form": form, "from_statement": source}


def _event_links(statements: list[dict], items: dict[str, dict]) -> list[dict]:
    """THE EVENT FORM's reverse links, written by us from the event's own
    statements: its place takes it as a significant event (P793), each
    participant or winner as a conflict (P607, a military kind) or as an
    event it took part in (P1344). Each says the statement it comes from."""
    out: list[dict] = []
    seen: set[tuple] = set()
    for n, st in enumerate(statements):
        ev, obj = items.get(st["subject"]) or {}, st.get("object")
        if not ev.get("kind") or obj not in items or st.get("form"):
            continue
        pid = st.get("property_resolved")
        rev = ("P793" if pid == "P276" else
               ("P607" if ev["kind"] in MILITARY else "P1344") if pid in ("P710", "P1346") else None)
        if rev and (obj, rev, ev["id"]) not in seen:
            seen.add((obj, rev, ev["id"]))
            out.append(_form_statement(obj, rev, ev["id"], "reverse", n))
    return out


def _renounced(statements: list[dict], items: dict[str, dict], check) -> None:
    """"renounced X", X an office -> X held (P39), ended (P582: the date the
    passage gives) by abdication (P1534). X is an office when its linked QID
    passes P39's own value-type constraint in our wikidata records; any other
    statement is left as it was."""
    from tools.measure import wikidata_constraints as wc
    for st in statements:
        phrase = str(st.get("relation") or st.get("property_label") or "")
        x = items.get(st.get("object")) or {}
        if st.get("form") or not RENOUNCED.search(phrase) or not x.get("qid"):
            continue
        v = check("P39", subject=None, obj=x["qid"], has_object=True)
        if not (v.ok is True or (v.ok is None and v.why
                                 and all(wc.kind_of_reason(w) == "subject type" for w in v.why))):
            continue
        q = dict(st.get("qualifiers") or {})
        end = q.pop("P585", None)
        if end and "P582" not in q:
            q["P582"] = end
        for k in ("new_relationship", "at"):
            st.pop(k, None)
        st.update(property="P39", property_label=FORM_LABELS["P39"], property_resolved="P39",
                  property_known_by="renounced form", property_known=True, form="renounced", relation_given=phrase,
                  **({"qualifiers": q} if q else {}),
                  **({"qualifier_items": {"P1534": "k_abdication"}} if "k_abdication" in items else {}))
        if not q:
            st.pop("qualifiers", None)


def _values_as_text(text: str, statements: list[dict], items: dict[str, dict], *, ask, search, entity,
                    r: ChunkResult) -> None:
    """VALUES AS TEXT (the operator, 2026-12-02, "4. I agree"): a literal
    given where the property takes an item ("position held -> 'viceroy of
    Naples'") is searched as an item is — by name, dense bare, dense with the
    property's label — and one call links it among its candidates, or none;
    none -> a new item placed in the passage; not in the passage -> left a
    literal (A drops it, as before)."""
    from tools.measure import wikidata_constraints as wc
    want: dict[str, list[dict]] = {}
    for st in statements:
        v = st.get("value")
        if st.get("somevalue") or not isinstance(v, str) or not v.strip() or not st.get("property_resolved"):
            continue
        if str((entity(st["property_resolved"]) or {}).get("datatype") or "") in wc.ITEM_TYPES:
            want.setdefault(v.strip(), []).append(st)
    r.values = {"literals": sum(len(v) for v in want.values()), "linked": 0, "new": 0, "not_placed": 0}
    # a literal that IS one of the passage's items takes that item
    named = {it["surface"].casefold(): iid for iid, it in items.items()
             if it.get("start") is not None and not it.get("before")}
    for v in [v for v in want if v.casefold() in named]:
        iid = named[v.casefold()]
        for st in want.pop(v):
            st["value_given"] = st.pop("value")
            st["object"] = iid
            r.values["linked" if items[iid].get("qid") else "new"] += 1
    if not want:
        return
    literals = sorted(want)

    def one(v: str) -> list[dict]:
        try:
            return search(v, want[v][0].get("property_label") or None)[:K_HYBRID]
        except Exception:   # noqa: BLE001 — no candidate: the literal stays one, said by its count
            return []
    with concurrent.futures.ThreadPoolExecutor(max_workers=SEARCH_THREADS) as pool:
        cands = dict(zip(literals, pool.map(one, literals)))
    shown = {f"v{n}": {"label": v, "description": f"the value of \"{want[v][0].get('property_label') or ''}\"",
                       "candidates": [{"qid": c["qid"], "label": c.get("label"), "description": c.get("description")}
                                      for c in cands[v]]}
             for n, v in enumerate(literals, 1) if cands[v]}
    chosen = link(text, shown, ask=ask, calls=r.calls, step="link values") if shown else {}
    for n, v in enumerate(literals, 1):
        vid = f"v{n}"
        q = str(chosen.get(vid) or "")
        qid = q if q in {c["qid"] for c in cands[v]} else None
        at = place(v, text)
        if qid is None and at is None:
            r.values["not_placed"] += len(want[v])
            continue
        items[vid] = {"id": vid, "surface": text[at[0]:at[1]] if at else v, "start": at[0] if at else None,
                      "end": at[1] if at else None, "type": None, "description": None, "qid": qid,
                      "from_value": True}
        for st in want[v]:
            st["value_given"] = st.pop("value")
            st["object"] = vid
        r.values["linked" if qid else "new"] += len(want[v])


#: an end's occurrences looked at, at most, when its nearest one is chosen
OCCURRENCES = 50


def occurrences(label: str, text: str, limit: int = OCCURRENCES) -> list[tuple[int, int]]:
    """Every occurrence of `label` in `text`, as `place` finds the first
    (exact, else ignoring case where casefolding keeps the offsets)."""
    if not label or not label.strip():
        return []
    flags = re.I if len(text.casefold()) == len(text) else 0
    return [(m.start(), m.end()) for m in re.finditer(re.escape(label), text, flags)][:limit]


def evidence_ends(text: str, st: dict, items: dict[str, dict]) -> list[tuple[int, int]]:
    """A statement's ends as the passage states it: of the occurrences of
    its subject, its object and its literal value, the ones NEAREST each
    other (the shortest stretch holding one of each). München's report on
    the Italian run (2026-12-02): an end's FIRST occurrence cited "Milano |
    provided funds to | Francesco II" by the sentence on Colonna's death."""
    ends = [occurrences(items[x].get("surface") or "", text)
            or [(items[x]["start"], items[x].get("end") or items[x]["start"])]
            for x in (st.get("subject"), st.get("object")) if x in items and items[x].get("start") is not None]
    v = st.get("value") if isinstance(st.get("value"), str) else st.get("value_given")
    if isinstance(v, str):
        ends.append(occurrences(v.strip(), text))
    ends = [e for e in ends if e]
    if not ends:
        return []
    best: tuple[int, tuple] | None = None
    for combo in itertools.product(*ends):
        width = max(b for _, b in combo) - min(a for a, _ in combo)
        if best is None or width < best[0]:
            best = (width, combo)
    return sorted(best[1])


def evidence(text: str, st: dict, items: dict[str, dict]) -> list[int] | None:
    """A statement's EVIDENCE: the shortest stretch of whole sentences of the
    chunk holding its subject and its object (or its literal value), each at
    its occurrence nearest the others (`evidence_ends`); None where neither
    is placed (a carried item and an open value)."""
    ats = evidence_ends(text, st, items)
    if not ats:
        return None
    spans = [_sentence(text, a) for a, _ in ats]
    return [min(sp[0] for sp in spans), max(sp[1] for sp in spans)]


def hedges(sentence: str, lang: str | None) -> list[str]:
    """5a: the hedging words of `lang` in a sentence, "class: word" each."""
    out = []
    for cls, words in HEDGES.get(lang or "", {}).items():
        for w in words:
            if re.search(r"(?<!\w)" + r"\s+".join(map(re.escape, w.split())) + r"(?!\w)", sentence, re.I):
                out.append(f"{cls}: {w}")
    pattern = CONDITIONAL.get(lang or "")
    out += [f"conditional: {m.group(0)}" for m in (pattern.finditer(sentence) if pattern else ())]
    return out


def disagreement(st: dict, items: dict[str, dict], entity) -> str | None:
    """5b: our wikidata collection's record of the LINKED subject holds the
    statement's property, Wikidata says the property takes one value, and
    that value is another (an item, or a date whose years do not meet). A
    flag, never a correction: the book's claim is kept as the book's."""
    from tools.measure import periods, wikidata_constraints as wc
    pid, subj = st.get("property_resolved"), items.get(st.get("subject")) or {}
    if not pid or not subj.get("qid") or st.get("somevalue"):
        return None
    prop, rec = entity(pid), entity(subj["qid"])
    if not prop or not rec:
        return None
    kinds = {wc._item(c.get("mainsnak")) for c in wc._best((prop.get("claims") or {}).get(wc.CONSTRAINT))}
    if not kinds & SINGLE_VALUE:
        return None
    held = wc._best((rec.get("claims") or {}).get(pid))
    if not held:
        return None
    if st.get("object") is not None:
        theirs = [q for c in held if (q := wc._item(c.get("mainsnak")))]
        ours = (items.get(st["object"]) or {}).get("qid")
        if not theirs or ours in theirs:
            return None
        return f"{pid}: our record of {subj['qid']} says {', '.join(theirs[:3])}, the book {ours or 'an item Wikidata lacks'}"
    ours_y = set(periods.years_in(str(st.get("value") or "")))
    theirs_y = {y for c in held if (y := periods._year(((c.get("mainsnak") or {}).get("datavalue") or {}).get("value")))
                is not None}
    if not ours_y or not theirs_y or ours_y & theirs_y:
        return None
    return f"{pid}: our record of {subj['qid']} says {', '.join(map(str, sorted(theirs_y)[:3]))}, the book {st.get('value')}"


def said(st: dict, items: dict[str, dict]) -> str:
    """5c: a statement read back as a sentence: subject, property, object."""
    name = lambda i: (items.get(i) or {}).get("surface") or i  # noqa: E731
    obj = ("someone or something" if st.get("somevalue") else
           name(st["object"]) if st.get("object") is not None else str(st.get("value") or ""))
    return f"{name(st['subject'])} {st.get('property_label') or st.get('relation') or ''} {obj}.".replace("  ", " ")


def reading_ends(st: dict, items: dict[str, dict]) -> dict:
    """The second reading's statement with its property's text (the operator,
    2026-12-03: "the same text goes into the second reading's question"):
    its ends named SUBJECT and VALUE, as the property reads; {} for a
    statement that kept no text (a run before it, or no property)."""
    text = st.get("property_text")
    if not text:
        return {}
    def name(i: str) -> str:
        return (items.get(i) or {}).get("surface") or i
    value = ("someone or something" if st.get("somevalue") else
             name(st["object"]) if st.get("object") is not None else str(st.get("value") or ""))
    return {"SUBJECT": name(st["subject"]), "VALUE": value, "property": text}


def _cos(a, b) -> float:
    import numpy as np
    a, b = np.asarray(a, dtype=np.float32), np.asarray(b, dtype=np.float32)
    n = float(np.linalg.norm(a) * np.linalg.norm(b))
    return float(a @ b) / n if n else 0.0


def descriptive(st: dict, items: dict[str, dict]) -> bool:
    """A generic phrase (GENERIC), both ends unlinked, no date."""
    phrase = " ".join(str(st.get("relation") or st.get("property_label") or "").casefold().split())
    ends = [items.get(st.get("subject")) or {}] + ([items.get(st["object"]) or {}] if st.get("object") else [])
    return (phrase in GENERIC and not st.get("qualifiers") and not st.get("when")
            and not any(e.get("qid") for e in ends))


def _flag(text: str, r: ChunkResult, items: dict[str, dict], *, lang, entity, readback) -> None:
    """POTENTIAL-ERROR FLAGS on every statement (the operator, 2026-12-02,
    "5. I agree"), each with its evidence: 5a the hedging words whose scope
    covers it (ConText, tools/measure/pilot_context.py), 5b a
    disagreement with our wikidata records, 5c the read-back cosine (flagged
    later, against the run's own distribution: `second_reading`)."""
    from tools.measure import pilot_context
    pairs: list[tuple[dict, str, str]] = []
    for st in r.statements:
        ev = evidence(text, st, items)
        flags: dict = {}
        if ev is not None:
            st["evidence"], st["evidence_text"] = ev, text[ev[0]:ev[1]]
            st["evidence_ends"] = [list(e) for e in evidence_ends(text, st, items)]
            sentence = st["evidence_text"]
            # A (2026-12-02): a hedging word flags only where its scope covers the statement
            h = pilot_context.hedged(sentence, pilot_context.spans_of(st, items, ev, sentence), lang)
            if h:
                flags["hedge"] = h
            elif old := hedges(sentence, lang):
                flags[pilot_context.OUT_OF_SCOPE] = old     # the old flag, measured beside it
            pairs.append((st, said(st, items), st["evidence_text"]))
        d = disagreement(st, items, entity) if entity is not None else None
        if d:
            flags["wikidata"] = d
        from tools.measure import periods, pilot_clock, pilot_lifetime
        years = [y for v in (st.get("qualifiers") or {}).values() for y in periods.years_in(str(v))]
        own_when = periods.Period(min(years), max(years), "the statement") if years else None
        when = (own_when or (pilot_clock.at(r.timeline, ev[0], ev[1], (st.get("evidence_ends") or [[ev[0]]])[0][0],
                                            r.clock_start) if ev is not None else r.clock_start))
        if when is not None:
            st["judged_by"] = {"years": when.said(), "source": when.source}
        # THE LIFETIME FLAG ON THE STATEMENT'S OWN DATE ONLY, as A + B removes (the
        # 33335d85 rerun: on the clock's date, 83 flags, 64 of them the sentence's own
        # facts); the clock's date stays said (`judged_by`) and flags nothing
        life = pilot_lifetime.flag(st, items, entity, None) if entity is not None and own_when else []
        if life:
            flags["lifetime"] = life
        st["flags"] = flags
        if descriptive(st, items):
            st["descriptive"] = True
    if readback is None or not pairs:
        return
    texts = sorted({t for _, a, b in pairs for t in (a, b)})
    try:
        vec = dict(zip(texts, readback(texts)))
    except Exception as e:   # noqa: BLE001 — no read-back for this chunk, said
        r.error = r.error or f"readback: {type(e).__name__}: {e}"[:300]
        return
    for st, a, b in pairs:
        st["flags"]["readback"] = round(_cos(vec[a], vec[b]), 4)


@dataclass
class _B:
    """B's statements before the pick: each one's candidates and what the
    pick is shown (`shown`, `tail`: the core properties)."""
    out: list[dict]
    shown: dict
    tail: str
    core_ids: set
    labels: dict
    #: PROPERTY MATCHING (2026-12-03): statement number -> its candidates
    #: before the type filter (`found`, judged again by the retry), what it is
    #: offered of its own after it (`offers`: reversed and inverse ones marked),
    #: and the core properties it cannot take (`excluded`)
    core: list = field(default_factory=list)
    found: dict = field(default_factory=dict)
    offers: dict = field(default_factory=dict)
    excluded: dict = field(default_factory=dict)


def _offered(b: _B, n: int, st: dict, items: dict[str, dict], constraints, drop: frozenset = frozenset()
             ) -> tuple[dict, dict | None]:
    """One statement's offer (tools/measure/pilot_props.py `offers`), without
    the properties in `drop` (a refused one): `b.offers[n]` and
    `b.excluded[n]` set, and (what was filtered, the statement as the pick
    reads it — None where it may take nothing)."""
    from tools.measure import pilot_props
    own, excluded, filtered = pilot_props.offers(
        st, [c for c in b.found.get(n) or [] if c["pid"] not in drop],
        [c for c in b.core if c["pid"] not in drop], items, constraints,
        k=PROP_K, order=lambda cs: by_datatype(cs, st))
    excluded |= set(drop) & b.core_ids
    b.offers[n], b.excluded[n] = own, excluded
    for o in own:
        b.labels.setdefault(o["pid"], o.get("label"))
    if not (own or (b.core_ids - excluded and st["relation"])):
        return filtered, None
    names = {i: items[i]["surface"] for i in items}
    return filtered, {"subject": names.get(st["subject"]), "relation": st["relation"],
                      ("object" if "object" in st else "value"): (
                          "an unknown value (not named in the passage)" if st.get("somevalue")
                          else names.get(st.get("object"), st.get("value"))),
                      "candidates": [pilot_props.offer_shown(c, constraints) for c in own],
                      **({"not": sorted(excluded)} if excluded else {})}


def _prepare_b(raw: list[dict], items: dict[str, dict], *, find_props, r: ChunkResult, constraints=None) -> _B:
    """B, up to the pick: each relation phrase searched among the properties
    (at once, as the items are), and what the pick is shown — each
    statement's candidates and the core set against the property's type
    constraints where its ends are linked (`constraints`, `_offered`)."""
    out: list[dict] = []
    for st in raw:
        obj = str(st.get("object")) if st.get("object") is not None else None
        form = ({"property": st["property"], "property_label": st.get("property_label"),
                 "property_resolved": st["property"], "property_known_by": "event form", "property_known": True,
                 "form": st["_form"]} if st.get("_form") else
                {"property": None, "property_label": None, "property_resolved": None,
                 "property_known_by": "none", "property_known": False})
        out.append({"subject": str(st["subject"]), "relation": str(st.get("relation") or "").strip(),
                    **form, "candidates": [],
                    **({"object": None, "somevalue": True} if st.get("_open") else
                       {"object": obj} if obj in items else {"value": st.get("value") if obj is None else obj})})
    t0 = time.monotonic()
    phrases = sorted({st["relation"] for st in out if st["relation"] and not st.get("form")})
    with concurrent.futures.ThreadPoolExecutor(max_workers=SEARCH_THREADS) as pool:
        found = dict(zip(phrases, pool.map(lambda q: find_props(q)[:PROP_DEPTH], phrases)))
    r.calls.append({"step": "properties", "s": time.monotonic() - t0, "phrases": len(phrases)})
    core = list(getattr(find_props, "core", lambda: [])())
    core_ids = {c["pid"] for c in core}
    # each core property with its text where the checker gives one (pilot_props 6.)
    from tools.measure import pilot_props
    tail = ("Core properties, which any statement may take:\n" + json.dumps(
        [{"pid": c["pid"], "label": c.get("label"), **pilot_props.text_of(constraints, c["pid"]),
          **({"takes": c["datatype"]} if c.get("datatype") else {})}
         for c in core], ensure_ascii=False)) if core else ""
    labels = {c["pid"]: c.get("label") for cs in [*found.values(), core] for c in cs}
    b = _B(out, {}, tail, core_ids, labels, core=core)
    for n, st in enumerate(out, 1):
        if st.get("form"):
            continue                        # written by the form, never picked
        # the ranked list as searched, its rank on each candidate: the filter
        # walks it until PROP_K fit and arranges them by datatype (`_offered`)
        b.found[n] = [{**c, "rank": i} for i, c in enumerate(found.get(st["relation"]) or [], 1)]
        filtered, entry = _offered(b, n, st, items, constraints)
        st["candidates"] = [c["pid"] for c in b.offers[n]]
        if filtered:
            st["filtered"] = filtered
        if entry is not None:
            b.shown[f"s{n}"] = entry
    return b


def _apply_b(b: _B, chosen: dict, items: dict[str, dict]) -> list[dict]:
    """B after the pick: a property from the statement's list or the core is
    taken, any other answer is none; what no property states is kept as a
    new relationship."""
    for n, st in enumerate(b.out, 1):
        if not st.get("form"):
            _take(b, n, st, str(chosen.get(f"s{n}") or ""))
    # KEEP EVENTS AS RELATIONSHIPS (the operator, 2026-12-02): a statement no
    # Wikidata property states, after the core, is kept — subject, the
    # model's own phrase, object or value, its dates, where it stands — as a
    # new relationship, never dropped; a phrase that recurs across books can
    # be grouped later
    for st in b.out:
        if st["property"] is None and st["relation"]:
            _relationship(st, items)
    return list(b.out)          # the chunk's list grows (event links); b.out stays the pick's


def _relationship(st: dict, items: dict[str, dict]) -> None:
    st["new_relationship"] = True
    st["at"] = {k: [items[i]["start"], items[i]["end"]] for k, i in
                (("subject", st["subject"]), ("object", st.get("object"))) if i in items
                and items[i].get("start") is not None}


def _take(b: _B, n: int, st: dict, pid: str) -> bool:
    """The pick's answer for statement `n`, taken where it is one of its own
    offers or a core property it may take; a reversed offer swaps its subject
    and object, an inverse one is the inverse property (`reversed`)."""
    own = {o["pid"]: o for o in b.offers.get(n) or []}
    if pid not in own and pid not in b.core_ids - b.excluded.get(n, set()):
        return False
    o = own.get(pid) or {}
    base = o.get("inverse_of") or pid
    if o.get("reversed"):
        st["subject"], st["object"] = st["object"], st["subject"]
        st["reversed"] = {"property": pid, "how": "swapped"}
    elif o.get("inverse_of"):
        st["reversed"] = {"property": o["inverse_of"], "how": "inverse", "inverse": pid}
    st.update(property=pid, property_label=b.labels.get(pid), property_resolved=pid,
              property_known_by="from the core" if base in b.core_ids or pid not in own else "from the list",
              property_known=True)
    if int(o.get("rank") or 0) > PROP_K:
        st["picked_deeper"] = {"property": f"{pid} {b.labels.get(pid) or ''}".strip(), "rank": int(o["rank"])}
    else:
        st.pop("picked_deeper", None)
    return True


def _untake(st: dict) -> None:
    """A statement's pick undone: no property, its ends as the passage wrote them."""
    if (st.get("reversed") or {}).get("how") == "swapped":
        st["subject"], st["object"] = st["object"], st["subject"]
    st.pop("reversed", None)
    st.pop("picked_deeper", None)
    st.update(property=None, property_label=None, property_resolved=None, property_known_by="none",
              property_known=False)


def _retry_refused(text: str, b: _B, r: ChunkResult, items: dict[str, dict], *, ask, check, constraints,
                   lang: str | None) -> None:
    """4. ONE RETRY ON A REFUSED PROPERTY (the operator, 2026-12-03: "One
    retry and flag it, both if 2nd try is accepted or not, for next
    improvement"): each statement whose property the constraints refused goes
    back to the pick once, in one pass for the chunk, that property removed
    from its candidates and from the core for it ("none" always allowed),
    its offer judged again on the ends as linked now. Accepted, it stands;
    refused again or none, it is kept as a new relationship. Each is flagged
    `retried`. Where the refused property was its only own candidate (the
    core not counted: "The refused property might also be the only option we
    had, flag it as well"), no retry is asked: flagged `refused_only_option`."""
    from tools.measure import pilot_props
    alive = {id(st) for st in r.statements}
    todo: list[tuple[int, dict, str, list[str]]] = []
    shown: dict = {}
    for n, st in enumerate(b.out, 1):
        v = st.get("constraints") or {}
        if id(st) not in alive or st.get("form") or v.get("verdict") != "dropped" or not st.get("property_resolved"):
            continue
        first, why = st["property_resolved"], list(v.get("why") or [])
        base = (st.get("reversed") or {}).get("property") or first
        named = f"{first} {b.labels.get(first) or ''}".strip()
        _untake(st)
        if [o["pid"] for o in b.offers.get(n) or []] == [first]:
            st["refused_only_option"] = {"phrase": st["relation"], "property": named, "why": why}
            _as_relationship(st, items)
            continue
        again, entry = _offered(b, n, st, items, constraints, drop=frozenset({first, base}))
        if again.get("deeper"):              # the retry's offer reaches deeper too: counted
            f = st.setdefault("filtered", {})
            f["deeper"] = sorted(set(f.get("deeper") or ()) | set(again["deeper"]))
        todo.append((n, st, named, why))
        if entry is not None:
            shown[f"s{n}"] = entry
    if not todo:
        return
    chosen = (link(text, shown, ask=ask, calls=r.calls, prompt=PICK, step="retry", heading="Statements",
                   tail=b.tail) if shown else {})
    for n, st, named, why in todo:
        pid = str(chosen.get(f"s{n}") or "") if f"s{n}" in shown else ""
        took = _take(b, n, st, pid)
        if took:
            pilot_props.read_numbers([st], lang, _datatype_of(constraints))
            st["constraints"] = verdict_of(st, items, check)
        second = st["constraints"] if took else {"verdict": "relationship"}
        st["retried"] = {"first": named, "first_why": why, "second": pid if took else "none",
                         "second_verdict": second["verdict"],
                         **({"second_why": second.get("why")} if took and second.get("why") else {})}
        if not took or second["verdict"] == "dropped":
            _untake(st)
            _as_relationship(st, items)


def _as_relationship(st: dict, items: dict[str, dict]) -> None:
    """A refused statement kept as a new relationship: no quantity stands for
    its literal (a quote kept stays flagged, `quantity_quote`)."""
    for k in ("quantity", "number_words"):
        st.pop(k, None)
    _relationship(st, items)
    st["constraints"] = {"verdict": "relationship", "why": ["no Wikidata property: kept as a new relationship"]}


def _datatype_of(constraints) -> Callable[[str], str | None]:
    return getattr(constraints, "datatype_of", None) or (lambda pid: None)


def _statements_b(text: str, raw: list[dict], items: dict[str, dict], *, ask, find_props, r: ChunkResult,
                  constraints=None) -> list[dict]:
    """B: each relation phrase searched among the properties (at once, as the
    items are), then one call per LINK_ITEMS statements picks a property
    from each one's list, or none; an answer outside the list is none."""
    return _pick_b(text, _prepare_b(raw, items, find_props=find_props, r=r, constraints=constraints), items,
                   ask=ask, r=r)


def _pick_b(text: str, b: _B, items: dict[str, dict], *, ask, r: ChunkResult) -> list[dict]:
    chosen = (link(text, b.shown, ask=ask, calls=r.calls, prompt=PICK, step="pick", heading="Statements",
                   tail=b.tail) if b.shown else {})
    return _apply_b(b, chosen, items)


def _merged_call(text: str, shown_items: dict, shown_sts: dict, tail: str, *, ask, calls: list[dict]) -> dict:
    """LINK AND PICK IN ONE CALL: the items and the statements of a chunk
    asked together (MERGED), in as few calls as MERGED_CHARS allows — one
    where they fit; a group the server refuses with 400 is halved and asked
    again, as `link` does. Each call is counted as step "link+pick"."""
    entries = [("item", k, v) for k, v in shown_items.items()] + [("st", k, v) for k, v in shown_sts.items()]
    groups, size = [[]], 0
    for e in entries:
        n = len(json.dumps(e[2], ensure_ascii=False))
        if groups[-1] and size + n > MERGED_CHARS:
            groups.append([])
            size = 0
        groups[-1].append(e)
        size += n
    chosen: dict = {}
    todo = [g for g in groups if g]
    while todo:
        group = todo.pop(0)
        its = {k: v for kind, k, v in group if kind == "item"}
        sts = {k: v for kind, k, v in group if kind == "st"}
        content = (f"Passage:\n{text}"
                   + (f"\n\nItems:\n{json.dumps(its, ensure_ascii=False)}" if its else "")
                   + (f"\n\nStatements:\n{json.dumps(sts, ensure_ascii=False)}" if sts else ""))
        try:
            got = ask(tail_messages(MERGED, content, tail if sts else ""))
        except ChatRefused as e:
            if e.status != 400 or len(group) == 1:
                raise
            half = len(group) // 2
            todo[:0] = [group[:half], group[half:]]
            calls.append({"step": "link+pick", "refused": len(group), "why": e.body[:300]})
            continue
        calls.append({"step": "link+pick", "s": got.seconds, "prompt": got.prompt_tokens,
                      "generated": got.completion_tokens, "items": len(its), "statements": len(sts)})
        chosen.update(parse_json(got.text))
    return chosen


def by_datatype(cands: list[dict], st: dict) -> list[dict]:
    """A statement's candidates in the order its object fits them (München,
    2026-12-01: "died on" with a date should bring P570 up, "died in" with
    a place P20): an item for an item property; a date for `time`, then a
    number for `quantity`, then any literal for the string-like ones. A
    stable reorder: nothing is removed, and a candidate whose datatype is
    not known keeps its place among the ones that do not fit."""
    from tools.measure import wikidata_constraints as wc

    def fit(c: dict) -> int:
        dt = str(c.get("datatype") or "")
        if not dt:
            return 0
        if "object" in st:
            return 2 if dt in wc.ITEM_TYPES else 0
        if dt in wc.ITEM_TYPES:
            return 0
        text = str(st.get("value") or "")
        if dt == "time":
            return 3 if wc._DATE.search(text) else 0
        if dt == "quantity":
            return 2 if wc._NUMBER.search(text) else 0
        return 1
    return sorted(cands, key=lambda c: -fit(c))


def verdict_of(st: dict, items: dict[str, dict], check) -> dict:
    """A: the statement's verdict against its property's constraints, with
    its subject's and object's linked QIDs."""
    obj = st.get("object")
    v = check(st.get("property_resolved"), subject=(items.get(st["subject"]) or {}).get("qid"),
              obj=(items.get(obj) or {}).get("qid") if obj is not None else None,
              has_object=obj is not None or bool(st.get("somevalue")),
              value=st.get("quantity", st.get("value")))      # number words read (pilot_props.read_numbers)
    return {"verdict": v.word, "why": v.why, "via": v.via}


#: where the core properties' tail goes. False: after the passage, as every
#: run read it until 1faf1b61. True (--tail-in-system): in the system message,
#: the same for every call of a run, so the chat server's prompt cache
#: (llama.cpp keeps the longest prefix a call shares with the one before)
#: reads it once per run (München, 2026-12-03: a pick call's prompt 5,620 ->
#: 11,100 tokens once each core property came with its text). WHY NOT THE
#: DEFAULT (München's partial of 1faf1b61, 2026-12-04, 12 chunks against
#: d34c673c: constraint ok 94 -> 71, relationships 288 -> 330): moving it is a
#: change of prompt, not only of speed, and it shipped with the reads change,
#: so neither is known to have moved the picks. It is measured on its own
#: before it is the default (performance is second to consistency).
TAIL_IN_SYSTEM = False


def tail_messages(prompt: str, content: str, tail: str) -> list[dict]:
    """A call's two messages with the core properties' tail where
    TAIL_IN_SYSTEM puts it."""
    if tail and TAIL_IN_SYSTEM:
        return [{"role": "system", "content": f"{prompt}\n\n{tail}"}, {"role": "user", "content": content}]
    return [{"role": "system", "content": prompt},
            {"role": "user", "content": content + (f"\n\n{tail}" if tail else "")}]


def link(text: str, shown: dict[str, dict], *, ask: Callable[[list[dict]], "Call"],
         calls: list[dict], prompt: str = LINK, step: str = "link", heading: str = "Items",
         tail: str = "") -> dict:
    """The link step, LINK_ITEMS items a call; a group the server refuses
    with 400 (a prompt over the model's context) is halved and asked again.
    A single item still refused is not a matter of size: it raises, the run
    stops, and the server's body says why."""
    chosen: dict = {}
    ids = list(shown)
    todo = [ids[i:i + LINK_ITEMS] for i in range(0, len(ids), LINK_ITEMS)]
    while todo:
        group = todo.pop(0)
        part = {iid: shown[iid] for iid in group}
        try:
            got = ask(tail_messages(
                prompt, f"Passage:\n{text}\n\n{heading}:\n{json.dumps(part, ensure_ascii=False)}", tail))
        except ChatRefused as e:
            if e.status != 400 or len(group) == 1:
                raise
            half = len(group) // 2
            todo[:0] = [group[:half], group[half:]]
            calls.append({"step": step, "refused": len(group), "why": e.body[:300]})
            continue
        calls.append({"step": step, "s": got.seconds, "prompt": got.prompt_tokens,
                      "generated": got.completion_tokens, "items": len(group)})
        chosen.update(parse_json(got.text))
    return chosen


# ---- the node -----------------------------------------------------------------

#: every prompt the model answers, by name: together they are the AUTHOR's
#: `prompt` (app/hold/reliability.py `prompts_digest`; architecture, 2026-12-12:
#: a change in ANY of them is a new author, with no index until its campaign)
PROMPT_NAMES = ("EXTRACT", "COMPOUND", "WHEN", "RESOLVE", "LISTS", "PRONOUNS", "EVENTS", "DISPUTED", "ITEM_WHEN",
                "LINK", "EXTRACT_B", "PICK", "PICK_MARKS", "READS", "MERGED", "SECOND", "QUOTE")
#: the decoding `_chat` asks for
DECODING = {"temperature": 0, "seed": 0}
#: THE PILOT'S VERSION: the code around the model (its corrections, checks and
#: drops), bumped by hand whenever that code changes what a run keeps
#: (invariant 3's discipline). It is the claim method's `version`: a verifier
#: re-runs it, and it is NOT in the author (a code change keeps the index;
#: architecture, 2026-12-12, replacing its earlier "whole method block")
PILOT_VERSION = 1


def prompt_hashes() -> dict[str, str]:
    """{name: hex sha256 of its text}, every prompt the model answers: what a
    verifier recomputes the author's `prompt` from (the texts are here)."""
    return {n: hashlib.sha256(globals()[n].encode("utf-8")).hexdigest() for n in PROMPT_NAMES}


def claim_method(label: str, weights: str) -> dict:
    """The claims' METHOD (09 §9.5, a model method; app/hold/annotations.py
    `MODEL_METHOD_KEYS`): the model by its weights' digest and its label, every
    prompt as one digest, the pilot's version, temperature 0. Its author
    (`reliability.claim_author`: kind, id, model, prompt) keys the
    reliability index (tools/measure/gdata_index.py)."""
    from app.hold import reliability
    return {"kind": "model", "id": label, "version": PILOT_VERSION, "model": weights,
            "prompt": reliability.prompts_digest(prompt_hashes()), "temperature": "0"}


def author_of_model(model: str) -> tuple[dict | None, str | None]:
    """(the claim method, None), or (None, why) where the model's weights
    cannot be named: its LOAD IN FORCE as VeGa states it (app/hold/step_create.py
    `load_in_force`, the step-sisters' own route: the served name never names
    the weights) and its label, the weights file its model file loads. A run
    whose author is not named has counts and NO index."""
    from app.store import config
    from app.hold import step_create
    try:
        run = step_create.load_in_force(config.CHAT_URL, model, config.VEGA_URL)
        label = step_create.describer_label(config.CHAT_URL, model)
    except Exception as e:                       # noqa: BLE001 — said in the book, the run goes on
        return None, f"{type(e).__name__}: {e}"
    return claim_method(label, run.weights), None


def _chat(model: str) -> Callable[[list[dict]], Call]:
    from app.store import config
    from app.engines import httpc, model_use
    url = f"{config.CHAT_URL.rstrip('/')}/v1/chat/completions"

    def ask(messages: list[dict]) -> Call:
        t0 = time.monotonic()
        r = httpc.post(url, json={"model": model, "messages": messages, **DECODING,
                                  "max_tokens": MAX_TOKENS, "stream": False}, timeout=1800)
        if r.status_code >= 400:
            # the server's own words, kept (München, 2026-12-01: two 400s and no body in the log)
            raise ChatRefused(r.status_code, (r.text or "")[:2000])
        got = r.json()
        # A REAL USE (app/engines/model_use.py): the card's eviction reads it, and in
        # embed mode a model unused for 30 min goes first (2026-12-02) — the
        # pilot's 35B, used all night, read 34.5 h idle (München)
        model_use.touch(config.CHAT_URL, model)
        usage = got.get("usage") or {}
        return Call(text=got["choices"][0]["message"].get("content") or "", seconds=time.monotonic() - t0,
                    prompt_tokens=int(usage.get("prompt_tokens") or 0),
                    completion_tokens=int(usage.get("completion_tokens") or 0))
    return ask


def _load(model: str) -> float:
    """The model loaded through Louise's own room (model_load.ensure_loaded,
    #1094), timed; 0 where it was loaded already."""
    from app.store import config
    from app.engines import httpc, model_load
    url = f"{config.CHAT_URL.rstrip('/')}/v1/chat/completions"

    def warm(bound_s: float):
        return httpc.post(url, json={"model": model, "max_tokens": 1, "temperature": 0, "stream": False,
                                     "messages": [{"role": "user", "content": "OK"}]}, timeout=bound_s)
    t0 = time.monotonic()
    model_load.ensure_loaded(model_load.server_of(config.CHAT_URL), model, warm, caller="gutenberg-data pilot")
    return time.monotonic() - t0


def qid_of(hit: dict) -> str | None:
    """The item a wikidata hit is, from its record's own uid: `wikidata:<n>`,
    the native id the plugin writes (app/plugins/wikidata/ids.py: `Q42` is
    "42", a property is offset), never a "Q" read off the text — the 09:00Z
    run of 2026-12-01 found none that way and linked nothing. A property's
    record is not an item: None."""
    from app.ask import retrieval
    from app.plugins.wikidata import ids
    try:
        uid = retrieval.record_of(hit)
    except (KeyError, TypeError):
        uid = str(hit.get("uid") or "")
    native = uid.split(":", 1)[1] if ":" in uid else uid
    try:
        eid = ids.entity_id_of(native)
    except Exception:   # noqa: BLE001 — not a wikidata record's id
        return None
    return eid if eid.startswith("Q") else None


#: the item every wikidata holds and every encoder places: the run's first search
PROBE = "Charles Darwin — English naturalist"


def probe(search: Callable[[str], list[dict]]) -> None:
    """ONE candidate search before any book (München, 2026-12-01 10:00Z: the
    c20b run linked nothing for an hour, every search answering nothing at
    once). A search that cannot run, or finds no item for PROBE, stops the run
    before the card is loaded."""
    try:
        found = search(PROBE)
    except Exception as e:   # noqa: BLE001 — said, and the run does not start
        raise SystemExit(f"the candidate search cannot run: {type(e).__name__}: {e}") from e
    if not found:
        raise SystemExit(f"the candidate search found no wikidata item for {PROBE!r}: nothing would link")


#: candidates an item is offered (hybrid: by name, then the two dense lists)
K_HYBRID = 12
#: of them, by name at most this many before the dense lists have their turn
K_BY_NAME = 6


def _candidate(h: dict, via: str) -> dict | None:
    qid = qid_of(h)
    if qid is None:
        return None
    text = str(h.get("text") or h.get("snippet") or "")
    return {"qid": qid, "label": h.get("title") or text.split("\n", 1)[0][:120], "description": text[:200],
            "via": via,
            # the by-name leg's words matched (fts.search_names' score: the
            # name's length in words, then popularity) — the lookup's "whole name"
            **({"name_words": int(h.get("score") or 0)} if via == "name" else {})}


def merge_candidates(by_name: list[dict], bare: list[dict], described: list[dict],
                     cap: int = K_HYBRID, by_name_first: int = K_BY_NAME) -> list[dict]:
    """HYBRID CANDIDATE GENERATION (the operator, 2026-12-01: "I agree, the
    whole point is to find new entities and relationships"; the standard of
    entity linking, an alias table beside dense retrieval — BLINK, ReFinED):
    the records named by the surface first, at most `by_name_first`; then
    the dense lists on the bare surface and on surface + description, in
    turn; the rest named; one entry a QID, `cap` in all."""
    picked: list[dict] = []
    seen: set[str] = set()

    def take(c: dict | None) -> None:
        if c is not None and c["qid"] not in seen and len(picked) < cap:
            seen.add(c["qid"])
            picked.append(c)
    for c in by_name[:by_name_first]:
        take(c)
    for pair in zip_longest(bare, described):
        for c in pair:
            take(c)
    for c in by_name[by_name_first:]:
        take(c)
    return picked


def _search() -> Callable[..., list[dict]]:
    """The wikidata collection's candidates for an item (`merge_candidates`):
    its BY NAME leg (fts.search_names: a record one of whose names or
    aliases, in any language, IS a word sequence of the surface) and its
    VECTOR LEG (RAGE's candidate search, `retrieval.vector_candidates`) on
    the bare surface and on surface + description. München's diagnosis of
    the Italian book (2026-12-01): "Francia — Guarantor of Prammatica
    Sanzione" found pragmatic sanctions and no Q142, "Bergamo — City" the
    province and no Q628 — the description's role, not the name, was
    searched. Never Ask's whole search (the 06:09Z run on one core). One
    manifest connection per thread: SQLite's are thread-affine."""
    from app.engines import collections as collections_mod
    from app.store import db, fts
    from app.ask import retrieval
    coll = collections_mod.by_name("wikidata")
    if coll is None:
        raise SystemExit("no collection named wikidata on this node: nothing to link to")
    local = threading.local()
    named = fts.names_capable(coll)

    def search(surface: str, description: str | None = None) -> list[dict]:
        con = getattr(local, "con", None)
        if con is None:
            con = local.con = db.connect(coll)
        by_name = [_candidate(h, "name") for h in fts.search_names(coll, surface, K_HYBRID)] if named else []
        bare = [_candidate(h, "dense") for h in retrieval.vector_candidates(con, coll, surface, K * 2)]
        described = ([_candidate(h, "dense+description")
                      for h in retrieval.vector_candidates(con, coll, f"{surface} — {description}", K * 2)]
                     if description else [])
        return merge_candidates([c for c in by_name if c], [c for c in bare if c], [c for c in described if c])
    return search


def properties(con) -> tuple[dict[str, str], dict[str, str]]:
    """Wikidata's properties as wikidata-refs holds them: {pid: label} and
    {label casefolded: pid}. Read by the primary key's range ("P…" sorts
    between "O" and "Q"): a few thousand rows, never the table's 10^8."""
    by_id: dict[str, str] = {}
    for pid, kind, label in con.execute(
            "SELECT id, kind, label FROM wikidata_entity WHERE id >= 'P' AND id < 'Q'"):
        if kind == "property" and label and _PID.match(str(pid)):
            by_id[str(pid)] = str(label)
    by_label: dict[str, str] = {}
    for pid, label in sorted(by_id.items(), key=lambda kv: int(kv[0][1:])):
        by_label.setdefault(label.casefold(), pid)
    return by_id, by_label


def resolve_property(pid: str, label: str | None, by_id: dict[str, str],
                     by_label: dict[str, str]) -> tuple[str | None, str]:
    """(the property, how it was known): "id and label" where the id's own
    label is the one given; "by label" where the id is wrong or unknown and
    the label names a property (the 09:00Z run: "publisher (P50)", P50 being
    author); "unknown" otherwise. Types of subject and value are not checked."""
    own = by_id.get(pid)
    given = (label or "").strip().casefold()
    if own is not None and given and own.casefold() == given:
        return pid, "id and label"
    if given and given in by_label:
        return by_label[given], "by label"
    if own is not None and not given:
        return pid, "id only"
    return None, "unknown"


WIKIDATA = "wikidata"


def _checker(root: Path, name: str = WIKIDATA):
    """A (tools/measure/wikidata_constraints.py) over the wikidata
    collection's own records: an entity is its record's `extra`, read by
    uid through the current snapshot (app/ask/figures.py `record_of`)."""
    from app.ask import figures
    from app.hold import collection as col
    from app.plugins.wikidata import ids
    from app.share import seeder
    from tools.measure import wikidata_constraints as wc
    tree = col.shard_dir_of(root, name)
    snap = seeder.current_snapshot(tree)
    if snap is None:
        raise SystemExit(f"{name}: no current snapshot under {tree}: no constraints to read")
    order = figures._order(col.read(root, name))

    def record(eid: str) -> dict | None:
        got = figures.record_of(tree, snap, f"{name}:{ids.native_id_of(eid)}", order)
        return (got[0].get("extra") or None) if got else None
    return wc.Checker(record)


def memory_line(checker=None) -> dict:
    """This process's resident memory now and at its peak (VmRSS, VmHWM of
    /proc/self/status, the kernel's own counts) with what the constraint
    checker holds (`Checker.held`): the run log's line after every chunk,
    saved with the chunk. WHY (München, 2026-12-03): the #1175 retest was
    OOM-killed at 8 GiB on its 17th chunk and nothing said what had grown."""
    got: dict = {}
    try:
        with open("/proc/self/status", encoding="ascii") as f:
            for line in f:
                key = {"VmRSS:": "rss", "VmHWM:": "peak"}.get(line.split(" ", 1)[0].split("\t", 1)[0])
                if key:
                    got[key] = int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    held = getattr(checker, "held", None)
    return {**got, **({"checker": held()} if callable(held) else {})}


def said_memory(mem: dict) -> str:
    gib = 1024 ** 3
    out = (f"rss {mem['rss'] / gib:.2f} GiB, peak {mem['peak'] / gib:.2f} GiB" if "rss" in mem and "peak" in mem
           else "rss not read")
    held = mem.get("checker")
    return out + (("; checker holds " + ", ".join(f"{k} {v:,}" for k, v in held.items())) if held else "")


def _en(entity: dict | None, key: str) -> str | None:
    v = ((entity or {}).get(key) or {}).get("en")
    return v.get("value") if isinstance(v, dict) else None


def property_book_ids(con, source: str = WIKIDATA) -> list[int]:
    """Every property record the manifest holds, as book ids (its native id:
    1,000,000,000 + the property's number). One range of the documents'
    primary key, `<source>:1000000000` up to `<source>:1000100000`; the
    nine-digit item ids that sort between them are left out."""
    from app.plugins.wikidata.ids import PROPERTY_BASE
    lo, hi = f"{source}:{PROPERTY_BASE}", f"{source}:{PROPERTY_BASE + 100_000}"
    out = []
    for (native,) in con.execute("SELECT native_id FROM documents WHERE uid >= ? AND uid < ?", (lo, hi)):
        n = str(native)
        if n.isdigit() and len(n) == len(str(PROPERTY_BASE)) and int(n) >= PROPERTY_BASE:
            out.append(int(n))
    return sorted(out)


class PropertyVectors:
    """B: wikidata's PROPERTIES searched by a relation phrase — the
    collection's own query encoder against its properties' own vectors,
    read once (München, 2026-12-01: 12,981 rows over 11,226 properties,
    book_id >= 1,000,000,000), an exact cosine, the best row of each
    property ranking it. Its label and description are its record's."""

    def __init__(self, collection, checker, vectors, book_ids, by_name=None):
        import numpy as np
        self._c, self._check = collection, checker
        v = np.asarray(vectors, dtype=np.float32)
        norms = np.linalg.norm(v, axis=1, keepdims=True)
        self._v = v / np.where(norms > 0, norms, 1.0)
        self._ids = np.asarray(book_ids, dtype=np.int64)
        #: BY NAME among the properties (München, 2026-12-01: "died in" by dense
        #: search found cause and manner of death and no P20; "died on" no P570):
        #: phrase -> the properties one of whose labels or aliases IS a word
        #: sequence of it — fts.search_names restricted to the properties' records
        self._by_name = by_name

    @classmethod
    def load(cls, collection, checker):
        import numpy as np
        from app.engines import embeddings
        from app.store import vector_parts
        from app.plugins.wikidata.ids import PROPERTY_BASE
        parts = vector_parts.views(collection) if vector_parts.is_split(collection) else [collection]
        vecs, bids = [], []
        for part in parts:
            db = embeddings._conn(part)
            if embeddings.TABLE not in db.table_names():
                continue
            t = db.open_table(embeddings.TABLE).to_lance().to_table(
                columns=["book_id", "vector"], filter=f"book_id >= {int(PROPERTY_BASE)}")
            bids += t.column("book_id").to_pylist()
            vecs += [np.asarray(x, dtype=np.float32) for x in t.column("vector").to_pylist()]
        if not vecs:
            raise SystemExit(f"{collection.name}: no property vectors (book_id >= {PROPERTY_BASE}): B cannot search")
        from app.store import db, fts
        # BY NAME over EVERY property record the collection holds, embedded or
        # not (München, 2026-12-01: P20 and P570 are held, in the names index,
        # and not yet embedded — 2,832 of 15,002 property documents)
        props = property_book_ids(db.connect(collection)) or sorted({int(b) for b in bids})

        def by_name(phrase: str) -> list[int]:
            if not fts.names_capable(collection):
                return []
            return [int(h["book_id"]) for h in fts.search_names(collection, phrase, 2 * PROP_K, book_ids=props)]
        return cls(collection, checker, np.stack(vecs), bids, by_name=by_name)

    def __call__(self, phrase: str) -> list[dict]:
        import numpy as np
        from app.engines import collections as collections_mod, embeddings, run_check
        from app.hold import copy_state
        from app.plugins.wikidata import ids
        why = copy_state.vector_leg_withheld(self._c)
        if why is not None:
            from app.ask import retrieval
            raise retrieval.CandidatesUnavailable(f"{self._c.name}: the vector leg is withheld: {why}")
        recipe = collections_mod.recipe_for(self._c)
        seen: set = set()
        q = np.asarray(embeddings.embed_query(self._c, phrase, recipe=recipe, runs=seen), dtype=np.float32)
        run_check.check_query(self._c, recipe, seen)
        q /= (np.linalg.norm(q) or 1.0)
        named = self._by_name(phrase) if self._by_name is not None else []
        return self.rank(self._v @ q, named=named)

    def _entry(self, bid: int, via: str, score: float | None = None) -> dict:
        from app.plugins.wikidata import ids
        pid = ids.entity_id_of(bid)
        e = self._check.entity(pid)
        return {"pid": pid, "label": _en(e, "labels"), "description": _en(e, "descriptions"),
                "datatype": (e or {}).get("datatype"), "via": via,
                **({"score": round(float(score), 4)} if score is not None else {})}

    def rank(self, scores, named: list[int] | None = None) -> list[dict]:
        """The properties NAMED by the phrase first (at most PROP_BY_NAME),
        then the dense ranking, each property once at its best row, PROP_DEPTH
        in all (the hybrid of `merge_candidates`, for properties); one whose
        datatype a statement from a book never takes (EXCLUDED_DATATYPES) is
        left out."""
        import numpy as np
        out, seen, named_n = [], set(), 0
        for bid in named or []:
            if named_n >= PROP_BY_NAME:
                break
            if bid in seen:
                continue
            seen.add(bid)
            e = self._entry(bid, "name")
            if e.get("datatype") not in EXCLUDED_DATATYPES:
                out.append(e)
                named_n += 1
        for i in np.argsort(-scores, kind="stable"):
            if len(out) >= PROP_DEPTH:
                break
            bid = int(self._ids[i])
            if bid in seen:
                continue
            seen.add(bid)
            e = self._entry(bid, "dense", scores[i])
            if e.get("datatype") not in EXCLUDED_DATATYPES:
                out.append(e)
        return out

    def core(self) -> list[dict]:
        """CORE_PROPERTIES with their labels and datatypes, read once."""
        if getattr(self, "_core", None) is None:
            from app.plugins.wikidata.ids import PROPERTY_BASE
            self._core = [self._entry(PROPERTY_BASE + int(p[1:]), "core") for p in CORE_PROPERTIES]
        return self._core


def _prop_ok() -> Callable[[str, str | None], tuple[str | None, str]]:
    from app import refs
    by_id, by_label = properties(refs.get_store().con)

    def ok(pid: str, label: str | None) -> tuple[str | None, str]:
        return resolve_property(pid, label, by_id, by_label)
    return ok


def _readback(name: str) -> Callable[[list[str]], list[list[float]]]:
    """5c: texts embedded by the read collection's own encoder (its query
    side, the same for a statement and its sentence), the answering run
    checked as a search's is (03 §3.3)."""
    from app.engines import collections as collections_mod, embeddings, run_check
    coll = collections_mod.by_name(name)
    if coll is None:
        raise SystemExit(f"no collection named {name} on this node")
    recipe = collections_mod.recipe_for(coll)

    def embed(texts: list[str]) -> list[list[float]]:
        seen: set = set()
        # embeddings' own query path, one text a call, SEARCH_THREADS at once
        # (the client is private to embeddings: tests/test_invariant_guards.py)
        with concurrent.futures.ThreadPoolExecutor(max_workers=SEARCH_THREADS) as pool:
            out = list(pool.map(lambda t: embeddings.embed_query(coll, t, recipe=recipe, runs=seen), texts))
        run_check.check_query(coll, recipe, seen)
        return out
    return embed


def state() -> dict:
    """The node as the run starts: its run mode and the models on the card."""
    from app.store import config, node_state
    from app.engines import model_load
    out: dict[str, Any] = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    try:
        out["worker_state"] = node_state.worker_state()
    except Exception as e:   # noqa: BLE001 — said
        out["worker_state"] = f"unread: {e}"
    try:
        out["loaded"] = sorted(model_load.loaded_models(model_load.server_of(config.CHAT_URL), 0.0) or [])
    except Exception as e:   # noqa: BLE001 — said
        out["loaded"] = f"unread: {e}"
    return out


def books(root: Path, name: str, seed: str = SEED,
          exclude: Iterable[str] = (), n: int = BOOKS) -> dict[str, list[dict]]:
    """The picked books per language: {lang: [{uid, part}]}, read from the
    current snapshot's record parts (light fields first, the text later).
    `seed` another pick (`--seed`), `exclude` books never picked (`--exclude`):
    the blind test reads books no fix was tuned on (the operator, 2026-12-07)."""
    gone = set(exclude)
    from app.ask import gutenberg_data
    from app.hold import collection as col
    from app.pack import records as pack_records
    from app.share import seeder
    tree = col.shard_dir_of(root, name)
    snap = seeder.current_snapshot(tree)
    if snap is None:
        raise SystemExit(f"{name}: no current snapshot under {tree}")
    found: dict[str, dict[str, str]] = {}
    for s in snap.shards:
        part = Path(tree) / s.path
        if not part.is_file():
            continue
        for rec in pack_records.iter_fields(part, ("uid", "lang", "subjects", "extra")):
            if str(rec["uid"]) not in gone and gutenberg_data.select(rec, wave=LANGS).selected:
                found.setdefault(str(rec.get("lang")), {})[str(rec["uid"])] = str(part)
    return {lang: [{"uid": u, "part": uids[u]} for u in pick(uids, n, seed=seed)] for lang, uids in found.items()}


#: a book's chunks as they are read, one JSON line each, beside where the book
#: will be written: a run cut short resumes from them (2026-12-02: the Italian
#: book's 20 chunks, 69 minutes, lost to a crash at the book's summary)
CHUNKS_SUFFIX = ".chunks.jsonl"



def _same_chunk(c: dict | None, at: tuple[str, str]) -> bool:
    """A saved chunk is the cut's own: the same id and text hash."""
    from app.engines.embeddings import chunk_text_hash
    return bool(c) and c.get("chunk_id") == at[0] and c.get("text_hash") == chunk_text_hash(at[1]).hex()


def saved_chunks(run: Path, lang: str, native_id: str) -> dict[int, dict]:
    """A run's chunks of one book by index: its book file, or the chunks file
    a run stopped short left (a partial)."""
    book = run / lang / f"{native_id}.json"
    if book.is_file():
        return {c["index"]: c for c in json.loads(book.read_text(encoding="utf-8")).get("chunks") or []
                if isinstance(c.get("index"), int)}
    part = run / lang / f"{native_id}{CHUNKS_SUFFIX}"
    got: dict[int, dict] = {}
    if part.is_file():
        for line in part.read_text(encoding="utf-8").splitlines():
            try:
                c = json.loads(line)
            except ValueError:
                continue                     # the line a crash cut
            if isinstance(c, dict) and isinstance(c.get("index"), int):
                got[c["index"]] = c
    return got


def read_chunks(cut: list[tuple[str, str]], indices: Iterable[int], *, process, saved: Path,
                context: bool = True, on_saved=None, prior: dict[int, dict] | None = None) -> tuple[list[dict], int]:
    """Each chunk of `indices` read by `process(i, chunk_id, text, before)
    -> (its saved dict, its ChunkResult)` and appended to `saved` the moment
    it is read (flushed, fsynced). A run cut short RESUMES: a saved chunk
    whose index, id and text hash are the cut's own is kept, never read
    again (`on_saved` sees it, so what a book accumulates — one sense — is
    rebuilt); a line the crash cut is read again. The previous chunk's items
    reach the next (PRONOUNS) across a resume too. `prior`: an earlier run's
    chunks by index (--context-from): a chunk whose previous one is not read
    here takes that run's previous chunk's items, when its id and text hash
    are the cut's own, so a chunk read alone reads as it did in that run.
    Returns (the chunks, how many were resumed)."""
    from app.engines.embeddings import chunk_text_hash
    done: dict[int, dict] = {}
    if saved.is_file():
        for line in saved.read_text(encoding="utf-8").splitlines():
            try:
                c = json.loads(line)
            except ValueError:
                continue                    # the line a crash cut
            if isinstance(c, dict) and isinstance(c.get("index"), int):
                done[c["index"]] = c
    saved.parent.mkdir(parents=True, exist_ok=True)
    if saved.is_file() and saved.stat().st_size and not saved.read_bytes().endswith(b"\n"):
        with saved.open("a", encoding="utf-8") as f:
            f.write("\n")                  # a cut line ends here: the next one starts clean
    out: list[dict] = []
    resumed = 0
    prev: tuple[int, ChunkResult] | None = None
    with saved.open("a", encoding="utf-8") as f:
        for i in indices:
            cid, text = cut[i]
            c = done.get(i)
            if c is not None and c.get("chunk_id") == cid and c.get("text_hash") == chunk_text_hash(text).hex():
                out.append(c)
                resumed += 1
                prev = (i, ChunkResult(items=list(c.get("items") or [])))
                if on_saved is not None:
                    on_saved(c)
                continue
            before = context_of(prev[1]) if context and prev is not None and prev[0] == i - 1 else None
            if before is None and context and prior and i > 0 and _same_chunk(prior.get(i - 1), cut[i - 1]):
                before = context_of(ChunkResult(items=list(prior[i - 1].get("items") or [])))
            c, r = process(i, cid, text, before)
            f.write(json.dumps(c, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
            out.append(c)
            prev = (i, r)
    return out, resumed


def cache_delta(sc, at_start: dict | None) -> dict | None:
    """The search cache's hits, misses and seconds saved by ONE book: its stats now
    less its stats when the book began (None without a cache)."""
    if sc is None or at_start is None:
        return None
    now = sc.stats()
    return {k: round(now[k] - at_start[k], 1) for k in ("hits", "misses", "saved_s")}


def run(root: Path, name: str, out: Path, *, langs: Iterable[str] = LANGS, cap: int | None = None,
        method: str = "a", only: Iterable[str] | None = None, runs_of: int = 1, context: bool = True,
        merged: bool = False, cache: Path | None = None, use_cache: bool = True, say=print,
        chunks: Iterable[int] | None = None, context_from: Path | None = None,
        tail_in_system: bool = False, model: str | None = None, seed: str = SEED,
        exclude: Iterable[str] = (), all_roles: bool = False) -> dict:
    """`method`: "a", the property written by the model and checked (A);
    "b", the property picked from a candidate list, then checked (A+B).
    `only`: these book uids alone, among the picked ones. `runs_of`: see
    `spread`. `context` (PRONOUNS): a chunk read right after its previous
    one gets that one's items; False for the measurement's baseline.
    `chunks` (the operator, 2026-12-04: "stop whole-book reruns", a fix is
    tried on the problem chunks first): these chunk indexes of each book
    alone, in place of `cap`. `context_from`: an earlier run whose chunks
    give a chunk read alone its previous chunk's items (`read_chunks`).
    `tail_in_system`: see TAIL_IN_SYSTEM. `model`: every book read by this
    chat model in place of its language's (`model_for`). `seed`, `exclude`:
    another pick of the books, and books never picked (`books`). Only the
    body's chunks are read (`chunk_roles`, `body_indices`); `all_roles` reads
    every chunk as before 2026-12-07."""
    global TAIL_IN_SYSTEM
    model_override = model   # the loop's `model` is the book's
    exclude = tuple(exclude)
    TAIL_IN_SYSTEM = tail_in_system
    wanted = sorted({int(i) for i in chunks}) if chunks is not None else None
    from app.engines.embeddings import chunk_text_hash
    from app.hold import annotations
    from app.hold import collection as col
    from app.pack import records as pack_records
    out.mkdir(parents=True, exist_ok=True)
    start = state()
    say(f"node: {start}")
    codex = col.read(root, name)
    from app.engines import collections as collections_mod
    corpus = Path(collections_mod.by_name(name).corpus_dir)      # the books' EPUBs, for their marks
    chosen = books(root, name, seed=seed, exclude=exclude)
    if only:
        keep = set(only)
        chosen = {lang: [b for b in v if b["uid"] in keep] for lang, v in chosen.items()}
        chosen = {lang: v for lang, v in chosen.items() if v}
        if not chosen:
            raise SystemExit(f"none of {sorted(keep)} is among the picked books")
    search, prop_ok = _search(), _prop_ok()
    probe(search)
    from app.engines import collections as collections_mod
    checker = _checker(root)
    find_props = (PropertyVectors.load(collections_mod.by_name(WIKIDATA), checker) if method == "b" else None)
    if find_props is not None and not find_props("place of birth"):
        raise SystemExit("the property search found nothing for 'place of birth': B cannot run")
    # 9a: the searches through the cache, keyed on the wikidata collection's version and encoder
    from tools.measure import pilot_cache, pilot_clock, pilot_entities
    sc = None
    if use_cache:
        wd = collections_mod.by_name(WIKIDATA)
        sc = pilot_cache.SearchCache(pilot_cache.place(wd, out, cache), pilot_cache.version_of(wd) + json.dumps(
            [K, K_HYBRID, K_BY_NAME, PROP_K, PROP_BY_NAME, sorted(EXCLUDED_DATATYPES), CORE_PROPERTIES,
             PROP_DEPTH]))
        search = pilot_cache.items(sc, search)
        find_props = pilot_cache.Properties(sc, find_props) if find_props is not None else None
        say(f"search cache: {sc.path}")
    readback = _readback(name)
    loads: list[dict] = []
    current = None
    author: dict | None = None
    author_unread: str | None = None
    for lang, b in round_robin(chosen, langs):
        record = pack_records.read_fields(Path(b["part"]), b["uid"],
                                          ("uid", "native_id", "title", "sections", "lang", "subjects", "extra"))
        from tools.measure import periods
        book_period = periods.book_period(record)
        dest = out / lang / f"{record['native_id']}.json"
        if dest.is_file():
            continue
        model = model_for(lang, override=model_override)
        if model != current:
            loads.append({"model": model, "s": round(_load(model), 1)})
            current = model
            author, author_unread = author_of_model(model)
        ask = _chat(model)
        t0, chunks = time.monotonic(), []
        cut = list(annotations.chunks_of(codex, record).items())
        # A BOOK'S NOTES AT THEIR MARKERS (the operator, 2026-12-07; app/plugins/
        # gutenberg/notes.py): the passage read is the chunk with each note it
        # calls in place, and without the notes it holds that a marker took
        found, read, piece_of = read_with_notes(codex, record, cut)
        sense: dict[str, str] = {}
        clock = pilot_clock.Clock()         # `process` reads it late: set again below, with the chapters
        at_start = sc.stats() if sc is not None else None

        def process(i, cid, text, before):
            passage = read[i]
            r = one_chunk(passage, ask=ask, search=search, prop_ok=prop_ok, find_props=find_props,
                          check=checker.check, entity=checker.entity, book=book_period, before=before,
                          lang=lang, readback=readback, merged=merged, reaches=checker.reaches,
                          constraints=checker,
                          narrative=clock.to(i, cut), quote=True)
            mem = memory_line(checker)
            say(f"{lang} {record['uid']} chunk {i}: {said_memory(mem)}")
            stated = [r.passage_period.lo, r.passage_period.hi] if r.passage_period else None
            shadow = pilot_entities.one_sense(sense, r.items, r.calls, r.search_s)
            return ({"chunk_id": cid, "index": i, "text_hash": chunk_text_hash(text).hex(), "chars": len(text),
                     # the passage read, where notes were put at their markers: the
                     # items' spans are in IT, not in the chunk (text_hash)
                     **notes_read(found, piece_of[i], text, passage),
                     "before": len(before or ()), "values": r.values, "unplaced": r.unplaced,
                     "one_sense": shadow,
                     "items": r.items, "statements": r.statements, "dropped_items": r.dropped_items,
                     "implied_seen": r.implied_seen, "implied_dropped": r.implied_dropped,
                     "implied_fates": r.implied_fates, "type_s": round(r.type_s, 3),
                     "ids_in_values": r.ids_in_values, "dates_as_values": r.dates_as_values,
                     "literals": r.literals, "dropped_literals": r.dropped_literals,
                     "period_removed": r.period_removed, "type_removed": r.type_removed,
                     "self_statements": r.self_statements, "item_when": r.item_when,
                     "objects": r.objects,
                     "passage_period": stated,
                     "leaked": r.leaked,
                     "calls": r.calls, "search_s": round(r.search_s, 3), "error": r.error,
                     "memory": mem}, r)
        saved = dest.with_name(dest.stem + CHUNKS_SUFFIX)
        per_section = section_chunks(codex, record)
        if all_roles:
            roles_c, structure_said = ["body"] * len(cut), {"read": "every role (--all-roles)"}
            indices, beyond = chunk_indices(len(cut), cap, runs_of, wanted)
        else:
            roles_c, structure_said = chunk_roles(codex, record, cut, corpus / str(record["native_id"]),
                                                  per_section=per_section)
            roles_c = ["note" if r == "body" and not read[i].strip() else r for i, r in enumerate(roles_c)]
            if found.notes:
                structure_said = {**structure_said, "footnotes": {"version": gnotes.VERSION, **found.counts()}}
                if "chunks" in structure_said:
                    structure_said["chunks"] = {k: roles_c.count(k) for k in dict.fromkeys(roles_c)}
            indices, beyond = chunk_indices(len(cut), cap, runs_of, wanted)
            if wanted is None:
                indices = body_indices(roles_c, cap, runs_of, f"{seed}{record['uid']}")
            elif [i for i in indices if roles_c[i] != "body"]:
                say(f"{lang} {record['uid']}: asked chunk(s) "
                    f"{[(i, roles_c[i]) for i in indices if roles_c[i] != 'body']} are not body, read anyway")
        if beyond:
            say(f"{lang} {record['uid']}: chunk(s) {beyond} beyond its {len(cut)}, not read")
        # A CHAPTER'S PERIOD (the operator, 2026-12-07, "A"): its heading's and
        # summary's years set the clock at its first chunk; only body chunks move it
        chapters = chapter_periods(record, per_section, roles_c, cut)
        clock = pilot_clock.Clock(chapters, moves=lambda j, rc=roles_c: rc[j] in CLOCK_ROLES)
        structure_said = {**structure_said, "chapters_dated": len(chapters)}
        prior = saved_chunks(context_from, lang, record["native_id"]) if context_from is not None else None
        chunks, resumed = read_chunks(
            cut, indices, process=process, saved=saved, context=context, prior=prior,
            on_saved=lambda c: pilot_entities.one_sense(sense, c.get("items") or [], c.get("calls") or [],
                                                        c.get("search_s") or 0.0))
        if resumed:
            say(f"{lang} {record['uid']}: {resumed} chunk(s) resumed from {saved.name}, read before")
        book = {"uid": record["uid"], "title": record.get("title"), "lang": lang, "model": model,
                "method": author, **({"author_unread": author_unread} if author_unread else {}),
                "prompts": prompt_hashes(),
                "seconds": round(time.monotonic() - t0, 1), "chunks_total": len(cut), "cap": cap,
                "method": method, "runs_of": runs_of, "context": context, "merged": merged,
                "resumed_chunks": resumed, "chunks_asked": wanted,
                "context_from": str(context_from) if context_from is not None else None,
                "tail_in_system": tail_in_system,
                "subjects": pilot_entities.subjects_of(record),
                "cache": cache_delta(sc, at_start),
                "period": ({"years": book_period.said(), "source": book_period.source} if book_period else None),
                "structure": structure_said,
                "chunks": chunks}
        for ch in chunks:
            if isinstance(ch.get("index"), int) and ch["index"] < len(roles_c):
                ch["role"] = roles_c[ch["index"]]
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".json.part")
        tmp.write_text(json.dumps(book, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, dest)
        saved.unlink(missing_ok=True)       # the book holds them now
        say(f"{lang} {record['uid']}: {len(chunks)} chunks in {book['seconds']} s")
    summary = {"state_at_start": start, "loads": loads, "seed": seed, "excluded": sorted(exclude),
               "books_per_language": BOOKS, "cap": cap,
               "runs_of": runs_of, "context": context, "chunks": wanted, "tail_in_system": tail_in_system, "cache": sc.stats() if sc is not None else None,
               "picked": {lang: [b["uid"] for b in v] for lang, v in chosen.items()}}
    (out / "summary.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False), encoding="utf-8")
    return summary


# ---- A on saved books, and the comparison -------------------------------------

CONSTRAINTS_FILE = "constraints.json"


def _book_paths(out: Path) -> list[Path]:
    return sorted(p for p in out.glob("*/*.json") if not p.name.endswith(".part"))


def rescore(out: Path, checker) -> dict:
    """A on the books written (no model call): each statement's verdict,
    written to `<out>/constraints.json` beside them (the books stay as they
    were), {book: [verdict per statement, in order]}."""
    from tools.measure import wikidata_constraints as wc
    got: dict[str, list[dict]] = {}

    def one(path: Path) -> tuple[str, list[dict]]:
        b = json.loads(path.read_text(encoding="utf-8"))
        verdicts = []
        for ch in b["chunks"]:
            items = {i["id"]: i for i in ch["items"]}
            verdicts += [verdict_of(st, items, checker.check) for st in ch["statements"]]
        return str(path.relative_to(out)), verdicts
    with concurrent.futures.ThreadPoolExecutor(max_workers=SEARCH_THREADS) as pool:
        for rel, verdicts in pool.map(one, _book_paths(out)):
            got[rel] = verdicts
    doc = {"rule_version": wc.RULE_VERSION, "books": got}
    (out / CONSTRAINTS_FILE).write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return doc


def _verdicts(out: Path, rel: str, b: dict) -> list[dict | None]:
    """A book's statements' verdicts: their own (written by the run), else
    the rescore's, else None each."""
    own = [st.get("constraints") for ch in b["chunks"] for st in ch["statements"]]
    if any(v is not None for v in own):
        return own
    f = out / CONSTRAINTS_FILE
    if f.is_file():
        got = json.loads(f.read_text(encoding="utf-8")).get("books", {}).get(rel)
        if got is not None:
            return got
    return own


def new_items(chunk: dict, verdicts: list[dict | None]) -> tuple[int, int, int]:
    """(new items, their statements, implied items) in one chunk: the
    operator's goal (2026-12-01), "new entities and relationships" — an item
    Wikidata lacks (unlinked, placed in the passage) with a statement, not
    dropped by A, joining it to a linked item."""
    items = {i["id"]: i for i in chunk["items"]}
    new, joined = set(), 0
    for st, v in zip(chunk["statements"], verdicts):
        if v is not None and v.get("verdict") == "dropped":
            continue
        ends = [items.get(st["subject"]), items.get(st.get("object"))]
        if None in ends:
            continue
        if any(e.get("before") for e in ends):
            continue                    # the previous chunk's item: counted there
        unlinked = [e for e in ends if not e.get("qid") and not e.get("implied")]
        if len(unlinked) == 1 and any(e.get("qid") for e in ends):
            new.add(unlinked[0]["id"])
            joined += 1
    return len(new), joined, sum(1 for i in chunk["items"] if i.get("implied") and not i.get("event_class"))


#: the action phrases the event form is for (2026-12-02): one left as a new
#: relationship is an event the extraction did not make
ACTION = re.compile(r"\b(captur|seiz|besieg|defeat|won\b|wins?\b|signed|signs\b|renounc|abdicat|sack|"
                    r"occupied|occupies|occupy|execut)", re.I)


def _compare_paths(out: Path) -> list[Path]:
    """A run's books for the comparison: its book files, and the chunks file
    of each book a run stopped short left (a partial)."""
    books = _book_paths(out)
    have = {p.with_suffix("") for p in books}
    return sorted([*books, *(p for p in out.glob(f"*/*{CHUNKS_SUFFIX}")
                             if p.with_name(p.name[:-len(CHUNKS_SUFFIX)]) not in have)])


def _load_book(path: Path) -> tuple[str, dict]:
    """(the book's key, `<lang>/<id>.json`; the book), from its book file or
    from a partial's chunks file."""
    if path.name.endswith(CHUNKS_SUFFIX):
        stem = path.name[:-len(CHUNKS_SUFFIX)]
        got = saved_chunks(path.parent.parent, path.parent.name, stem)
        return (f"{path.parent.name}/{stem}.json",
                {"uid": stem, "title": None, "lang": path.parent.name, "partial": True,
                 "chunks": [got[i] for i in sorted(got)]})
    return f"{path.parent.name}/{path.name}", json.loads(path.read_text(encoding="utf-8"))


def book_row(out: Path, path: Path, indexes: set[int] | None = None) -> dict:
    """One book's counts: statements, kept by A, dropped by A (by kind),
    unchecked, "none" by B, and its seconds a chunk with what B added.
    `path`: a book file or a partial's chunks file; `indexes`: these chunks
    alone (a comparison counts the chunks both runs read)."""
    from tools.measure import pilot_props, wikidata_constraints as wc
    rel, b = _load_book(path)
    vs = _verdicts(out, rel, b)
    if indexes is not None:
        kept_ch, kept_vs, at = [], [], 0
        for ch in b["chunks"]:
            n = len(ch["statements"])
            if ch.get("index") in indexes:
                kept_ch.append(ch)
                kept_vs += vs[at:at + n]
            at += n
        b, vs = {**b, "chunks": kept_ch}, kept_vs
    sts = [st for ch in b["chunks"] for st in ch["statements"]]
    dropped = [v for v in vs if v and v["verdict"] == "dropped"]
    kinds: dict[str, int] = {}
    for v in dropped:
        for why in v["why"][:1]:
            kinds[wc.kind_of_reason(why)] = kinds.get(wc.kind_of_reason(why), 0) + 1
    per_chunk = [sum(c.get("s", 0.0) for c in ch["calls"]) + ch["search_s"] for ch in b["chunks"]]
    added = [sum(c.get("s", 0.0) for c in ch["calls"] if c.get("step") in ("properties", "pick", "retry"))
             for ch in b["chunks"]]
    link_pick = [sum(c.get("s", 0.0) for c in ch["calls"] if c.get("step") in LINKING_STEPS)
                 for ch in b["chunks"]]
    at, news = 0, [0, 0, 0]
    before_st = before_kept = 0
    events = events_linked = event_st = 0
    for ch in b["chunks"]:
        n = len(ch["statements"])
        for k, x in enumerate(new_items(ch, vs[at:at + n])):
            news[k] += x
        items = {i["id"]: i for i in ch["items"]}
        evs = {i for i, it in items.items() if it.get("kind")}
        events += len(evs)
        events_linked += sum(1 for i in evs if items[i].get("qid"))
        for st, v in zip(ch["statements"], vs[at:at + n]):
            if any((items.get(x) or {}).get("before") for x in (st["subject"], st.get("object"))):
                before_st += 1
                before_kept += bool(v and v["verdict"] == "ok")
            event_st += st["subject"] in evs and not st.get("form")
        at += n
    values = [sum((ch.get("values") or {}).get(k, 0) for ch in b["chunks"])
              for k in ("literals", "linked", "new", "not_placed")]
    literals = [sum((ch.get("literals") or {}).get(k, 0) for ch in b["chunks"])
                for k in ("not_in_passage", "quoted", "dropped")]
    return {"book": rel, "lang": b["lang"], "uid": b["uid"], "title": b.get("title"),
            "method": b.get("method", "a"), "chunks": len(b["chunks"]), "statements": len(sts),
            "checked": sum(1 for v in vs if v), "kept": sum(1 for v in vs if v and v["verdict"] == "ok"),
            "dropped": len(dropped), "dropped_by": kinds,
            "unchecked": sum(1 for v in vs if v and v["verdict"] == "unchecked"),
            "none_by_b": sum(1 for st in sts if st.get("property_known_by") == "none"),
            "core_by_b": sum(1 for st in sts if st.get("property_known_by") == "from the core"),
            "leaked": [sum((ch.get("leaked") or {}).get(k, 0) for ch in b["chunks"]) for k in ("ids", "named", "open")],
            "relationships": sum(1 for st in sts if st.get("new_relationship")),
            "events": events, "events_linked": events_linked, "event_statements": event_st,
            "reverse_links": sum(1 for st in sts if st.get("form") == "reverse"),
            "renounced": sum(1 for st in sts if st.get("form") == "renounced"),
            "actions_left": sum(1 for st in sts if st.get("new_relationship") and ACTION.search(st["relation"])),
            "before_statements": before_st, "before_kept": before_kept, "values": values,
            "removed": [sum(ch.get("period_removed") or 0 for ch in b["chunks"]),
                        sum(ch.get("type_removed") or 0 for ch in b["chunks"])],
            "literals": literals, "dates_as_values": sum(ch.get("dates_as_values") or 0 for ch in b["chunks"]),
            "ids_in_values": sum(ch.get("ids_in_values") or 0 for ch in b["chunks"]),
            "lifetime": sum(1 for st in sts if (st.get("flags") or {}).get("lifetime")),
            "descriptive": sum(1 for st in sts if st.get("descriptive")),
            "disputed": sum(1 for st in sts if st.get("disputed")),
            "disputed_by": sum(1 for st in sts if "P1310" in (st.get("qualifier_items") or {})),
            "relationship_phrases": len({st["relation"].casefold() for st in sts if st.get("new_relationship")}),
            "dated": sum(1 for st in sts if st.get("qualifiers")),
            "dates_dropped": sum(len(st.get("qualifiers_dropped") or ()) for st in sts),
            "new_items": news[0], "new_item_statements": news[1], "implied": news[2],
            "items": sum(len(ch["items"]) for ch in b["chunks"]),
            "linked": sum(1 for ch in b["chunks"] for i in ch["items"] if i.get("qid")),
            "s_chunk": statistics.median(per_chunk) if per_chunk else 0.0,
            "b_s_chunk": statistics.mean(added) if added else 0.0,
            "link_pick_s_chunk": statistics.mean(link_pick) if link_pick else 0.0,
            "link_pick_calls": sum(1 for ch in b["chunks"] for c in ch["calls"]
                                   if c.get("step") in LINKING_STEPS and "s" in c),
            "props": pilot_props.counts(sts, b["chunks"])}


def compare(before: Path, after: Path) -> str:
    """The Markdown comparison of two runs over the same books and chunks:
    per book, statements before and after, dropped by A, none by B, and the
    seconds added a chunk. Written to `<after>/compare.md`."""
    before_paths = {_load_book(p)[0]: p for p in _compare_paths(before)}
    lines = [f"# gutenberg-data pilot: {before.name} against {after.name}", "",
             "| book | lang | chunks | linked before | linked after | statements before | kept by A before "
             "| statements after | kept by A after | dropped by A after (kinds) | unchecked after | none by B (core picks) "
             "| new items after (their statements) | implied after | new relationships after (phrases) "
             "| ids leaked after (named / open) "
             "| dated after (dates dropped) | events after (linked; their statements; reverse links) "
             "| renounced → P39 | action phrases left as relationships "
             "| statements on previous-chunk items (kept by A) | literals → linked / new / not placed "
             "| candidates removed after (period / kind) "
             "| literals not in the passage → quoted / dropped (dates as values; ids in literals; lifetime flags) "
             "| descriptive after | disputed claims after (by whom) "
             "| link+pick calls before / after | link+pick s/chunk before / after "
             "| s/chunk before | s/chunk after | B s/chunk |",
             "|" + "---|" * 31]
    matching: list[tuple[str, dict, dict]] = []
    for path in _compare_paths(after):
        key, book_a = _load_book(path)
        if key not in before_paths:
            continue
        # the chunks both runs read: a partial or a run of chosen chunks is
        # compared on what it shares with the other, never on its whole book
        _, book_b = _load_book(before_paths[key])
        common = ({c.get("index") for c in book_a["chunks"]} & {c.get("index") for c in book_b["chunks"]})
        a = book_row(after, path, common)
        b = book_row(before, before_paths[key], common)
        matching.append((a["title"] or a["uid"], b["props"], a["props"]))
        kinds = ", ".join(f"{k} {n}" for k, n in sorted(a["dropped_by"].items())) or "—"
        lines.append(f"| {a['title'] or a['uid']} | {a['lang']} | {a['chunks']} | {b['linked']}/{b['items']} | "
                     f"{a['linked']}/{a['items']} | {b['statements']} | {b['kept']} | "
                     f"{a['statements']} | {a['kept']} | {a['dropped']} ({kinds}) | {a['unchecked']} | "
                     f"{a['none_by_b']} ({a['core_by_b']}) | {a['new_items']} ({a['new_item_statements']}) | {a['implied']} | "
                     f"{a['relationships']} ({a['relationship_phrases']}) | "
                     f"{a['leaked'][0]} ({a['leaked'][1]} / {a['leaked'][2]}) | {a['dated']} ({a['dates_dropped']}) | "
                     f"{a['events']} ({a['events_linked']}; {a['event_statements']}; {a['reverse_links']}) | "
                     f"{a['renounced']} | {a['actions_left']} | {a['before_statements']} ({a['before_kept']}) | "
                     f"{a['values'][0]} → {a['values'][1]} / {a['values'][2]} / {a['values'][3]} | "
                     f"{a['removed'][0]} / {a['removed'][1]} | "
                     f"{a['literals'][0]} → {a['literals'][1]} / {a['literals'][2]} "
                     f"({a['dates_as_values']}; {a['ids_in_values']}; {a['lifetime']}) | "
                     f"{a['descriptive']} | {a['disputed']} ({a['disputed_by']}) | "
                     f"{b['link_pick_calls']} / {a['link_pick_calls']} | "
                     f"{b['link_pick_s_chunk']:.1f} / {a['link_pick_s_chunk']:.1f} | "
                     f"{b['s_chunk']:.1f} | {a['s_chunk']:.1f} | {a['b_s_chunk']:.1f} |")
    from tools.measure import pilot_props
    lines += pilot_props.compare_lines(matching)
    text = "\n".join(lines) + "\n"
    (after / "compare.md").write_text(text, encoding="utf-8")
    return text


# ---- the potential-error flags: the threshold, the second reading ------------

def flagged(st: dict, threshold: float | None) -> list[str]:
    """The flags a statement carries: hedge (in ConText's scope), hedge_sentence
    (a hedging word in the sentence, out of scope: read again to measure the
    scope), wikidata, readback (under the run's threshold)."""
    f = st.get("flags") or {}
    rb = f.get("readback")
    return ([k for k in ("hedge", "hedge_sentence", "wikidata", "lifetime") if f.get(k)]
            + (["readback"] if rb is not None and threshold is not None and rb < threshold else []))


def readback_threshold(out: Path) -> float | None:
    """5c's threshold: the READBACK_QUANTILE of the run's own read-back cosines."""
    vals = [st["flags"]["readback"] for p in _book_paths(out)
            for ch in json.loads(p.read_text(encoding="utf-8"))["chunks"] for st in ch["statements"]
            if (st.get("flags") or {}).get("readback") is not None]
    return round(_q(vals, READBACK_QUANTILE), 4) if vals else None


def second_reading(out: Path, *, ask_for: Callable[[str], Callable[[list[dict]], Call]], say=print,
                   every: bool = False) -> dict:
    """5d: the FLAGGED statements only, read again — each one's evidence
    sentence and the statement, "does the sentence say this? yes / no /
    partly", SECOND_BATCH a call. Written to OUT/flags.json beside the books,
    which stay as they were; a book already read is not read again (a
    threshold moved by more books reads them all again).

    `every` (München's hand judgment of the ab2e08de rerun, 2026-12-03: 13 of
    30 kept statements wrong, every one past its property's constraints):
    EVERY statement with its evidence read again the same way, to
    OUT/reading-every.json, each row with the statement as read — what a
    reading of everything would catch, and what it would cost, measured
    against the hand judgment before anyone decides to pay for it."""
    path = out / (EVERY_FILE if every else FLAGS_FILE)
    t = readback_threshold(out)
    doc = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    if doc.get("threshold") != t:
        doc = {}
    doc.update(threshold=t, quantile=READBACK_QUANTILE)
    doc.setdefault("books", {})
    for p in _book_paths(out):
        rel = str(p.relative_to(out))
        if rel in doc["books"]:
            continue
        b = json.loads(p.read_text(encoding="utf-8"))
        ask, rows, calls = ask_for(b["lang"]), [], []
        for ch in b["chunks"]:
            items = {i["id"]: i for i in ch["items"]}
            want: list[tuple[int, dict]] = []
            for st in ch["statements"]:
                kinds = flagged(st, t)
                if every:
                    rows.append({"flags": kinds, "statement": said(st, items)} if st.get("evidence_text") else None)
                else:
                    rows.append({"flags": kinds} if kinds else None)
                if (every or kinds) and st.get("evidence_text"):
                    want.append((len(rows) - 1, {"sentence": st["evidence_text"], "statement": said(st, items),
                                                 **reading_ends(st, items)}))
            for i in range(0, len(want), SECOND_BATCH):
                group = {f"f{n}": w for n, w in enumerate(want[i:i + SECOND_BATCH], 1)}
                got = ask([{"role": "system", "content": SECOND},
                           {"role": "user", "content": json.dumps({k: v[1] for k, v in group.items()},
                                                                  ensure_ascii=False)}])
                calls.append({"s": got.seconds, "prompt": got.prompt_tokens, "generated": got.completion_tokens,
                              "statements": len(group)})
                answer = parse_json(got.text)
                for k, (at, _) in group.items():
                    word = str(answer.get(k) or "").strip().lower()
                    rows[at]["reading"] = word if word in ("yes", "no", "partly") else "unread"
        doc["books"][rel] = rows
        doc.setdefault("calls", {})[rel] = calls
        tmp = path.with_suffix(".json.part")
        tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
        say(f"{rel}: {sum(1 for r in rows if r)} {'with evidence' if every else 'flagged'}, "
            f"read again in {len(calls)} call(s)")
    return doc


OBJECTS_FILE = "objects-again.json"


def objects_again(out: Path, root: Path, name: str, *, ask_for: Callable[[str], Callable[[list[dict]], Call]],
                  say=print) -> dict:
    """THE UNLINKED-OBJECTS STEP ASKED AGAIN on a saved run (the operator,
    2026-12-04, "A": a fix is tried on saved chunks first, no extraction).
    Each chunk's text is cut again from the collection, checked against the
    hash the run saved; its statements are put back as they were before the
    step (`pilot_objects.undo`) and the step is asked again. Written to
    OUT/objects-again.json — each book's counts, the calls with their
    answers, and the section report.md would show; the books stay as they
    were."""
    from app.engines.embeddings import chunk_text_hash
    from app.hold import annotations
    from app.hold import collection as col
    from app.pack import records as pack_records
    from tools.measure import pilot_objects
    codex = col.read(root, name)
    parts = {b["uid"]: b["part"] for bs in books(root, name).values() for b in bs}
    doc: dict = {"books": {}}
    redone = []
    for p in _book_paths(out):
        rel = str(p.relative_to(out))
        b = json.loads(p.read_text(encoding="utf-8"))
        if b["uid"] not in parts:
            say(f"{rel}: {b['uid']} is not among the picked books, not asked")
            continue
        record = pack_records.read_fields(Path(parts[b["uid"]]), b["uid"], ("uid", "native_id", "sections", "lang"))
        cut = list(annotations.chunks_of(codex, record).items())
        ask, counts, calls = ask_for(b["lang"]), {"asked": 0, "named": 0, "new": 0, "waits": 0}, []
        for ch in b["chunks"]:
            i = ch.get("index")
            if not isinstance(i, int) or i >= len(cut) or chunk_text_hash(cut[i][1]).hex() != ch.get("text_hash"):
                say(f"{rel}: chunk {i} is not the cut's own any more, not asked")
                continue
            items = {it["id"]: it for it in ch["items"]}
            pilot_objects.undo(ch["statements"], items)
            ch["objects"] = pilot_objects.resolve(cut[i][1], ch["statements"], items, ask=ask, calls=calls,
                                                  sentence=_sentence, parse=parse_json)
            for k, v in ch["objects"].items():
                counts[k] += v
        doc["books"][rel] = {"counts": counts, "calls": calls}
        redone.append(b)
        say(f"{rel}: {counts}")
    doc["report"] = pilot_objects.summary(redone)
    tmp = out / (OBJECTS_FILE + ".part")
    tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, out / OBJECTS_FILE)
    return doc


def form_again(out: Path, *, ask_for: Callable[[str], Callable[[list[dict]], Call]], constraints,
               card: list[dict] | None = None, say=print) -> dict:
    """THE FORM ASKED on a saved run (the operator, 2026-12-04, "Try the form
    as a measurement on the 8 chunks"; tools/measure/pilot_form.py): each
    statement the pick chose for, its sentence and its candidates, one call
    a statement; the script decides. Written to OUT/form.json with the
    report's section; the books stay as they were."""
    from tools.measure import pilot_form
    prompt = pilot_form.FORM + READS
    doc: dict = {"books": {}}
    for p in _book_paths(out):
        rel = str(p.relative_to(out))
        b = json.loads(p.read_text(encoding="utf-8"))
        ask, rows, calls = ask_for(b["lang"]), [], []
        for ch in b["chunks"]:
            items = {i["id"]: i for i in ch["items"]}
            for n, saved in enumerate(ch["statements"]):
                if not pilot_form.pickable(saved):
                    continue
                st = pilot_form.as_extracted(saved)
                subject, value = pilot_form.names(st, items)
                row = {"chunk": ch.get("index"), "n": n, "subject": subject, "value": value,
                       "relation": st["relation"], "pick": pilot_form.picked(saved)}
                rows.append(row)
                if not st.get("evidence_text"):
                    continue
                cands = pilot_form.candidates(st, items, constraints, CORE_PROPERTIES)
                got = ask([{"role": "system", "content": prompt},
                           {"role": "user", "content": json.dumps(
                               pilot_form.question(st, items, cands, constraints), ensure_ascii=False)}])
                calls.append({"s": got.seconds, "prompt": got.prompt_tokens, "generated": got.completion_tokens})
                row.update(asked=[c["pid"] for c in cands], form=pilot_form.decide(parse_json(got.text), cands))
        doc["books"][rel] = {"rows": rows, "calls": calls}
        say(f"{rel}: {sum(1 for r in rows if 'form' in r)} statement(s) asked in {len(calls)} call(s)")
    doc["report"] = pilot_form.summary(doc, card)
    tmp = out / (pilot_form.FORM_FILE + ".part")
    tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, out / pilot_form.FORM_FILE)
    return doc


def every_summary(out: Path) -> list[str]:
    """The report's section for `--second-reading --every`: what the reading
    said of each statement, by A's verdict, and what it cost."""
    path = out / EVERY_FILE
    if not path.is_file():
        return []
    doc = json.loads(path.read_text(encoding="utf-8"))
    words = ("yes", "no", "partly", "unread")
    by: dict[str, dict[str, int]] = {}
    for p in _book_paths(out):
        rel = str(p.relative_to(out))
        rows = (doc.get("books") or {}).get(rel) or []
        b = json.loads(p.read_text(encoding="utf-8"))
        for v, row in zip(_verdicts(out, rel, b), rows):
            if not row:
                continue
            c = by.setdefault((v or {}).get("verdict") or "not checked", dict.fromkeys(words, 0))
            c[row.get("reading") or "unread"] += 1
    calls = [c for cs in (doc.get("calls") or {}).values() for c in cs]
    cost = (f"{len(calls)} call(s), {sum(c['s'] for c in calls):,.0f} s, "
            f"{sum(c['prompt'] for c in calls):,} prompt and {sum(c['generated'] for c in calls):,} generated tokens.")
    lines = ["", "## Every statement read again", "", cost, "",
             "| A's verdict | yes | no | partly | unread |", "|---|---|---|---|---|"]
    lines += [f"| {k} | " + " | ".join(str(c[w]) for w in words) + " |" for k, c in sorted(by.items())]
    return lines


def flags_summary(out: Path) -> list[str]:
    """The report's section: statements flagged per flag, and what the
    second reading said of them — the error rate without checking everything."""
    path = out / FLAGS_FILE
    doc = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    t = doc.get("threshold") if doc else readback_threshold(out)
    kinds = ("hedge", "hedge_sentence", "wikidata", "lifetime", "readback")
    counts = {k: dict.fromkeys(("flagged", "yes", "no", "partly", "unread"), 0) for k in kinds}
    by_class: dict[str, int] = {}
    total = with_evidence = any_flag = 0
    for p in _book_paths(out):
        rows = (doc.get("books") or {}).get(str(p.relative_to(out))) or []
        sts = [st for ch in json.loads(p.read_text(encoding="utf-8"))["chunks"] for st in ch["statements"]]
        for i, st in enumerate(sts):
            if "flags" not in st:
                continue
            total += 1
            with_evidence += bool(st.get("evidence"))
            got = flagged(st, t)
            any_flag += bool(got)
            for h in (st["flags"].get("hedge") or []):
                by_class[h.split(":", 1)[0]] = by_class.get(h.split(":", 1)[0], 0) + 1
            reading = (rows[i] or {}).get("reading") if i < len(rows) and rows[i] else None
            for k in got:
                counts[k]["flagged"] += 1
                if reading:
                    counts[k][reading] += 1
    if not total:
        return []
    lines = ["", "## Potential errors", "",
             f"{total:,} statements, {with_evidence:,} with their evidence sentence; {any_flag:,} flagged. "
             + (f"Read-back threshold: cosine {t:.4f}, the run's own p{round(READBACK_QUANTILE * 100)}."
                if t is not None else "No read-back cosine."),
             "", "| flag | flagged | second reading: yes | no | partly | unread |", "|---|---|---|---|---|---|"]
    lines += [f"| {k} | {c['flagged']} | {c['yes']} | {c['no']} | {c['partly']} | {c['unread']} |"
              for k, c in counts.items()]
    if by_class:
        lines += ["", "Hedging words by class: "
                  + ", ".join(f"{k} {n}" for k, n in sorted(by_class.items(), key=lambda kv: -kv[1])) + "."]
    return lines


def design_summary(out: Path) -> list[str]:
    """9a–d, each with its effort (operator: "monitor the effort"): the
    cache's hits and seconds saved and its disk; one sense's agreement and
    the seconds it would save; the potential entities by level; the groups
    by subject. Writes OUT/potential.json and OUT/groups.json."""
    from tools.measure import pilot_entities as pe
    paths = _book_paths(out)
    if not paths:
        return []
    books = [json.loads(p.read_text(encoding="utf-8")) for p in paths]
    lines = ["", "## The design note's pieces, measured", ""]
    cached = [b["cache"] for b in books if b.get("cache")]
    if cached:
        hits, misses = sum(c["hits"] for c in cached), sum(c["misses"] for c in cached)
        summary = json.loads((out / "summary.json").read_text(encoding="utf-8")) if (out / "summary.json").is_file() else {}
        size = ((summary.get("cache") or {}).get("bytes"))
        lines.append(f"- (a) search cache: {hits:,} hits of {hits + misses:,} searches "
                     f"({hits / max(1, hits + misses):.0%}), {sum(c['saved_s'] for c in cached):,.0f} s saved"
                     + (f", {size / 1e6:.1f} MB on disk" if size else "") + ".")
    shadows = [ch["one_sense"] for b in books for ch in b["chunks"] if ch.get("one_sense")]
    if shadows:
        tot = {k: sum(s[k] for s in shadows) for k in ("known", "agree", "disagree", "would_link", "s_saved")}
        lines.append(f"- (b) one sense per book, in shadow: {tot['known']:,} mentions of a name the book had "
                     f"linked before; the earlier link agrees {tot['agree']:,}, disagrees {tot['disagree']:,}, "
                     f"would link {tot['would_link']:,} the model left unlinked; reusing it would save "
                     f"{tot['s_saved']:,.0f} s.")
    pot = pe.write_potential(out, paths)
    lines.append("- (c) potential entities: " + "; ".join(
        f"{lv} {c['entities']:,} ({c['mentions']:,} mentions)" for lv, c in pot["levels"].items())
        + f" — {pot['seconds']:.2f} s, {pot['bytes'] / 1e3:,.0f} kB ({pe.POTENTIAL_FILE}).")
    grp = pe.write_groups(out, paths)
    shared = sum(len(g["shared_entities"]) for g in grp["groups"])
    lines.append(f"- (d) groups by Gutenberg's subjects: {len(grp['groups'])} of two books or more, {shared:,} "
                 f"potential entities met in more than one book of a group; {len(grp['books_without_subjects'])} "
                 f"book(s) without recorded subjects — {grp['seconds']:.2f} s, {grp['bytes'] / 1e3:,.0f} kB "
                 f"({pe.GROUPS_FILE}).")
    return lines


# ---- the report ---------------------------------------------------------------

def _q(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    v = sorted(values)
    return v[min(len(v) - 1, round(p * (len(v) - 1)))]


def _share(rs: list[dict], key: str) -> str:
    """A's count over the statements it checked, or "—" where none was."""
    checked = sum(r["checked_a"] for r in rs)
    return f"{sum(r[key] for r in rs) / checked:.0%}" if checked else "—"


def report(out: Path) -> str:
    """The Markdown report: per language its books, chunks, items, links,
    statements and speed; then each book's first statements, readably."""
    rows, examples = [], []
    for path in sorted(out.glob("*/*.json")):
        b = json.loads(path.read_text(encoding="utf-8"))
        # a call entry of B's property search has no tokens, a refused one no
        # time (München, 2026-12-01 00:10Z: KeyError 'generated' at the report)
        per_chunk = [sum(c.get("s", 0.0) for c in ch["calls"]) + ch["search_s"] for ch in b["chunks"]]
        model = [c for ch in b["chunks"] for c in ch["calls"] if "generated" in c]
        gen = sum(c["generated"] for c in model)
        gen_s = sum(c.get("s", 0.0) for c in model)
        items = [i for ch in b["chunks"] for i in ch["items"]]
        sts = [s for ch in b["chunks"] for s in ch["statements"]]
        vs = _verdicts(out, str(path.relative_to(out)), b)
        verdict_at = {id(st): v for st, v in zip(sts, vs)}
        news = [new_items(ch, [verdict_at.get(id(st)) for st in ch["statements"]]) for ch in b["chunks"]]
        rows.append({"lang": b["lang"], "model": b["model"], "uid": b["uid"], "chunks": len(b["chunks"]),
                     "new_items": sum(n[0] for n in news), "new_st": sum(n[1] for n in news),
                     "kept_a": sum(1 for v in vs if v and v["verdict"] == "ok"),
                     "dropped_a": sum(1 for v in vs if v and v["verdict"] == "dropped"),
                     "checked_a": sum(1 for v in vs if v),
                     "chunks_total": b.get("chunks_total", len(b["chunks"])),
                     "items": len(items), "linked": sum(1 for i in items if i["qid"]),
                     "statements": len(sts), "known_pid": sum(1 for s in sts if s["property_known"]),
                     "by_label": sum(1 for s in sts if s.get("property_known_by") == "by label"),
                     "s": b["seconds"], "per_chunk": per_chunk, "tok_s": gen / gen_s if gen_s else 0.0})
        for ch in b["chunks"]:
            names = {i["id"]: (i["surface"], i["qid"]) for i in ch["items"]}
            for s in ch["statements"][:2]:
                obj = names.get(s.get("object"), (s.get("value"), None))
                subj = names[s["subject"]]
                v = verdict_at.get(id(s))
                mark = (f" [dropped by A: {v['why'][0]}]" if v and v["verdict"] == "dropped" and v["why"] else "")
                examples.append(f"- {b['lang']} {b['uid']}: {subj[0]} ({subj[1] or '—'}) — "
                                f"{s.get('property_label') or s.get('relation') or '—'}"
                                + (f" ({s['property']})" if s.get("property") else " (a new relationship)")
                                + f" — {obj[0]} ({obj[1] or '—'}){mark}")
            if len([e for e in examples if f" {b['uid']}:" in e]) >= 6:
                break
    read, total = sum(r["chunks"] for r in rows), sum(r["chunks_total"] for r in rows)
    lines = ["# gutenberg-data pilot", "",
             f"Chunks read: {read:,} of the books' {total:,}"
             + (" (each book read in part, its chunks spread evenly from first to last)" if read < total else "")
             + ".", "",
             "| lang | model | books | chunks | items | linked | statements | property id and label | property by label | kept by A | dropped by A | new items (statements) | s/chunk median | p90 | gen tok/s |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for lang in LANGS:
        rs = [r for r in rows if r["lang"] == lang]
        if not rs:
            continue
        pc = [x for r in rs for x in r["per_chunk"]]
        items, sts = sum(r["items"] for r in rs), sum(r["statements"] for r in rs)
        lines.append(f"| {lang} | {rs[0]['model']} | {len(rs)} | {sum(r['chunks'] for r in rs)} | {items} | "
                     f"{sum(r['linked'] for r in rs) / items:.0%} | {sts} | "
                     f"{(sum(r['known_pid'] for r in rs) / sts) if sts else 0:.0%} | "
                     f"{(sum(r['by_label'] for r in rs) / sts) if sts else 0:.0%} | "
                     f"{_share(rs, 'kept_a')} | {_share(rs, 'dropped_a')} | "
                     f"{sum(r['new_items'] for r in rs)} ({sum(r['new_st'] for r in rs)}) | "
                     f"{statistics.median(pc) if pc else 0:.1f} | {_q(pc, 0.9):.1f} | "
                     f"{statistics.mean(r['tok_s'] for r in rs):.0f} |" if items else
                     f"| {lang} | {rs[0]['model']} | {len(rs)} | {sum(r['chunks'] for r in rs)} | 0 | — | {sts} | — | — | — | — | — | — | — | — |")
    phrases: dict[str, int] = {}
    for path in sorted(out.glob("*/*.json")):
        b = json.loads(path.read_text(encoding="utf-8"))
        for ch in b["chunks"]:
            for st in ch["statements"]:
                if st.get("new_relationship"):
                    phrases[st["relation"].casefold()] = phrases.get(st["relation"].casefold(), 0) + 1
    if phrases:
        top = sorted(phrases.items(), key=lambda kv: (-kv[1], kv[0]))[:30]
        lines += ["", f"## New relationships: {sum(phrases.values())} in {len(phrases)} phrases (most frequent)", "",
                  *[f"- {ph} — {n}" for ph, n in top]]
    sts_all = [st for p in _book_paths(out) for ch in json.loads(p.read_text(encoding="utf-8"))["chunks"]
               for st in ch["statements"]]
    n_desc = sum(1 for st in sts_all if st.get("descriptive"))
    if n_desc:
        lines += ["", f"Descriptive statements (a verb of having or being, both ends unlinked, no date): "
                      f"{n_desc:,} of {len(sts_all):,}, kept with their evidence and counted apart from facts."]
    lines += flags_summary(out)
    lines += every_summary(out)
    from tools.measure import pilot_implied, pilot_types
    books_all = [json.loads(p.read_text(encoding="utf-8")) for p in _book_paths(out)]
    chs = [ch for b in books_all for ch in b["chunks"]]
    lit = {k: sum((ch.get("literals") or {}).get(k, 0) for ch in chs) for k in ("not_in_passage", "quoted", "dropped")}
    if any("period_removed" in ch for ch in chs):
        lines += ["", "## Before the pick, and the literals", "",
                  f"Candidates removed: {sum(ch.get('period_removed') or 0 for ch in chs):,} out of the period, "
                  f"{sum(ch.get('type_removed') or 0 for ch in chs):,} of another kind. "
                  f"Literals not in the passage: {lit['not_in_passage']:,}, of them quoted when asked again "
                  f"{lit['quoted']:,}, dropped {lit['dropped']:,}. Years given as items, made time values: "
                  f"{sum(ch.get('dates_as_values') or 0 for ch in chs):,}. Literals holding an item id: "
                  f"{sum(ch.get('ids_in_values') or 0 for ch in chs):,}."]
        iw = {k: sum((ch.get("item_when") or {}).get(k, 0) for ch in chs)
              for k in ("given", "kept", "not_in_passage", "no_year")}
        by = {"a statement's date": 0, "the item's own year": 0, "ordering only": 0}
        for ch in chs:
            for it in ch.get("items") or []:
                per = it.get("period") or {}
                if per:
                    by["ordering only" if not per.get("removes") else
                       "the item's own year" if per.get("source") == "the item's year in the passage"
                       else "a statement's date"] += 1
        lines += ["", "Dates that remove (A + B): " + ", ".join(f"{k} {n:,}" for k, n in by.items())
                  + f". Items' own years given {iw['given']:,}: kept {iw['kept']:,}, not in the passage "
                    f"{iw['not_in_passage']:,}, stating no year {iw['no_year']:,}."]
        judged: dict[str, int] = {}
        for ch in chs:
            for it in ch.get("items") or []:
                src = str((it.get("period") or {}).get("source") or "")
                if src:
                    k = ("relative" if "relative:" in src else "the narrative clock" if "narrative clock" in src
                         else src)
                    judged[k] = judged.get(k, 0) + 1
        if judged:
            lines += ["", "Items judged by the date of: " + ", ".join(
                f"{k} {n:,}" for k, n in sorted(judged.items(), key=lambda kv: -kv[1])) + "."]
    lines += pilot_types.summary(books_all)
    from tools.measure import pilot_props
    lines += pilot_props.summary(books_all)
    from tools.measure import pilot_objects
    lines += pilot_objects.summary(books_all)
    from tools.measure import pilot_lookup
    lines += pilot_lookup.summary(books_all)
    lines += pilot_implied.summary(books_all)
    lines += design_summary(out)
    lines += ["", "## Examples", "", *examples]
    text = "\n".join(lines) + "\n"
    (out / "report.md").write_text(text, encoding="utf-8")
    return text


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--collection", default="gutenberg")
    # the CLI's own root (`node_create._default_root`: <LOUISE_ROOT>/collections), never a
    # path of our own: on the node it is /data/collections (München, 2026-12-01)
    p.add_argument("--root", type=Path, default=None)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--langs", default=",".join(LANGS))
    p.add_argument("--max-chunks", type=int, default=None, metavar="N",
                   help="read N chunks of each book, spread evenly from first to last (default: the whole book)")
    p.add_argument("--report", action="store_true", help="write report.md from the books written, and stop")
    p.add_argument("--method", choices=("a", "b"), default="a",
                   help="a: the property written by the model, checked (A); b: picked from a candidate list "
                        "of wikidata's properties, then checked (A+B)")
    p.add_argument("--books", default=None, help="these book uids alone (comma-separated), among the picked ones")
    p.add_argument("--runs-of", type=int, default=1, metavar="K",
                   help="with --max-chunks: read the chunks as runs of K consecutive ones, so a chunk's previous "
                        "one is read before it (the pronoun context needs it)")
    p.add_argument("--cache", type=Path, default=None, metavar="PATH",
                   help="the search cache's file (default: the fast cache, else OUT/search-cache.sqlite); "
                        "share it between runs on the same node state")
    p.add_argument("--no-cache", action="store_true", help="every search asked afresh")
    p.add_argument("--merged", action="store_true",
                   help="b only: the link and the pick in one call a chunk (the operator's 8, measured against "
                        "the same run without it)")
    p.add_argument("--second-reading", action="store_true",
                   help="read the flagged statements of --out's books again (5d): OUT/flags.json, then the report")
    p.add_argument("--every", action="store_true",
                   help="with --second-reading: EVERY statement with its evidence, to OUT/reading-every.json")
    p.add_argument("--no-context", action="store_true",
                   help="no previous-chunk items with a passage: the pronoun measurement's baseline")
    p.add_argument("--rescore", type=Path, default=None, metavar="RUN",
                   help="A on RUN's saved books (no model call): RUN/constraints.json, and stop")
    p.add_argument("--rehedge", type=Path, default=None, metavar="RUN",
                   help="RUN's hedge flags split by ConText's scope, with its second reading (no model call): "
                        "RUN/rehedge.json, and stop")
    p.add_argument("--implied", type=Path, default=None, metavar="RUN",
                   help="where RUN's implied kinds went (no model call), and stop")
    p.add_argument("--chunks", default=None, metavar="I,J,…",
                   help="these chunk indexes of each book alone (with --books: the problem chunks), in place "
                        "of --max-chunks")
    p.add_argument("--context-from", type=Path, default=None, metavar="RUN",
                   help="a chunk whose previous one is not read takes RUN's previous chunk's items as its "
                        "context, so it reads as it did in RUN")
    p.add_argument("--tail-in-system", action="store_true",
                   help="the core properties in the system message (the prompt cache's variant, 1faf1b61), "
                        "not after the passage")
    p.add_argument("--objects-again", action="store_true",
                   help="ask the unlinked-objects step again on --out's saved books (no extraction): "
                        "OUT/objects-again.json, and stop")
    p.add_argument("--form", action="store_true",
                   help="ask the property pick as a form decided by a script on --out's saved books (no "
                        "extraction, the books unchanged): OUT/form.json, scored on --scorecard, and stop")
    p.add_argument("--scorecard", type=Path, default=None, metavar="FILE",
                   help="with --form: the hand-checked statements (default tools/measure/gdata_scorecard.json)")
    p.add_argument("--model", default=None, metavar="NAME",
                   help="every chat call to this model in place of the language's (the decided table), e.g. "
                        "louise-chat-qwen4-35b-a3b; give the run its own --out and --compare it with the other")
    p.add_argument("--seed", default=SEED,
                   help="another pick of the books (default the pilot's own); the blind test uses a new one")
    p.add_argument("--exclude", default="", metavar="UID,…",
                   help="never pick these books (the blind test: the books the fixes were tuned on)")
    p.add_argument("--all-roles", action="store_true",
                   help="read every chunk, title pages, contents and chapter summaries too (before 2026-12-07)")
    p.add_argument("--compare", type=Path, default=None, metavar="BEFORE",
                   help="compare --out's books with BEFORE's, the same books and chunks: OUT/compare.md, and stop")
    a = p.parse_args(argv)
    from app.node.node_create import _default_root
    root = a.root or _default_root()
    if a.rescore is not None:
        doc = rescore(a.rescore, _checker(root))
        print(f"{len(doc['books'])} book(s) rescored: {a.rescore / CONSTRAINTS_FILE}")
        return 0
    if a.rehedge is not None:
        from tools.measure import pilot_context
        print("\n".join(pilot_context.rehedge_lines(pilot_context.rehedge(a.rehedge))))
        return 0
    if a.implied is not None:
        from tools.measure import pilot_implied
        print("\n".join(pilot_implied.summary([json.loads(p.read_text(encoding="utf-8"))
                                               for p in _book_paths(a.implied)])))
        return 0
    if a.compare is not None:
        print(compare(a.compare, a.out))
        return 0
    if a.report:
        print(report(a.out))
        return 0
    current: dict = {}

    def ask_for(lang: str):
        model = model_for(lang, override=a.model)
        if current.get("model") != model:
            _load(model)
            current.update(model=model, ask=_chat(model))
        return current["ask"]
    if a.second_reading:
        second_reading(a.out, ask_for=ask_for, every=a.every)
        print(report(a.out))
        return 0
    if a.objects_again:
        print("\n".join(objects_again(a.out, root, a.collection, ask_for=ask_for)["report"]))
        return 0
    if a.form:
        from tools.measure import pilot_form
        print("\n".join(form_again(a.out, ask_for=ask_for, constraints=_checker(root),
                                   card=pilot_form.load_card(a.scorecard))["report"]))
        return 0
    run(root, a.collection, a.out, langs=[x for x in a.langs.split(",") if x], cap=a.max_chunks,
        method=a.method, only=[x for x in (a.books or "").split(",") if x] or None,
        runs_of=max(1, a.runs_of), context=not a.no_context, merged=a.merged, cache=a.cache,
        use_cache=not a.no_cache,
        chunks=[int(x) for x in a.chunks.split(",") if x.strip()] if a.chunks else None,
        context_from=a.context_from, tail_in_system=a.tail_in_system, model=a.model, seed=a.seed,
        exclude=[x for x in a.exclude.split(",") if x.strip()], all_roles=a.all_roles)
    print(report(a.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
