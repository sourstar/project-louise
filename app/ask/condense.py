"""THE FOLLOW-UP, STANDING ALONE (docs/notes/hands-free-voice.md §6, Decision
4A, and §10.1; operator, 2026-12-09: "A").

"And his brother?" needs the conversation before it, for the search as much
as for the answer. The search is made on ONE line of text, so before it
runs the last question is rewritten, by the mode's chat model, into one
that stands alone ("Who was Napoleon's brother?"), in its own language.
The answer still sees the conversation (app/surfaces/api.py `_build_answer` keeps
the turns), and its sources turn asks the standalone question, so it stays
right even where the prompt must drop the turns to fit.

The standard step, named (CLAUDE.md, "do not reinvent the wheel"): the
"condense question" step of LangChain's ConversationalRetrievalChain
(`CONDENSE_QUESTION_PROMPT`: "Given the following conversation and a follow
up question, rephrase the follow up question to be a standalone question,
in its original language"), with its rule that a question already standing
alone comes back unchanged.

BOUNDED AND NEVER FATAL: one call, at `Level.TRANSLATE` — the lowest of a
question's steps, as the first of them — bounded at `TIMEOUT_S`, thinking
off. No conversation (no earlier question): no call. No answer in time, a
busy gate, a refusal, a rewrite that does not read as one question: the
reader's own words are searched, and the result says why
(`Standalone.by`). A question of HERE, asked from a place, is never searched
bare: where the rewrite failed or changed nothing, the place's name goes
beside the words (`placed`; operator, 2026-12-26: "what happened here?" was
searched literally and answered with a film of that title). What was searched is shown wherever it differs from the
words asked (`mark`, `_ask_results.html`): a rewrite can drift, and the
reader sees it.

Not remembered: a conversation is the reader's own, and the same words
after another answer mean another question.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass

#: the bound of the call: it sits before the search, on a person's wait
TIMEOUT_S = 8.0
#: room for the JSON and a short thought where a model thinks anyway
MAX_TOKENS = 200
#: the conversation's last messages read (app/surfaces/api.py HISTORY_TURNS: as many
#: as the answer keeps)
TURNS = 6
#: each earlier message, at most, as the rewrite reads it: what a follow-up
#: points at is named near the start of an answer
TURN_CHARS = 2000

SYSTEM = (
    "You rewrite the LAST question of a conversation so that it can be "
    "understood without the conversation. Replace what it refers back to "
    "(he, she, it, they, that, this law, his brother, the second one) with "
    "what the conversation says it is. A question of a place (here, there, "
    "this place, around me, on the right, ahead) is asked where the user says "
    "they are: put that place's name in it. Keep the question's language, its "
    "meaning and otherwise its words. If it can already be understood alone, "
    "return it unchanged. Never answer it, never add to it. "
    'Reply with ONLY JSON: {"question": "<the question>"}. /no_think')
#: one follow-up, one question that stands alone, one of a place: the model sees
#: the answers it may give, in two languages
SHOTS = (
    ([("user", "Chi era Napoleone?"),
      ("assistant", "Napoleone Bonaparte fu imperatore dei Francesi dal 1804 al 1814.")],
     "E suo fratello?", "Chi era il fratello di Napoleone Bonaparte?"),
    ([("user", "What does the GDPR say about consent?"),
      ("assistant", "Under the GDPR, consent must be freely given, specific, informed and unambiguous.")],
     "When was the Treaty of Lisbon signed?", "When was the Treaty of Lisbon signed?"),
    # where the reader is, as a phone says it (app/ask/places.py `said`): "here" is a name, not the words of a title
    ([("user", "I am near Civita, Bagnoregio, Lazio, Italy. Around me, the nearest and best known first: "
               "Civita (120 m, ahead); San Donato (180 m, to the right)."),
      ("assistant", "Understood.")],
     "What happened here?", "What happened in Civita, Bagnoregio, Italy?"),
)

#: a question of where the reader is, in the languages the phone listens in.
#: Read only where the reader has just said where they are, and only after
#: the model: the model reads what no list holds ("what castle is that?").
#: French "hier" (yesterday) reads as German's: the place then stands beside
#: a question that did not need it, and the page shows it
_HERE = re.compile(
    r"\b(?:here|nearby|around (?:me|us)|this (?:place|town|village|city|church|castle)|on the (?:left|right)|ahead"
    r"|hier|in der nähe|dieser ort|(?:links|rechts) von (?:mir|uns)|qui|qua|vicino|questo (?:posto|luogo|paese)|a (?:destra|sinistra)"
    r"|ici|près d'ici|cet endroit|à (?:droite|gauche)|aquí|acá|este (?:lugar|sitio)|a la (?:derecha|izquierda)"
    r"|aqui|perto|este (?:lugar|sítio)|à (?:direita|esquerda)|dichtbij|deze plek|tutaj|(?:co|kto|się) tu|w pobliżu|to miejsce"
    r"|здесь|тут|рядом|это место|burada|burası|yakında|اینجا|این‌جا)\b|ここ|この場所|这里|這裡|这儿|此处", re.I)


def placed(turns: list[dict], question: str) -> str | None:
    """`question` with the name of where the reader is, where it asks of
    "here" and the turn before it says where that is (app/ask/places.py
    `said`); None otherwise."""
    from app.ask import places
    said = next((_text(t.get("content")) for t in reversed(turns) if t.get("role") == "user"), "")
    where = places.place_of(said)
    if not where or not _HERE.search(question) or where.split(", ")[0].casefold() in question.casefold():
        return None
    return f"{question} ({where})"


_CITE = re.compile(r"\s?\[\d+\]")


@dataclass(frozen=True)
class Standalone:
    """What the search is made on: `text`, from the reader's words `asked`.
    `by`: "no conversation" (nothing before it: no call), "the conversation"
    (the model's rewrite, or its word that the question stands alone), or
    "as asked: <why>" (the rewrite failed; the words asked are searched).
    `ms`: the call's time, 0 without one."""
    asked: str
    text: str
    by: str
    ms: float = 0.0

    @property
    def changed(self) -> bool:
        return self.text != self.asked


def _text(content) -> str:
    """A message's text: a string, or OpenAI's list of parts."""
    if isinstance(content, list):
        return " ".join(str(p.get("text") or "") for p in content
                        if isinstance(p, dict) and p.get("type") == "text").strip()
    return str(content or "").strip()


def turns_of(messages: list[dict]) -> list[dict]:
    """The conversation BEFORE a chat body's last user message: its user and
    assistant turns, as text. The page's `history` comes in this shape."""
    last = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=-1)
    return [{"role": m["role"], "content": _text(m.get("content"))}
            for m in messages[:max(last, 0)] if m.get("role") in ("user", "assistant")]


