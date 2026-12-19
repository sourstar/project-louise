"""The question path's models, loaded before the first question needs them.

Operator, 2026-10-27 (option A of four, in München's session): "is there a
way to warm up the models at startup or even between startups?" The first
question after the day's restarts got no answer: the translator's cold load
took 23 s, the reranker loaded twice, and the browser had gone when the list
was ready ~65 s in.

So the web, once at its start and again whenever a model server it asks
comes back after being unreachable (a LocalAI restart), warms in the
background, one after the other: the translator, each distinct reranker the
held collections name, and the chat model. Each goes through the existing
warm of its caller (`translate.warm`, `retrieval._warm_reranker`,
`llm.warm`), so app/engines/model_load.py's rules hold: one warm per model at a
time, bounded by the model's load bound, a model already listed as loaded
is not touched. Nothing here blocks a request; a question asked meanwhile
joins the warm in flight.

NOT a keep-alive (option C, not chosen): a model evicted later, under
embedding load, is loaded again by the question that needs it, as before.
NOT the query encoders: 4-8 s cold, and the one gutenberg embeds with is
usually loaded anyway. Since 2026-11-08 the keep-alive exists, as a trial,
in the WORKER (app/engines/resident.py, operator option A: "keep every model Ask uses
resident on the card"): these models and the query encoders, preloaded
and not pinned; this web-side warm is unchanged beside it.

A restart is seen as the server going unreachable and coming back
(`/system` answering None, then ids): LocalAI's `/system` carries no start
time. A restart faster than one `POLL_S` is missed and costs the first
question its load, as before. Standard alternative: a readiness hook in the
runner's orchestrator (a Kubernetes postStart / an init job) — the node runs
TrueNAS apps, which offer none.
"""
from __future__ import annotations

import os
import threading
import time
from typing import Callable

#: how often each model server is asked whether it is there (one cached GET)
POLL_S = 10.0

_started = False
_lock = threading.Lock()


def _log(msg: str) -> None:
    print(f"{time.strftime('%H:%M:%S')} [web info:warmup] {msg}", flush=True)


def steps() -> list[tuple[str, str, Callable[[], object]]]:
    """(name, server, warm) for every model the question path always or
    slowly needs: THE CHAT MODEL FIRST (operator, 2026-11-28, option B, after
    the first question after a deploy waited on the 35B's 64-s cold load —
    the language check gave up at 25 s, the kind was not decided, and the
    rerank ran beside the load: 57 s in all), then the translator and the
    rerankers, the order a question meets them. The card makes room for it
    as it does for any load (the keeper's reclaimer: MADLAD and an encoder
    left the card for the 35B that day)."""
    from app.engines import collections as collections_mod, llm, model_load, translate
    from app.store import config
    from app.ask import retrieval
    out: list[tuple[str, str, Callable[[], object]]] = []
    if config.CHAT_API == "openai" and config.CHAT_URL and config.CHAT_MODEL:
        out.append((config.CHAT_MODEL, model_load.server_of(config.CHAT_URL), llm.warm))
    if config.TRANSLATE_MODEL and config.TRANSLATE_URL:
        out.append((config.TRANSLATE_MODEL, model_load.server_of(config.TRANSLATE_URL), translate.warm))
    seen: set[tuple[str, str]] = set()
    try:
        held = collections_mod.load_all()
    except Exception:   # noqa: BLE001 — no collections read: no rerankers to warm
        held = []
    for c in held:
        r = collections_mod.reranker_for(c)
        if r is None or not r.model or (r.url, r.model) in seen:
            continue
        seen.add((r.url, r.model))
        out.append((r.model, model_load.server_of(r.url), lambda r=r: retrieval._warm_reranker(r)))
    return out


def held_by_the_mode() -> str | None:
    """Why nothing is warmed now, or None: THE NODE'S MODE DECIDES, AS FOR
    THE KEEPER (`resident.preloads`: paused, seed-only, or a profile that
    holds the node there — "the GPU is the operator's", 2026-10-23). The
    web's warm predates the keeper and never asked: on a PAUSED node, after
    the model server's restart, it loaded MADLAD, a reranker and the chat
    model by itself, onto a card a pass had emptied for its gates (München,
    2026-11-25, twice that day). The node's state is read as the keeper
    reads it — absent is "paused", unreadable "unknown", and neither warms;
    only a resolution that itself fails holds nothing back, and the warm is
    then what it was."""
    try:
        from app.store import node_state
        from app.engines import resident
        ok, why = resident.preloads(node_state.peek_worker_state())
        return None if ok else why
    except Exception:   # noqa: BLE001 — unread: as before
        return None


