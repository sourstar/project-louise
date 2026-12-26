"""Web process — dashboard UI, control plane, stats, and the RAG API.

The /v1/chat/completions endpoint is OpenAI-compatible so Open WebUI can use
this app as a model provider ("louise-rag").

/api/search and /v1/chat/completions federate across collections (P0.5,
app/ask/retrieval.py::federated_search) via an optional `collections` request
field (None = all enabled). Book-management endpoints (books/*, reindex,
summary, /api/stats) stay scoped to collections.default_collection() — not
part of P0.5's deliverables, which are search-time only. Every endpoint here
keeps its pre-refactor int `book_id` request/response shape (native_id),
translating to/from the manifest's internal `uid` inside each handler.

P0.6 adds server-rendered Ask/Library/Network/System pages (app/surfaces/web.py,
mounted below) over the same manifest tables and, for Library's grow
action, the same app/acquire/engine.py functions `louise hold records fetch` calls. Mutating
endpoints here (control/scope/discover/reset/reindex/POST-summary) are
gated by app.ask.auth.require_admin (a single ADMIN_TOKEN, header or cookie);
read/query endpoints (status/stats/events/books/search/chat) stay open —
"Ask is LAN-open read-only" (architecture-v2.md §15).
"""
import contextvars
from typing import Literal
import dataclasses
import json
import queue
import sys
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import (HTMLResponse, RedirectResponse, Response, StreamingResponse,
                               JSONResponse)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from .. import APP_DIR
from ..ask import auth, cancel, query_service
from ..engines import collections as collections_mod
from . import web
from ..node import collection_card
from ..store import config, db, fts
from ..engines import discovery, llm, embeddings, spaces
from ..ask import retrieval, summarize
from ..ask import citations, condense, plain_chat, speech
from ..engines import idle_trim
from ..store import node_state

STATIC = APP_DIR / "static"

#: seconds one thread may hold the web process before it leaves by itself
#: (LOUISE_DEADMAN_S overrides it, as the worker's)
WEB_DEADMAN_S = 120.0


@asynccontextmanager
async def lifespan(app: FastAPI):
    from ..format import fdlimit
    from ..ask import viewing
    fdlimit.raise_soft()                 # the soft open-files limit to the hard one (app/format/fdlimit.py)
    # THIS PROCESS ANSWERS READERS (07 §7.8 `hidden`, app/ask/viewing.py): outside a
    # request nobody is looking — however uvicorn was started (app/surfaces/web_main.py
    # says it too, before the app loads)
    viewing.serve_readers()
    # THE WEB'S MEMORY (operator, 2026-11-22: "less than 1GB"): one Lance
    # Session for the process, before any table is opened, and its freed heap
    # given back after a while without a question (app/engines/idle_trim.py; platform.toml [web] idle_trim_s)
    embeddings.use_web_caches()
    idle_trim.start()
    # a web process one thread holds leaves by itself (app/format/deadman.py): a
    # question's text goes through every citation resolver in this process.
    # Two minutes here: nothing it does holds the GIL in one call for seconds
    from ..format import deadman
    deadman.arm(default=WEB_DEADMAN_S, who="the web")
    try:
        # PER-COLLECTION (invariant 1): one collection whose space does not
        # match is not served, and the node keeps the rest. The web process
        # exiting over it took every other collection offline too.
        from ..ask import query_service
        for collection, reason in query_service.refuse_at_start(collections_mod.load_all()):
            print(f"NOT SERVED: {collection.name}: {reason}", file=sys.stderr)
    except spaces.BootValidationError as e:
        # chunking config — node-wide, no per-collection answer exists
        print(f"BOOT VALIDATION FAILED: {e}", file=sys.stderr)
        sys.exit(1)
    # the question path's models, loaded in the background (app/ask/warmup.py;
    # operator, 2026-10-27): the first question after a restart waited ~65 s
    from ..ask import warmup
    warmup.start()
    # the pages' counts, counted once at the start (app/surfaces/web.py `prewarm_counts`):
    # the first Library view after a restart paid them, one collection after
    # another (21.9 s on 9201abe). The document counts serve their stored
    # row and recount only past its own interval; the languages have no
    # stored row, so they are NOT counted at every boot — a GROUP BY over
    # every document of every manifest — but at /api/stats' first view
    from . import web as _web
    _web.start_prewarm()
    # the phrases that cover a spoken question's wait, made AHEAD for every
    # language at idle (app/ask/fillers.py `ahead`; operator, 2026-11-27)
    from ..ask import fillers
    fillers.start_ahead()
    # the question's own model lines (unloaded before / after the search,
    # loading ahead) into the node's event log, as the worker's are — where
    # an admin's query trace reads them (app/ask/query_trace.py)
    from ..engines import model_pins
    from ..ask import question_card
    question_card.set_log(model_pins.node_event)
    # A VOICEPRINT OUTLIVES NO ACCOUNT (docs/notes/speechbrain-stt-and-speaker-id.md
    # §3.3 item 4): those whose account is gone, deleted, the account's name said
    from ..ask import users as _users
    try:
        _users.sweep_voiceprints()
    except OSError as e:
        print(f"the voiceprints were not swept ({type(e).__name__})", file=sys.stderr)
    yield

app = FastAPI(title="louise-rag", lifespan=lifespan)
# who is asking, on every request; Ask closed to nobody-in-particular once a
# user exists (07 §7.4, amended 2026-10-22; app/ask/users.py)
app.add_middleware(auth.ViewerGate)
# every request notes the time, for the idle trim (app/engines/idle_trim.py)
app.add_middleware(idle_trim.IdleClock)
# while a gate measures an engine, Ask's questions wait and every page stays up
# (operator, 2026-12-06: "B it is better for any user trying to connect"; app/ask/ask_hold.py)
from ..ask import ask_hold  # noqa: E402
app.add_middleware(ask_hold.AskHold)
# the requests of a reader who records them, timed as they waited: outermost
# (docs/notes/client-interfaces.md §5; app/ask/debug_log.py)
from ..ask import debug_log  # noqa: E402
app.add_middleware(debug_log.Recorder, home=web.debug_home)

def _con():
    # one connection per request keeps things simple; SQLite WAL handles it.
    # A manifest that cannot be opened is said — 503 and why — never a 500
    c = _collection()
    try:
        return db.connect(c)
    except db.NoManifest:
        raise                # being made: 409 and why (`_no_manifest_yet`), not a fault of the file
    except Exception as e:  # noqa: BLE001 — sorted: a lock is raised as before
        why = db.unreadable(e)
        if why is None:
            raise
        raise HTTPException(503, f"{c.name}: {why}") from None


def _log_con():
    """state/node.sqlite, where the query log lives (`db.control`; operator,
    2026-11-28, choice A), whoever asks. Shared: an async route opens it and
    the threadpool writes it, an answer's stream writes it from whichever
    thread runs each iteration — one at a time, never two at once (the
    answer's pump thread reads the model, never this)."""
    return db.control(shared=True)


def _collection():
    """The default collection (`collections.default_collection`), as the
    viewer being answered may see it: to a reader who is not an admin, never
    a hidden one (07 §7.8 `hidden`) nor a deposit one (07 §7.4) — the first
    collection they may see instead; 404 where there is none."""
    from fastapi import HTTPException
    from ..ask import viewing
    c = collections_mod.default_collection()
    if viewing.sees_all(viewing.current()) or not (collections_mod.is_private(c)
                                                   or collections_mod.hidden_here(c)):
        return c
    shown = collections_mod.load_public()
    if not shown:
        raise HTTPException(404, "no collection is served here")
    return shown[0]

def _uid(book_id: int) -> str:
    return f"{_collection().plugin}:{book_id}"

def _display_id(doc_uid: str | None):
    if not doc_uid:
        return None
    _, _, native = doc_uid.partition(":")
    try:
        return int(native)
    except ValueError:
        return native

# collection-resolution + search-running helpers live in query_service.py so
# app/surfaces/web.py (the server-rendered Ask/Library/Network/System pages) can share
# them without importing this module (this module mounts web.py's routers,
# so the reverse import would be circular).
_resolve_collections = query_service.resolve_collections
_run_search = query_service.run_search
_source_qualified_ids = query_service.source_qualified_ids

app.include_router(web.ask_router)
app.include_router(web.admin_router)
# 07 §7.4: LocalAGI's knowledge-base routes, the second protocol alias
from . import localagi  # noqa: E402
app.include_router(localagi.router)
from ..share import api as share_api  # noqa: E402
app.include_router(share_api.router)      # the peer messages of 09 §9.9
from ..ask import api as ask_api  # noqa: E402
app.include_router(ask_api.router)        # `ask` over HTTP and the MCP server (07 §7.4; 05 §5.4)
from . import openai_stores  # noqa: E402
app.include_router(openai_stores.router)   # OpenAI's vector stores and files (07 §7.4, 2026-10-22)


@app.get("/.well-known/louise-certifier.json")
def certifier_anchor():
    """09 §9.11's anchor document for THIS node as a certifier: its key,
    valid from `[certifier] valid_from` (07 §7.8), never revoked here —
    a revocation is the operator's act, written into the platform file —
    and the collections held whose Codex names this key as certifier.
    Served where a domain the operator controls fronts the node with TLS
    (the domain's chain is the anchor; 03 §3.7); open, nothing secret."""
    from ..store import identity, platform_config
    try:
        own = identity.own()
    except Exception:   # noqa: BLE001 — a node without a key certifies nothing
        own = None
    if not own:
        raise HTTPException(404, "this node has no key, so it is nobody's certifier")
    cfg = getattr(platform_config.load(), "certifier", None)
    valid_from = getattr(cfg, "valid_from", None) or "1970-01-01T00:00:00Z"
    revoked_at = getattr(cfg, "revoked_at", None)
    certified = []
    # `skip_unreadable` answers `(served, [(name, reason)…])` — the worker's
    # shape; iterating the pair listed nothing (found live 2026-10-07)
    served, _refused = collections_mod.load_all(skip_unreadable=True)
    # a LOCKED collection is still certified here: a peer whose anchor stops
    # listing it judges it MISMATCH and opens it (app/hold/anchor.py) — a lock
    # keeps a collection as it is, it withdraws no certification
    for c in [*served, *collections_mod.load_locked()]:
        codex = getattr(c, "codex", None)
        cert = getattr(codex, "certifier", None) if codex is not None else None
        if cert is not None and getattr(codex, "publication", "open") == "certified" and cert.key == own:
            certified.append(codex.collection_id)
    doc = {"kind": "louise-certifier", "version": 1,
           "keys": [{"key": own, "valid_from": valid_from, "revoked_at": revoked_at}],
           "collections": sorted(certified)}
    return Response(json.dumps(doc, sort_keys=True, separators=(",", ":")), media_type="application/json")


@app.get("/.well-known/louise-pointer/{collection_hex}.json")
def certifier_pointer(collection_hex: str):
    """09 §9.11: the certifier's signed pointer to its current certified
    snapshot, served where a certifier's domain publishes it — this node
    is that domain's origin when the operator fronts it with one. Open,
    like every `ask` route: it carries nothing secret (07 §7.4)."""
    from ..hold import certify, shard as shard_mod
    if not collection_hex.isalnum() or len(collection_hex) != 64:
        raise HTTPException(404, "no pointer")
    root = collections_mod.louise_root() / "collections"
    served, _refused = collections_mod.load_all(skip_unreadable=True)
    for c in [*served, *collections_mod.load_locked()]:    # locked: still certified, as above
        codex = getattr(c, "codex", None)
        if codex is None or shard_mod._hex(codex.collection_id) != collection_hex:
            continue
        p = certify.pointer_path(root, c.name, codex)
        if p.is_file():
            return Response(p.read_bytes(), media_type="application/json")
    raise HTTPException(404, "no pointer")
# index.html was fully self-contained (inline CSS/JS, no asset requests) so
# no static mount existed before P0.6 — the new pages need admin.css and the
# vendored htmx.min.js served for real.
app.mount("/static", StaticFiles(directory=STATIC), name="static")

# ---------------- UI ----------------

@app.get("/")
def index():
    """The legacy self-contained dashboard used to live here; it's retired —
    the stopped gutenberg-rag app keeps its own copy. Ask is the platform's
    front door."""
    return RedirectResponse("/ask")


