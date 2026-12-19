"""PROPOSED FOLLOW-UP QUESTIONS, AND THEIR SEARCHES MADE AHEAD
(docs/notes/hands-free-voice.md §6b, Decision 6, and §10.2; operator,
2026-12-09: "A", Q1 A, Q2 A).

THE SUGGESTIONS. When an answer's TEXT ends (Q2 A: in hands-free they are
ready for the reading's last sentence), the page asks for two or three
further questions the reader may want next (`suggest`): one call to the
mode's chat model, at `Level.CHAT` inside the question's claim, thinking
off, bounded at TIMEOUT_S. Each is written to stand alone (it names its
subject), in the answer's language. They are asked as JSON through the
OpenAI `response_format` (`json_schema`), which LocalAI hands to llama.cpp's
grammar-constrained decoding; a server that ignores it still gets the same
instruction in words, and a plain list is read too. CHECKED (`check`): two
or three, each 8–200 characters, one line, distinct, none the question
itself — otherwise none is shown, and the log says why. They are the
MODEL'S (the page marks them "suggested by the model"): not a fact of any
collection, never held, never shared.

THE PRE-RUNS. For each suggestion shown, the page starts a relay job of the
kind `ahead` (app/surfaces/web.py `_relay_ahead`), which searches it before anyone
asks (`run`):
  - one pre-run at a time for the node, first come first served (`_line`);
  - each STARTS only while nothing holds the card for a person
    (`dispatch.person_busy`, the phrases' own rule), checked again right
    before it starts;
  - it runs inside `dispatch.ahead()`: every model call declares
    Level.AHEAD and holds no claim, and its search is no person's
    (`dispatch.searching`), so a person's question goes first at every
    gate and nothing stands aside for it;
  - its result is kept as any search's, under its own id (web.keep_search,
    SEARCH_TTL_S) for the reader it was made for;
  - cancelled by the same reader's next search or answer (`cancel_for`,
    on the node, whatever the page sends), by Abort, by the page leaving,
    and dropped if not started within START_MAX_S.

THE PICK (a tap, or a number said in hands-free) asks the suggestion with
`reuse` (`picked`): a finished pre-run is shown at once, with no search; a
running one is PROMOTED — its steps not yet begun run at the person's own
levels and hold the claim — and waited for; one not started, cancelled or
failed is searched fresh. A typed question never reuses, even letter for
letter the same.

COUNTED (Decision 6's measure, `Tally`): one line per answer's suggestions
("followups: made 3, pre-run 2 (card 26.1 s), cancelled 1") and one per pick
("followups: pick reused, saved 12.8 s" | "waited 4.1 s" | "fresh (why)").
The query log keeps one `ask-suggested` row per answer's suggestions and one
`ask-pick` row per pick; a pre-run's own search is logged as `ask-ahead`, so
`fusion_calibration --from-query-log` (search, ask) never takes a model's
question for a person's.

The standard, named (CLAUDE.md, "do not reinvent the wheel"): suggested
follow-ups are the "related questions" of answer engines, and the pre-run is
speculative prefetching (a browser's `<link rel=prefetch>`, the HTML
standard's prefetch hint: fetched at idle priority, used only if asked).
"""
from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field

#: the bound of the suggestions' call: it runs once the answer is written,
#: beside the reading's first sentences. 60 s, not 15 (2026-12-10): the
#: page waits for it off the answer's path, and 15 s gave none to a long
#: Italian answer while OmniVoice spoke it on the same card (the 35B chat
#: and the TTS sharing the B70, by the node's samples of that minute; the
#: web log's line lost to a deploy, so likely, not confirmed). Each call
#: is now traced for an admin (web.ask_suggest, kind "followups") with its
#: `ms`, so the bound is revisited against the measured times
TIMEOUT_S = 60.0
#: room for three short questions in JSON
MAX_TOKENS = 300
#: the answer as the call reads it, at most: its end says what was left open
ANSWER_CHARS = 6000
QUESTION_CHARS = 1000
#: what is shown: 2–3 questions of 8–200 characters
MIN_N, MAX_N = 2, 3
MIN_CHARS, MAX_CHARS = 8, 200