def warm_all(why: str, only: set[str] | None = None) -> None:
    """Warm each step, one at a time; `only` limits it to these servers.
    Every outcome is said; none is raised. Nothing is warmed where the
    node's mode preloads nothing (`held_by_the_mode`): said in one line.
    NOR IN EMBED MODE (operator, 2026-12-17, verbatim: "In embed mode chat
    related models shall not even be preloaded"): at the web's start or a
    model server's return alike, Ask's models load when a question asks for
    them (app/engines/resident.py `EMBEDDERS_ONLY_WHY`); said in one line too. A
    person starting a question still brings the translator ahead
    (`translator_ahead`, operator 2026-12-12): that is a question asking."""
    held = held_by_the_mode()
    if held is not None:
        _log(f"nothing warmed ({why}): {held} — a question loads what it needs when it is asked")
        return
    from app.engines import model_evict, resident
    if model_evict.embed_mode():
        _log(f"nothing warmed ({why}): {resident.EMBEDDERS_ONLY_WHY}")
        return
    for name, server, warm in steps():
        if only is not None and server not in only:
            continue
        t0 = time.monotonic()
        try:
            warm()
            _log(f"{name}: ready after {time.monotonic() - t0:.1f} s ({why})")
        except Exception as e:   # noqa: BLE001 — a warm never fails anything
            _log(f"{name}: not warmed ({why}): {type(e).__name__}: {str(e)[:200]}")


#: one translator warm ahead of a question at a time, node-wide in this process
_ahead_lock = threading.Lock()
_ahead_running = False


#: the bound of the request that brings a loaded translator back to the card
PAGE_IN_BOUND_S = 30.0


def translator_ahead(why: str) -> str:
    """THE TRANSLATOR LOADED AS A PERSON STARTS A QUESTION (operator,
    2026-12-12: "When a user starts typing a query, or recording an audio for
    a query, I would like to preload MADLAD to be ready for the
    translation"): `translate.warm` on a thread of its own, so its cold load
    (6.5–12.3 s measured 2026-11-09, 23 s on 2026-10-27) runs while the
    question is still being written or spoken, not after it is asked. The
    page says when (`POST /ask/active?starting=typing|mic`, one a minute at
    most); the question's own `translate.warm` joins a load in flight
    (app/engines/model_load.py: one warm per model at a time). Held back as every
    preload is (`held_by_the_mode`: a paused node's card is the operator's);
    off with the background warm (`LOUISE_WARMUP=0`). Returns what was done:
    "started", "in flight", or why nothing was. Its line says how long the
    load took, or that there was none to wait for (loaded already)."""
    global _ahead_running
    if os.getenv("LOUISE_WARMUP", "1") == "0":
        return "off"
    from app.store import config
    if not (config.TRANSLATE_MODEL and config.TRANSLATE_URL):
        return "no translator"
    held = held_by_the_mode()
    if held is not None:
        return f"held: {held}"
    with _ahead_lock:
        if _ahead_running:
            return "in flight"
        _ahead_running = True
    try:
        threading.Thread(target=_translator_ahead, args=(why,), name="warmup-translator-ahead",
                         daemon=True).start()
    except Exception:
        with _ahead_lock:
            _ahead_running = False
        raise
    return "started"


def _translator_ahead(why: str) -> None:
    global _ahead_running
    from app.store import config
    from app.engines import translate
    t0 = time.monotonic()
    try:
        waited = translate.warm()
        if waited is None:
            # LOADED IS NOT ON THE CARD (München, 2026-12-12: "no load to wait
            # for" three times, MADLAD at 3.5 GiB VRAM / 4.2 GiB GTT, and the
            # search paid the page-in, 1.6-2.5 s where on the card it takes
            # ~0.3): one minimal request brings the paged weights back
            translate.warm_request(PAGE_IN_BOUND_S)
            _log(f"{config.TRANSLATE_MODEL}: loaded; one request brought it to the card in "
                 f"{time.monotonic() - t0:.1f} s (ahead of a question: {why})")
        else:
            _log(f"{config.TRANSLATE_MODEL}: ready after {time.monotonic() - t0:.1f} s"
                 f" (ahead of a question: {why})")
    except Exception as e:   # noqa: BLE001 — a warm ahead never fails anything; the question loads it
        _log(f"{config.TRANSLATE_MODEL}: not warmed ahead of a question ({why}): "
             f"{type(e).__name__}: {str(e)[:200]}")
    finally:
        with _ahead_lock:
            _ahead_running = False