@app.exception_handler(StarletteHTTPException)
async def _unauthenticated_page_to_login(request: Request, exc: StarletteHTTPException):
    """A browser hitting an admin PAGE without a token gets the login page
    (with a return path), not a bare 401. Only plain page navigation is
    redirected: JSON/API clients (no text/html Accept) and htmx fragment
    polling (HX-Request) still get the honest 401, so nothing programmatic
    ever sees a 303 masquerading as auth failure."""
    if (exc.status_code == 401 and request.method == "GET"
            and "text/html" in request.headers.get("accept", "")
            and "hx-request" not in request.headers):
        return RedirectResponse(
            f"/admin/login?next={quote(request.url.path)}", status_code=303)
    return await http_exception_handler(request, exc)

@app.exception_handler(db.NoManifest)
async def _no_manifest_yet(request: Request, exc: db.NoManifest):
    """A collection with no manifest yet, asked by a route of this process,
    which makes none (`db.never_make_manifests`, München 2026-12-16): 409 and
    why — being made, or not yet held by the worker — never a 500."""
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.get("/version")
def version():
    """What the node runs, for a client that must tell when it changed under
    it (07 §7.4): the platform image. Open, as LocalAI's."""
    from ..hold import equivalence
    return {"version": equivalence.running_image()}


@app.get("/healthz")
def healthz():
    return {"ok": True}

# ---------------- status & stats ----------------

def _node_mode_now() -> str:
    """embed, query or custom (app/store/node_mode.py), for the status answer."""
    from ..store import node_mode
    return node_mode.current()


@app.get("/api/status")
def status():
    try:
        con = _con()
    except HTTPException as e:
        if e.status_code != 503:
            raise
        # the node's own state, without the default collection's numbers
        return {"worker_state": node_state.worker_state(), "mode": _node_mode_now(),
                "unreadable": e.detail}
    scope = db.get_scope(con)
    # ONE STATUS (2026-11-07): the counts are the Library card's — the one
    # scan (app/hold/status.py `full_scan_sql`), cached with its TTL and stored
    # row, the same numbers the card shows — where this route ran its own
    # SQL, a full scan on every request (56 s on pubmed). The shape is as it
    # was; `errors` is blocked plus unindexable (status `api_counts`).
    from ..hold import status as status_mod
    counts, _age = collection_card.document_counts_now(_collection())
    queue = con.execute("SELECT COUNT(*) c FROM embed_queue").fetchone()["c"]
    return {
        "worker_state": node_state.worker_state(),
        "mode": _node_mode_now(),
        "scope": scope,
        "counts": status_mod.api_counts(counts),
        "embed_queue": queue,
        "vectors": _safe_vectors(),
        "config": {
            "chat_model": config.CHAT_MODEL,
            "chunk_tokens": config.CHUNK_TOKENS,
            "versions": {"chunk": config.CHUNK_VERSION, "fts": config.FTS_VERSION,
                         "embed": config.EMBED_VERSION},
        },
    }

def _safe_vectors():
    try:
        return embeddings.stats(_collection())["vectors"]      # the reader's default (07 §7.8 `hidden`)
    except Exception:
        return 0

#: /api/stats's languages, by manifest path: (when, rows). München's py-spy,
#: 2026-11-29: the GROUP BY over every document was ~6.5 s of the route's
#: 8.1 s (22.8 s under load), on every request. Served from here, refreshed
#: behind once older than this; counted inline only the first time
_STATS_LANGS_TTL_S = 300.0
_stats_langs: dict[str, tuple[float, list]] = {}
_stats_langs_running: set[str] = set()
_stats_langs_took: dict[str, float] = {}
_stats_langs_lock = threading.Lock()
_LANGS_SQL = """
        SELECT COALESCE(lang,'?') lang, COUNT(*) books,
          SUM(fts_done) fts_done, SUM(embed_done=1) embed_done,
          SUM(tokens) tokens
        FROM documents WHERE in_scope=1 GROUP BY lang ORDER BY books DESC LIMIT 30"""


_langs_cold: dict[str, threading.Lock] = {}


def _langs_cold_lock(key: str) -> threading.Lock:
    with _stats_langs_lock:
        return _langs_cold.setdefault(key, threading.Lock())


def _langs_of(collection) -> list:
    key = str(collection.manifest_path)

    def count() -> list:
        t0 = time.time()
        con = db.connect(collection)
        try:
            rows = [dict(r) for r in con.execute(_LANGS_SQL)]
        finally:
            con.close()
        _stats_langs_took[key] = time.time() - t0
        _stats_langs[key] = (time.time(), rows)
        return rows
    hit = _stats_langs.get(key)
    if hit is None:
        # ONE COLD COUNT A COLLECTION: a request while the start's prewarm
        # (app/surfaces/web.py `prewarm_counts`) counts the same manifest waits for it
        # and reads its rows, never a second GROUP BY beside the first
        with _langs_cold_lock(key):
            hit = _stats_langs.get(key)
            return hit[1] if hit is not None else count()
    # a GROUP BY over every document: counted at most a tenth of the time,
    # as the Library's counts are (collection_card._COUNTS_MAX_DUTY)
    if time.time() - hit[0] >= max(_STATS_LANGS_TTL_S, (_stats_langs_took.get(key) or 0.0) / 0.1):
        with _stats_langs_lock:
            run = key not in _stats_langs_running
            _stats_langs_running.add(key)
        if run:
            def behind() -> None:
                try:
                    count()
                except Exception:   # noqa: BLE001 — the last figures stay; the next request tries again
                    pass
                finally:
                    with _stats_langs_lock:
                        _stats_langs_running.discard(key)
            threading.Thread(target=behind, name=f"stats-langs:{collection.name}", daemon=True).start()
    return hit[1]


@app.get("/api/stats")
def stats():
    con = _con()
    collection = _collection()
    langs = _langs_of(collection)
    log = _log_con()                    # the query log is the node's (state/node.sqlite)
    usage = log.execute("""
        SELECT COUNT(*) queries, AVG(total_ms) avg_ms,
          SUM(CASE WHEN ts > strftime('%s','now')-86400 THEN 1 ELSE 0 END) last24h
        FROM query_log""").fetchone()
    recent = [dict(r) for r in log.execute(
        "SELECT ts,endpoint,query,mode,total_ms,n_results FROM query_log "
        "ORDER BY ts DESC, id DESC LIMIT 15")]
    def du(path):
        try:
            return sum(f.stat().st_size for f in Path(path).rglob("*") if f.is_file())
        except Exception:
            return 0
    return {"languages": langs,
            "usage": {k: usage[k] or 0 for k in usage.keys()},
            "recent_queries": recent,
            "disk": {"fts": du(collection.fts_dir), "vectors": du(collection.lance_dir),
                     "manifest": du(collection.manifest_path) or
                                 (collection.manifest_path.stat().st_size
                                  if collection.manifest_path.exists() else 0)}}

@app.get("/api/events")
def events(after: int = 0, limit: int = 60):
    con = _con()
    rows = []
    # a line naming a collection hidden from this reader is not theirs to read
    # (07 §7.8 `hidden`): every log line names its collection
    hidden = collections_mod.hidden_names_here()
    for r in con.execute(
            "SELECT * FROM events WHERE id>? ORDER BY id DESC LIMIT ?", (after, limit)):
        d = dict(r)
        if hidden and any(n in str(d.get("message") or "") for n in hidden):
            continue
        d["book_id"] = _display_id(d.pop("doc_uid", None))
        rows.append(d)
    return {"events": rows}

# ---------------- control ----------------

class ControlBody(BaseModel):
    state: str

class HoldCreateBody(BaseModel):
    plugin: str
    # the recipe TOML's text, or the table itself; absent: the node's own
    # recipe for the plugin (`collections.recipe_path`; RULE 2, 2026-10-25)
    recipe: str | dict | None = None
    space_from: str | None = None
    platform_image: str | None = None
    # this node's endpoint for it; absent: the node decides it from the
    # recipe's weights (`suggest_encoder`; RULE 2, 2026-10-25)
    encoder: str | None = None
    # a bi-encoder's query side (MedCPT): its endpoint. The Codex pins its
    # reference vectors too (09 §9.12), so `create` embeds the set with it
    query_encoder: str | None = None
    # the rest of the file's [encoder] (07 §7.8, amended 2026-10-09): the
    # wire, and each side's model — required where its URL names none
    api: str | None = None
    embed_model: str | None = None
    query_model: str | None = None
    name: str | None = None      # the local name; default: the plugin's (07 §7.8)
    # what the file takes and spends (07 §7.8): absent, the node decides —
    # for a create from the node's own recipe, every slice and "on-demand"
    # (DEFAULT_EMBED_MODE), as the Library's take holds the whole of what it
    # takes; for a create from a recipe given here, what the command writes
    # (no slice, embed off), as before
    slices: str | list[str] | None = None
    embed: str | None = None


def _plain_create_refusal(plugin: str) -> str:
    path = collections_mod.recipe_path(plugin)
    return (f"this node has no recipe for {plugin}: a new {plugin} collection's encoder, work "
            f"budget and description are its creator's choices, made once — on the command line "
            f"(`louise hold collection create {plugin} --recipe FILE`) or by saving the recipe as "
            f"{path} — after which the Library creates one from a name alone. A {plugin} "
            f"collection a peer offers is taken from \"Offered by peers\" with no recipe at all")


@app.post("/api/hold/collection/create", dependencies=[Depends(auth.require_admin)])
def hold_collection_create(body: HoldCreateBody):
    """`louise hold collection create` as one route (07 §7.4): the body's
    keys are the command's flags, and a refusal (exit 2) answers 409. It
    writes the Codex and the collection file (07 §7.8) — what the Library's
    *new collection* is now (07 §7.6), in place of the form that wrote a
    file naming no Codex.

    QUEUED FOR THE WORKER, 202 (operator, 2026-09-29). Creating signs the
    calibration member with the node's private key, and this process holds
    only the public half (app/store/identity.py). The refusals that need no work
    are answered here, at once; the rest is the job's, read at
    `GET /api/jobs/<id>` (app/node/jobs.py)."""
    import tomllib
    from ..node import jobs
    from ..node import node_create
    from app.hold import held_file
    from ..hold.codex import CodexError
    if body.plugin not in collections_mod.PLUGIN_REGISTRY:
        raise HTTPException(409, f"unknown plugin: {body.plugin!r}")
    # PLUG AND PLAY (RULE 2, amended 2026-10-25): the Library names a plugin
    # and a local name; the recipe is the node's own for that plugin
    recipe_text = body.recipe
    from_node = recipe_text is None
    if from_node:
        path = collections_mod.recipe_path(body.plugin)
        if not path.is_file():
            raise HTTPException(409, _plain_create_refusal(body.plugin))
        recipe_text = path.read_text(encoding="utf-8")
    try:
        recipe = (tomllib.loads(recipe_text) if isinstance(recipe_text, str)
                  else dict(recipe_text))
    except tomllib.TOMLDecodeError as e:
        raise HTTPException(409, f"the recipe is not TOML: {e}") from None
    encoder, query_encoder = body.encoder, body.query_encoder
    api, embed_model, query_model = body.api, body.embed_model, body.query_model
    decided = ""
    try:
        node_create.preflight_create(recipe, body.platform_image)
        # THE DEFAULT ENCODER (02 §2.4, amended 2026-11-29) is `new`'s, which
        # measures its tolerance: refused at once, naming it, nothing queued
        from ..hold import default_space
        default_space.refuse_create(recipe, space_from=body.space_from)
        if not encoder:
            # the node decides the encoder from the recipe's weights — the
            # space of `space_from` where one is named — and refuses, in
            # plain words, where nothing it runs loads them: a Codex holds
            # reference vectors only its own encoder computes (06 §6.6)
            space = recipe.get("space")
            if body.space_from:
                from ..hold import collection as col
                space = col.read(node_create._default_root(), body.space_from).space
            from ..engines import encoder_resolve
            if not encoder_resolve.space_weights(space)[0]:
                raise CodexError("the recipe names no space.encoder.weights, and a collection's "
                                 "encoder is found by its weights: a recipe carries its [space] "
                                 "(06 §6.6), or --space-from names a held collection's")
            s = suggest_encoder(None, space=space)
            if not s["resolved"]:
                raise CodexError(
                    f"{s['missing'] or 'the node could not decide the encoder'}. A new collection's "
                    f"description holds reference vectors only its own encoder computes (06 §6.6), "
                    f"so nothing was created; once the model is there, create it again — or name "
                    f"one by hand on the command line: --encoder URL --embed-model M")
            encoder, api = s["url"], s["api"]
            embed_model, query_model = s["embed_model"], s["query_model"]
            if encoder_resolve.has_query_encoder(space):
                query_encoder = encoder
            decided = s["note"]
        # the file's api and model keys (07 §7.8, amended 2026-10-09), refused
        # at once: an endpoint naming no model, with no key naming it, is a
        # refusal that needs no work — and never answered with the label
        held_file.check_api(api)
        held_file.model_keys(encoder, query_encoder, embed_model=embed_model,
                          query_model=query_model)
        slices = body.slices if body.slices is not None else ("all" if from_node else [])
        if isinstance(slices, str) and slices != "all":
            raise CodexError('slices is "all" or a list of slice names')
        embed = held_file.check_embed_mode(body.embed or ("on-demand" if from_node else "off"))
    except CodexError as e:
        raise HTTPException(409, str(e)) from None
    cli = (f"louise hold collection create {body.plugin} --recipe "
           f"{collections_mod.recipe_path(body.plugin) if from_node else 'FILE'} --encoder {encoder}")
    if query_encoder:
        cli += f" --query-encoder {query_encoder}"
    for flag, value in (("--api", api), ("--embed-model", embed_model),
                        ("--query-model", query_model)):
        if value:
            cli += f" {flag} {value}"
    if body.space_from:
        cli += f" --space-from {body.space_from}"
    if body.name:
        cli += f" --name {body.name}"
    job_id = jobs.submit(jobs.CREATE, {
        # the text as sent: a TOML date is not JSON, and the job parses it
        "plugin": body.plugin, "recipe": recipe_text, "space_from": body.space_from,
        "platform_image": body.platform_image, "encoder": encoder,
        "query_encoder": query_encoder, "api": api,
        "embed_model": embed_model, "query_model": query_model,
        "name": body.name, "cli": cli, "slices": slices, "embed": embed})
    return JSONResponse(status_code=202, content={**jobs.view(jobs.get(job_id)),
                                                  "decided": decided, "slices": slices,
                                                  "embed": embed})


