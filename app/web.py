"""Server-rendered Ask/Library/Network/System pages (architecture-v2.md
§15) over the same manifest tables and code paths the JSON API and CLI
already use — FastAPI + Jinja + htmx + SSE, no SPA, no build step, no
client state store.

`ask_router` is LAN-open, read-only (§15: "Ask is LAN-open read-only").
`admin_router` (prefix /admin) is gated by app.auth.require_admin on every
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
from collections import OrderedDict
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

from . import (auth, cancel, collections as collections_mod, config, db, discovery, gpu, llm,
                node_state, platform_config, query_service, reader, relay, retrieval, spaces)
from . import translate as mt
from . import condense
from . import followups
from . import collection_file
from . import file_copy
from . import display_names
from . import node_mode
from .ask_pdf import AskPdf
from . import site_title as site_title_mod
from . import fetch_identity
# the collection file's one writer, moved to app/collection_file.py (2026-10-25);
# the names stay importable from here
from .collection_file import _codex_id, _write_collection_toml  # noqa: F401
from .transfer import manager as transfer_manager
from .transfer import schedule as transfer_schedule
from .acquire import claim
from .acquire import engine as acquire_engine
from .acquire import spec as acquire_spec
from .acquire.spec import DiskPreflightError, LicenseAckRequiredError
from .acquire.specs import ACQUIRE_REGISTRY
from .verify import backend_gate
from . import stats as stats_mod
from .rage import fetch_progress
from . import live_counts
from . import status as status_mod

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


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
    d = Path(__file__).parent / "static"
    try:
        newest = max((p.stat().st_mtime_ns for p in d.rglob("*") if p.is_file()),
                     default=0)
    except OSError:
        return "0"
    return format(newest & 0xFFFFFFFF, "x")


TEMPLATES.env.globals["asset_v"] = _asset_version()
# THE NODE'S TITLE (operator, 2026-11-11: "The label on top left is 'Project
# Louise', customizable is the settings"): platform.toml [node] title, read at
# each page (app/site_title.py)
TEMPLATES.env.globals["site_title"] = site_title_mod.title
# A COLLECTION'S DISPLAY NAME (operator, 2026-11-13: "the name tag shall be
# independent from the folders naming"): the file's title, else the Codex's
# short title, unique on the node (app/display_names.py) — every page shows
# it where it showed the local name, which stays the folders' and the CLI's
TEMPLATES.env.globals["label"] = display_names.label
#: the same, as a filter, for a list of keys (`names|map('label_of')`)
TEMPLATES.env.filters["label_of"] = display_names.label
# The node's four modes, their words and what each runs — the ONE table the
# worker reads (app/node_state.py: MODE_RUNS), as template GLOBALS: a page
# cannot be rendered without them, so a button cannot promise what the node
# does not do, whoever builds the context.
TEMPLATES.env.globals.update(mode_labels=node_state.MODE_LABELS,
                             mode_says=node_state.MODE_SAYS,
                             mode_runs=node_state.mode_runs)
# ...and the node's mode of use, embed, query or custom (app/node_mode.py), read at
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


#: THE BEST ETA's speed (operator, 2026-11-11: "best calculated on the work
#: to do divided by the theoretical top speed with 100% GPU available"):
#: documents a card-second, from the card record's last WINDOW
#: (app/rage/card_record.py `gpu_time`), re-read at most every TTL
_GPU_SPEED_WINDOW_S = 3 * 3600
_GPU_SPEED_TTL_S = 300
#: fewer card-seconds than this spent on a collection is no measurement
_GPU_SPEED_MIN_S = 60.0
_gpu_speed_memo: dict = {"at": 0.0, "speeds": {}}
_gpu_speed_lock = threading.Lock()


#: THE CURRENT BENCHMARK beside the current ETA (operator, 2026-11-11: "the
#: current benchmark in token/s or chunk/s disappeared"): chunks embedded a
#: second, per collection, over the card record's last RATE window
_CHUNK_RATE_WINDOW_S = 600
#: the last measured card speed per collection, kept for a collection that
#: embeds nothing now (off, on-demand): its BEST still shows (operator, the
#: same day: "When embedding is disabled or on-demand the best ETA shall
#: still be shown"). Beside the node's state, written by this process alone
_BEST_SPEEDS_FILE = "web-best-speeds.json"


def _best_speeds_path() -> Path:
    return config.louise_root() / "state" / _BEST_SPEEDS_FILE


def _kept_speeds() -> dict[str, list]:
    try:
        got = json.loads(_best_speeds_path().read_text(encoding="utf-8"))
        return {k: v for k, v in got.items() if isinstance(v, list) and len(v) == 2}
    except (OSError, ValueError, AttributeError):
        return {}


def _keep_speeds(speeds: dict[str, float], now: float) -> None:
    if not speeds:
        return
    kept = _kept_speeds()
    kept.update({k: [float(v), float(now)] for k, v in speeds.items()})
    p = _best_speeds_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(kept, sort_keys=True), encoding="utf-8")
        os.replace(tmp, p)
    except OSError:
        pass                     # a page never fails for a figure it could not keep


def _gpu_speeds() -> dict[str, float]:
    """Documents embedded a card-second, per collection, over the last
    window — {} where the card record holds nothing (no GPU probe). A speed
    measured now is kept (`_keep_speeds`); one not measured now is the last
    kept, so an idle collection's best still shows."""
    now = time.time()
    with _gpu_speed_lock:
        if now - _gpu_speed_memo["at"] < _GPU_SPEED_TTL_S:
            return _gpu_speed_memo["speeds"]
    from .rage import card_record
    speeds: dict[str, float] = {}
    chunks: dict[str, float] = {}
    try:
        got = card_record.gpu_time(card_record.read(now - _GPU_SPEED_WINDOW_S, now))
        speeds = {name: docs / sec for name, (docs, sec) in got.items()
                  if docs > 0 and sec >= _GPU_SPEED_MIN_S}
        chunks = _chunks_a_second(card_record.read(now - _CHUNK_RATE_WINDOW_S, now), now)
    except Exception:   # noqa: BLE001 — telemetry never fails a page
        speeds = {}
    _keep_speeds(speeds, now)
    merged = {k: float(v[0]) for k, v in _kept_speeds().items()}
    merged.update(speeds)
    with _gpu_speed_lock:
        _gpu_speed_memo.update(at=now, speeds=merged, chunks=chunks)
    return merged


def _chunks_a_second(rows, now: float) -> dict[str, float]:
    """Chunks embedded a second, per collection, over the rows given (the
    card record's `done`: [documents, chunks] each second)."""
    total: dict[str, int] = {}
    first = None
    for row in rows:
        first = row.get("t", now) if first is None else first
        for name, dc in (row.get("done") or {}).items():
            try:
                total[name] = total.get(name, 0) + int(dc[1])
            except (TypeError, ValueError, IndexError):
                continue
    span = max(1.0, now - float(first)) if first is not None else 0.0
    return {k: v / span for k, v in total.items() if v > 0 and span}


def _chunk_rate(name: str) -> str | None:
    """The current benchmark of a collection: '34.2 chunks/s', or None."""
    _gpu_speeds()
    with _gpu_speed_lock:
        r = (_gpu_speed_memo.get("chunks") or {}).get(name)
    if not r:
        return None
    return f"{r:.1f} chunks/s" if r < 100 else f"{r:,.0f} chunks/s".replace(",", ".")


def _best_eta(name: str, remaining: int, rate_per_h) -> str | None:
    """The work left at the whole card: `remaining` documents over the
    collection's documents a card-second, never later than at the current
    rate (a measurement over another window cannot make the whole card
    slower than a share of it). None without a measurement."""
    speed = _gpu_speeds().get(name)
    if not speed or remaining <= 0:
        return None
    best = remaining / speed
    if rate_per_h:
        best = min(best, remaining * 3600.0 / float(rate_per_h))
    return _human_eta(best)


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


#: What the ETA slot shows when work REMAINS and there is no rate to stand
#: behind, and the compact ETA itself: THE STATUS MODULE'S (app/status.py,
#: 2026-11-07 — one definition of a collection's status for every surface).
ETA_UNKNOWN = status_mod.ETA_UNKNOWN
_human_eta = status_mod.human_eta


# the same coarse duration in the Library's confirmations ("reprocess
# lexical index…" quotes how long redoing the index takes at the rate measured)
TEMPLATES.env.filters["eta"] = _human_eta

ask_router = APIRouter()
admin_router = APIRouter(prefix="/admin", dependencies=[Depends(auth.require_admin)])


# UI display names for plugins whose internal id is not the name operators
# know: "embedded" IS the wikivec pre-embedded corpus on every known
# deployment. The internal id stays stable (TOMLs, registries, tests);
# every human-facing surface shows the label.
PLUGIN_LABELS = {"embedded": "wikivec"}


def _plugin_label(plugin: str) -> str:
    return PLUGIN_LABELS.get(plugin, plugin)


def _sample_write(con, key: str, payload: str) -> None:
    """Telemetry-sample writes from PAGE-RENDER code (stage_rate,
    embed_avail_rate, last_embed_rate): never worth waiting for. The
    manifest's writers are the worker's — db.connect sets a 60 s busy
    timeout sized for THEM — and a page that sits in that timeout, or
    500s when it expires, turns a read-only view into a hostage of the
    pipeline (observed live: Library and Stats "look busy" during a
    gutenberg fetch pass beside pubmed fts). Try briefly, skip on
    contention: the next page load samples again, and a skipped sample
    only delays a rate display, never corrupts one."""
    try:
        con.execute("PRAGMA busy_timeout=200")
        db.set_control(con, key, payload)
    except sqlite3.OperationalError:
        pass
    finally:
        try:
            con.execute("PRAGMA busy_timeout=60000")
        except sqlite3.OperationalError:
            pass


def _not_served(name: str) -> HTTPException:
    """No served collection is `name`: a 404 — or a 409 saying it is LOCKED
    and what a locked collection allows (07 §7.8 `locked`, RULE 2)."""
    if collections_mod.locked_by_name(name) is not None:
        from . import collection_lock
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
    # (app/language_plan.py `quick`)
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
    # which annotations collections this search consults (05 §5.3, amended
    # 2026-10-19): None = every one held, [] = none, names = those. Not a
    # search leg (invariant 4): it decides whether their work claims group
    # editions into one hit and whether their claims are shown beside hits
    annotations: list[str] | None = None
    # THE CONVERSATION BEFORE THIS QUESTION (docs/notes/hands-free-voice.md
    # §6, Decision 4A; operator, 2026-12-09): its earlier user and assistant
    # turns, oldest first, as the answer's `messages` carry them. With an
    # earlier question in it, the question is rewritten to stand alone before
    # it is searched (app/condense.py), and the result says what was searched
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
    from . import voice_wake
    return voice_wake.DEFAULT_NAME


def _answer_default() -> str:
    """`[ask] answer_lang`: the summary's language for a question written in
    no language, where the reader chose none (app/language_plan.py)."""
    from . import language_plan
    return language_plan.answer_default()


def _speaker_offered(request: Request) -> bool:
    """Whether Settings offers the reader a voiceprint: a speaker model named,
    a microphone offered, and the reader's own account (consent is theirs)."""
    from . import auth, speaker, voice
    v = getattr(request.state, "viewer", None)
    try:
        mic = bool(voice.offered(admin=auth.admin(v))["input"]["available"])
    except Exception:   # noqa: BLE001 — no microphone, no entry
        mic = False
    return mic and bool(auth.account(v)) and speaker.settings() is not None


@ask_router.get("/ask", response_class=HTMLResponse)
def ask_page(request: Request):
    from . import auth, voice
    return TEMPLATES.TemplateResponse(request, "ask.html", {
        "active": "ask", "collections": collections_mod.load_public(), "result": None,
        "annotations": _ask_annotations(),
        # the microphone and the speaker, where the node sets their models
        # (app/voice.py `offered`): a voice not offered has no button — for a
        # reader who is not an admin, one with no synthetic voice set
        "voice": voice.offered(admin=auth.admin(getattr(request.state, "viewer", None))),
        # the name hands-free is called by (`[speech] wake_name`; app/voice_wake.py)
        "wake_name": voice.settings_or_none().wake_name or _wake_default(),
        # SPEAKER RECOGNITION's entry in Settings: only where `[models] speaker`
        # names a model and the page has a microphone (app/speaker.py)
        "speaker_offered": _speaker_offered(request),
        "result_languages": RESULT_LANGUAGES,
        # the summary's language for a question written in no language, where
        # the reader chose none (`[ask] answer_lang`, operator 2026-12-16)
        "answer_default": _answer_default(),
        "default_results": retrieval.DEFAULT_RESULTS,
        "default_rerank_depth": retrieval.RERANK_TOP_N,
        "max_results": retrieval.MAX_RESULTS,
        "max_rerank_depth": retrieval.MAX_RERANK_DEPTH})


@ask_router.get("/ask/voice")
def ask_voice(request: Request):
    """What the Ask page offers of voice — `input` (the microphone), `output`
    (the answer read aloud) — each `available` or not, and `why` not in the
    operator's words with the command that supplies it (app/voice.py). The
    page only hides a button; the models are the node's, never asked. A
    reader who is not an admin is read to in a synthetic voice only."""
    from . import auth, voice
    return voice.offered(admin=auth.admin(getattr(request.state, "viewer", None)))


