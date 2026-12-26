"""`/api/ask/…` (07 §7.4): `ask`'s verbs over HTTP, one route each, the
body's keys the command's flags without their dashes, the answer the
command's `--json` output; the exit code is the status (0 → 200, 2 → 409,
3 → 503) and the body carries `exit` and the message. And `/api/ask/mcp`,
the MCP server of 05 §5.4 over HTTP (one JSON-RPC request per POST).
Migration step 11."""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, field_validator, model_validator

from app.ask import auth, condense
from app.hold.codex import CodexError

router = APIRouter(prefix="/api/ask", tags=["ask"])
STATUS = {0: 200, 1: 500, 2: 409, 3: 503}


def _answer(fn, *args, **kwargs) -> JSONResponse:
    try:
        return JSONResponse(fn(*args, **kwargs))
    except CodexError as e:
        code = int(getattr(e, "exit_code", 2))
        return JSONResponse({"exit": code, "error": str(e)}, status_code=STATUS.get(code, 500))


class Turn(BaseModel):
    """One earlier message of the conversation (`history`)."""
    role: Literal["user", "assistant"]
    content: str = Field(max_length=40_000)


class SearchBody(BaseModel):
    query: str
    collections: list[str] | None = None
    space: str | None = None
    filters: dict[str, Any] | None = None
    limit: int = Field(10, ge=1, le=100)
    rerank_depth: int = Field(50, ge=1, le=300)
    as_of: str | None = None
    freshness: bool = False
    #: an EU act's past asked for: its versions the collection lacks, fetched
    #: now, bounded (05 §5.3 `versions`, app/ask/history.py); `history` until 2026-12-26
    versions: bool = False
    #: the conversation before the question, oldest first: a follow-up is
    #: searched standing alone (app/ask/condense.py)
    history: list[Turn] = Field(default_factory=list, max_length=2 * condense.TURNS)
    #: the reader's Speed, the Quick text search, one leg alone, "show results in" (05 §5.4)
    speed: bool = False
    quick: bool = False
    mode: Literal["hybrid", "fts", "dense", "catalog"] = "hybrid"
    show_in: str | None = Field(None, max_length=8)
    translate: bool = False
    #: the language scope: "main", "extended" or "all" (True: "all"; 2026-12-12)
    all_languages: Literal["main", "extended", "all"] | bool = False
    #: the annotations collections consulted, by local name; None = every
    #: one held, [] = none (05 §5.3) — as the MCP tool takes it
    annotations: list[str] | None = None
    # the search's kind (docs/notes/fact-fiction-search.md): facts leave out
    # literary works, literature keeps them alone, all is every result; auto
    # (the default) decides from the question, and the result says which
    kind: Literal["auto", "facts", "literature", "all"] = "auto"
    # WHAT THE SEARCH LOOKS IN (operator, 2026-12-25; docs/notes/
    # text-image-search.md): the text (today's search), the images alone,
    # or both fused
    search_in: Literal["text", "images", "both"] = "text"

    @field_validator("history", mode="before")
    @classmethod
    def _not_the_old_switch(cls, v: Any) -> Any:
        if isinstance(v, bool):
            from app.ask import results
            raise ValueError(results.HISTORY_RENAMED)
        return v


def searched(body: SearchBody, keep=None) -> dict[str, Any]:
    """`louise_search` as a body asks it: this route's answer, and the relay's
    `result` event (07 §7.4)."""
    from app.ask import results
    return results.search(body.query, keep=keep, **{
        **{k: getattr(body, k) for k in type(body).model_fields if k not in ("query", "history")},
        "history": [t.model_dump() for t in body.history]})


@router.post("/search")
async def search(body: SearchBody, request: Request) -> Response:
    """Stopped when its caller goes (app/ask/cancel.py); its result kept for
    the answer that names its `search_id` (app/ask/kept.py)."""
    from app.ask import cancel, debug_log, kept, query_trace
    who, admin = query_trace.viewer_of(request)
    try:
        out = await cancel.while_connected(request, query_trace.run, "ask:search", who, admin, body.query,
                                           searched, body, kept.keep_search)
    except cancel.Cancelled:
        return Response(status_code=499)
    except CodexError as e:
        code = int(getattr(e, "exit_code", 2))
        return JSONResponse({"exit": code, "error": str(e)}, status_code=STATUS.get(code, 500))
    debug_log.note(stages=out.get("timings"))
    return JSONResponse(out)