#: an uploaded claims file is held here until the worker's job reads it
CLAIMS_UPLOADS = "claims-uploads"
#: 09 §9.5 claims are one JSON object a line; a file beyond this is not a
#: claims file but a mistake, and the web process does not buffer it
CLAIMS_MAX_BYTES = 256 * 1024 * 1024


@app.post("/api/hold/collection/create-annotations", dependencies=[Depends(auth.require_admin)])
async def hold_collection_create_annotations(
        request: Request, name: str = "", annotates: str = "", from_snapshot: str = "",
        title: str = "", summary: str = "", annotator: str = "", snapshot: str = "",
        platform_image: str = "", dry_run: bool = False, container: str = "jsonl"):
    """`louise hold collection create annotations` as one route (07 §7.4;
    02 §2.10), the Library's *new collection* of the annotations type
    (2026-10-19). The flags are QUERY parameters and the claims file is the
    RAW request body (`application/x-ndjson`) — no multipart, which would
    need python-multipart, a dependency the platform does not carry (the
    bundle import route is built the same way). `dry_run` is `--dry-run`:
    the claims checked against the target snapshot and counted, nothing
    written, answered at once. Otherwise the same check runs first — a
    refusal is a 409 that names its rule and queues nothing — and the
    create is QUEUED for the worker, 202, which holds the key that signs
    the first snapshot (app/node/jobs.py); the uploaded file waits under the
    node's state until the job has read it."""
    import secrets
    from ..node import jobs
    from ..node import node_create
    from ..hold import annotations as ann
    from ..hold.codex import CodexError
    name, annotates, from_snapshot = name.strip(), annotates.strip(), from_snapshot.strip()
    title, summary, annotator, snapshot = title.strip(), summary.strip(), annotator.strip(), snapshot.strip()
    # PLUG AND PLAY (RULE 2, amended 2026-10-25): the name and the claims
    # file are the user's; the targets are the collections the claims' uids
    # name, each from its newest held snapshot, the title and summary are
    # derived and the annotator is the claims' contributor — all decided by
    # the node (`annotations.resolve_targets`), the flags still taken
    if not dry_run and not name:
        raise HTTPException(409, "create annotations takes a name: the new collection's local name "
                                 "(02 §2.10)")
    # the body, bounded as it streams: a claims file is one JSON object a
    # line, and one beyond this is a mistake the web process does not buffer
    parts, received = [], 0
    async for chunk in request.stream():
        received += len(chunk)
        if received > CLAIMS_MAX_BYTES:
            raise HTTPException(413, f"the claims file is over {CLAIMS_MAX_BYTES // (1024 * 1024)} MB")
        parts.append(chunk)
    data = b"".join(parts)
    if not data.strip():
        raise HTTPException(409, "the claims file is the request body, and it is empty (09 §9.5: one "
                                 "JSON claim per line)")
    root = node_create._default_root()
    try:
        # several targets: comma-separated, one snapshot per target (02 §2.10, 2026-10-20);
        # none named: decided from the claims (RULE 2)
        targets = await run_in_threadpool(ann.resolve_targets, root, data, annotates or None,
                                          from_snapshot or None)
        annotates = ",".join(t for t, _ in targets)
        from_snapshot = ",".join(s for _, s in targets)
        if not dry_run:
            node_create.preflight_create({}, platform_image or None)
            from ..hold import collection as hold_col
            hold_col.check_name(name)
            if collections_mod.config_toml_path(name).exists() or hold_col.dir_of(root, name).exists():
                raise CodexError(f"a collection named {name!r} is already held: a name holds one "
                                 f"collection for its life (07 §7.8)")
        preview = await run_in_threadpool(
            ann.preview, root, targets=targets, container=container.strip() or "jsonl",
            claims=data, annotator=annotator or None)
    except (ann.AnnotationsError, CodexError, ValueError, FileNotFoundError) as e:
        raise HTTPException(409, str(e)) from None
    cli = (f"louise hold collection create annotations --annotates {annotates} "
           f"--from-snapshot {from_snapshot} --claims FILE --name {name or '<name>'}")
    for flag, value in (("--title", title), ("--summary", summary), ("--annotator", annotator),
                        ("--snapshot", snapshot), ("--container", container if container != "jsonl" else "")):
        if value:
            cli += f" {flag} {value!r}"
    if dry_run:
        return {**preview, "cli": cli + " --dry-run"}
    uploads = config.louise_root() / "state" / CLAIMS_UPLOADS
    uploads.mkdir(parents=True, exist_ok=True)
    saved = uploads / f"{name}-{secrets.token_hex(6)}.jsonl"
    saved.write_bytes(data)
    job_id = jobs.submit(jobs.CREATE_ANNOTATIONS, {
        "name": name, "annotates": annotates, "from_snapshot": from_snapshot,
        "container": container.strip() or "jsonl",
        "title": title, "summary": summary, "annotator": annotator,
        "snapshot": snapshot, "platform_image": platform_image or None,
        "claims_path": str(saved), "cli": cli})
    return JSONResponse(status_code=202, content={**jobs.view(jobs.get(job_id)), "preview": preview})


@app.post("/api/hold/annotations/{name}/update", dependencies=[Depends(auth.require_admin)])
async def hold_annotations_update(name: str, request: Request, dry_run: bool = False):
    """`louise hold annotations update <name>` as one route (07 §7.4; 02
    §2.10; operator, 2026-10-23: annotations are updated, not replaced). The
    body is the new claims file (`application/x-ndjson`), the whole claim
    set from now on; an EMPTY body re-checks the claims held against the
    targets' newest snapshots. The same check runs first and answers at
    once — `dry_run` stops there; a refusal is a 409 naming its rule and
    queues nothing. Otherwise the update is QUEUED for the worker, 202,
    which holds the key that signs the next snapshot (app/node/jobs.py)."""
    import secrets
    from ..node import jobs
    from ..node import node_create
    from ..hold import annotations as ann
    from ..hold.codex import CodexError
    parts, received = [], 0
    async for chunk in request.stream():
        received += len(chunk)
        if received > CLAIMS_MAX_BYTES:
            raise HTTPException(413, f"the claims file is over {CLAIMS_MAX_BYTES // (1024 * 1024)} MB")
        parts.append(chunk)
    data = b"".join(parts)
    claims = data if data.strip() else None
    root = node_create._default_root()
    try:
        preview = await run_in_threadpool(ann.update, root, name, claims=claims, dry_run=True, log=lambda m: None)
    except (ann.AnnotationsError, CodexError, ValueError, FileNotFoundError) as e:
        raise HTTPException(409, str(e)) from None
    cli = f"louise hold annotations update {name}" + (" --claims FILE" if claims is not None else "")
    view = {**preview.to_dict(), "cli": cli + (" --dry-run" if dry_run else "")}
    if dry_run:
        return view
    if not (preview.added or preview.changed or preview.tombstoned):
        return JSONResponse(status_code=200, content={**view, "why": f"nothing to update: the claims and the "
                                                                    f"records they name are as {preview.previous_id} "
                                                                    f"holds them"})
    saved = None
    if claims is not None:
        uploads = config.louise_root() / "state" / CLAIMS_UPLOADS
        uploads.mkdir(parents=True, exist_ok=True)
        saved = uploads / f"{name}-update-{secrets.token_hex(6)}.jsonl"
        saved.write_bytes(claims)
    job_id = jobs.submit(jobs.UPDATE_ANNOTATIONS, {"name": name, "claims_path": str(saved) if saved else None,
                                                   "cli": cli})
    return JSONResponse(status_code=202, content={**jobs.view(jobs.get(job_id)), "preview": view})


@app.get("/api/refs", dependencies=[Depends(auth.require_admin)])
def refs_listing():
    """THE REFERENCE SOURCES (operator, 2026-11-30: "List them as well";
    docs/notes/library-references.md): one row per registered source, what
    the Library shows (07 §7.4: the page and the API give the same list).
    Reads the registry and refs.db's `ref_meta` only, read only: no count, no
    scan of a source's tables."""
    from ..refs import listing as refs_listing_mod
    return refs_listing_mod.listing()


@app.get("/api/node/show", dependencies=[Depends(auth.require_admin)])
def node_show_route(part: Literal["system"] | None = None):
    """07 §7.3's `node show` over HTTP (07 §7.4): the mode and overrides in
    force, each collection's state and stage, the last round, the jobs — and
    what the System page shows beside them, under `system`. `part=system`:
    that alone, for the page: the rest counts every collection's waiting work
    (3 to 4 s of the node's 13 collections on 2026-12-26, `system` 0.1 to 0.2 s)."""
    if part == "system":
        return {"system": web.system_shown()}
    from ..node import node_show
    return {**node_show.show(), "system": web.system_shown()}


@app.get("/api/share/offer/show", dependencies=[Depends(auth.require_admin)])
def share_offer_show():
    """`louise share offer` (07 §7.3; 04 §4.2): the collections neighbours
    announce that this node does not hold, with who serves each."""
    from ..share import offer
    return {"offered": offer.offered_for_node()}


def _models_at(url: str, timeout: float = 3.0) -> list[str]:
    """The model names the node's model container serves (`GET /v1/models`,
    the OpenAI shape LocalAI and VeGa answer); [] when it does not answer —
    then the name is typed, as before."""
    import httpx
    try:
        r = httpx.get(f"{url.rstrip('/')}/v1/models", timeout=timeout)
        r.raise_for_status()
        data = r.json().get("data") or []
        return sorted({str(m.get("id")) for m in data if isinstance(m, dict) and m.get("id")})
    except Exception:   # noqa: BLE001 — a suggestion, never a verdict
        return []


def node_model_server(held=None) -> tuple[str, str]:
    """(url, api) of THIS node's model server, from what the node already
    knows (operator, 2026-10-20: "something already set at a system
    level"): the address the held collections' `[encoder]` blocks share —
    on the node LocalAI at :30286, five files, one address — else the
    platform's `[deposit] encoder`. NOT `VEGA_URL`: that is the receipts
    service beside the model server (:30439; München, 2026-10-20), which
    answers no model. ("", "") when the node knows none."""
    from collections import Counter
    held = collections_mod.load_all() if held is None else held
    seen = Counter((c.url.rstrip("/"), c.api) for c in held
                   if getattr(c, "url", None) and getattr(c, "api", None))
    if seen:
        return seen.most_common(1)[0][0]
    try:
        from ..store import platform_config
        dep = platform_config.load().deposit
        if dep.encoder:
            return dep.encoder.rstrip("/"), dep.api or "openai"
    except Exception:   # noqa: BLE001 — no platform.toml: the node knows no server
        pass
    return "", ""


