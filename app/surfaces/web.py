"""Server-rendered Ask/Library/Network/System pages (architecture-v2.md
§15) over the same manifest tables and code paths the JSON API and CLI
already use — FastAPI + Jinja + htmx + SSE, no SPA, no build step, no
client state store.

`ask_router` is LAN-open, read-only (§15: "Ask is LAN-open read-only").
`admin_router` (prefix /admin) is gated by app.ask.auth.require_admin on every
route (§14: "authenticated /admin API, strictly separate from the
OpenAI-compatible query endpoint"). /admin/login lives outside both routers
(it must be reachable unauthenticated) and sets the admin_token cookie
require_admin also accepts, so plain page navigation and htmx GET polling —
which can't attach a custom header per request — stay authenticated after
one login.

Library's grow action calls app.acquire.engine.plan_acquisition/
run_acquisition directly — the exact same functions `louise hold records
fetch` calls — so the CLI and the web UI are provably the same code path,
not two implementations that happen to agree today (see
tests/test_web_shared_cli_path.py). Actions with no real CLI verb behind
them (pause/resume, per-collection reset, rescan) stay frictionless
one-click calls with no CLI-equivalent string in their modal, rather than
fabricating one.
"""
import asyncio
from typing import Literal
import contextlib
import contextvars
import json
import re
import os
import sqlite3
import secrets
import shutil
import tarfile
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
import time
import traceback
from dataclasses import asdict
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from ..ask import api as ask_api
from ..ask import auth, cancel, kept, query_service, reader, relay, retrieval
from ..engines import collections as collections_mod, discovery, gpu, llm, spaces
from ..store import config, db, fetch_switches, node_state, platform_config
from .. import APP_DIR
from ..engines import translate as mt
from ..ask import condense
from ..ask import followups
from ..engines import collection_file
from ..format import file_copy
from ..store import display_names
from ..store import node_mode
from ..ask.ask_pdf import AskPdf
from ..store import site_title as site_title_mod
from ..store import fetch_identity
# the collection file's one writer, moved to app/engines/collection_file.py (2026-10-25);
# the names stay importable from here
from ..engines.collection_file import _codex_id, _write_collection_toml  # noqa: F401
from ..transfer import manager as transfer_manager
from ..transfer import schedule as transfer_schedule
from ..acquire import claim
from ..acquire import engine as acquire_engine
from ..acquire import spec as acquire_spec
from ..acquire.spec import DiskPreflightError, LicenseAckRequiredError
from ..acquire.specs import ACQUIRE_REGISTRY
from ..verify import backend_gate
from ..store import stats as stats_mod
from ..rage import fetch_progress
from ..store import live_counts
from ..hold import status as status_mod
from ..node import collection_card
from ..engines import room_timings

TEMPLATES = Jinja2Templates(directory=str(APP_DIR / "templates"))


def _asset_version() -> str:
    """A tag that changes when the served assets do, for cache-busting.

    `StaticFiles` sends an ETag and a Last-Modified and no `Cache-Control`,
    so a browser applies HEURISTIC caching — typically a tenth of the
    file's age — and may serve a stale copy for hours without ever
    revalidating. That is invisible until a CSS change lands and the page
    keeps rendering the old rules.

    Observed 2026-09-10: a licence badge gained `.lic-yellow`, the server
    served it, and the browser kept a cached stylesheet that had no such
    rule — so the span matched nothing, inherited the badge's green, and
    the fix looked like it had not shipped. A URL that changes with the
    file makes that impossible rather than a thing to remember.

    The newest mtime across the static tree, not a build constant: it is
    right in development, where files change without a rebuild, and right
    on the node, where a deploy rewrites them.
    """
    d = APP_DIR / "static"
    try:
        newest = max((p.stat().st_mtime_ns for p in d.rglob("*") if p.is_file()),
                     default=0)
    except OSError:
        return "0"
    return format(newest & 0xFFFFFFFF, "x")


TEMPLATES.env.globals["asset_v"] = _asset_version()
# THE NODE'S TITLE (operator, 2026-11-11: "The label on top left is 'Project
# Louise', customizable is the settings"): platform.toml [node] title, read at
# each page (app/store/site_title.py)
TEMPLATES.env.globals["site_title"] = site_title_mod.title
# A COLLECTION'S DISPLAY NAME (operator, 2026-11-13: "the name tag shall be
# independent from the folders naming"): the file's title, else the Codex's
# short title, unique on the node (app/store/display_names.py) — every page shows
# it where it showed the local name, which stays the folders' and the CLI's
TEMPLATES.env.globals["label"] = display_names.label
#: the same, as a filter, for a list of keys (`names|map('label_of')`)
TEMPLATES.env.filters["label_of"] = display_names.label
# The node's four modes, their words and what each runs — the ONE table the
# worker reads (app/store/node_state.py: MODE_RUNS), as template GLOBALS: a page
# cannot be rendered without them, so a button cannot promise what the node
# does not do, whoever builds the context.
TEMPLATES.env.globals.update(mode_labels=node_state.MODE_LABELS,
                             mode_says=node_state.MODE_SAYS,
                             mode_runs=node_state.mode_runs)
# ...and the node's mode of use, embed, query or custom (app/store/node_mode.py), read at
# each render: a run-mode button the mode refuses says so instead of failing
TEMPLATES.env.globals.update(node_mode_now=node_mode.current,
                             node_mode_refuses=node_mode.refuses,
                             node_mode_labels=dict(node_mode.LABELS))
# Dot-grouped digits ("4.020.578"): a comma reads as a decimal separator to
# half the world — an operator read "+377,217/h" as 377.217 docs/h and
# computed an 11-year ETA from a 4-day one. Dots as thousands separators,
# everywhere a count is shown.
TEMPLATES.env.filters["num"] = (
    lambda n: "" if n is None else f"{int(n):,}".replace(",", "."))


def _share(done, total) -> str:
    """' · 0,9 %': the share done, one decimal, a comma for the decimal (the
    dots group thousands, above). A bar at 1 % reads as empty, and the
    operator read wikidata's 397.292 / 42.019.245 as stuck (2026-11-07);
    the tenths move every few minutes where the bar does not. Nothing for
    an empty target, '< 0,1 %' for a start too small to show."""
    try:
        done, total = int(done or 0), int(total or 0)
    except (TypeError, ValueError):
        return ""
    if total <= 0:
        return ""
    pct = 100.0 * done / total
    if 0 < pct < 0.05:
        return " · < 0,1 %"
    return " · " + f"{pct:.1f}".replace(".", ",") + " %"


TEMPLATES.env.filters["share"] = _share
TEMPLATES.env.filters["size"] = gpu.size
TEMPLATES.env.globals["gib_of"] = gpu.gib_of
from ..ask import debug_log  # noqa: E402 — beside what it gives the pages


def debug_home() -> Path:
    """Where the debug logs are kept: beside the node's own store."""
    return node_state.path().parent / debug_log.FOLDER


TEMPLATES.env.globals.update(debug_shown=debug_log.shown_to, debug_on=lambda v: debug_log.on_for(debug_home(), v))


def _ago(when) -> str:
    """A unix time as how long ago: '12 s ago', '5 min ago', '3 h ago'."""
    try:
        s = max(0, int(time.time() - float(when)))
    except (TypeError, ValueError):
        return ""
    if s < 90:
        return f"{s} s ago"
    if s < 5400:
        return f"{s // 60} min ago"
    return f"{s // 3600} h ago" if s < 172800 else f"{s // 86400} d ago"


TEMPLATES.env.filters["ago"] = _ago


def _clock(when, now: float | None = None) -> str:
    """A unix time as the node's local clock (operator, 2026-11-15: "the
    timestamp is not human friendly" — the worker log showed 1794761057):
    '17:44:17' today, '14 Nov 17:44:17' an earlier day — the format of the
    worker's own log lines, with the day only where it is not today."""
    try:
        t = time.localtime(float(when))
    except (TypeError, ValueError, OverflowError, OSError):
        return ""
    today = time.localtime(time.time() if now is None else now)
    return time.strftime("%H:%M:%S" if t[:3] == today[:3] else "%d %b %H:%M:%S", t)


def _full_time(when) -> str:
    """The same instant in full, for a tooltip: '2026-11-15 17:44:17 CET'."""
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S %Z", time.localtime(float(when)))
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


TEMPLATES.env.filters["clock"] = _clock
TEMPLATES.env.filters["full_time"] = _full_time


# the same coarse duration in the Library's confirmations ("reprocess
# lexical index…" quotes how long redoing the index takes at the rate measured)
TEMPLATES.env.filters["eta"] = collection_card._human_eta

#: on every new address that is not a GET (07 §7.4; `auth.require_named_client`)
NAMED = [Depends(auth.require_named_client)]
ask_router = APIRouter()
admin_router = APIRouter(prefix="/admin", dependencies=[Depends(auth.require_admin)])


def _not_served(name: str) -> HTTPException:
    """No served collection is `name`: a 404 — or a 409 saying it is LOCKED
    and what a locked collection allows (07 §7.8 `locked`, RULE 2)."""
    if collections_mod.locked_by_name(name) is not None:
        from ..hold import collection_lock
        return HTTPException(409, collection_lock.refusal(name, "worked on") or f"{name} is locked")
    return HTTPException(404, f"no such collection: {name!r}")


def _collection_or_404(name: str, *, locked_ok: bool = False) -> collections_mod.Collection:
    """A collection the worker runs. `locked_ok`: a LOCKED one too — for the
    three acts it allows (rename, export, remove; operator, 2026-11-27)."""
    c = collections_mod.by_name(name)
    if c is None and locked_ok:
        c = collections_mod.locked_by_name(name)
    if c is None:
        raise _not_served(name)
    return c


def _held_or_404(name: str, *, locked_ok: bool = False) -> collections_mod.Collection:
    """A collection the node HOLDS — one the worker runs, or an annotations
    collection (02 §2.10), which `load_all` leaves out because it is never
    ingested or embedded. For the controls both have: sharing, removal.
    `locked_ok`: a LOCKED one too, for rename, export, remove and its lock."""
    c = collections_mod.by_name(name)
    if c is None:
        c = next((a for a in collections_mod.load_annotations() if a.name == name), None)
    if c is None and locked_ok:
        c = collections_mod.locked_by_name(name)
    if c is None:
        raise _not_served(name)
    return c


def _spec_or_400(collection: collections_mod.Collection):
    spec = ACQUIRE_REGISTRY.get(collection.plugin)
    if spec is None:
        raise HTTPException(400, f"no AcquisitionSpec registered for plugin {collection.plugin!r}")
    return spec


# ---------------- Ask (open, read-only) ----------------

class Turn(BaseModel):
    """One earlier message of the conversation (`AskQueryBody.history`)."""
    role: Literal["user", "assistant"]
    content: str = Field(max_length=40_000)


class AskQueryBody(BaseModel):
    query: str
    # the reader's "Quality / Speed" (operator, 2026-11-09): Speed reads no
    # older language with its period's help; the translation model
    # translates either way (operator, 2026-12-12)
    speed: bool = False
    # the reader's "Quick / Quality" text search (operator, 2026-11-09):
    # Quick searches only the query's language and English
    # (app/ask/language_plan.py `quick`)
    quick: bool = False
    collections: list[str] | None = None
    mode: str = "hybrid"
    # "the maximum number of results a query returns before and after
    # reranking, with as default the recommended amount" (operator,
    # 2026-09-18): 05 §5.4's `limit` and §5.6's depth, per request
    limit: int = Field(retrieval.DEFAULT_RESULTS, ge=1, le=retrieval.MAX_RESULTS)
    rerank_depth: int = Field(retrieval.RERANK_TOP_N, ge=1, le=retrieval.MAX_RERANK_DEPTH)
    # the question's LANGUAGE SCOPE (operator, 2026-12-12): "main" (the
    # default), "extended" (every language but the very rare ones), "all"
    # (every language held; True, as before 2026-12-12)
    all_languages: Literal["main", "extended", "all"] | bool = False
    # "show results in" (an ISO code, or none for "their own language"): a
    # work's one hit is shown in it where one of its editions in it was
    # found (05 §5.3, amended 2026-10-09)
    show_in: str | None = Field(None, max_length=8)
    # the search's kind (docs/notes/fact-fiction-search.md): facts leave out
    # literary works, literature keeps them alone, all is every result; auto
    # (the default) decides from the question, and the result says which
    kind: Literal["auto", "facts", "literature", "all"] = "auto"
    # WHAT THE SEARCH LOOKS IN (operator, 2026-12-25; docs/notes/
    # text-image-search.md): the text (today's search), the images alone,
    # or both fused
    search_in: Literal["text", "images", "both"] = "text"
    # which annotations collections this search consults (05 §5.3, amended
    # 2026-10-19): None = every one held, [] = none, names = those. Not a
    # search leg (invariant 4): it decides whether their work claims group
    # editions into one hit and whether their claims are shown beside hits
    annotations: list[str] | None = None
    # THE CONVERSATION BEFORE THIS QUESTION (docs/notes/hands-free-voice.md
    # §6, Decision 4A; operator, 2026-12-09): its earlier user and assistant
    # turns, oldest first, as the answer's `messages` carry them. With an
    # earlier question in it, the question is rewritten to stand alone before
    # it is searched (app/ask/condense.py), and the result says what was searched
    history: list[Turn] = Field(default_factory=list, max_length=2 * condense.TURNS)


# "show results in" — the CONTENT languages the Ask page offers. The
# pre-embedded corpus's eleven plus the common European ones; the model
# translates into any ISO code, so an operator can type another into the
# TOML later without a code change.
#
# THE THIRD COLUMN IS THE OPTION'S OWN LABEL, WRITTEN IN THE LANGUAGE IT
# SELECTS (operator, 2026-09-12). The page chrome stays in one stable
# language — nav, headings, buttons, badges, drawer labels — and this is
# the one carve-out, for the reason every operating system's language
# picker makes the same one: a label you cannot read is not a control.
# Someone looking for Persian finds "نتایج به فارسی", not a row of English
# they must first learn to parse.
#
# STATIC, never a model call: the picker has to render instantly and with
# the encoder down, and a phrase that arrived by translation could not be
# trusted to name its own language. A code added to the TOML later with no
# phrase falls back to its endonym alone, which is still readable.
RESULT_LANGUAGES = (
    ("en", "English", "results in English"),
    ("de", "Deutsch", "Ergebnisse auf Deutsch"),
    ("fr", "Français", "résultats en français"),
    ("it", "Italiano", "risultati in italiano"),
    ("es", "Español", "resultados en español"),
    ("pt", "Português", "resultados em português"),
    ("nl", "Nederlands", "resultaten in het Nederlands"),
    ("pl", "Polski", "wyniki po polsku"),
    ("ru", "Русский", "результаты на русском"),
    ("ja", "日本語", "日本語で表示"),
    ("zh", "中文", "以中文显示"),
    ("tr", "Türkçe", "sonuçları Türkçe göster"),
    ("fa", "فارسی", "نتایج به فارسی"),
)


def _wake_default() -> str:
    from ..ask import voice_wake
    return voice_wake.DEFAULT_NAME


def _answer_default() -> str:
    """`[ask] answer_lang`: the summary's language for a question written in
    no language, where the reader chose none (app/ask/language_plan.py)."""
    from ..ask import language_plan
    return language_plan.answer_default()


def _speaker_offered(request: Request) -> bool:
    """Whether Settings offers the reader a voiceprint: a speaker model named,
    a microphone offered, and the reader's own account (consent is theirs)."""
    from ..ask import auth, speaker, voice
    v = getattr(request.state, "viewer", None)
    try:
        mic = bool(voice.offered(admin=auth.admin(v))["input"]["available"])
    except Exception:   # noqa: BLE001 — no microphone, no entry
        mic = False
    return mic and bool(auth.account(v)) and speaker.settings() is not None


@ask_router.get("/api/ask/options")
def ask_options(request: Request):
    """What the Ask page offers this reader (07 §7.4): the collections and
    annotations to choose from, the languages, the limits, the voice."""
    from ..ask import auth, voice
    public = collections_mod.load_public()
    return {
        "collections": [{"name": c.name, "label": display_names.label(c.name)} for c in public],
        # `search_in` images or both: whether a collection can answer it
        "image_search": _image_search_offered(public),
        "annotations": [{**a, "label": display_names.label(a["name"]),
                         "applies_to_labels": [display_names.label(n) for n in a["applies_to"]]}
                        for a in _ask_annotations()],
        "voice": voice.offered(admin=auth.admin(getattr(request.state, "viewer", None))),
        "wake_name": voice.settings_or_none().wake_name or _wake_default(),
        "speaker_offered": _speaker_offered(request),
        "result_languages": [{"code": c, "name": n, "says": s} for c, n, s in RESULT_LANGUAGES],
        "answer_default": _answer_default(),
        "limits": {"results": {"default": retrieval.DEFAULT_RESULTS, "max": retrieval.MAX_RESULTS},
                   "rerank_depth": {"default": retrieval.RERANK_TOP_N, "max": retrieval.MAX_RERANK_DEPTH}},
        # the most earlier messages a search reads (05 §5.4 `history`)
        "history": 2 * condense.TURNS,
    }


@ask_router.get("/ask", response_class=HTMLResponse)
def ask_page(request: Request):
    from ..ask import auth, voice
    public = collections_mod.load_public()
    return TEMPLATES.TemplateResponse(request, "ask.html", {
        "active": "ask", "collections": public, "result": None,
        "annotations": _ask_annotations(),
        # the microphone and the speaker, where the node sets their models
        # (app/ask/voice.py `offered`): a voice not offered has no button — for a
        # reader who is not an admin, one with no synthetic voice set
        "voice": voice.offered(admin=auth.admin(getattr(request.state, "viewer", None))),
        # the name hands-free is called by (`[speech] wake_name`; app/ask/voice_wake.py)
        "wake_name": voice.settings_or_none().wake_name or _wake_default(),
        # SPEAKER RECOGNITION's entry in Settings: only where `[models] speaker`
        # names a model and the page has a microphone (app/ask/speaker.py)
        "speaker_offered": _speaker_offered(request),
        "result_languages": RESULT_LANGUAGES,
        # the summary's language for a question written in no language, where
        # the reader chose none (`[ask] answer_lang`, operator 2026-12-16)
        "answer_default": _answer_default(),
        "default_results": retrieval.DEFAULT_RESULTS,
        "default_rerank_depth": retrieval.RERANK_TOP_N,
        "max_results": retrieval.MAX_RESULTS,
        "max_rerank_depth": retrieval.MAX_RERANK_DEPTH,
        # TEXT, IMAGES OR BOTH (docs/notes/text-image-search.md): offered only
        # where a collection the reader may search has a figures side
        "image_search": _image_search_offered(public)})


def _image_search_offered(public: list) -> bool:
    """Whether a collection the reader may search can answer a search of its
    images: its Codex's space has a figures side (09 §9.3). Read from the
    Codex alone, never the vector table, so the page renders as fast."""
    return any(getattr(getattr(getattr(c, "codex", None), "space", None), "figures", None) is not None
               for c in public)


@ask_router.get("/ask/voice")
@ask_router.get("/api/ask/voice")
def ask_voice(request: Request):
    """What the Ask page offers of voice — `input` (the microphone), `output`
    (the answer read aloud) — each `available` or not, and `why` not in the
    operator's words with the command that supplies it (app/ask/voice.py). The
    page only hides a button; the models are the node's, never asked. A
    reader who is not an admin is read to in a synthetic voice only."""
    from ..ask import auth, voice
    return voice.offered(admin=auth.admin(getattr(request.state, "viewer", None)))


@ask_router.get("/ask/voices")
@ask_router.get("/api/ask/voices")
def ask_voices(request: Request):
    """The voices the reader may choose for the answer read aloud — the
    model server's voice profiles, by name — the one used when the reader
    chose none, and the voice the reader's account keeps (app/ask/voice.py
    `voices`; operator, 2026-11-11)."""
    from ..ask import auth, voice
    v = getattr(request.state, "viewer", None)
    return voice.voices(auth.account(v), admin=auth.admin(v))


#: what a recording's report may say (app/static/voice.js `micInfo`), and its size
VOICE_REPORT_KEYS = ("label", "ready", "muted", "mutes", "rate", "channels", "ec", "ns", "agc", "ctx_rate",
                     "ctx_state", "frames", "ms", "peak", "heard", "inputs", "stop", "vad", "chars", "ua",
                     "mode", "ctx_was", "parts", "decode_fails", "mime",
                     # how long the microphone took to give sound once opened (a car's Bluetooth
                     # switching profile): the first window, the first sample that is not zero,
                     # the zeros before it, and whether sound or WAKE_MAX_MS showed it recording
                     "first_ms", "wake_ms", "zero_ms", "woke",
                     # the ready tone (operator, 2026-11-26): its context's state and output
                     # latency, whether it played, and where on the audio's clock its echo ends
                     "tone", "deaf_end_ms")
VOICE_REPORT_MAX = 4096


@ask_router.post("/ask/voice/report")
@ask_router.post("/api/ask/voice/report", dependencies=NAMED)
async def ask_voice_report(request: Request):
    """What one recording of the Ask page's microphone gave (operator,
    2026-11-11: "when the phone is connected to the car the mic of louise
    does not work"): the device the browser opened, its rate and state, how
    much sound came and how it ended — one line in the node's log under
    `models`, warn unless a question was heard. The known keys only, never
    the audio; 204."""
    from ..ask import auth
    from ..engines import model_pins
    raw = await request.body()
    if len(raw) > VOICE_REPORT_MAX:
        raise HTTPException(413, f"a report is at most {VOICE_REPORT_MAX} bytes")
    try:
        body = json.loads(raw)
    except ValueError:
        raise HTTPException(400, "the body is not JSON") from None
    if not isinstance(body, dict):
        raise HTTPException(400, "the body is not a JSON object")
    outcome = " ".join(str(body.get("outcome") or "?").split())[:120]
    v = getattr(request.state, "viewer", None)
    who = auth.account(v) or (v.role if v is not None else "nobody")
    said = {k: body[k] for k in VOICE_REPORT_KEYS if k in body}
    model_pins.node_event("info" if outcome == "heard" else "warn",
                          f"voice: microphone {outcome} ({who}) — "
                          + json.dumps(said, ensure_ascii=False, separators=(",", ":"))[:2000])
    return Response(status_code=204)


def _filler_reader(request: Request) -> tuple[bool, str | None]:
    """(admin, the voice the account keeps — a user's counts where the Users
    tab enables it, `speech.reader_voice`), as `/v1/audio/speech` reads
    them (app/surfaces/api.py `audio_speech`)."""
    from ..ask import auth, users
    v = getattr(request.state, "viewer", None)
    return auth.admin(v), users.voice_of(auth.account(v))


class FillersAskBody(BaseModel):
    lang: str = Field("", max_length=16)
    voice: str | None = Field(None, max_length=512)
    text: str = Field("", max_length=2000)


@ask_router.post("/ask/voice/fillers")
@ask_router.post("/api/ask/voice/fillers", dependencies=NAMED)
def ask_voice_fillers_for(request: Request, body: FillersAskBody):
    """`GET /ask/voice/fillers` for a SPOKEN question, its text in the body —
    never in the URL, which the access log writes (architecture's read of
    535b2f68, 5)."""
    return _fillers_ready(request, body.lang, body.voice, body.text)


@ask_router.get("/ask/voice/fillers")
@ask_router.get("/api/ask/voice/fillers")
def ask_voice_fillers(request: Request, lang: str = "", voice: str | None = None):
    """THE PHRASES THAT COVER THE WAIT (docs/notes/hands-free-voice.md §7,
    Decision 5A): `{"lang", "voice", "ready": [{"id", "kind": "short" |
    "long", "url"}]}` — the clips ready in the voice this reader's answer
    would be read in (`voice`, the page's choice, counts for an admin only)
    for `lang`, one of the five main languages; another gets none. A pool
    short of a kind is made in the background, and this answers at once
    with what is ready, possibly nothing (app/ask/fillers.py). `text`: the
    spoken question, when there is one — its own language wins over the
    page's (operator, 2026-11-27: a question asked in Italian on a browser
    set to English was covered in English; `speech.language`, no model)."""
    return _fillers_ready(request, lang, voice, "")


def _fillers_ready(request: Request, lang: str, voice: str | None, text: str):
    from ..ask import fillers, speech
    admin, mine = _filler_reader(request)
    said = speech.language(text[:500]) if text else None
    return fillers.ready(said or lang, asked=voice, account_voice=mine, admin=admin)


@ask_router.get("/ask/voice/fillers/{clip_id}")
@ask_router.get("/api/ask/voice/fillers/{clip_id}")
def ask_voice_filler(request: Request, clip_id: str):
    """One phrase's audio, as speech answers it; 404 for a clip gone, one
    this reader may not hear, or one another engine made."""
    from ..ask import fillers
    got = fillers.clip(clip_id, admin=_filler_reader(request)[0])
    if got is None:
        raise HTTPException(404, "no such phrase: /ask/voice/fillers lists the ready ones")
    return Response(content=got[0], media_type=got[1], headers={"Cache-Control": "no-store"})


class FillersUsedBody(BaseModel):
    ids: list[str] = Field(default_factory=list, max_length=16)


@ask_router.post("/ask/voice/fillers/used")
@ask_router.post("/api/ask/voice/fillers/used", dependencies=NAMED)
def ask_voice_fillers_used(request: Request, body: FillersUsedBody):
    """The phrases the page played: each is deleted and its kind remade in
    the background, of another text, never during a question (app/ask/fillers.py)."""
    from ..ask import fillers
    return {"removed": fillers.used(body.ids, admin=_filler_reader(request)[0])}


VOICE_TIMELINE_MAX = 8192
#: the sentences of a reading the line names (the page sends as many at most)
VOICE_TIMELINE_SENTENCES = 12


def _ms(v) -> int | None:
    """A time the page measured, in ms, or None: a number only."""
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v < 86_400_000 else None


def _s(ms: int | None) -> str:
    return "?" if ms is None else f"{ms / 1000:.1f} s"


#: the boundaries a reading's piece may be cut at (app/static/voice.js `split`)
VOICE_GAPS = ("sentence", "clause", "comma", "word")