@ask_router.get("/ask/voices")
def ask_voices(request: Request):
    """The voices the reader may choose for the answer read aloud — the
    model server's voice profiles, by name — the one used when the reader
    chose none, and the voice the reader's account keeps (app/voice.py
    `voices`; operator, 2026-11-11)."""
    from . import auth, voice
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
async def ask_voice_report(request: Request):
    """What one recording of the Ask page's microphone gave (operator,
    2026-11-11: "when the phone is connected to the car the mic of louise
    does not work"): the device the browser opened, its rate and state, how
    much sound came and how it ended — one line in the node's log under
    `models`, warn unless a question was heard. The known keys only, never
    the audio; 204."""
    from . import auth, model_pins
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
    them (app/api.py `audio_speech`)."""
    from . import auth, users
    v = getattr(request.state, "viewer", None)
    return auth.admin(v), users.voice_of(auth.account(v))


class FillersAskBody(BaseModel):
    lang: str = Field("", max_length=16)
    voice: str | None = Field(None, max_length=512)
    text: str = Field("", max_length=2000)


@ask_router.post("/ask/voice/fillers")
def ask_voice_fillers_for(request: Request, body: FillersAskBody):
    """`GET /ask/voice/fillers` for a SPOKEN question, its text in the body —
    never in the URL, which the access log writes (architecture's read of
    535b2f68, 5)."""
    return _fillers_ready(request, body.lang, body.voice, body.text)


@ask_router.get("/ask/voice/fillers")
def ask_voice_fillers(request: Request, lang: str = "", voice: str | None = None):
    """THE PHRASES THAT COVER THE WAIT (docs/notes/hands-free-voice.md §7,
    Decision 5A): `{"lang", "voice", "ready": [{"id", "kind": "short" |
    "long", "url"}]}` — the clips ready in the voice this reader's answer
    would be read in (`voice`, the page's choice, counts for an admin only)
    for `lang`, one of the five main languages; another gets none. A pool
    short of a kind is made in the background, and this answers at once
    with what is ready, possibly nothing (app/fillers.py). `text`: the
    spoken question, when there is one — its own language wins over the
    page's (operator, 2026-11-27: a question asked in Italian on a browser
    set to English was covered in English; `speech.language`, no model)."""
    return _fillers_ready(request, lang, voice, "")


def _fillers_ready(request: Request, lang: str, voice: str | None, text: str):
    from . import fillers, speech
    admin, mine = _filler_reader(request)
    said = speech.language(text[:500]) if text else None
    return fillers.ready(said or lang, asked=voice, account_voice=mine, admin=admin)


@ask_router.get("/ask/voice/fillers/{clip_id}")
def ask_voice_filler(request: Request, clip_id: str):
    """One phrase's audio, as speech answers it; 404 for a clip gone, one
    this reader may not hear, or one another engine made."""
    from . import fillers
    got = fillers.clip(clip_id, admin=_filler_reader(request)[0])
    if got is None:
        raise HTTPException(404, "no such phrase: /ask/voice/fillers lists the ready ones")
    return Response(content=got[0], media_type=got[1], headers={"Cache-Control": "no-store"})


class FillersUsedBody(BaseModel):
    ids: list[str] = Field(default_factory=list, max_length=16)


@ask_router.post("/ask/voice/fillers/used")
def ask_voice_fillers_used(request: Request, body: FillersUsedBody):
    """The phrases the page played: each is deleted and its kind remade in
    the background, of another text, never during a question (app/fillers.py)."""
    from . import fillers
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
async def ask_voice_timeline(request: Request):
    """The times of one reading aloud, as its page measured them (operator, on
    a phone, 2026-11-25: "the voice starts very late after the answer
    begins"): one line in the node's log under `models` saying where the
    wait for the first sound went, and the numbers behind it. Times only —
    never a word of the answer; 204."""
    from . import auth, model_pins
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
    from . import auth, users, voice as node_voice, voice_wake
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
def ask_voice_name_now(request: Request, asked: str = ""):
    """The name this reader calls hands-free by, and its written forms (the
    page mutes hands-free while a sentence that holds one is read aloud):
    `{"wake_name", "forms", "mine"}` — `mine`, whether the account keeps one.
    `asked`: the name this browser keeps, for a reader without an account."""
    from . import auth, users, voice_wake
    name = _wake_name_for(request, asked)
    return {"wake_name": name, "forms": list(voice_wake.forms_of(name)),
            "mine": bool(users.wake_name_of(auth.account(getattr(request.state, "viewer", None))))}


@ask_router.post("/ask/voice/name")
def ask_voice_name(request: Request, body: AskWakeNameBody):
    """The name a reader calls hands-free by, kept with the account; an empty
    one goes back to the node's. 409 without an account — the browser keeps it."""
    from . import auth, users, voice_wake
    name = auth.account(getattr(request.state, "viewer", None))
    if not name:
        raise HTTPException(409, "no account: this browser keeps the choice")
    try:
        users.set_wake_name(name, voice_wake.valid_name(body.name) if body.name else None)
    except (users.UserError, voice_wake.NameError_) as e:
        raise HTTPException(400, str(e)) from None
    return {"wake_name": _wake_name_for(request)}


@ask_router.post("/ask/voice/phrases")
def ask_voice_phrases(request: Request, body: AskPhrasesBody):
    """THE PHRASES THAT COVER THE WAIT, a reader's choice (operator,
    2026-11-26/27, docs/notes/hands-free-voice.md §7: "it goes also in the
    regular user's settings"): kept with the account, for EVERY reader with
    one, admin or not; 409 without an account — the browser keeps it."""
    from . import auth, users
    name = auth.account(getattr(request.state, "viewer", None))
    if not name:
        raise HTTPException(409, "no account: this browser keeps the choice")
    try:
        return {"phrases": users.set_phrases(name, body.on).phrases}
    except users.UserError as e:
        raise HTTPException(400, str(e)) from None


@ask_router.get("/ask/followups")
def ask_followups(request: Request):
    """THE SUGGESTED FOLLOW-UP QUESTIONS, the reader's choice (docs/notes/
    hands-free-voice.md §10.2, Decision 6): `on` — the account's, None where
    it keeps none (then the browser's; off by default) — `account`, and this
    node's week: `picked` of the `made` suggestions (the query log)."""
    from . import auth, followups, users
    name = auth.account(getattr(request.state, "viewer", None))
    return {"on": users.followups_of(name), "account": name, **followups.week(db.control())}


@ask_router.post("/ask/followups")
def ask_followups_choose(request: Request, body: AskFollowupsBody):
    """The reader's choice of the suggested follow-ups, kept with the account
    (app/users.py `set_followups`); 409 without one — the browser keeps it."""
    from . import auth, users
    name = auth.account(getattr(request.state, "viewer", None))
    if not name:
        raise HTTPException(409, "no account: this browser keeps the choice")
    try:
        return {"followups": users.set_followups(name, body.on).followups}
    except users.UserError as e:
        raise HTTPException(400, str(e)) from None


@ask_router.post("/ask/suggest")
def ask_suggest(request: Request, body: AskSuggestBody):
    """TWO OR THREE FURTHER QUESTIONS for an answer just written (§10.2;
    operator, 2026-12-09, Q2 A: asked when the answer's TEXT ends): one call
    to the mode's chat model inside the question's claim (app/followups.py
    `suggest`) — `{suggestions, by, ms, lang, spoken}`, `spoken` the sentence
    hands-free reads after the answer where its language is one of five.
    None shown is an answer too (`by` says why). The MODEL's questions: the
    page marks them so, nothing holds them but the query log's
    `ask-suggested` row, and the reader's earlier tally is said
    (`followups.opened`)."""
    from . import followups, query_language, query_trace
    from .rage import dispatch
    lang = (body.lang or "").strip() or query_language.guess(body.answer[:4000], query_language.guessable())
    # TRACED for an admin (app/query_trace.py), its own line: the outcome and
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
def ask_voice_choose(request: Request, body: AskVoiceBody):
    """The reader's account keeps the voice it chose (operator, 2026-11-11:
    "Shall a user account can choose it?"): every browser and client of the
    account hears it. 409 without an account — the browser keeps it."""
    from . import auth, users, voice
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
# speechbrain-stt-and-speaker-id.md §3.3 items 3-4; app/speaker.py) ----------

def _voiceprint_owner(request: Request) -> str:
    """The account whose voiceprint this is: the reader's OWN token only —
    consent is theirs. The admin token, the depositor and a guest have no
    account, and an admin enrols nobody but themself."""
    from . import auth
    name = auth.account(getattr(request.state, "viewer", None))
    if not name:
        raise HTTPException(403, "a voiceprint is kept with your own account: sign in with your own token")
    return name


@ask_router.get("/ask/voiceprint")
def ask_voiceprint(request: Request):
    """Whether the reader has a voiceprint and when it was made — never the
    vector — and, where speaker recognition is set up, the consent text the
    page shows before it records and what a recording must be. Off (no
    `[models] speaker`): `available` false and why, in plain words."""
    from . import auth, speaker, speaker_enrol, speaker_texts, voiceprints
    s = speaker.settings()
    name = auth.account(getattr(request.state, "viewer", None))
    out: dict = {"available": s is not None, "account": bool(name),
                 **voiceprints.status(name, s.model if s else None)}
    if s is None:
        return {**out, "why": speaker.OFF}
    return {**out, "consent": speaker.CONSENT_TEXT, "consent_sha256": speaker.consent_sha256(),
            "clips": list(speaker_enrol.CLIPS), "clip_seconds": list(speaker_enrol.CLIP_S),
            "speech_seconds": speaker_enrol.MIN_SPEECH_S,
            # the guided flow's texts, by language (app/speaker_texts.py): the
            # consent shown, its sha256 sent back; one sentence per recording
            "consents": speaker.consents(),
            "sentences": {k: list(v) for k, v in speaker_texts.SENTENCES.items()}}


@ask_router.post("/ask/voiceprint")
async def ask_voiceprint_enrol(request: Request):
    """ENROLMENT, by the reader's own token: multipart, `clip` three to five
    times (the page's 16 kHz WAV, 4–15 s each) and `consent`, the sha256 of
    the consent text shown. The voiceprint replaces any earlier one; the
    recordings are not kept. A refusal says which recording and why."""
    from starlette.concurrency import run_in_threadpool
    from . import speaker, speaker_enrol
    name = _voiceprint_owner(request)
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
    finally:
        await form.close()
    try:
        vp = await run_in_threadpool(speaker_enrol.enrol, name, clips, consent)
    except speaker_enrol.EnrolRefused as e:
        # which recording, so the page says it on that recording's own screen
        return JSONResponse({"detail": str(e), "clip": e.clip, "more": e.more}, status_code=422)
    print(f"{time.strftime('%H:%M:%S')} [voice] voiceprint of {name} enrolled: {vp.clips} recordings, "
          f"{vp.seconds:.0f} s of speech", flush=True)
    return {"enrolled": True, "enrolled_at": vp.enrolled_at}


@ask_router.delete("/ask/voiceprint")
def ask_voiceprint_forget(request: Request):
    """The reader's voiceprint deleted, by their own token — whether speaker
    recognition is set up or not: deletion is always theirs."""
    from . import voiceprints
    name = _voiceprint_owner(request)
    gone = voiceprints.forget(name)
    if gone:
        print(f"{time.strftime('%H:%M:%S')} [voice] voiceprint of {name} deleted by its reader", flush=True)
    return {"enrolled": False, "forgotten": gone}


@ask_router.post("/ask/pdf")
def ask_save_pdf(request: Request, body: AskPdf):
    """The Ask page's "save pdf" (operator, 2026-11-11; app/ask_pdf.py): the
    question, the answer and every reference as the reader saw them, with
    the link to each original source and to this node's reader, as a PDF on
    the paper the reader's settings name (A4, or Letter). A download, laid
    out on this process's threads; 503 while CONCURRENT others are, or
    where the image has no PDF library."""
    from urllib.parse import urlsplit
    from . import ask_pdf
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

def _applies_to(target_id: str, served: list, relatives: list | None = None) -> list[str]:
    """The served collections an annotations target applies to — the one it
    was made for first, then the rest of its family (app/rage/family.py,
    operator 2026-11-28: "applies to all sisters and daughters") — by local
    name; [] where no relative is served."""
    from .ask.annotations import answers_for
    from .rage import family
    root = collections_mod.louise_root() / "collections"
    relatives = family.held_collections() if relatives is None else relatives
    own = [c.name for c in served if getattr(c.codex, "collection_id", None) == target_id]
    rest = [c.name for c in served if c.name not in own
            and target_id in answers_for(root, c.name, getattr(c.codex, "collection_id", None), relatives)]
    return own + rest


def _ask_annotations() -> list[dict]:
    """The annotations collections the Ask page offers as a choice (05 §5.3,
    amended 2026-10-19): each with the local name of the collection it
    annotates, so the chip can say what it is about. Never raises: a
    collection whose target this node does not hold is still listed."""
    from .hold.codex import targets_of
    from .rage import family
    # what the Ask page's reader may see (07 §7.8 `hidden`, 07 §7.4): its
    # chips name neither a hidden annotations collection nor a hidden or
    # deposit collection it applies to
    from . import viewing
    served = collections_mod.load_all() if viewing.sees_all(viewing.current()) \
        else collections_mod.load_public()
    relatives = family.held_collections()
    out = []
    for a in collections_mod.seen(collections_mod.load_annotations()):
        targets = targets_of(a.codex)
        # every collection the claims apply to, its family included (app/rage/family.py)
        names = [n for t in targets for n in _applies_to(t.collection_id, served, relatives)]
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
    """(id, text, src) items through the translation model (app/translate.py):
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
    from .rage import dispatch
    with dispatch.question():            # the results' translation is a step of the question
        out, failed, missed = _translate_batch(lang, _translate_items(body))
    return {"lang": lang, "items": out, "failed": failed, "missed": missed}


@ask_router.post("/ask/translate/stream")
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
        from .rage import dispatch
        with dispatch.question():
            yield from gen()
    return StreamingResponse(held(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


@ask_router.get("/read/{collection}/{book_id}", response_class=HTMLResponse)
def read_document(request: Request, collection: str, book_id: int,
                  hl: str = "", fragment: int = 0):
    """The document behind a hit — whole text from the index stores, the
    highlighted chunk(s) `hl` (comma-separated chunk ids) marked. Open
    like Ask (reader-facing). `fragment=1` returns the inner HTML for the
    in-page reader panel; without it, a standalone page."""
    from . import reader
    c = reader.collection_by_name(collection)
    if c is None:
        raise HTTPException(404, f"no such collection: {collection}")
    # invariant 9: the whole text, to anyone who can reach Ask — the most
    # exposed door of all, and it never asked (audit, 2026-09-13)
    _refuse_withheld(c, "its text is read")
    doc = reader.document(c, book_id)
    if doc is None:
        raise HTTPException(404, f"{collection} does not hold #{book_id}")
    highlights = [h for h in hl.split(",") if h]
    reader.footnotes(doc)               # a book's notes at their markers: a view
    _reader_plates(c, doc)
    _reader_attribution(c, doc)
    return TEMPLATES.TemplateResponse(request, "reader.html", {
        "active": "ask", "collection": c.name, "book_id": book_id,
        "doc": doc, "highlights": highlights, "fragment": bool(fragment),
        "plugin_label": _plugin_label(c.plugin)})


def _reader_attribution(collection, doc: dict) -> None:
    """What the licence makes a condition, on the reader as on the hit
    (docs/notes/collection-fields.md §1.4, D2; app/ask/pictures.py
    `attributions`): the notice this node indexed, else the snapshot's
    record, else the plugin's provider and licence. Nothing for a plugin
    that declares none; never fatal."""
    from .ask import pictures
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
    from . import reader
    from .ask import figures as figures_mod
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
            from .ask import results as ask_results
            from .hold import collection as col
            from .share import seeder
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


@ask_router.get("/read/{collection}/{book_id}/screen")
def read_screen(collection: str, book_id: int, hl: str = "", chars: int = 3000):
    """What the reader panel shows first when this hit is opened, as the
    texts to translate ahead of the click (reader.first_screen) — the Ask
    page's third round of translation, after the answer and the entries'
    visible text (operator, 2026-10-21). Open like `/read`, and refused
    like it where the text is withheld (invariant 9)."""
    from . import reader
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


@ask_router.get("/help", response_class=HTMLResponse)
def help_page(request: Request):
    """Platform + UI documentation. Open like Ask: help must be readable
    BEFORE login (it explains how login works)."""
    return TEMPLATES.TemplateResponse(request, "help.html", {"active": "help"})


@ask_router.post("/ask/query", response_class=HTMLResponse)
async def ask_query(request: Request, body: AskQueryBody):
    """The Ask page's search, stopped if the page's request goes — a reader
    who asks again, or closes the tab, leaves no search running for nobody
    (app/cancel.py)."""
    from . import query_trace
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
# a job that is stuck or dropped says so (app/relay.py). /ask/query and
# /v1/chat/completions stay as they are for every other client.

class RelayBody(BaseModel):
    #: `ahead`: a suggested follow-up searched before anyone asks it (app/followups.py)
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


def _relay_owner(request: Request) -> str:
    from . import question_chain
    return question_chain.owner_of(getattr(request.state, "viewer", None))


def _question_collections(names: list[str] | None) -> list:
    """The collections a search will ask (the search itself refuses a name
    it does not hold, and says so): [] when they cannot be told."""
    try:
        return query_service.resolve_collections(names)
    except Exception:   # noqa: BLE001
        return []


def _say_search_timings(body: AskQueryBody, result: dict, what: str = "search") -> str:
    """ONE LINE PER ASK SEARCH, its steps in ms (München, 2026-11-09: a
    41-46 s search with at most one cold load, and nothing said where the
    rest went): languages (the chat model's reading and the query's
    translation), then catalog, fts, dense and rerank, and the slowest
    collection of each leg. The timings were measured all along
    (app/retrieval.py) and returned, never written."""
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


def _relay_search(job: relay.Job, body: AskQueryBody, admin: bool | None = None) -> None:
    # THE CARD FOR THE QUESTION (docs/notes/ask-card-workflow.md spec 3–4;
    # app/question_card.py): room for the query encoders before, the answer's
    # models after — behind, so the results are not held
    from . import question_card, query_trace
    # an admin's question, traced for timing and quality (app/query_trace.py)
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
    from . import question_card
    cols = _question_collections(body.collections)
    # the question's chain at its search: its stages' models kept by it (app/question_chain.py)
    question_card.chain_search(job.owner, cols, speed=body.speed)
    question_card.before_search(cols, speed=body.speed)
    # every model the question will meet, loaded ahead of its stage in the
    # room measured (operator, 2026-11-24; question_card.load_ahead)
    ahead = question_card.load_ahead(cols, speed=body.speed)
    try:
        result = _ask_result(body)
    finally:
        ahead.stop()
    if trace is not None:
        trace.mark("search_done")
    question_card.after_search(cols, speed=body.speed, ahead=ahead)
    _say_search_timings(body, result)
    html = TEMPLATES.env.get_template("_ask_results.html").render(result=result)
    sid = keep_search(body.query, result)
    if trace is not None:
        trace.search_id = sid
    job.emit("result", html=html, search_id=sid, hits=len(result.get("hits") or []))
    return result


def _relay_ahead(job: relay.Job, body: AskQueryBody) -> None:
    """A SUGGESTED FOLLOW-UP, SEARCHED BEFORE ANYONE ASKS IT (app/followups.py
    `run`: its turn, the card free of any person, `dispatch.ahead()`). Its
    result is kept as a search's (`keep_search`) and said as one; nothing of
    the card is arranged for it (question_card: that is a person's question's)."""
    def work() -> dict:
        with _logged_as("ask-ahead"):
            return _ask_result(body)
    try:
        result = followups.run(job, work)
    except followups.NotStarted as e:
        job.reason = str(e)
        raise cancel.Cancelled() from None
    _say_search_timings(body, result, what="search ahead")
    html = TEMPLATES.env.get_template("_ask_results.html").render(result=result)
    sid = keep_search(body.query, result)
    job.emit("result", html=html, search_id=sid, hits=len(result.get("hits") or []))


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


def _relay_pick(job: relay.Job, body: AskQueryBody, reuse: str, admin: bool | None = None) -> None:
    """A SUGGESTION PICKED (app/followups.py): its pre-run's result at once
    when it has ended; waited for — PROMOTED to the person's levels — while it
    runs; searched fresh when it never started, was cancelled or failed.
    Logged as `ask-pick`, and one line says which it was."""
    pre = relay.get(reuse, job.owner)
    if pre is not None and pre.kind != "ahead":
        pre = None
    why = "no search made ahead"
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
        if got is not None:
            job.emit("result", html=got["html"], search_id=got["search_id"], hits=got.get("hits", 0))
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
    """`_relay_answer`, an admin's traced (app/query_trace.py) and joined to
    its search by `search_id`."""
    from . import api, query_trace
    user = [m for m in chat.messages if m.get("role") == "user"]
    query = api._text_of(user[-1].get("content", "")) if user else ""
    trace = query_trace.start("answer", job.id, job.owner, query, admin=admin, search_id=chat.search_id)
    # the question's chain at its answer; written (or not), the chain's first model is loaded again for
    # the next question (operator, 2026-12-10, item 3; app/question_chain.py `end`)
    from . import question_card, question_chain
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
    from . import api, query_trace
    user = [m for m in chat.messages if m.get("role") == "user"]
    if not user:
        raise ValueError("no user message")
    query = api._text_of(user[-1].get("content", ""))
    t0 = time.time()
    kept = kept_search(chat.search_id, query)
    if kept is not None:
        result = {**kept, "timings": {"total": 0.0, "search": "reused"}}
    else:
        # a follow-up searched standing alone, as /v1 does it (app/condense.py)
        standing = condense.standalone(condense.turns_of(chat.messages), query)
        result = condense.mark(api._run_search(
            api.collections_for_model(chat.model, chat.collections), standing.text, chat.limit, "hybrid", True,
            verify=chat.verify, rerank_depth=chat.rerank_depth, all_languages=chat.all_languages,
            kind=chat.kind,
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
    from .rage import dispatch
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
async def ask_voice_heard(request: Request):
    """HANDS-FREE, ONE UTTERANCE (docs/notes/hands-free-voice.md step 1;
    operator, 2026-11-27: 1A, 2A, 3): multipart `file` (the page's 16 kHz
    WAV), `language` (the page's), `follow` ("1" within the continuation
    window), `said` (the sentences just read, for the echo guard),
    `choices` (the suggested follow-ups showing, 0–3: a number is a pick). The
    node's VAD and STT write it (app/transcribe.py) and app/voice_wake.py
    says what it is: `{addressed, command, text}`.

    PRIVACY: an utterance not addressed is answered with no text, and its
    words are never logged, kept or traced — nor on the error path. The one
    line a clip writes (`[voice] heard …`) carries its length, the VAD's
    outcome, the STT's seconds and the outcome: counts München reads by the
    hour, never words. An addressed utterance keeps the question open
    (/ask/active's claim); an open microphone alone never does.

    THE SPEAKER (docs/notes/speechbrain-stt-and-speaker-id.md §3.3 item 5):
    where `[models] speaker` names a model and a voiceprint of it exists, the
    clip's speech is EMBEDDED beside the STT (app/speaker.py), never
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
    from . import speaker, transcribe, voice as node_voice, voice_wake
    from .rage import dispatch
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
    ident = speaker.identification()
    hook = {"on_speech": ident.hear} if ident is not None else {}
    # an admin's clip, traced (app/query_trace.py): the VAD's and the STT's
    # state and return, the first stage of a spoken question
    from . import query_trace
    seen_as, seen_admin = query_trace.viewer_of(request)
    # a spoken question's first stage (app/question_chain.py): the voice activity model and speech to text
    from . import question_card, question_chain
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
        from . import idle_trim, warmup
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
        if decision.name:
            answer["speaker_settings"] = speaker.effects(getattr(request.state, "viewer", None), decision.name)
    return answer


#: what `/ask/active?starting=` names: a question being typed, or spoken into
#: the microphone just opened
STARTING = ("typing", "mic")


@ask_router.post("/ask/active")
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
    (app/warmup.py `translator_ahead`); for "mic" the speech-to-text and VAD
    models are pinned first for the clip on its way (`transcribe.expect_clip`),
    so that load does not take their place. Anything else is the plain ping."""
    from .rage import dispatch
    with dispatch.question():
        pass
    out: dict[str, object] = {"linger_s": dispatch.QUESTION_LINGER_S}
    if starting in STARTING:
        from . import transcribe, warmup
        if starting == "mic":
            try:
                transcribe.expect_clip()
            except Exception as e:   # noqa: BLE001 — a pin ahead costs room, never the recording
                print(f"{time.strftime('%H:%M:%S')} [web warn:voice] microphone open: voice models not "
                      f"pinned ahead: {type(e).__name__}: {str(e)[:200]}", flush=True)
        out["translator"] = warmup.translator_ahead("microphone opened" if starting == "mic" else "typing")
    return out


@ask_router.post("/ask/relay")
def relay_start(request: Request, body: RelayBody):
    """Start the page's search or answer as a job; `{"id"}` to listen to."""
    owner = _relay_owner(request)
    from . import auth
    admin = auth.admin(getattr(request.state, "viewer", None))
    if body.kind == "ahead":
        if body.search is None:
            raise HTTPException(422, "an ahead job needs `search`")
        q = body.search
        # NO QUESTION'S CLAIM, no listen-grace: nobody has asked it yet
        # (app/followups.py); it waits its turn and the card's quiet
        job = relay.start("ahead", owner, lambda j: _relay_ahead(j, q), label=q.query, grace=False)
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
def relay_status(request: Request, job_id: str):
    return _relay_job(request, job_id).status()


@ask_router.delete("/ask/relay/{job_id}")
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
            job.detach()

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ONE QUESTION, ONE SEARCH (München, 2026-10-22, measured on the node: the
# page's search 21.9 s, then /v1 searched again, 10.5 s of it the same
# retrieval and rerank). The page's result is kept here a few minutes under
# a random id; the answer it asks for next names the id and is written from
# these hits, so its [n] are the page's hits by construction.
_SEARCHES: "OrderedDict[str, tuple[float, str, dict]]" = OrderedDict()
_SEARCHES_MAX = 64
SEARCH_TTL_S = 600.0
_searches_lock = threading.Lock()


def _looker() -> str:
    """Who a kept result was made for, as far as hiding goes (07 §7.8
    `hidden`): one made for an admin may hold what another reader may not see."""
    from . import viewing
    return "all" if viewing.sees_all(viewing.current()) else "reader"


def keep_search(query: str, result: dict) -> str:
    sid = secrets.token_urlsafe(16)
    with _searches_lock:
        _SEARCHES[sid] = (time.time(), query, result, _looker())
        while len(_SEARCHES) > _SEARCHES_MAX:
            _SEARCHES.popitem(last=False)
    return sid


def kept_search(sid: str | None, query: str) -> dict | None:
    """The page's result for this id and this very question, or None (gone,
    expired, another question): then the answer searches, as before."""
    if not sid:
        return None
    with _searches_lock:
        got = _SEARCHES.get(sid)
    if got is None or time.time() - got[0] > SEARCH_TTL_S or got[1] != query:
        return None
    if got[3] == "all" and _looker() != "all" and collections_mod.hidden_names_here():
        # an admin's result may hold what this reader may not see (07 §7.8
        # `hidden`): never their answer while anything is hidden from them
        return None
    return got[2]


def _ask_result(body: AskQueryBody) -> dict:
    # A FOLLOW-UP IS SEARCHED STANDING ALONE (app/condense.py): everything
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
    from . import reading
    with reading.quality(not body.speed):
        return condense.mark(_ask_searched(body), s)


def _ask_searched(body: AskQueryBody) -> dict:
    chosen = {"annotations": body.annotations} if body.annotations is not None else {}
    from . import language_plan
    with language_plan.quick(body.quick):
        result = query_service.run_search(body.collections, body.query, body.limit, body.mode, True,
                                          rerank_depth=body.rerank_depth,
                                          all_languages=body.all_languages, kind=body.kind,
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
    con = db.control()   # the query log is the node's (state/node.sqlite)
    # .get, not [...]: when every collection is withheld `run_search`
    # returns {hits, withheld} with no `timings` at all, and a KeyError
    # here answered the whole query with a 500 — the licence gate's own
    # message replaced by a crash (invariant 9's silence, again).
    db.log_query(con, _ASK_LOGGED_AS.get(), body.query, body.mode, body.limit, result.get("timings") or {},
                 len(result["hits"]), query_service.source_qualified_ids(result["hits"]))
    return result


#: WHAT AN ASK SEARCH IS LOGGED AS in the query log's `endpoint`: "ask" for
#: a person's question; "ask-ahead" for a suggested follow-up searched before
#: anyone asked it, "ask-pick" for one a reader picked (app/followups.py) —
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
    """05 §5.3 `history` on the Ask page, as the API path gives it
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
    result["history"] = history_mod.summary(got, requested=True)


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
    for h in result.get("hits") or []:
        text = str(h.get("text") or "")
        if "[Illustration" not in text and not figures_mod.PROSE.search(text):
            continue
        plugin = str(h.get("chunk_id", "")).split(":", 1)[0]
        link = reader.illustrated_url(plugin, {"native_id": h.get("book_id"), "lang": h.get("lang"),
                                               "title": h.get("title")}) or h.get("origin_url")
        h["plates"] = figures_mod.mentions(text, h.get("figures"), link=link,
                                           record_plates=h.get("record_plates"))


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
# 2026-10-22; app/users.py) ----------------

def viewer_of(request: Request):
    return getattr(request.state, "viewer", None)


@ask_router.get("/login", response_class=HTMLResponse)
def user_login_page(request: Request):
    return TEMPLATES.TemplateResponse(request, "user_login.html", {"active": ""})


def _cookie_age(expires: str | None) -> int:
    """30 days, or until the token expires when that is sooner."""
    from app import users
    age = 60 * 60 * 24 * 30
    if expires:
        left = (users._parse_time(expires) - users._now()).total_seconds()
        age = max(60, min(age, int(left)))
    return age


@ask_router.post("/login")
def user_login(body: LoginBody, response: Response):
    """A user's token, or the admin token, pasted once: kept as an httponly
    cookie, so the pages and their fetches carry it."""
    from app import users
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
def user_logout(response: Response):
    response.delete_cookie(auth.USER_COOKIE)
    response.delete_cookie("admin_token")
    return {"ok": True}


@ask_router.get("/api/me")
def me(request: Request):
    """Who this request is: `role` admin, user or guest; `login_required`
    when it is nobody and the node has users."""
    from app import users
    v = viewer_of(request)
    if v is None:
        return {"name": None, "role": None, "login_required": True}
    expires = None
    if v.role != "guest" and not v.master:
        u = next((u for u in users.load() if u.name == v.name), None)
        expires = u.expires if u else None
    return {"name": v.name, "role": v.role, "master": v.master, "expires": expires, "login_required": False}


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
    from app import users
    v = viewer_of(request)
    token = None
    if v is not None and not v.master and v.role != "guest":
        t = request.cookies.get(auth.USER_COOKIE)
        u = users.resolve(t)
        token = t if u is not None and u.name == v.name else None
    return TEMPLATES.TemplateResponse(request, "connect.html", {
        "active": "connect", "base": _public_base(request), "viewer": v, "token": token,
        "models": model_ids(), "users_exist": users.any_active()})


@ask_router.get("/connect/louise-skill.md")
def connect_skill(request: Request):
    """The skill (app/ask/skill.py), this node's address in it, as a file:
    Claude Code's ~/.claude/skills/louise/SKILL.md, or any agent's prompt."""
    from .ask import skill
    return Response(skill.text(_public_base(request)), media_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="SKILL.md"'})


@ask_router.get("/connect/louise-skill.zip")
def connect_skill_zip(request: Request):
    """The skill as the Claude apps take it: louise/SKILL.md in a zip."""
    from .ask import skill
    return Response(skill.zip_bytes(_public_base(request)), media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="louise-skill.zip"'})


def model_ids() -> list[str]:
    """`/v1/models`: `louise` (every collection) and `louise/<name>` per
    collection a search may use — choosing the model chooses what is
    searched, where a client sends no other field (Open WebUI) — and
    `louise-chat`, the chat model of the node's mode with no search
    (app/plain_chat.py, operator 2026-12-05)."""
    from . import plain_chat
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


class GuestPatch(BaseModel):
    hide_collections: list[str] | None = None
    hide_annotations: list[str] | None = None
    voices: list[str] | None = None


def _users_call(fn, *args, **kw):
    from app import users
    try:
        return fn(*args, **kw)
    except users.UserError as e:
        raise HTTPException(404 if str(e).startswith("no user") else 409, str(e)) from None


@admin_router.get("/api/users")
def users_list():
    from app import users
    return {"users": _users_call(users.listing)}


@admin_router.post("/api/users")
def users_add(body: UserBody):
    from app import users
    u, token = _users_call(users.add, body.name, role=body.role, expires=body.expires)
    return {**u.public(), "token": token}


@admin_router.patch("/api/users/{name}")
def users_patch(name: str, body: UserPatch):
    from app import users
    u = None
    if body.role is not None:
        u = _users_call(users.set_role, name, body.role)
    if body.expires is not None:
        u = _users_call(users.set_expiry, name, body.expires)
    if body.voice is not None:
        u = _users_call(users.set_voice, name, None if body.voice in ("none", "") else body.voice)
    profile = {k: getattr(body, k) for k in ("first_name", "last_name", "hide_collections",
                                             "hide_annotations", "voices") if getattr(body, k) is not None}
    if profile:
        u = _users_call(users.set_profile, name, **profile)
    if u is None:
        raise HTTPException(400, "nothing to change: role, expires, voice, first_name, last_name, "
                                 "hide_collections, hide_annotations, voices")
    return u.public(users.seen())


@admin_router.patch("/api/guest")
def guest_patch(body: GuestPatch):
    """The users tab's first entry: what a reader with no account may see and hear."""
    from app import users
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
    from app import users, voice as voice_mod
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
    collections = [{"id": c.codex.collection_id, "name": c.name, "label": display_names.label(c.name),
                    "hidden_everywhere": bool(getattr(c, "hidden", False))}
                   for c in collections_mod.load_all() if getattr(c, "codex", None) is not None]
    annotations = [{"id": a.codex.collection_id, "name": a.name, "label": display_names.label(a.name),
                    "hidden_everywhere": bool(getattr(a, "hidden", False))}
                   for a in collections_mod.load_annotations()]
    return TEMPLATES.TemplateResponse(request, "users.html", {
        "active": "users", "accounts": accounts, "chosen": chosen, "guest_entry": GUEST_ENTRY,
        "who": who, "unreadable": unreadable,
        "collections": collections, "annotations": annotations, "voices": voice_mod.all_voices(),
        "hide_collections": set(lists.hide_collections), "hide_annotations": set(lists.hide_annotations),
        "enabled_voices": set(lists.voices), "default_voice": users.default_voice()})


@admin_router.post("/api/users/{name}/reissue")
def users_reissue(name: str):
    from app import users
    u, token = _users_call(users.reissue, name)
    return {**u.public(users.seen()), "token": token}


@admin_router.post("/api/users/{name}/revoke")
def users_revoke(name: str):
    from app import users
    return _users_call(users.revoke, name).public(users.seen())


@admin_router.delete("/api/users/{name}")
def users_remove(name: str):
    from app import users
    _users_call(users.remove, name)
    return {"ok": True, "removed": name}


# ---------------- Library ----------------

def _human_bytes(n: int | None) -> str:
    if not n:
        return "?"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1000:
            return f"{n:.0f} {unit}"
        n /= 1000
    return f"{n:.0f} PB"


def _profile_order(plugin: str) -> list[dict]:
    """A plugin's profiles ordered by estimated size — the data-driven
    ordering behind 'profiles are incremental'. Profiles without an estimate
    keep their spec-declared position at the end."""
    spec = ACQUIRE_REGISTRY.get(plugin)
    if spec is None:
        return []
    names = list(spec.profiles)
    names.sort(key=lambda n: (spec.estimated_bytes.get(n) is None,
                               spec.estimated_bytes.get(n, 0)))
    out = []
    for n in names:
        # the gloss goes between name and size: "hg38 — human (GRCh38)
        # (~938 MB)". Sources whose profile names are already words
        # declare none and read exactly as before.
        gloss = spec.profile_labels.get(n)
        label = f"{n} — {gloss}" if gloss else n
        out.append({"name": n, "label": _sized(label, spec.estimated_bytes.get(n))})
    return out


def _sized(label: str, n: int | None, *, files: int | None = None) -> str:
    """A grow option's label with its size where one is known; nothing
    after the name where none applies (operator, 2026-11-01: wikidata's
    families come from one dump and have no size of their own — a "?"
    there reads as a fault)."""
    bits = [f"~{_human_bytes(n)}"] if n else []
    if files is not None:
        bits.append(f"{files} files")
    return f"{label} ({', '.join(bits)})" if bits else label


def _offered_by_torrent_collection(collection: collections_mod.Collection) -> list[dict] | None:
    """The slices a peer-sourced collection's TORRENT COLLECTION offers
    (STATUS 5l), as grow options — or None when the collection fetches
    from the origin or from plain torrents. Reads the resolved index from
    the control table only; never the network on a page render."""
    from .acquire import torrent_collection
    sources = acquire_engine.peer_sources(collection)
    if not sources:
        return None
    spec = ACQUIRE_REGISTRY.get(collection.plugin)
    offered: list[dict] = []
    seen: set[str] = set()
    found = False
    for source in sources:
        index = torrent_collection.cached_index(collection, source)
        if index is None:
            continue
        found = True
        for s in torrent_collection.offered_slices(index):
            if s["name"] in seen:
                continue
            seen.add(s["name"])
            gloss = spec.profile_labels.get(s["name"]) if spec else None
            label = f"{s['name']} — {gloss}" if gloss else s["name"]
            offered.append({"name": s["name"],
                            "label": _sized(label, s["bytes"], files=s["files"])})
    return offered if found else None


def _embed_select_view(collection) -> dict | None:
    """The card's "Embed which" control, where the plugin can group its
    documents (`embed_select.SMART_PLUGINS`); None elsewhere."""
    from . import embed_select
    if getattr(collection, "plugin", None) not in embed_select.SMART_PLUGINS:
        return None
    return {"policy": embed_select.policy(collection),
            "stated": getattr(collection, "embed_select", None)}


#: the word for a source's slices, by the key its delivered slices carry
#: (`spec.slice_profiles`): what the card and the grow dialog call them
_SLICE_NOUNS = {"family": ("family", "families"), "lang": ("language", "languages")}


def _slice_noun(spec) -> tuple[str, str]:
    keys = list(getattr(spec, "slice_profiles", None) or ())
    return _SLICE_NOUNS.get(keys[0].split("=", 1)[0] if keys else "", ("slice", "slices"))


#: report path -> (its mtime, each family's records): `_slice_sizes`
_slice_sizes_cache: dict[str, tuple[int, dict[str, int]]] = {}


def _slice_sizes(collection) -> dict[str, int]:
    """Each slice's documents where a STORED count gives them cheaply —
    wikidata's family report (`families-<map>.report.json`, written with
    the pack's family codes: each family's records in the dump) — else {}.
    One small file read, cached on its path and mtime; never the manifest
    in a request."""
    if getattr(collection, "plugin", None) != "wikidata":
        return {}
    try:
        from .pack import slicing
        from .plugins.wikidata import pack as wd_pack
        ctx = slicing.router_context(collection)
        if ctx is None:
            return {}
        path = wd_pack.report_path(wd_pack.pack_dir(ctx.dump), ctx.fmap.sha256)
        mtime = path.stat().st_mtime_ns
        hit = _slice_sizes_cache.get(str(path))
        if hit is not None and hit[0] == mtime:
            return hit[1]
        report = json.loads(path.read_text(encoding="utf-8"))
        sizes = {f"family={f['family']}": int(f.get("records") or 0)
                 for f in report.get("families", ()) if f.get("family")}
        _slice_sizes_cache[str(path)] = (mtime, sizes)
        return sizes
    except Exception:   # noqa: BLE001 — a count the card can do without
        return {}


def _slice_short(spec, s: str) -> str:
    """A slice as the grow dialog names it: its profile (`person`, `it`);
    one the source does not deliver, by its value (`lang=fr` → `fr`)."""
    return (spec.slice_profiles.get(s) if spec is not None else None) or s.split("=", 1)[-1]


def _slice_label(spec, s: str) -> str:
    """…with the profile's gloss where the source gives one: "person — people"."""
    short = _slice_short(spec, s)
    gloss = spec.profile_labels.get(short) if spec is not None else None
    return f"{short} — {gloss}" if gloss else short


def _embed_slices_view(collection, declined: int | None = None) -> dict | None:
    """WHICH HELD SLICES ARE EMBEDDED, on the card and in the grow dialog
    (07 §7.8 `embed_slices`; operator, 2026-11-07: "we agreed to embed only
    certain families, but the grow profile shows that all the families are
    checked"). Read from the worker's own resolution (`slice_scope.
    embed_view`: absent = every slice held) — invariant 10 — for a
    collection whose origin delivers slices apart and whose node holds more
    than one; None elsewhere. `declined`: the stored count of documents not
    embedded here, which is what goes back to the encoder when every slice
    is embedded again (no "smart" choice declining others)."""
    from . import slice_scope
    view = slice_scope.embed_view(collection)
    held = view["held"]
    if not held or len(held) < 2:
        return None
    spec = ACQUIRE_REGISTRY.get(collection.plugin)
    one, many = _slice_noun(spec)
    sizes = _slice_sizes(collection)
    embedded = view["embedded"]
    rows = [{"name": s, "short": _slice_short(spec, s), "label": _slice_label(spec, s),
             "embedded": s in embedded, "part": s in view["part"], "documents": sizes.get(s)}
            for s in held]
    if view["stated"] is None:
        line = f"Embedded: {len(held)} of {len(held)} {many} — every {one} held"
    else:
        line = f"Embedded: {len(embedded)} of {len(held)} {many}"
        if embedded:
            line += ": " + ", ".join(_slice_short(spec, s) for s in embedded)
    if view["part"]:
        line += "; and part of " + ", ".join(_slice_short(spec, s) for s in view["part"])
    if view["smart"]:
        line += " — within them, the smart choice of “Embed which”"
    if view["not_held"]:
        line += (" · also chosen but not held here, so not embedded until grown: "
                 + ", ".join(_slice_short(spec, s) for s in view["not_held"]))
    return {"noun": one, "nouns": many, "all": view["stated"] is None, "rows": rows,
            "embedded": list(embedded), "smart": view["smart"], "line": line,
            "declined": declined,
            # every slice from ONE archive (slice_scope.ONE_ORIGIN: wikidata's
            # one dump holds every family): the grow dialog offers no false
            # choice of what to hold, only this one (operator, 2026-11-07)
            "one_archive": collection.plugin in slice_scope.ONE_ORIGIN,
            "total": len(spec.slice_profiles) if spec is not None else len(held)}


#: step-sisters whose slices are being counted now (`_read_grow_view`)
def _read_grow_view(collection) -> dict | None:
    """A STEP-SISTER'S GROW (the operator, 2026-11-30, met-described): what
    she reads of her source — the objects on view, one photo each or all,
    and those not on view by department, the same two ways
    (`read_run.grow_options`), with what she holds checked. The counts come
    from her source's newest snapshot, counted in the background the first
    time and again when a newer snapshot is out; meanwhile the dialog says
    so. None for any other collection."""
    from .ask import results as ask_results
    from .hold import codex as cx, read_run, seed
    codex = getattr(collection, "codex", None)
    if codex is None or not cx.is_step(codex):
        return None
    root = ask_results._root()
    counted = read_run.counted_slices(root, collection.name)
    try:
        from .hold import collection as col
        source = col.step_source(root, codex)
        # only a source whose plugin names her slices (the Met's `read_slices`)
        # offers a choice: any other step-sister reads every figure
        src_plugin = collections_mod.PLUGIN_REGISTRY.get(getattr(col.read(root, source), "plugin", None))
        if not callable(getattr(src_plugin, "read_slices", None)):
            return None
        ids = seed.snapshot_ids(root, source)
        newest = ids[-1] if ids else None
    except Exception:  # noqa: BLE001 — her source not held here: nothing to count
        source, newest = None, None
    from .rage import read_progress
    counting = read_progress.count_when_stale(root, collection.name, counted, newest)
    held = getattr(collection, "slices", None)
    return {"options": read_run.grow_options(counted),
            "held": "all" if held is None or held == "all" else list(held),
            "source": source,
            "note": (None if newest is not None and not counting else
                     f"{source or 'her source'} holds no snapshot yet: the departments of the objects "
                     f"not on view appear once it does." if newest is None else
                     f"counting {source}'s objects by department; reopen this in a minute "
                     f"for the departments and the numbers.")}


def _grow_view(collection) -> dict:
    """What the grow dialog says beyond its options (operator, 2026-11-07:
    "add a short comment or tag about the meaning of checking/unchecking
    (download+embed, or embed)", "like at the top of the checkboxes"): the
    header of the group that holds slices — a check downloads and embeds,
    as "Embed which" chooses where it applies — and whether every slice
    comes from one archive, where nothing is chosen to hold."""
    from . import slice_scope
    spec = ACQUIRE_REGISTRY.get(collection.plugin)
    one, many = _slice_noun(spec)
    return {"tag": "download + embed" + (" (per Embed which)" if _embed_select_view(collection) else ""),
            "one_archive": collection.plugin in slice_scope.ONE_ORIGIN,
            "noun": one, "nouns": many,
            "total": len(spec.slice_profiles) if spec is not None else 0,
            "held": len(slice_scope.held_slices(collection) or ())}


def _profile_label(collection: collections_mod.Collection, *,
                   pass_profile: str | None = None, active: bool = False) -> str:
    """The card's profile: the file's, else the profiles of the slices it
    holds, by name (operator, 2026-11-02: wikipedia read "(hand-populated)"
    while holding eleven languages); else the profile a fetch pass recorded
    with its listing (`pass_profile`: the Louvre's `--profile full` pass,
    2026-12-12, read "(hand-populated)" while it fetched 1,836 of 501,032 —
    the file names the profile only once the pass completes), said as
    running or as not finished; "(hand-populated)" only where none names one."""
    named = collection.profile or ",".join(_profile_held(collection))
    if named:
        return named
    step = _step_profile(collection)
    if step:
        return step
    if pass_profile:
        return f"{pass_profile} ({'fetching' if active else 'fetch not finished'})"
    return "(hand-populated)"


def _step_profile(collection) -> str | None:
    """A STEP-SISTER'S profile is what she reads of her source (her file's
    `slices`, `read_run.held_slices`), never "(hand-populated)": her
    corpus is written by her read stage (the operator, 2026-12-14: "Why
    profile is still hand populated?"). None for any other collection."""
    from .hold import codex as cx
    codex = getattr(collection, "codex", None)
    try:
        if codex is None or not cx.is_step(codex):
            return None
    except Exception:  # noqa: BLE001 — an unreadable Codex names no profile
        return None
    held = getattr(collection, "slices", None)
    if held is None or held == "all":
        return "every figure of her source"
    if not held:
        return "nothing yet: grow her to choose"
    return f"{len(held)} choice{'s' if len(held) != 1 else ''} of her source's figures"


def _profile_held(collection: collections_mod.Collection) -> list[str]:
    """The profiles a collection holds, as the additive grow dialog marks
    them (operator, 2026-11-01: wikipedia's held languages showed no check).
    A file holding `slices = "all"` holds every slice — each profile, and
    the everything one, which checks the dialog's "everything" box; a list
    of slices holds the profiles their delivered slices name; an older
    `profile` its parts."""
    from .acquire.specs import ACQUIRE_REGISTRY as specs
    spec = specs.get(collection.plugin)
    parts = acquire_spec.profile_parts(collection.profile or "")
    if spec is None:
        return parts
    everything = acquire_spec.everything_profile(spec)
    slices = getattr(collection, "slices", None)
    if slices == "all" or (everything is not None and collection.profile == everything):
        return list(spec.profiles)
    if slices:
        held = []
        for s in slices:
            key = acquire_spec.delivered_slice(spec, s)
            name = spec.slice_profiles.get(key) if key else None
            if name and name not in held:
                held.append(name)
        return held or parts
    return parts


def _grow_options(collection: collections_mod.Collection) -> list[dict]:
    """What "grow" may offer, which depends on how the source's profiles
    relate (spec.profile_mode):

    incremental — the current profile and larger, never smaller:
                  acquisition only adds files, so rolling back would shrink
                  nothing and only misdescribe the corpus. The current one
                  stays offered as a re-sync/top-up.
    exclusive   — nothing: growing would drop a SECOND corpus into the
                  collection (genome, where two assemblies collide on
                  document ids). A new assembly is a new collection.
    additive    — every profile, in size order, as an independent choice:
                  the caller combines them ("tr,it,en"), so a language
                  already held stays checked and a new one is added rather
                  than replacing it.
    """
    spec = ACQUIRE_REGISTRY.get(collection.plugin)
    if spec is None:
        return []
    offered = _offered_by_torrent_collection(collection)
    if offered is not None:
        # a collection fetched from a TORRENT COLLECTION (STATUS 5l) can
        # only grow into what its publisher offers — those slices, with the
        # publisher's sizes, are the options; nothing the origin might have
        return offered
    if spec.profile_mode == "exclusive":
        return []
    if spec.profile_mode == "additive":
        return _profile_order(collection.plugin)
    order = _profile_order(collection.plugin)
    current = collection.profile
    names = [o["name"] for o in order]
    start = names.index(current) if current in names else 0
    end = len(order)
    # NOTHING BEYOND "ALL" (2026-11-01, operator: "the entries are weird").
    # A spec that declares what `slices = "all"` fetches (`all_profile`)
    # declares the collection's whole; a larger profile is another
    # collection's — Normattiva's `archive` is `normattiva-archive`'s, and
    # growing the live collection into it would start exporting every act
    # against the operator's decision of 2026-10-13. A collection already
    # beyond it (that daughter) keeps its own as the re-sync.
    whole = spec.all_profile
    if whole in names and names.index(whole) >= start:
        end = names.index(whole) + 1
    order = order[start:end]
    if current in names:
        order[0] = {**order[0], "label": order[0]["label"] + " — current, re-sync"}
    return order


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

_COUNTS_TTL_S = 120.0
#: control key holding the last counts, so a restarted process can show
#: what was true instead of zeros while it re-scans (see _stored_counts)
_COUNTS_CONTROL_KEY = status_mod.STORED_KEY
#: every count a Library card reads (`_document_counts_query` writes them)
_COUNT_KEYS = ("total", "in_scope", "rdf_done", "fts_done", "embed_done", "declined", "blocked",
               "unindexable", "embed_ready", "chunks_pending", "docs_unindexed")
#: A refresh may not cost more than this share of the time between
#: refreshes. THE INSTRUMENT MUST NOT COST WHAT IT MEASURES: the scan is a
#: full pass over `documents`, so its cost grows with the corpus while a
#: constant TTL does not. Measured on the live node 2026-09-11 — pubmed,
#: 40M rows: 56 s per scan against a 120 s TTL, so nearly half of every
#: interval was spent counting, on the same disk and the same SQLite page
#: cache the archive import was using. The interval now follows the
#: measured cost (pubmed: ~9 minutes), which is CLAUDE.md's rule that a
#: per-round cost scales with the work available and never with the size
#: of the corpus.
_COUNTS_MAX_DUTY = 0.1

#: manifest path -> seconds the last scan took, for the rule above
_counts_scan_secs: dict[str, float] = {}

_counts_cache: dict[str, tuple[float, dict]] = {}
_counts_lock = threading.Lock()
# Stage-rate samples (see _collection_shelf): memory-first, keyed on the
# manifest path. GIL-atomic dict ops; a rare lost update costs one sample.
_stage_rate_memo: dict[str, dict] = status_mod.STAGE_RATE_MEMO
# in-flight refresh per collection, WITH its start time: a refresh thread
# that hangs (or dies un-noticed) must not hold the guard forever, or the
# counters freeze at an ever-growing age with no refresh ever starting
_counts_refreshing: dict[str, float] = {}
# THE GENERATION a refresh was started under (see `invalidate_counts`). A
# refresh from before the latest invalidation neither blocks a new one nor
# writes what it counted — without this, a reset's own confirmation view
# waited behind a pre-reset refresh and then read its pre-reset number
# (test_counts_invalidation_race.py). Beside `_counts_refreshing`, whose
# value stays a bare start time; a guard with no generation is current.
_counts_refreshing_gen: dict[str, tuple[int, int]] = {}
_counts_gen: dict[str, int] = {}
_counts_epoch = 0
_COUNTS_REFRESH_ABANDON_S = 600.0
#: A SCAN THAT IS STILL STEPPING IS NOT HUNG (München, 2026-11-29: the web at
#: 96.5 % CPU, three full scans of wikipedia, wikidata and pubmed in flight
#: on ssd3, none landed in 80 min). Since the manifests moved to ssd3
#: (2026-11-23) a big scan outlasts the abandon above, and every view after
#: it started ANOTHER scan of the same manifest beside it. SQLite's own
#: progress handler renews the guard every so many VM steps, so only a scan
#: that stops stepping for the abandon is given up on
_COUNTS_PROGRESS_STEPS = 200_000
#: a scan that last took longer than this is BIG: big scans run one at a time
#: (they read the same pool), a small one never waits behind them
_BIG_SCAN_S = 60.0
_BIG_SCANS = threading.Semaphore(1)
#: how long a big scan waits for its turn, its guard renewed meanwhile;
#: then it runs anyway (never an unbounded wait)
_BIG_SCAN_WAIT_S = 7200.0
# a cache entry that cannot be refreshed (every attempt failing) is dropped
# once it is this stale, so the next viewer pays the cold scan and sees the
# truth instead of a frozen number of unbounded age
_COUNTS_MAX_AGE_S = 1800.0
# how long a COLD page view waits for the first scan before rendering
# "counting…" instead — small manifests answer well inside this
_COUNTS_COLD_WAIT_S = 2.0
#: when `invalidate_counts` last dropped a collection's counts (or all):
#: stored counts older than that are not served in place of the cold wait
_counts_invalidated_at: dict[str, float] = {}
_counts_all_invalidated_at = 0.0


def _archive_spans(collection) -> list[tuple[int, int]]:
    """The merged id spans the collection's archive declares — [] unless it
    is remote, known and declares coverage (genesis.declared_spans)."""
    if not getattr(collection, "genesis_archive", None):
        return []
    from .bundles.genesis import ARCHIVES, declared_spans
    return declared_spans(ARCHIVES.get(collection.genesis_archive))


#: THE FETCH LEDGER'S COUNTS, served from here and refreshed behind, as the
#: document counts are (München's py-spy, 2026-11-29: /admin/library 16.5 s,
#: ~5.7 s of it these scans of fetch_files — EUR-Lex5.next's million rows,
#: on every view). Keyed on the manifest's path and the source.
_FETCH_TTL_S = 60.0
_fetch_cache: dict[str, tuple[float, dict]] = {}
#: key -> the seconds its last count took: the TTL follows it as the document
#: counts' does (`_COUNTS_MAX_DUTY`), so a ledger that is slow to count is
#: counted less often, never more than a tenth of the time
_fetch_took: dict[str, float] = {}
_fetch_refreshing: dict[str, float] = {}
_fetch_lock = threading.Lock()
#: bumped by `invalidate_counts`: a refresh counted before it is discarded
#: when it lands, as the document counts' generation does
_fetch_epoch = 0


def _drop_fetch_ledger(collection=None) -> None:
    """`invalidate_counts`'s half for the fetch ledger: the view straight
    after an action counts again (a reset, a rescan — and a test's rows)."""
    global _fetch_epoch
    with _fetch_lock:
        if collection is None:
            _fetch_cache.clear()
            _fetch_refreshing.clear()
        else:
            prefix = f"{collection.manifest_path}|"
            for k in [k for k in _fetch_cache if k.startswith(prefix)]:
                _fetch_cache.pop(k, None)
            for k in [k for k in _fetch_refreshing if k.startswith(prefix)]:
                _fetch_refreshing.pop(k, None)
        _fetch_epoch += 1


#: THE CARD'S OTHER AGGREGATES, served from here and refreshed behind
#: (München's py-spy, 2026-11-29, on a28e659: most warm /admin/library views
#: 0.3-0.7 s, one in a few 3-12 s; of a 3.07 s view, 228 samples in
#: `_genesis_state`'s SUM over genesis_imports and 102 in `issues.counts`, run
#: per collection on every view and read again from ssd3 once the page cache
#: had let them go). Stale while revalidate (RFC 5861's rule, in process): the
#: last value is served however old, and a refresh of its own runs once the
#: TTL has passed — max(_AGG_TTL_S, its own time / `_COUNTS_MAX_DUTY`), the
#: duty bound the counts keep. Only a key never counted is counted on the
#: request. `invalidate_counts` drops them, so the view after an action is fresh.
_AGG_TTL_S = 60.0
_agg_cache: dict[str, tuple[float, object]] = {}
_agg_took: dict[str, float] = {}
_agg_refreshing: dict[str, float] = {}
_agg_lock = threading.Lock()
_agg_epoch = 0


def _drop_aggregates(collection=None) -> None:
    """`invalidate_counts`'s half for the card's aggregates."""
    global _agg_epoch
    with _agg_lock:
        if collection is None:
            _agg_cache.clear()
            _agg_refreshing.clear()
        else:
            prefix = f"{collection.manifest_path}|"
            for d in (_agg_cache, _agg_refreshing):
                for k in [k for k in d if k.startswith(prefix)]:
                    d.pop(k, None)
        _agg_epoch += 1


def _aggregate(collection, name: str, query, con):
    """`query(con)` for this collection's card, from the cache (above). A
    refresh runs on a connection of its own; a failed one leaves the last
    value served and is asked again at the next view."""
    key = f"{collection.manifest_path}|{name}"
    hit = _agg_cache.get(key)
    ttl = max(_AGG_TTL_S, (_agg_took.get(key) or 0.0) / _COUNTS_MAX_DUTY)
    if hit is not None and time.time() - hit[0] < ttl:
        return hit[1]
    with _agg_lock:
        epoch = _agg_epoch
    if hit is None:                     # nothing to serve: counted here, once
        t0 = time.time()
        value = query(con)
        with _agg_lock:
            _agg_took[key] = time.time() - t0
            if _agg_epoch == epoch:
                _agg_cache[key] = (time.time(), value)
        return value
    with _agg_lock:
        started = _agg_refreshing.get(key)
        run = started is None or time.time() - started >= _COUNTS_REFRESH_ABANDON_S
        if run:
            _agg_refreshing[key] = time.time()

    def _refresh() -> None:
        try:
            own = db.connect(collection)
            try:
                t0 = time.time()
                value = query(own)
                took = time.time() - t0
            finally:
                own.close()
            with _agg_lock:
                _agg_took[key] = took
                if _agg_epoch == epoch:
                    _agg_cache[key] = (time.time(), value)
        except Exception:   # noqa: BLE001 — the last value stays served
            pass
        finally:
            with _agg_lock:
                _agg_refreshing.pop(key, None)
    if run:
        threading.Thread(target=_refresh, name=f"card-aggregate:{name}", daemon=True).start()
    return hit[1]


def _fetch_ledger_query(collection, spec) -> dict:
    """The ledger's counts the card reads, on a connection of its own (a
    refresh runs on its thread)."""
    con = db.connect(collection)
    try:
        q = "SELECT COUNT(*) total, SUM(fetch_done) done FROM fetch_files WHERE source_id=? AND extra=?"
        fc = con.execute(q, (spec.source_id, 0)).fetchone()
        xc = con.execute(q, (spec.source_id, 1)).fetchone()
        out = {"fc_total": fc["total"] or 0, "fc_done": fc["done"] or 0,
               "xc_total": xc["total"] or 0, "xc_done": xc["done"] or 0}
        if spec.layout == "one-dir-per-doc":
            out["dir_docs_done"] = con.execute(
                "SELECT COUNT(DISTINCT substr(rel_path, 1, instr(rel_path, '/') - 1)) "
                "FROM fetch_files WHERE source_id=? AND fetch_done=1 AND extra=0 "
                "AND instr(rel_path, '/') > 0", (spec.source_id,)).fetchone()[0]
        elif spec.docs_by_leaf_dir:
            leaf = "rtrim(rel_path, replace(rel_path, '/', ''))"
            row = con.execute(
                f"SELECT COUNT(DISTINCT {leaf}) total, "
                f"COUNT(DISTINCT CASE WHEN fetch_done=1 THEN {leaf} END) done "
                "FROM fetch_files WHERE source_id=? AND extra=0 "
                "AND instr(rel_path, '/') > 0", (spec.source_id,)).fetchone()
            out["leaf_total"], out["leaf_done"] = row["total"] or 0, row["done"] or 0
        return out
    finally:
        con.close()


def _fetch_ledger(collection, spec) -> dict | None:
    """The ledger's counts, or None while a first count is still running
    (waited for at most `_COUNTS_COLD_WAIT_S`; the card says "counting…")."""
    key = f"{collection.manifest_path}|{spec.source_id}"
    hit = _fetch_cache.get(key)
    ttl = max(_FETCH_TTL_S, (_fetch_took.get(key) or 0.0) / _COUNTS_MAX_DUTY)
    if hit is not None and time.time() - hit[0] < ttl:
        return hit[1]
    done = threading.Event()
    with _fetch_lock:
        started = _fetch_refreshing.get(key)
        run = started is None or time.time() - started >= _COUNTS_REFRESH_ABANDON_S
        if run:
            _fetch_refreshing[key] = time.time()
        epoch = _fetch_epoch
    if run:
        def _refresh() -> None:
            try:
                t_count = time.time()
                counted = _fetch_ledger_query(collection, spec)
                _fetch_took[key] = time.time() - t_count
                with _fetch_lock:
                    if _fetch_epoch == epoch:     # not counted before an invalidation
                        _fetch_cache[key] = (time.time(), counted)
            except Exception as e:   # noqa: BLE001 — the card keeps its last figures, and says why here
                print(f"{time.strftime('%H:%M:%S')} [{collection.name} warn:library] the fetch ledger "
                      f"was not counted ({type(e).__name__}: {e})", flush=True)
            finally:
                with _fetch_lock:
                    _fetch_refreshing.pop(key, None)
                done.set()
        threading.Thread(target=_refresh, name=f"fetch-ledger:{collection.name}", daemon=True).start()
        if hit is None:
            done.wait(_COUNTS_COLD_WAIT_S)
    hit = _fetch_cache.get(key)
    return hit[1] if hit is not None else None


#: manifest path -> the running scan's progress callback (`_refresh_counts_async`)
_counts_progress: dict[str, object] = {}


def _document_counts_query(collection) -> dict:
    """THE scan. One pass for every count either page needs. While the
    refresh that runs it waits, SQLite's progress handler
    (`set_progress_handler`) calls its callback every
    `_COUNTS_PROGRESS_STEPS` VM steps (`_counts_progress`)."""
    con = db.connect(collection)
    progress = _counts_progress.get(_counts_key(collection))
    if progress is not None:
        con.set_progress_handler(lambda: (progress(), 0)[1], _COUNTS_PROGRESS_STEPS)
    spans = _archive_spans(collection)
    sql, params = _document_counts_sql(spans)
    # THE LIVE COUNTS' BASE (app/live_counts.py): the triggers' deltas and the
    # scan read in ONE snapshot, so base = scan − deltas is exact afterwards
    try:
        live_counts.ensure(con)
    except Exception:   # noqa: BLE001 — a manifest that cannot take the row: the scan alone
        pass
    con.execute("BEGIN")
    try:
        at_scan = live_counts.deltas(con)
        row = con.execute(sql, params).fetchone()
    finally:
        con.execute("COMMIT")
    counts = {k: (row[k] or 0) for k in row.keys()}
    if at_scan is not None:
        try:
            live_counts.rebase(con, counts, at_scan)
        except Exception as e:   # noqa: BLE001 — the card keeps the scan's counts
            print(f"{time.strftime('%H:%M:%S')} [{collection.name} warn:library] live counts not rebased: "
                  f"{type(e).__name__}: {e}"[:300], flush=True)
    if spans:
        # which range these two counts are over: a stored row from before
        # the declaration changed must not be read as today's range
        counts["arch_range_hi"] = spans[-1][1]
    return counts


def _counted_over_another_range(collection, counts: dict) -> bool:
    """Counts taken before the archive's declared range changed (a TOML
    edit adds, drops or moves it): the card reads them as absent, so they
    are refreshed now rather than at the TTL — pubmed's is ~9 minutes of
    "counting…" otherwise. Nothing to compare for a collection without."""
    spans = _archive_spans(collection)
    return counts.get("arch_range_hi") != (spans[-1][1] if spans else None)


def _document_counts_sql(spans: list[tuple[int, int]]) -> tuple[str, dict]:
    """THE scan's SQL and parameters — app/status.py `full_scan_sql`, the one
    definition of every count a status surface reads (2026-11-07). `spans`
    (an archive's declared id range, `_archive_spans`) adds the range's
    SUMs; without them the SQL is the base scan byte for byte."""
    return status_mod.full_scan_sql(spans)


def _counts_key(collection) -> str:
    """Keyed on the physical manifest path, not collection.name — the same
    lesson fts.get_index() records: two Collection instances can share a
    name while pointing at different files, and a name-keyed cache then
    serves one collection's numbers for another."""
    return str(collection.manifest_path)


def _counts_ttl_for(name: str) -> float:
    """How long this collection's counts stay fresh — never less than
    `_COUNTS_TTL_S`, and never so short that scanning costs more than
    `_COUNTS_MAX_DUTY` of the interval. A small manifest keeps the two
    minutes it always had; a 40M-row one earns a longer one by being
    expensive to count."""
    took = _counts_scan_secs.get(name)
    if not took:
        return _COUNTS_TTL_S
    return max(_COUNTS_TTL_S, took / _COUNTS_MAX_DUTY)


def _with_live(collection, got: tuple[dict | None, float]
               ) -> tuple[dict | None, float, frozenset[str]]:
    """The counts with the LIVE ones laid over them (app/live_counts.py): the
    total, in scope, parsed, indexed and embedded current at every write; the
    rest the last scan's. A manifest with no base yet: the scan's alone.
    Returns (counts, the scan's age, the keys that are LIVE — true now, not
    at the scan: `status.rates` dates each stage by its own count)."""
    counts, age = got
    if counts is None:
        return counts, age, frozenset()
    # read-only (db.read_only_connect): one row on every card of every
    # Library render, never the schema script and the migrations `connect`
    # runs (1.27 ms against 0.56 ms a manifest, measured on a small one)
    try:
        con = db.read_only_connect(collection)
        if con is None:
            return counts, age, frozenset()
        try:
            live = live_counts.read(con)
        finally:
            con.close()
    except Exception:   # noqa: BLE001 — the scan's counts, as before
        return counts, age, frozenset()
    if live is None:
        return counts, age, frozenset()
    return {**counts, **live}, age, frozenset(live)


def _document_counts(collection) -> tuple[dict | None, float]:
    """The last scan's counts with the live ones over them (`_with_live`)."""
    return _document_counts_dated(collection)[:2]


def _document_counts_dated(collection) -> tuple[dict | None, float, frozenset[str]]:
    """(counts, the scan's age, the count keys that are live, true now) —
    what a RATE needs: each count with the time it was true."""
    return _with_live(collection, _scanned_counts(collection))


def _scanned_counts(collection) -> tuple[dict | None, float]:
    """(counts, age_seconds). Serves a cached value immediately and refreshes
    behind it. A COLD cache no longer blocks for long: seven collections at
    ~25 s of full scan each made the first Library view after a restart a
    minute-plus hang — indistinguishable from a stuck page, on the page
    whose job is to show that things move. Cold starts the refresh and
    waits at most _COUNTS_COLD_WAIT_S for it — a small manifest answers
    within that and behaves as always; a 40M-row one returns (None, 0) and
    the card renders an honest "counting…" until the scan lands."""
    name = _counts_key(collection)
    now = time.time()
    with _counts_lock:
        entry = _counts_cache.get(name)
    if entry is not None:
        at, counts = entry
        if now - at > _counts_ttl_for(name) or _counted_over_another_range(collection, counts):
            _refresh_counts_async(collection)
        return counts, now - at
    # THE STORED COUNTS AT ONCE where the manifest has them (below): a
    # restart's first views waited the cold wait for every collection whose
    # scan had not landed — 2 s each, on every view, 4.6-13 s for the
    # first five minutes after a deploy (München, 2026-10-27). The wait is
    # for a collection that never stored any.
    # Not after an action (`invalidate_counts`): stored counts older than it
    # are what the operator just changed.
    # Read BEFORE the refresh starts, so a refresh that lands at once is
    # the synchronous answer, never mistaken for a stored one.
    stored = _stored_counts(collection)
    usable = stored is not None and stored[1] > max(_counts_invalidated_at.get(name, 0.0),
                                                    _counts_all_invalidated_at)
    # STORED COUNTS STILL FRESH BY THEIR OWN INTERVAL ARE NOT COUNTED AGAIN
    # (2026-11-29): a restart re-scanned every manifest, however recent its
    # stored counts — wikipedia's ~54 M rows, wikidata's and pubmed's at
    # once on ssd3 — and the start's prewarm (`prewarm_counts`) would have
    # done it at every boot. The interval is the scan's own
    # (`_counts_ttl_for`, which `_stored_counts` taught the scan's time)
    if not (usable and time.time() - stored[1] < _counts_ttl_for(name)
            and not _counted_over_another_range(collection, stored[0])):
        _refresh_counts_async(collection)
    if usable:
        counts, at = stored
        return counts, max(0.0, time.time() - at)
    deadline = time.time() + _COUNTS_COLD_WAIT_S
    while time.time() < deadline:
        with _counts_lock:
            entry = _counts_cache.get(name)
        if entry is not None:
            return entry[1], 0.0
        time.sleep(0.05)
    # THE LAST KNOWN COUNTS, rather than nothing. `_counts_cache` lives in
    # THIS PROCESS, so every web restart empties it — and pubmed's scan
    # takes 55 s, so for the next 55 seconds its card read
    # "total 0, in_scope 0, rdf_done 0" and the collection looked EMPTY.
    # Six restarts in one afternoon made that the normal view, and it is
    # indistinguishable from a stuck pipeline, which is exactly what it
    # was reported as (operator, 2026-09-12).
    #
    # The numbers survive in the manifest's own `control` row, so a cold
    # process can say what was true a few minutes ago and label it.
    # Stale-and-labelled beats zero-and-confident.
    stored = _stored_counts(collection)
    if stored is not None:
        counts, at = stored
        return counts, max(0.0, time.time() - at)
    return None, 0.0


def prewarm_counts(collections=None, *, langs=None) -> dict[str, list[str]]:
    """THE PAGES' COUNTS, COUNTED ONCE AT THE WEB'S START, so the first view
    finds them (München, 2026-11-29, the deploy of 9201abe: /admin/library
    21.9 s on its first call after the start and 3.0 s after; /api/stats
    32.6 s and 0.5 s — the first view paid every collection's count, one
    after another). The same functions the pages call, in their order, on
    one background thread: each collection's document counts, its fetch
    ledger where it acquires, its languages (`api._langs_of`, passed as
    `langs`), and a step-sister's accuracy (`reliability.warm`). Nothing
    here is shown or decided: a view meanwhile reads what is there, as
    before. Returns what was warmed, by collection."""
    done: dict[str, list[str]] = {}
    if collections is None:
        try:
            collections = collections_mod.load_all()
        except Exception:   # noqa: BLE001 — the pages say what does not load
            return done
    for c in collections:
        got: list[str] = []
        try:
            _document_counts(c)
            got.append("counts")
            spec = ACQUIRE_REGISTRY.get(c.plugin)
            if fetch_progress.shows(c, spec):
                _fetch_ledger(c, spec)
                got.append("fetch")
            if langs is not None:
                langs(c)
                got.append("langs")
            # a step-sister's accuracy, its bootstrap interval computed once
            # (05 §5.3, amended 2026-12-13; ~1 s for met-described's 221 units)
            entries = getattr(getattr(c, "codex", None), "reliability", None)
            if entries:
                from app.hold import reliability
                reliability.warm(entries)
                got.append("accuracy")
        except Exception as e:   # noqa: BLE001 — a count that fails is counted again at the view
            print(f"{time.strftime('%H:%M:%S')} [{c.name} warn:library] not counted at the start "
                  f"({type(e).__name__}: {e})", flush=True)
        done[c.name] = got
    return done


def start_prewarm(*, langs=None) -> threading.Thread | None:
    """`prewarm_counts` on a thread of its own; None where the warm is
    switched off (`LOUISE_WARMUP=0`, the test suite's, as app/warmup.py)."""
    import os
    if os.getenv("LOUISE_WARMUP", "1") == "0":
        return None
    th = threading.Thread(target=prewarm_counts, kwargs={"langs": langs}, name="prewarm-counts", daemon=True)
    th.start()
    return th


def document_counts_now(collection) -> tuple[dict, float]:
    """(counts, age_seconds) for a caller that must answer with numbers —
    `/api/status`, which scanned on every request until 2026-11-07: the
    card's cached counts when there are any (fresh, or stored and labelled
    by age), else the scan itself, now, as it always did."""
    counts, age = _document_counts(collection)
    if counts is None or any(k not in counts for k in status_mod.SCAN_KEYS):
        # cold, or a row stored before the counts this route reads were in
        # the scan: they would read 0 until the next refresh lands
        return _document_counts_query(collection), 0.0
    return counts, age


def _stored_counts(collection) -> tuple[dict, float] | None:
    """The last counts this collection wrote to its manifest, with when.

    Written by every successful refresh (below), so it outlives the
    process. Read-only and cheap: one indexed row, never a scan — the
    point is to answer instantly when the scan cannot.
    """
    try:
        con = db.connect(collection)
        # the row's one reader (app/status.py), which `node show` reads too
        got = status_mod.read_stored(con)
    except Exception:      # noqa: BLE001 — a missing or malformed row is
        return None        # simply no answer, never a broken page
    if got is None:
        return None
    counts, at, scan_s = got
    if scan_s > 0:
        # a cold process learns the scan's cost from the row, so its TTL and
        # its "every N min" are the scan's, not the floor (see _persist_counts)
        with _counts_lock:
            _counts_scan_secs.setdefault(_counts_key(collection), scan_s)
    # A ROW WRITTEN BY AN OLDER RELEASE lacks the counts added since: 0 for
    # those until the next refresh writes them. Read as it was, the
    # `declined` count #137 added broke every Library card whose stored row
    # predated the deploy (KeyError, the page down; 2026-10-31)
    return {**{k: 0 for k in _COUNT_KEYS}, **{k: int(v or 0) for k, v in counts.items()}}, at


def _persist_counts(collection, counts: dict) -> bool:
    """Write the counts to the manifest so the NEXT process can show them.

    BEGIN IMMEDIATE, and that is the whole point (CLAUDE.md): `db.connect`
    READS — schema checks, pragmas — before this writes, and under WAL a
    deferred transaction that has read fails its upgrade INSTANTLY if
    anyone committed meanwhile. The 30 s busy timeout never runs, so the
    write lost every race against a worker mid-batch. Taking the write
    lock up front is what makes the timeout mean anything.

    And it is logged, not swallowed. "Persistence is a courtesy" was true
    of any single write and false of all of them: a write that fails
    EVERY time restores the empty-collection-after-restart bug this
    exists to fix, silently and permanently. One line in `docker logs`
    is the difference between a bug and a mystery.
    """
    # the scan's own time travels with it: a cold process that serves these
    # stored counts recounts on the same interval (`_counts_ttl_for`) and
    # says that interval, not the two-minute floor (2026-11-07: the card read
    # "every 2 min" over recounts 5.5 min apart, after a deploy)
    secs = _counts_scan_secs.get(_counts_key(collection))
    payload = json.dumps({"at": time.time(), "counts": counts,
                          **({"scan_s": round(float(secs), 1)} if secs else {})})
    try:
        con = db.connect(collection)
        try:
            con.execute("BEGIN IMMEDIATE")
            db.set_control(con, _COUNTS_CONTROL_KEY, payload)
            con.commit()
        finally:
            con.close()
        return True
    except Exception:   # noqa: BLE001 — never this refresh's job to fail
        print(f"counts could not be persisted for {_counts_key(collection)} "
              f"(the next cold process will re-count):\n"
              f"{traceback.format_exc()[:800]}", flush=True)
        return False


def _refresh_counts_async(collection) -> None:
    """At most one refresh in flight per collection — without the guard, a
    page that is slow to load invites a reload, and every reload would start
    another 12-second scan of the same table. The guard expires
    (_COUNTS_REFRESH_ABANDON_S): a refresh thread that hangs must not stop
    every future refresh, which would freeze the counters for good."""
    name = _counts_key(collection)
    now = time.time()
    with _counts_lock:
        gen = (_counts_epoch, _counts_gen.get(name, 0))
        started = _counts_refreshing.get(name)
        if (started is not None and now - started < _COUNTS_REFRESH_ABANDON_S
                and _counts_refreshing_gen.get(name, gen) == gen):
            return
        _counts_refreshing[name] = now
        _counts_refreshing_gen[name] = gen

    def _renew() -> None:
        # the scan steps: its guard is renewed, so no view starts a second one
        with _counts_lock:
            if _counts_refreshing_gen.get(name, gen) == gen and name in _counts_refreshing:
                _counts_refreshing[name] = time.time()

    def _run():
        big = (_counts_scan_secs.get(name) or 0.0) > _BIG_SCAN_S
        turn = False
        try:
            if big:
                # ONE BIG SCAN AT A TIME: they read the same pool (ssd3)
                waited_until = time.time() + _BIG_SCAN_WAIT_S
                while not turn and time.time() < waited_until:
                    turn = _BIG_SCANS.acquire(timeout=30)
                    _renew()
            t0 = time.time()
            _counts_progress[name] = _renew
            try:
                counts = _document_counts_query(collection)
            finally:
                if _counts_progress.get(name) is _renew:
                    _counts_progress.pop(name, None)
            took = time.time() - t0
            with _counts_lock:
                # counted under an older generation: an action changed the
                # counts meanwhile, and a newer refresh owns the answer
                current = (_counts_epoch, _counts_gen.get(name, 0)) == gen
                if current:
                    _counts_scan_secs[name] = took
                    _counts_cache[name] = (time.time(), counts)
            # …and to the manifest, so the NEXT process does not have to
            # show an empty collection while it re-counts (see
            # `_stored_counts`). A telemetry write from render code, so it
            # goes through _sample_write and never blocks a stage.
            # `db.set_control`, NOT `_sample_write`: that one SAMPLES, and
            # a dropped sample here means the next cold process shows an
            # empty collection again. This write happens at most once per
            # TTL — eighteen minutes for pubmed — so there is nothing to
            # sample away. Caught by its own test.
            if current:
                _persist_counts(collection, counts)
        except Exception:   # noqa: BLE001 — a failed refresh keeps the old value
            # ...but never silently: a refresh that fails EVERY time froze
            # the Library's counters at an ever-growing age with nothing in
            # any log to say why. stdout reaches `docker logs`; and once the
            # entry is too stale to be worth anything, drop it so the next
            # viewer pays the cold scan and sees the truth.
            print(f"counts refresh failed for {name}:\n"
                  f"{traceback.format_exc()[:1200]}", flush=True)
            with _counts_lock:
                entry = _counts_cache.get(name)
                if entry is not None and time.time() - entry[0] > _COUNTS_MAX_AGE_S:
                    del _counts_cache[name]
        finally:
            if turn:
                _BIG_SCANS.release()
            with _counts_lock:
                # a stale refresh must not clear the guard a newer one holds
                if _counts_refreshing_gen.get(name, gen) == gen:
                    _counts_refreshing.pop(name, None)
                    _counts_refreshing_gen.pop(name, None)

    threading.Thread(target=_run, name=f"counts:{name}", daemon=True).start()


def invalidate_counts(collection=None) -> None:
    """Drop cached counts after an action that changes them (reset, clear
    errors, rescan), so the operator sees the effect of what they just did
    instead of a stale number. No argument clears everything.

    And bumps the generation, so a refresh already in flight — counted
    before the action — is discarded when it lands instead of standing in
    for the fresh count the view straight after the action starts."""
    global _counts_epoch, _counts_all_invalidated_at
    _drop_fetch_ledger(collection)
    _drop_aggregates(collection)
    with _counts_lock:
        if collection is None:
            _counts_cache.clear()
            _counts_epoch += 1
            _counts_all_invalidated_at = time.time()
        else:
            key = _counts_key(collection)
            _counts_cache.pop(key, None)
            _counts_gen[key] = _counts_gen.get(key, 0) + 1
            _counts_invalidated_at[key] = time.time()


def _worker_stats() -> dict:
    """The worker's published per-collection snapshot, or {} when it is
    silent or stale. Read once per page: it is one control-table row."""
    try:
        con = db.read_only_control()          # published by the worker into state/node.sqlite
        if con is None:
            return {}
        try:
            payload, _ = db.read_worker_stats(con)
            return payload or {}
        finally:
            con.close()
    except sqlite3.Error:
        return {}


def _copy_state(collection) -> dict:
    """The copy's state on this peer — refused, quarantine or in use (03
    §3.6) — from THE derivation (`app/copy_state.py`), the one the worker and
    the search read. `enforced` says whether the node withholds a copy in
    quarantine or only reports it (the first of step 14's two deploys). The
    Library never raises for it."""
    from . import copy_state
    try:
        state = copy_state.of(collection)
        return {"state": state.state, "reasons": list(state.reasons),
                "origin_check": state.origin_check, "enforced": copy_state.enforced(),
                "vector_leg": state.vector_leg, "vector_leg_reason": state.vector_leg_reason}
    except Exception as e:  # noqa: BLE001
        return {"state": "unknown", "reasons": [f"{type(e).__name__}: {e}"],
                "origin_check": "pending", "enforced": False,
                "vector_leg": True, "vector_leg_reason": ""}


def _issue_counts(con, collection=None) -> dict[str, int]:
    """{code: documents} for the card; {} rather than an error — the Library
    never raises for a count. With its collection, from the card's
    aggregates (`_aggregate`): served, refreshed behind."""
    from . import issues
    try:
        if collection is None:
            return issues.counts(con)
        return _aggregate(collection, "issues", issues.counts, con)
    except Exception:  # noqa: BLE001
        return {}


#: the prefix VeGa gives every model it serves (deploy/vega/stage/models/
#: vega-*.yaml): the platform's, not the embedder's — the one part of the
#: served name the Library's tag leaves out
_SERVED_PREFIX = "vega-"


def _shelf_recipe(collection) -> "collections_mod.EmbedRecipe | None":
    """`collections.recipe_for`, the worker's own resolution (invariant 10),
    or None where none resolves: a card is drawn whatever its recipe. It was
    called bare for the device badge, so one collection whose recipe raised
    answered the whole Library with a 500."""
    try:
        return collections_mod.recipe_for(collection)
    except Exception:  # noqa: BLE001 — NoEncoder, or a recipe that does not resolve: no encoder shown
        return None


def _embedder_quant(collection) -> str | None:
    """The weights' quantization where the collection's Codex STATES it: the
    file its reference engine loaded (`space.encoder.engine.options.Model`,
    Codex version 4 and later), read by the gate's own `quant_level`. The
    weights are the space's (by digest), so every run admitted to it loads
    the same file. None where the Codex names no file (an engine started by
    `args` alone, `${WEIGHTS}`) or the name carries no type tag — never read
    from the model server's YAML, never guessed."""
    from .hold.embedder import quant_level
    try:
        engine = collection.codex.space.encoder.engine
        return quant_level(engine.to_dict()) if engine is not None else None
    except Exception:  # noqa: BLE001 — no Codex, no space (annotations), an older shape: nothing stated
        return None


def _embedder_name(collection, quant: str | None = None) -> str | None:
    """The embedder as the collection's Codex names its weights:
    `space.encoder.label`'s name as its maker writes it (`display_names.
    encoder_name`: no organisation, no parenthesis, its case and hyphens kept)
    — "Nemotron 3.5.1 Embed 1B", "bge-m3" — without a trailing `quant`, which
    the tag shows beside it ("Qwen3-Embedding-4B-Q4_K_M" is "Qwen3-Embedding-4B"
    · Q4_K_M; München, 2026-12-15: the words read "Qwen3 Embedding 4B Q4 K M ·
    Q4_K_M" and "bge m3"). None where the Codex names none (no Codex, no
    space, an empty label).

    Why the label and not the served name (operator, 2026-12-15: "Check that
    all the nemo collections are now showing the right embedder's name"): the
    model server's entry name is the platform's, and a refit that adopts
    renamed weights in place keeps it (Nemotron 3.5.1, 2026-12-14: the entry
    `vega-nemotron-3-embed-1b` now loads the 3.5.1 file, so the tag read
    "nemotron-3-embed-1b"). The label travels with the weights' digest in the
    Codex, and a vector is written only from a run the gate validated on
    those weights (invariant 1), so it names what runs; the served name stays
    in the tooltip — the worker's own resolution, `recipe_for` (invariant 10)."""
    try:
        label = collection.codex.space.encoder.label
    except Exception:  # noqa: BLE001 — no Codex, no space (annotations), an older shape: nothing stated
        return None
    name = display_names.encoder_name(label)
    if quant:
        name = re.sub(rf"[-_.\s]+{re.escape(quant)}$", "", name, flags=re.IGNORECASE) or name
    return name or None


def _embedder_tag(collection, recipe) -> dict | None:
    """The Library's embedder tag (operator, 2026-11-02: "Library tab, add a
    tag with the embedder used"): the weights the Codex names (`_embedder_name`),
    else the document-side model `recipe_for` resolves without VeGa's prefix,
    and the quantization where the Codex states it; the full served name(s)
    for the tooltip. None — no tag — where no encoder resolves."""
    model = getattr(recipe, "model", None) if recipe is not None else None
    if not model:
        return None
    served = model
    query = getattr(recipe, "query_model", None)
    if query and query != model:
        served += f" · queries: {query}"
    quant = _embedder_quant(collection)
    return {"name": _embedder_name(collection, quant) or model.removeprefix(_SERVED_PREFIX),
            "quant": quant, "served": served}


def _gate_times(g: dict) -> dict:
    """A running gate's times in words: since when, for how long, and its
    expected end from the last gate on the same model."""
    import datetime as _dt
    now = time.time()
    since = float(g.get("since") or now)
    utc = lambda t: _dt.datetime.fromtimestamp(t, _dt.timezone.utc).strftime("%H:%M UTC")  # noqa: E731
    out = {**g, "since_text": f"{utc(since)} ({max(0, int(now - since)) // 60} min ago)",
           "run_short": (str(g.get("run"))[:23] + "…") if g.get("run") else "being asked",
           "end_text": None}
    end, took = g.get("expected_end"), g.get("took_last")
    if end:
        left = int(float(end) - now)
        out["end_text"] = (f"~{utc(float(end))} (the last check on this model took "
                           f"{int(float(took)) // 60} min {int(float(took)) % 60} s)"
                           + ("" if left >= 0 else f"; {(-left) // 60} min past it"))
    return out


def _gates_on_card(collection, recipe) -> dict:
    """{own, waiting, beside}: this collection's encoder checks running now;
    another collection's check on the model this one embeds with, which it
    waits for (`alone`: the check holds the model) or runs beside (a gate
    twin: the check has a load of its own). Empty when none runs."""
    try:
        gates = node_state.gates_running()
    except Exception:   # noqa: BLE001 — the card renders without it
        return {}
    if not gates:
        return {}
    from . import run_check
    mine = set()
    if recipe is not None:
        try:
            mine = {run_check._who(recipe, False), run_check._who(recipe, True)}
        except Exception:   # noqa: BLE001
            mine = set()
    own, waiting, beside = [], [], []
    for g in gates:
        if g.get("stale"):
            continue
        if g.get("collection") == collection.name:
            own.append(_gate_times(g))
        elif (g.get("server"), g.get("model")) in mine:
            (waiting if g.get("alone", True) else beside).append(_gate_times(g))
    return {"own": own, "waiting": waiting, "beside": beside} if (own or waiting or beside) else {}


def _figures_view(collection) -> dict | None:
    """THE FIGURES ROW (operator, 2026-12-17: "The met, louvre and gutenberg
    are not showing the new image entries in the progress bar"; the same
    day: "Gutenberg is not showing the images to be embedded, nor do any
    collection holding images that can be embedded (EUR-Lex for instance).
    It must be an architectural requirement"). Every collection whose
    records carry figures (09 §9.3 `record_line` >= 2) has the row; None for
    one whose records carry none. Done is the figure vectors held, read now;
    the target is what the last whole `hold figures embed` pass (a dry run
    counts too) found the parts name, and `held` the distinct images the
    latest snapshot holds, each with the time it was true — counting either
    means reading every part, so the card never does. A space without a
    figures side says why nothing is embedded and what would embed it
    (RULE 2)."""
    from .hold import codex as codex_mod
    codex = getattr(collection, "codex", None)
    space = getattr(codex, "space", None) if codex is not None else None
    side = space is not None and getattr(space, "figures", None) is not None
    try:
        line = int(getattr(codex, "record_line", None) or codex_mod.RECORD_LINE_BUILT)
    except (TypeError, ValueError):
        line = codex_mod.RECORD_LINE_BUILT
    if not side and line < codex_mod.FIGURES_FROM_LINE:
        return None
    from . import figure_vectors as fv
    from .ask import results as ask_results
    from .hold import figure_embed as fe
    done: int | None = 0
    if side:
        try:
            done = fv.count(collection)
        except Exception:  # noqa: BLE001 — a table being written: the row says so, the card stays
            done = None
    got = fe.read_progress(ask_results._root(), collection.name) or {}
    held = got.get("held") or {}
    return {"done": done,
            "target": got.get("target"),
            "faulted": int(got.get("faulted") or 0),
            "counted_at": got.get("counted_at"),
            "side": side,
            "held": held.get("plates"),
            "held_at": held.get("counted_at"),
            "why": None if side else _figures_missing(space)}


def _figures_missing(space) -> str:
    """Why a collection whose records carry figures embeds none, and what
    would (RULE 2: plain words, what is missing and what supplies it)."""
    from .hold import default_space
    weights = getattr(getattr(space, "encoder", None), "weights", None)
    if weights == default_space.SPACE["encoder"]["weights"]:
        return ("none embedded: the collection was made before the figures side was the default; "
                "its re-creation adds it and carries its text vectors")
    return (f"none embedded: its encoder has no image side; the platform's image embedder is "
            f"{default_space.NAME}'s")


def _collection_shelf(collection: collections_mod.Collection,
                       measured: dict | None = None,
                       worker_state: str = "running") -> dict:
    con = db.connect(collection)
    # Counts come from the shared cache (see _document_counts): one scan per
    # collection, reused by the Stats page, refreshed behind the request
    # rather than in front of it.
    counts, counts_age, live_keys = _document_counts_dated(collection)
    counts_pending = counts is None
    if counts_pending:
        counts = {k: 0 for k in _COUNT_KEYS}
    # How many of the "awaiting" documents are in fact inside the encoder
    # right now. A document commits only when all of its chunks are done, so
    # on a slow CPU encoder several sit in flight for many minutes — and
    # counting them as waiting reads as "nothing is happening" while the
    # encoder runs at 300% CPU.
    in_flight = int((measured or {}).get(collection.name, {}).get("in_flight", 0) or 0)
    queue = con.execute("SELECT COUNT(*) c FROM embed_queue").fetchone()["c"]
    blocked = counts["blocked"] or 0
    unindexable = counts["unindexable"] or 0
    embed_ready = counts["embed_ready"] or 0
    space_row = con.execute("SELECT space_id FROM space WHERE id=1").fetchone()
    last_discover = con.execute(
        "SELECT ts FROM events WHERE stage='discover' ORDER BY id DESC LIMIT 1").fetchone()

    fetched = None
    listing = None
    spec = ACQUIRE_REGISTRY.get(collection.plugin)
    # RAGE's rule (app/rage/fetch_progress.py): a known total is shown, whoever fetches
    if fetch_progress.shows(collection, spec, con):
        # extra=0: opted-in EXTRA formats (spec.extras — local-only, never
        # p2p) are counted apart, never inflating the Louise numbers.
        ledger = _fetch_ledger(collection, spec)
        counting = ledger is None
        ledger = ledger or {}
        fc = {"total": ledger.get("fc_total", 0), "done": ledger.get("fc_done", 0)}
        xc = {"total": ledger.get("xc_total", 0), "done": ledger.get("xc_done", 0)}
        # A fetch pass streams the remote listing lazily — claim a file,
        # download it, move on — so fetch_files GROWS while the pass runs
        # and done==total mid-pass, which read as "complete" while a third
        # of a dataset was still to come (observed live on wikivec:
        # "1414/1414" with 33 files unlisted). The acquisition claim
        # (refreshed every 60 s by the running pass) says whether one is
        # active, so the card can say "in progress" instead.
        active = claim.held(claim.read_claim(con))    # stale, or of another boot: not running
        # the SOURCE's own file count, recorded by the engine at pass start
        # (acquire_engine.LISTING_KEY): the honest denominator while the
        # pass streams — without it, done==total at every instant mid-pass
        remote_total = 0
        docs_total = None
        extra_remote_total = 0
        listing = fetch_progress.listing(con)
        if listing:
            try:
                if listing.get("profile") == (collection.profile or listing.get("profile")):
                    remote_total = int(listing.get("files_total") or 0)
                    docs_total = listing.get("docs_total")
                    extra_remote_total = int(listing.get("extra_files_total") or 0)
            except (ValueError, TypeError):
                pass
        # fetched in the same UNIT parsed/indexed use, where the layout
        # allows it: one dir = one document, so distinct fetched top dirs =
        # documents on disk. Container sources instead say so on the card.
        docs_done = None
        if spec.layout == "one-dir-per-doc":
            docs_done = ledger.get("dir_docs_done", 0)
            # SEEDED from discovery: what is already on disk IS fetched in
            # the operator's sense, and discovery counted it at startup —
            # the fetch ledger only catches up as the first full pass
            # ADOPTS (hash-verifies) those files. Without the seed the
            # counter started at 0 beside a 45k-book corpus. Documents the
            # corpus holds without usable text are excluded: an empty or
            # text-less dir is not a fetched document.
            if not counts_pending:
                on_disk = max(0, (counts["total"] or 0) - (counts["unindexable"] or 0))
                docs_done = max(docs_done, on_disk)
        elif spec.layout == "one-file-per-doc":
            # one listed file IS one document (a UnitFetcher's completion mark),
            # SEEDED from discovery as above: a pass run apart from the worker
            # (the Met's operator pass, 2026-12-03: 24,128 marked in the ledger,
            # ~140,800 objects on disk) is what is on disk, not only its ledger
            docs_done = fc["done"] or 0
            if not counts_pending:
                docs_done = max(docs_done, max(0, (counts["total"] or 0) - (counts["unindexable"] or 0)))
        elif spec.docs_by_leaf_dir:
            # one document = the directory its files sit in (NeuRIS: the zip and
            # the JSON of one expression). rtrim(p, replace(p, '/', '')) is p up
            # to its last '/', SQLite having no dirname. The total falls back to
            # the ledger until a pass records it in the listing.
            docs_done = ledger.get("leaf_done", 0)
            if docs_total is None:
                docs_total = ledger.get("leaf_total", 0)
        # extras (spec.extras): "+ e/E" beside the Louise counter, shown
        # only when the collection opted in or extra rows exist. Format
        # explained in Help, never inline — the GUI stays clean.
        has_extras = bool(getattr(collection, "extras", ())) or (xc["total"] or 0) > 0
        louise_total = max(remote_total, fc["total"] or 0)
        extra_total = max(extra_remote_total, xc["total"] or 0)
        # THE DOCUMENTS' TOTAL NEVER UNDER WHAT IS HELD, as the files' is not:
        # a pass that lists only the units due (EUR-Lex's inventory against
        # what is held) records ITS listing — one unit due, "docs_total": 1 —
        # and the card read "232,435 / 1" (operator, 2026-11-28: "fetch is
        # inconsistent"). The ledger's own count is the floor.
        if docs_total is not None or docs_done is not None:
            ledger_docs = (fc["total"] or 0) if spec.layout == "one-file-per-doc" else (docs_done or 0)
            docs_total = max(int(docs_total or 0), ledger_docs, docs_done or 0)
        # The label's third state: no pass running AND every listed file
        # (Louise and, when opted in, extras) has landed. `complete` is
        # judged against the honest denominators — the origin's recorded
        # listing — never against the streaming ledger alone, and never
        # while a pass is running (mid-pass done==total at every instant).
        complete = (not counting and not active and louise_total > 0
                    and (fc["done"] or 0) >= louise_total
                    and (xc["done"] or 0) >= extra_total)
        fetched = {"done": fc["done"] or 0, "total": fc["total"] or 0,
                   "remote_total": louise_total,
                   "docs_done": docs_done, "docs_total": docs_total,
                   "containers": (spec.layout not in ("one-dir-per-doc", "one-file-per-doc")
                                  and not spec.docs_by_leaf_dir),
                   "active": active, "complete": complete,
                   "has_extras": has_extras,
                   "extra_done": xc["done"] or 0,
                   "extra_total": extra_total,
                   # the first count after a start still running: said, not shown as 0
                   "counting": counting}

    if fetched is None:
        # RAGE's read progress (app/rage/read_progress.py): a step-sister's
        # figures described, against her source's figures, in the fetch row
        from .ask import results as ask_results
        from .rage import read_progress
        fetched = read_progress.row(ask_results._root(), collection, int(counts["rdf_done"] or 0))

    if last_discover:
        freshness = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(last_discover["ts"]))
    else:
        freshness = "never scanned"

    # ONE STATUS (operator, 2026-11-07: "The interface with which a model
    # status is queried must me common"): each stage's target, done,
    # waiting, blocked, declined, superseded, and the rate and ETA from the
    # persisted samples, are app/status.py's — the definitions `node show`,
    # `/api/status` and `hold collection show` read too. This function only
    # lays them out for the card.
    _RATE_FIELDS = status_mod.STAGES
    stage_rates = {k: None for k in _RATE_FIELDS}
    stage_etas = {k: None for k in _RATE_FIELDS}
    #: Why the ETA slot says what it says, in words, for the tooltip — built
    #: in app/status.py `rates`, the only place that knows which of the
    #: reasons applies (the template once rendered `title="+/h"`).
    stage_eta_why = {k: None for k in _RATE_FIELDS}
    #: THE TARGET EACH STAGE IS MEASURED AGAINST (status `progress`), so the
    #: bar, the "complete" colour and the ETA cannot disagree about what done
    #: means. Always present, zeros while the counts are still being scanned,
    #: so the template reads it unconditionally instead of keeping its own
    #: copy of the arithmetic — which is how the two came to disagree.
    stage_targets: dict[str, int] = {k: 0 for k in _RATE_FIELDS}
    remaining: dict[str, int] = {}
    workable: dict[str, int] = {}
    embed_mode = db.get_scope(con)["embed_mode"]
    stages = status_mod.from_counts(None if counts_pending else counts, fetched=fetched,
                                    lance_dir=getattr(collection, "lance_dir", None))
    if not counts_pending:
        cur, stage_targets, remaining, workable = status_mod.progress(
            stages, fetched=fetched, embed_mode=embed_mode)
        stage_rates, stage_etas, stage_eta_why, _samples = status_mod.rates(
            con, str(collection.manifest_path), cur, remaining, workable,
            counts_age=counts_age, sample_write=_sample_write,
            live_stages=status_mod.live_stages(live_keys))
        # rdf is not stalled when it is simply AHEAD: the worker gives the
        # thread to fts whenever a full batch is ready (_next_book), so a
        # stage whose output already outruns its consumer by a batch or
        # more waits by design — pubmed sat at rdf 12.1M / fts 7.9M and the
        # card said "TBD", which reads as "unknown". Say what it is.
        #
        # IN WORDS, and only when it is TRUE. "after fts (607 ahead)" named
        # an internal stage, an unstated unit and an arithmetic the reader
        # has no way to check (operator, 2026-09-12: "means nothing to the
        # user"), and it was the one count in the whole interface formatted
        # with comma grouping — the separator `num` exists to avoid,
        # because an operator once read "+377,217/h" as 377 per hour.
        #
        # Three conditions, where there used to be one. It no longer claims
        # a cause while the WORKER IS STOPPED — nothing is waiting for
        # indexing then, it is waiting for the operator — and it no longer
        # overwrites a real ETA: the assignment sat after the branch that
        # computes one, so a measured rdf rate was discarded in favour of
        # this sentence.
        ahead = cur["rdf"] - cur["fts"]
        if (workable["rdf"] > 0 and ahead >= config.FTS_BATCH_DOCS
                and stage_etas["rdf"] in (None, ETA_UNKNOWN)
                and worker_state == "running"):
            stage_etas["rdf"] = "waiting for the index"
            stage_eta_why["rdf"] = (
                f"parsing is {ahead:,}".replace(",", ".")
                + " documents ahead of the index; the worker gives the thread "
                  "to indexing while a full batch is ready, and parsing "
                  "resumes when indexing catches up")

    recipe = _shelf_recipe(collection)
    # THE ETA ROW of the embedded stage (operator, 2026-11-11): current, at
    # the rate measured now; best, at the whole card (a GPU encoder only).
    # HIDDEN WHEN COMPLETE (the operator, the same day): only while the stage
    # has work it can take on its own — `workable`, the rule every ETA slot
    # follows: nothing left, embedding off, or only blocked documents left
    # (they wait for "clear errors & retry", not for time) shows no row
    # OFF OR ON-DEMAND, "current" IS "-" (operator, 2026-11-11: "When a
    # collection's embedding is either off or on-demand 'current' shall be
    # '-'"): nothing embeds the rest on its own, so a rate projected over it
    # would promise what no mode will do. Off, the row stays while work is
    # left (status `progress` counts none workable): best is what turning it
    # on would take
    # ON-DEMAND AS OFF (operator, 2026-11-11: "When embedding is disabled or
    # on-demand the best ETA shall still be shown, but the current must show
    # '-'. Upon embedding all the current ETA shall show the ETA calculated
    # on the current speed. When embedding is completed the ETA row is
    # hidden"): the work left is what the documents left are, blocked ones
    # aside, whatever the mode leaves to time; the current benchmark
    # (chunks a second) stands beside the current ETA while it embeds
    embed_eta = None
    left = (workable.get("embed", 0) if embed_mode not in ("off", "lazy") else
            max(0, remaining.get("embed", 0) - int(getattr(stages.get("embed"), "blocked", 0) or 0)))
    if not counts_pending and left > 0:
        best = (_best_eta(collection.name, left, stage_rates.get("embed")
                          if embed_mode not in ("off", "lazy") else None)
                if recipe is not None and recipe.spends == "gpu" else None)
        rate = None
        if embed_mode in ("off", "lazy"):
            current = "-"
            why = ("embedding is off: nothing is embedded until it is turned on" if embed_mode == "off"
                   else "on-demand: only what searches ask for is embedded, so no rate leads to the end")
        else:
            current, why = stage_etas.get("embed"), stage_eta_why.get("embed")
            rate = _chunk_rate(collection.name) or (why if why and why.startswith("+") else None)
        if best or current:
            embed_eta = {"best": best, "current": current, "current_why": why, "rate": rate}
    paused = node_state.pause_of(collection.name)
    # judged against the mode the page read once for every card, the pause
    # just read, the setting: THE holds `node show` names (status `holds`)
    if stages:
        status_mod.judged(stages, collection.name, collection=collection, mode=worker_state,
                          pause=paused, embed_mode=embed_mode)
        embed_holds = stages["embed"].holds
    else:
        embed_holds = [h.to_json() for h in status_mod.holds(
            collection.name, "embed", collection=collection, mode=worker_state, pause=paused,
            embed_mode=embed_mode)]
    return {
        "embed_mode": embed_mode,
        # RULE 2 (2026-11-06: wikidata turned on here sat paused for hours,
        # the card silent): a collection paused on its own says so, by whom
        # and when, and what stops it embedding is said where the setting is
        # shown. "off" is the select's own word, so it adds nothing there.
        "paused": paused,
        # FROZEN (07 §7.3 `node freeze`; docs/notes/collection-freeze.md
        # §11): the badge, its sentence under Details — since when, by whom —
        # and Options › unfreeze…; app/status.py `frozen`, read from the
        # record the worker reads. None when it is not frozen
        "frozen": status_mod.frozen(collection.name),
        # what stops it embedding, every hold in its sentence (status
        # `holds`); "off" is the select's own word, so it adds nothing there
        "embed_blocked": ([] if embed_mode == "off"
                          else [h["says"] for h in embed_holds]),
        # THE STATUS, per stage, as `node show` reads it (app/status.py)
        "status": {k: v.to_json() for k, v in stages.items()},
        # the earlier version still held and searched (operator, 2026-11-07:
        # grey on the bar, "present but not active"); None: not counted yet
        "stage_superseded": {k: (stages[k].superseded if stages else None)
                             for k in ("fts", "embed")},
        # the file's word and the file's `share`, for the Library's two
        # controls and their confirmations; the note when the file's pair is
        # one the node will not run as written (07 §7.8, 2026-10-19)
        "embed_mode_file": collection.embed_mode_default,
        "embed_mode_note": getattr(collection, "embed_mode_note", None),
        # what embed mode's embedding choice does to this collection, in
        # words; None where it is not in force for it (`desired_embed_mode`)
        "embed_mode_choice": collections_mod.desired_embed_mode(collection)[1],
        "share": bool(getattr(collection, "share", False)),
        # 07 §7.8 `hidden` (2026-11-28): the hide box and the badge
        "hidden": bool(getattr(collection, "hidden", False)),
        # the SHARE box on every collection that can be served (a public
        # Codex, 04 §4.3) — never only where the p2p line happens to be
        # cached (operator, 2026-11-01: "some collections are missing it")
        "shareable": _shareable(collection),
        # below half precision (operator, 2026-12-06): the box is shown
        # disabled with the reason, and p2p is not offered
        "share_refused": _share_refused(collection),
        "share_not_served": _share_not_served(collection),
        "p2p": _p2p_summary(collection),
        "name": collection.name, "plugin": collection.plugin,
        "plugin_label": _plugin_label(collection.plugin),
        # where its data came from: "remove…" defaults to forgetting a copy
        # taken from peers and to retiring one built here (collection_remove);
        # without it the dialog called every copy "built here from a corpus"
        "source": getattr(collection, "source", "origin"),
        # WHICH documents the encoder spends on (07 §7.8 `embed_select`,
        # app/embed_select.py): offered where the plugin can group them
        "embed_select": _embed_select_view(collection),
        # WHICH HELD SLICES the encoder spends on (07 §7.8 `embed_slices`),
        # as the worker resolves them: the card's line, the grow dialog's
        # "embed" group (operator, 2026-11-07)
        "embed_slices": _embed_slices_view(collection,
                                           None if counts_pending else counts.get("declined")),
        "grow": _grow_view(collection),
        "read_grow": _read_grow_view(collection),
        "stage_rates": stage_rates,
        "stage_etas": stage_etas,
        # the embedded stage's ETA row: best (the whole card) and current
        "embed_eta": embed_eta,
        # the tooltip for the slot above, in words — built HERE because
        # only this function knows which of the reasons applies
        "stage_eta_why": stage_eta_why,
        # what each stage counts up to: one answer for the bar, the colour
        # and the ETA, so they cannot disagree about what done means
        "stage_targets": stage_targets,
        "figures": _figures_view(collection),
        "profile": _profile_label(collection, pass_profile=(listing or {}).get("profile"),
                                  active=bool(fetched and fetched.get("active"))),
        # the FULL id, never truncated: it names an embedding space uniquely,
        # and a prefix invites comparing prefixes — two spaces can share ten
        # hex chars and a truncated display would call them equal
        "space_id": (space_row["space_id"] if space_row and space_row["space_id"]
                      else "unpinned"),
        "fetched": fetched,
        # ASK THE ORIGIN AGAIN (Options; app/rage/ask_again.py): offered where
        # this node fetches the collection; a request not yet taken is said
        "asks_origin": spec is not None and bool(collection.acquire_enabled),
        "ask_again": _ask_again_pending(con) if spec is not None else None,
        "total": counts["total"] or 0, "in_scope": counts["in_scope"] or 0,
        "rdf_done": counts["rdf_done"] or 0, "fts_done": counts["fts_done"] or 0,
        "embed_done": counts["embed_done"] or 0,
        "queue": queue, "last_discover_text": freshness,
        # how old the cached counts are, so a stale progress bar is
        # visibly stale rather than quietly wrong; counts_pending = the
        # first scan after a restart is still running (cold cache)
        "counts_age": counts_age,
        # how often THIS collection is recounted: two minutes, longer for a
        # manifest whose count is expensive (_counts_ttl_for) — pubmed's
        # ~25 min read as "stuck" under a page note that said 2 (2026-10-13)
        "counts_every": _counts_ttl_for(_counts_key(collection)),
        "counts_pending": counts_pending,
        # a torrent-collection peer combines slices like an additive source
        "profile_mode": ("additive" if _offered_by_torrent_collection(collection) is not None
                         else (spec.profile_mode if spec else "incremental")),
        "profile_parts": _profile_held(collection),
        "blocked": blocked, "unindexable": unindexable,
        # the origin's inconsistencies flagged, per code (06 §6.1, amended
        # 2026-10-25): the code index alone, a cost in issues not documents
        "issues": _issue_counts(con, collection),
        "embed_ready": embed_ready,
        "embed_in_flight": min(in_flight, embed_ready),
        "embed_waiting": max(0, embed_ready - in_flight),
        "gate": backend_gate.gate_state(con),
        # the encoder checks running now (operator, 2026-11-12: "IT SHOULD BE
        # CLEARLY SHOWN IN THE COLLECTION CARD"): this one's, and another's on
        # the model this one embeds with
        "gating": _gates_on_card(collection, recipe),
        # the update by cadence, in plain words (app/hold/update.py): "update
        # 2026-11: fetching 7 of 11 languages, 41 of 62 GB"; None where the
        # collection is not updated so (no line on its card)
        "update": _update_view(collection),
        # the annotations cascade, as a source (app/hold/cascade.py):
        # "woke 2 annotations (snapshot 2026-11)"
        "cascade": _cascade_view(collection),
        # which processor this collection's encoder spends — the GPU is the
        # scarce one, so "turn embedding on" means something different here
        "embed_device": recipe.spends if recipe is not None else None,
        # the embedder, by the same resolution (operator, 2026-11-02)
        "embedder": _embedder_tag(collection, recipe),
        "grow_options": _grow_options(collection),
        # EXTRA formats: what the source offers, what this collection holds
        "extras_offered": sorted(spec.extras) if spec is not None else [],
        "extras_held": list(getattr(collection, "extras", ())),
        "license": _license_state(collection),
        "copy_state": _copy_state(collection),
        "genesis": _genesis_state(con, collection,
                                  None if counts_pending else counts,
                                  fetched=fetched),
    }


def _update_view(collection) -> dict | None:
    """The card's update line: `update.describe` of a collection the pass
    updates, None for one it does not. Reads the marker and the disk, never
    the origin; never raises (a card is drawn whatever it says)."""
    from .hold import update as update_mod
    codex = getattr(collection, "codex", None)
    if codex is None:
        return None
    try:
        if update_mod.not_updated(codex) is not None:
            return None
        return update_mod.describe(collections_mod.louise_root() / "collections", collection.name, codex)
    except Exception as e:  # noqa: BLE001 — a card never fails
        return {"state": "unknown", "says": f"update state unknown ({type(e).__name__}: {e})"}


def _cascade_view(collection) -> dict | None:
    """The card's cascade line (docs/notes/collection-updates.md §4): what
    this collection's newest published snapshot woke, and, for an
    annotations collection, what woke it and where its update stands —
    markers only; never raises."""
    from .hold import cascade
    codex = getattr(collection, "codex", None)
    if codex is None:
        return None
    return cascade.shown(collections_mod.louise_root() / "collections", collection.name, codex)


def _annotations_shelf(collection, served: list) -> dict:
    """The Library's card for an annotations collection (02 §2.10): what it
    annotates and from which target snapshot, how many claims its current
    snapshot holds, its copy state and whether this node shares it. No
    stage, no encoder, no profile: none applies. Never raises — a SHARD
    that cannot be read says so on the card."""
    from .hold import collection as col
    from .hold.codex import targets_of
    from .share import seeder
    codex = collection.codex
    targets = targets_of(codex)
    target = targets[0]
    root = collections_mod.louise_root() / "collections"
    from .ask.annotations import answers_for
    # each target's local name: a collection the worker serves — itself, or
    # a records twin a carry made of it (02 §2.4 A1f: the claims apply, so
    # the card names it; Perugia, 2026-10-21: gutenberg-book-editions said
    # "a collection this node does not hold" about the retired gutenberg) —
    # else one the node holds without serving (`show` reads the tree, 09 §9.3)
    from .rage import family
    relatives = family.held_collections()
    # the target ITSELF where it is served, else the first of its family that
    # is (app/rage/family.py): the card names the collection the claims were made for
    names = [next((c.name for c in served if getattr(c.codex, "collection_id", None) == t.collection_id),
                  None)
             or next((c.name for c in served
                      if t.collection_id in answers_for(root, c.name, getattr(c.codex, "collection_id", None),
                                                        relatives)), None)
             for t in targets]
    if any(n is None for n in names):
        try:
            shown = col.show(root, collection.name)["targets"]
            names = [n or s["target"] for n, s in zip(names, shown)]
        except Exception:  # noqa: BLE001
            pass
    target_name = names[0]
    snapshot_id, claims, note = None, None, None
    try:
        snap = seeder.cached_snapshot(col.shard_dir_of(root, collection.name))
        if snap is not None:
            snapshot_id, claims = snap.snapshot_id, snap.records
        else:
            note = "no snapshot yet"
    except Exception as e:  # noqa: BLE001
        note = f"{type(e).__name__}: {e}"
    return {
        "name": collection.name,
        "title": collection.title or codex.descriptive.title,
        "summary": codex.descriptive.summary,
        "collection_id": codex.collection_id,
        "target": target_name,
        "target_id": target.collection_id,
        "from_snapshot": target.from_snapshot,
        # every target (09 §9.3, amended 2026-10-20: a list at version 9)
        # what each target's claims APPLY to: the one they were made for and
        # its family (app/rage/family.py), the card's badge (operator, 2026-11-28)
        "targets": [{"target": n, "target_id": t.collection_id, "from_snapshot": t.from_snapshot,
                     "applies_to": _applies_to(t.collection_id, served, relatives)}
                    for t, n in zip(targets, names)],
        "snapshot": snapshot_id,
        "claims": claims,
        "note": note,
        "kinds": list(collection.kinds or ()),
        "share": collection.share,
        "hidden": bool(getattr(collection, "hidden", False)),
        "source": getattr(collection, "source", "origin"),
        "license": _license_state(collection),
        "copy_state": _copy_state(collection),
        "methods": _annotation_methods(root, collection),
        "cascade": _cascade_view(collection),
    }


def _annotation_methods(root, collection) -> list[dict]:
    """The Library's "update by itself" checkbox (operator, 2026-11-13:
    "I want a checkbox in the gui"): every method this node runs that can
    make this collection's claims (`annotation_methods.not_fitting`), and the
    one its file records even when it no longer can, so it can be unticked.
    The ticked state is the file's `method` (invariant 10); the last
    derivation is read from `state/method.json`. Never raises."""
    from .hold import annotation_methods as am
    current = getattr(collection, "method", None)
    out = []
    for m in am.METHODS.values():
        try:
            why = am.not_fitting(root, collection.name, m)
        except Exception as e:  # noqa: BLE001 — a card never fails
            why = f"{type(e).__name__}: {e}"
        if why is not None and m.name != current:
            continue
        mk = am.read_marker(root, collection.name) if m.name == current else None
        last = (mk if mk is not None and mk.get("method") == m.name else None)
        out.append({"name": m.name, "label": m.label or f"update by itself ({m.name})",
                    "summary": m.summary, "on": m.name == current, "why": why,
                    "last": {"snapshot": last.get("snapshot"), "against": last.get("against"),
                             "at": last.get("at")} if last else None})
    return out


#: a local archive's shard files, counted per corpus path: (when, how many)
_shard_totals: dict[str, tuple[float, int]] = {}
#: how long a count stands: the files change when an archive lands, never per view
_SHARD_TOTAL_TTL_S = 300.0


def _local_shard_total(collection, list_shards) -> int:
    """How many shard files a local archive's corpus holds, walked at most
    once a `_SHARD_TOTAL_TTL_S` per corpus path (keyed on the path, never
    the name). The card walked the whole corpus for `*.parquet` on every
    view: 1.57 s of a warm Library under load (München, 2026-11-22)."""
    key = str(collection.corpus_dir)
    now = time.time()
    hit = _shard_totals.get(key)
    if hit is not None and now - hit[0] < _SHARD_TOTAL_TTL_S:
        return hit[1]
    n = len(list_shards(collection))
    _shard_totals[key] = (now, n)
    return n


def _genesis_state(con, collection, counts=None, fetched=None) -> dict | None:
    """Provenance visibility for pre-embedded data: is a genesis archive
    declared, how much of the collection did it cover — and, for a REMOTE
    archive, whether it is still WAITING. Remote shards apply once,
    post-settle (drain_next_shard's backlog gate), so pubmed's card read
    "0/37 shards ... the worker drains the rest automatically" for the
    ~8 weeks its 33M documents take to parse and index, promising activity
    the gate deliberately withholds. Say so instead: `waiting_docs` (from
    the cached counts — never a fresh scan here) is how many in-scope
    documents still have to pass fts before the first shard can apply."""
    if not collection.genesis_archive:
        return None
    from .bundles.genesis import ARCHIVES, _local_shards
    archive = ARCHIVES.get(collection.genesis_archive)
    # STAND-ALONE: a collection whose card IS the archive (wikivec, the
    # `embedded` plugin). Every other collection with pre-embeddings —
    # pubmed and MedCPT, wikipedia and Upstash — shows them in the same
    # sub-box with the same rows (operator, 2026-09-14).
    standalone = bool(archive and archive.local and collection.plugin == "embedded")
    archive_name = collection.genesis_archive
    totals = _aggregate(collection, f"genesis:{archive_name}", lambda c: dict(c.execute(
        "SELECT COUNT(*) shards, SUM(state IN ('applied','final')) applied, "
            "SUM(state='final') final, SUM(docs) docs, "
            "SUM(state='rejected') rejected, "
            # amendment 42: the archive is REJECTED only while nothing has proven
            # it; a rejected shard beside a proven one is that shard's problem
            "SUM(proven_at IS NOT NULL OR (state IN ('applied','final') AND COALESCE(docs,0)>0)) proven, "
            # amendment 38: what the fetcher has landed (on disk or already
            # consumed), what still sits on disk, and how many held documents
            # the resident shards are waiting on
            "SUM(state IN ('fetched','applying','applied','final')) fetched, "
            "SUM(state='fetching') fetching, "
            "SUM(CASE WHEN state IN ('fetched','applying','applied') THEN COALESCE(bytes,0) ELSE 0 END) resident_bytes, "
            "SUM(CASE WHEN state='applied' THEN COALESCE(pending,0) ELSE 0 END) pending, "
            # THE CARD'S ONE LINE (operator, 2026-10-13): the vectors the archive
            # brought, as its shards were imported — the ledger, not what is held
            "SUM(CASE WHEN state IN ('applied','final') THEN COALESCE(chunks,0) ELSE 0 END) imported "
            "FROM genesis_imports WHERE archive=?",
            (archive_name,)).fetchone()), con)
    if archive is not None and archive.local:
        shard_total = _local_shard_total(collection, _local_shards)
    else:
        shard_total = len(archive.shards) if archive else 0
    # Computed for BOTH kinds: a remote archive WAITS on it (shards apply
    # once, post-settle); a local one is PACED by it (a shard is read when
    # an indexed document's locator names it, and revisited as more of its
    # documents clear fts) — either way it is the number that explains a
    # shard counter standing still.
    if counts is None:          # cold cache: unknown, but almost surely waiting
        waiting_docs = None
        index_done = index_total = index_pct = None
    else:
        waiting_docs = max(0, (counts["in_scope"] or 0) - (counts["fts_done"] or 0))
        # progress TOWARD the import, for the card to show as a number —
        # "0/37, waits by design" is a fact but not a meter; what actually
        # moves toward the import starting is indexing
        index_done = counts["fts_done"] or 0
        index_total = counts["in_scope"] or 0
        index_pct = (100.0 * index_done / index_total) if index_total else 0.0
    # The badge's color speaks the ARCHIVE DATA's fetch state (operator
    # scheme: green done, orange fetching in progress, grey fetching off).
    # For a local archive the data IS the corpus, so its state is the
    # card's own fetched state; for a remote one it is the shard download:
    # all applied = done, a shard mid-apply = active, otherwise idle.
    applied = totals["applied"] or 0
    if standalone:
        if fetched and fetched.get("complete"):
            fetch_state = "done"
        elif fetched and fetched.get("active"):
            fetch_state = "active"
        else:
            fetch_state = "idle"
    elif archive is not None and archive.local:
        # pre-embeddings whose files are all on disk: every one counts as
        # fetched, the way a remote archive's landed files do
        fetch_state = "done" if shard_total else "idle"
    else:
        # amendment 38: the archive is a second acquisition stream — its
        # fetch meter is shards LANDED (fetched, applying, applied, final)
        # over declared; active while a shard is downloading or applying
        applying = con.execute(
            "SELECT 1 FROM genesis_imports WHERE archive=? AND state='applying' "
            "LIMIT 1", (collection.genesis_archive,)).fetchone()
        if shard_total and (totals["fetched"] or 0) >= shard_total:
            fetch_state = "done"
        elif applying or totals["fetching"]:
            fetch_state = "active"
        else:
            fetch_state = "idle"
    # THE ARCHIVE'S DECLARED RANGE (the pre-embedded row's numbers), from
    # THE scan's two range SUMs — never a scan here. None whenever they are
    # absent or were counted over another range (`arch_range_hi`): the
    # first cold process after a deploy reads a stored row without them,
    # and the card says "counting…" rather than the ledger or a zero. The
    # rest follows by subtraction. "Hold" is the honest verb: under "all"
    # the local encoder may have filled documents inside the range, and no
    # column says per document where a vector came from.
    from .bundles.genesis import declared_spans
    spans = declared_spans(archive)
    range_hi = spans[-1][1] if spans else None
    sums = ("arch_in_range", "arch_in_range_embedded", "arch_in_range_waiting",
            "arch_past_range", "arch_outside_empty", "arch_outside_embedded")
    ranged = (counts is not None and range_hi is not None
              and counts.get("arch_range_hi") == range_hi
              and all(k in counts for k in sums))
    in_range, in_range_embedded, waiting, past, outside_empty, outside_embedded = (
        (int(counts[k] or 0) for k in sums) if ranged else (None,) * 6)
    missing = max(0, in_range - in_range_embedded) if ranged else None
    producer = next((c.producer for c in (getattr(getattr(collection, "codex", None), "credits", None) or ())
                     if c.kind == "archive" and c.archive == collection.genesis_archive),
                    collection.genesis_archive)
    return {
        "archive": collection.genesis_archive,
        "producer": producer,
        "imported_vectors": int(totals["imported"] or 0),
        "known": archive is not None,
        "local": bool(archive and archive.local),
        "standalone": standalone,
        "shard_total": shard_total,
        "applied": applied,
        "final": totals["final"] or 0,
        "fetched": (shard_total if archive is not None and archive.local and not standalone
                    else totals["fetched"] or 0),
        "resident_bytes": totals["resident_bytes"] or 0,
        "pending": totals["pending"] or 0,
        "docs": totals["docs"] or 0,
        "rejected": bool(totals["rejected"]) and not bool(totals["proven"]),
        "rejected_shards": int(totals["rejected"] or 0),
        "waiting_docs": waiting_docs,
        "fetch_state": fetch_state,
        "index_done": index_done,
        "index_total": index_total,
        "index_pct": index_pct,
        # declared coverage: how many in-scope documents the archive CAN
        # cover is unknown without the ids; what it has covered is `docs`
        "declares_coverage": bool(archive and archive.ids_per_shard),
        "spans": spans,
        "range_hi": range_hi,
        "in_range": in_range,
        "in_range_embedded": in_range_embedded,
        # "without a vector", never "to import": inside the range does not
        # prove the archive holds one (health.archive_gap says which)
        "in_range_missing": missing,
        # the part of that gap past indexing — health's number — and the
        # part still being indexed, which health does not count
        "in_range_waiting": min(waiting, missing) if ranged else None,
        "in_range_indexing": max(0, missing - waiting) if ranged else None,
        # above the range's end ("past id N"), and everything outside it
        "past_range": past,
        "past_note": archive.past_range if archive is not None else "",
        "outside_range": (max(0, int(counts.get("in_scope") or 0) - in_range)
                          if ranged else None),
        # of those, the ones an encoder would find nothing to embed in:
        # indexed and holding no chunk (a wikipedia redirect is a record of
        # its target and no more). Never a document still to be indexed.
        "outside_empty": outside_empty,
        # the local encoder's progress outside the archive
        "outside_embedded": outside_embedded,
    }


def _license_state(collection: collections_mod.Collection) -> dict:
    """One resolution for every plugin (app/licensing.py): the class and the
    terms come from the spec, and the ack must match them."""
    from . import licensing
    cls = licensing.license_class_for(collection)
    state = licensing.state_for(collection)
    from . import credits as credits_mod
    return {
        "class": None if cls == "unknown" else cls,
        "state": state,
        # whom the text is from, as its licence asks (app/credits.py)
        "credits": credits_mod.of(collection),
        "ack_recorded": bool(collection.license_ack),
        "acquire_enabled": collection.acquire_enabled,
        # the ack button applies when use is gated: a yellow/red class, no
        # VALID ack (missing, or for other terms), and a TOML to write it into
        "needs_ack": bool(
            cls in ("yellow", "red") and state == licensing.MISSING
            and collections_mod.config_toml_path(collection.name).exists()),
        # the badge's ✓: a known class and nothing gating use — green needs
        # no acknowledgement, yellow/red have a valid one. It used to be
        # `ack_recorded` alone, so only the one yellow collection showed a
        # ✓ and every green one looked unchecked (operator, 2026-09-15).
        "ok": bool(cls in ("green", "yellow", "red") and state != licensing.MISSING),
    }


def _ask_again_pending(con) -> dict | None:
    """The card's word on a request to ask the origin again not yet taken:
    one read of the manifest's control table; None on any fault (a card is
    never lost to it)."""
    from .rage import ask_again
    try:
        return ask_again.pending(con)
    except sqlite3.Error:
        return None


def _refuse_withheld(collection, use: str) -> None:
    """Invariant 9 at the web's doors, from THE resolution
    (`licensing.require_ack`): a 403 that names what is missing and how to
    record it — never a silent success. The worker, the CLI and `hold` all
    asked; the Library's rescan and bundle-export buttons did not
    (verification pass, 2026-09-13)."""
    from . import licensing
    try:
        licensing.require_ack(collection, use=use)
    except LicenseAckRequiredError as e:
        raise HTTPException(403, str(e)) from None


def _shelves(collections, measured, worker_state) -> tuple[list[dict], list[dict]]:
    """Each collection's card, and those that cannot be read: ONE UNREADABLE
    MANIFEST NEVER TAKES THE PAGE DOWN (operator, 2026-11-28: "Library tab
    now gives internal server error" — EUR-Lex5.next's manifest header was
    overwritten, "file is not a database", and every card was lost with it).
    The rest render; the broken one is named, with why, among the refused."""
    shelves, broken = [], []
    for c in collections:
        try:
            shelves.append(_collection_shelf(c, measured, worker_state))
        except db.NoManifest as e:
            # BEING MADE, not broken: this process makes no manifest
            # (`db.never_make_manifests`, München 2026-12-16); her make or the
            # worker does, and her card comes with it
            broken.append({"name": c.name, "reason": str(e)})
        except (sqlite3.DatabaseError, OSError) as e:
            print(f"{time.strftime('%H:%M:%S')} [{c.name} err:library] its card cannot be read: "
                  f"{type(e).__name__}: {e}", flush=True)
            broken.append({"name": c.name, "reason": f"its manifest cannot be read ({type(e).__name__}: {e}); "
                                                     f"not shown until it is repaired"})
    return shelves, broken


@admin_router.get("/library", response_class=HTMLResponse)
def library_page(request: Request):
    collections = collections_mod.load_all()
    measured = _worker_stats()
    # PASSED IN, not re-read per collection: it is one node-wide state (in
    # state/node.sqlite, app/node_state.py), and the shelf needs it to tell
    # "waiting for the index" (true only while the worker runs) from
    # "waiting for the operator".
    worker_state = node_state.worker_state()
    shelves, broken = _shelves(collections, measured, worker_state)
    # 02 §2.10: the annotations collections this node holds — held, checked
    # and shared like any collection, never ingested, embedded or ranked, so
    # `load_all` leaves them out and the shelf's stages do not apply. Shown
    # on their own cards: a collection the Ask tab attaches claims from
    # must be visible where the operator looks for collections (2026-10-19).
    held_annotations, left_out = collections_mod.annotations_and_refusals()
    annotations = [_annotations_shelf(a, collections) for a in held_annotations]
    # THE REFERENCE SOURCES, the third kind (operator, 2026-11-30: "List them
    # as well"; docs/notes/library-references.md): read only, from the registry
    # and ref_meta alone, the same rows as GET /api/refs
    try:
        from .refs import listing as refs_listing
        references = refs_listing.listing()
    except Exception as e:   # noqa: BLE001 — the page renders without them, and says why
        references = {"sources": [], "unreadable": f"the reference sources cannot be listed ({e})"}
    # 04 §4.2: the OFFER — what neighbours announce and this node does not
    # hold; the operator chooses what to take (operator, 2026-10-20)
    try:
        from .share import offer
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
    # back (app/shelf_mover.py)
    held_kept = collections_mod.load_locked()
    archived = {c.name for c in held_kept
                if collections_mod.is_offline_collection(c) or collections_mod.coming_back(c.name)}
    locked = [{"name": c.name, "source": c.source, "reason": collections_mod.locked_says(c.name),
               "annotations": collections_mod.is_annotations(c),
               "lock": bool(getattr(c, "locked", False))}
              for c in held_kept if c.name not in archived]
    locked_names = {x["name"] for x in locked} | archived
    refused = [{"name": r.name, "reason": r.reason} for r in [*collections_mod.refusals(), *left_out]
               if r.name not in locked_names] + broken
    return TEMPLATES.TemplateResponse(request, "library.html", {
        "active": "library",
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
        "plugin_profiles": {p: _profile_order(p)
                             for p in collections_mod.PLUGIN_REGISTRY},
        # EXTRA formats each source offers (spec.extras) — local-only
        # downloads, never p2p; the create/grow modals render checkboxes
        "plugin_extras": {p: (sorted(ACQUIRE_REGISTRY[p].extras)
                              if p in ACQUIRE_REGISTRY else [])
                          for p in collections_mod.PLUGIN_REGISTRY},
        "corpus_mounts": _corpus_mounts(),
        "corpus_mounts_dir": str(config.CORPUS_MOUNTS_DIR),
        "worker_state": worker_state,
    })


@ask_router.get("/library", response_class=HTMLResponse)
def user_library_page(request: Request):
    """The users' Library (operator, 2026-11-16): one read-only card per
    collection Ask searches (`load_public`, as `ask_page` lists them), each
    the admin card's top — the same shelf (`_collection_shelf`) and the same
    fragment, down to the dense bar, no ETA, no control. Gated like Ask
    (auth.READER_PATHS)."""
    measured = _worker_stats()
    worker_state = node_state.worker_state()
    shelves, _broken = _shelves(collections_mod.load_public(), measured, worker_state)
    return TEMPLATES.TemplateResponse(request, "user_library.html", {
        "active": "library", "shelves": shelves, "worker_state": worker_state,
        "readonly": True})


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
    # (app/collection_file.py)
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
    app/collection_file.py), never one removed — growing only adds. The
    worker's read stage then reads what was added, by itself (RULE 2)."""
    from .hold import codex as cx, read_run
    from .ask import results as ask_results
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
        invalidate_counts(collection)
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
    invalidate_counts(collection)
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
    from .plugins import cursor as scan_cursor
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
        from .hold import deposit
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
    from .rage import ask_again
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
    it after its next scan (app/embed_select.py), the pipeline waiting for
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
    from . import slice_scope
    collection = _collection_or_404(name)
    spec = ACQUIRE_REGISTRY.get(collection.plugin)
    one, many = _slice_noun(spec)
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
            shown = ", ".join(_slice_short(spec, s) for s in unheld)
            raise HTTPException(400, f"{shown} {'is' if len(unheld) == 1 else 'are'} not held on this "
                                     f"node, so {'it' if len(unheld) == 1 else 'they'} cannot be "
                                     f"embedded here: grow adds {'it' if len(unheld) == 1 else 'them'} first")
    value = "all" if body.slices is None else ",".join(dict.fromkeys(body.slices))
    try:
        collection_file.set_values(name, {"embed_slices": value})
    except collection_file.SetRefused as e:
        raise HTTPException(400, str(e)) from None
    after = collections_mod.by_name(name)
    view = _embed_slices_view(after) if after is not None else None
    return {"ok": True, "persisted": True,
            "embed_slices": list(after.embed_slices) if after is not None and after.embed_slices else None,
            "line": view["line"] if view else None}


class TitleBody(BaseModel):
    title: str | None = None


@admin_router.post("/library/{name}/title")
def collection_title(name: str, body: TitleBody):
    """The card's "rename…" (operator, 2026-11-13: "I shall be able to rename
    the 'gui' tag without affecting the whole structure"): the name every
    page shows, written as the collection file's `title` through its one
    writer — no folder, path, manifest or cache is touched, and the key stays
    the local name. Empty: the Codex's name again (app/display_names.py)."""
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
    # meeting point included (app/collection_file.py)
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
    (app/collection_lock.py); the worker lets it go, or takes it back, at its
    next round. 400 with the reason where the lock is refused."""
    from . import collection_lock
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
    confirmed"); nothing written (app/archive.py `plan`). 400 for an act not
    offered from the state it is in."""
    from . import archive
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
    pass (app/archive.py). 400 with the reason where it is refused."""
    from . import archive, collection_lock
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
    unbox when boxed (app/archive.py)."""
    from . import archive
    cards = archive.cards()
    for a in cards:
        c = collections_mod.locked_by_name(a["name"])
        a["share_not_served"] = _share_not_served(c) if c is not None and a.get("share") else None
    return TEMPLATES.TemplateResponse(request, "archive.html", {
        "active": "archive", "cards": cards})


_p2p_cache: dict[str, tuple[float, dict | None]] = {}
_P2P_TTL_S = 120.0


def _shareable(collection) -> bool:
    codex = getattr(collection, "codex", None)
    return codex is not None and getattr(codex, "privacy", "public") == "public"


def _share_not_served(collection) -> str | None:
    """SHARED BUT NOT SERVED, in plain words (the operator, 2026-12-17: the
    Library card and the Network card disagreed): the file says `share =
    true` and the seeder serves nothing of it — why, from the same
    resolution the seeder asks (`share.seeder.wants_serving`, `refusal`).
    None where it is served, or not shared. Never breaks the page."""
    from .share import precision
    if not precision.shares(collection) or _share_refused(collection):
        return None
    try:
        from . import copy_state
        from .share import seeder
        st = copy_state.of(collection)
        if not st.in_use:
            return f"not served: this copy is in {st.state} ({'; '.join(st.reasons)})"
        why = seeder.refusal(collection)
        if why:
            return f"not served: {why}"
        from .hold import collection as col
        # the CACHED one, keyed on the file's identity: this runs for every
        # card of the Library, and the uncached load hashes the snapshot
        # again each time (~175 ms a collection, tests/test_ask_one_search.py)
        if seeder.cached_snapshot(col.shard_dir_of(collections_mod.louise_root() / "collections",
                                                   collection.name)) is None:
            return "not served yet: it holds no snapshot to serve"
    except Exception:  # noqa: BLE001 — a line, never the page
        return None
    return None


def _share_refused(collection) -> str | None:
    """Why this collection is never shared, in plain words (app/share/precision.py);
    None where it may be. Never breaks the page."""
    from .share import precision
    codex = getattr(collection, "codex", None)
    if getattr(codex, "privacy", None) == "never-share":
        from .hold import codex as cx
        # a step-sister of origin-only pictures (origin-only-content.md §6, D5)
        if cx.is_step(codex):
            return ("described from pictures this node fetched from the origin for itself: what is made "
                    "from them stays on this node and is never shared")
        return "kept on this node only: never shared"
    try:
        return precision.refusal(codex)
    except Exception:  # noqa: BLE001 — an older Codex shape: nothing stated
        return None


def _p2p_summary(collection) -> dict | None:
    """The Library card's two axes beside the embed drop-down (07 §7.8,
    2026-10-19): the bounty list — open parts, the parts this node leads and
    leaves to peers — and availability — chunks from bundles made here and
    taken from peers. From the coverage map and the digests (09 §9.10; 04
    §4.5), the same functions the command line prints. None for a
    collection without a Codex or a snapshot.

    OFF THE REQUEST PATH, as the document counts are: the last value is
    served at once and refreshed behind it, one refresh per collection at a
    time, at most once a `_P2P_TTL_S`. On the request path, every bundle
    gutenberg accepted made the next view recompute coverage over 1,639
    parts — 6-14 s each, every 1-3 min, and seven views stacked on the same
    rebuild (München, 2026-10-27).

    A COLD CACHE NEVER WAITS (2026-11-22): it starts the refresh and says
    the line is being counted (`P2P_COUNTING`). It used to wait
    `_COUNTS_COLD_WAIT_S` for a line that, on the big collections, takes
    minutes: 2 s per card on every view while the refresh ran, 8.55 s of a
    warm 14.9 s page (München's measurement, gutenberg, pubmed, wikidata
    and wikipedia). The line is the card's second detail, never worth a
    wait."""
    codex = getattr(collection, "codex", None)
    if codex is None or getattr(codex, "space", None) is None:
        return None
    key = str(collection.manifest_path)
    now = time.time()
    hit = _p2p_cache.get(key)
    if hit is not None:
        if now - hit[0] >= _P2P_TTL_S:
            _p2p_refresh_async(collection, key)
        return hit[1]
    _p2p_refresh_async(collection, key)
    return P2P_COUNTING


#: what a card shows while its p2p line is first counted
P2P_COUNTING: dict = {"counting": True}

_p2p_refreshing: dict[str, float] = {}
_p2p_lock = threading.Lock()


def _p2p_refresh_async(collection, key: str) -> None:
    """One refresh in flight per collection; the guard expires
    (`_COUNTS_REFRESH_ABANDON_S`) so a hung one never freezes the line."""
    now = time.time()
    with _p2p_lock:
        started = _p2p_refreshing.get(key)
        if started is not None and now - started < _COUNTS_REFRESH_ABANDON_S:
            return
        _p2p_refreshing[key] = now

    def _run() -> None:
        try:
            _p2p_cache[key] = (time.time(), _p2p_compute(collection))
        finally:
            with _p2p_lock:
                _p2p_refreshing.pop(key, None)
    threading.Thread(target=_run, name=f"p2p:{collection.name}", daemon=True).start()


def _p2p_compute(collection) -> dict | None:
    """`_p2p_summary`'s value, computed (~0.4 s for 1,600 parts warm; the
    coverage over every part after a bundle lands)."""
    from contextlib import closing
    codex = collection.codex
    now = time.time()
    out: dict | None = None
    try:
        from app.hold import collection as col
        from app.share import contribute, counting, coverage as cov, peers, seeder
        root = collections_mod.louise_root() / "collections"
        snap = seeder.cached_snapshot(col.shard_dir_of(root, collection.name))
        if snap is not None and (root / collection.name / "state" / "manifest.sqlite").is_file():
            with closing(cov.manifest(root, collection.name)) as mcon:
                rows = cov.rows(mcon)
                view = cov.shards_view(codex, snap, rows, now=now,
                                       **counting.view_kwargs(root, collection.name, codex, mcon, rows))
                chunks = sum(v["chunks"] for v in view)
                covered = sum(v["covered"] for v in view)
                accepted = [r for r in rows if r["accepted_at"]]
                out = {"parts": len(view), "open": sum(1 for v in view if v["open"]),
                       "covered_pct": round(100.0 * covered / chunks, 1) if chunks else 0.0,
                       "from_here": sum(r["chunks"] for r in accepted if r["source"] == cov.LOCAL),
                       "from_peers": sum(r["chunks"] for r in accepted if r["source"] != cov.LOCAL),
                       "leads": None, "left": None, "peers": 0}
                try:
                    from app import identity
                    own = identity.own()
                except Exception:   # noqa: BLE001 — the web may hold no key: the bounty line stays
                    own = None
                if own:
                    with closing(peers.connect()) as ncon:
                        ncon.execute("PRAGMA busy_timeout = 250")
                        live = cov.live_peers(codex, ncon, now=now, own_key=own,
                                              own_benchmarks=cov.own_benchmarks(root, collection.name, codex, own))
                    out["peers"] = len(live)
                    if live and out["open"]:
                        lead = contribute.leaders(codex, snap, mcon, live=live, now=now)
                        out["leads"] = sum(1 for k in lead.values() if k == own)
                        out["left"] = sum(1 for k in lead.values() if k is not None and k != own)
    except Exception:   # noqa: BLE001 — a card line, never a failed page
        out = None
    return out


@admin_router.get("/library/{name}/terms")
def collection_terms(name: str):
    """The source's terms text, for the acknowledgement modal."""
    from . import licensing
    collection = _collection_or_404(name)
    path = licensing.terms_path_for(collection)
    cls = licensing.license_class_for(collection)
    if path is None:
        return {"license_class": cls, "terms_text": None}
    return {"license_class": cls, "terms_text": path.read_text(encoding="utf-8")[:8000]}


@admin_router.post("/library/{name}/ack")
def collection_ack(name: str):
    """Every collection is run from its Codex, whose acknowledgement is
    state/ack.json, recorded by `louise hold collection ack` after it
    checks the terms against the Codex's pin (09 §9.13). This route once
    wrote `license_ack` into a TOML the Codex loader never reads and
    answered "ok" — the gate stayed shut while the page said it was open
    (verification pass). It now only says where the ack is recorded."""
    _collection_or_404(name)
    raise HTTPException(
        400, f"{name} is run from its Codex: record the acknowledgement with "
             f"`louise hold collection ack {name}` — it checks the terms "
             f"against the Codex's pin first")


class BundleExportBody(BaseModel):
    uids: list[str] = []
    limit: int = 100


@admin_router.post("/library/{name}/bundle/export")
def collection_bundle_export(name: str, body: BundleExportBody):
    """`bundles.export.export_bundle` (the retired `bundle export`), QUEUED FOR THE
    WORKER (202): a bundle is signed with the node's private key, and this
    process holds only the public half (app/identity.py; operator,
    2026-09-29). The worker builds it in the collection's export workspace
    (EXPORT_DIR, else beside its data — no /tmp assumptions); the page
    polls `GET /api/jobs/<id>` and then downloads it from the route below,
    which removes it. The refusals that need no work are answered here."""
    from fastapi.responses import JSONResponse
    from . import jobs
    from .bundles import export as bundle_export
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
    from . import jobs
    from .bundles import export as bundle_export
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
    from .bundles import importer as bundle_importer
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
            # second name for a file: app/file_copy.py)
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
    from, and the User-Agent it makes (app/fetch_identity.py)."""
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
        from . import model_pins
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
    from .acquire import seeding
    from . import node_state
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
    from .acquire import seeding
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
    from .acquire import seeding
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
    # node.sqlite: the worker reads it from the same place (app/node_state.py)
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
        "ADMIN_TOKEN": "(set)" if config.ADMIN_TOKEN else "(unset — admin routes locked)",
    }
    tier2 = [{
        "collection": c.name, "plugin": _plugin_label(c.plugin), "profile": c.profile,
        "embed_mode": c.embed_mode_default, "acquire_enabled": c.acquire_enabled,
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
        # each mode's own budget, where [modes] sets one (app/node_mode.py)
        **{f"modes.{m}": (f"run mode {node_mode.run_of(m, pc.modes)}; budget down "
                          f"{_rate(node_mode.budget(m, pc)['down'])}, up {_rate(node_mode.budget(m, pc)['up'])}")
           for m in node_mode.MODES},
        "transfer.workers": pc.transfer.workers,
        "transfer.per_endpoint": pc.transfer.per_endpoint,
        "transfer.segments_per_file": pc.transfer.segments_per_file,
        "ask.latency_budget_ms": pc.ask.latency_budget_ms,
        "ask.translate_share": f"{pc.ask.translate_share:.0%}",
        # the resolution the web's timer reads (app/idle_trim.py `timeout_s`)
        "web.idle_trim_s": _idle_trim_said(),
    }
    if pc.embed_defaults:
        # still parsed, so an older platform.toml loads — and said to be
        # ignored, so nobody believes it decides anything
        tier2_platform["encoder_defaults"] = (
            f"IGNORED ({', '.join(sorted(pc.embed_defaults))}): there is no default "
            f"encoder — a collection names its own in its file (operator, 2026-09-18)")

    # the node's overrides from THE resolution the worker uses
    # (app/node_state.py); scope is per-collection and stays in its manifest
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
    from . import idle_trim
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
    return [{"names": names, "url": url, "ok": _ping(url)} for url, names in endpoints.items()]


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
    from . import voice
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
    from . import model_pins, voice
    form = await request.form()
    got = {f: str(form.get(f, "")).strip() for f, _, _ in MODEL_FIELDS if f in form}
    now = {m["field"]: m["value"] for m in _node_models()}
    path = platform_config.platform_path()
    said: list[str] = []
    try:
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
    except (ValueError, *voice.LOAD_ERRORS) as e:
        return RedirectResponse(f"/admin/system?models_error={quote(str(e)[:300])}#sys-models", status_code=303)
    if said:
        model_pins.node_event("info", "models set from the System page: " + "; ".join(said))
    return RedirectResponse("/admin/system?models_saved=1#sys-models" if said else "/admin/system#sys-models",
                            status_code=303)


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
    from . import model_pins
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
    from . import model_pins, voice
    form = await request.form()
    try:
        now = platform_config.load().modes
    except Exception as e:   # noqa: BLE001 — a file that does not load is said, not rewritten
        return RedirectResponse(f"/admin/system?mode_error={quote(str(e)[:300])}#sys-mode", status_code=303)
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
    client = request.client.host if request.client else "?"
    try:
        if values:
            platform_config.set_keys(platform_config.platform_path(), "modes", values)
    except (ValueError, *voice.LOAD_ERRORS) as e:
        return RedirectResponse(f"/admin/system?mode_error={quote(str(e)[:300])}#sys-mode", status_code=303)
    if values:
        unset = {"embed_embedding": "each collection's own (unset)"}
        model_pins.node_event("info", "modes set from the System page: " + "; ".join(
            f"{k} → {v or unset.get(k, '[budget] (unset)')}" for k, v in values.items()))
    return RedirectResponse("/admin/system?mode_saved=1#sys-mode" if values else "/admin/system#sys-mode",
                            status_code=303)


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
    from app import model_pins
    try:
        return model_pins.status()
    except Exception:   # noqa: BLE001 — the page shows the rest
        return {"pins": [], "stuck": [], "failures": {"count": 0, "recent": []},
                "shown": model_pins.shown({})}


@admin_router.post("/system/pins/clear-failures")
def system_pins_clear_failures():
    """The Model pins card's failures set aside (app/model_pins.py
    `clear_failures`; kept in the record), and back to the page."""
    from app import model_pins
    n = model_pins.clear_failures()
    model_pins.node_event("info", f"model pins: {n} failure(s) cleared from the System page "
                                  f"(kept in state/model-pins.json)")
    return RedirectResponse("/admin/system#sys-pins", status_code=303)


def _users_listing() -> list[dict] | None:
    from app import users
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
    from . import platform_config
    try:
        return dict(platform_config.load().translate.reading)
    except Exception:   # noqa: BLE001 — the panel shows what it can
        return {}


def _speech_models() -> dict[str, str]:
    """`[speech]`'s models by use, for the GPU panel (app/voice.py)."""
    from . import voice
    s = voice.settings_or_none()
    return {use: m for use, m in (("speech to text", s.stt_model), ("voice activity", s.vad_model),
                                  ("speech", s.tts_model)) if m}


@admin_router.get("/system/gpu", response_class=HTMLResponse)
def system_gpu_fragment(request: Request):
    # asked of the probe over HTTP, bounded (app/gpu.py): this process never
    # reads /proc — only the gpu-probe container may see the host's processes
    # — and each LocalAI Louise points at, for the breakdown by model: Louise's
    # or the operator's (app/gpu_models.py)
    from . import gpu_models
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
        from . import model_evict
        floor = model_evict.rule()[1]
    except Exception:   # noqa: BLE001 — the bar without its floor
        floor = None
    return TEMPLATES.TemplateResponse(request, "_fragments/gpu.html",
                                       probed
                                       | {"governor": gpu.governor_shown(probed.get("devices")),
                                          "cards": cards,
                                          "paging": lambda d: gpu.paging(d, host, floor),
                                          "models": models, "model_bar": gpu_models.bar,
                                          "process_name": lambda p: gpu_models.process_name(
                                              p, models.get("rows"))})