class ChatBody(BaseModel):
    question: str
    collections: list[str] | None = None
    history: list[dict[str, Any]] | None = None
    answer_lang: str | None = None   # ISO code: answer in it; else the question's language
    # ISO code: the answer's language for a question written in no language
    # (a name alone); none, the node's `[ask] answer_lang` (operator, 2026-12-16)
    default_lang: str | None = None
    # the reader's Speed: without it (Quality) older sources are read by
    # their language's reader (app/ask/historical.py), as on /v1/chat/completions
    speed: bool = False


@router.post("/chat")
async def chat(body: ChatBody, request: Request) -> JSONResponse:
    """`ask chat` over HTTP (05 §5.4; 07 §7.4): the answer with every tool
    call made and what it returned. `/v1/chat/completions` stays what it
    was — retrieval then an answer, for clients that speak that protocol."""
    import json
    from starlette.concurrency import run_in_threadpool
    from app.ask import query_trace
    from app.ask import chat as chat_mod
    who, admin = query_trace.viewer_of(request)
    try:
        out = await run_in_threadpool(query_trace.run, "ask:chat", who, admin, body.question,
                                      chat_mod.ask, body.question, collections=body.collections,
                                      history=body.history, answer_lang=body.answer_lang,
                                      speed=body.speed, default_lang=body.default_lang)
    except CodexError as e:
        code = int(getattr(e, "exit_code", 2))
        return JSONResponse({"exit": code, "error": str(e)}, status_code=STATUS.get(code, 500))
    return JSONResponse(json.loads(json.dumps(out, default=str)))


class PdfBody(BaseModel):
    """`ask pdf` over HTTP: a question Louise answers, or — with `answer` —
    a client's own answer and the hits it used (`references`, as
    `louise_search` gives them)."""
    question: str
    collections: list[str] | None = None
    answer_lang: str | None = None
    paper: str = "a4"
    tz: str | None = None
    answer: str | None = None
    references: list[dict[str, Any]] | None = None
    #: a page's settings for this question, said in the header line (07 §7.4)
    mode: str | None = Field(default=None, max_length=32)
    results: int | None = Field(default=None, ge=0, le=10_000)
    reranked_from: int | None = Field(default=None, ge=0, le=100_000)