def suggest_encoder(codex, *, space=None) -> dict:
    """What a collection's `[encoder]` says on THIS node, decided by the node
    (RULE 2, amended 2026-10-25): the model server is the node's
    (`node_model_server`); the model NAMES are, in order, a held
    collection's in the same space (the same `space.encoder.weights` and
    query weights: its file already says), else the models on that server
    whose stated runs load exactly those weights (app/engines/encoder_resolve.py —
    a model counts only if its weights digest matches; a name never
    decides). `resolved` is whether the node can embed and search this
    collection as it stands; when it cannot, `missing` says in plain words
    what would supply it. `models` is the server's list, for the command
    line. Nothing here is a default encoder (operator, 2026-09-18): the file
    still names its own, and the create holds the server's stated run to
    the Codex's weights, so a wrong name is refused, never written.

    `space`: a recipe's `[space]` table, for a create, where no Codex exists
    yet; otherwise the Codex's."""
    from ..engines import encoder_resolve
    held = collections_mod.load_all()
    url, api = node_model_server(held)
    out = {"url": url, "api": api, "embed_model": "", "query_model": "",
           "known_from": None, "models": [], "resolved": False, "missing": "", "note": ""}
    space = space if space is not None else getattr(codex, "space", None)
    weights, qweights, label = encoder_resolve.space_weights(space)
    if weights:
        for c in held:
            cw, cq, _ = encoder_resolve.space_weights(getattr(c.codex, "space", None))
            # both sides: a held file in another query space names the wrong query model
            if cw == weights and (cq or None) == qweights and getattr(c, "url", None):
                out.update(url=c.url.rstrip("/"), api=c.api, embed_model=c.model,
                           query_model=(c.query_model or c.model), known_from=c.name, resolved=True)
                break
    if out["url"]:
        out["models"] = _models_at(out["url"])
    if weights and out["url"] and not out["resolved"]:
        found = encoder_resolve.on_server(out["url"], out["api"], out["models"], space)
        if found is not None:
            out.update(embed_model=found[0], query_model=found[1], known_from="server", resolved=True)
    what = label or f"weights {str(weights)[:23]}…"
    if codex is None and space is None:
        out["note"] = "the collection's description is pulled when it is taken; the encoder is decided then"
    elif out["resolved"] and out["known_from"] == "server":
        out["note"] = (f"this node's model server runs this collection's encoder ({what}) as "
                       f"{out['embed_model']!r}" + (f" and {out['query_model']!r} for questions"
                                                    if out["query_model"] != out["embed_model"] else "")
                       + ": its stated run loads the very weights the collection names")
    elif out["resolved"]:
        out["note"] = (f"the same encoder as your collection {out['known_from']!r}: this node embeds "
                       f"and searches it as it does that one")
    elif not out["url"]:
        out["missing"] = ("this node knows no model server yet (no collection names one, and the "
                          "platform's [deposit] names no encoder): name one in platform.toml's "
                          "[deposit] encoder, and this node embeds and searches the collection")
        out["note"] = "held, not searched here: " + out["missing"]
    else:
        out["missing"] = (f"no model on this node's server ({out['url']}) serves this collection's "
                          f"encoder ({what}; weights {str(weights)[:23]}…): install it there — add "
                          f"the model to the server, behind VeGa so its runs state their weights — "
                          f"and this node embeds and searches the collection; until then it is "
                          f"held — its texts and the peers' vectors arrive — and not searched here")
        out["note"] = "held, not searched here: " + out["missing"]
    out["weights"] = {"document": weights, "query": qweights}
    return out


@app.get("/api/encoders/suggest", dependencies=[Depends(auth.require_admin)])
async def encoders_suggest(collection_id: str = ""):
    """The Library's take and create dialogs: the encoder block the node
    decides by itself (`suggest_encoder`, RULE 2). With a collection id the
    Codex is the catalogue's, where the offer has pulled it; without one,
    the server and its models alone."""
    codex = None
    cid = collection_id.strip()
    if cid:
        codex = await run_in_threadpool(_catalogue_codex, cid)
    return await run_in_threadpool(suggest_encoder, codex)


def _catalogue_codex(cid: str):
    from contextlib import closing
    from ..share import catalogue, peers
    with closing(peers.connect()) as con:
        return catalogue.codex_of(con, cid)


class ShareFetchBody(BaseModel):
    collection_id: str
    name: str = ""
    slices: list[str] | str = "all"
    kinds: list[str] = Field(default_factory=lambda: ["records", "vectors"])
    encoder: str = ""
    api: str = ""
    embed_model: str = ""
    query_model: str = ""
    snapshot: str = ""
    #: 07 §7.8's embed mode for the file: what this node's encoder spends;
    #: "" = decided by the node (p2p where it can embed, off where it cannot)
    embed: str = ""


@app.post("/api/share/fetch", dependencies=[Depends(auth.require_admin)])
def share_fetch(body: ShareFetchBody):
    """`louise share fetch <collection>` as the Library queues it from the
    offer (07 §7.4; 04 §4.2, operator 2026-10-20): the flags are the body's
    keys. Refused at once (409) when nobody announced the collection — the
    command's `--from ADDRESS` takes one from a peer given by hand — when the
    name is a collection this node already holds, or when the encoder's
    model keys do not read (07 §7.8). Otherwise QUEUED for the worker (202),
    which holds the node key the pulls are signed with (app/node/jobs.py), and
    `GET /api/jobs/<id>` follows it."""
    from ..node import jobs
    from app.hold import held_file
    from ..hold.codex import CodexError
    from ..share import offer
    cid = body.collection_id.strip()
    if not cid.startswith("sha256:"):
        raise HTTPException(409, "a collection is taken by its id (sha256:…), as the offer lists it")
    if not offer.announced(cid):
        raise HTTPException(409, f"no live neighbour's digest lists {cid[:23]}… and no Codex of it is in the "
                                 f"catalogue: it is not in the offer; `louise share fetch {cid} --from ADDRESS` "
                                 f"takes it from a peer given by hand")
    ok, why = offer.can_take(cid)
    if not ok:
        # said here, before anything is queued, in the words the card shows —
        # not after a worker's fetch fails with "holds no snapshot" (Perugia,
        # 2026-10-20, the node's wikidata while its scan runs)
        raise HTTPException(409, f"this collection cannot be taken yet: {why}")
    name = body.name.strip()
    if name and collections_mod.by_name(name) is not None:
        raise HTTPException(409, f"{name!r} is a collection this node already holds; choose another local name")
    slices = body.slices
    if isinstance(slices, str):
        slices = slices.strip()
        if slices and slices != "all":
            raise HTTPException(409, "slices is \"all\" or a list of slice names as the snapshot lists them")
        slices = "all"
    else:
        slices = [s.strip() for s in slices if s and s.strip()] or "all"
    kinds = [k.strip() for k in body.kinds if k and k.strip()]
    if not kinds:
        raise HTTPException(409, "kinds names at least one member kind (records, vectors)")
    encoder, api = body.encoder.strip(), body.api.strip()
    embed_model, query_model = body.embed_model.strip(), body.query_model.strip()
    missing = ""
    if not encoder:
        # PLUG AND PLAY (RULE 2): the node decides its encoder block — its
        # model server and the model names a held collection in the same
        # space already uses. Where it cannot, the collection is held without
        # one (the worker then says so and serves nothing of it) and the
        # answer says what would supply it; the take never asks a form.
        s = suggest_encoder(_catalogue_codex(cid))
        if s["resolved"]:
            encoder, api, embed_model, query_model = s["url"], s["api"], s["embed_model"], s["query_model"]
        else:
            missing = s["missing"] or "the node could not decide the encoder"
    try:
        held_file.check_api(api or None)
        if encoder:
            held_file.model_keys(encoder, embed_model=embed_model or None, query_model=query_model or None)
        embed = held_file.check_embed_mode(body.embed.strip() or ("p2p" if encoder else "off"))
    except CodexError as e:
        raise HTTPException(409, str(e)) from None
    args = {"collection_id": cid, "name": name, "slices": slices, "kinds": kinds,
            "encoder": encoder, "api": api, "embed_model": embed_model,
            "query_model": query_model, "snapshot": body.snapshot.strip(), "embed": embed}
    job_id = jobs.submit(jobs.SHARE_FETCH, args)
    return JSONResponse(status_code=202, content={
        "id": job_id, "collection_id": cid, "args": args, "missing": missing,
        "cli": (f"louise share fetch {cid}" + ("" if slices == "all" else " --slice " + " ".join(slices))
                + f" --kinds {','.join(kinds)}" + (f" --encoder {encoder}" if encoder else "")
                + (f" --embed {embed}" if embed != "off" else "")
                + (f" --name {name}" if name else ""))})


@app.get("/api/jobs/{job_id}", dependencies=[Depends(auth.require_admin)])
def job_status(job_id: int):
    """A job the web queued for the worker (app/node/jobs.py): its state, its
    result or its failure, and why it waits if it does."""
    from ..node import jobs
    job = jobs.get(job_id)
    if job is None:
        raise HTTPException(404, f"no job {job_id}")
    return jobs.view(job)


@app.post("/api/control", dependencies=[Depends(auth.require_admin)])
def control(body: ControlBody, request: Request):
    if body.state not in db.WORKER_STATES:
        raise HTTPException(400, f"state must be {'|'.join(db.WORKER_STATES)}")
    # chat mode never runs everything (app/store/node_mode.py): said, not done
    from ..store import node_mode
    refused = node_mode.refuses(body.state)
    if refused:
        raise HTTPException(409, refused)
    # node.sqlite, not the first collection's manifest: the ONE place every
    # process reads the node state from (app/store/node_state.py); the write
    # recorded with who made it (the caller's address and agent)
    client = request.client.host if request.client else "?"
    agent = (request.headers.get("user-agent") or "")[:80]
    node_state.set_worker_state(body.state, by=f"POST /api/control from {client} ({agent})")
    try:
        db.log_event(_con(), "info", "control", f"worker set to {body.state}")
    except Exception:   # noqa: BLE001 — the state is set; the event is a courtesy
        print(f"[info:control] worker set to {body.state}", flush=True)
    return {"worker_state": body.state}

class ModeBody(BaseModel):
    mode: str


@app.get("/api/mode", dependencies=[Depends(auth.require_admin)])
def mode_get():
    """The node's mode of use (embed or chat), its run mode, the chat model
    in force and what each mode sets (app/store/node_mode.py)."""
    from ..store import node_mode
    return node_mode.shown()


@app.post("/api/mode", dependencies=[Depends(auth.require_admin)])
def mode_set(body: ModeBody, request: Request):
    """The node switched to embed or chat mode — for a cron job, as the
    System page's buttons and `louise node mode` do it (operator, 2026-11-25:
    "The mode shall be selectable through the api as well for cron jobs").
    Synchronous, as `/api/control` is: the mode and its run mode are written
    before the answer; the worker applies the budget and changes the chat
    model at its next round. `embed`, `query` or `custom` (`chat`, the
    morning's word for query, is still taken). Calling it again with the
    mode the node is in changes nothing: a pause set by hand stays."""
    from ..store import node_mode
    mode = node_mode.named(body.mode)
    if mode is None:
        raise HTTPException(400, f"mode must be {'|'.join(node_mode.MODES)}")
    client = request.client.host if request.client else "?"
    agent = (request.headers.get("user-agent") or "")[:80]
    got = node_mode.switch(mode, by=f"POST /api/mode from {client} ({agent})")
    line = (f"node switched to {mode} mode (was {got['before']}); run mode {got['run']}" if got["changed"]
            else f"node asked for {mode} mode, which it is in: nothing changed (run mode {got['run']})")
    try:
        db.log_event(_con(), "info", "control", line)
    except Exception:   # noqa: BLE001 — the mode is set; the event is a courtesy
        print(f"[info:control] {line}", flush=True)
    return {**node_mode.shown(), "before": got["before"], "run_before": got["run_before"],
            "changed": got["changed"]}


class ScopeBody(BaseModel):
    languages: list[str] = []
    book_ids: list[int] = []
    limit: int = 0
    sample_per_lang: int = 0
    embed_mode: str = "lazy"