def reading_said(body: dict) -> tuple[str, dict]:
    """ONE READING IN WORDS AND IN NUMBERS, from the times its page measured
    (`louiseVoice.timeline()`, ms since Ask): where the wait for the first
    sound went — the answer's first word, the first sentence's cut (it is cut
    when the next begins), its synthesis, its arrival, its playing — and the
    longest silence between two sentences. Numbers only: whatever else a
    client sends is dropped."""
    first_word, started = _ms(body.get("first_word")), [_ms(v) for v in (body.get("started") or [])[:4]]
    rows = []
    for t in (body.get("sentences") or [])[:VOICE_TIMELINE_SENTENCES]:
        if isinstance(t, dict):
            row = {k: _ms(t.get(k)) for k in ("chars", "cut", "sent", "got", "synth", "audio", "turn", "node",
                                              "cache", "play", "end", "steps", "budget")}
            # the boundary the piece was cut at (voice.js `split`): a word of a known few, never text
            row["gap"] = t.get("gap") if t.get("gap") in VOICE_GAPS else None
            rows.append(row)
    count = _ms(body.get("count"))
    numbers = {"first_word": first_word, "last_word": _ms(body.get("last_word")),
               "started": [v for v in started if v is not None], "sentences": rows,
               "count": count if count is not None else len(rows)}
    one = rows[0] if rows else {}
    play, start = one.get("play"), (numbers["started"] or [None])[0]
    parts = [f"the answer's first word {_s(first_word)} after Ask"]
    if start is not None:
        parts.append(f"the reading started at {_s(start)} ({'by itself' if body.get('by_itself') else 'a tap'})")
    if body.get("blocked"):
        # the page TRIED to play and the browser refused (NotAllowedError: no
        # tap close enough before it): its `play` time is the attempt, and
        # nothing was heard until the reader tapped the speaker
        parts.append("THE BROWSER DID NOT LET THE PAGE PLAY"
                     + ("" if play is None else f" (tried at {_s(play)})")
                     + ": nothing was heard until a tap — the next reading's line says when")
    elif play is None:
        parts.append("NO SOUND WAS PLAYED")
    else:
        after = None if first_word is None else play - first_word
        parts.append(f"FIRST SOUND at {_s(play)}" + ("" if after is None else f", {_s(after)} after the first word"))
        cut, sent, got = one.get("cut"), one.get("sent"), one.get("got")
        if None not in (cut, sent, got):
            waited = None if first_word is None else cut - first_word
            # THE NODE'S SIDE of the wait between asked-for and here: its turn
            # behind the sentence before, the model's call, and whatever else
            # the node spent on it; the rest was the way there and back
            node, turn, synth = one.get("node"), one.get("turn") or 0, one.get("synth")
            made = ("answered from the node's kept clips" if one.get("cache") else
                    f"the node made it in {_s(synth)}"
                    + (f" after {_s(turn)} waiting its turn" if turn >= 100 else ""))
            if node is not None and synth is not None and not one.get("cache"):
                other = node - turn - synth
                if other >= 300:
                    made += f" and {_s(other)} elsewhere on the node (a thread, a lookup)"
            if node is not None:
                away = (got - sent) - node
                if away >= 300:
                    made += f"; {_s(away)} between the page and the node"
            parts.append(
                f"piece 1 ({one.get('chars')} chars"
                + (f" of a budget of {one['budget']}" if one.get("budget") is not None else "")
                + (f", at {one['steps']} steps" if one.get("steps") is not None else "")
                + (f", cut at a {one['gap']}" if one.get("gap") and one["gap"] != "sentence" else "") + "): "
                + ("" if waited is None else f"cut {_s(waited)} after the first word, ")
                + f"asked for {_s(sent - cut)} later, here {_s(got - sent)} after that "
                + f"({made}, {_s(one.get('audio'))} of sound), "
                + f"played {_s(play - got)} after it arrived")
    gaps = [b["play"] - a["end"] for a, b in zip(rows, rows[1:]) if a.get("end") is not None and b.get("play") is not None]
    if gaps:
        parts.append(f"the longest silence between two pieces {_s(max(gaps))}")
    steps = [r["steps"] for r in rows if r.get("steps") is not None]
    if steps:
        parts.append("steps " + ", ".join(str(v) for v in steps))
    parts.append(f"{numbers['count']} piece(s)")
    return "; ".join(parts), numbers


@ask_router.post("/ask/voice/timeline")
@ask_router.post("/api/ask/voice/timeline", dependencies=NAMED)
async def ask_voice_timeline(request: Request):
    """The times of one reading aloud, as its page measured them (operator, on
    a phone, 2026-11-25: "the voice starts very late after the answer
    begins"): one line in the node's log under `models` saying where the
    wait for the first sound went, and the numbers behind it. Times only —
    never a word of the answer; 204."""
    from ..ask import auth
    from ..engines import model_pins
    raw = await request.body()
    if len(raw) > VOICE_TIMELINE_MAX:
        raise HTTPException(413, f"a reading's times are at most {VOICE_TIMELINE_MAX} bytes")
    try:
        body = json.loads(raw)
    except ValueError:
        raise HTTPException(400, "the body is not JSON") from None
    if not isinstance(body, dict):
        raise HTTPException(400, "the body is not a JSON object")
    said, numbers = reading_said(body)
    v = getattr(request.state, "viewer", None)
    who = auth.account(v) or (v.role if v is not None else "nobody")
    lang = "".join(c for c in str(body.get("lang") or "") if c.isalnum() or c == "-")[:12] or "as written"
    ua = " ".join(str(body.get("ua") or "?").split())[:160]
    model_pins.node_event("info", f"voice: reading ({who}, {lang}) — {said} — "
                          + json.dumps(numbers, separators=(",", ":"))[:1600] + f" — {ua}")
    return Response(status_code=204)


class AskVoiceBody(BaseModel):
    voice: str | None = None


class AskPhrasesBody(BaseModel):
    on: bool


class AskWakeNameBody(BaseModel):
    name: str | None = Field(None, max_length=64)


class AskFollowupsBody(BaseModel):
    on: bool


class AskSuggestBody(BaseModel):
    question: str = Field(..., min_length=1, max_length=4000)
    #: the answer as the reader saw it (its end is what the call reads)
    answer: str = Field(..., max_length=200_000)
    #: the answer's language as the page knows it; else guessed from its text
    lang: str | None = Field(None, max_length=16)


def _wake_name_for(request: Request, asked: str = "") -> str:
    """THE NAME A READER CALLS HANDS-FREE BY (operator, 2026-11-27: "the
    activation name can be customized"): the account's own, else the one
    this browser keeps (`asked`, the page's, when it is a name), else the
    node's `[speech] wake_name`, else Philippe."""
    from ..ask import auth, users, voice as node_voice, voice_wake
    mine = users.wake_name_of(auth.account(getattr(request.state, "viewer", None)))
    if mine:
        return mine
    if asked:
        try:
            return voice_wake.valid_name(asked)
        except voice_wake.NameError_:
            pass
    return node_voice.settings_or_none().wake_name or voice_wake.DEFAULT_NAME


@ask_router.get("/ask/voice/name")
@ask_router.get("/api/ask/voice/name")
def ask_voice_name_now(request: Request, asked: str = ""):
    """The name this reader calls hands-free by, and its written forms (the
    page mutes hands-free while a sentence that holds one is read aloud):
    `{"wake_name", "forms", "mine"}` — `mine`, whether the account keeps one.
    `asked`: the name this browser keeps, for a reader without an account."""
    from ..ask import auth, users, voice_wake
    name = _wake_name_for(request, asked)
    return {"wake_name": name, "forms": list(voice_wake.forms_of(name)),
            "mine": bool(users.wake_name_of(auth.account(getattr(request.state, "viewer", None))))}


@ask_router.post("/ask/voice/name")
@ask_router.post("/api/ask/voice/name", dependencies=NAMED)
def ask_voice_name(request: Request, body: AskWakeNameBody):
    """The name a reader calls hands-free by, kept with the account; an empty
    one goes back to the node's. 409 without an account — the browser keeps it."""
    from ..ask import auth, users, voice_wake
    name = auth.account(getattr(request.state, "viewer", None))
    if not name:
        raise HTTPException(409, "no account: this browser keeps the choice")
    try:
        users.set_wake_name(name, voice_wake.valid_name(body.name) if body.name else None)
    except (users.UserError, voice_wake.NameError_) as e:
        raise HTTPException(400, str(e)) from None
    return {"wake_name": _wake_name_for(request)}


@ask_router.post("/ask/voice/phrases")
@ask_router.post("/api/ask/voice/phrases", dependencies=NAMED)
def ask_voice_phrases(request: Request, body: AskPhrasesBody):
    """THE PHRASES THAT COVER THE WAIT, a reader's choice (operator,
    2026-11-26/27, docs/notes/hands-free-voice.md §7: "it goes also in the
    regular user's settings"): kept with the account, for EVERY reader with
    one, admin or not; 409 without an account — the browser keeps it."""
    from ..ask import auth, users
    name = auth.account(getattr(request.state, "viewer", None))
    if not name:
        raise HTTPException(409, "no account: this browser keeps the choice")
    try:
        return {"phrases": users.set_phrases(name, body.on).phrases}
    except users.UserError as e:
        raise HTTPException(400, str(e)) from None


@ask_router.get("/ask/followups")
@ask_router.get("/api/ask/followups")
def ask_followups(request: Request):
    """THE SUGGESTED FOLLOW-UP QUESTIONS, the reader's choice (docs/notes/
    hands-free-voice.md §10.2, Decision 6): `on` — the account's, None where
    it keeps none (then the browser's; off by default) — `account`, and this
    node's week: `picked` of the `made` suggestions (the query log)."""
    from ..ask import auth, followups, users
    name = auth.account(getattr(request.state, "viewer", None))
    return {"on": users.followups_of(name), "account": name, **followups.week(db.control())}


@ask_router.post("/ask/followups")
@ask_router.post("/api/ask/followups", dependencies=NAMED)
def ask_followups_choose(request: Request, body: AskFollowupsBody):
    """The reader's choice of the suggested follow-ups, kept with the account
    (app/ask/users.py `set_followups`); 409 without one — the browser keeps it."""
    from ..ask import auth, users
    name = auth.account(getattr(request.state, "viewer", None))
    if not name:
        raise HTTPException(409, "no account: this browser keeps the choice")
    try:
        return {"followups": users.set_followups(name, body.on).followups}
    except users.UserError as e:
        raise HTTPException(400, str(e)) from None


@ask_router.post("/ask/suggest")
@ask_router.post("/api/ask/suggest", dependencies=NAMED)
def ask_suggest(request: Request, body: AskSuggestBody):
    """TWO OR THREE FURTHER QUESTIONS for an answer just written (§10.2;
    operator, 2026-12-09, Q2 A: asked when the answer's TEXT ends): one call
    to the mode's chat model inside the question's claim (app/ask/followups.py
    `suggest`) — `{suggestions, by, ms, lang, spoken}`, `spoken` the sentence
    hands-free reads after the answer where its language is one of five.
    None shown is an answer too (`by` says why). The MODEL's questions: the
    page marks them so, nothing holds them but the query log's
    `ask-suggested` row, and the reader's earlier tally is said
    (`followups.opened`)."""
    from ..ask import followups, query_language, query_trace
    from ..rage import dispatch
    lang = (body.lang or "").strip() or query_language.guess(body.answer[:4000], query_language.guessable())
    # TRACED for an admin (app/ask/query_trace.py), its own line: the outcome and
    # `by`, the card and the model events beside it — the web log's
    # "followups:" line goes with the container (2026-12-10: a deploy
    # recreated it and the cause of "none" was lost)
    who, admin = query_trace.viewer_of(request)
    trace = query_trace.start("followups", "followups-" + secrets.token_hex(6), who, body.question, admin=admin)
    try:
        with dispatch.question(), query_trace.current(trace):
            got = followups.suggest(body.question, body.answer, lang)
    except BaseException as e:
        if trace is not None:
            trace.end(error=f"{type(e).__name__}: {e}")
        raise
    if trace is not None:
        trace.note(followups=got.as_dict(), lang=lang, answer_chars=len(body.answer))
        trace.end()
    # the node's own question first where a law is named without its year
    # (operator, 2026-12-11, A); `node` says how many are the node's
    shown, node = followups.with_node_questions(body.question, got, lang)
    followups.opened(_relay_owner(request), len(shown))
    if shown:
        db.log_query(db.control(), "ask-suggested", body.question, None, 0,
                     {"llm": got.ms, "total": got.ms}, len(shown), [])
    return {**got.as_dict(), "suggestions": shown, "node": node, "lang": lang,
            "spoken": followups.spoken(shown, lang)}


@ask_router.post("/ask/voice")
@ask_router.post("/api/ask/voice", dependencies=NAMED)
def ask_voice_choose(request: Request, body: AskVoiceBody):
    """The reader's account keeps the voice it chose (operator, 2026-11-11:
    "Shall a user account can choose it?"): every browser and client of the
    account hears it. 409 without an account — the browser keeps it."""
    from ..ask import auth, users, voice
    v = getattr(request.state, "viewer", None)
    name = auth.account(v)
    if not name:
        raise HTTPException(409, "no account: this browser keeps the voice")
    try:
        return voice.choose(name, body.voice, admin=auth.admin(v))
    except voice.NotAllowed as e:
        raise HTTPException(403, str(e)) from None
    except (ValueError, users.UserError) as e:
        raise HTTPException(400, str(e)) from None


# ---- speaker recognition: the reader's own voiceprint (docs/notes/
# speechbrain-stt-and-speaker-id.md §3.3 items 3-4; app/ask/speaker.py) ----------

def _voiceprint_owner(request: Request) -> str:
    """The account whose voiceprint this is: the reader's OWN token only —
    consent is theirs. The admin token, the depositor and a guest have no
    account, and an admin enrols nobody but themself."""
    from ..ask import auth
    name = auth.account(getattr(request.state, "viewer", None))
    if not name:
        raise HTTPException(403, "a voiceprint is kept with your own account: sign in with your own token")
    return name


@ask_router.get("/ask/voiceprint")
@ask_router.get("/api/ask/voiceprint")
def ask_voiceprint(request: Request):
    """Whether the reader has a voiceprint and when it was made — never the
    vector — and, where speaker recognition is set up, the consent text the
    page shows before it records and what a recording must be. Off (no
    `[models] speaker`): `available` false and why, in plain words."""
    from ..ask import auth, speaker, speaker_enrol, speaker_texts, voiceprints
    s = speaker.settings()
    name = auth.account(getattr(request.state, "viewer", None))
    out: dict = {"available": s is not None, "account": bool(name),
                 **voiceprints.status(name, s.model if s else None),
                 # somebody with no account, who gave their voice on this reader's phone
                 "companions": voiceprints.companions_status(name, s.model if s else None)}
    if s is None:
        return {**out, "why": speaker.OFF}
    return {**out, "consent": speaker.CONSENT_TEXT, "consent_sha256": speaker.consent_sha256(),
            "clips": list(speaker_enrol.CLIPS), "clip_seconds": list(speaker_enrol.CLIP_S),
            "speech_seconds": speaker_enrol.MIN_SPEECH_S,
            # the guided flow's texts, by language (app/ask/speaker_texts.py): the
            # consent shown, its sha256 sent back; one sentence per recording
            "consents": speaker.consents(), "companion_consents": speaker.companion_consents(),
            "sentences": {k: list(v) for k, v in speaker_texts.SENTENCES.items()}}


async def _enrolment(request: Request, companion: bool) -> JSONResponse:
    """The recordings of one enrolment, read and enrolled: the reader's own, or
    a companion's (`name` in the form) kept by the reader's account."""
    from starlette.concurrency import run_in_threadpool
    from ..ask import speaker, speaker_enrol, voiceprints
    owner = _voiceprint_owner(request)
    if speaker.settings() is None:
        raise HTTPException(409, speaker.OFF)
    if not request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
        raise HTTPException(400, "the recordings are multipart/form-data, `clip` each")
    try:
        declared = int(request.headers.get("content-length") or -1)
    except ValueError:
        declared = -1
    if declared < 0:
        raise HTTPException(411, "the recordings say their Content-Length")
    if declared > speaker_enrol.MAX_BYTES:
        raise HTTPException(413, f"at most {speaker_enrol.CLIPS[1]} recordings of "
                                 f"{speaker_enrol.CLIP_S[1]:.0f} s each")
    form = await request.form()
    try:
        clips = [await f.read(speaker_enrol.MAX_BYTES) for f in form.getlist("clip") if not isinstance(f, str)]
        consent = str(form.get("consent") or "")
        who = (str(form.get("name") or ""), owner) if companion else (owner, "")
    finally:
        await form.close()
    try:
        vp = await run_in_threadpool(speaker_enrol.enrol, who[0], clips, consent, who[1])
    except speaker_enrol.EnrolRefused as e:
        # which recording, so the page says it on that recording's own screen
        return JSONResponse({"detail": str(e), "clip": e.clip, "more": e.more}, status_code=422)
    print(f"{time.strftime('%H:%M:%S')} [voice] voiceprint of {vp.label} enrolled: {vp.clips} recordings, "
          f"{vp.seconds:.0f} s of speech", flush=True)
    return JSONResponse({**({"id": voiceprints.companion_id(vp.name), "name": vp.name} if companion else {}),
                         "enrolled": True, "enrolled_at": vp.enrolled_at})


@ask_router.post("/ask/voiceprint")
@ask_router.post("/api/ask/voiceprint", dependencies=NAMED)
async def ask_voiceprint_enrol(request: Request):
    """ENROLMENT, by the reader's own token: multipart, `clip` three to five
    times (the page's 16 kHz WAV, 4–15 s each) and `consent`, the sha256 of
    the consent text shown. The voiceprint replaces any earlier one; the
    recordings are not kept. A refusal says which recording and why."""
    return await _enrolment(request, companion=False)


@ask_router.post("/api/ask/voiceprint/companions", dependencies=NAMED)
async def ask_companion_enrol(request: Request):
    """A COMPANION'S VOICE (operator, 2026-12-26, "B"; app/ask/speaker_enrol.py):
    somebody with no account, on the reader's phone. As the reader's own, with
    `name` and the companion's own consent text (`companion_consents`). Known
    in this account's questions alone."""
    return await _enrolment(request, companion=True)


@ask_router.delete("/api/ask/voiceprint/companions/{id}", dependencies=NAMED)
def ask_companion_forget(id: str, request: Request):
    """One companion's voiceprint deleted, set up or not."""
    from ..ask import voiceprints
    owner = _voiceprint_owner(request)
    gone = voiceprints.forget_companion(owner, id)
    if gone:
        print(f"{time.strftime('%H:%M:%S')} [voice] voiceprint of a companion of {owner} deleted", flush=True)
    return {"enrolled": False, "forgotten": gone}


@ask_router.delete("/ask/voiceprint")
@ask_router.delete("/api/ask/voiceprint", dependencies=NAMED)
def ask_voiceprint_forget(request: Request):
    """The reader's voiceprint deleted, by their own token — whether speaker
    recognition is set up or not: deletion is always theirs."""
    from ..ask import voiceprints
    name = _voiceprint_owner(request)
    gone = voiceprints.forget(name)
    if gone:
        print(f"{time.strftime('%H:%M:%S')} [voice] voiceprint of {name} deleted by its reader", flush=True)
    return {"enrolled": False, "forgotten": gone}


@ask_router.post("/ask/pdf")
def ask_save_pdf(request: Request, body: AskPdf):
    """The Ask page's "save pdf" (operator, 2026-11-11; app/ask/ask_pdf.py): the
    question, the answer and every reference as the reader saw them, with
    the link to each original source and to this node's reader, as a PDF on
    the paper the reader's settings name (A4, or Letter). A download, laid
    out on this process's threads; 503 while CONCURRENT others are, or
    where the image has no PDF library."""
    from urllib.parse import urlsplit
    from ..ask import ask_pdf
    base = _public_base(request)
    when = ask_pdf.reader_time(body.tz)
    html = ask_pdf.build_html(body, base_url=base, node=urlsplit(base).netloc or base, when=when,
                              site=site_title_mod.title())
    try:
        pdf = ask_pdf.render(html)
    except (ask_pdf.Busy, ask_pdf.Unavailable) as e:
        raise HTTPException(503, str(e)) from None
    return Response(pdf, media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="{ask_pdf.filename(body.question, when)}"',
        "Cache-Control": "no-store"})


def _ask_annotations() -> list[dict]:
    """The annotations collections the Ask page offers as a choice (05 §5.3,
    amended 2026-10-19): each with the local name of the collection it
    annotates, so the chip can say what it is about. Never raises: a
    collection whose target this node does not hold is still listed."""
    from ..hold.codex import targets_of
    from ..rage import family
    # what the Ask page's reader may see (07 §7.8 `hidden`, 07 §7.4): its
    # chips name neither a hidden annotations collection nor a hidden or
    # deposit collection it applies to
    from ..ask import viewing
    served = collections_mod.load_all() if viewing.sees_all(viewing.current()) \
        else collections_mod.load_public()
    relatives = family.held_collections()
    out = []
    for a in collections_mod.seen(collections_mod.load_annotations()):
        targets = targets_of(a.codex)
        # every collection the claims apply to, its family included (app/rage/family.py)
        names = [n for t in targets for n in collection_card._applies_to(t.collection_id, served, relatives)]
        out.append({"name": a.name, "target": " + ".join(dict.fromkeys(names)) or None,
                    "applies_to": list(dict.fromkeys(names)),
                    "from_snapshot": ", ".join(t.from_snapshot for t in targets),
                    "title": a.title or a.codex.descriptive.title})
    return out


class TranslateBody(BaseModel):
    lang: str
    speed: bool = False        # the reader's Speed: kept for callers; the translation model either way (2026-12-12)
    items: list[dict]          # [{"id": ..., "text": ..., "src": <its language>}]


# (lang, text) -> translation. Toggling the drop-down back and forth must
# not pay the model twice; bounded so a long session cannot grow it.
#
# KEYED ON THE TEXT, not the item's id. It was (id, lang), and the answer's
# id is one fixed string for every question — so switching a SECOND answer
# into a language the first had been switched into was served the FIRST
# answer's translation. A key on what is translated cannot do that, and
# two items with one text (a title two hits share, "CHAPTER I") share one
# translation for free.
_translation_cache: dict = {}
_TRANSLATION_CACHE_MAX = 4000
#: retry batch size for items the model returned verbatim. Three, because
#: three is the size measured to work where eleven did not.
_RETRY_BATCH = 3
#: above this many characters an item is translated ALONE and streamed —
#: an entry in full, the answer; at or below it, batched like a title
_STREAM_OVER = 400


def _remember(lang: str, text: str, value: str) -> None:
    if len(_translation_cache) >= _TRANSLATION_CACHE_MAX:
        _translation_cache.clear()
    _translation_cache[(lang, text)] = value


def _log_translation(lang: str, items: int, got: int, cached: int, missed: int, secs: float,
                     cut: list[str] | None = None) -> None:
    """One log line per stream request, so what the page did with a
    translation can be read back from the web log (2026-10-28: the answer
    stayed untranslated and nothing recorded whether it was asked for,
    translated or missed). Through the node's own log (state/node.sqlite,
    `db.control`), as the query log is; never fatal."""
    try:
        con = db.control()
        try:
            db.log_event(con, "warn" if cut else "info", "translate",
                         f"stream into {lang}: {items} items — {got} translated ({cached} cached), "
                         f"{missed} missed, {secs:.1f} s"
                         + (f"; {len(cut)} cut short and shown in the original, not kept "
                            f"(the first: {cut[0]})" if cut else ""))
        finally:
            con.close()
    except Exception:   # noqa: BLE001 — a log line never fails the page
        pass


def _mt_items(lang: str, items: list[tuple[str, str, str]]
              ) -> tuple[dict[str, str], list[str]] | None:
    """(id, text, src) items through the translation model (app/engines/translate.py):
    ({id: translation}, missed ids), or None when it could not be asked — the
    caller then falls back to the chat model. An output equal to its input
    is a translation here: the model is deterministic, so a name that
    stays a name is its answer, not the chat model's copy-through."""
    if not items:
        return {}, []
    out: dict[str, str] = {}
    missed: list[str] = []
    # `[translate] reading` (operator, 2026-10-12): a text whose SOURCE
    # language has its own reading model goes there first, one at a time;
    # what it cannot translate joins TRANSLATE_MODEL's batch below
    rest: list[tuple[str, str, str]] = []
    for cid, text, src in items:
        model = mt.reading_model(src) if src != lang else None
        value = mt.translate_reading(model, text, src, lang) if model else None
        if value is None:
            rest.append((cid, text, src))
        else:
            out[cid] = value
            _remember(lang, text, value)
    if not rest:
        return out, missed
    got = mt.translate([(text, lang) for _cid, text, _src in rest])
    if not got:
        return (out, [cid for cid, _t, _s in rest]) if out else None
    for (cid, text, _src), value in zip(rest, got):
        if value is None:
            missed.append(cid)
            continue
        out[cid] = value
        _remember(lang, text, value)
    return out, missed


def _translate_items(body: TranslateBody) -> list[tuple[str, str, str]]:
    """(id, text, source language) for every item with something to say."""
    return [(str(i.get("id", "")), str(i.get("text", "")),
             str(i.get("src", "") or "?").lower())
            for i in body.items if str(i.get("text", "")).strip()]


def _translate_batch(lang: str, items: list[tuple[str, str, str]], use_mt: bool = True
                     ) -> tuple[dict[str, str], bool, list[str]]:
    """Short items into `lang`, batched: ({id: translation}, failed, missed).
    `failed` means nothing came back at all; `missed` names the items that
    did not while others did."""
    if use_mt and mt.available():
        via = _mt_items(lang, [it for it in items if (lang, it[1]) not in _translation_cache])
        if via is not None:
            got, missed = via
            done = {cid: got.get(cid) or _translation_cache.get((lang, text))
                    for cid, text, _src in items}
            done = {cid: v for cid, v in done.items() if v is not None}
            return done, not done and bool(missed), missed
    out: dict[str, str] = {}
    groups: dict[str, list[tuple[str, str]]] = {}
    for cid, text, src in items:
        hit = _translation_cache.get((lang, text))
        if hit is not None:
            out[cid] = hit
        else:
            # ONE BATCH PER SOURCE LANGUAGE. A mixed batch of SHORT items
            # comes back with some of them copied through untranslated —
            # measured on the node 2026-09-12: 11 titles in Chinese,
            # Greek, French, English and more returned 7 unchanged, while
            # the same English titles in an English-only batch translated
            # 3 of 3. Long passages do not show it (the mixed snippet
            # batch translates English fine), so the discriminator is
            # length, not language: a short phrase that already reads
            # well is "close enough" to leave, and grouping removes the
            # comparison that invites it.
            #
            # Two other fixes were tried first and MEASURED WORSE or
            # neutral: relaxing the prompt's "keep names as they are"
            # (which reads as covering titles) changed nothing, and
            # telling the model every item must come back translated took
            # unchanged from 7 to 9.
            groups.setdefault(src, []).append((cid, text))
    failed = False
    missed: list[str] = []
    retry: list[tuple[str, str]] = []
    if groups:
        # CONCURRENTLY: measured, not assumed — four calls to this node's
        # Ollama took 6.85 s of wall clock against 17.13 s of summed
        # parts. So grouping buys correctness AND cuts the wait that made
        # the switch look broken; serialising the groups would have paid
        # for the first with the second.
        def _one(batch: list[tuple[str, str]]) -> list[str | None]:
            return llm.translate_texts([t for _, t in batch], lang)

        order = list(groups.values())
        with ThreadPoolExecutor(max_workers=min(6, len(order))) as pool:
            results = list(pool.map(_one, order))

        pending: list[tuple[str, str]] = []
        translated: list[str | None] = []
        for batch, got in zip(order, results):
            if len(got) != len(batch):
                # this SOURCE LANGUAGE failed; the others may not have,
                # so its items are misses rather than everyone's failure
                missed.extend(cid for cid, _ in batch)
                continue
            pending.extend(batch)
            translated.extend(got)
        failed = not pending and bool(missed)
        if pending:
            for (cid, original), value in zip(pending, translated):
                # A DROPPED PASSAGE IS NEVER CACHED, and never reported as
                # a translation. `translate_texts` returns None for one,
                # and it used to return the original — which this then
                # stored as the translation, so the passage could never be
                # translated again for the life of the process.
                # Re-selecting the language could not repair it, which is
                # exactly what the switch is supposed to be able to do. A
                # value equal to its own input is refused too: the same
                # permanent-miss shape, arriving by a different route.
                if value is None or value == original:
                    missed.append(cid)
                    retry.append((cid, original))
                    continue
                out[cid] = value
                _remember(lang, original, value)

    # ONE RETRY, IN SMALL BATCHES — the correction loop, not a fourth
    # guess about the model. A batch that comes back with short items
    # copied through verbatim is the failure this endpoint keeps hitting,
    # and three attempts to predict it all missed: relaxing the prompt's
    # "keep names as they are" changed nothing, telling the model every
    # item must be translated made it WORSE (7 unchanged became 9), and
    # grouping by source language fixed the latency but not this.
    #
    # What IS established by measurement is that a SMALL batch works —
    # three English titles alone translated three of three, the same
    # three that a batch of eleven returned verbatim. So the copy-through
    # is detected (a value equal to its input already counts as a miss)
    # and just those items go back in threes. Whatever is still unchanged
    # after that is an honest miss and the page says so.
    if retry:
        chunks = [retry[i:i + _RETRY_BATCH] for i in range(0, len(retry), _RETRY_BATCH)]
        with ThreadPoolExecutor(max_workers=min(6, len(chunks))) as pool:
            second = list(pool.map(
                lambda b: llm.translate_texts([t for _, t in b], lang), chunks))
        for batch, got in zip(chunks, second):
            if len(got) != len(batch):
                continue
            for (cid, original), value in zip(batch, got):
                if value is None or value == original:
                    continue
                out[cid] = value
                missed = [m for m in missed if m != cid]
                _remember(lang, original, value)
    return out, failed, missed


