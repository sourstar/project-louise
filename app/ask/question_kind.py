"""THE QUESTION'S KIND: facts, literature or all (docs/notes/fact-fiction-search.md
§3; operator, 2026-11-27: "The search itself shouldn't return novels when I'm
looking only for facts and vice versa").

One short chat call, thinking off by the model's own switch, bounded at
`TIMEOUT_S`, every answer remembered per question (a failure is not: the next
search asks again). Unsure, no answer in time, or no chat model: all — the
search as it was, never a silent narrowing. Only a question that ASKS for one
kind narrows ("novels about…", "no novels"); one about a work searches both.

It runs BESIDE the legs (`start`): the legs do not wait for it, the filter
does, at most `TIMEOUT_S` from the start. The kind decides only what is left
out before the rerank (app/ask/work_kind.py), and the result says which kind was
applied, how it was decided, and what it left out. Both kinds are the default
(operator, 2026-12-16): only a question that itself asks for one kind narrows,
and the page has no button to change it — the reader asks again in words.

Standard alternative, written down (CLAUDE.md, "do not reinvent the wheel"):
a zero-shot classifier (an NLI model behind the reranker's server) would
answer without the chat model's queue; it pays once the judged set shows the
chat call missing its bound often.
"""
from __future__ import annotations

import contextvars
import json
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Callable

#: the bound of the call, from its start: it sits on a search's path
TIMEOUT_S = 2.0
#: room for the JSON and a short thought where a model thinks anyway
MAX_TOKENS = 120
_CACHE_MAX = 512
_cache: dict[str, str] = {}
_lock = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="question-kind")

KINDS = ("facts", "literature", "all")

SYSTEM = (
    "You decide whether a library search ITSELF ASKS for one kind of source only. "
    "Reply 'literature' when it asks for literary works alone (novels, poems, "
    "plays, tales, fiction: 'novels about the Crimean war', 'solo poesie'). Reply "
    "'facts' when it asks for real-world, non-fiction sources alone ('no novels', "
    "'non-fiction only', 'historical sources about'). Reply 'all' otherwise: a "
    "question about a topic, a person, a place or a work searches every kind. "
    'Reply with ONLY JSON: {"kind": "facts" | "literature" | "all"}.'
    " /no_think")
#: BOTH KINDS BY DEFAULT (operator, 2026-12-16: "In the query by default
#: search for both facts and fiction, unless specified otherwise. Remove the
#: buttons for facts and fiction, just add a tag to the results"): the kind
#: narrows a search only where the question says so; every hit says what its
#: own record states it is (`retrieval.work_verdict`, the page's tag)
SHOTS = (
    ("causes of the French Revolution", "all"),
    ("romanzi sulla guerra di Crimea", "literature"),
    ("what happens at the end of Moby Dick", "all"),
    ("whaling, no novels", "facts"),
    ("whaling", "all"),
)


def _remember(query: str, fut: Future) -> None:
    """An answer kept per question, whenever it arrives (a failure is not)."""
    if fut.cancelled() or fut.exception() is not None:
        return
    got = fut.result()
    if got in KINDS:
        with _lock:
            if query not in _cache and len(_cache) >= _CACHE_MAX:
                _cache.pop(next(iter(_cache)))
            _cache[query] = got


def reset() -> None:
    with _lock:
        _cache.clear()


def ask(query: str) -> str | None:
    """'facts' | 'literature' | 'all' from the chat model, or None when it
    could not be asked or gave nothing readable."""
    from app.engines import llm
    messages = [{"role": "system", "content": SYSTEM}]
    for q, a in SHOTS:
        messages += [{"role": "user", "content": q},
                     {"role": "assistant", "content": json.dumps({"kind": a})}]
    messages.append({"role": "user", "content": query})
    try:
        raw = llm.chat(messages, temperature=0.0, max_tokens=MAX_TOKENS, num_ctx=2048,
                       timeout=TIMEOUT_S)
    except Exception:
        return None
    obj = llm._last_json_object(raw)
    got = obj.get("kind") if isinstance(obj, dict) else None
    if got in ("facts", "literature"):
        return got
    if got in ("all", "unsure"):
        return "all"
    return None


def start(query: str) -> Callable[[], tuple[str, str]]:
    """Ask in the background now; the returned resolver gives (kind, by) —
    by: "the question" (the model's answer, or remembered), "not decided in
    time", "not decided" (no answer) — waiting at most what is left of
    `TIMEOUT_S`. Safe to call from several threads."""
    with _lock:
        hit = _cache.get(query)
    if hit is not None:
        return lambda: (hit, "the question")
    deadline = time.monotonic() + TIMEOUT_S
    # the caller's context goes with the call: a search made ahead
    # (dispatch.ahead) asks at its level and with no claim
    fut: Future = _pool.submit(contextvars.copy_context().run, ask, query)
    # A LATE ANSWER IS REMEMBERED (architecture's read of 2643e7d8, 4): with a
    # chat model slower than the bound, this search goes on as all, and the
    # next one with the same question has its kind
    fut.add_done_callback(lambda f: _remember(query, f))
    done: list[tuple[str, str]] = []
    once = threading.Lock()

    def resolve() -> tuple[str, str]:
        with once:
            if done:
                return done[0]
            try:
                got = fut.result(timeout=max(0.0, deadline - time.monotonic()))
            except Exception:
                # a call still queued behind another never runs: it would
                # compete with real answers on the one chat model
                fut.cancel()
                got = "late"
            if got in KINDS:
                done.append((got, "the question"))
            else:
                done.append(("all", "not decided in time" if got == "late" else "not decided"))
            return done[0]
    return resolve


class Pending:
    """The question's kind, asked when the search says so (`begin`): after
    its language plan, whose own chat call (the restriction, app/engines/llm.py)
    would otherwise queue behind this one on the one chat model, and before
    its legs, which do not wait for it. Called, it begins if not yet begun
    and resolves (`start`'s resolver)."""

    def __init__(self, query: str) -> None:
        self.query = query
        self._resolve: Callable[[], tuple[str, str]] | None = None
        self._lock = threading.Lock()

    def begin(self) -> None:
        with self._lock:
            if self._resolve is None:
                self._resolve = start(self.query)

    def __call__(self) -> tuple[str, str]:
        self.begin()
        assert self._resolve is not None
        return self._resolve()


def pending(query: str) -> Pending:
    return Pending(query)