@app.post("/api/scope", dependencies=[Depends(auth.require_admin)])
def set_scope(body: ScopeBody):
    con = _con()
    scope = db.set_scope(con, body.model_dump())
    discovery.apply_scope(con)
    db.log_event(con, "info", "control", f"scope updated: {json.dumps(scope)}")
    return {"scope": scope}

@app.post("/api/discover", dependencies=[Depends(auth.require_admin)])
def discover():
    collection = _collection()
    # invariant 9, "not discovered" (verification pass, 2026-09-13)
    web._refuse_withheld(collection, "its corpus is discovered")
    con = _con()
    try:
        return discovery.sync_collection(con, collection)
    finally:
        # /api/status reads the card's cached counts (one status, 2026-11-07):
        # an action that changes them drops them, as the Library's actions do
        collection_card.invalidate_counts(collection)

class ResetBody(BaseModel):
    stage: str  # rdf | fts | embed | errors
    book_ids: list[int] = []

@app.post("/api/reset", dependencies=[Depends(auth.require_admin)])
def reset(body: ResetBody):
    con = _con()
    try:
        db.apply_reset(con, body.stage, body.book_ids)
    except ValueError as e:
        raise HTTPException(400, str(e))
    db.log_event(con, "info", "control", f"reset {body.stage} ({len(body.book_ids) or 'all'})")
    collection_card.invalidate_counts(_collection())
    return {"ok": True}

# ---------------- books ----------------

@app.get("/api/books")
def books(status: str = "", lang: str = "", q: str = "", page: int = 0, size: int = 50):
    # invariant 9: the catalogue is the collection's data (audit, 2026-09-13)
    web._refuse_withheld(_collection(), "its catalogue is served")
    con = _con()
    where, params = ["1=1"], []
    if status == "errors":
        where.append("error IS NOT NULL")
    elif status == "pending":
        where.append("in_scope=1 AND (rdf_done=0 OR fts_done=0)")
    elif status == "done":
        where.append("in_scope=1 AND fts_done=1")
    if lang:
        where.append("lang=?"); params.append(lang)
    if q:
        where.append("(title LIKE ? OR authors LIKE ? OR native_id=?)")
        params += [f"%{q}%", f"%{q}%", q]
    rows = [dict(r) for r in con.execute(
        f"SELECT CAST(native_id AS INTEGER) AS id,title,authors,lang,in_scope,rdf_done,"
        f"fts_done,embed_done,summary_done,chunks,tokens,error FROM documents "
        f"WHERE {' AND '.join(where)} "
        f"ORDER BY CAST(native_id AS INTEGER) LIMIT ? OFFSET ?", params + [size, page * size])]
    return {"books": rows}

@app.get("/api/books/{book_id}")
def book_detail(book_id: int):
    # invariant 9: a document's record is the collection's data (audit)
    web._refuse_withheld(_collection(), "its catalogue is served")
    con = _con()
    row = con.execute("SELECT * FROM documents WHERE uid=?", (_uid(book_id),)).fetchone()
    if not row:
        raise HTTPException(404, "not in manifest")
    d = dict(row)
    d["id"] = book_id
    d["summary"] = summarize.get_cached(con, book_id)
    return d

@app.post("/api/books/{book_id}/reindex", dependencies=[Depends(auth.require_admin)])
def reindex(book_id: int):
    con = _con()
    uid = _uid(book_id)
    con.execute(
        "UPDATE documents SET rdf_done=0,fts_done=0,embed_done=0,error=NULL,retries=0 "
        "WHERE uid=?", (uid,))
    db.log_event(con, "info", "control", "manual reindex", uid)
    collection_card.invalidate_counts(_collection())
    return {"ok": True}

#: (collection, book_id) -> "running" | error string: a job is its collection's,
#: so a reader's default (07 §7.8 `hidden`) never shows another's
_summary_jobs: dict[tuple[str, int], str] = {}
_summary_lock = threading.Lock()

def _run_summary(collection, book_id: int, force: bool):
    con = db.connect(collection)   # sqlite connections are per-thread
    key = (collection.name, book_id)
    try:
        summarize.summarize_book(con, book_id, force=force)
        with _summary_lock:
            _summary_jobs.pop(key, None)
    except Exception as e:
        with _summary_lock:
            _summary_jobs[key] = f"{type(e).__name__}: {e}"[:300]
        db.log_event(con, "error", "summary", str(e)[:300], f"{collection.plugin}:{book_id}")

@app.post("/api/books/{book_id}/summary", dependencies=[Depends(auth.require_admin)])
def make_summary(book_id: int, force: bool = False):
    # invariant 9: a summary sends the book's text to the LLM — use
    web._refuse_withheld(_collection(), "its text is sent to the LLM for a summary")
    con = _con()
    if not force:
        cached = summarize.get_cached(con, book_id)
        if cached:
            return {"status": "done", **cached}
    collection = _collection()
    with _summary_lock:
        state = _summary_jobs.get((collection.name, book_id))
        if state == "running":
            return {"status": "running"}
        _summary_jobs[(collection.name, book_id)] = "running"
    threading.Thread(target=_run_summary, args=(collection, book_id, force), daemon=True).start()
    return {"status": "started"}

@app.get("/api/books/{book_id}/summary")
def summary_status(book_id: int):
    # invariant 9: a cached summary is text derived from the corpus (audit)
    web._refuse_withheld(_collection(), "its summaries are served")
    con = _con()
    cached = summarize.get_cached(con, book_id)
    key = (_collection().name, book_id)
    with _summary_lock:
        state = _summary_jobs.get(key)
    if state == "running":
        return {"status": "running"}
    if state:
        with _summary_lock:
            _summary_jobs.pop(key, None)
        return {"status": "error", "error": state}
    if cached:
        return {"status": "done", **cached}
    return {"status": "none"}

# ---------------- search (debug playground) ----------------

class SearchBody(BaseModel):
    query: str
    k: int = 12
    mode: str = "hybrid"
    translate: bool = True
    collections: list[str] | None = None   # None = all enabled
    verify: bool = False                   # blocking verify-on-use (§6 T4)
    # 05 §5.6: how many of each list the reranker orders — 50 by default
    rerank_depth: int = Field(retrieval.RERANK_TOP_N, ge=1, le=retrieval.MAX_RERANK_DEPTH)
    # the LANGUAGE SCOPE (operator, 2026-12-12): "main" (default),
    # "extended" (all but the very rare languages), "all"; True as "all"
    all_languages: Literal["main", "extended", "all"] | bool = False
    # the Ask page's Speed and Quick (operator, 2026-12-12: "Add speed and
    # quick to /api/search too"): Speed reads no older language with its
    # period's help; Quick searches only the query's language and English
    speed: bool = False
    quick: bool = False
    # the search's kind (docs/notes/fact-fiction-search.md): facts leave out
    # literary works, literature keeps them alone, all is every result; auto
    # (the default) decides from the question, and the result says which
    kind: Literal["auto", "facts", "literature", "all"] = "auto"
    # WHAT THE SEARCH LOOKS IN (operator, 2026-12-25; docs/notes/
    # text-image-search.md): the text (today's search), the images alone,
    # or both fused
    search_in: Literal["text", "images", "both"] = "text"
    # the annotations collections consulted (05 §5.3, amended 2026-10-19):
    # None = every one held, [] = none, names = those
    annotations: list[str] | None = None

#: what a caller that disconnected mid-search is answered: nothing it will
#: read. nginx's "client closed request"; the search behind it has stopped.
CLIENT_GONE = 499


def _search_and_log(body: SearchBody) -> dict:
    from ..ask import language_plan, reading
    with language_plan.quick(body.quick), reading.quality(not body.speed):
        result = _run_search(body.collections, body.query, body.k, body.mode, body.translate,
                             **({"annotations": body.annotations} if body.annotations is not None else {}),
                             verify=body.verify, rerank_depth=body.rerank_depth,
                             all_languages=body.all_languages, kind=body.kind,
                             **({"search_in": body.search_in} if body.search_in != "text" else {}))
    con = _log_con()   # the query log is the node's (state/node.sqlite)
    db.log_query(con, "search", body.query, body.mode, body.k, result["timings"],
                 len(result["hits"]), _source_qualified_ids(result["hits"]))
    return result


@app.post("/api/search")
async def api_search(body: SearchBody, request: Request):
    """The search runs in a worker thread for as long as its caller is there;
    a caller that disconnects stops it (app/ask/cancel.py) — and is not logged,
    since it was never answered."""
    try:
        return await cancel.while_connected(request, _search_and_log, body)
    except cancel.Cancelled:
        return Response(status_code=CLIENT_GONE)

# ---------------- OpenAI-compatible RAG endpoint ----------------

#: the name the OpenAI-compatible endpoint answered to before `louise` and
#: `louise/<collection>` (07 §7.4, amended 2026-10-22): still taken, as every
#: collection, so a client configured with it keeps working
LEGACY_MODEL = "gutenberg-rag"


@app.get("/v1/models")
def models():
    """`louise` (every collection) and `louise/<name>` per collection a
    search may use: in a client that sends nothing but a model name (Open
    WebUI), choosing the model chooses what is searched."""
    return {"object": "list", "data": [{"id": m, "object": "model", "owned_by": "louise"}
                                       for m in web.model_ids()]}


def collections_for_model(model: str, collections: list[str] | None) -> list[str] | None:
    """The collections a chat searches: the body's own list when it sends
    one, else the one `louise/<name>` names, else every one."""
    if collections is not None:
        return collections
    if model.startswith("louise/") and model[len("louise/"):]:
        return [model[len("louise/"):]]
    if model in ("louise", LEGACY_MODEL, ""):
        return None
    raise HTTPException(404, f"model {model!r}: `louise` or `louise/<collection>` (GET /v1/models lists them)")

class VerifyBody(BaseModel):
    chunk_ids: list[str]
    collections: list[str] | None = None

@app.post("/api/verify")
def api_verify(body: VerifyBody):
    """Verify-on-use after the fact: ask a question, then decide the answer is
    worth checking (architecture-v2.md §6 T4). Recomputes the named imported
    chunks and updates their badges permanently; locally embedded chunks are
    skipped, since re-embedding them only confirms our own arithmetic."""
    from ..bundles import verify_on_use
    if len(body.chunk_ids) > 200:
        raise HTTPException(400, "at most 200 chunk ids per request")
    merged = {"checked": 0, "verified": 0, "failed": 0, "quarantined": []}
    for participant in _resolve_collections(body.collections):
        con = db.connect(participant)
        summary = verify_on_use.verify_chunks(con, participant, body.chunk_ids)
        for key in ("checked", "verified", "failed"):
            merged[key] += summary.get(key, 0)
        merged["quarantined"].extend(summary.get("quarantined", []))
    return merged

#: an SSE comment every so often while an answer has nothing to show yet
#: (`_chat_answer`): the stream is never silent for longer than this
KEEPALIVE_S = 5.0