def _back(up: dict[str, bool]) -> set[str]:
    """The model servers that answer now after not answering at the last
    look (`up`, updated in place): a restart, as far as one can be seen."""
    from app.engines import model_load
    back = set()
    for s in {server for _, server, _ in steps()}:
        now = model_load.loaded_models(s, model_load.SYSTEM_TTL_S) is not None
        if now and up.get(s) is False:
            back.add(s)
        up[s] = now
    return back


def _watch() -> None:
    # the historical reader's table versions, off the query path: at start,
    # and at each look, so a sync run by another process is warmed here
    # (app/ask/reading.py `warm`; a version already computed costs one SELECT)
    from app.ask import reading
    reading.warm()
    warm_all("web start")
    up: dict[str, bool] = {}
    while True:
        time.sleep(POLL_S)
        reading.warm()
        back = _back(up)
        if back:
            warm_all("model server back: " + ", ".join(sorted(back)), only=back)


def open_text_indexes(why: str = "web start") -> list[tuple[str, int, float]]:
    """THE TEXT LEG'S INDEXES, OPENED BEFORE THE FIRST QUESTION NEEDS THEM
    (2026-11-25: the operator's first question after a deploy, "fts 12,600",
    over gutenberg — a 54 GB text index in 21 language groups on the SATA
    drive, opened by that question, one group after the other under one lock;
    later searches of the same process measured 0.4 s at the median,
    storage-tiering.md §12). Every searched collection's language groups are
    opened — several at once (`fts.open_all`), the collections one after the
    other so the drive is not asked for everything at the same moment — each
    with its searcher made, and its seconds said: that line is the
    measurement of what a first question paid until now.

    What it does NOT do: read the postings a question's words will need —
    those stay the drive's to give at the first search that asks for them.
    A question asked meanwhile opens what it needs itself and waits for
    nothing here. Returns [(collection, groups opened, seconds)]; never
    raises."""
    from app.engines import collections as collections_mod
    from app.store import fts
    out: list[tuple[str, int, float]] = []
    try:
        held = collections_mod.load_all()
    except Exception as e:   # noqa: BLE001 — no collections read: nothing to open
        _log(f"text indexes not opened ({why}): {type(e).__name__}: {str(e)[:200]}")
        return out
    t0 = time.monotonic()
    for c in held:
        try:
            if collections_mod.is_annotations(c):
                continue                         # claims: no text leg
            opened, failed, seconds = fts.open_all(c)
        except Exception as e:   # noqa: BLE001 — one collection never stops the rest
            _log(f"{c.name}: text index not opened ({why}): {type(e).__name__}: {str(e)[:200]}")
            continue
        if not opened and not failed:
            continue
        out.append((c.name, len(opened), seconds))
        _log(f"{c.name}: text index opened, {len(opened)} language group(s) in {seconds:.1f} s ({why})"
             + (f" — NOT opened: {'; '.join(f'{g}: {m}' for g, m in sorted(failed.items()))}" if failed else ""))
    if out:
        _log(f"text indexes: {sum(n for _, n, _ in out)} group(s) of {len(out)} collection(s) opened in "
             f"{time.monotonic() - t0:.1f} s ({why}) — a first question no longer opens them")
    return out


def count_main_languages(why: str = "web start") -> tuple[int, float]:
    """EVERY COLLECTION'S MAIN LANGUAGES COUNTED BEFORE THE FIRST QUESTION
    (München, 2026-12-10: a fresh process counted them inside "Chi era Giulio
    Cesare?", 22.25 s one collection after the other, its language reading
    sent 15 s late behind them). After the text indexes are open, on the same
    thread: the counts read those indexes. Its seconds said; never raises."""
    from app.ask import language_plan
    n, seconds = language_plan.warm()
    if n:
        _log(f"main languages: {n} collection(s) counted in {seconds:.1f} s ({why}) — "
             "a first question no longer counts them")
    return n, seconds


def _text_then_languages() -> None:
    open_text_indexes()
    count_main_languages()


def start() -> bool:
    """Start the watcher once per process; False when switched off
    (`LOUISE_WARMUP=0`, the test suite's) or already started. The text
    indexes are opened on a thread of their own: drive work beside the
    models' loads, neither waiting for the other."""
    global _started
    if os.getenv("LOUISE_WARMUP", "1") == "0":
        return False
    with _lock:
        if _started:
            return False
        _started = True
    threading.Thread(target=_watch, name="warmup", daemon=True).start()
    threading.Thread(target=_text_then_languages, name="warmup-text", daemon=True).start()
    return True