@ask_router.post("/ask/translate")
@ask_router.post("/api/ask/translate", dependencies=NAMED)
def ask_translate(body: TranslateBody):
    """Translate result CONTENT into `lang` in one reply — never authors or
    ids, never the interface. The Ask page uses the streaming route below;
    this stays for a client that wants the whole answer at once. Failure
    degrades to the originals with `failed` set so the page can say so
    instead of pretending."""
    lang = body.lang.strip().lower()
    if not lang or lang == "original":
        return {"lang": lang, "items": {}, "failed": False}
    # `failed` stays a BOOL: it means "nothing came back", which is what
    # the page says "translation unavailable" about. `missed` is the
    # partial case — some passages translated, some did not — and the page
    # shows what it got and names the rest rather than discarding good
    # content for the sake of a uniform screen.
    from ..rage import dispatch
    with dispatch.question():            # the results' translation is a step of the question
        out, failed, missed = _translate_batch(lang, _translate_items(body))
    return {"lang": lang, "items": out, "failed": failed, "missed": missed}


@ask_router.post("/ask/translate/stream")
@ask_router.post("/api/ask/translate/stream", dependencies=NAMED)
def ask_translate_stream(body: TranslateBody):
    """Everything on the Ask page into `lang`, AS IT IS WRITTEN — one JSON
    object per line:

        {"id", "text"}      an item's finished translation
        {"id", "delta"}     the next piece of a long item's translation
        {"id", "missed"}    no usable translation: show the original
        {"done", "failed", "missed"}   the end; `failed` = nothing came back

    The entries are translated IN FULL (operator, 2026-09-18), and one
    whole chunk measured 58.6 s on the node — its first words after
    1.96 s. The node's Ollama runs one request at a time, so a page of
    entries is minutes of model time however it is split; what can be
    immediate is that the page starts changing at once. So: what is cached
    first, then the short items in one batch per source language (titles,
    chapters — the page is readable at a glance within seconds), then each
    long item streamed in the order the page sent them (the answer, then
    the entries by rank). A page that switches again aborts this request,
    and the model stops with it."""
    lang = body.lang.strip().lower()
    items = _translate_items(body)

    def line(obj: dict) -> str:
        return json.dumps(obj, ensure_ascii=False) + "\n"

    def gen():
        if not lang or lang == "original":
            yield line({"done": True, "failed": False, "missed": []})
            return
        t0 = time.monotonic()
        got = cached = 0
        missed: list[str] = []
        pending: list[tuple[str, str, str]] = []
        for cid, text, src in items:
            hit = _translation_cache.get((lang, text))
            if hit is not None:
                got += 1
                cached += 1
                yield line({"id": cid, "text": hit})
            else:
                pending.append((cid, text, src))
        if mt.available():
            # THE TRANSLATION MODEL, in the page's order and in rounds the
            # page can watch arrive: the short items in one call (titles,
            # headings — measured 1.1 s for six), the first long one alone
            # (the answer, or the top entry: 5.9 s for a whole 3.8 kB entry),
            # then the entries three at a time, each round a batch on the GPU.
            short = [it for it in pending if len(it[1]) <= _STREAM_OVER]
            long_ = [it for it in pending if len(it[1]) > _STREAM_OVER]
            rounds = ([short] if short else []) + [long_[:1]] * bool(long_) + \
                [long_[i:i + 3] for i in range(1, len(long_), 3)]
            pending = []
            for n, round_ in enumerate(rounds):
                via = _mt_items(lang, round_)
                if via is None:
                    # unreachable: what is left goes to the chat model below
                    pending = [it for r in rounds[n:] for it in r]
                    break
                out, round_missed = via
                for cid, _text, _src in round_:
                    if cid in out:
                        got += 1
                        yield line({"id": cid, "text": out[cid]})
                    else:
                        yield line({"id": cid, "missed": True})
                missed += round_missed
        short = [it for it in pending if len(it[1]) <= _STREAM_OVER]
        long_ = [it for it in pending if len(it[1]) > _STREAM_OVER]
        if short:
            # the translation model already failed or is not there
            out, _failed, short_missed = _translate_batch(lang, short, use_mt=False)
            for cid, _text, _src in short:
                if cid in out:
                    got += 1
                    yield line({"id": cid, "text": out[cid]})
            for cid in short_missed:
                yield line({"id": cid, "missed": True})
            missed += short_missed
        # A MODEL THAT CANNOT BE REACHED IS ASKED ONCE, not once per entry:
        # a call that raised before writing a word marks the rest missed
        # instead of queueing each behind the same failure.
        down = False
        cut: list[str] = []          # why each stream that did not end whole did not
        for cid, text, _src in long_:
            if down:
                missed.append(cid)
                yield line({"id": cid, "missed": True})
                continue
            parts: list[str] = []
            # WHOLE OR A MISS: only a stream that reached its end is shown as
            # the passage's translation and kept for the next reader. One the
            # model server cut (`llm.StreamCut`: an error in mid-stream, a
            # cap, a stream closed early) or that failed under way was, until
            # 2026-11-25, joined from what had arrived and remembered as whole.
            whole = False
            try:
                for delta in llm.translate_stream(text, lang):
                    parts.append(delta)
                    yield line({"id": cid, "delta": delta})
                whole = True
            except Exception as e:   # noqa: BLE001 — the item is a miss, the page says so
                down = not parts
                cut.append(f"{type(e).__name__}: {e}"[:200])
            value = "".join(parts).strip()
            if whole and llm.is_translation(value, text, lang):
                _remember(lang, text, value)
                got += 1
                yield line({"id": cid, "text": value})
            else:
                missed.append(cid)
                yield line({"id": cid, "missed": True})
        _log_translation(lang, len(items), got, cached, len(missed), time.monotonic() - t0, cut)
        yield line({"done": True, "failed": got == 0 and bool(missed), "missed": missed})

    def held():
        # the results' translation is a step of the question: its claim is
        # held while the stream writes, and lingers after it
        # (docs/notes/ask-card-workflow.md spec 6)
        from ..rage import dispatch
        with dispatch.question():
            yield from gen()
    return StreamingResponse(held(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


def _native(id: str) -> int:
    """A document's id as a result gives it: its `uid`, or the number in it."""
    try:
        return int(id.rpartition(":")[2])
    except ValueError:
        raise HTTPException(400, f"id is a result's uid, or its number: {id[:80]!r}") from None


@ask_router.get("/api/ask/document")
def document(collection: str, id: str, hl: str = ""):
    """The document behind a hit (07 §7.4): the whole text in its chunks, the
    footnotes at their markers, each picture mentioned, the credit its
    licence asks for; `highlights`, the chunk ids of `hl` it holds."""
    c, doc = _document(collection, _native(id))
    here = {ch.get("chunk_id") for ch in doc.get("chunks") or []}
    return {"collection": c.name, "label": display_names.label(c.name), "source": collection_card._plugin_label(c.plugin),
            "highlights": [h for h in hl.split(",") if h in here], **doc}


@ask_router.get("/read/{collection}/{book_id}", response_class=HTMLResponse)
def read_document(request: Request, collection: str, book_id: int,
                  hl: str = "", fragment: int = 0):
    """The document behind a hit — whole text from the index stores, the
    highlighted chunk(s) `hl` (comma-separated chunk ids) marked. Open
    like Ask (reader-facing). `fragment=1` returns the inner HTML for the
    in-page reader panel; without it, a standalone page."""
    c, doc = _document(collection, book_id)
    highlights = [h for h in hl.split(",") if h]
    return TEMPLATES.TemplateResponse(request, "reader.html", {
        "active": "ask", "collection": c.name, "book_id": book_id,
        "doc": doc, "highlights": highlights, "fragment": bool(fragment),
        "plugin_label": collection_card._plugin_label(c.plugin)})


def _document(collection: str, book_id: int):
    """A document as a reader is given it, page or API: (its collection, the
    document); 404 not held, 403 its terms not acknowledged."""
    from ..ask import reader
    c = reader.collection_by_name(collection)
    if c is None:
        raise HTTPException(404, f"no such collection: {collection}")
    # invariant 9: the whole text, to anyone who can reach Ask — the most
    # exposed door of all, and it never asked (audit, 2026-09-13)
    _refuse_withheld(c, "its text is read")
    doc = reader.document(c, book_id)
    if doc is None:
        raise HTTPException(404, f"{collection} does not hold #{book_id}")
    reader.footnotes(doc)               # a book's notes at their markers: a view
    _reader_plates(c, doc)
    _reader_attribution(c, doc)
    return c, doc


def _reader_attribution(collection, doc: dict) -> None:
    """What the licence makes a condition, on the reader as on the hit
    (docs/notes/collection-fields.md §1.4, D2; app/ask/pictures.py
    `attributions`): the notice this node indexed, else the snapshot's
    record, else the plugin's provider and licence. Nothing for a plugin
    that declares none; never fatal."""
    from ..ask import pictures
    plugin = pictures._plugin(collection)
    uid = str((doc.get("header") or {}).get("uid") or "")
    if not uid or not callable(getattr(plugin, "attribution", None)):
        return
    try:
        doc["header"]["attribution"] = pictures.attributions_of(collection, [uid]).get(uid)
    except Exception:   # noqa: BLE001 — the plugin's bare line rather than nothing
        doc["header"]["attribution"] = pictures.attribution(plugin, None)


def _reader_plates(collection, doc: dict) -> None:
    """Every picture a paragraph of the reader mentions, drawn or linked —
    the reader's half of `_attach_plates` (operator, 2026-10-22: "pictures
    are still missing in the reader"). Each `[Illustration…]` marker of a
    chunk gets its placed plate when the collection's records carry plates
    and this node holds it (`figures.for_record`, the same placement as a
    hit's), else a link to the origin's page that shows it. A red-class
    collection's plates are never served (04 §4.4): its markers are linked
    only. A placement that cannot be read links every marker; never fatal."""
    from ..ask import reader
    from ..ask import figures as figures_mod
    chunks = doc.get("chunks") or []
    if not any("[Illustration" in str(ch.get("text") or "") for ch in chunks):
        return
    header = doc.get("header") or {}
    link = reader.illustrated_url(str(header.get("source") or collection.plugin),
                                  {"native_id": header.get("native_id"), "lang": header.get("lang"),
                                   "title": header.get("title")}) or header.get("origin_url")
    per_seq: dict = {}
    codex = getattr(collection, "codex", None)
    if (codex is not None and int(getattr(codex, "record_line", 1) or 1) >= 2
            and codex.license.cls != "red" and header.get("uid")):
        try:
            from ..ask import results as ask_results
            from ..hold import collection as col
            from ..share import seeder
            tree = col.shard_dir_of(ask_results._root(), collection.name)
            got = figures_mod.record_of(tree, seeder.cached_snapshot(tree), str(header["uid"]),
                                        figures_mod._order(codex))
            if got is not None:
                record, shard = got
                per_seq = figures_mod.for_record(collection, record, figures_mod.held_hashes(tree, shard))
        except Exception:   # noqa: BLE001 — a placement that cannot be read: every marker linked
            per_seq = {}
    for ch in chunks:
        text = str(ch.get("text") or "")
        if "[Illustration" in text:
            try:
                figs = per_seq.get(int(ch.get("seq")))
            except (TypeError, ValueError):
                figs = None
            ch["plates"] = figures_mod.mentions(text, figs, link=link)


@ask_router.get("/api/ask/document/screen")
def document_screen(collection: str, id: str, hl: str = "", chars: int = 3000):
    """`GET /api/ask/document`'s first screen, to translate ahead (07 §7.4)."""
    return read_screen(collection, _native(id), hl, chars)


@ask_router.get("/read/{collection}/{book_id}/screen")
def read_screen(collection: str, book_id: int, hl: str = "", chars: int = 3000):
    """What the reader panel shows first when this hit is opened, as the
    texts to translate ahead of the click (reader.first_screen) — the Ask
    page's third round of translation, after the answer and the entries'
    visible text (operator, 2026-10-21). Open like `/read`, and refused
    like it where the text is withheld (invariant 9)."""
    from ..ask import reader
    c = reader.collection_by_name(collection)
    if c is None:
        raise HTTPException(404, f"no such collection: {collection}")
    _refuse_withheld(c, "its text is read")
    doc = reader.document(c, book_id)
    if doc is None:
        raise HTTPException(404, f"{collection} does not hold #{book_id}")
    reader.footnotes(doc)               # what the page renders, so what is translated
    chars = max(200, min(int(chars), 20000))
    return JSONResponse({"lang": (doc["header"].get("lang") or "?").lower(),
                         "texts": reader.first_screen(doc, [h for h in hl.split(",") if h], chars)})


@ask_router.get("/app/{page:path}", response_class=HTMLResponse)
def gui(page: str):
    """THE NEW WEB INTERFACE'S SHELL (07 §7.4 "Every route is public"; gui/):
    one file for every address of its pages, with no data in it — the page asks
    the public API, which refuses whom it must. Beside the old pages, under
    `/app/`, until it has replaced them all. Built by the image (Dockerfile,
    stage `gui`); its files are named by their content, this one is asked again
    at each visit, so a deploy is seen at once."""
    try:
        shell = (APP_DIR / "static" / "gui" / "index.html").read_text(encoding="utf-8")
    except FileNotFoundError:
        return HTMLResponse("<p>The new web interface is not built in this copy of Louise: "
                            "<code>npm ci && npm run build</code> in <code>gui/</code> builds it.</p>", status_code=503)
    return HTMLResponse(shell, headers={"Cache-Control": "no-cache"})


@ask_router.get("/help", response_class=HTMLResponse)
def help_page(request: Request):
    """Platform + UI documentation. Open like Ask: help must be readable
    BEFORE login (it explains how login works)."""
    return TEMPLATES.TemplateResponse(request, "help.html", {"active": "help"})


@ask_router.post("/ask/query", response_class=HTMLResponse)
async def ask_query(request: Request, body: AskQueryBody):
    """The Ask page's search, stopped if the page's request goes — a reader
    who asks again, or closes the tab, leaves no search running for nobody
    (app/ask/cancel.py)."""
    from ..ask import query_trace
    who, admin = query_trace.viewer_of(request)
    # off the event loop: a trace reads the node's collections at its start
    from starlette.concurrency import run_in_threadpool
    trace = await run_in_threadpool(query_trace.start, "search", "query-" + secrets.token_hex(6), who, body.query,
                                    admin=admin)
    try:
        result = await cancel.while_connected(request, query_trace.within, trace, _ask_result, body)
    except cancel.Cancelled:
        if trace is not None:
            trace.end(error="cancelled: the page's request went")
        return Response(status_code=499)
    except BaseException as e:
        if trace is not None:
            trace.end(error=f"{type(e).__name__}: {e}")
        raise
    debug_log.note(stages=result.get("timings"))
    sid = keep_search(body.query, result)
    if trace is not None:
        trace.mark("search_done")
        trace.search_id = sid
        trace.note(speed=body.speed, collections=body.collections, timings=result.get("timings"),
                   results=query_trace.hits_of(result),
                   **query_trace.kind_of(result), **query_trace.condensed_of(result))
        trace.end()
    resp = TEMPLATES.TemplateResponse(request, "_ask_results.html", {"result": result})
    resp.headers["X-Louise-Search"] = sid
    return resp


# ---- the relay: the page's questions as jobs (operator, 2026-10-28) ----------
#
# "Prepare a web proxy so that the web gui session is not reset by the
# browser dropping a query. Also if the query is stuck or dropped I should
# see a notification in the gui." The page starts a job here and listens to
# it as Server-Sent Events; a connection the browser drops is picked up
# again where it stopped (the page's `?after=`, or `Last-Event-ID`), a reload finds the job again, and
# a job that is stuck or dropped says so (app/ask/relay.py). /ask/query and
# /v1/chat/completions stay as they are for every other client.

class RelayBody(BaseModel):
    #: `ahead`: a suggested follow-up searched before anyone asks it (app/ask/followups.py)
    kind: str = Field(pattern="^(search|answer|ahead)$")
    search: AskQueryBody | None = None
    answer: dict | None = None          # /v1/chat/completions' body (api.ChatBody)
    replaces: list[str] = []            # this page's earlier jobs, cancelled first
    #: A SUGGESTION PICKED (a search job): the `ahead` job that searched it —
    #: its result shown at once, waited for, or searched fresh (`_relay_pick`).
    #: A typed question never sends it.
    reuse: str | None = Field(default=None, max_length=64)
    #: A CHECK THAT THE NODE ANSWERS, NOT A PERSON'S QUESTION (2026-12-03: the
    #: deploy's own proof query lingered QUESTION_LINGER_S, and the worker's
    #: embedding stood aside for 5 min after every deploy): the claim is held
    #: while it runs, as any question's, and does not linger after it
    probe: bool = False


class RelayApiBody(RelayBody):
    """`/api/ask/relay`'s: its search is `/api/ask/search`'s body (07 §7.4)."""
    search: ask_api.SearchBody | None = None


def _relay_owner(request: Request) -> str:
    from ..ask import question_chain
    return question_chain.owner_of(getattr(request.state, "viewer", None))


def _question_collections(names: list[str] | None) -> list:
    """The collections a search will ask (the search itself refuses a name
    it does not hold, and says so): [] when they cannot be told."""
    try:
        return query_service.resolve_collections(names)
    except Exception:   # noqa: BLE001
        return []


def _note_scope(cols: list) -> None:
    """The collections this question searches, recorded for the keeper
    (app/store/node_state.py `set_last_question_scope`). A record not written
    costs the next preload, never the question."""
    from ..store import node_state
    try:
        node_state.set_last_question_scope(c.name for c in cols)
    except Exception as e:   # noqa: BLE001
        print(f"{time.strftime('%H:%M:%S')} [web warn:ask] the question's collections not recorded for the "
              f"keeper: {type(e).__name__}: {str(e)[:200]}", flush=True)


def _say_search_timings(body: AskQueryBody, result: dict, what: str = "search") -> str:
    """ONE LINE PER ASK SEARCH, its steps in ms (München, 2026-11-09: a
    41-46 s search with at most one cold load, and nothing said where the
    rest went): languages (the chat model's reading and the query's
    translation), then catalog, fts, dense and rerank, and the slowest
    collection of each leg. The timings were measured all along
    (app/ask/retrieval.py) and returned, never written."""
    t = result.get("timings") or {}
    per = t.get("per_collection") or {}

    def slowest(leg: str) -> str:
        got = [(v.get(leg, 0.0), name) for name, v in per.items() if isinstance(v, dict)]
        if not got:
            return ""
        ms, name = max(got)
        return f" ({name} {ms:,.0f})"
    line = (f"[info:ask] {what} {t.get('total', 0):,.0f} ms"
            f" ({'speed' if body.speed else 'quality'}{', quick text' if body.quick else ''}, "
            f"{len(result.get('hits') or [])} hits): "
            f"languages {t.get('languages', 0):,.0f}"
            + "".join(f", {leg} {t.get(leg, 0):,.0f}{slowest(leg)}" for leg in ("catalog", "fts", "dense"))
            + f", rerank {t.get('rerank', 0):,.0f}" + _rerank_verdict(result) + _rerank_parts_said(t))
    print(line, flush=True)
    return line


def _rerank_parts_said(timings: dict) -> str:
    """WHAT THE RERANK WAS MADE OF, on the same line (München, 2026-11-25: a
    question at "rerank 20,000" in query mode, and nothing to tell five
    lists of four seconds from one list of twenty, the model's answers from
    the cut of the texts to its window, or the grouping of the works): per
    list, slowest first, its ms, the records judged, the texts and
    characters sent in how many calls, and the ms of each part that is not
    small — the reranker's answers, the load where one was paid, the cut,
    the works. Lists that share a reranker ran one after the other."""
    parts = timings.get("rerank_parts")
    if not isinstance(parts, dict) or not parts:
        return ""
    out = []
    for name, p in sorted(parts.items(), key=lambda kv: -float((kv[1] or {}).get("rerank") or 0)):
        if not isinstance(p, dict) or not p.get("records"):
            continue
        detail = [f"answers {p.get('call_ms', 0):,.0f}"]
        detail += [f"{label} {p[key]:,.0f}" for key, label in (("warm_ms", "load"), ("fit_ms", "cut"))
                   if float(p.get(key) or 0) >= 50.0]
        if float(p.get("works_ms") or 0) >= 50.0:
            # ...and what the works were made of (the node, 2026-11-26: "works
            # 18,792" for wikipedia on a first question, and nothing to tell
            # the claims walked from the passages looked up)
            inside = [f"{label} {p[key]:,.0f}" for key, label in (
                ("works_claims_ms", "claims"), ("works_facts_ms", "facts")) if float(p.get(key) or 0) >= 50.0]
            if float(p.get("works_passages_ms") or 0) >= 50.0:
                inside.append(f"passages {p['works_passages_ms']:,.0f}"
                              + (f" for {p['works_passages_n']} edition(s)" if p.get("works_passages_n") else ""))
            detail.append(f"works {p['works_ms']:,.0f}" + (f" [{', '.join(inside)}]" if inside else ""))
        out.append(f"{name} {p.get('rerank', 0):,.0f} ({p.get('records', 0)} records, {p.get('texts', 0)} texts, "
                   f"{p.get('chars', 0) / 1000:,.0f}k chars, {p.get('calls', 0)} call(s): {', '.join(detail)})")
    return f"; rerank by list: {'; '.join(out)}" if out else ""


def _rerank_verdict(result: dict) -> str:
    """WHETHER EACH LIST WAS RERANKED, said on the search's line (München,
    2026-11-10: rerank 7-20 s fell to 1-12 ms with no line saying whether
    the reranker had been called; a list kept in its fused order is lower
    quality and must never be silent, 05 §5.6). The reasons are the ones the
    result already carries (`rerank_withheld`); a list with no reranker
    configured, or no hits, is "none"."""
    done = result.get("reranked")
    if isinstance(done, bool):
        done = {"": done}
    if not isinstance(done, dict) or not done:
        return ""
    why = {w.get("collection"): w.get("reason") for w in (result.get("rerank_withheld") or [])
           if isinstance(w, dict)}
    kept = [n for n, ok in done.items() if not ok]
    if not kept:
        return f" — reranked: all {len(done)}"
    return (f" — reranked {len(done) - len(kept)} of {len(done)}; fused order kept for "
            + "; ".join(f"{n or 'the list'}: {why.get(n) or 'no reranker or no hits'}"[:200] for n in kept))


def _relayed(body: "AskQueryBody | ask_api.SearchBody") -> tuple[dict, dict]:
    """A relay search and its `result` event. `/api/ask/relay`'s is the answer
    of `/api/ask/search` as JSON (07 §7.4); the old page's its HTML, until the
    old web interface goes."""
    if isinstance(body, ask_api.SearchBody):
        held: dict = {}

        def keep(asked: str, result: dict) -> str:
            held.update(result)
            return keep_search(asked, result)
        out = ask_api.searched(body, keep)
        _log_question(held.get("query") or body.query, body, held)
        return held, {"result": out, "search_id": out["search_id"], "hits": len(held["hits"])}
    result = _ask_result(body)
    html = TEMPLATES.env.get_template("_ask_results.html").render(result=result)
    return result, {"html": html, "search_id": keep_search(body.query, result), "hits": len(result.get("hits") or [])}


def _relay_search(job: relay.Job, body: AskQueryBody, admin: bool | None = None) -> None:
    # THE CARD FOR THE QUESTION (docs/notes/ask-card-workflow.md spec 3–4;
    # app/ask/question_card.py): room for the query encoders before, the answer's
    # models after — behind, so the results are not held
    from ..ask import question_card, query_trace
    # an admin's question, traced for timing and quality (app/ask/query_trace.py)
    trace = query_trace.start("search", job.id, job.owner, body.query, admin=admin)
    try:
        # the models it asks noted in its line (query_trace `current`)
        result = query_trace.within(trace, _relay_search_traced, job, body, trace)
    except BaseException as e:
        if trace is not None:
            trace.end(error=f"{type(e).__name__}: {e}")
        raise
    if trace is not None:
        trace.note(speed=body.speed, collections=body.collections, timings=result.get("timings"),
                   reranked=result.get("reranked"), rerank_withheld=result.get("rerank_withheld"),
                   results=query_trace.hits_of(result),
                   **query_trace.kind_of(result), **query_trace.condensed_of(result))
        trace.end()


def _relay_search_traced(job: relay.Job, body: AskQueryBody, trace) -> dict:
    from ..ask import question_card
    cols = _question_collections(body.collections)
    # THE SELECTION IS THE LAST QUESTION'S (operator, 2026-12-23, "B"; docs/notes/room-order.md §4.5):
    # in query mode the keeper preloads only these collections' query encoders and rerankers
    _note_scope(cols)
    # the question's chain at its search: its stages' models kept by it (app/ask/question_chain.py)
    question_card.chain_search(job.owner, cols, speed=body.speed)
    question_card.before_search(cols, speed=body.speed)
    # every model the question will meet, loaded ahead of its stage in the
    # room measured (operator, 2026-11-24; question_card.load_ahead)
    ahead = question_card.load_ahead(cols, speed=body.speed)
    try:
        result, said = _relayed(body)
    finally:
        ahead.stop()
    if trace is not None:
        trace.mark("search_done")
    question_card.after_search(cols, speed=body.speed, ahead=ahead)
    _say_search_timings(body, result)
    job.timings = result.get("timings")
    if trace is not None:
        trace.search_id = said["search_id"]
    job.emit("result", **said)
    return result


def _relay_ahead(job: relay.Job, body: AskQueryBody) -> None:
    """A SUGGESTED FOLLOW-UP, SEARCHED BEFORE ANYONE ASKS IT (app/ask/followups.py
    `run`: its turn, the card free of any person, `dispatch.ahead()`). Its
    result is kept as a search's (`keep_search`) and said as one; nothing of
    the card is arranged for it (question_card: that is a person's question's)."""
    def work() -> tuple[dict, dict]:
        with _logged_as("ask-ahead"):
            return _relayed(body)
    try:
        result, said = followups.run(job, work)
    except followups.NotStarted as e:
        job.reason = str(e)
        raise cancel.Cancelled() from None
    _say_search_timings(body, result, what="search ahead")
    job.emit("result", **said)


def _ahead_result(pre: relay.Job, query: str) -> dict | None:
    """The pre-run's `result` event, while its kept search still answers this
    very question for this reader (`kept_search`); None otherwise."""
    for ev in reversed(pre.since(0)):
        if ev.kind == "result":
            sid = ev.data.get("search_id")
            if kept_search(sid, query) is not None:
                return ev.data
            return None
    return None


#: how often a pick waiting for its pre-run looks again
PICK_POLL_S = 0.05


def _search_settings(body: AskQueryBody) -> dict:
    """What a search's result depends on beside its words: every field of the
    request but the question and the conversation before it. A search made
    ahead is reused for a pick only under the same (text-image-search.md §4:
    a switch changed between the question and the pick — Speed, Text /
    Images / Both — was shown the old settings' result)."""
    return body.model_dump(exclude={"query", "history"})


def _relay_pick(job: relay.Job, body: AskQueryBody, reuse: str, admin: bool | None = None) -> None:
    """A SUGGESTION PICKED (app/ask/followups.py): its pre-run's result at once
    when it has ended; waited for — PROMOTED to the person's levels — while it
    runs; searched fresh when it never started, was cancelled or failed.
    Logged as `ask-pick`, and one line says which it was."""
    pre = relay.get(reuse, job.owner)
    if pre is not None and pre.kind != "ahead":
        pre = None
    why = "no search made ahead"
    if pre is not None and pre.settings is not None and pre.settings != _search_settings(body):
        if pre.state == relay.RUNNING:
            relay.cancel_job(reuse, job.owner, "picked under other settings")
        pre, why = None, "the search's settings changed since it was searched ahead"
    if pre is not None:
        state = followups.state_of(reuse)
        waited = 0.0
        if pre.state == relay.RUNNING and state == "running" and followups.promote(reuse):
            t0 = time.monotonic()
            while pre.state == relay.RUNNING:
                cancel.checkpoint()            # Abort ends the wait; the pre-run goes on
                time.sleep(PICK_POLL_S)
            waited = time.monotonic() - t0
        got = _ahead_result(pre, body.query) if pre.state == relay.DONE else None
        if got is not None and ("result" in got) != isinstance(body, ask_api.SearchBody):
            got = None                          # the other page's shape: searched fresh
        if got is not None:
            job.emit("result", **got)
            kept = kept_search(got["search_id"], body.query) or {}
            db.log_query(db.control(), "ask-pick", body.query, body.mode, body.limit, {"total": 0.0},
                         len(kept.get("hits") or []),
                         query_service.source_qualified_ids(kept.get("hits") or []))
            if waited:
                followups.said_pick("waited", waited)
            else:
                followups.said_pick("reused", followups.search_ms(reuse) / 1000.0)
            return
        if pre.state == relay.RUNNING:
            relay.cancel_job(reuse, job.owner, "picked before it started")
            why = "it had not started"
        elif pre.state == relay.DONE:
            why = "its result is gone"
        else:
            why = pre.reason or pre.state
    followups.said_pick("fresh", why=why)
    with _logged_as("ask-pick"):
        _relay_search(job, body, admin)


def _relay_answer_job(job: relay.Job, chat, admin: bool | None = None) -> None:
    """`_relay_answer`, an admin's traced (app/ask/query_trace.py) and joined to
    its search by `search_id`."""
    from . import api
    from ..ask import query_trace
    user = [m for m in chat.messages if m.get("role") == "user"]
    query = api._text_of(user[-1].get("content", "")) if user else ""
    trace = query_trace.start("answer", job.id, job.owner, query, admin=admin, search_id=chat.search_id)
    # the question's chain at its answer; written (or not), the chain's first model is loaded again for
    # the next question (operator, 2026-12-10, item 3; app/ask/question_chain.py `end`)
    from ..ask import question_card, question_chain
    question_card.chain_answer(job.owner)
    try:
        query_trace.within(trace, _relay_answer, job, chat, trace)
    except BaseException as e:
        if trace is not None:
            trace.end(error=f"{type(e).__name__}: {e}")
        raise
    finally:
        question_chain.end(job.owner)
    if trace is not None:
        trace.end()


def _relay_answer(job: relay.Job, chat, trace=None) -> None:
    """The answer as /v1/chat/completions writes it (`api.answer_parts`), its
    words relayed as `delta` events. Each word is progress; a keepalive is
    not (a model that writes nothing for STUCK_S is stuck)."""
    from . import api
    from ..ask import query_trace
    user = [m for m in chat.messages if m.get("role") == "user"]
    if not user:
        raise ValueError("no user message")
    query = api._text_of(user[-1].get("content", ""))
    t0 = time.time()
    kept = kept_search(chat.search_id, query)
    if kept is not None:
        result = {**kept, "timings": {"total": 0.0, "search": "reused"}}
    else:
        # a follow-up searched standing alone, as /v1 does it (app/ask/condense.py)
        standing = condense.standalone(condense.turns_of(chat.messages), query)
        result = condense.mark(api._run_search(
            api.collections_for_model(chat.model, chat.collections), standing.text, chat.limit, "hybrid", True,
            verify=chat.verify, rerank_depth=chat.rerank_depth, all_languages=chat.all_languages,
            kind=chat.kind,
            **({"search_in": chat.search_in} if chat.search_in != "text" else {}),
            **({"show_in": chat.answer_lang} if chat.answer_lang else {}),
            **({"annotations": chat.annotations} if chat.annotations is not None else {})), standing)
    if trace is not None:
        trace.mark("search_done")
        trace.note(search_reused=kept is not None, model=chat.model, collections=chat.collections,
                   answer_lang=chat.answer_lang, timings=result.get("timings"),
                   results=query_trace.hits_of(result),
                   **query_trace.kind_of(result), **query_trace.condensed_of(result))
    job.touch("answer: waiting for the model")
    with contextlib.closing(api.answer_parts(chat, query, result, t0)) as parts:
        for kind, value in parts:
            job.token.check()               # cancelled: closing() stops the model writing
            if kind == "delta":
                job.touch("answer")
                if trace is not None:
                    trace.word(value)
                job.emit("delta", text=value)
            elif kind == "reading":
                # the sources read as older language: their badges on the page
                job.emit("reading", sources=value)
            elif kind == "read":
                # how many of the sources the answer was given (api._fit_answer):
                # the others are marked on the page and in its PDF
                job.emit("read", count=value)
                if trace is not None:
                    trace.note(read=value)
            elif kind == "timings":
                # where the answer's time went, the server's own counts (llm.StreamEnd.timings)
                if trace is not None:
                    trace.note(answer_timings=value)
            elif kind == "cut":
                if trace is not None:
                    trace.mark("cut")
                    trace.note(cut=str(value))
                job.emit("delta", text=f"\n[answer cut: {value}]")
                job.emit("cut", why=value)


def _as_question(fn, job, arg, *, probe: bool = False):
    """A relay job as ONE question on the card (app/rage/dispatch.py
    `question`): the claim held from its first step to its last — and, for a
    person's, QUESTION_LINGER_S after it; a probe's (`RelayBody.probe`) not."""
    from ..rage import dispatch
    with dispatch.question(linger=0.0 if probe else None):
        return fn(job, arg)


#: what the page sends of the sentences just read, for the echo guard
HEARD_SAID_CHARS = 4000
#: a clip this long at most (hands-free cuts at 20 s): 16 kHz mono 16-bit
HEARD_MAX_BYTES = 2 * 1024 * 1024
#: ONE deadline for a hands-free clip's VAD and STT together, under the
#: page's 15 s (voice.js HF_CLIP_MAX_MS): the slot is free before the page's
#: next clip comes (architecture's reads of 394fbc0e, A, and 3e13830d, 2)
HEARD_DEADLINE_S = 12.0
#: the pages without an account written down at once, each by its own id
#: (architecture's read of 3e13830d, 3: two phones in one house)
HEARD_PAGES_MAX = 4
#: the viewers whose clip is being written down now: ONE at a time each — a
#: clip arriving meanwhile answers 429, and the page keeps listening (a slow
#: STT would otherwise get ~12 calls a page on the shared thread pool)
_heard_busy: set[str] = set()
_heard_lock = threading.Lock()


@ask_router.post("/ask/voice/heard")
@ask_router.post("/api/ask/voice/heard", dependencies=NAMED)
async def ask_voice_heard(request: Request):
    """HANDS-FREE, ONE UTTERANCE (docs/notes/hands-free-voice.md step 1;
    operator, 2026-11-27: 1A, 2A, 3): multipart `file` (the page's 16 kHz
    WAV), `language` (the page's), `follow` ("1" within the continuation
    window), `said` (the sentences just read, for the echo guard),
    `choices` (the suggested follow-ups showing, 0–3: a number is a pick). The
    node's VAD and STT write it (app/ask/transcribe.py) and app/ask/voice_wake.py
    says what it is: `{addressed, command, text}`.

    PRIVACY: an utterance not addressed is answered with no text, and its
    words are never logged, kept or traced — nor on the error path. The one
    line a clip writes (`[voice] heard …`) carries its length, the VAD's
    outcome, the STT's seconds and the outcome: counts München reads by the
    hour, never words. An addressed utterance keeps the question open
    (/ask/active's claim); an open microphone alone never does.

    THE SPEAKER (docs/notes/speechbrain-stt-and-speaker-id.md §3.3 item 5):
    where `[models] speaker` names a model and a voiceprint of it exists, the
    clip's speech is EMBEDDED beside the STT (app/ask/speaker.py), never
    delaying the transcript — every utterance of 1.5 s or more, since only
    its transcript says whether it is a question: one encoder call per
    overheard utterance, the accepted price. It is COMPARED with the
    voiceprints for a QUESTION only (`ident.decided`), whose answer then
    carries `speaker` (an account's name, or null) and, with a name,
    `speaker_settings` — what a name changes and nothing more
    (`speaker.effects`) — and writes one `[voice] speaker` line, names and
    scores only. An overheard utterance or a command is never compared, never
    named, and writes no line."""
    from starlette.concurrency import run_in_threadpool
    from ..ask import speaker, transcribe, voice as node_voice, voice_wake
    from ..rage import dispatch
    if not request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
        raise HTTPException(400, "the upload is multipart/form-data with a `file` field")
    try:
        declared = int(request.headers.get("content-length") or -1)
    except ValueError:
        declared = -1
    if declared < 0:
        # a chunked upload would be spooled whatever its size: a browser always says it
        raise HTTPException(411, "a hands-free clip says its Content-Length")
    if declared > HEARD_MAX_BYTES + HEARD_SAID_CHARS * 4 + 4096:
        # refused before the form is spooled to disk
        raise HTTPException(413, f"an utterance is at most {HEARD_MAX_BYTES >> 20} MB")
    form = await request.form()
    try:
        up = form.get("file")
        if up is None or isinstance(up, str):
            raise HTTPException(400, "the upload has no `file`")
        audio = await up.read(HEARD_MAX_BYTES + 1)
        if len(audio) > HEARD_MAX_BYTES:
            raise HTTPException(413, f"an utterance is at most {HEARD_MAX_BYTES >> 20} MB")
        lang = str(form.get("language") or "").strip()[:8]
        follow = str(form.get("follow") or "") == "1"
        said = str(form.get("said") or "")[:HEARD_SAID_CHARS]
        page = re.sub(r"[^A-Za-z0-9-]", "", str(form.get("page") or ""))[:64]
        asked_name = str(form.get("name") or "")[:64]
        # how many suggested follow-ups the page shows: their numbers are picks
        try:
            choices = max(0, min(3, int(str(form.get("choices") or "0"))))
        except ValueError:
            choices = 0
    finally:
        await form.close()
    seconds = max(0.0, (len(audio) - 44) / 32000.0)
    fields = [("response_format", "json")] + ([("language", lang)] if lang else [])
    who = _relay_owner(request)
    if who == "nobody":
        who = "page:" + (page or "none")             # a reader without an account: each page its own slot
    with _heard_lock:
        if who.startswith("page:") and sum(w.startswith("page:") for w in _heard_busy) >= HEARD_PAGES_MAX:
            print(f"{time.strftime('%H:%M:%S')} [voice] heard {seconds:.1f} s: dropped (the pages' slots taken)",
                  flush=True)
            raise HTTPException(429, "the node is writing down as many clips as it takes")
        if who in _heard_busy:
            print(f"{time.strftime('%H:%M:%S')} [voice] heard {seconds:.1f} s: dropped (one being written down)",
                  flush=True)
            raise HTTPException(429, "this reader's last clip is still being written down")
        _heard_busy.add(who)
    # nothing at all where speaker recognition is off or nobody is enrolled
    ident = speaker.identification(owner=auth.account(getattr(request.state, "viewer", None)))
    hook = {"on_speech": ident.hear} if ident is not None else {}
    # an admin's clip, traced (app/ask/query_trace.py): the VAD's and the STT's
    # state and return, the first stage of a spoken question
    from ..ask import query_trace
    seen_as, seen_admin = query_trace.viewer_of(request)
    # a spoken question's first stage (app/ask/question_chain.py): the voice activity model and speech to text
    from ..ask import question_card, question_chain
    question_chain.step(who, "heard", question_card.heard_models())
    trace = (await run_in_threadpool(query_trace.start, "heard", "heard-" + secrets.token_hex(6), seen_as, "",
                                     admin=True) if seen_admin else None)
    try:
        got = await run_in_threadpool(query_trace.within, trace, transcribe.transcribe, audio, "utterance.wav",
                                      "audio/wav", fields, None, HEARD_DEADLINE_S, **hook)
    except BaseException as e:
        if trace is not None:
            trace.end(error=f"{type(e).__name__}: {e}")
        raise
    finally:
        with _heard_lock:
            _heard_busy.discard(who)
    stt_s = round(sum(d for n, d in got.timing if n == "stt") / 1000.0, 2)
    vad = got.vad.split(":")[0]
    if trace is not None:
        trace.note(seconds=round(seconds, 2), vad=got.vad, stt_s=stt_s)
        trace.end(error=None if got.status == 200 else f"HTTP {got.status}")
    if got.status != 200:
        print(f"{time.strftime('%H:%M:%S')} [voice] heard {seconds:.1f} s, vad {vad}, stt {stt_s} s: "
              f"failed (HTTP {got.status})", flush=True)
        raise HTTPException(502, f"the utterance could not be written down (HTTP {got.status})")
    try:
        text = str(json.loads(got.body or b"{}").get("text") or "")
    except ValueError:
        text = ""
    out = voice_wake.heard(text, name=_wake_name_for(request, asked_name), follow=follow, said=said,
                           choices=choices)
    outcome = (f"addressed ({out.command or 'question'})" if out.addressed
               else f"dropped ({out.dropped})")
    print(f"{time.strftime('%H:%M:%S')} [voice] heard {seconds:.1f} s, vad {vad}, stt {stt_s} s: {outcome}",
          flush=True)
    if out.addressed:
        from ..engines import idle_trim
        from ..ask import warmup
        idle_trim.note()                             # a question, for the web's idle clock too
        with dispatch.question():
            pass
        # a hands-free clip is a question only once heard addressed: its
        # translator is loaded from here, beside the page's search request
        warmup.translator_ahead("a spoken question heard")
    answer = out.as_dict()
    if ident is not None and out.addressed and out.command in (None, "pick"):
        # compared NOW, a question's only, with what the thread embedded by
        # now: the transcript never waits for it
        decision = ident.decided()
        print(decision.line(), flush=True)
        answer["speaker"] = decision.name
        if decision.companion:                       # no account: a name, and no settings of anybody's
            answer["companion"] = decision.companion
        if decision.name:
            answer["speaker_settings"] = speaker.effects(getattr(request.state, "viewer", None), decision.name)
    return answer


#: what `/ask/active?starting=` names: a question being typed, or spoken into
#: the microphone just opened
STARTING = ("typing", "mic")


@ask_router.post("/ask/active")
@ask_router.post("/api/ask/active", dependencies=NAMED)
def ask_active(starting: str | None = None):
    """THE PAGE'S ACTIVITY (operator, 2026-11-09; docs/notes/ask-card-workflow.md
    spec 6): audio playing, the microphone in use. The question stays open —
    the node's claim renewed for dispatch.QUESTION_LINGER_S — so corpus work
    resumes only after that long with no activity at all.

    `starting` (operator, 2026-12-12: "When a user starts typing a query, or
    recording an audio for a query, I would like to preload MADLAD"): a
    question is being written ("typing") or spoken ("mic"). After the claim
    — which stands corpus work aside and frees its pins, so the load has its
    room — the translator is loaded in the background
    (app/ask/warmup.py `translator_ahead`); for "mic" the speech-to-text and VAD
    models are pinned first for the clip on its way (`transcribe.expect_clip`),
    so that load does not take their place. Anything else is the plain ping."""
    from ..rage import dispatch
    with dispatch.question():
        pass
    out: dict[str, object] = {"linger_s": room_timings.get("question_linger_s")}
    if starting in STARTING:
        from ..ask import transcribe, warmup
        if starting == "mic":
            try:
                transcribe.expect_clip()
            except Exception as e:   # noqa: BLE001 — a pin ahead costs room, never the recording
                print(f"{time.strftime('%H:%M:%S')} [web warn:voice] microphone open: voice models not "
                      f"pinned ahead: {type(e).__name__}: {str(e)[:200]}", flush=True)
        out["translator"] = warmup.translator_ahead("microphone opened" if starting == "mic" else "typing")
    return out


@ask_router.post("/ask/relay")
def relay_start_page(request: Request, body: RelayBody):
    """The old page's, until it goes: its `result` event is HTML."""
    return relay_start(request, body)


@ask_router.post("/api/ask/relay", dependencies=NAMED)
def relay_start_api(request: Request, body: RelayApiBody):
    """Start a search or an answer as a job; `{"id"}` to listen to
    (`…/relay/<id>/events`). Its `result` event is `/api/ask/search`'s answer."""
    return relay_start(request, body)


def relay_start(request: Request, body: RelayBody):
    """Start the page's search or answer as a job; `{"id"}` to listen to."""
    owner = _relay_owner(request)
    from ..ask import auth
    admin = auth.admin(getattr(request.state, "viewer", None))
    if body.kind == "ahead":
        if body.search is None:
            raise HTTPException(422, "an ahead job needs `search`")
        q = body.search
        # NO QUESTION'S CLAIM, no listen-grace: nobody has asked it yet
        # (app/ask/followups.py); it waits its turn and the card's quiet
        job = relay.start("ahead", owner, lambda j: _relay_ahead(j, q), label=q.query, grace=False)
        job.settings = _search_settings(q)
        return {"id": job.id}
    if not body.probe:
        # THE READER ASKED AGAIN: their searches made ahead stop, but the one
        # picked — on the node, whatever the page sends
        followups.cancel_for(owner, keep=body.reuse if body.kind == "search" else None)
    if body.kind == "search":
        if body.search is None:
            raise HTTPException(422, "a search job needs `search`")
        q = body.search
        reuse = body.reuse
        if reuse:
            def fn(jj, qq):
                return _relay_pick(jj, qq, reuse, admin)
        else:
            def fn(jj, qq):
                return _relay_search(jj, qq, admin)
        job = relay.start("search", owner, lambda j: _as_question(fn, j, q, probe=body.probe),
                          label=q.query, replaces=body.replaces)
    else:
        from .api import ChatBody
        try:
            chat = ChatBody(**{**(body.answer or {}), "stream": True})
        except Exception as e:   # noqa: BLE001 — pydantic's message, to the page
            raise HTTPException(422, f"an answer job needs /v1/chat/completions' body: {e}")
        job = relay.start("answer", owner, lambda j: _as_question(lambda jj, cc: _relay_answer_job(jj, cc, admin), j, chat,
                                                                    probe=body.probe),
                          label=str((chat.messages or [{}])[-1].get("content", ""))[:80],
                          replaces=body.replaces)
    return {"id": job.id}


def _relay_job(request: Request, job_id: str) -> relay.Job:
    job = relay.get(job_id, _relay_owner(request))
    if job is None:
        raise HTTPException(404, "the node does not hold this question: it restarted, or the "
                                 f"question ended more than {relay.KEEP_S / 60:.0f} minutes ago")
    return job


@ask_router.get("/ask/relay/{job_id}")
@ask_router.get("/api/ask/relay/{job_id}")
def relay_status(request: Request, job_id: str):
    return _relay_job(request, job_id).status()


@ask_router.delete("/ask/relay/{job_id}")
@ask_router.delete("/api/ask/relay/{job_id}", dependencies=NAMED)
def relay_cancel(request: Request, job_id: str):
    _relay_job(request, job_id)
    return {"cancelled": relay.cancel_job(job_id, _relay_owner(request), "cancelled by the reader")}


def _sse(seq: int | None, kind: str, data: dict) -> str:
    return ((f"id: {seq}\n" if seq is not None else "") + f"event: {kind}\n"
            + "data: " + json.dumps(data, ensure_ascii=False, default=str) + "\n\n")


#: how often the events stream looks at its job, and sends a comment when
#: it has had nothing to say, so nothing on the way thinks it idle
RELAY_POLL_S = 0.25
RELAY_KEEPALIVE_S = 5.0


@ask_router.get("/ask/relay/{job_id}/events")
@ask_router.get("/api/ask/relay/{job_id}/events")
async def relay_events(request: Request, job_id: str, after: int = 0):
    """The job's events from the one after `Last-Event-ID` (the browser's
    reconnect) or `after`. First a `status` without an id — where the job
    stands now, never replayed — then every event with its number; the
    stream ends with the job's `end`. The job keeps running when this
    connection goes; it is cancelled only when nobody has listened for
    relay.GRACE_S."""
    job = _relay_job(request, job_id)
    last = request.headers.get("last-event-id", "")
    start_at = int(last) if last.strip().isdigit() else max(0, after)

    async def gen():
        seq, quiet = start_at, 0.0
        job.attach()
        try:
            yield "retry: 2000\n\n" + _sse(None, "status", job.status())
            while True:
                for ev in job.since(seq):
                    yield _sse(ev.seq, ev.kind, ev.data)
                    seq, quiet = ev.seq, 0.0
                if job.state != relay.RUNNING and seq >= job.last_seq:
                    return
                await asyncio.sleep(RELAY_POLL_S)
                quiet += RELAY_POLL_S
                if quiet >= RELAY_KEEPALIVE_S:
                    yield ": keepalive\n\n"
                    quiet = 0.0
        finally:
            debug_log.note(stages=job.timings)
            job.detach()

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# one question, one search: a result kept for its answer (app/ask/kept.py)
keep_search, kept_search = kept.keep_search, kept.kept_search


def _ask_result(body: AskQueryBody) -> dict:
    # A FOLLOW-UP IS SEARCHED STANDING ALONE (app/ask/condense.py): everything
    # below — the search, the EU act's history, the query log — is made on
    # the question as searched; the caller keeps the reader's own words
    # (`keep_search`), which the answer's last message names
    s = condense.standalone([t.model_dump() for t in body.history], body.query)
    if s.changed:
        body = body.model_copy(update={"query": s.text})
    # THE READER'S SPEED, ON EVERY PATH (2026-12-12): set here, where every
    # Ask search passes — /ask/query called this without it (München's
    # bench). Speed is no period reading; the Quick text search is set in
    # `_ask_searched`; the translator is the translation model in both
    from ..ask import reading
    with reading.quality(not body.speed):
        return condense.mark(_ask_searched(body), s)


def _ask_searched(body: AskQueryBody) -> dict:
    chosen = {"annotations": body.annotations} if body.annotations is not None else {}
    from ..ask import language_plan
    with language_plan.quick(body.quick):
        result = query_service.run_search(body.collections, body.query, body.limit, body.mode, True,
                                          rerank_depth=body.rerank_depth,
                                          all_languages=body.all_languages, kind=body.kind,
                                          **({"search_in": body.search_in} if body.search_in != "text" else {}),
                                          **({"show_in": body.show_in} if body.show_in else {}),
                                          **chosen)
    # every hit names its COLLECTION for the reader panel: federated hits
    # carry it; a single-collection hit is resolved from its source prefix
    # (the plugin id) — to the collection SEARCHED first: two collections of
    # one plugin share the prefix (gutenberg-nemo and gutenberg-qwen3 both
    # say "gutenberg:"), and the first of the plugin on the node labelled a
    # Qwen3 search's hits "Project Gutenberg · Nemotron" (operator,
    # 2026-12-10)
    by_plugin = {}
    # what this reader may search (07 §7.8 `hidden`, 07 §7.4): never naming a
    # hidden or deposit collection of the same plugin
    public = collections_mod.load_public()
    searched = set(body.collections or ())
    for c in sorted(public, key=lambda c: c.name not in searched):
        by_plugin.setdefault(c.plugin, c.name)
    for h in result.get("hits", []):
        plugin = str(h.get("chunk_id", "")).split(":", 1)[0]
        if not h.get("source_collection"):
            h["source_collection"] = by_plugin.get(plugin)
        # THE LINK TO THE REAL THING. `reader.html` has offered "open at
        # the source" all along, but the Ask page's reader panel loads the
        # FRAGMENT, which carries no header — so in the Ask flow the only
        # link was `/read/<collection>/<book>`, this node's own path.
        # Clicking an article took the reader to us instead of to PubMed
        # (operator, 2026-09-12).
        if not h.get("origin_url"):
            make = reader.ORIGIN.get(plugin)
            if make is not None:
                try:
                    h["origin_url"] = make({"native_id": h.get("book_id"),
                                            "lang": h.get("lang"),
                                            "title": h.get("title")})
                except Exception:      # noqa: BLE001 — a missing field is not a 500
                    h["origin_url"] = None
    _attach_annotations(result, body.annotations)
    _attach_figures(result)
    _attach_plates(result)
    # the Met's pictures and her descriptions (app/ask/pictures.py; stage (e)):
    # the preview, the downloads, the object's page, one hit per source record
    from app.ask import pictures as pictures_mod
    pictures_mod.attach(result)
    _attach_history(result, body)
    _log_question(body.query, body, result)
    return result


def _log_question(query: str, body, result: dict) -> None:
    con = db.control()   # the query log is the node's (state/node.sqlite)
    # .get, not [...]: when every collection is withheld `run_search`
    # returns {hits, withheld} with no `timings` at all, and a KeyError
    # here answered the whole query with a 500 — the licence gate's own
    # message replaced by a crash (invariant 9's silence, again).
    db.log_query(con, _ASK_LOGGED_AS.get(), query, body.mode, body.limit, result.get("timings") or {},
                 len(result["hits"]), query_service.source_qualified_ids(result["hits"]))


#: WHAT AN ASK SEARCH IS LOGGED AS in the query log's `endpoint`: "ask" for
#: a person's question; "ask-ahead" for a suggested follow-up searched before
#: anyone asked it, "ask-pick" for one a reader picked (app/ask/followups.py) —
#: so the judged set's reader (tools/measure/fusion_calibration.py, search and
#: ask) never takes a model's question for a person's
_ASK_LOGGED_AS: "contextvars.ContextVar[str]" = contextvars.ContextVar("ask_logged_as", default="ask")


@contextlib.contextmanager
def _logged_as(endpoint: str):
    token = _ASK_LOGGED_AS.set(endpoint)
    try:
        yield
    finally:
        _ASK_LOGGED_AS.reset(token)


def _attach_history(result: dict, body: AskQueryBody) -> None:
    """05 §5.3 `versions` on the Ask page, as the API path gives it
    (app/ask/results.py): a question asking, in its own words, for a cited EU
    act's past (`history.asks`; RULE 2, no form) has the versions the
    collection lacks fetched now by the worker, bounded — pinned as facts,
    and every fetch shown with how it ended (`_ask_results.html`). Never
    fatal."""
    from app.ask import history as history_mod
    if not history_mod.asks(body.query):
        return
    try:
        named = query_service.resolve_collections(body.collections)
        from app import refs
        got = history_mod.ask(body.query, named, history=True, store=refs.get_store(),
                              query_lang=result.get("query_lang"))
    except Exception as e:   # noqa: BLE001 — said, never fatal to the search
        got = {"facts": [], "fetches": [{"collection": None, "act": None, "language": None, "version": None,
                                         "status": history_mod.ERROR, "why": f"{type(e).__name__}: {e}"[:300]}]}
    result["facts"] = list(result.get("facts") or []) + got["facts"]
    result["versions"] = history_mod.summary(got, requested=True)


def _attach_annotations(result: dict, annotations: list[str] | None = None) -> None:
    """05 §5.3 `annotations` on the Ask page's hits, as the API path attaches
    them (app/ask/results.py): the claims an annotations collection held
    here makes about each hit's record, placed beside it and never in the
    order (invariant 4). Found 2026-10-10: the page showed `editions` and
    never called `annotations.attach`, so only API callers saw the claims.

    Each hit's collection gives the claim's target and the snapshot read —
    the two things `attach` asks of a context, and nothing heavier (no
    trust level: the page does not show one per hit). A copy withheld is
    named under `withheld`; a failure is said there too, never fatal.
    `annotations`: the page's choice of annotations collections (None =
    every one held; `query_service.resolve_annotations`)."""
    hits = result.get("hits") or []
    if not hits:
        return
    chosen = ({"collections": query_service.resolve_annotations(annotations)}
              if annotations is not None else {})
    from app.ask import annotations as annotation_facts
    from app.ask import results as ask_results
    from app.hold import collection as hold_col
    from app.share import seeder
    root = ask_results._root()
    by_name = {c.name: c for c in collections_mod.load_all()}
    source_of: dict[int, object] = {}
    contexts: dict[str, dict] = {}
    for h in hits:
        c = by_name.get(h.get("source_collection") or "")
        codex = getattr(c, "codex", None)
        if codex is None or not h.get("chunk_id"):
            continue
        h["uid"] = retrieval.record_of(h)
        source_of[id(h)] = c
        if c.name not in contexts:
            try:
                snap = seeder.cached_snapshot(hold_col.shard_dir_of(root, c.name))
            except Exception:   # noqa: BLE001 — no snapshot named: no claim applies (05 §5.3)
                snap = None
            contexts[c.name] = {"collection_id": codex.collection_id,
                                "snapshot_id": snap.snapshot_id if snap else None}
    try:
        withheld = annotation_facts.attach([{"hits": hits}], source_of, contexts, root=root, **chosen)
    except Exception as e:   # noqa: BLE001 — a fact that cannot be placed is said, never fatal
        withheld = [{"collection": None, "collection_id": None, "shards": "all",
                     "reason": f"annotations not attached: {type(e).__name__}: {e}"[:300]}]
    if withheld:
        result["withheld"] = list(result.get("withheld") or []) + withheld


def _attach_figures(result: dict) -> None:
    """05 §5.3 `figures` on the Ask page's hits, as the API path places them
    (app/ask/results.py): the plates whose markers fall inside each chunk,
    shown under it and fetched from `GET /api/ask/figure`. Until 2026-10-14
    the API carried them and the page drew none.

    Only a collection whose records carry figures (`record_line` 2), and
    never a red-class one — the route refuses its plates (04 §4.4), so a
    picture the page drew would be a broken one. A failure is said under
    `withheld`, never fatal."""
    hits = result.get("hits") or []
    if not hits:
        return
    from app.ask import pictures, results as ask_results
    by_name = {c.name: c for c in collections_mod.load_all()}
    source_of: dict[int, object] = {}
    contexts: dict[str, dict] = {}
    for h in hits:
        c = by_name.get(h.get("source_collection") or "")
        codex = getattr(c, "codex", None)
        mf = h.get("matched_figure")
        if mf:
            # the picture that found the record (05 §5.3, amended 2026-12-13):
            # where this node serves it, never a red-class one's
            if codex is None or codex.license.cls == "red" or not h.get("chunk_id"):
                h.pop("matched_figure", None)
            else:
                h["matched_figure"] = dict(mf, url=pictures.figure_url(
                    c.name, retrieval.record_of(h), mf["hash"]))
        if codex is None or not h.get("chunk_id") or getattr(codex, "record_line", 1) == 1:
            continue
        if codex.license.cls == "red":
            continue
        h["uid"] = retrieval.record_of(h)
        h["figures"] = []
        source_of[id(h)] = c
        contexts[c.name] = {"codex": codex, "red": False}
    if not source_of:
        return
    try:
        ask_results._place_figures([{"hits": hits}], source_of, contexts, ask_results._root())
    except Exception as e:   # noqa: BLE001 — a plate that cannot be placed is said, never fatal
        result["withheld"] = list(result.get("withheld") or []) + [
            {"collection": None, "collection_id": None, "shards": "all",
             "reason": f"figures not placed: {type(e).__name__}: {e}"[:300]}]


def _attach_plates(result: dict) -> None:
    """Every picture a hit's text mentions, drawn or linked (operator,
    2026-10-21: "either the link or the picture shall be present"):
    `figures.mentions` over the plates `_attach_figures` placed — none for
    a collection whose records carry no plates — and the origin's page that
    shows the pictures for the rest."""
    from app.ask import figures as figures_mod
    figures_mod.attach_plates(result.get("hits") or [])


# ---------------- admin login (outside admin_router — must be reachable
# unauthenticated) ----------------

class LoginBody(BaseModel):
    token: str


@ask_router.get("/admin/login", response_class=HTMLResponse)
def login_page(request: Request):
    return TEMPLATES.TemplateResponse(request, "login.html", {
        "active": "", "admin_token_configured": bool(config.ADMIN_TOKEN)})


@ask_router.post("/admin/login")
def login(body: LoginBody, response: Response):
    # stripped, as /login strips and as the token FILE is read (config): a
    # space or newline a copy picked up refused the right token (2026-10-30)
    token = body.token.strip()
    if not config.ADMIN_TOKEN or not secrets.compare_digest(token, config.ADMIN_TOKEN):
        raise HTTPException(401, "invalid token")
    response.set_cookie("admin_token", token, httponly=True, samesite="lax",
                         max_age=60 * 60 * 24 * 30)
    return {"ok": True}


# ---------------- users: login, Connect, the admin API (07 §7.4, amended
# 2026-10-22; app/ask/users.py) ----------------

def viewer_of(request: Request):
    return getattr(request.state, "viewer", None)


@ask_router.get("/login", response_class=HTMLResponse)
def user_login_page(request: Request):
    return TEMPLATES.TemplateResponse(request, "user_login.html", {"active": ""})


def _cookie_age(expires: str | None) -> int:
    """30 days, or until the token expires when that is sooner."""
    from app.ask import users
    age = 60 * 60 * 24 * 30
    if expires:
        left = (users._parse_time(expires) - users._now()).total_seconds()
        age = max(60, min(age, int(left)))
    return age


@ask_router.post("/login")
@ask_router.post("/api/login", dependencies=NAMED)
def user_login(body: LoginBody, response: Response):
    """A user's token, or the admin token, pasted once: kept as an httponly
    cookie, so the pages and their fetches carry it."""
    from app.ask import users
    token = body.token.strip()
    if config.ADMIN_TOKEN and secrets.compare_digest(token, config.ADMIN_TOKEN):
        response.set_cookie("admin_token", token, httponly=True, samesite="lax", max_age=60 * 60 * 24 * 30)
        return {"ok": True, "role": "admin"}
    u = users.resolve(token)
    if u is None:
        raise HTTPException(401, "this token is unknown, revoked or expired")
    response.set_cookie(auth.USER_COOKIE, token, httponly=True, samesite="lax", max_age=_cookie_age(u.expires))
    return {"ok": True, "role": u.role, "name": u.name}


@ask_router.post("/logout")
@ask_router.post("/api/logout", dependencies=NAMED)
def user_logout(response: Response):
    response.delete_cookie(auth.USER_COOKIE)
    response.delete_cookie("admin_token")
    return {"ok": True}


@ask_router.get("/api/me")
def me(request: Request):
    """Who this request is: `role` admin, user or guest; `login_required`
    when it is nobody and the node has users."""
    from app.ask import users
    v = viewer_of(request)
    title = site_title_mod.title()          # what every page of a client is headed with
    if v is None:
        return {"name": None, "role": None, "login_required": True, "title": title}
    expires = None
    if v.role != "guest" and not v.master:
        u = next((u for u in users.load() if u.name == v.name), None)
        expires = u.expires if u else None
    return {"name": v.name, "role": v.role, "master": v.master, "expires": expires, "login_required": False,
            "debug": debug_log.shown_to(v), "title": title}


# ---- the debug log (docs/notes/client-interfaces.md §5; app/ask/debug_log.py) ----

def _debugged(request: Request) -> str:
    """The account whose log this is: the caller's own, no other's."""
    from ..ask import auth
    name = auth.account(viewer_of(request))
    if not debug_log.allowed(name):
        raise HTTPException(403, "the debug log is for an account an admin has turned it on for (Users)")
    return str(name)


class DebugBody(BaseModel):
    recording: bool


class DebugTimingsBody(BaseModel):
    now: float                                  # the page's clock, ms since the epoch
    entries: list[dict] = Field(..., max_length=debug_log.BATCH_MAX)


@ask_router.get("/debug", response_class=HTMLResponse)
def debug_page(request: Request):
    _debugged(request)
    return TEMPLATES.TemplateResponse(request, "debug.html", {"active": "debug"})


@ask_router.get("/api/ask/debug")
def debug_status(request: Request):
    return debug_log.status(debug_home(), _debugged(request))


@ask_router.post("/api/ask/debug", dependencies=NAMED)
def debug_switch(request: Request, body: DebugBody):
    name = _debugged(request)
    debug_log.switch(debug_home(), name, body.recording)
    return debug_log.status(debug_home(), name)


@ask_router.delete("/api/ask/debug", dependencies=NAMED)
def debug_delete(request: Request):
    name = _debugged(request)
    debug_log.clear(debug_home(), name)
    return debug_log.status(debug_home(), name)


@ask_router.get("/api/ask/debug/log")
def debug_entries(request: Request, limit: int = 200):
    """The newest first, each request with the browser's times of it."""
    return {"entries": debug_log.entries(debug_home(), _debugged(request), max(1, min(limit, 5000)))}


@ask_router.get("/api/ask/debug/download")
def debug_download(request: Request):
    return StreamingResponse(debug_log.lines(debug_home(), _debugged(request)), media_type="application/x-ndjson",
                             headers={"Content-Disposition": 'attachment; filename="louise-debug.jsonl"',
                                      "Cache-Control": "no-store"})


@ask_router.post("/api/ask/debug/timings", dependencies=NAMED)
def debug_timings(request: Request, body: DebugTimingsBody):
    """The browser's own times of what this page asked and drew; kept while recording."""
    from ..ask import auth
    name = _debugged(request)
    if not debug_log.recording(debug_home(), name):
        return {"kept": 0}
    return {"kept": debug_log.browser(debug_home(), name, body.now, body.entries, auth.tokens_of(request.headers, request.cookies))}


def _public_base(request: Request) -> str:
    """The address the viewer reached this node by — a reverse proxy's,
    when it says so — so Connect's instructions work from where they are."""
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme).split(",")[0].strip()
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc)
    return f"{proto}://{host.split(',')[0].strip()}"