#: a pre-run not started within this long is dropped (the note's 10 min)
START_MAX_S = 600.0
#: how often a waiting pre-run looks again whether the card is free
POLL_S = 0.5

SYSTEM = (
    "You propose what a reader may want to ask NEXT, after a question and "
    "its answer. Write 2 or 3 short questions, each one sentence, each "
    "different from the question asked and from each other, each about "
    "something the answer names or leaves open. Each question must be "
    "understood WITHOUT the conversation: name its subject, never 'he', "
    "'it', 'this law'. Never answer them. "
    'Reply with ONLY JSON: {"questions": ["...", "..."]}. /no_think')

#: OpenAI's structured output, which LocalAI turns into a llama.cpp grammar
RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "followups",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {"questions": {"type": "array", "items": {"type": "string"},
                                         "minItems": MIN_N, "maxItems": MAX_N}},
            "required": ["questions"],
            "additionalProperties": False,
        },
    },
}


@dataclass(frozen=True)
class Suggested:
    """What the page shows: `questions` (empty: none), `by` — "the chat model"
    or "none: <why>" — and the call's `ms`."""
    questions: tuple[str, ...]
    by: str
    ms: float = 0.0

    def as_dict(self) -> dict:
        return {"suggestions": list(self.questions), "by": self.by, "ms": round(self.ms, 1)}


def _say(level: str, msg: str) -> None:
    # never the questions' words: the query log keeps them, where they belong
    print(f"{time.strftime('%H:%M:%S')} [web {level}:ask] followups: {msg}", flush=True)


def _language(lang: str | None) -> str:
    from ..engines import llm
    if lang and re.fullmatch(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})?", lang):
        return llm.language_phrase(lang.split("-")[0])
    return "the language of the answer"


def _messages(question: str, answer: str, lang: str | None) -> list[dict]:
    return [{"role": "system", "content": SYSTEM},
            {"role": "user", "content":
                f"Question: {question.strip()[:QUESTION_CHARS]}\n\n"
                f"Answer: {answer.strip()[-ANSWER_CHARS:]}\n\n"
                f"Write the questions in {_language(lang)}."}]


_LIST_ITEM = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s*(.+?)\s*$")


def parse(text: str) -> list[str] | None:
    """The questions in the model's reply: its JSON object's `questions`, a
    bare JSON array, or a plain list of lines; None when none reads."""
    from ..engines import llm
    obj = llm._last_json_object(text or "")
    if isinstance(obj, dict) and isinstance(obj.get("questions"), list):
        return [q for q in obj["questions"] if isinstance(q, str)]
    stripped = (text or "").strip()
    i, j = stripped.find("["), stripped.rfind("]")
    if 0 <= i < j:
        try:
            got = json.loads(stripped[i:j + 1])
        except ValueError:
            got = None
        if isinstance(got, list) and all(isinstance(q, str) for q in got):
            return got
    lines = [m.group(1) for m in map(_LIST_ITEM.match, stripped.splitlines()) if m]
    return lines or None


def _same(a: str, b: str) -> bool:
    def norm(s: str) -> str:
        return re.sub(r"[\W_]+", " ", s.casefold()).strip()
    return norm(a) == norm(b)


def check(questions: list[str] | None, asked: str) -> tuple[tuple[str, ...], str | None]:
    """The questions as shown, or () and why not."""
    if not questions:
        return (), "no list in the reply"
    out: list[str] = []
    for q in questions:
        q = " ".join(str(q).split())
        if not (MIN_CHARS <= len(q) <= MAX_CHARS):
            return (), f"a question of {len(q)} characters"
        if _same(q, asked):
            return (), "a question is the one asked"
        if any(_same(q, o) for o in out):
            return (), "two questions are the same"
        out.append(q)
    if not (MIN_N <= len(out) <= MAX_N):
        return (), f"{len(out)} questions"
    return tuple(out), None