@router.post("/pdf")
async def pdf(body: PdfBody, request: Request):
    """`ask pdf` over HTTP (operator, 2026-11-11: the PDF "available through
    the other interfaces too"; app/ask/ask_pdf.py): the question, the answer and
    every reference with the link to its original source, as the Ask page
    saves it; A4 or Letter. 503 while the layouts are taken or where the
    image has no PDF library."""
    from starlette.concurrency import run_in_threadpool
    from app.ask import ask_pdf
    from app.ask import chat as chat_mod
    if body.paper not in ask_pdf.PAPER:
        return JSONResponse({"exit": 2, "error": f"paper is one of {', '.join(ask_pdf.PAPER)}"}, status_code=409)
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme).split(",")[0].strip()
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc)
    base = f"{proto}://{host.split(',')[0].strip()}"

    def make():
        if body.answer is not None:
            doc = ask_pdf.from_given(body.question, body.answer, body.references or [], paper=body.paper,
                                     tz=body.tz, answer_lang=body.answer_lang, collections=body.collections)
        else:
            from app.ask import query_trace
            who, admin = query_trace.viewer_of(request)
            out = query_trace.run("ask:pdf", who, admin, body.question, chat_mod.ask, body.question,
                                  collections=body.collections, answer_lang=body.answer_lang, passages=True)
            doc = ask_pdf.from_chat(body.question, out, paper=body.paper, tz=body.tz, collections=body.collections)
        doc = doc.model_copy(update={k: getattr(body, k) for k in ("mode", "results", "reranked_from")
                                     if getattr(body, k) is not None})
        return ask_pdf.make(doc, base_url=base)
    try:
        name, data = await run_in_threadpool(make)
    except CodexError as e:
        code = int(getattr(e, "exit_code", 2))
        return JSONResponse({"exit": code, "error": str(e)}, status_code=STATUS.get(code, 500))
    except (ask_pdf.Busy, ask_pdf.Unavailable) as e:
        return JSONResponse({"exit": 3, "error": str(e)}, status_code=503)
    return Response(data, media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


@router.get("/pdf/{pid}")
async def pdf_kept(pid: str, request: Request, paper: str = "a4", tz: str | None = None):
    """The PDF of an answer `/v1/chat/completions` kept for its sources list
    (`louise_pdf`; app/ask/ask_pdf.py `keep`): 404 — saying why — for one no
    longer kept."""
    from starlette.concurrency import run_in_threadpool
    from app.ask import ask_pdf
    if paper not in ask_pdf.PAPER:
        return JSONResponse({"exit": 2, "error": f"paper is one of {', '.join(ask_pdf.PAPER)}"}, status_code=409)
    got = ask_pdf.kept(pid)
    if got is None:
        return JSONResponse({"exit": 2, "error": "this answer is no longer kept (24 hours have passed, or the "
                                                 "node restarted): ask the question again for its PDF"},
                            status_code=404)
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme).split(",")[0].strip()
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc)
    doc = ask_pdf.from_given(got["question"], got["answer"], got["hits"], paper=paper, tz=tz,
                             answer_lang=got["answer_lang"], collections=got["collections"])
    try:
        name, data = await run_in_threadpool(ask_pdf.make, doc, base_url=f"{proto}://{host.split(',')[0].strip()}")
    except (ask_pdf.Busy, ask_pdf.Unavailable) as e:
        return JSONResponse({"exit": 3, "error": str(e)}, status_code=503)
    return Response(data, media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


class LookupBody(BaseModel):
    id: str


@router.post("/lookup")
async def lookup(body: LookupBody, request: Request) -> JSONResponse:
    from app.ask import query_trace
    from app.ask import lookup as lookup_mod
    who, admin = query_trace.viewer_of(request)
    return _answer(query_trace.run, "ask:lookup", who, admin, body.id, lookup_mod.lookup, body.id)


class PlacesBody(BaseModel):
    """A position, as a phone's GPS and compass give it. In the body, never in
    the address: an address is written to access logs."""
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    #: degrees from true north the reader faces, and the position's error in metres
    heading: float | None = Field(None, ge=0, le=360)
    accuracy: float | None = Field(None, ge=0)
    #: the names' language, as a phone says it: with its settings, "en-DE-u-fw-mon-mu-celsius" (operator's phone, 2026-12-26)
    lang: str | None = Field(None, max_length=128)
    #: how many places: a guide takes more, to go on from one to the next
    limit: int = Field(8, ge=1, le=50)


@router.post("/places", dependencies=[Depends(auth.require_named_client)])
def places(body: PlacesBody) -> JSONResponse:
    """What is around the reader (app/ask/places.py). Not traced: a position is nobody's log line."""
    from app.ask import places as places_mod, results
    return _answer(places_mod.around, results._root(), body.latitude, body.longitude, heading=body.heading,
                   accuracy=body.accuracy, lang=body.lang, limit=body.limit)


class StreetsBody(BaseModel):
    """A position, in the body as `PlacesBody`'s, and how far around it."""
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    radius_m: float = Field(1000, ge=100, le=20_000)


@router.post("/streets", dependencies=[Depends(auth.require_named_client)])
def streets(body: StreetsBody) -> JSONResponse:
    """The streets and waters to draw around the reader (app/ask/streets.py). Not traced, as `places`."""
    from app.ask import streets as streets_mod
    from app.store import config
    return _answer(streets_mod.around, config.louise_root(), body.latitude, body.longitude, body.radius_m)


class RouteBody(BaseModel):
    """Where the reader is and where they go: a name, or a position (one taken from `others`, or the same again
    from another place on the way). In the body, as `PlacesBody`'s."""
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    to: str | None = Field(None, min_length=1, max_length=200)
    to_latitude: float | None = Field(None, ge=-90, le=90)
    to_longitude: float | None = Field(None, ge=-180, le=180)
    lang: str | None = Field(None, max_length=128)

    @model_validator(mode="after")
    def _one_end(self) -> "RouteBody":
        at = (self.to_latitude is not None, self.to_longitude is not None)
        if at[0] != at[1] or (self.to is None) != at[0]:
            raise ValueError("name the place in `to`, or give `to_latitude` and `to_longitude`")
        return self


@router.post("/route", dependencies=[Depends(auth.require_named_client)])
def route(body: RouteBody) -> JSONResponse:
    """The way a car drives to a place (app/ask/route.py). Not traced, as `places`."""
    from app.ask import results, route as route_mod
    from app.store import config
    return _answer(route_mod.to, config.louise_root(), results._root(), body.latitude, body.longitude, name=body.to,
                   at=None if body.to_latitude is None else (body.to_latitude, body.to_longitude), lang=body.lang)


class TraverseBody(BaseModel):
    id: str
    relation: str | None = None
    depth: int = Field(1, ge=1, le=6)
    collection: str | None = None
    resolve_in: list[str] | None = None


@router.post("/traverse")
async def traverse(body: TraverseBody, request: Request) -> JSONResponse:
    from starlette.concurrency import run_in_threadpool
    from app.ask import query_trace
    from app.ask import traverse as traverse_mod
    who, admin = query_trace.viewer_of(request)
    try:
        out = await run_in_threadpool(query_trace.run, "ask:traverse", who, admin, body.id,
                                      traverse_mod.traverse, body.id, relation=body.relation,
                                      depth=body.depth, collection=body.collection, resolve_in=body.resolve_in)
    except CodexError as e:
        code = int(getattr(e, "exit_code", 2))
        return JSONResponse({"exit": code, "error": str(e)}, status_code=STATUS.get(code, 500))
    return JSONResponse(out)


@router.get("/facets/{collection}")
async def facets(collection: str, field: str | None = None, under: str | None = None) -> JSONResponse:
    from starlette.concurrency import run_in_threadpool
    from app.ask import facets as facets_mod
    try:
        out = await run_in_threadpool(facets_mod.listing, collection, field, under)
    except CodexError as e:
        code = int(getattr(e, "exit_code", 2))
        return JSONResponse({"exit": code, "error": str(e)}, status_code=STATUS.get(code, 500))
    return JSONResponse(out)


#: a plate over this many bytes is sent in pieces (`figures.stream_figure`), never held whole
STREAMED_OVER = 32 << 20


@router.get("/figure")
async def figure(collection: str, uid: str, hash: str, download: bool = False, view: bool = False):
    """07 §7.4's one route that is not JSON: a plate's bytes and its
    `Content-Type`, never base64 — a search result carries the hash, and a
    client fetches the picture beside the chunk that cited it.

    08 §8.7 (amended 2026-10-25, "Every plate"): every plate is carried and
    served, and only a DISPLAYABLE one — jpeg or png, which the bytes really
    are, within the byte and declared-megapixel caps — is answered inline
    under its type. Any other answers 415 with the reason and no bytes,
    unless `download=1` asks for the file: then, and for any plate asked
    that way, `application/octet-stream` with `Content-Disposition:
    attachment` — never inline, never `image/svg+xml` — so a browser saves
    it and never renders it. `nosniff` on both, so neither is re-typed.

    A VIEW (05 §5.3, amended 2026-11-30, the operator: "the preview
    thumbnail for the met go in the collection"): `view=1` on a JPEG or PNG
    plate answers the PNG of at most `preview.VIEW_SIDE` a side this node
    renders of it (`preview.view`), by the same caps, child and cache.

    A PREVIEW (08 §8.7, amended 2026-11-26; operator: "we must show pictures
    in the results as it is done for gutenberg collection", "Option A"): a
    plate whose record names a type a preview is rendered for — TIFF — is
    answered inline as the PNG this node renders from it (app/ask/preview.py:
    a child process, the header's caps before any pixel), with
    `X-Louise-Preview` saying so; where none can be rendered, 415 with the
    reason, as for any plate that is not displayable — 503 with
    `Retry-After` where it is the moment's (every renderer busy, not done in
    time). Its own bytes are `download=1`'s. NO plate's bytes are read here
    before its type and its length — the container's word — say it will be
    shown, and a download over `STREAMED_OVER` is sent in pieces, its last
    held back until the whole is its hash: EUR-Lex's largest is 565 MB and
    the web's budget is under 1 GB."""
    from fastapi.responses import Response, StreamingResponse
    from starlette.concurrency import run_in_threadpool
    from app.ask import figures as figures_mod, preview as preview_mod
    from app.hold import figures as fig
    nosniff = {"X-Content-Type-Options": "nosniff"}
    try:
        path, want, entry, _tree = await run_in_threadpool(figures_mod.figure_place, collection, uid, hash)
        media = str(entry.get("media_type") or "")
        # A VIEW (05 §5.3, amended 2026-11-30): `view=1` on a JPEG or PNG plate
        # answers the PNG this node renders of it at the result's preview size,
        # kept as derived cache, never published; as a TIFF's preview is
        renders = (media in preview_mod.PREVIEW_OF) or (view and media in preview_mod.VIEW_OF)
        if not download and renders:
            make = preview_mod.png if media in preview_mod.PREVIEW_OF else preview_mod.view
            try:
                png = await run_in_threadpool(make, collection, uid, hash)
            except preview_mod.NotPreviewableNow as e:
                # the moment's — every renderer busy, not done in time: asked again, it may be made
                return JSONResponse({"exit": 3, "error": f"no preview just now: {e}; ask with download=1 "
                                                         f"for the file"},
                                    status_code=503, headers={**nosniff, "Retry-After": str(e.after_s)})
            except preview_mod.NotPreviewable as e:
                return JSONResponse({"exit": 2, "error": f"not displayable: {e}; ask with download=1 for the file"},
                                    status_code=415, headers=nosniff)
            return Response(content=png, media_type="image/png", headers={
                **nosniff, "X-Louise-Preview": f"a preview rendered by this node from the plate's {media}; "
                                               f"download=1 answers the plate itself"})
        # its length by the CONTAINER's word, before any of its bytes: 404 where it is not held
        size = await run_in_threadpool(figures_mod.held_size, path, want)
        if download and size > STREAMED_OVER:
            # in pieces, hashed as it goes and held to that length: a plate that
            # is not its hash fails the transfer
            name = figures_mod.download_name(hash, media)
            return StreamingResponse(fig.stream_figure(path, want), media_type="application/octet-stream",
                                     headers={**nosniff, "Content-Length": str(size),
                                              "Content-Disposition": f'attachment; filename="{name}"',
                                              "Content-Security-Policy": "sandbox"})
        if not download:
            # refused on what the record and the container say, BEFORE its bytes
            # are read: a plate that will not be shown is not held to find that out
            why = figures_mod.placed_not_displayable(media, size)
            if why is not None:
                return JSONResponse({"exit": 2, "error": f"not displayable: {why}; ask with download=1 for "
                                                         f"the file"}, status_code=415, headers=nosniff)
        data = await run_in_threadpool(figures_mod.placed_bytes, path, want)
    except figures_mod.FigureNotServed as e:
        return JSONResponse({"exit": 2, "error": str(e)}, status_code=e.status)
    except CodexError as e:
        code = int(getattr(e, "exit_code", 2))
        return JSONResponse({"exit": code, "error": str(e)}, status_code=STATUS.get(code, 500))
    if download:
        name = figures_mod.download_name(hash, media)
        return Response(content=data, media_type="application/octet-stream",
                        headers={**nosniff, "Content-Disposition": f'attachment; filename="{name}"',
                                 "Content-Security-Policy": "sandbox"})
    why = figures_mod.not_displayable(data, media)
    if why is not None:
        return JSONResponse({"exit": 2, "error": f"not displayable: {why}; ask with download=1 for the file"},
                            status_code=415, headers=nosniff)
    return Response(content=data, media_type=media, headers=nosniff)


@router.post("/mcp")
async def mcp_route(request: Request) -> JSONResponse:
    """The MCP server over HTTP — the Streamable HTTP transport with JSON
    answers: one JSON-RPC message in, its response out, 202 and no body for
    a notification. A client that sends a batch gets the batch's answers."""
    from starlette.concurrency import run_in_threadpool
    from app.ask import mcp
    try:
        message = await request.json()
    except ValueError:
        return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "not JSON"}},
                            status_code=400)
    from app.ask import query_trace
    call = mcp.traced(*query_trace.viewer_of(request))
    if isinstance(message, list):
        answers = [r for r in [await run_in_threadpool(mcp.handle, m, call=call) for m in message] if r is not None]
        return JSONResponse(answers) if answers else Response(status_code=202)
    response = await run_in_threadpool(mcp.handle, message, call=call)
    if response is None:
        return Response(status_code=202)
    return JSONResponse(response)


@router.get("/mcp")
async def mcp_stream() -> Response:
    """No server-initiated stream: the tools answer the request that called
    them (the transport allows 405 here)."""
    return Response(status_code=405, headers={"Allow": "POST"})