def uncited(text: str) -> str:
    """An earlier answer's text without its [n] markers: they numbered that
    answer's sources, which are not this question's."""
    return _CITE.sub("", text)


def _said(turns: list[dict]) -> str:
    lines = []
    for t in turns[-TURNS:]:
        text = uncited(_text(t.get("content")))[:TURN_CHARS]
        if text:
            lines.append(f"{'User' if t.get('role') == 'user' else 'Assistant'}: {text}")
    return "\n".join(lines)


def _ask(turns: list[dict], question: str) -> str:
    def one(said: str, q: str) -> str:
        return f"Conversation:\n{said}\n\nLast question: {q}"
    messages = [{"role": "system", "content": SYSTEM}]
    for shot, q, a in SHOTS:
        said = "\n".join(f"{'User' if r == 'user' else 'Assistant'}: {t}" for r, t in shot)
        messages += [{"role": "user", "content": one(said, q)},
                     {"role": "assistant", "content": json.dumps({"question": a}, ensure_ascii=False)}]
    messages.append({"role": "user", "content": one(_said(turns), question)})
    from app.engines import llm
    from app.rage.dispatch import Level
    return llm.chat(messages, temperature=0.0, max_tokens=MAX_TOKENS, num_ctx=8192,
                    level=Level.TRANSLATE, timeout=TIMEOUT_S)


def readable(got: object, question: str) -> str | None:
    """The rewrite, where it reads as ONE question: a line of text, not
    empty, at most four times the question's length and 200 characters
    more (a rewrite that long is an answer). None otherwise."""
    if not isinstance(got, str):
        return None
    got = got.strip().strip('"«»“”').strip()
    if not got or "\n" in got or len(got) > 4 * len(question) + 200:
        return None
    return got


def standalone(turns: list[dict] | None, question: str) -> Standalone:
    """The question as the search makes it: rewritten to stand alone where
    the conversation `turns` (earlier messages, oldest first) holds an
    earlier question, the reader's words otherwise."""
    question = question.strip()
    turns = [t for t in turns or [] if t.get("role") in ("user", "assistant")]
    if not question or not any(t.get("role") == "user" and _text(t.get("content")) for t in turns):
        return Standalone(question, question, "no conversation")

    def as_asked(why: str, ms: float) -> Standalone:
        near = placed(turns, question)
        return Standalone(question, near or question, f"as asked{', with the place' if near else ''}: {why}", ms)
    t0 = time.perf_counter()
    try:
        raw = _ask(turns, question)
    except Exception as e:   # noqa: BLE001 — never fatal: the words asked are searched
        import httpx
        ms = round((time.perf_counter() - t0) * 1000.0, 1)
        why = ("the rewrite did not come in time" if isinstance(e, httpx.TimeoutException)
               else f"the chat model did not answer ({type(e).__name__})")
        return as_asked(why, ms)
    ms = round((time.perf_counter() - t0) * 1000.0, 1)
    from app.engines import llm
    obj = llm._last_json_object(raw)
    got = readable(obj.get("question") if isinstance(obj, dict) else None, question)
    if got is None:
        return as_asked("the rewrite could not be read: " + (
            "nothing came" if not raw.strip() else "it is not the JSON asked for" if obj is None
            else "it does not read as one question"), ms)
    near = placed(turns, question) if got == question else None
    if near:
        return Standalone(question, near, "the place", ms)
    return Standalone(question, got, "the conversation", ms)


def mark(result: dict, s: Standalone) -> dict:
    """What the search was made on, beside its result: `searched_as` where
    it differs from the words asked (the page shows it; the answer's
    sources turn asks it), and `condense` wherever a conversation was read
    ({by, ms}; the page says why a failed rewrite searched the words
    asked)."""
    if s.by != "no conversation":
        result["condense"] = {"by": s.by, "ms": s.ms}
    if s.changed:
        result["searched_as"] = s.text
    return result


def searched(result: dict, query: str) -> str:
    """The question a result was searched for: its standalone form, or the
    words asked."""
    return str(result.get("searched_as") or query)