def suggest(question: str, answer: str, lang: str | None = None) -> Suggested:
    """Two or three further questions for this answer, or none and why. One
    chat call at Level.CHAT; never raises."""
    import httpx

    from ..store import config
    from ..engines import llm
    from ..rage.dispatch import Level
    if not answer.strip():
        return Suggested((), "none: no answer")
    t0 = time.monotonic()
    fields = {"response_format": RESPONSE_FORMAT} if config.CHAT_API == "openai" else None
    try:
        reply = llm.chat_reply(_messages(question, answer, lang), temperature=0.0,
                               max_tokens=MAX_TOKENS, num_ctx=8192, level=Level.CHAT,
                               timeout=TIMEOUT_S, fields=fields)
        text = reply.text
    except httpx.TimeoutException:
        return _none("the chat model did not answer in time", t0)
    except Exception as e:   # noqa: BLE001 — a suggestion never fails an answer
        return _none(f"the chat model did not answer ({type(e).__name__})", t0)
    shown, why = check(parse(text), question)
    ms = (time.monotonic() - t0) * 1000.0
    if why is not None:
        return _none(f"the reply could not be shown: {why}", t0)
    _say("info", f"{len(shown)} suggested in {ms:,.0f} ms")
    return Suggested(shown, "the chat model", ms)


def _none(why: str, t0: float) -> Suggested:
    ms = (time.monotonic() - t0) * 1000.0
    _say("info", f"none ({why}) after {ms:,.0f} ms")
    return Suggested((), f"none: {why}", ms)


# ---- the node's own: a law named without its year (operator, 2026-12-11, A) ----
#
# "legge 104" pins every held act numbered 104, newest first (app/refs/
# normattiva.py `bare_citations`), "plus a follow up question (if enabled)
# 'did you mean another year?'". The NODE asks it, not the model: shown
# first, marked so (`node` in /ask/suggest's answer), the model's after it
# cut to keep three in all (the three numbers hands-free says).

#: the form as a reader writes it, for the URN's type token
_FORM = {"legge": "legge", "legge.costituzionale": "legge costituzionale",
         "decreto.legislativo": "d.lgs.", "decreto.legge": "d.l.",
         "decreto.del.presidente.della.repubblica": "d.P.R.",
         "decreto.del.presidente.del.consiglio.dei.ministri": "d.P.C.M.",
         "regio.decreto": "r.d.", "regio.decreto.legge": "r.d.l."}
YEAR_ASKED: dict[str, str] = {
    "it": "Intendevi {act} di un altro anno?",
    "en": "Did you mean {act} of another year?",
    "fr": "Vouliez-vous dire {act} d'une autre année ?",
    "de": "Meinten Sie {act} aus einem anderen Jahr?",
    "es": "¿Querías decir {act} de otro año?",
}


def year_question(question: str, lang: str | None) -> str | None:
    """"Did you mean legge n. 104 of another year?" where the question names
    an Italian act by its number without a year; None otherwise."""
    from ..refs import normattiva
    bare = normattiva.bare_citations(normattiva.spoken_digits(question or ""))
    if not bare:
        return None
    c = bare[0]
    act = f"{_FORM.get(c['tipo'], c['tipo'].replace('.', ' '))} n. {c['numero']}"
    if (lang or "").split("-")[0].lower() == "it":
        act = ("la " if c["tipo"].startswith("legge") else "il ") + act
    return YEAR_ASKED.get((lang or "").split("-")[0].lower(), YEAR_ASKED["en"]).format(act=act)


def with_node_questions(question: str, got: Suggested, lang: str | None) -> tuple[list[str], int]:
    """The questions shown — the node's first, then the model's, three at
    most — and how many are the node's."""
    year = year_question(question, lang)
    if year is None:
        return list(got.questions), 0
    return [year] + [q for q in got.questions if not _same(q, year)][:MAX_N - 1], 1


# ---- spoken, in hands-free -------------------------------------------------

#: the offer read after the answer, in the five languages the pick is heard
#: in (app/ask/voice_wake.py PICKS): its lead and the numbers, said as words
SPOKEN: dict[str, tuple[str, tuple[str, str, str]]] = {
    "it": ("Vuoi sapere anche", ("uno", "due", "tre")),
    "en": ("Would you also like to know", ("one", "two", "three")),
    "fr": ("Voulez-vous savoir aussi", ("un", "deux", "trois")),
    "de": ("Möchten Sie auch wissen", ("eins", "zwei", "drei")),
    "es": ("¿Quieres saber también", ("uno", "dos", "tres")),
}