@ask_router.get("/connect", response_class=HTMLResponse)
def connect_page(request: Request):
    """How to use this node from Open WebUI, an agent or a script, filled in
    for the viewer (RULE 2: nobody types an address or a model name)."""
    return TEMPLATES.TemplateResponse(request, "connect.html", {
        "active": "connect", "viewer": viewer_of(request), **_connect(request)})


@ask_router.get("/api/ask/connect")
def connect(request: Request):
    """How to reach the node, with the caller's own token (07 §7.4): their
    cookie's, never another's, and none for the admin token or a guest."""
    v = viewer_of(request)
    return JSONResponse({**_connect(request), "master": bool(v is not None and v.master)},
                        headers={"Cache-Control": "no-store"})


def _connect(request: Request) -> dict:
    from app.ask import users
    v = viewer_of(request)
    token = None
    if v is not None and not v.master and v.role != "guest":
        t = request.cookies.get(auth.USER_COOKIE)
        u = users.resolve(t)
        token = t if u is not None and u.name == v.name else None
    return {"base": _public_base(request), "token": token,
            "models": model_ids(), "users_exist": users.any_active()}


@ask_router.get("/connect/louise-skill.md")
@ask_router.get("/api/ask/skill.md")
def connect_skill(request: Request):
    """The skill (app/ask/skill.py), this node's address in it, as a file:
    Claude Code's ~/.claude/skills/louise/SKILL.md, or any agent's prompt."""
    from ..ask import skill
    return Response(skill.text(_public_base(request)), media_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="SKILL.md"'})


@ask_router.get("/connect/louise-skill.zip")
@ask_router.get("/api/ask/skill.zip")
def connect_skill_zip(request: Request):
    """The skill as the Claude apps take it: louise/SKILL.md in a zip."""
    from ..ask import skill
    return Response(skill.zip_bytes(_public_base(request)), media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="louise-skill.zip"'})


def model_ids() -> list[str]:
    """`/v1/models`: `louise` (every collection) and `louise/<name>` per
    collection a search may use — choosing the model chooses what is
    searched, where a client sends no other field (Open WebUI) — and
    `louise-chat`, the chat model of the node's mode with no search
    (app/ask/plain_chat.py, operator 2026-12-05)."""
    from ..ask import plain_chat
    out = ["louise", plain_chat.MODEL_ID]
    try:
        out += [f"louise/{c.name}" for c in query_service.resolve_collections(None)]
    except Exception:   # noqa: BLE001 — a node with nothing listable still answers
        pass
    return out


class UserBody(BaseModel):
    name: str
    role: str = "user"
    expires: str | None = None


class UserPatch(BaseModel):
    role: str | None = None
    expires: str | None = None      # "never" clears it
    voice: str | None = None        # a voice profile; "none" clears it (the node's)
    # the users tab (operator, 2026-11-28); "" clears a name
    first_name: str | None = None
    last_name: str | None = None
    hide_collections: list[str] | None = None     # collection ids
    hide_annotations: list[str] | None = None     # annotations collection ids
    voices: list[str] | None = None               # the voices enabled beside the node's default
    debug: bool | None = None                     # the debug log and its tab (app/ask/debug_log.py)


class GuestPatch(BaseModel):
    hide_collections: list[str] | None = None
    hide_annotations: list[str] | None = None
    voices: list[str] | None = None


def _users_call(fn, *args, **kw):
    from app.ask import users
    try:
        return fn(*args, **kw)
    except users.UserError as e:
        raise HTTPException(404 if str(e).startswith("no user") else 409, str(e)) from None


@admin_router.get("/api/users")
def users_list():
    from app.ask import users
    return {"users": _users_call(users.listing)}


@admin_router.post("/api/users")
def users_add(body: UserBody):
    from app.ask import users
    u, token = _users_call(users.add, body.name, role=body.role, expires=body.expires)
    return {**u.public(), "token": token}


@admin_router.patch("/api/users/{name}")
def users_patch(name: str, body: UserPatch):
    from app.ask import users
    u = None
    if body.role is not None:
        u = _users_call(users.set_role, name, body.role)
    if body.expires is not None:
        u = _users_call(users.set_expiry, name, body.expires)
    if body.voice is not None:
        u = _users_call(users.set_voice, name, None if body.voice in ("none", "") else body.voice)
    profile = {k: getattr(body, k) for k in ("first_name", "last_name", "hide_collections",
                                             "hide_annotations", "voices", "debug") if getattr(body, k) is not None}
    if profile:
        u = _users_call(users.set_profile, name, **profile)
    if u is None:
        raise HTTPException(400, "nothing to change: role, expires, voice, first_name, last_name, "
                                 "hide_collections, hide_annotations, voices, debug")
    return u.public(users.seen())


@admin_router.patch("/api/guest")
def guest_patch(body: GuestPatch):
    """The users tab's first entry: what a reader with no account may see and hear."""
    from app.ask import users
    lists = {k: getattr(body, k) for k in ("hide_collections", "hide_annotations", "voices")
             if getattr(body, k) is not None}
    if not lists:
        raise HTTPException(400, "nothing to change: hide_collections, hide_annotations, voices")
    return _users_call(users.set_guest, **lists).public()


#: the users tab's entry for readers with no account
GUEST_ENTRY = "guests"


@admin_router.get("/users", response_class=HTMLResponse)
def users_page(request: Request, u: str | None = None):
    """THE USERS TAB (operator, 2026-11-28): one reader at a time, chosen at
    the top — their first name and name, the admin flag, and the collections,
    annotations collections and voices, each with its flag (a collection or an
    annotations collection hidden from them: off by default; a voice enabled
    for them: off by default, but for the node's default voice, `tts_voice`,
    on for every reader and not a box to clear — operator, 2026-12-08: "at
    least one default voice shall be selected, and by default it's HAL"). The
    first entry is the readers with no account."""
    from app.ask import users
    try:
        accounts = sorted(users.load(), key=lambda x: x.name)
        guest = users.load_guest()
        unreadable = None
    except users.UserError as e:
        accounts, guest, unreadable = [], users.Guest(), str(e)
    names = [a.name for a in accounts]
    chosen = u if u in names or u == GUEST_ENTRY else (names[0] if names else GUEST_ENTRY)
    who = next((a for a in accounts if a.name == chosen), None)
    lists = who if who is not None else guest
    return TEMPLATES.TemplateResponse(request, "users.html", {
        "active": "users", "accounts": accounts, "chosen": chosen, "guest_entry": GUEST_ENTRY,
        "who": who, "unreadable": unreadable, **user_choices(),
        "hide_collections": set(lists.hide_collections), "hide_annotations": set(lists.hide_annotations),
        "enabled_voices": set(lists.voices)})


def user_choices() -> dict:
    """What an account may be given or have hidden: the collections, the
    annotations collections, the voices — the page's and `GET /api/users`'."""
    from app.ask import users, voice as voice_mod
    collections = [{"id": c.codex.collection_id, "name": c.name, "label": display_names.label(c.name),
                    "hidden_everywhere": bool(getattr(c, "hidden", False))}
                   for c in collections_mod.load_all() if getattr(c, "codex", None) is not None]
    annotations = [{"id": a.codex.collection_id, "name": a.name, "label": display_names.label(a.name),
                    "hidden_everywhere": bool(getattr(a, "hidden", False))}
                   for a in collections_mod.load_annotations()]
    return {"collections": collections, "annotations": annotations, "voices": voice_mod.all_voices(),
            "default_voice": users.default_voice()}


@admin_router.post("/api/users/{name}/reissue")
def users_reissue(name: str):
    from app.ask import users
    u, token = _users_call(users.reissue, name)
    return {**u.public(users.seen()), "token": token}


@admin_router.post("/api/users/{name}/revoke")
def users_revoke(name: str):
    from app.ask import users
    return _users_call(users.revoke, name).public(users.seen())


@admin_router.delete("/api/users/{name}")
def users_remove(name: str):
    from app.ask import users
    _users_call(users.remove, name)
    return {"ok": True, "removed": name}


# ---------------- Library ----------------


# ---------------- document counts: one scan, shared and cached ----------------
#
# Every number on the Library card and the Stats page is a SUM over the whole
# `documents` table. No index can answer that — the predicates span error,
# retries, chunks and embed_version — so each one is a full scan, and it is
# not close to free: measured on this node, pubmed (24.4M rows) takes 12.0s
# and wikipedia (19.4M rows) 10.5s. Seven collections made the Library page a
# 24-second wait, and the Stats page scanned the same two tables all over
# again for 15 more.
#
# Two fixes, both here. The queries MERGE: one aggregate now serves both
# pages, so opening Stats after Library costs nothing rather than repeating
# the work. And the result is cached stale-while-revalidate: a page is served
# from cache instantly and a refresh runs behind it when the entry is older
# than the TTL. Nobody waits except the very first viewer after a restart,
# and a collection nobody looks at is never scanned at all — which is why
# this is a cache and not a background job on a timer.
#
# Staleness is shown, never hidden: these counts describe a backfill that
# moves over days, so a two-minute-old number is not misleading, but a
# number of unknown age would be.


# Stage-rate samples (see _collection_shelf): memory-first, keyed on the
# manifest path. GIL-atomic dict ops; a rare lost update costs one sample.
_stage_rate_memo: dict[str, dict] = status_mod.STAGE_RATE_MEMO


def start_prewarm(*, langs=None) -> threading.Thread | None:
    """`prewarm_counts` on a thread of its own; None where the warm is
    switched off (`LOUISE_WARMUP=0`, the test suite's, as app/ask/warmup.py)."""
    import os
    if os.getenv("LOUISE_WARMUP", "1") == "0":
        return None
    th = threading.Thread(target=collection_card.prewarm_counts, kwargs={"langs": langs}, name="prewarm-counts", daemon=True)
    th.start()
    return th


def _refuse_withheld(collection, use: str) -> None:
    """Invariant 9 at the web's doors, from THE resolution
    (`licensing.require_ack`): a 403 that names what is missing and how to
    record it — never a silent success. The worker, the CLI and `hold` all
    asked; the Library's rescan and bundle-export buttons did not
    (verification pass, 2026-09-13)."""
    from ..engines import licensing
    try:
        licensing.require_ack(collection, use=use)
    except LicenseAckRequiredError as e:
        raise HTTPException(403, str(e)) from None


@admin_router.get("/library", response_class=HTMLResponse)
def library_page(request: Request):
    return TEMPLATES.TemplateResponse(request, "library.html", {"active": "library", **library_cards()})


def library_cards(only: str | None = None) -> dict:
    """What the Library shows — every card, or `only` one collection's — for
    the page and `GET /api/hold/collection/cards` (07 §7.4)."""
    collections = [c for c in collections_mod.load_all() if only in (None, c.name)]
    label = display_names.label
    # PASSED IN, not re-read per collection: it is one node-wide state (in
    # state/node.sqlite, app/store/node_state.py), and the shelf needs it to tell
    # "waiting for the index" (true only while the worker runs) from
    # "waiting for the operator".
    worker_state = node_state.worker_state()
    shelves, broken = collection_card.cards(collections, worker_state=worker_state)
    # 02 §2.10: the annotations collections this node holds — held, checked
    # and shared like any collection, never ingested, embedded or ranked, so
    # `load_all` leaves them out and the shelf's stages do not apply. Shown
    # on their own cards: a collection the Ask tab attaches claims from
    # must be visible where the operator looks for collections (2026-10-19).
    held_annotations, left_out = collections_mod.annotations_and_refusals()
    annotations = [collection_card.annotations_card(a, collections if only is None else collections_mod.load_all())
                   for a in held_annotations if only in (None, a.name)]
    # the names a page shows, beside the local ones (app/store/display_names.py)
    for c in [*shelves, *annotations]:
        c["label"] = label(c["name"])
    for t in (t for a in annotations for t in a.get("targets") or ()):
        t["target_label"] = label(t["target"]) if t.get("target") else None
        t["applies_to_labels"] = [label(n) for n in t.get("applies_to") or ()]
    # THE REFERENCE SOURCES, the third kind (operator, 2026-11-30: "List them
    # as well"; docs/notes/library-references.md): read only, from the registry
    # and ref_meta alone, the same rows as GET /api/refs
    try:
        from ..refs import listing as refs_listing
        references = refs_listing.listing()
    except Exception as e:   # noqa: BLE001 — the page renders without them, and says why
        references = {"sources": [], "unreadable": f"the reference sources cannot be listed ({e})"}
    # 04 §4.2: the OFFER — what neighbours announce and this node does not
    # hold; the operator chooses what to take (operator, 2026-10-20)
    try:
        from ..share import offer
        offered = offer.offered_for_node()
    except Exception:   # noqa: BLE001 — no node.sqlite yet, a catalogue that does not read: the page still renders
        offered = []
    # RULE 2: a collection held but not served — its file names no encoder
    # this node runs, or another refusal — is shown HERE with the reason in
    # plain words, where the operator looks, not only on the System page
    # LOCKED (07 §7.8 `locked`): on their own cards, with the three acts a
    # locked collection allows — not among the collections waiting for a cause.
    # OFFLINE (07 §7.8 `state`) is on the Archive tab (operator, 2026-12-07:
    # "The collection is not visible anymore in library but in archive"), so
    # the cards here are the LOCKED ones only — and one COMING BACK online is
    # on the Archive tab too, until the worker's mover has brought its folder
    # back (app/hold/shelf_mover.py)
    held_kept = collections_mod.load_locked()
    archived = {c.name for c in held_kept
                if collections_mod.is_offline_collection(c) or collections_mod.coming_back(c.name)}
    locked = [{"name": c.name, "label": label(c.name), "source": c.source, "reason": collections_mod.locked_says(c.name),
               "annotations": collections_mod.is_annotations(c),
               "lock": bool(getattr(c, "locked", False))}
              for c in held_kept if c.name not in archived]
    locked_names = {x["name"] for x in locked} | archived
    refused = [{"name": r.name, "reason": r.reason} for r in [*collections_mod.refusals(), *left_out]
               if r.name not in locked_names] + broken
    return {
        "refused": refused,
        "locked": locked,
        "shelves": shelves,
        "annotations": annotations,
        "references": references,
        "offered": offered,
        # the Add panel (RULE 2, 2026-10-25): the plugins this node holds a
        # recipe for, and where — a create names the plugin and a name only
        "plugin_recipes": {p: str(collections_mod.recipe_path(p))
                           for p in collections_mod.PLUGIN_REGISTRY
                           if collections_mod.recipe_path(p).is_file()},
        # oldest cached count on the page — a stale bar should look stale
        "counts_age": max((s["counts_age"] for s in shelves), default=0),
        "plugins": sorted(collections_mod.PLUGIN_REGISTRY),
        "plugin_profiles": {p: collection_card._profile_order(p)
                             for p in collections_mod.PLUGIN_REGISTRY},
        # EXTRA formats each source offers (spec.extras) — local-only
        # downloads, never p2p; the create/grow modals render checkboxes
        "plugin_extras": {p: (sorted(ACQUIRE_REGISTRY[p].extras)
                              if p in ACQUIRE_REGISTRY else [])
                          for p in collections_mod.PLUGIN_REGISTRY},
        "corpus_mounts": _corpus_mounts(),
        "corpus_mounts_dir": str(config.CORPUS_MOUNTS_DIR),
        "worker_state": worker_state,
        "node_mode": node_mode.current(),
        "run_modes": _run_modes(),
    }


def _run_modes() -> list[dict]:
    """The node's run modes for a client's buttons, from the one table the
    worker reads (app/store/node_state.py): what each runs, and why the mode
    of use refuses it where it does."""
    return [{"state": state, "label": said, "says": node_state.MODE_SAYS[state],
             "runs": sorted(node_state.MODE_RUNS[state]), "refused": node_mode.refuses(state)}
            for state, said in node_state.MODE_LABELS]


@ask_router.get("/library", response_class=HTMLResponse)
def user_library_page(request: Request):
    """The users' Library (operator, 2026-11-16): one read-only card per
    collection Ask searches (`load_public`, as `ask_page` lists them), each
    the admin card's top — the same shelf (`_collection_shelf`) and the same
    fragment, down to the dense bar, no ETA, no control. Gated like Ask
    (auth.READER_PATHS)."""
    return TEMPLATES.TemplateResponse(request, "user_library.html", {
        "active": "library", "readonly": True, **reader_library()})


@ask_router.get("/api/ask/library")
def reader_library():
    """The reader's Library (07 §7.4): a card per collection Ask searches."""
    worker_state = node_state.worker_state()
    shelves, _broken = collection_card.cards(collections_mod.load_public(), worker_state=worker_state)
    for c in shelves:
        c["label"] = display_names.label(c["name"])
    return {"shelves": shelves, "worker_state": worker_state,
            "fetches": fetch_switches.mode_fetches(worker_state)}


class GrowBody(BaseModel):
    profile: str
    # opted-in EXTRA formats (spec.extras): None = keep the collection's
    # current opt-ins; a list = the new selection (may be empty to drop
    # them). Local-only downloads — never part of the p2p exchange.
    extras: list[str] | None = None


@admin_router.post("/library/{name}/grow/plan")
def grow_plan(name: str, body: GrowBody):
    collection = _collection_or_404(name)
    why = collections_mod.sister_refusal(collection)
    if why:
        raise HTTPException(409, why)
    spec = _spec_or_400(collection)
    con = db.connect(collection)
    plan = acquire_engine.plan_acquisition(con, collection, spec, body.profile)
    cli = f"louise hold records fetch {collection.name} --profile {body.profile} --dry-run"
    return {"plan": asdict(plan), "cli": cli}


@admin_router.post("/library/{name}/grow/run")
def grow_run(name: str, body: GrowBody):
    """Growing = declaring the new profile (Tier-2 TOML). The WORKER then
    acquires: its hot-reload treats a profile change as re-discover+acquire
    within one round, with the download budgeted, resumable, and in the
    byte-moving process. Running the acquisition inside this web request —
    the previous implementation — blocked the response for the duration of
    a multi-GB download (observed live: the grow modal never closed) and
    moved corpus bytes in the wrong process."""
    collection = _collection_or_404(name)
    why = collections_mod.sister_refusal(collection)
    if why:
        raise HTTPException(409, why)
    spec = _spec_or_400(collection)
    try:
        # accepts a COMBINED profile ("tr,it,en") on an additive source,
        # where growing means adding a language rather than replacing one
        acquire_spec.resolve_profile(spec, body.profile)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    if body.extras is None:
        extras = collection.extras
    else:
        unknown = [e for e in body.extras if e not in spec.extras]
        if unknown:
            raise HTTPException(400, f"unknown extra format(s) "
                                      f"{', '.join(unknown)} — this source "
                                      f"offers: {', '.join(sorted(spec.extras)) or 'none'}")
        extras = tuple(body.extras)
    slices = collection.slices
    if collection.codex is not None:
        # A Codex collection's file holds SLICES (07 §7.8): growing here
        # means everything, and part of one is the command line's `hold
        # records fetch --slice` (07 §7.3, built 2026-10-25), which records
        # the slices it fetched in the file.
        everything = acquire_spec.everything_profile(spec)
        if body.profile != everything:
            raise HTTPException(
                409, f"{name} is held by its Codex: its file names slices "
                     f"(07 §7.8), and growing here takes all of them ({everything!r}); "
                     f"part of them is `louise hold records fetch {name} --slice …`")
        slices = "all"
    toml_path = collections_mod.config_toml_path(name)
    if not toml_path.exists():
        raise HTTPException(400, f"{name!r} has no collection file to "
                                  f"declare the profile in")
    # the file's one writer, every other field carried as loaded
    # (app/engines/collection_file.py)
    collection_file.rewrite(collection, profile=body.profile, acquire_enabled=True,
                            extras=extras, slices=slices)
    con = db.connect(collection)
    db.log_event(con, "info", "control",
                 f"profile -> {body.profile!r} via admin UI; the worker "
                 f"acquires within a round")
    return {"ok": True, "profile": body.profile,
            "note": "Profile declared; the worker starts fetching within one "
                     "round (watch the System log / the fetched bar)."}


class ReadGrowBody(BaseModel):
    slices: list[str]


@admin_router.post("/library/{name}/grow/read")
def grow_read(name: str, body: ReadGrowBody):
    """A STEP-SISTER GROWS by what she reads (`_read_grow_view`): the chosen
    slices ADDED to her file's `slices` (07 §7.8; the file's one writer,
    app/engines/collection_file.py), never one removed — growing only adds. The
    worker's read stage then reads what was added, by itself (RULE 2)."""
    from ..hold import codex as cx, read_run
    from ..ask import results as ask_results
    collection = _collection_or_404(name)
    codex = getattr(collection, "codex", None)
    if codex is None or not cx.is_step(codex):
        raise HTTPException(400, f"{name} is not a step-sister: it grows by its profiles")
    offered = {o["name"] for o in read_run.grow_options(read_run.counted_slices(ask_results._root(), name))}
    unknown = [s for s in body.slices if s not in offered]
    if unknown:
        raise HTTPException(400, f"not a choice {name} offers: {', '.join(unknown)}")
    held = collection.slices
    if held is None or held == "all":
        return {"ok": True, "slices": "all", "note": f"{name} already reads every object and photo."}
    slices = list(held) + [s for s in body.slices if s not in held]
    if not collections_mod.config_toml_path(name).exists():
        raise HTTPException(400, f"{name!r} has no collection file to declare her slices in")
    collection_file.rewrite(collection, slices=tuple(slices))
    con = db.connect(collection)
    db.log_event(con, "info", "control", f"reads {', '.join(slices)} via admin UI")
    return {"ok": True, "slices": slices,
            "note": f"{name} now reads {len(slices)} choice(s); the node describes what was "
                    f"added by itself, as it runs."}


class LibraryResetBody(BaseModel):
    stage: str
    book_ids: list[int] = []


#: manifest paths with a background "clear errors" running (library_reset)
_clearing: set[str] = set()
_clearing_lock = threading.Lock()


def _clear_errors_job(collection, key: str) -> None:
    try:
        con = db.connect(collection)
        try:
            n = db.apply_reset(con, "errors", [])
            db.log_event(con, "info", "control",
                         f"reset errors (all): {n} document(s) cleared")
        finally:
            con.close()
        collection_card.invalidate_counts(collection)
    except Exception as e:  # noqa: BLE001 — a background job must not fail silently
        print(f"clear errors on {collection.name} failed: {type(e).__name__}: {e}",
              flush=True)
    finally:
        with _clearing_lock:
            _clearing.discard(key)


@admin_router.post("/library/{name}/reset")
def library_reset(name: str, body: LibraryResetBody):
    collection = _collection_or_404(name)
    if body.stage == "errors" and not body.book_ids:
        # IN THE BACKGROUND. No index answers "which documents hold a stage
        # error", so finding them reads the whole manifest — about 75 s on
        # pubmed's 40M rows (2026-09-15). The page returns at once and the
        # counts are refreshed when the clear is done; a second press while
        # one runs is the same clear, not another.
        key = str(collection.manifest_path)
        with _clearing_lock:
            running = key in _clearing
            _clearing.add(key)
        if not running:
            threading.Thread(target=_clear_errors_job, args=(collection, key),
                             name=f"clear-errors-{collection.name}", daemon=True).start()
        return {"ok": True, "background": True, "already_running": running}
    con = db.connect(collection)
    try:
        db.apply_reset(con, body.stage, body.book_ids)
    except ValueError as e:
        raise HTTPException(400, str(e))
    db.log_event(con, "info", "control", f"reset {body.stage} ({len(body.book_ids) or 'all'})")
    # a reset is exactly the moment an operator wants to SEE change; serving
    # them a cached count from before their own click reads as a no-op
    collection_card.invalidate_counts(collection)
    return {"ok": True}


@admin_router.post("/library/{name}/discover")
def library_discover(name: str):
    """"Rescan" means FULL rescan: the scan cursor is cleared first.

    Every plugin skips containers/book directories whose (mtime, size) is
    unchanged, which is what makes repeat scans cheap — but it cannot see a
    file rewritten in place by something outside the platform. Without this
    the button would re-run the same cheap stat pass and appear to do
    nothing, which is exactly when an operator reaches for it."""
    collection = _collection_or_404(name)
    # invariant 9, "not discovered": the worker's scan asks; this button did not
    _refuse_withheld(collection, "its corpus is discovered")
    con = db.connect(collection)
    from ..plugins import cursor as scan_cursor
    cleared = scan_cursor.clear(collection.manifest_path.parent, collection.plugin)
    if cleared:
        db.log_event(con, "info", "discover",
                     "scan cursor cleared — this rescan re-examines everything")
    return discovery.sync_collection(con, collection)


class NewCollectionBody(BaseModel):
    name: str
    plugin: str
    profile: str = "demo"
    corpus_dir: str = ""      # a folder under CORPUS_MOUNTS_DIR


@admin_router.post("/library/new/preview")
def new_collection_preview(body: NewCollectionBody):
    if body.plugin not in collections_mod.PLUGIN_REGISTRY:
        raise HTTPException(400, f"unknown plugin: {body.plugin!r}")
    spec = ACQUIRE_REGISTRY.get(body.plugin)
    terms_text = None
    ack = None
    license_class = spec.license_class.value if spec else "unknown"
    if spec and spec.terms_text_path and spec.terms_text_path.is_file():
        terms_text = spec.terms_text_path.read_text()[:2000]
        ack = acquire_engine.make_ack(spec.terms_text_path)
    toml_lines = [f'plugin = "{body.plugin}"', f'profile = "{body.profile}"', "acquire_enabled = true"]
    if ack:
        toml_lines.append(f'license_ack = "{ack}"')
    return {
        "license_class": license_class, "terms_text": terms_text, "ack": ack,
        "toml": "\n".join(toml_lines), "toml_path": f"collections/{body.name}.toml",
        "instructions": "Save this as the path above, then commit it — versioned Tier-2 config, "
                         "not a DB write (CLAUDE.md invariant 10). Restart the app to pick it up, "
                         "then run the CLI command below to see real size/ETA estimates.",
        "cli": f"louise hold records fetch {body.name} --profile {body.profile} --dry-run",
    }


# ---------------- collection management (create / remove / bundle I/O) ----


def _corpus_mounts() -> list[dict]:
    """The candidate corpus folders: whatever the deployment mounted under
    CORPUS_MOUNTS_DIR, each marked with the collection already using it (a
    corpus can belong to at most one collection). Operators pick from real
    mounts — arbitrary container paths are not accepted."""
    used = {c.corpus_dir.as_posix(): c.name for c in collections_mod.load_all()}
    mounts = []
    root = config.CORPUS_MOUNTS_DIR
    if root.is_dir():
        for entry in sorted(root.iterdir()):
            if entry.is_dir():
                mounts.append({"path": entry.as_posix(),
                                "used_by": used.get(entry.as_posix()), "kind": "corpus"})
    return mounts


@admin_router.post("/library/new/create")
def new_collection_create():
    """GONE (07 §7.6). This wrote a collection file that named no Codex,
    and since the legacy shape was removed (2026-10-08) every such file is
    refused at load (collections.load_all), so whatever it created could
    never run. A new collection is `POST /api/hold/collection/create` —
    `hold collection create --recipe FILE` — which writes a Codex and
    07 §7.8's file. Answers 410 before reading the request, so no body,
    valid or not, writes anything."""
    raise HTTPException(
        410, "gone: /admin/library/new/create wrote collection files that name "
             "no Codex, which are now refused at load. Create a collection with "
             "POST /api/hold/collection/create (`louise hold collection create "
             "--recipe FILE`, 07 §7.6)")


@admin_router.post("/library/{name}/remove")
def collection_remove(name: str, body: "RemoveBody | None" = None):
    """Two removals, the Library asks which (operator, 2026-10-20, on
    Perugia: a copy taken from the offer, removed, and taken again under
    another name was refused as "already held here as 'annotations'" — the
    retired directory still held its Codex):

    - `retire` (the default for a collection built HERE from a corpus):
      the TOML is renamed aside with a timestamp, never deleted; the data
      on disk is NEVER touched — manifest, FTS index, vector table stay and
      are reported back, so it is reversible by renaming the file back.
      While retired, the collection's id stays bound to this name: taking
      it again under another name is refused (07 §7.8).
    - `forget` (the default for a copy TAKEN FROM PEERS, `source = "shard"`):
      `hold collection forget` through the worker — the one writer, which
      retires the collection's threads first — removes this node's copy and
      its state (app/hold/forget.py), so the collection can be taken again
      under any name. Its bytes are the peers' to serve again. A node whose
      worker is not running is told the command to run by hand.
    A LOCKED collection is removed all the same (07 §7.8 `locked`)."""
    collection = _held_or_404(name, locked_ok=True)
    mode = (body.mode if body is not None and body.mode else None) or (
        "forget" if getattr(collection, "source", "origin") == "shard" else "retire")
    if mode not in ("retire", "forget"):
        raise HTTPException(400, "mode is \"retire\" (keep the data; restorable) or \"forget\" "
                                 "(remove this node's copy and its state)")
    if mode == "forget":
        from ..hold import deposit
        try:
            out = deposit.via_worker("forget", name, kinds=[])
        except deposit.DepositError as e:
            raise HTTPException(409, f"{e} — `louise hold collection forget {name} --yes --here` removes "
                                     f"it in this process when no worker runs") from None
        con = db.control()
        db.log_event(con, "info", "control",
                     f"collection {name!r} forgotten via admin UI: this node's copy and its state removed")
        return {"ok": True, "mode": "forget", **out,
                "note": "This node's copy and its state are gone; the collection can be taken again, "
                        "under any name, from the peers that serve it."}
    toml_path = collections_mod.config_toml_path(name)
    if not toml_path.exists():
        raise HTTPException(400, f"{name!r} has no TOML file to retire")
    retired = toml_path.with_name(f"{name}.toml.removed-{int(time.time())}")
    toml_path.rename(retired)
    con = db.control()
    db.log_event(con, "info", "control",
                 f"collection {name!r} removed via admin UI (TOML retired to "
                 f"{retired.name}; data kept on disk)")
    return {"ok": True, "mode": "retire", "retired_toml": str(retired),
            "data_kept": {"manifest": str(collection.manifest_path),
                           "fts": str(collection.fts_dir),
                           "lancedb": str(collection.lance_dir)},
            "note": "The worker stops ingesting it within one round (no "
                     "restart). To restore, rename the retired file back to "
                     + toml_path.name + ". While retired, its id stays bound to this name: to take "
                     "it again under another name, forget it instead."}


class RemoveBody(BaseModel):
    """`/admin/library/{name}/remove`: `retire` or `forget`; absent, the
    default for the collection's `source` (above)."""
    mode: str = ""


class EmbedModeBody(BaseModel):
    mode: str


@admin_router.post("/library/{name}/embed-mode")
def collection_embed_mode(name: str, body: EmbedModeBody):
    """Per-collection GPU-spending control (off | lazy | all) — each
    collection's manifest carries its own scope, so pausing gutenberg's
    backfill never touches pubmed's, and vice versa. The worker re-reads
    scope every round.

    PERSISTENT: this writes BOTH the runtime scope (immediate effect) and
    `embed` in the collection's file — a Tier-2 edit through the UI. The
    first cut made
    this a runtime-only override that a restart reverted to the TOML, which
    was invariant-10-correct and operationally wrong: the operator set a
    mode seven restarts in a day set back seven times. Invariant 10 holds
    because the UI now edits desired state rather than the DB pretending to
    be it; POST /api/scope remains the runtime-only override for anyone who
    wants one."""
    if body.mode not in collections_mod.EMBED_MODES:
        raise HTTPException(400, "mode must be off | lazy | all | p2p")
    collection = _collection_or_404(name)
    # TOML FIRST — a file write never loses a lock race. The old order
    # wrote the runtime scope first, and on a manifest under continuous
    # pipeline writes that raised "database is locked" BEFORE the TOML was
    # ever written: the 500 reloaded the page and the mode reverted
    # (operator report: wikipedia off -> refresh -> on-demand again).
    # Written as `hold config apply --set embed=…` writes it (07 §7.6): "all
    # p2p" publishes what it embeds, so it comes with sharing on — the
    # Library asked before sending (07 §7.8, 2026-10-19) — in the same write
    toml_path = collections_mod.config_toml_path(name)
    try:
        out = collection_file.set_values(name, {"embed": body.mode})
    except collection_file.SetRefused as e:
        raise HTTPException(400, str(e)) from None
    share = out["share"]
    share_enabled = bool(out["also"].get("share"))
    # Runtime scope + event log are BEST-EFFORT immediacy on top of the
    # persisted desired state: if the manifest is busy right now, the
    # worker still applies the TOML within a round — the setting is never
    # hostage to the write lock, and the page never 500s over it.
    applied_now = True
    try:
        con = db.connect(collection)
        con.execute("PRAGMA busy_timeout=2000")
        scope = db.get_scope(con)
        scope["embed_mode"] = body.mode
        db.set_scope(con, scope)
        db.log_event(con, "info", "control",
                     f"embed mode -> {body.mode!r} for {name!r} via admin UI "
                     f"(written to {toml_path.name}: permanent)")
    except sqlite3.OperationalError:
        applied_now = False
    # 04 §4.5 (2026-10-20): the switch releases or claims the parts this peer
    # leads — the next digest says so, and it goes out at the worker's next
    # beat rather than at the hour
    try:
        node_state.request_digest()
    except Exception:   # noqa: BLE001 — the hourly digest says it anyway
        pass
    # RULE 2 (2026-11-06): saved is not embedding. wikidata was turned on
    # here, this answered ok, and the collection sat paused for hours: what
    # still stops it is said, in words, with what lifts it
    blocked = node_state.embedding_blockers(name, body.mode)
    busy = None if applied_now else ("saved to the TOML; the manifest is busy, so the worker "
                                     "applies it within a round")
    if blocked:
        note = (f"Saved to {toml_path.name}, but nothing will embed until "
                f"{'this is' if len(blocked) == 1 else 'these are'} lifted: " + " ".join(blocked)
                + (f" ({busy})" if busy else ""))
    else:
        note = busy
    return {"ok": True, "embed_mode": body.mode, "persisted": True,
            "applied_now": applied_now, "share": share, "share_enabled": share_enabled,
            "blocked": blocked, "note": note}


@admin_router.post("/library/{name}/resume")
def collection_resume(name: str):
    """The Library's Resume (RULE 2, 2026-11-06): a collection paused on its
    own — `louise node pause <name>`, or carried by `hold collection rename`
    — runs again, as `louise node resume <name>` does, the write recorded in
    the pause history as the Library's. The worker takes it up within a
    round."""
    collection = _collection_or_404(name)
    names = node_state.set_paused(name, False, by="Library (admin)")
    # the pause history records it; the collection's event log is best-effort
    with contextlib.suppress(sqlite3.OperationalError, db.NoManifest):   # none yet: no log to write to
        con = db.connect(collection)
        con.execute("PRAGMA busy_timeout=2000")
        db.log_event(con, "info", "control", f"collection {name!r} resumed via admin UI")
    return {"ok": True, "paused": sorted(names)}


@admin_router.post("/library/{name}/unfreeze")
def collection_unfreeze(name: str):
    """The Library's Unfreeze (docs/notes/collection-freeze.md §11), Resume's
    twin: a frozen collection follows its origin and its peers again, as
    `louise node unfreeze <name>` does — `node_state.set_frozen`, the
    command's own function — the write recorded in the freeze history as
    the Library's. The worker sees the name leave the set within a round and
    asks the fetch and the scan the freeze held back. Freeze itself is not
    offered here, as pause is not: an operator's command-line choice (RULE 2)."""
    collection = _collection_or_404(name)
    names = node_state.set_frozen(name, False, by="Library (admin)")
    # the freeze history records it; the collection's event log is best-effort
    with contextlib.suppress(sqlite3.OperationalError, db.NoManifest):   # none yet: no log to write to
        con = db.connect(collection)
        con.execute("PRAGMA busy_timeout=2000")
        db.log_event(con, "info", "control", f"collection {name!r} unfrozen via admin UI")
    return {"ok": True, "frozen": sorted(names)}


@admin_router.post("/library/{name}/ask-again")
def collection_ask_again(name: str):
    """ASK THE ORIGIN AGAIN (operator, 2026-12-10: "add to RAGE a manual
    trigger to force the check of the entries that it has not been possible
    to fetch from source and that have been held back. Add it to the
    collection's options"; app/rage/ask_again.py): the next fetch pass asks
    once more for the degraded units, those the origin said it does not serve
    and those waiting out a backoff, and the worker starts it now. A 409 in
    plain words where this node does not fetch the collection or its fetch is
    off; a 403 where its licence is not acknowledged (invariant 9)."""
    from ..rage import ask_again
    collection = _collection_or_404(name)
    refused = ask_again.refusal(collection)
    if refused:
        kind, why = refused
        raise HTTPException(403 if kind == "licence" else 409, why)
    try:
        return {"ok": True, **ask_again.ask(collection, by="Library (admin)")}
    except sqlite3.OperationalError as e:
        # the manifest busy past its timeout: nothing recorded, said so
        raise HTTPException(503, f"{name}'s manifest is busy, nothing was recorded — try again "
                                 f"in a minute ({e})") from None


class EmbedSelectBody(BaseModel):
    value: str


@admin_router.post("/library/{name}/embed-select")
def collection_embed_select(name: str, body: EmbedSelectBody):
    """The Library's embed selection (07 §7.8 `embed_select`; operator,
    2026-11-02, wikipedia's "smart"): written to the collection's file as
    `hold config apply --set embed_select=…` writes it. The worker applies
    it after its next scan (app/engines/embed_select.py), the pipeline waiting for
    it meanwhile."""
    _collection_or_404(name)
    if body.value not in collections_mod.EMBED_SELECT:
        raise HTTPException(400, f"value is one of {', '.join(collections_mod.EMBED_SELECT)}")
    try:
        collection_file.set_values(name, {"embed_select": body.value})
    except collection_file.SetRefused as e:
        raise HTTPException(400, str(e)) from None
    return {"ok": True, "embed_select": body.value, "persisted": True}


class EmbedSlicesBody(BaseModel):
    #: the held slices to embed, by name; None = every slice held (the key
    #: leaves the file, and a slice grown later is embedded too)
    slices: list[str] | None = None


@admin_router.post("/library/{name}/embed-slices")
def collection_embed_slices(name: str, body: EmbedSlicesBody):
    """The grow dialog's "embed" group (07 §7.8 `embed_slices`; operator,
    2026-11-07): written to the collection's file as `hold config apply
    --set embed_slices=…` writes it, through its one writer. Only slices
    held here, and at least one. The worker scans the collection on seeing
    the edit (worker._sync_collections), and its slice scope — or, under
    "smart", the embed selection — marks what is not embedded here; until
    then the collection's pipeline waits. Returns the card's line as the
    file now reads."""
    collection = _collection_or_404(name)
    check_embed_slices(collection, body.slices)
    value = "all" if body.slices is None else ",".join(dict.fromkeys(body.slices))
    try:
        collection_file.set_values(name, {"embed_slices": value})
    except collection_file.SetRefused as e:
        raise HTTPException(400, str(e)) from None
    after = collections_mod.by_name(name)
    view = collection_card._embed_slices_view(after) if after is not None else None
    return {"ok": True, "persisted": True,
            "embed_slices": list(after.embed_slices) if after is not None and after.embed_slices else None,
            "line": view["line"] if view else None}


def check_embed_slices(collection, slices: list[str] | None) -> None:
    """Only slices held here, at least one, where there is a choice; None:
    every one held. 400 in words where not."""
    from ..engines import slice_scope
    name = collection.name
    body = EmbedSlicesBody(slices=slices)
    spec = ACQUIRE_REGISTRY.get(collection.plugin)
    one, many = collection_card._slice_noun(spec)
    held = slice_scope.held_slices(collection) or ()
    if len(held) < 2:
        raise HTTPException(400, f"{name} holds {'one' if held else 'no'} {one} apart from the "
                                 f"others: there is nothing to choose between")
    if body.slices is not None:
        if not body.slices:
            raise HTTPException(400, f"Choose at least one {one} to embed. To embed nothing, "
                                     f"set the embed mode to off.")
        unheld = [s for s in body.slices if s not in held]
        if unheld:
            shown = ", ".join(collection_card._slice_short(spec, s) for s in unheld)
            raise HTTPException(400, f"{shown} {'is' if len(unheld) == 1 else 'are'} not held on this "
                                     f"node, so {'it' if len(unheld) == 1 else 'they'} cannot be "
                                     f"embedded here: grow adds {'it' if len(unheld) == 1 else 'them'} first")


class EmbedKindsBody(BaseModel):
    #: the grow profile's two boxes; None = left as the file says
    text: bool | None = None
    images: bool | None = None


@admin_router.post("/library/{name}/embed-kinds")
def collection_embed_kinds(name: str, body: EmbedKindsBody):
    """The grow profile's Text and Images boxes (07 §7.8 `embed_text`,
    `embed_figures`; operator, 2026-12-24: "Embedding mode rules any kind of
    embedding. Embedding of text and images must be different check boxes in
    the grow profile page"): written to the collection's file through its one
    writer, as `hold config apply --set embed_text=… embed_figures=…`. The
    worker reads the file on seeing the edit: the text stage and the figures
    keeper follow it. Returns the card's view as the file now reads."""
    collection = _collection_or_404(name)
    values: dict[str, str] = {}
    if body.text is not None:
        values["embed_text"] = "true" if body.text else "false"
    if body.images is not None:
        check_embed_images(collection)
        values["embed_figures"] = "true" if body.images else "false"
    if not values:
        raise HTTPException(400, "nothing to change")
    try:
        collection_file.set_values(name, values)
    except collection_file.SetRefused as e:
        raise HTTPException(400, str(e)) from None
    after = collections_mod.by_name(name)
    return {"ok": True, "persisted": True,
            "embed_kinds": collection_card._embed_kinds_view(after) if after is not None else None}


def check_embed_images(collection) -> None:
    if getattr(getattr(getattr(collection, "codex", None), "space", None), "figures", None) is None:
        raise HTTPException(400, f"{collection.name} has no images to embed: its space has no figures side")


class TitleBody(BaseModel):
    title: str | None = None


@admin_router.post("/library/{name}/title")
def collection_title(name: str, body: TitleBody):
    """The card's "rename…" (operator, 2026-11-13: "I shall be able to rename
    the 'gui' tag without affecting the whole structure"): the name every
    page shows, written as the collection file's `title` through its one
    writer — no folder, path, manifest or cache is touched, and the key stays
    the local name. Empty: the Codex's name again (app/store/display_names.py)."""
    _held_or_404(name, locked_ok=True)
    title = (body.title or "").strip()
    if "\n" in title or "\r" in title:
        raise HTTPException(400, "a name is one line")
    try:
        collection_file.set_values(name, {"title": title})
    except collection_file.SetRefused as e:
        raise HTTPException(400, str(e)) from None
    display_names.invalidate()
    return {"ok": True, "persisted": True, "title": title or None, "label": display_names.label(name)}


class MethodBody(BaseModel):
    method: str | None = None


@admin_router.post("/library/{name}/method")
def annotations_method(name: str, body: MethodBody):
    """The annotations card's "update by itself" checkbox: the method written
    to the collection's file through its one writer, as `hold config apply
    <name> --set method=…` writes it — or taken out (`None`, unticked: the
    claims are given by hand again). The worker reads the file at its next
    annotations pass (07 §7.8; app/hold/annotation_methods.py). A method that
    cannot make this collection's claims is refused, nothing written."""
    collection = _held_or_404(name)
    if not collections_mod.is_annotations(collection):
        raise HTTPException(400, f"{name}'s records come from its origin: only an annotations "
                                 f"collection updates by a method")
    try:
        collection_file.set_values(name, {"method": body.method or ""})
    except collection_file.SetRefused as e:
        raise HTTPException(400, str(e)) from None
    after = next((a for a in collections_mod.load_annotations() if a.name == name), None)
    return {"ok": True, "persisted": True, "method": getattr(after, "method", None)}


class ShareBody(BaseModel):
    share: bool


@admin_router.post("/library/{name}/share")
def collection_share(name: str, body: ShareBody):
    """The Library's sharing control (07 §7.8 `share`; 04 §4.3): written to
    the collection's file, where the seeder reads it at its next sync.
    Sharing off while the embed mode is `p2p` switches the mode to `all`
    in the same rewrite — p2p publishes, and a node that does not share
    publishes nothing; the Library asked before sending (2026-10-19)."""
    # an OFFLINE (or locked) collection too: offline still seeds as `share`
    # says (07 §7.8, Q3), and the Archive tab's card has the box (2026-12-17)
    # an OFFLINE collection too (operator, 2026-12-17: "Boxed collections can
    # be seeded or not, it shall be selectable in the archive tab"); a LOCKED
    # one is refused as before
    off = collections_mod.locked_by_name(name)
    if off is not None and collections_mod.is_offline_collection(off) and not off.locked:
        collection = off
    else:
        collection = _held_or_404(name)
    # an annotations collection embeds nothing: no [encoder], no embed mode
    # (02 §2.10) — the rewrite carries neither, as its file never had them
    annotations = collections_mod.is_annotations(collection)
    toml_path = collections_mod.config_toml_path(name)
    # written as `hold config apply --set share=…` writes it, the p2p/all
    # meeting point included (app/engines/collection_file.py)
    try:
        out = collection_file.set_values(name, {"share": "true" if body.share else "false"})
    except collection_file.SetRefused as e:
        raise HTTPException(400, str(e)) from None
    changed_mode = "embed" in out["also"]
    embed_mode = None if annotations else (out["also"].get("embed") or collection.embed_mode_default)
    applied_now = True
    if changed_mode:
        try:
            con = db.connect(collection)
            con.execute("PRAGMA busy_timeout=2000")
            scope = db.get_scope(con)
            scope["embed_mode"] = embed_mode
            db.set_scope(con, scope)
            db.log_event(con, "info", "control",
                         f"sharing off for {name!r} via admin UI: embed mode p2p -> 'all' "
                         f"(written to {toml_path.name}: permanent)")
        except sqlite3.OperationalError:
            applied_now = False
    try:
        node_state.request_digest()       # 04 §4.5: sharing on or off moves the lead
    except Exception:   # noqa: BLE001
        pass
    return {"ok": True, "share": body.share, "embed_mode": embed_mode, "embed_mode_changed": changed_mode,
            "persisted": True, "applied_now": applied_now}


class LockBody(BaseModel):
    locked: bool


@admin_router.post("/library/{name}/lock")
def collection_lock_box(name: str, body: LockBody):
    """The card's lock box (operator, 2026-11-27; 07 §7.8 `locked`): kept as
    it is — not searched or shared, nothing fetched or processed, its models
    not loaded for it; only renamed, exported or removed. Written to the
    collection's file as `hold collection lock|unlock` writes it
    (app/hold/collection_lock.py); the worker lets it go, or takes it back, at its
    next round. 400 with the reason where the lock is refused."""
    from ..hold import collection_lock
    _held_or_404(name, locked_ok=True)
    try:
        out = collection_lock.lock(name) if body.locked else collection_lock.unlock(name)
    except collection_lock.LockRefused as e:
        raise HTTPException(400, str(e)) from None
    display_names.invalidate()
    try:
        node_state.request_digest()       # 04 §4.5: what this node serves changed
    except Exception:   # noqa: BLE001
        pass
    return {"ok": True, "persisted": True, **out}


class HiddenBody(BaseModel):
    hidden: bool


@admin_router.post("/library/{name}/hidden")
def collection_hide_box(name: str, body: HiddenBody):
    """The card's hide box (operator, 2026-11-28: "hides the collection to
    the non admin users"; 07 §7.8 `hidden`): shown to admins only. Written to
    the collection's file through its one writer, as `--set hidden=…`; every
    reader route reads the file's listing again at its next request. A
    locked collection's file takes no other value (400, its reason)."""
    _held_or_404(name, locked_ok=True)
    try:
        out = collection_file.set_values(name, {"hidden": "true" if body.hidden else "false"})
    except collection_file.SetRefused as e:
        raise HTTPException(400, str(e)) from None
    return {"ok": True, "persisted": True, "hidden": bool(out.get("hidden", body.hidden))}


class StateBody(BaseModel):
    to: str


@admin_router.get("/library/{name}/state/plan")
def collection_state_plan(name: str, to: str):
    """What a shelf, box, unshelf or unbox does to `name`, in plain words,
    for its confirmation (operator, 2026-12-07: "Any change of state must be
    confirmed"); nothing written (app/hold/archive.py `plan`). 400 for an act not
    offered from the state it is in."""
    from ..hold import archive
    _held_or_404(name, locked_ok=True)
    try:
        return archive.plan(archive.held_root(), name, to)
    except archive.Refused as e:
        raise HTTPException(400, str(e)) from None


@admin_router.post("/library/{name}/state")
def collection_state_change(name: str, body: StateBody):
    """The Library's shelf button and the Archive's unshelf, box and unbox
    (operator, 2026-12-07; 07 §7.8 `state`): the state written to the
    collection's file as `hold collection state` writes it — the worker lets
    it go, or takes it back, at its next round; the bytes move at the offline
    pass (app/hold/archive.py). 400 with the reason where it is refused."""
    from ..hold import archive, collection_lock
    _held_or_404(name, locked_ok=True)
    try:
        out = archive.apply(archive.held_root(), name, body.to)
    except (archive.Refused, collection_lock.LockRefused) as e:
        raise HTTPException(400, str(e)) from None
    display_names.invalidate()
    try:
        node_state.request_digest()       # 04 §4.5: what this node serves changed
    except Exception:   # noqa: BLE001
        pass
    return {"ok": True, "persisted": True, **out}


@admin_router.get("/archive", response_class=HTMLResponse)
def archive_page(request: Request):
    """The Archive tab (operator, 2026-12-07): the offline collections,
    shelved and boxed, each with its acts — unshelf and box when shelved,
    unbox when boxed (app/hold/archive.py)."""
    return TEMPLATES.TemplateResponse(request, "archive.html", {
        "active": "archive", "cards": archive_cards()})


def archive_cards() -> list[dict]:
    """The Archive tab's cards, for the page and `GET /api/hold/collection/cards`."""
    from ..hold import archive
    cards = archive.cards()
    for a in cards:
        c = collections_mod.locked_by_name(a["name"])
        a["label"] = display_names.label(a["name"])
        a["share_not_served"] = collection_card._share_not_served(c) if c is not None and a.get("share") else None
    return cards


def _codex_of(collection):
    codex = getattr(collection, "codex", None)
    if codex is None:
        raise HTTPException(400, f"{collection.name} names no Codex: there are no terms to acknowledge")
    return codex


@admin_router.get("/library/{name}/terms")
def collection_terms(name: str):
    """The terms texts to read before acknowledging them, WHOLE, each checked
    against the Codex's pin (app/hold/ack.py): one, or a step-sister's two.
    `terms_sha256` names what was read; the acknowledgement sends it back.
    409 where this copy lacks a text or holds another."""
    from ..hold import ack, archive
    from ..hold.codex import CodexError
    collection = _held_or_404(name)
    codex = _codex_of(collection)
    try:
        texts = ack.texts(archive.held_root(), name, codex)
    except CodexError as e:
        raise HTTPException(409, str(e)) from None
    return {"license_class": codex.license.cls, "terms_sha256": codex.license.terms_sha256,
            "texts": [{"member": m, "text": b.decode("utf-8", errors="replace")} for m, b in texts]}


class AckBody(BaseModel):
    #: the `terms_sha256` `/terms` gave with the texts the person read
    terms_sha256: str


@admin_router.post("/library/{name}/ack")
def collection_ack(name: str, body: AckBody):
    """The Library's "acknowledge license…": `state/ack.json` recorded as
    `louise hold collection ack` records it (app/hold/ack.py), of the terms
    the page showed. 409, nothing written, where they are not the ones the
    Codex pins. From 2026-09-13 to 2026-12-25 this only named the command,
    so the button could never succeed."""
    from ..engines import licensing
    from ..hold import ack, archive
    from ..hold.codex import CodexError
    from ..node import node_create
    collection = _held_or_404(name)
    codex = _codex_of(collection)
    try:
        ack.record(archive.held_root(), name, codex, read=body.terms_sha256, now=node_create._utc_now())
    except CodexError as e:
        raise HTTPException(409, str(e)) from None
    licensing.reset_peer_acks()          # this process's gates; the worker's reads again within 30 s
    # the acknowledgement is recorded; the event is a courtesy
    with contextlib.suppress(sqlite3.Error, db.NoManifest):
        db.log_event(db.control(), "info", "control",
                     f"licence terms of {name!r} acknowledged from the Library ({body.terms_sha256[:23]}…)")
    return {"ok": True, "terms_sha256": body.terms_sha256}


class BundleExportBody(BaseModel):
    uids: list[str] = []
    limit: int = 100


@admin_router.post("/library/{name}/bundle/export")
def collection_bundle_export(name: str, body: BundleExportBody):
    """`bundles.export.export_bundle` (the retired `bundle export`), QUEUED FOR THE
    WORKER (202): a bundle is signed with the node's private key, and this
    process holds only the public half (app/store/identity.py; operator,
    2026-09-29). The worker builds it in the collection's export workspace
    (EXPORT_DIR, else beside its data — no /tmp assumptions); the page
    polls `GET /api/jobs/<id>` and then downloads it from the route below,
    which removes it. The refusals that need no work are answered here."""
    from fastapi.responses import JSONResponse
    from ..node import jobs
    from ..bundles import export as bundle_export
    collection = _collection_or_404(name, locked_ok=True)
    # invariant 9, "not exchanged": the download is a signed, shareable bundle
    _refuse_withheld(collection, "its vectors are exported as a bundle")
    con = db.connect(collection)
    uids = body.uids or [r["uid"] for r in con.execute(
        "SELECT uid FROM documents WHERE in_scope=1 AND embed_done=1 "
        "ORDER BY CAST(native_id AS INTEGER) LIMIT ?", (max(1, body.limit),))]
    if not uids:
        raise HTTPException(400, "no embedded documents to export")
    try:
        bundle_export.workspace(collection)
    except bundle_export.ExportError as e:
        raise HTTPException(503, str(e))
    job_id = jobs.submit(jobs.EXPORT, {"collection": collection.name, "uids": uids})
    return JSONResponse(status_code=202, content=jobs.view(jobs.get(job_id)))


@admin_router.get("/library/{name}/bundle/export/{job_id}")
def collection_bundle_download(name: str, job_id: int):
    """The bundle a done export job built, once: it is removed as the
    response ends. The path comes from `state/node.sqlite` and is served
    only if it lies in this collection's export workspace."""
    from ..node import jobs
    from ..bundles import export as bundle_export
    collection = _collection_or_404(name, locked_ok=True)
    job = jobs.get(job_id)
    if job is None or job.kind != jobs.EXPORT or job.args.get("collection") != name:
        raise HTTPException(404, f"no export job {job_id} for {name}")
    if job.state != jobs.DONE:
        raise HTTPException(409, f"export job {job_id} is {job.state}"
                                 + (f": {job.error}" if job.error else ""))
    try:
        where = bundle_export.workspace(collection)
    except bundle_export.ExportError as e:
        raise HTTPException(503, str(e))
    f = jobs.export_file(job, where)
    if f is None:
        raise HTTPException(410, f"export job {job_id}'s file is gone")
    return FileResponse(f, media_type="application/gzip", filename=f.name,
                        background=BackgroundTask(jobs.collected, job_id))


@admin_router.post("/library/{name}/bundle/import")
async def collection_bundle_import(name: str, request: Request,
                                    filename: str = "upload.tar.gz"):
    """Accepts a bundle tar.gz as the raw request body (no multipart — no new
    dependency) and drops it into the collection's inbox, where the worker's
    existing drain imports it with the full verification ladder next round.
    The UI upload is just a delivery mechanism: admission stays the
    importer's job, identical to a bundle arriving by hand or coordinator."""
    from ..bundles import importer as bundle_importer
    collection = _collection_or_404(name)
    safe_stem = re.sub(r"[^A-Za-z0-9_.-]", "_", Path(filename).stem) or "upload"
    inbox = bundle_importer.inbox_dir(collection)
    entry = inbox / f"{safe_stem}-{int(time.time())}"

    limit = 4 << 30
    received = 0
    with tempfile.NamedTemporaryFile(dir=str(inbox.parent) if inbox.parent.is_dir()
                                      else None, delete=False, suffix=".tar.gz") as spool:
        spool_path = Path(spool.name)
        async for chunk in request.stream():
            received += len(chunk)
            if received > limit:
                spool.close()
                spool_path.unlink(missing_ok=True)
                raise HTTPException(413, "bundle upload exceeds 4 GiB")
            spool.write(chunk)
    if received == 0:
        spool_path.unlink(missing_ok=True)
        raise HTTPException(400, "empty upload")

    try:
        with tarfile.open(spool_path, "r:gz") as tar:
            entry.mkdir(parents=True, exist_ok=True)
            # "data" (3.12) refuses path traversal, devices and links leaving
            # the destination; a hard-link member is refused too (never a
            # second name for a file: app/format/file_copy.py)
            tar.extractall(entry, filter=file_copy.refuse_hard_links("data"))
    except (tarfile.TarError, file_copy.HardLinkMember) as e:
        shutil.rmtree(entry, ignore_errors=True)
        raise HTTPException(400, f"not a valid bundle tar.gz: {e}")
    finally:
        spool_path.unlink(missing_ok=True)

    # a tar of the bundle DIRECTORY has one wrapping folder — unwrap it so
    # the entry itself holds header.json etc., as the importer expects
    children = list(entry.iterdir())
    if len(children) == 1 and children[0].is_dir():
        inner = children[0]
        for item in inner.iterdir():
            item.rename(entry / item.name)
        inner.rmdir()

    con = db.connect(collection)
    db.log_event(con, "info", "bundle",
                 f"bundle uploaded via admin UI -> inbox/{entry.name} "
                 f"({received} bytes); worker imports it next round")
    return {"queued": True, "entry": entry.name,
            "note": "The worker verifies and imports it within one round; "
                     "watch the System log for the verdict."}


# ---------------- Network ----------------

@admin_router.get("/network", response_class=HTMLResponse)
def network_page(request: Request):
    return TEMPLATES.TemplateResponse(request, "network.html", {"active": "network",
                                                                "identity": _fetch_identity()})


def _fetch_identity() -> dict:
    """The Network tab's "Identity to origins" (operator, 2026-12-08): the
    name declared to an origin that asks who is fetching, where it comes
    from, and the User-Agent it makes (app/store/fetch_identity.py)."""
    shown, source = fetch_identity.resolved()
    return {"identity": shown, "from": source, "custom": source == fetch_identity.CUSTOM,
            "peer_id": fetch_identity.peer_id(), "user_agent": fetch_identity.user_agent(),
            "max_chars": fetch_identity.MAX_CHARS}


class FetchIdentityBody(BaseModel):
    identity: str | None = None      # None or blank: the peer id again


@admin_router.get("/network/identity")
def get_fetch_identity():
    return _fetch_identity()


@admin_router.post("/network/identity")
def set_fetch_identity(body: FetchIdentityBody):
    """Writes platform.toml `[node] fetch_identity` (desired state, invariant
    10) through its one writer, `fetch_identity.write`; in force at the next
    request in every process, no restart."""
    value = (body.identity or "").strip() or None
    try:
        out = fetch_identity.write(value)
    except (ValueError, platform_config.schedule_mod.ScheduleError) as e:
        raise HTTPException(400, str(e)) from None
    if out["changed"]:
        from ..engines import model_pins
        model_pins.node_event("info", f"identity to origins set from the Network tab: {out['identity']} "
                                      f"({out['from']})")
    return {**_fetch_identity(), "changed": out["changed"]}


def _bandwidth_payload() -> dict:
    """Live per-class rates from the transfer manager (P0.7). Split out from
    bandwidth_stream()'s infinite generator so it's testable without consuming
    a live, never-ending SSE stream (a sync generator blocked in time.sleep()
    inside a worker thread can't be reliably cancelled mid-sleep by anyio, so
    driving the real endpoint to completion in-process is a hang risk).

    Reports BOTH processes. A token bucket is per-process state, and the
    bytes an operator cares about — acquisition, seeding — move in the
    worker, so this used to be a flat zero line next to a saturated link.
    The worker publishes its own rates to the control table each loop
    (db.publish_worker_rates) and they are summed in here per class.

    The worker's contribution is dropped, not carried forward, once its
    sample goes stale: a frozen number on a live graph reads as traffic that
    is not happening. `worker` in the payload says which of those two
    situations the reader is looking at, so the UI never has to guess.
    """
    payload = transfer_manager.get_manager().rates()
    worker_rates = age = None
    seeding_view: dict = {"collections": [], "torrents": 0, "at": None, "age_seconds": None}
    worker_stats: dict = {}
    con = None
    try:
        # read_only_connect, not connect: this runs every couple of seconds
        # per subscriber, and connect() re-runs the schema script and the
        # ALTER TABLE migrations each call — write-path work on a manifest
        # the pipeline threads are already contending for.
        con = db.read_only_control()          # the worker's samples: state/node.sqlite
        if con is not None:
            worker_rates, age = db.read_worker_rates(con)
            # the seeding table rides the SAME cheap reader (one read-only
            # connection per poll — the test pins that): what this node
            # serves to peers, summed a collection a group (`_seeding_view`)
            seeding_view = _seeding_view(con)
            # ...and so does the per-collection stats snapshot the
            # download split below is derived from (one more row)
            worker_stats = (db.read_worker_stats(con)[0] or {})
    except sqlite3.Error:
        # the manifest being briefly unavailable must not break the graph
        worker_rates, age = None, None
    finally:
        if con is not None:
            con.close()
    if worker_rates:
        for direction in ("down", "up"):
            mine = payload.get(direction, {})
            theirs = worker_rates.get(direction, {}) or {}
            for cls, value in theirs.items():
                try:
                    mine[cls] = round(mine.get(cls, 0.0) + float(value), 1)
                except (TypeError, ValueError):
                    continue
            payload[direction] = mine
    payload["worker"] = {
        "reporting": bool(worker_rates),
        "age_seconds": round(age, 1) if age is not None else None,
        "max_age_seconds": db.WORKER_RATES_MAX_AGE_S,
    }
    payload["seeding"] = seeding_view
    # WHAT A PERSON CAN ACT ON: one download total, one upload total, and
    # the download split BY COLLECTION (measured by the worker's fetch
    # recorder: bytes over wall time). The priority classes above stay in
    # the payload for tests and the API, but they answer a scheduler's
    # question, not an operator's — "interactive 0, delta 0, backfill 0,
    # seeding 0" told nobody which corpus was downloading how fast.
    payload["totals"] = {
        "down": round(sum(float(v or 0) for v in payload.get("down", {}).values()), 1),
        "up": round(sum(float(v or 0) for v in payload.get("up", {}).values()), 1),
    }
    downloads = []
    # The sample is keyed on collection NAME and nothing prunes it, so a
    # retired collection kept appearing on the Network page — named, with a
    # frozen rate — after it had left the Library entirely. The listing has
    # to agree with what the node actually holds.
    live_names = {c.name for c in collections_mod.load_all()}
    for name, entry in worker_stats.items():
        if name not in live_names:
            continue
        try:
            fetch = stats_mod.rates(entry).get("fetch") or {}
        except Exception:   # noqa: BLE001 — a malformed sample must not break the page
            continue
        bps = fetch.get("bytes_per_s_wall")
        if bps:
            downloads.append({"collection": name, "bytes_per_s": round(float(bps), 1)})
    downloads.sort(key=lambda d: -d["bytes_per_s"])
    payload["downloads"] = downloads
    return payload


#: the seeding summary of the rows the worker last wrote: (database, its
#: `seeding_table_at`, the summary). Summed again only when the worker
#: wrote — every 10 s at most — not on every subscriber's 2 s poll
_SEEDING_VIEW: list = [None, None, None]
#: when this process last asked the worker for the table (`_ask_for_seeding`)
_SEEDING_ASKED: list = [0.0]


def _seeding_view(con) -> dict:
    """The Network page's seeding groups (app/acquire/seeding.py
    `read_summary`), from the rows the worker writes while a page asks."""
    from ..acquire import seeding
    from ..store import node_state
    key = (str(node_state.path()), seeding._float_control(con, seeding.SEEDING_AT_KEY))
    cached = _SEEDING_VIEW
    if key[1] is not None and cached[0] == key[0] and cached[1] == key[1]:
        view = dict(cached[2])
    else:
        view = seeding.read_summary(con)
        _SEEDING_VIEW[:] = [key[0], key[1], view]
        view = dict(view)
    if view.get("at") is not None:
        view["age_seconds"] = round(max(0.0, time.time() - view["at"]), 1)
        if view["age_seconds"] > 60.0:
            view.update(collections=[], torrents=0)
    return view


def _ask_for_seeding(now: float | None = None) -> bool:
    """A Network page is open: ask the worker to keep the seeding table
    current (operator, 2026-12-11: "update it only when a page asks for
    it"). At most every ASK_EVERY_S per process; the worker writes rows only
    while an ask is fresh. True when asked now."""
    from ..acquire import seeding
    t = time.time() if now is None else now
    if 0 <= t - _SEEDING_ASKED[0] < seeding.ASK_EVERY_S:
        return False
    _SEEDING_ASKED[0] = t
    con = None
    try:
        con = db.control()
        seeding.ask(con, now=t)
        return True
    except sqlite3.Error:
        return False
    finally:
        if con is not None:
            con.close()


@admin_router.get("/network/bandwidth/stream")
def bandwidth_stream():
    def gen():
        while True:
            _ask_for_seeding()
            yield f"data: {json.dumps(_bandwidth_payload())}\n\n"
            time.sleep(2)
    return StreamingResponse(gen(), media_type="text/event-stream")


@admin_router.get("/network/seeding/members")
def seeding_members(collection: str = "", limit: int = 500):
    """One collection's torrents, most uploaded first — what the Network
    page shows when a group is opened (the stream carries the groups only:
    56,289 rows every 2 s were 25 MB a poll)."""
    from ..acquire import seeding
    con = db.read_only_control()
    if con is None:
        return {"rows": [], "total": 0}
    try:
        return seeding.read_members(con, collection or None, min(max(1, limit), 5000))
    finally:
        con.close()


class BandwidthOverrideBody(BaseModel):
    rate: str | None = None          # e.g. "10Mbit"; None clears the override
    hours: int = 12


@admin_router.post("/network/bandwidth/override")
def set_bandwidth_override(body: BandwidthOverrideBody):
    """architecture-v2.md §14's "boost bandwidth tonight" — a Tier-3 runtime
    verb, NOT desired state: it carries an expiry and is never written to
    platform.toml (CLAUDE.md invariant 10)."""
    try:
        rate_bps = transfer_schedule.parse_rate(body.rate)
    except transfer_schedule.ScheduleError as e:
        raise HTTPException(400, str(e))
    # node.sqlite: the worker reads it from the same place (app/store/node_state.py)
    node_state.set_bandwidth_override(rate_bps, ttl_seconds=max(1, body.hours) * 3600)
    # apply to this process too, so its own SSE feed reflects the change at once
    transfer_manager.get_manager().set_override(rate_bps)
    message = (f"bandwidth override {'cleared' if rate_bps is None else body.rate} "
               f"({body.hours}h)")
    try:
        db.log_event(db.control(), "info", "control", message)
    except Exception:   # noqa: BLE001 — the override is set; the event is a courtesy
        print(f"[info:control] {message}", flush=True)
    return {"ok": True, "rate_bps": rate_bps, "hours": body.hours}


# ---------------- System ----------------

def _reranker_label(recipe, speed=None) -> str:
    if recipe is None:
        return "(none — fused order)"
    label = f"{recipe.model or '(model not named)'} @ {recipe.url} ({recipe.api})"
    if speed is not None and speed.model != recipe.model:
        label += f"; under Speed {speed.model}"
    return label


def _encoder_label(c) -> str:
    """The encoder the collection RUNS — `collections.recipe_for`, the one
    resolution the worker and search use: its own file's, since there is no
    default one (operator, 2026-09-18)."""
    try:
        r = collections_mod.recipe_for(c)
    except collections_mod.NoEncoder:
        return "(none — non-compliant)"
    return f"{r.model} @ {r.url}" + (" (+query encoder)" if r.query_url else "")


def _refresh_of(c) -> str:
    """How often this peer asks the collection's source once it is made
    (`fetch_settings.refresh_of`, the resolution the worker's cycle uses)."""
    from app.acquire import fetch_settings
    try:
        return fetch_settings.refresh_of(c)
    except Exception:   # noqa: BLE001 — a view: an unknown plugin reads the default
        return fetch_settings.DEFAULT_REFRESH


def _falls_back(names: list[str]) -> str:
    return ("used by " + ", ".join(names)) if names else \
        "used by no collection — each names its own"


def _effective_config() -> dict:
    # ONLY WHAT IS GLOBAL (operator, 2026-09-18). The page listed
    # EMBED_MODEL, CHUNK_TOKENS, CHUNK_OVERLAP, CHUNK_VERSION and
    # CLEANING_VERSION as the node's, while each collection's encoder comes
    # from its own file and its chunker and cleaning from its Codex — a
    # column of values that decided nothing it appeared to decide. What
    # each collection runs is Tier 2, below. EMBED_URL is gone altogether:
    # there is no default encoder. RERANK_URL stays, saying who reaches it.
    cols = collections_mod.load_all()
    rerank_users = [c.name for c in cols if getattr(c, "reranker", None) is None]
    tier1 = {
        "CHAT_URL": config.CHAT_URL,
        "CHAT_API": f"{config.CHAT_API} — the protocol CHAT_URL speaks",
        "CHAT_MODEL": config.ENV_CHAT_MODEL + (f" — platform.toml [models]: {config.CHAT_MODEL} is in force "
                                               f"({node_mode.current()} mode's)"
                                               if config.CHAT_MODEL != config.ENV_CHAT_MODEL else ""),
        "VEGA_URL": config.VEGA_URL or "(unset — an api = \"vega\" encoder embeds nothing)",
        "TRANSLATE_URL": config.TRANSLATE_URL or "(unset — the chat model translates, slowly)",
        "GPU_PROBE_URL": config.GPU_PROBE_URL or "(unset — no GPU panel)",
        "RERANK_URL": (f"{config.RERANK_URL} — the reranker of last resort, "
                       f"{_falls_back(rerank_users)}") if config.RERANK_URL
                      else "(unset — a collection with no [reranker] keeps its fused order)",
        "FTS_VERSION": config.FTS_VERSION, "EMBED_VERSION": config.EMBED_VERSION,
        "ENTITY_VERSION": config.ENTITY_VERSION, "FETCH_VERSION": config.FETCH_VERSION,
        "DISCOVER_INTERVAL_MIN": config.DISCOVER_INTERVAL_MIN,
        "SCAN_INTERVAL_MIN": (config.SCAN_INTERVAL_MIN if config.SCAN_INTERVAL_MIN is not None
                              else "(unset — each collection's [fetch] refresh)"),
        "ADMIN_TOKEN": "(set)" if config.ADMIN_TOKEN else "(unset — admin routes locked)",
    }
    tier2 = [{
        "collection": c.name, "label": display_names.label(c.name),
        "plugin": collection_card._plugin_label(c.plugin), "profile": c.profile,
        "embed_mode": c.embed_mode_default, "acquire_enabled": c.acquire_enabled,
        "refresh": _refresh_of(c),
        "license_ack": "(recorded)" if c.license_ack else "(none)",
        "embed_recipe": _encoder_label(c),
        # THE resolution search uses (collections.reranker_for): the
        # collection's [reranker], else RERANK_URL, else none — and under
        # the reader's Speed, its stand-in (collections.reranker_used)
        "reranker": _reranker_label(collections_mod.reranker_for(c),
                                    collections_mod.reranker_used(c, speed=True)),
    } for c in cols]

    # platform.toml is the OTHER Tier-2 file (architecture-v2.md §14). Shown
    # separately from collections/*.toml because it is node-level, not
    # per-collection.
    pc = platform_config.load()
    def _rate(value):
        return f"{value / 1_000_000:.1f} MB/s" if value is not None else "unlimited"
    tier2_platform = {
        "source": str(pc.source_path) if pc.source_path else "(no platform.toml — defaults)",
        "bandwidth.down_max": _rate(pc.bandwidth.down_max_bps),
        "bandwidth.up_max": _rate(pc.bandwidth.up_max_bps),
        "bandwidth.reserve_interactive": f"{pc.bandwidth.reserve_interactive:.0%}",
        "bandwidth.schedule": pc.bandwidth.schedule_text or "always full",
        # each mode's own budget, where [modes] sets one (app/store/node_mode.py)
        **{f"modes.{m}": (f"run mode {node_mode.run_of(m, pc.modes)}; budget down "
                          f"{_rate(node_mode.budget(m, pc)['down'])}, up {_rate(node_mode.budget(m, pc)['up'])}")
           for m in node_mode.MODES},
        "transfer.workers": pc.transfer.workers,
        "transfer.per_endpoint": pc.transfer.per_endpoint,
        "transfer.segments_per_file": pc.transfer.segments_per_file,
        "ask.latency_budget_ms": pc.ask.latency_budget_ms,
        "ask.translate_share": f"{pc.ask.translate_share:.0%}",
        # the resolution the web's timer reads (app/engines/idle_trim.py `timeout_s`)
        "web.idle_trim_s": _idle_trim_said(),
    }
    if pc.embed_defaults:
        # still parsed, so an older platform.toml loads — and said to be
        # ignored, so nobody believes it decides anything
        tier2_platform["encoder_defaults"] = (
            f"IGNORED ({', '.join(sorted(pc.embed_defaults))}): there is no default "
            f"encoder — a collection names its own in its file (operator, 2026-09-18)")

    # the node's overrides from THE resolution the worker uses
    # (app/store/node_state.py); scope is per-collection and stays in its manifest
    override = node_state.bandwidth_override()
    tier3 = {"mode (state/node.sqlite, survives a restart)": node_mode.current(),
             "worker_state (state/node.sqlite)": node_state.worker_state(),
             "scope (control table)": _control_scope(),
             "bandwidth override (state/node.sqlite, expires)":
                 _rate(override) if override else "(none)"}
    return {"tier1": tier1, "tier2": tier2, "tier2_platform": tier2_platform, "tier3": tier3}


def _control_scope():
    """The control table's scope, or why it cannot be read (2026-11-28: the
    System tab answered 500 while the control manifest's header was
    overwritten)."""
    try:
        con = db.connect()
    except Exception as e:  # noqa: BLE001 — sorted: a lock is raised as before
        why = db.unreadable(e)
        if why is None:
            raise
        return f"(cannot be read: {why})"
    try:
        return db.get_scope(con)
    finally:
        con.close()


def _idle_trim_said() -> str:
    from ..engines import idle_trim
    s = idle_trim.timeout_s()
    return "never" if s <= 0 else f"{s:.0f} s without a question"


def _ping(url: str) -> bool:
    """Split out from _health_pings() so tests can stub network access
    without touching httpx.Client globally (which would also break
    TestClient itself, since it's httpx-based)."""
    try:
        with httpx.Client(timeout=1.5) as client:
            return client.get(url).status_code < 500
    except Exception:
        return False


def _health_pings() -> list[dict]:
    endpoints: dict[str, list[str]] = {}
    endpoints.setdefault(config.CHAT_URL, []).append("CHAT_URL")
    if config.TRANSLATE_URL:
        endpoints.setdefault(mt.health_url(), []).append("TRANSLATE_URL")
    if config.RERANK_URL:
        endpoints.setdefault(config.RERANK_URL, []).append("RERANK_URL")
    # per-collection [embed] recipes (doc amendment 9): each declared
    # endpoint — including a bi-encoder's query side — is pinged too
    for c in collections_mod.load_all():
        if c.embed is not None:
            endpoints.setdefault(c.embed.url, []).append(f"{c.name}.embed")
            if c.embed.query_url:
                endpoints.setdefault(c.embed.query_url, []).append(f"{c.name}.query")
        # and its reranker (05 §5.6) — a collection file's [reranker] is
        # an endpoint like any other, and was the one the page left out
        own = getattr(c, "reranker", None)
        if own is not None:
            endpoints.setdefault(own.url, []).append(f"{c.name}.rerank")
    # all at once: each that does not answer costs its whole timeout, and one after
    # the other they were the System page's wait (operator, 2026-12-26)
    with ThreadPoolExecutor(max(1, min(16, len(endpoints)))) as pool:
        answers = list(pool.map(_ping, endpoints))
    return [{"names": names, "url": url, "ok": ok} for (url, names), ok in zip(endpoints.items(), answers)]


def _recent_events(con, limit: int = 50) -> list[dict]:
    return [dict(r) for r in con.execute(
        "SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))]


def _recent_events_all(limit: int = 60) -> list[dict]:
    """Events from EVERY collection, newest first, tagged with their
    collection.

    Events live in per-collection manifests, so reading only the default
    collection's table hid every genesis verdict, gate pause, acquisition
    failure and import error belonging to the other collections — the
    System page looked calm while a collection was stuck. One connection
    per collection, `limit` rows each, merged and re-sorted here: the row
    counts are small and the alternative (a UNION over attached databases)
    would couple the page to every manifest being attachable at once."""
    rows: list[dict] = []
    # THE NODE'S OWN LINES (state/node.sqlite, `db.control`): the worker's,
    # the scheduler's, the seeder's, the control events — since 2026-11-28;
    # older node lines stay in the manifests they were written to, read below
    try:
        con = db.read_only_control()
        if con is not None:
            try:
                for r in con.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)):
                    rows.append({**dict(r), "collection": "node"})
            finally:
                con.close()
    except Exception:   # noqa: BLE001 — the node's log missing must not blank the rest
        pass
    for collection in collections_mod.load_all():
        try:
            con = db.connect(collection)
        except Exception:   # noqa: BLE001 — a broken collection must not
            continue        # blank the whole log
        try:
            for r in con.execute(
                    "SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)):
                event = dict(r)
                # the manifest that STORES a node-wide line is not its subject
                event["collection"] = ("node" if event.get("stage") in db.NODE_STAGES
                                       else collection.name)
                rows.append(event)
        except Exception:   # noqa: BLE001 — same reasoning per collection
            continue
    rows.sort(key=lambda e: (e.get("ts") or 0, e.get("id") or 0), reverse=True)
    return rows[:limit]


#: the Models panel's fields, in its order: (form field, use, where it is written)
MODEL_FIELDS = (
    ("chat_large", "chat, large: query mode's", "platform.toml [models] chat_large"),
    ("chat_small", "chat, small: embed mode's", "platform.toml [models] chat_small"),
    ("chat", "chat: custom mode's, and the others' where theirs is empty", "platform.toml [models] chat"),
    ("translate", "translation", "platform.toml [models] translate"),
    ("image_to_text", "image to text: what a picture shows, in words (a step-sister's describer)",
     "platform.toml [models] image_to_text"),
    ("speaker", "speaker recognition: which enrolled reader asked a spoken question (empty: off)",
     "platform.toml [models] speaker"),
    ("reading", "translation, by source language", "platform.toml [translate] reading"),
    ("stt_model", "speech to text", "platform.toml [speech]"),
    ("vad_model", "voice activity", "platform.toml [speech]"),
    ("tts_model", "text to speech", "platform.toml [speech]"),
    ("tts_voice", "text to speech: an admin's voice, and everyone's fallback", "platform.toml [speech]"),
    ("admin_voices", "text to speech: an admin's voice by language, before that one (it=…)",
     "platform.toml [speech]"),
    ("synthetic_voices", "text to speech: everyone else's, by language (it=…, en=…)",
     "platform.toml [speech]"),
    ("tts_steps", "text to speech: the steps of one synthesis (4–64; empty, the model's own 32)",
     "platform.toml [speech]"),
)


def _reading_text(reading: dict[str, str]) -> str:
    return ", ".join(f"{lang} = {m}" for lang, m in sorted(reading.items()))


def _parse_reading(text: str) -> dict[str, str]:
    """The reading field, 'la = model, grc = model', as the table it writes;
    ValueError naming what does not read."""
    out: dict[str, str] = {}
    for item in filter(None, (p.strip() for p in re.split(r"[,\n;]", text or ""))):
        lang, sep, model = item.partition("=")
        lang, model = lang.strip().lower(), model.strip().strip('"').strip()
        if not sep or not re.fullmatch(r"[a-z]{2,3}(-[a-z0-9]+)?", lang) or not model:
            raise ValueError(f"{item!r}: a source language and a model, as  la = index-translate-9b")
        out[lang] = model
    return out


def _node_models() -> list[dict]:
    """The models the node uses beside the collections' own, for the System
    page's Models panel (operator, 2026-11-15: "In system I don't see any
    settings for chat, vad, stt, tts and translator, add them"; then "I want
    them to be editable from the page for quick testing"): each with its value,
    its server, and the file key the page writes — the same desired state the
    command line writes (`node speech set`; `[models]`), applied at the next
    request, no restart. Chat and translation fall back to the environment's
    CHAT_MODEL / TRANSLATE_MODEL where [models] names none."""
    from ..ask import voice
    speech = voice.settings_or_none()
    try:
        files = platform_config.load().models
    except Exception:   # noqa: BLE001 — the page shows the rest
        files = platform_config.ModelsConfig()
    value = {
        # THE TWO CHAT MODELS (operator, 2026-11-25: "The current chat model
        # setting becomes 2 chat settings, large one and a small one"): chat
        # mode's and embed mode's, each as `config.chat_model_for` resolves it
        "chat_large": config.chat_model_for(node_mode.QUERY),
        "chat_small": config.chat_model_for(node_mode.EMBED),
        # ...and custom mode's: `[models] chat`, the one setting there was
        "chat": config.chat_model_for(node_mode.CUSTOM),
        "translate": config.TRANSLATE_MODEL,
        "image_to_text": config.image_to_text_model() or "",
        "speaker": config.speaker_model() or "",
        "reading": _reading_text(_reading_models()),
        **{k: getattr(speech, k) or "" for k in platform_config.SPEECH_KEYS},
    }
    # what an empty field goes back to, and whose it is: the one `[models]
    # chat` there was where the file still names it, the environment's otherwise
    chat_default = files.chat or config.ENV_CHAT_MODEL
    chat_from = "[models] chat" if files.chat else "the environment"
    default = {"chat_large": chat_default, "chat_small": chat_default, "chat": config.ENV_CHAT_MODEL,
               "translate": config.ENV_TRANSLATE_MODEL}
    default_from = {"chat_large": chat_from, "chat_small": chat_from, "chat": "the environment",
                    "translate": "the environment"}
    server = {"translate": config.TRANSLATE_URL, "reading": config.TRANSLATE_URL}
    in_force = {node_mode.QUERY: "chat_large", node_mode.EMBED: "chat_small"}.get(node_mode.current(), "chat")
    return [{"field": f, "use": use, "set_in": where, "value": value[f] or "",
             "default": default.get(f), "default_from": default_from.get(f),
             "overridden": f in default and bool(getattr(files, f, None)),
             "in_force": f == in_force,
             "server": server.get(f, config.CHAT_URL)}
            for f, use, where in MODEL_FIELDS]


@admin_router.post("/system/models")
async def system_models_set(request: Request):
    """The Models panel's form: each field that changed written into
    platform.toml — `[models] chat_large|chat_small|translate` (empty, or
    the value it falls back to: the key removed, `[models] chat`'s or the
    environment's in force), `[translate]
    reading`, `[speech]` through `voice.write` (as `node speech set`). Each
    write is read back before it replaces the file. What changed goes to the
    node's log; an error comes back on the page, nothing changed."""
    from urllib.parse import quote
    from ..ask import voice
    form = await request.form()
    try:
        said = set_models({f: str(form.get(f, "")) for f, _, _ in MODEL_FIELDS if f in form})
    except (ValueError, *voice.LOAD_ERRORS) as e:
        return RedirectResponse(f"/admin/system?models_error={quote(str(e)[:300])}#sys-models", status_code=303)
    return RedirectResponse("/admin/system?models_saved=1#sys-models" if said else "/admin/system#sys-models",
                            status_code=303)


def set_models(given: dict[str, str]) -> list[str]:
    """Each model field that changed, written into platform.toml; what
    changed, in words. ValueError, or the file's own error: nothing of the
    step that failed is written."""
    from ..engines import model_pins
    from ..ask import voice
    got = {f: v.strip() for f, v in given.items()}
    now = {m["field"]: m["value"] for m in _node_models()}
    path = platform_config.platform_path()
    said: list[str] = []
    models: dict[str, str | None] = {}
    default = {m["field"]: (m["default"], m["default_from"]) for m in _node_models()}
    # `chat` too (custom mode's, and the others' where theirs is empty): the
    # page showed it and the save ignored it (found 2026-11-28, with the
    # drop-down)
    for f in ("chat_large", "chat_small", "chat", "translate", "image_to_text", "speaker"):
        if f in got and got[f] != now[f]:
            back, whose = default[f]
            models[f] = None if got[f] in ("", back) else got[f]
            said.append(f"{f} → " + (got[f] or (f"{back} ({whose}'s)" if back else "none")))
    if "reading" in got and got["reading"] != now["reading"]:
        reading = _parse_reading(got["reading"])
        platform_config.set_keys(path, "translate", {"reading": reading or None})
        said.append(f"reading → {_reading_text(reading) or 'none'}")
    if models:
        platform_config.set_keys(path, "models", models)
    speech = {k: got[k] for k in platform_config.SPEECH_KEYS if k in got and got[k] != now[k]}
    if speech:
        voice.write(path, speech)
        said += [f"{k} → {v or 'none'}" for k, v in speech.items()]
    if said:
        model_pins.node_event("info", "models set from the System page: " + "; ".join(said))
    return said


def _node_modes() -> dict:
    """The System page's Mode panel (operator, 2026-11-25): the mode the node
    is in, and what each of the two sets — its chat model, the run mode it
    switches to, its network budget as written and as in force."""
    try:
        pc = platform_config.load()
    except Exception:   # noqa: BLE001 — the page shows the rest; Models says the file
        pc = platform_config.PlatformConfig()
    def _rate(value):
        return f"{value / 1_000_000:.1f} MB/s" if value is not None else "unlimited"
    rows = []
    for mode, label in node_mode.LABELS:
        b = node_mode.budget(mode, pc)
        rows.append({
            "mode": mode, "label": label, "says": node_mode.SAYS[mode],
            "chat_model": config.chat_model_for(mode),
            "run": node_mode.run_of(mode, pc.modes),
            # query mode's keys keep the morning's name (`chat_*`); custom has none: [budget]'s
            "key": {node_mode.QUERY: "chat", node_mode.EMBED: "embed"}.get(mode),
            "down": pc.modes.written(f"{'chat' if mode == node_mode.QUERY else mode}_down_max"),
            "up": pc.modes.written(f"{'chat' if mode == node_mode.QUERY else mode}_up_max"),
            "down_in_force": _rate(b["down"]), "up_in_force": _rate(b["up"]),
        })
    for r in rows:
        r["network"] = pc.modes.network(r["mode"])      # None: custom, its run mode decides
        r["network_key"] = {node_mode.QUERY: "query_network", node_mode.EMBED: "embed_network"}.get(r["mode"])
        # embed mode's embedding choice (who embeds a backlog): embed mode's only
        r["embedding"] = pc.modes.embedding(r["mode"])
    return {"mode": node_mode.current(), "rows": rows, "networks": platform_config.NETWORK_LABELS,
            "embeddings": platform_config.EMBEDDING_LABELS,
            # one model named for both: a switch changes no model, said on the page (RULE 2)
            "one_model": (rows[0]["chat_model"] if len({r["chat_model"] for r in rows}) == 1 else None),
            "budget": {"down": _rate(pc.bandwidth.down_max_bps), "up": _rate(pc.bandwidth.up_max_bps)}}


@admin_router.post("/system/mode")
async def system_mode_set(request: Request):
    """The Mode panel's two buttons: the node switched to embed or chat mode
    (`node_mode.switch`, as `louise node mode` and `POST /api/mode` do),
    recorded with who asked, and back to the page."""
    from urllib.parse import quote
    from ..engines import model_pins
    form = await request.form()
    mode = node_mode.named(form.get("mode", ""))
    if mode is None:
        return RedirectResponse(f"/admin/system?mode_error={quote('mode is embed, query or custom')}#sys-mode",
                                status_code=303)
    client = request.client.host if request.client else "?"
    got = node_mode.switch(mode, by=f"the System page, from {client}")
    if got["changed"]:
        model_pins.node_event("info", f"node switched to {mode} mode from the System page "
                                      f"(was {got['before']}); run mode {got['run']}")
    # SWITCHED, NOT SAVED (operator, 2026-12-08: "When embed/query or custom
    # mode is selected, the per-mode setting is expanded"): `mode_saved` opens
    # the per-mode settings, for the form that wrote them; a switch keeps them
    # collapsed
    # the mode it was in already: said so, never "switched"
    return RedirectResponse(f"/admin/system?mode_switched={1 if got['changed'] else 0}#sys-mode",
                            status_code=303)


@admin_router.post("/system/modes")
async def system_modes_set(request: Request):
    """The Mode panel's settings: each mode's network choice and network
    budget and embed mode's embedding choice, each one that changed written
    into platform.toml's `[modes]` (read back before it replaces the file;
    an empty budget: the key removed, `[budget]`'s in force). Every gate
    reads the network choice from the file, so it is in force at once; the
    worker applies a budget, and the embedding choice to the collections it
    governs, at its next round. No restart."""
    from urllib.parse import quote
    form = await request.form()
    try:
        values = set_modes({k: str(form.get(k, "")) for k in platform_config.MODES_KEYS if k in form})
    except Exception as e:   # noqa: BLE001 — a file that does not load is said, not rewritten
        return RedirectResponse(f"/admin/system?mode_error={quote(str(e)[:300])}#sys-mode", status_code=303)
    return RedirectResponse("/admin/system?mode_saved=1#sys-mode" if values else "/admin/system#sys-mode",
                            status_code=303)


def set_modes(form: dict[str, str]) -> dict[str, str | None]:
    """Each mode setting that changed, written into platform.toml `[modes]`;
    what was written. Raises the file's own error, nothing written."""
    from ..engines import model_pins
    now = platform_config.load().modes
    values: dict[str, str | None] = {}
    for key in platform_config.MODES_KEYS:
        if key not in form:
            continue
        got = str(form.get(key, "")).strip()
        if key in ("embed_network", "query_network"):
            if got != getattr(now, key):
                values[key] = got
                if key == "query_network" and now.written("chat_run"):
                    values["chat_run"] = None          # its first name leaves the file with it
            continue
        if key == "embed_embedding":
            if got != now.embed_embedding:
                # "each collection's own" is the key's absence: nothing in force
                values[key] = None if got == platform_config.EMBEDDINGS[0] else got
            continue
        if got != now.written(key):
            values[key] = got or None
    if values:
        platform_config.set_keys(platform_config.platform_path(), "modes", values)
    if values:
        unset = {"embed_embedding": "each collection's own (unset)"}
        model_pins.node_event("info", "modes set from the System page: " + "; ".join(
            f"{k} → {v or unset.get(k, '[budget] (unset)')}" for k, v in values.items()))
    return values


def system_shown() -> dict:
    """What the System page shows of the node beside `node show` (07 §7.4,
    `GET /api/node/show`): the settings in force, the models and modes and
    what they may be set to, each server's answer, what was refused and why."""
    collections = collections_mod.load_all()
    from .api import _models_at
    # asked beside the pings: two servers that do not answer cost one timeout, not two
    with ThreadPoolExecutor(1) as beside:
        asked = beside.submit(_models_at, config.CHAT_URL, timeout=1.5) if config.CHAT_URL else None
        health = _health_pings()
        try:
            names = asked.result(timeout=5) if asked else []
        except TimeoutError:                     # past the request's own 1.5 s: the page is not held up by it
            names = []
    return {
        "models": _node_models(),
        "server_models": names,
        "tts_steps_range": platform_config.TTS_STEPS,
        "modes": _node_modes(),
        "settings": _effective_config(),
        "health": health,
        "refusals": collections_mod.faults(),
        "boot_report": [{**r, "label": display_names.label(r["collection"])}
                        for r in spaces.report_boot_status(collections)],
        "model_pins": _model_pins(),
        "run_modes": _run_modes(),
    }


@admin_router.get("/system", response_class=HTMLResponse)
def system_page(request: Request):
    collections = collections_mod.load_all()
    from .api import _models_at
    return TEMPLATES.TemplateResponse(request, "system.html", {
        "node_models": _node_models(),
        "node_modes": _node_modes(),
        "mode_error": request.query_params.get("mode_error"),
        "mode_saved": request.query_params.get("mode_saved"),
        "mode_switched": request.query_params.get("mode_switched"),
        "tts_steps_range": platform_config.TTS_STEPS,     # the Models panel's number field for [speech] tts_steps
        # the model server's names, as the inputs' suggestions; [] when it does not answer
        "server_models": _models_at(config.CHAT_URL, timeout=1.5) if config.CHAT_URL else [],
        "models_error": request.query_params.get("models_error"),
        "models_saved": request.query_params.get("models_saved"),
        "active": "system",
        # what load_all refused, and why — Refusal's own docstring promised
        # this page and nothing showed it; a collection naming no encoder is
        # one (operator, 2026-09-18: "a non compliant collection")
        # FAULTS only (operator, 2026-12-09: "the offline collections shall
        # not be listed"): a collection kept on purpose — offline, coming
        # back, locked — is the operator's act, shown on the Archive tab and
        # its Library card, never among the refused (as the Library does)
        "refusals": collections_mod.faults(),
        "effective": _effective_config(),
        "boot_report": spaces.report_boot_status(collections),
        "health": _health_pings(),
        "worker_state": node_state.worker_state(),
        "users": _users_listing(),
        "model_pins": _model_pins(),
    })


def _model_pins() -> dict:
    from app.engines import model_pins
    try:
        return model_pins.status()
    except Exception:   # noqa: BLE001 — the page shows the rest
        return {"pins": [], "stuck": [], "failures": {"count": 0, "recent": []},
                "shown": model_pins.shown({})}


@admin_router.post("/system/pins/clear-failures")
def system_pins_clear_failures():
    """The Model pins card's failures set aside (app/engines/model_pins.py
    `clear_failures`; kept in the record), and back to the page."""
    from app.engines import model_pins
    n = model_pins.clear_failures()
    model_pins.node_event("info", f"model pins: {n} failure(s) cleared from the System page "
                                  f"(kept in state/model-pins.json)")
    return RedirectResponse("/admin/system#sys-pins", status_code=303)


def _users_listing() -> list[dict] | None:
    from app.ask import users
    try:
        return users.listing()
    except Exception:   # noqa: BLE001 — the page shows the rest
        return None


@admin_router.get("/system/log", response_class=HTMLResponse)
def system_log_fragment(request: Request):
    return TEMPLATES.TemplateResponse(request, "_fragments/log_rows.html",
                                       {"events": _recent_events_all()})


def _reading_models() -> dict[str, str]:
    """`[translate] reading`, for the GPU panel; {} when the file cannot be read."""
    from ..store import platform_config
    try:
        return dict(platform_config.load().translate.reading)
    except Exception:   # noqa: BLE001 — the panel shows what it can
        return {}


def _speech_models() -> dict[str, str]:
    """`[speech]`'s models by use, for the GPU panel (app/ask/voice.py)."""
    from ..ask import voice
    s = voice.settings_or_none()
    return {use: m for use, m in (("speech to text", s.stt_model), ("voice activity", s.vad_model),
                                  ("speech", s.tts_model)) if m}


@admin_router.get("/system/gpu", response_class=HTMLResponse)
def system_gpu_fragment(request: Request):
    return TEMPLATES.TemplateResponse(request, "_fragments/gpu.html", gpu_context())


def gpu_context() -> dict:
    """The GPU panel's context, for the page and `GET /api/node/cards`."""
    # asked of the probe over HTTP, bounded (app/engines/gpu.py): this process never
    # reads /proc — only the gpu-probe container may see the host's processes
    # — and each LocalAI Louise points at, for the breakdown by model: Louise's
    # or the operator's (app/engines/gpu_models.py)
    from ..engines import gpu_models
    models = gpu_models.panel(collections_mod.load_all(),
                              extra_urls=(config.CHAT_URL, config.TRANSLATE_URL, config.RERANK_URL),
                              chat_model=config.CHAT_MODEL, translate_model=config.TRANSLATE_MODEL,
                              reading=_reading_models(), speech=_speech_models())
    probed = gpu.panel(config.GPU_PROBE_URL)
    # each model on its card, and the CPU's own (operator, 2026-11-11)
    cards = gpu_models.by_card(models, probed.get("devices") or ())
    # the second bar: the card's paging in system RAM (operator, 2026-12-01),
    # against the host's RAM read once a refresh, with the keeper's floor
    host = gpu.host_memory()
    try:
        from ..engines import model_evict
        floor = model_evict.rule()[1]
    except Exception:   # noqa: BLE001 — the bar without its floor
        floor = None
    # what the cards give: the whole node's tokens a second, and by how many
    # collections were embedding at once (operator, 2026-12-20; app/rage/bench.py)
    from ..rage import bench as rage_bench
    return (probed | {"throughput": rage_bench.shown(),
                                          # beside each card's power and clock: its busy
                                          # over the last 60 s (app/engines/gpu.py)
                                          "busy_now": (gpu.recent_busy_of(config.GPU_PROBE_URL, time.time())
                                                       if probed.get("state") == "ok" else {}),
                                          "busy_now_s": int(gpu.RECENT_BUSY_S),
                                          "governor": gpu.governor_shown(probed.get("devices")),
                                          "cards": cards,
                                          "paging": lambda d: gpu.paging(d, host, floor),
                                          "models": models, "model_bar": gpu_models.bar,
                                          "process_name": lambda p: gpu_models.process_name(
                                              p, models.get("rows"))})