class ChatBody(BaseModel):
    model: str = "louise"
    messages: list[dict]
    stream: bool = False
    temperature: float = 0.3
    collections: list[str] | None = None   # None = all enabled
    verify: bool = False                   # blocking verify-on-use (§6 T4)
    answer_lang: str | None = None         # ISO code: answer in this language (Ask's "show results in")
    # ISO code: the answer's language for a question written in no language
    # (a name alone); none, the node's `[ask] answer_lang` (operator, 2026-12-16)
    default_lang: str | None = None
    # the sources' search: results after the reranker and its depth — the
    # Ask page sends its own two settings, so the answer's [n] and the
    # page's hits come from the same search
    limit: int = Field(retrieval.DEFAULT_RESULTS, ge=1, le=retrieval.MAX_RESULTS)
    rerank_depth: int = Field(retrieval.RERANK_TOP_N, ge=1, le=retrieval.MAX_RERANK_DEPTH)
    all_languages: Literal["main", "extended", "all"] | bool = False   # the page's own choice, so both searches match
    # the search's kind (docs/notes/fact-fiction-search.md): facts leave out
    # literary works, literature keeps them alone, all is every result; auto
    # (the default) decides from the question, and the result says which
    kind: Literal["auto", "facts", "literature", "all"] = "auto"
    # WHAT THE SEARCH LOOKS IN (operator, 2026-12-25; docs/notes/
    # text-image-search.md): the text (today's search), the images alone,
    # or both fused
    search_in: Literal["text", "images", "both"] = "text"
    # the page's choice of annotations collections, so the answer's [n] are
    # the page's hits (05 §5.3, amended 2026-10-19); None = every one held
    annotations: list[str] | None = None
    # the hits the answer's [n] number, beside the answer (`louise_sources`):
    # one search for both, where a client would otherwise search again for
    # them (the Open WebUI pipe, deploy/openwebui/; 07 §7.4, 2026-10-22)
    sources: bool = False
    # the Ask page's own search (`X-Louise-Search` of /ask/query): the answer
    # is written from those hits instead of searching again; unknown or
    # expired, the answer searches as before
    search_id: str | None = None
    # the reader's "Quality / Speed" (operator, 2026-11-09): under Quality,
    # the default, an older source is read by its language's reader —
    # named, its spelling modernised for the model, its translation pointed
    # at (app/ask/historical.py; operator, 2026-11-16); Speed skips it
    speed: bool = False
    # how it is told: "tale" is a storyteller's, short and to be heard, from the
    # same sources by the same rules (retrieval.TALE_RULE; operator, 2026-12-26)
    style: Literal["answer", "tale"] = "answer"
    # `louise-chat` (app/ask/plain_chat.py, operator 2026-12-05): the client's own
    # sampling, passed to the chat model as sent; a search's answer ignores them
    max_tokens: int | None = None
    max_completion_tokens: int | None = None
    top_p: float | None = None
    top_k: int | None = None
    min_p: float | None = None
    presence_penalty: float | None = None
    frequency_penalty: float | None = None
    repeat_penalty: float | None = None
    seed: int | None = None
    # and its native function calling (operator, 2026-12-05, "B"): the
    # client's tools, sent as given; the calls come back as OpenAI's
    tools: list[dict] | None = None
    tool_choice: str | dict | None = None
    parallel_tool_calls: bool | None = None
    # and how hard it thinks (operator, 2026-12-06): Open WebUI's "Reasoning
    # Effort"; none sent, the model's card's level for common tasks (app/ask/plain_chat.py)
    reasoning_effort: str | None = None

#: what `louise-chat` passes on of a body, when the client sent it
_PLAIN_FIELDS = frozenset(llm.SAMPLING_KEYS | {"max_tokens", "max_completion_tokens", "reasoning_effort"}
                          | plain_chat.TOOL_FIELDS)

def _text_of(content) -> str:
    """A message's text: a string, or OpenAI's list of parts (Open WebUI
    sends `[{"type": "text", "text": …}]` with an attachment)."""
    if isinstance(content, list):
        return " ".join(str(p.get("text") or "") for p in content
                        if isinstance(p, dict) and p.get("type") == "text").strip()
    return str(content or "")


@app.post("/v1/chat/completions")
async def chat_completions(body: ChatBody, request: Request):
    if body.model == plain_chat.MODEL_ID:
        return await _plain_chat(body)
    user_msgs = [m for m in body.messages if m.get("role") == "user"]
    if not user_msgs:
        raise HTTPException(400, "no user message")
    query = _text_of(user_msgs[-1].get("content", ""))
    searched = collections_for_model(body.model, body.collections)
    t0 = time.time()
    # an admin's question traced (app/ask/query_trace.py)
    from ..ask import query_trace
    who, admin = query_trace.viewer_of(request)
    # off the event loop: a trace reads the node's collections at its start
    trace = await run_in_threadpool(lambda: query_trace.start(
        "chat", f"chat-{uuid.uuid4().hex[:12]}", who, query, admin=admin, search_id=body.search_id))
    kept = web.kept_search(body.search_id, query)
    if kept is not None:
        # the page's hits, untouched; this request's own timings start at 0
        result = {**kept, "timings": {"total": 0.0, "search": "reused"}}
        return await run_in_threadpool(query_trace.within, trace, _chat_answer_traced, body, query, result, t0,
                                       trace, True)
    # A FOLLOW-UP IS SEARCHED STANDING ALONE (app/ask/condense.py): every client
    # that sends its conversation — Open WebUI's pipe, LocalAGI, the MCP —
    # had its search made on the last message alone
    standing = await run_in_threadpool(condense.standalone, condense.turns_of(body.messages), query)
    # The SEARCH stops if the caller goes (app/ask/cancel.py). The answer after
    # it is one call to the model, which nothing can interrupt midway; it
    # runs in a worker thread so this endpoint never blocks the loop.
    try:
        import functools
        from ..ask import reading
        result = await cancel.while_connected(
            # the reader's Quality/Speed, set in the worker thread the search runs in;
            # the search's own arguments unchanged
            request, functools.partial(query_trace.within, trace,
                                       functools.partial(reading.under, not body.speed, _run_search)),
            searched, standing.text, body.limit, "hybrid", True,
            verify=body.verify, rerank_depth=body.rerank_depth,
            all_languages=body.all_languages, kind=body.kind,
            # the page's own "show results in", so a work's one hit is the
            # same edition in the answer's [n] as on the page
            **({"show_in": body.answer_lang} if body.answer_lang else {}),
            **({"annotations": body.annotations} if body.annotations is not None else {}),
            **({"search_in": body.search_in} if body.search_in != "text" else {}))
    except cancel.Cancelled:
        if trace is not None:
            trace.end(error="cancelled: the caller went")
        return Response(status_code=CLIENT_GONE)
    except BaseException as e:
        if trace is not None:
            trace.end(error=f"{type(e).__name__}: {e}")
        raise
    condense.mark(result, standing)
    return await run_in_threadpool(query_trace.within, trace, _chat_answer_traced, body, query, result, t0, trace,
                                   False)


async def _plain_chat(body: ChatBody):
    """`louise-chat`: the conversation to the chat model of the node's mode,
    no search, through Louise's own client (app/ask/plain_chat.py)."""
    if not body.messages:
        raise HTTPException(400, "no message")
    fields = {k: getattr(body, k) for k in body.model_fields_set if k in _PLAIN_FIELDS}
    refused = plain_chat.refusal(fields)            # before a stream begins: a status, not a text
    if refused is not None:
        return JSONResponse(refused[1], status_code=refused[0])
    con = _log_con()
    if body.stream:
        return StreamingResponse(plain_chat.chunks(body.messages, fields, con), media_type="text/event-stream")
    status, out = await run_in_threadpool(plain_chat.complete, body.messages, fields, con)
    return JSONResponse(out, status_code=status)


def _chat_answer_traced(body: "ChatBody", query: str, result: dict, t0: float, trace, reused: bool):
    """`_chat_answer`, an admin's traced: the search's results noted, then the
    answer's words (the stream's, as they go; the whole answer's at once)."""
    if trace is None:
        return _chat_answer(body, query, result, t0)
    from ..ask import query_trace
    trace.mark("search_done")
    trace.note(search_reused=reused, model=body.model, collections=body.collections, stream=body.stream,
               answer_lang=body.answer_lang, timings=result.get("timings"), results=query_trace.hits_of(result),
               **query_trace.kind_of(result), **query_trace.condensed_of(result))
    try:
        out = _chat_answer(body, query, result, t0, trace=trace)
    except BaseException as e:
        trace.end(error=f"{type(e).__name__}: {e}")
        raise
    if not body.stream:
        try:
            trace.word(out["choices"][0]["message"]["content"])
        except Exception:   # noqa: BLE001 — the trace says less, the answer goes
            pass
        trace.end()
    return out


@app.post("/v1/audio/speech")
async def audio_speech(request: Request):
    """OpenAI's speech endpoint, relayed to the node's model server without
    the citations, in a voice that speaks the text's language, the model
    kept loaded while sentences come (app/ask/speech.py)."""
    arrived = time.perf_counter()
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "the body is not JSON")
    if not isinstance(body, dict):
        raise HTTPException(400, "the body is not a JSON object")
    # the reading's order (`Louise-Reading: <id>/<n>`, speech.Turns)
    header = request.headers.get("louise-reading")
    reading, n = speech.reading_turn(header)
    last = speech.reading_last(header)
    # the voice the asker's account keeps, where the request names none
    # (operator, 2026-11-11: "every browser and client of the account hears
    # it" — Open WebUI names none): an admin's as kept, a user's while the
    # Users tab enables it for them (`speech.reader_voice`). Read for an admin
    # only until 2026-12-06, so a user's choice reached the Ask page alone.
    from ..ask import auth, users
    viewer = getattr(request.state, "viewer", None)
    admin = auth.admin(viewer)
    mine = users.voice_of(auth.account(viewer))
    # the question's chain at its voice (app/ask/question_chain.py): text to speech kept, the first model next
    from ..ask import question_card, question_chain
    question_card.chain_voice(question_chain.owner_of(viewer))
    # an admin's reading, its first sentence traced (app/ask/query_trace.py): the
    # speech model's state and return when an answer begins to be read
    from ..ask import query_trace
    trace = None
    if admin and (n is None or n <= 1):
        seen_as, _ = query_trace.viewer_of(request)
        trace = await run_in_threadpool(query_trace.start, "speech", f"speech-{uuid.uuid4().hex[:12]}", seen_as,
                                        str(body.get("input") or ""), admin=True)
    try:
        status, content, ctype, timing = await run_in_threadpool(
            lambda: query_trace.within(trace, speech.synthesize_timed, body, reading=reading, n=n, last=last,
                                       account_voice=mine, admin=admin))
    except BaseException as e:
        if trace is not None:
            trace.end(error=f"{type(e).__name__}: {e}")
        raise
    if trace is not None:
        trace.note(reading=reading, n=n, status=status)
        trace.end(error=None if status == 200 else f"HTTP {status}")
    from ..ask import transcribe
    # `node`: everything between the request's arrival and its answer, HERE —
    # the wait for a thread of the pool, the voices' lookup, the turn, the
    # model's call. What it holds beyond `turn` and `synth` is a wait nobody
    # else measures (the Bug session, 2026-11-25: "when the request arrived
    # versus when synthesis started")
    if timing:
        timing = list(timing) + [("node", round((time.perf_counter() - arrived) * 1000.0, 1))]
    headers = {"Server-Timing": transcribe.server_timing(timing)} if timing else {}
    return Response(content=content, status_code=status, media_type=ctype, headers=headers)


def _openai_error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": {"message": message, "type": "invalid_request_error"}},
                        status_code=status)


@app.post("/v1/audio/transcriptions")
async def audio_transcriptions(request: Request):
    """OpenAI's transcription endpoint (multipart: `file`, `model`,
    `language`, `response_format`, …), relayed to the node's model server
    with the node's speech-to-text model where none is named, the clip
    trimmed to its speech first where the node sets a voice-activity model,
    an all-silent clip answered empty without the model; the models kept
    loaded while a reader speaks (app/ask/transcribe.py). `Louise-VAD` says
    what the trim did."""
    from ..ask import transcribe
    if not request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
        return _openai_error(400, "the upload is multipart/form-data with a `file` field (OpenAI's shape)")
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = 0
    if declared > transcribe.MAX_BYTES + (1 << 20):
        return _openai_error(413, f"the upload is over {transcribe.MAX_BYTES >> 20} MB")
    t0 = time.perf_counter()
    form = await request.form()
    try:
        up = form.get("file")
        if up is None or isinstance(up, str):
            return _openai_error(400, "the upload has no `file`")
        audio = await up.read(transcribe.MAX_BYTES + 1)
        if len(audio) > transcribe.MAX_BYTES:
            return _openai_error(413, f"the upload is over {transcribe.MAX_BYTES >> 20} MB")
        fields = [(k, v) for k, v in form.multi_items() if isinstance(v, str)]
        upload_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        t1 = time.perf_counter()
        got = await run_in_threadpool(transcribe.transcribe, audio, up.filename or "audio",
                                      up.content_type or "application/octet-stream", fields)
        queued_ms = round((time.perf_counter() - t1) * 1000.0 - sum(d for _n, d in got.timing), 1)
    finally:
        await form.close()
    # a header is latin-1: a failure's text is said in ASCII
    note = got.vad.encode("ascii", "replace").decode("ascii")
    # each step's time (W3C Server Timing): the upload's parse, the wait for a
    # thread, then transcribe's own steps — where a dictation's seconds go
    steps = [("upload", upload_ms), ("thread", max(queued_ms, 0.0)), *got.timing]
    return Response(content=got.body, status_code=got.status, media_type=got.content_type,
                    headers={"Louise-VAD": note, "Server-Timing": transcribe.server_timing(steps)})