def spoken(questions: tuple[str, ...] | list[str], lang: str | None) -> str | None:
    """The one sentence hands-free reads after the answer ("Vuoi sapere
    anche: uno, …; due, …?"), or None where the answer's language is not
    one of SPOKEN's — the suggestions are then shown only."""
    said = SPOKEN.get((lang or "").split("-")[0].lower())
    if said is None or not questions:
        return None
    lead, numbers = said
    parts = [f"{n}, {q.strip().rstrip('?¿ ').lstrip('¿')}" for n, q in zip(numbers, questions)]
    return f"{lead}: " + "; ".join(parts) + "?"


# ---- picked N of M this week ----------------------------------------------

WEEK_S = 7 * 86400


def _first_id_since(con, ts: int) -> int | None:
    """The first query-log row at or after `ts`, found on the rowid alone (the
    log has no index on ts; ids and times both grow) — O(log n) seeks, never a
    scan of the log."""
    row = con.execute("SELECT min(id), max(id) FROM query_log").fetchone()
    if not row or row[0] is None:
        return None
    lo, hi = int(row[0]), int(row[1])
    last = con.execute("SELECT ts FROM query_log WHERE id = ?", (hi,)).fetchone()
    if last is None or (last[0] or 0) < ts:
        return None
    # the least id whose first row at or after it is at or after `ts`
    while lo < hi:
        mid = (lo + hi) // 2
        got = con.execute("SELECT ts FROM query_log WHERE id >= ? ORDER BY id LIMIT 1",
                          (mid,)).fetchone()
        if got is not None and (got[0] or 0) >= ts:
            hi = mid
        else:
            lo = mid + 1
    return lo


def week(con, now: float | None = None) -> dict:
    """`{picked, made}` on this node over the last seven days: the suggestions
    made (the `ask-suggested` rows' counts) and the picks (`ask-pick` rows),
    read from the week's rows only (`_first_id_since`)."""
    since = _first_id_since(con, int((now if now is not None else time.time()) - WEEK_S))
    if since is None:
        return {"picked": 0, "made": 0}
    made, picked = con.execute(
        "SELECT coalesce(sum(CASE WHEN endpoint = 'ask-suggested' THEN n_results END), 0), "
        "coalesce(sum(endpoint = 'ask-pick'), 0) FROM query_log WHERE id >= ?",
        (since,)).fetchone()
    return {"picked": int(picked or 0), "made": int(made or 0)}


# ---- the pre-runs ----------------------------------------------------------

@dataclass
class _Run:
    """One pre-run, by its relay job's id."""
    job_id: str
    owner: str | None
    queued: float = field(default_factory=time.monotonic)
    started: float | None = None
    ended: float | None = None
    search_ms: float = 0.0
    handle: object | None = None          # its dispatch.Ahead once started


_line = threading.Condition()
_waiting: list[str] = []                  # job ids, first come first served
_runs: dict[str, _Run] = {}
_running: list[str] = []                  # the one running, or none
#: a run's record is kept this long after it ended, for the pick that asks
KEEP_S = 600.0


class NotStarted(Exception):
    """A pre-run not started within START_MAX_S: dropped, not failed."""


def run(job, work) -> dict:
    """`work()` — the pre-run's search — once it is this job's turn and the
    card is free of any person (module docstring), inside `dispatch.ahead()`.
    Returns what `work` returns. The wait honours the job's cancellation
    (`cancel.checkpoint`) and ends at START_MAX_S."""
    from . import cancel
    from ..rage import dispatch
    r = _Run(job.id, job.owner)
    with _line:
        _forget_old()
        _runs[job.id] = r
        _waiting.append(job.id)
    try:
        while True:
            cancel.checkpoint()
            with _line:
                mine = not _running and _waiting and _waiting[0] == job.id
            # checked again right before it starts: nothing of a person's
            busy = dispatch.person_busy() if mine else "another pre-run first"
            with _line:
                if mine and busy is None and not _running and _waiting and _waiting[0] == job.id:
                    _waiting.pop(0)
                    _running.append(job.id)
                    # the handle before the start is seen: a pick that finds
                    # it running can always promote it
                    r.handle = dispatch.Ahead()
                    r.started = time.monotonic()
                    break
                if time.monotonic() - r.queued >= START_MAX_S:
                    raise NotStarted(f"not started within {START_MAX_S / 60:.0f} min ({busy})")
                _line.wait(POLL_S)
        with dispatch.ahead(r.handle):
            out = work()
        r.search_ms = (time.monotonic() - r.started) * 1000.0
        tally_of(job.owner).prerun(r.search_ms)
        return out
    finally:
        with _line:
            if job.id in _waiting:
                _waiting.remove(job.id)
            if job.id in _running:
                _running.remove(job.id)
            r.ended = time.monotonic()
            _line.notify_all()