def source_entries(hits: list[dict], reads: list | None = None,
                   used: int | None = None) -> list[dict]:
    """The answer's [n], in order: what a client shows as its sources —
    the passage, where it is (a path of this node's reader), the work's
    other editions and the claims beside it (05 §5.3). Never a vector.
    `reading`: how the model was helped to read an older source (its
    badge, app/ask/historical.py), where it was."""
    badges = {r.n: r.badge() for r in reads or []}
    out = []
    for n, h in enumerate(hits, 1):
        coll = h.get("source_collection") or str(h.get("chunk_id", "")).split(":", 1)[0]
        bid = h.get("book_id")
        reader = f"/read/{coll}/{bid}?hl={h.get('chunk_id')}" if bid not in (None, "") else None
        out.append({
            "n": n, "title": h.get("title"), "authors": h.get("authors"), "lang": h.get("lang"),
            "collection": coll, "uid": h.get("uid"), "chunk_id": h.get("chunk_id"), "book_id": bid,
            "chapter": h.get("chapter"), "text": h.get("text"), "origin_url": h.get("origin_url"),
            "reader": reader,
            # the work's first publication, as its record states it (05 §5.3), and by whom where not its own
            "first_published": h.get("first_published"), "first_published_by": h.get("first_published_by"),
            # what the record states the work is (retrieval.work_verdict), as the answer was told it
            "work": h.get("work"),
            "editions": [{"uid": e.get("uid"), "title": e.get("title"), "lang": e.get("lang"),
                          "held": bool(e.get("held"))} for e in h.get("editions") or []],
            "annotations": [{"type": a.get("type"), "uid": (a.get("record") or {}).get("uid"),
                             "title": (a.get("record") or {}).get("title"),
                             "lang": (a.get("record") or {}).get("lang"), "state": a.get("state")}
                            for a in h.get("annotations") or []],
        })
        if n in badges:
            out[-1]["reading"] = badges[n]
        if used is not None:
            # whether the answer was given this source (`_fit_answer`)
            out[-1]["read"] = n <= used
    return out


#: THE ANSWER FITS THE CHAT MODEL'S CONTEXT (München, 2026-11-16: "Scandali nei
#: diari di Sanuto" asked 17,455 tokens of a 16,384 context and the reader got a
#: bare 400). The prompt is sized before the call (llm.CHARS_PER_TOKEN, an
#: estimate that errs large), and where the server still says it is over, it is
#: asked again smaller, by the server's own count (`_refit`), before any word
#: goes out. Fewer passages first, down to the first one whole, then fewer
#: prior turns. The sources the reader is shown stay all of them; each says
#: whether the answer read it (`read`), and so does the PDF.
MIN_SOURCE_CHARS = 1800
HISTORY_TURNS = 6
#: tries at a smaller prompt after the server's refusal
CONTEXT_RETRIES = 3


@dataclasses.dataclass
class AnswerPrompt:
    """The answer's prompt as sent: its messages, how many of the hits it gave
    the model (`used`, the first ones), and the budget that made it."""
    messages: list[dict]
    used: int
    source_chars: int
    history: int
    reads: list


def _prompt_tokens(messages: list[dict]) -> int:
    return int(len(json.dumps(messages, ensure_ascii=False)) / llm.CHARS_PER_TOKEN)


def _build_answer(body: ChatBody, query: str, result: dict, source_chars: int,
                  history: int) -> AnswerPrompt:
    reads: list = []
    # THE SOURCES TURN ASKS WHAT WAS SEARCHED (app/ask/condense.py): a follow-up's
    # standalone form, so the answer stays right where the turns below are
    # dropped to fit the context
    query = condense.searched(result, query)
    if not body.speed:
        from ..ask import historical
        result, reads = historical.prepare(result, query, body.answer_lang, budget=source_chars)
    messages = retrieval.build_answer_messages(query, result, answer_lang=body.answer_lang,
                                               source_chars=source_chars, default_lang=body.default_lang,
                                               style=body.style)
    used = retrieval.answer_hits_shown(result["hits"], source_chars) if result["hits"] else 0
    # keep prior turns for conversational context (before the sources turn)
    turns = [m for m in body.messages[:-1] if m.get("role") in ("user", "assistant")]
    turns = [_uncited(m) for m in turns[-history:]] if history > 0 else []
    # the turns actually kept, so a refit never spends a try on turns that are not there
    return AnswerPrompt([messages[0]] + turns + [messages[1]], used, source_chars, len(turns),
                        [r for r in reads if r.n <= used])


def _uncited(turn: dict) -> dict:
    """An earlier answer without its [n]: they numbered THAT answer's
    sources, and copied into this one they would link to this search's hit
    n — a link that looks right and opens the wrong document (ask.html,
    `search`). A follow-up's conversation is sent back whole
    (app/ask/condense.py), so every earlier answer comes with its markers."""
    if turn.get("role") != "assistant" or not isinstance(turn.get("content"), str):
        return turn
    return {**turn, "content": condense.uncited(turn["content"])}


def _passage_chars(result: dict, used: int) -> int:
    return sum(len(h["text"][:1800]) for h in result["hits"][:used])


def _fit_answer(body: ChatBody, query: str, result: dict, *,
                source_chars: int = retrieval.ANSWER_SOURCE_CHARS,
                history: int = HISTORY_TURNS) -> AnswerPrompt:
    """The prompt sized to the context by its estimate: passages dropped from
    the end, then prior turns, until it leaves room for the answer."""
    budget = llm.CONTEXT_TOKENS - llm.ANSWER_TOKENS - llm.MARGIN_TOKENS
    p = _build_answer(body, query, result, source_chars, history)
    while _prompt_tokens(p.messages) > budget:
        over = int((_prompt_tokens(p.messages) - budget) * llm.CHARS_PER_TOKEN) + 1
        held = _passage_chars(result, p.used)
        if held > MIN_SOURCE_CHARS:
            p = _build_answer(body, query, result, max(MIN_SOURCE_CHARS, held - over), p.history)
        elif p.history > 0:
            p = _build_answer(body, query, result, p.source_chars, p.history - 2)
        else:
            break                        # the first passage alone: the server says the rest
    return p


def _refit(body: ChatBody, query: str, result: dict, p: AnswerPrompt,
           e: llm.ContextExceeded) -> AnswerPrompt | None:
    """A smaller prompt after the server counted this one over its context:
    what must go, in tokens, turned into characters at THIS prompt's own rate
    (Sanuto's ran ~1.6 a token, where the estimate assumes 3). None where
    nothing is left to drop."""
    target = e.available - llm.ANSWER_TOKENS - llm.MARGIN_TOKENS
    rate = len(json.dumps(p.messages, ensure_ascii=False)) / max(1, e.requested)
    cut = int(max(1, e.requested - target) * rate * 1.15) + 1
    held = _passage_chars(result, p.used)
    if held > MIN_SOURCE_CHARS:
        return _build_answer(body, query, result, max(MIN_SOURCE_CHARS, held - cut), p.history)
    if p.history > 0:
        return _build_answer(body, query, result, p.source_chars, max(0, p.history - 2))
    return None


def _answer_messages(body: ChatBody, query: str, result: dict,
                     reads: list | None = None) -> list[dict]:
    p = _fit_answer(body, query, result)
    if reads is not None:
        reads.extend(p.reads)
    return p.messages


def louise_kind(result: dict) -> dict:
    """The search's kind as every /v1 answer carries it (architecture's read
    of 2643e7d8, 3: a filter nobody can see is what invariant 4 forbids):
    {applied, by, left_out: {count, by_basis}}."""
    return {"applied": result.get("kind_applied", "all"), "by": result.get("kind_by", "the reader"),
            "left_out": result.get("left_out") or {"count": 0, "by_basis": {}}}


#: the note of an answer whose search's kind left out everything it found,
#: in the answer's language (architecture's read of a5971abf, D): {lang:
#: ((facts one, many), (literature one, many))}, each with {n}
KIND_NOTES = {
    "en": (("[facts only: this search left out {n} literary work and found nothing else — ask again for literature, or for all]",
            "[facts only: this search left out {n} literary works and found nothing else — ask again for literature, or for all]"),
           ("[literature only: this search left out {n} other work and found no literary work — ask again for facts, or for all]",
            "[literature only: this search left out {n} other works and found no literary work — ask again for facts, or for all]")),
    "it": (("[solo fatti: questa ricerca ha escluso {n} opera letteraria e non ha trovato altro — chiedi di nuovo la letteratura, o tutto]",
            "[solo fatti: questa ricerca ha escluso {n} opere letterarie e non ha trovato altro — chiedi di nuovo la letteratura, o tutto]"),
           ("[solo letteratura: questa ricerca ha escluso {n} altra opera e non ha trovato opere letterarie — chiedi di nuovo i fatti, o tutto]",
            "[solo letteratura: questa ricerca ha escluso {n} altre opere e non ha trovato opere letterarie — chiedi di nuovo i fatti, o tutto]")),
    "fr": (("[faits seulement : cette recherche a écarté {n} œuvre littéraire et n'a rien trouvé d'autre — redemandez la littérature, ou tout]",
            "[faits seulement : cette recherche a écarté {n} œuvres littéraires et n'a rien trouvé d'autre — redemandez la littérature, ou tout]"),
           ("[littérature seulement : cette recherche a écarté {n} autre œuvre et n'a trouvé aucune œuvre littéraire — redemandez les faits, ou tout]",
            "[littérature seulement : cette recherche a écarté {n} autres œuvres et n'a trouvé aucune œuvre littéraire — redemandez les faits, ou tout]")),
    "de": (("[nur Fakten: diese Suche hat {n} literarisches Werk ausgelassen und nichts anderes gefunden — fragen Sie erneut nach Literatur oder nach allem]",
            "[nur Fakten: diese Suche hat {n} literarische Werke ausgelassen und nichts anderes gefunden — fragen Sie erneut nach Literatur oder nach allem]"),
           ("[nur Literatur: diese Suche hat {n} anderes Werk ausgelassen und kein literarisches Werk gefunden — fragen Sie erneut nach Fakten oder nach allem]",
            "[nur Literatur: diese Suche hat {n} andere Werke ausgelassen und kein literarisches Werk gefunden — fragen Sie erneut nach Fakten oder nach allem]")),
    "es": (("[solo hechos: esta búsqueda dejó fuera {n} obra literaria y no encontró nada más — pregunte de nuevo por la literatura, o por todo]",
            "[solo hechos: esta búsqueda dejó fuera {n} obras literarias y no encontró nada más — pregunte de nuevo por la literatura, o por todo]"),
           ("[solo literatura: esta búsqueda dejó fuera {n} otra obra y no encontró ninguna obra literaria — pregunte de nuevo por los hechos, o por todo]",
            "[solo literatura: esta búsqueda dejó fuera {n} otras obras y no encontró ninguna obra literaria — pregunte de nuevo por los hechos, o por todo]")),
}
#: the 639-2/3 codes the answer path may carry for those five
_NOTE_LANG = {"eng": "en", "ita": "it", "fra": "fr", "fre": "fr", "deu": "de", "ger": "de", "spa": "es"}


def kind_note(result: dict, lang: str | None = None) -> str:
    """What the answer says when its search's kind left out everything it
    found, as the page's chip would, in the answer's language (en, it, fr,
    de, es; English otherwise); "" otherwise."""
    k = louise_kind(result)
    n = k["left_out"]["count"]
    if result.get("hits") or not n or k["applied"] not in ("facts", "literature"):
        return ""
    # as the answer path takes it (architecture's read of f21e98e3): an ISO
    # code whole, never its first two letters ("spa" is not "sp")
    lang = ((lang or "").strip().lower() or (result.get("query_lang") or "").strip().lower() or "en")
    lang = _NOTE_LANG.get(lang, lang)
    facts, literature = KIND_NOTES.get(lang, KIND_NOTES["en"])
    one, many = facts if k["applied"] == "facts" else literature
    return (one if n == 1 else many).format(n=n)


def _chat_answer(body: ChatBody, query: str, result: dict, t0: float, trace=None):
    con = _log_con()   # the query log is the node's (state/node.sqlite)
    prompt = _fit_answer(body, query, result)
    reads = prompt.reads
    rid = f"chatcmpl-{uuid.uuid4().hex[:12]}"

    if not body.stream:
        for attempt in range(CONTEXT_RETRIES + 1):
            try:
                # cited by its numbered sources only (app/ask/citations.py)
                text = citations.clean(llm.chat(prompt.messages, temperature=body.temperature))
                break
            except llm.ContextExceeded as e:
                smaller = _refit(body, query, result, prompt, e)
                if smaller is None or attempt == CONTEXT_RETRIES:
                    raise
                _log_refit(con, e, smaller)
                prompt = smaller
        reads = prompt.reads
        if trace is not None:
            trace.note(read=prompt.used)
        # "[3] [4]", not "[3][4]": a client's markdown cleaning reads a pair
        # as a reference link and speaks a number (app/ask/speech.py)
        answer = speech.spaced_citations(text)
        note = kind_note(result, body.answer_lang)
        if note:
            answer = f"{note}\n\n{answer}"
        _log_reads(con, reads)
        result["timings"]["llm"] = round((time.time() - t0) * 1000 - result["timings"]["total"], 1)
        result["timings"]["total"] = round((time.time() - t0) * 1000, 1)
        db.log_query(con, "chat", condense.searched(result, query), "hybrid", body.limit, result["timings"],
                     len(result["hits"]), _source_qualified_ids(result["hits"]))
        out = {
            "id": rid, "object": "chat.completion", "created": int(time.time()),
            "model": body.model,
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": answer}}],
            "louise_kind": louise_kind(result),
        }
        if body.sources:
            out["louise_sources"] = source_entries(result["hits"], reads, prompt.used)
            out["louise_pdf"] = pdf_link(body, query, answer, result, prompt.used)
        return out

    def chunk(delta: str) -> str:
        return "data: " + json.dumps({
            "id": rid, "object": "chat.completion.chunk", "created": int(time.time()),
            "model": body.model,
            "choices": [{"index": 0, "delta": {"content": delta},
                         "finish_reason": None}]}) + "\n\n"

    began = [False]                 # sse ran: its own `finally` ends the trace

    def sse():
        # the OpenAI framing of `answer_parts`, which the Ask page's relay
        # reads too (app/ask/relay.py): one path from the model to every reader
        began[0] = True
        parts = answer_parts(body, query, result, t0, prompt=prompt, con=con)
        tail = ""        # the text so far, for a citation pair split across two deltas
        failed = None
        try:
            note = kind_note(result, body.answer_lang)
            if note:
                yield chunk(note + "\n\n")
            for kind, value in parts:
                if kind == "sources":
                    # before the first word: an OpenAI client ignores the extra key
                    yield "data: " + json.dumps({
                        "id": rid, "object": "chat.completion.chunk", "created": int(time.time()),
                        "model": body.model, "choices": [{"index": 0, "delta": {}, "finish_reason": None}],
                        "louise_sources": value}, default=str) + "\n\n"
                elif kind == "keepalive":
                    yield ": keepalive\n\n"
                elif kind == "delta":
                    value = speech.spaced_citations(value, tail)
                    tail = (tail + value)[-speech.TAIL:]
                    if trace is not None:
                        trace.word(value)
                    yield chunk(value)
                elif kind == "cut":
                    if trace is not None:
                        trace.mark("cut")
                        trace.note(cut=str(value))
                    yield chunk(f"\n[answer cut: {value}]")
                elif kind == "read" and trace is not None:
                    trace.note(read=value)
                elif kind == "timings" and trace is not None:
                    trace.note(answer_timings=value)
                elif kind == "pdf":
                    # after the last word, as the sources came before the first
                    yield "data: " + json.dumps({
                        "id": rid, "object": "chat.completion.chunk", "created": int(time.time()),
                        "model": body.model, "choices": [{"index": 0, "delta": {}, "finish_reason": None}],
                        "louise_pdf": value}) + "\n\n"
            done = {"id": rid, "object": "chat.completion.chunk",
                    "created": int(time.time()), "model": body.model,
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                    # the search's kind, on the final chunk whatever `sources` says
                    "louise_kind": louise_kind(result)}
            yield f"data: {json.dumps(done)}\n\n"
            yield "data: [DONE]\n\n"
        except BaseException as e:
            failed = f"{type(e).__name__}: {e}" if not isinstance(e, GeneratorExit) else "cancelled: the reader left"
            raise
        finally:
            parts.close()           # the reader left: the model stops writing
            if trace is not None:
                trace.end(error=failed)

    if trace is not None:
        # a caller that leaves before the first chunk never runs `sse` at all,
        # so its `finally` never ends the trace: the response's background
        # task does (Trace.end is once only)
        from starlette.background import BackgroundTask

        def left_before() -> None:
            if not began[0]:
                trace.end(error="cancelled: the reader left before the answer")
        return StreamingResponse(sse(), media_type="text/event-stream", background=BackgroundTask(left_before))
    return StreamingResponse(sse(), media_type="text/event-stream")


def pdf_link(body: ChatBody, query: str, answer: str, result: dict,
             used: int | None = None) -> str:
    """The path of this answer's PDF (`GET /api/ask/pdf/<id>`, an Ask route
    as the reader's are): the answer and its sources kept for it, each saying
    whether the answer read it."""
    from ..ask import ask_pdf
    pid = ask_pdf.keep(query, answer, source_entries(result["hits"], used=used),
                       answer_lang=body.answer_lang, collections=body.collections)
    return f"/api/ask/pdf/{pid}"


def _log_reads(con, reads: list | None) -> None:
    """The log line where a source was read as older language
    (app/ask/historical.py `said`). The reader sees it as each source's badge
    (`reading` in source_entries), never as a line of the answer: speech
    would speak it, the PDF print it, and the model did not write it
    (architecture, 2026-11-16)."""
    from ..ask import historical
    line = historical.said(reads or [])
    if line:
        db.log_event(con, "info", "chat", line)


def _log_refit(con, e: "llm.ContextExceeded", smaller: AnswerPrompt) -> None:
    db.log_event(con, "info", "chat",
                 f"the answer's prompt was over the chat model's context ({e.requested:,} of "
                 f"{e.available:,} tokens): asked again with {smaller.used} source(s) and "
                 f"{smaller.history} prior turn(s)")


def answer_parts(body: ChatBody, query: str, result: dict, t0: float, *,
                 prompt: AnswerPrompt | None = None, con=None):
    """The answer as it comes from the model: ("sources", entries) first when
    asked, then ("delta", text) and ("keepalive", None) while nothing has
    arrived for KEEPALIVE_S, and ("cut", why) when the stream ended short.
    The answer's log lines are written at its end. Closing the generator
    stops the model writing.

    THE ANSWER'S STREAM, RELAYED FROM A THREAD (2026-10-13: "the answer
    was cut", and nothing had recorded how it ended). `pump` reads the
    endpoint, so this generator never blocks longer than KEEPALIVE_S: while
    nothing has arrived — the cold start, the prompt, a model that thinks
    before it writes — a keepalive goes out instead, which the page ignores
    and anything on the way counts as traffic. And the stream's END is said:
    an answer the endpoint capped, failed or closed early gets a visible
    note and a warn line, where before it ended exactly like a whole one.
    Every answer gets one log line with its size and timing, so the next
    report has a measurement."""
    con = con if con is not None else _log_con()
    if prompt is None:
        prompt = _fit_answer(body, query, result)
    reads = prompt.reads
    q: queue.Queue = queue.Queue()
    stop = threading.Event()

    def pump() -> None:
        p = prompt
        try:
            for attempt in range(CONTEXT_RETRIES + 1):
                it = llm.chat_stream(p.messages, temperature=body.temperature)
                try:
                    first = next(it)
                except StopIteration as s:
                    q.put(("end", s.value))
                    return
                except llm.ContextExceeded as e:
                    # refused before any word: asked again smaller (`_refit`)
                    smaller = _refit(body, query, result, p, e)
                    if smaller is None or attempt == CONTEXT_RETRIES:
                        raise
                    p = smaller
                    q.put(("refit", (smaller, e)))
                    continue
                q.put(("delta", first))
                while not stop.is_set():
                    try:
                        q.put(("delta", next(it)))
                    except StopIteration as s:
                        q.put(("end", s.value))
                        return
                it.close()          # the reader left: the endpoint stops writing
                return
        except BaseException as e:      # noqa: BLE001 — said to the reader below
            q.put(("error", e))
    threading.Thread(target=contextvars.copy_context().run, args=(pump,),
                     name="chat-stream", daemon=True).start()

    chars = 0
    first: float | None = None
    why: str | None = None
    ended = None                     # the stream's end (`llm.StreamEnd`), with where its time went
    written: list[str] = []          # the answer, for its PDF link (sources asked)
    # A BLOCK'S LABEL IS NEVER WRITTEN AS A CITATION (app/ask/citations.py;
    # operator, 2026-12-12: "[reference][1]", "This fix must be architectural")
    cited = citations.Stream()
    used = prompt.used
    if reads:
        # each source read as older language, for its badge on the page
        yield ("reading", [{"n": r.n, "reading": r.badge()} for r in reads])
    yield ("read", used)                 # how many of the sources the answer is given
    if body.sources:
        yield ("sources", source_entries(result["hits"], reads, used))
    try:
        while True:
            try:
                kind, value = q.get(timeout=KEEPALIVE_S)
            except queue.Empty:
                yield ("keepalive", None)
                continue
            if kind == "refit":
                # before any word: the count and the sources said again (a
                # client keeps the last `louise_sources`)
                smaller, e = value
                _log_refit(con, e, smaller)
                reads, used = smaller.reads, smaller.used
                yield ("read", used)
                if body.sources:
                    yield ("sources", source_entries(result["hits"], reads, used))
                continue
            if kind == "delta":
                if first is None:
                    first = time.time() - t0
                value = cited.feed(value)
                if not value:
                    continue
                chars += len(value)
                if body.sources:
                    written.append(value)
                yield ("delta", value)
                continue
            if kind == "error":
                why = f"the endpoint failed ({type(value).__name__}: {value})"
            else:
                ended = value
                if value is None or not value.whole:
                    why = value.why() if value is not None else "the stream said no end"
            break
    except GeneratorExit:
        stop.set()
        raise
    tail = cited.flush()
    if tail:
        chars += len(tail)
        if body.sources:
            written.append(tail)
        yield ("delta", tail)
    _log_reads(con, reads)
    secs = time.time() - t0
    # WHERE THE SECONDS BEFORE ITS FIRST WORD WENT (the Bug session, 2026-11-26:
    # "first word at 5.2 s" and nothing said why): the model's load, the gate,
    # the request to its first token, and the server's own count of the prompt
    spent = llm.timings_said(getattr(ended, "timings", None))
    spent = f" [{spent}]" if spent else ""
    if getattr(ended, "timings", None):
        # the same counts, as numbers, for a caller that keeps them (an
        # admin's query trace, app/ask/query_trace.py): never counted twice
        yield ("timings", dict(ended.timings))
    if why is not None:
        yield ("cut", why)
        db.log_event(con, "warn", "chat",
                     f"answer cut after {chars} chars, {secs:.1f} s: {why}{spent}"[:900])
    elif first is None:
        db.log_event(con, "info", "chat", f"answer: empty, {secs:.1f} s{spent}"[:900])
    else:
        db.log_event(con, "info", "chat",
                     f"answer: {chars} chars in {secs:.1f} s, first word at {first:.1f} s{spent}"[:900])
    timings = dict(result["timings"])
    timings["total"] = round((time.time() - t0) * 1000, 1)
    db.log_query(con, "chat", condense.searched(result, query), "hybrid", body.limit, timings,
                 len(result["hits"]), _source_qualified_ids(result["hits"]))
    if body.sources and written:
        # THE PDF BESIDE THE SOURCES (operator, 2026-11-11: "The links to the
        # origin are available in the list of the sources"): the answer kept
        # for a link a client lists with them (app/ask/ask_pdf.py `keep`)
        yield ("pdf", pdf_link(body, query, "".join(written) + (f"\n[answer cut: {why}]" if why else ""),
                               result, used))


# the web interface's admin acts under the commands' names, answered at once
# (07 §7.4 "The addresses"; app/surfaces/admin_api.py)
from . import admin_api  # noqa: E402
app.include_router(admin_api.router)

# LAST: every command of the tree as one route (07 §7.4, app/surfaces/api_commands.py).
# Registered after every explicit route, which therefore answers first.
from . import api_commands  # noqa: E402
app.include_router(api_commands.router)