def _forget_old() -> None:
    """Records of runs ended over KEEP_S ago. Caller holds _line."""
    now = time.monotonic()
    for jid in [j for j, r in _runs.items() if r.ended is not None and now - r.ended > KEEP_S]:
        _runs.pop(jid, None)


def state_of(job_id: str | None) -> str:
    """"queued" | "running" | "ended" | "unknown" for a pre-run."""
    with _line:
        r = _runs.get(job_id or "")
        if r is None:
            return "unknown"
        if r.ended is not None:
            return "ended"
        return "running" if r.started is not None else "queued"


def promote(job_id: str) -> bool:
    """A PERSON PICKED IT: its steps not yet begun run at the person's levels,
    holding the claim (`dispatch.Ahead.promote`). False when it has not
    started (it is then searched fresh)."""
    with _line:
        r = _runs.get(job_id)
        h = r.handle if r is not None else None
    if h is None:
        return False
    h.promote()
    return True


def search_ms(job_id: str) -> float:
    with _line:
        r = _runs.get(job_id)
        return r.search_ms if r is not None else 0.0


def cancel_for(owner: str | None, keep: str | None = None) -> int:
    """THE READER ASKED AGAIN: every pre-run of `owner` still running or
    waiting is cancelled, but `keep` (the one picked). Closes the owner's
    tally (its one line). Returns how many were cancelled."""
    from . import relay
    n = 0
    for job in relay.jobs_of(owner, "ahead"):
        if job.id != keep and relay.cancel_job(job.id, owner, "the reader asked another question"):
            n += 1
    with _tally_lock:
        t = _tallies.get(owner)
        if t is not None:
            t.cancelled += n
    close(owner)
    return n


# ---- counted ---------------------------------------------------------------

@dataclass
class Tally:
    """One answer's suggestions, for its one line."""
    made: int = 0
    preruns: int = 0
    card_s: float = 0.0
    cancelled: int = 0

    def prerun(self, ms: float) -> None:
        self.preruns += 1
        self.card_s += ms / 1000.0


_tallies: dict[str | None, Tally] = {}
_tally_lock = threading.Lock()


def tally_of(owner: str | None) -> Tally:
    with _tally_lock:
        return _tallies.setdefault(owner, Tally())


def opened(owner: str | None, made: int) -> None:
    """An answer's suggestions shown: the owner's earlier tally is said and a
    new one begins."""
    close(owner)
    if made:
        with _tally_lock:
            _tallies[owner] = Tally(made=made)


def close(owner: str | None) -> str | None:
    """The owner's tally said, once, and forgotten; the line, or None."""
    with _tally_lock:
        t = _tallies.pop(owner, None)
    if t is None or not t.made:
        return None
    line = (f"made {t.made}, pre-run {t.preruns} (card {t.card_s:.1f} s), "
            f"cancelled {t.cancelled}")
    _say("info", line)
    return line


def said_pick(how: str, seconds: float = 0.0, why: str = "") -> str:
    """The pick's one line: reused (and the search time it saved), waited
    (and how long), or fresh (and why)."""
    line = ("pick reused, saved " + f"{seconds:.1f} s" if how == "reused"
            else f"pick waited {seconds:.1f} s" if how == "waited"
            else f"pick fresh ({why})")
    _say("info", line)
    return line


def reset() -> None:
    """Tests: every pre-run and tally forgotten."""
    with _line:
        _waiting.clear()
        _running.clear()
        _runs.clear()
        _line.notify_all()
    with _tally_lock:
        _tallies.clear()
