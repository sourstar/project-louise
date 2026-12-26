"""The Library's, the Network's, the System's and the users' acts over the
API, under the names of the commands (07 §7.4 "The addresses", amended
2026-12-26): what the web interface calls, and a script or the phone client
may call the same way.

Each answers when the act is written (200); the worker takes it up at its next
round. A body with a key only the command of that name knows, or without the
key the act needs, is that command's: queued (202, app/surfaces/api_commands.py
`queued`). The collection is named by the `collection` key — in the body, or in
the query of a GET and of a raw body — never in the path.

Thin (07 §7.4): the functions are the old pages' (app/surfaces/web.py) until
the old web interface goes; then they come here. An act refused by a rule is
409, one that does not read 400."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from ..ask import auth
from ..engines import collection_file, collections as collections_mod
from ..store import db, display_names, node_state, platform_config
from . import web
from .api_commands import queued

router = APIRouter(dependencies=[Depends(auth.require_admin), Depends(auth.require_named_client)])


class Named(BaseModel):
    """A body of its own keys and no other."""
    model_config = ConfigDict(extra="forbid")
    collection: str


class Command(BaseModel):
    """A body that is a command's: a key not declared here is the command's own."""
    model_config = ConfigDict(extra="allow")
    collection: str | None = None

    def values(self) -> dict[str, Any]:
        return {k: v for k, v in self.model_dump(exclude_unset=True).items() if v is not None}


def _ruled(fn, *args: Any) -> Any:
    """An act of the old pages, whose refusals by a rule answered 400."""
    try:
        return fn(*args)
    except HTTPException as e:
        if e.status_code != 400:
            raise
        raise HTTPException(409, e.detail) from None


# ---- the Library and the Archive -------------------------------------------------

@router.get("/api/hold/collection/cards")
def cards(collection: str | None = None):
    """Every card of the Library and the Archive, or one collection's."""
    out = web.library_cards(collection)
    out["archive"] = [a for a in web.archive_cards() if collection in (None, a["name"])]
    if collection is not None:
        for k in ("locked", "refused"):
            out[k] = [x for x in out[k] if x["name"] == collection]
        if not any(out[k] for k in ("shelves", "annotations", "archive", "locked", "refused")):
            raise HTTPException(404, f"{collection}: no such collection on this node")
    return out


def _as_set(key: str, value: Any) -> str:
    """A JSON value as `--set KEY=VALUE` writes it; null takes the key out."""
    if value is None:
        return "all" if key == "embed_slices" else ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (str, int, float)):
        return str(value).strip()
    if isinstance(value, list) and value and all(isinstance(v, str) and "," not in v for v in value):
        return ",".join(dict.fromkeys(value))
    raise HTTPException(400, f"{key}: a string, a number, true or false, a list of one name or more, or null")


class ConfigApply(Command):
    #: {key: value}, `null` to take the key out; or the command's KEY=VALUE list
    set: dict[str, Any] | list[str] | str | None = None


@router.post("/api/hold/config/apply")
def config_apply(body: ConfigApply):
    """`hold config apply --set …` (07 §7.8): the values written together into
    the collection's file, through its one writer, or nothing. An embed mode is
    in force at once where the manifest is free, else within a round."""
    if body.model_extra or not body.set or not body.collection:
        return queued("hold config apply", body.values())
    name = body.collection
    try:
        if isinstance(body.set, dict):
            values = {collection_file.ALIASES.get(k, k): _as_set(k, v) for k, v in body.set.items()}
            unknown = sorted(set(values) - set(collection_file.SETTABLE))
            if unknown:
                raise HTTPException(400, f"{', '.join(unknown)}: not a value of a collection's file; "
                                         f"the keys are {collection_file.accepted()} (07 §7.8)")
        else:
            values = collection_file.parse_assignments([body.set] if isinstance(body.set, str) else body.set)
        held = collections_mod.locked_by_name(name) or web._held_or_404(name, locked_ok=True)
        if values.get("embed_slices", "all") not in ("", "all"):
            _ruled(web.check_embed_slices, held, values["embed_slices"].split(","))
        if values.get("embed_figures"):
            _ruled(web.check_embed_images, held)
        if "\n" in values.get("title", "") or "\r" in values.get("title", ""):
            raise HTTPException(400, "a name is one line")
        out = collection_file.set_values(name, values)
    except collection_file.SetRefused as e:
        raise HTTPException(409, str(e)) from None
    display_names.invalidate()
    also = out.get("also") or {}
    mode = _mode_now(name) if "embed" in values or "embed" in also else None
    applied_now = db.embed_mode_now(held, mode) if mode else True
    if mode or "share" in values or "share" in also or {"locked", "state"} & set(values):
        _digest()
    notes = node_state.embedding_blockers(name, mode) if mode and mode != "off" else []
    return {"ok": True, "collection": name, "set": out["set"], "also": also, "applied_now": applied_now,
            "label": display_names.label(name), "blocked": notes}


def _digest() -> None:
    try:
        node_state.request_digest()       # 04 §4.5: what this node serves changed
    except Exception:   # noqa: BLE001 — the hourly digest says it anyway
        pass


def _mode_now(name: str) -> str | None:
    """The embed mode the worker resolves from the file as it now reads
    (invariant 10); None where the collection is not served."""
    after = collections_mod.by_name(name)
    return None if after is None else collections_mod.desired_embed_mode(after)[0]


@router.post("/api/hold/collection/lock")
def collection_lock(body: Command):
    return _lock(body, True)


@router.post("/api/hold/collection/unlock")
def collection_unlock(body: Command):
    return _lock(body, False)


def _lock(body: Command, locked: bool):
    if body.model_extra or not body.collection:
        return queued(f"hold collection {'lock' if locked else 'unlock'}", body.values())
    return _ruled(web.collection_lock_box, body.collection, web.LockBody(locked=locked))


class State(Command):
    state: str | None = None
    apply: bool = False


@router.post("/api/hold/collection/state")
def collection_state(body: State):
    """Without `apply`, what the change would do, nothing written."""
    if body.model_extra or not body.collection or not body.state:
        return queued("hold collection state", body.values())
    if not body.apply:
        return _ruled(web.collection_state_plan, body.collection, body.state)
    return _ruled(web.collection_state_change, body.collection, web.StateBody(to=body.state))


@router.post("/api/hold/collection/ask-again")
def collection_ask_again(body: Command):
    if body.model_extra or not body.collection:
        return queued("hold collection ask-again", body.values())
    return web.collection_ask_again(body.collection)


@router.get("/api/hold/collection/terms")
def collection_terms(collection: str):
    return web.collection_terms(collection)


class Ack(Command):
    terms_sha256: str | None = None


@router.post("/api/hold/collection/ack")
def collection_ack(body: Ack):
    """The terms acknowledged, of the text read, by its hash. The command
    acknowledges by `yes`: queued."""
    if body.model_extra or not body.collection or not body.terms_sha256:
        if body.terms_sha256:
            raise HTTPException(400, "terms_sha256 names the text read, for one `collection`; it goes with "
                                     "no other key")
        return queued("hold collection ack", body.values())
    return web.collection_ack(body.collection, web.AckBody(terms_sha256=body.terms_sha256))


@router.post("/api/node/resume")
def node_resume(body: Command):
    """One collection resumed; with none named, the node: the command's."""
    if body.model_extra or not body.collection:
        return queued("node resume", body.values())
    return web.collection_resume(body.collection)


@router.post("/api/node/unfreeze")
def node_unfreeze(body: Command):
    if body.model_extra or not body.collection:
        return queued("node unfreeze", body.values())
    return web.collection_unfreeze(body.collection)


class Grow(Named, web.GrowBody):
    pass


class GrowRead(Named, web.ReadGrowBody):
    pass


@router.post("/api/hold/collection/grow/plan")
def grow_plan(body: Grow):
    return web.grow_plan(body.collection, body)


@router.post("/api/hold/collection/grow/run")
def grow_run(body: Grow):
    return web.grow_run(body.collection, body)


@router.post("/api/hold/collection/grow/read")
def grow_read(body: GrowRead):
    return web.grow_read(body.collection, body)


@router.post("/api/hold/collection/discover")
def discover(body: Named):
    return web.library_discover(body.collection)


class Reset(Named, web.LibraryResetBody):
    pass


@router.post("/api/hold/collection/reset")
def reset(body: Reset):
    return web.library_reset(body.collection, body)


class Remove(Named, web.RemoveBody):
    pass


@router.post("/api/hold/collection/remove")
def remove(body: Remove):
    return web.collection_remove(body.collection, body)


class BundleExport(Named, web.BundleExportBody):
    pass


@router.post("/api/hold/bundle/export")
def bundle_export(body: BundleExport):
    return web.collection_bundle_export(body.collection, body)


@router.get("/api/hold/bundle/export/{job_id}")
def bundle_download(job_id: int):
    """The bundle a done export job built, once (409 while it runs)."""
    from ..node import jobs
    job = jobs.get(job_id)
    if job is None or job.kind != jobs.EXPORT:
        raise HTTPException(404, f"no export job {job_id}")
    return web.collection_bundle_download(str(job.args.get("collection")), job_id)


@router.post("/api/hold/bundle/import")
async def bundle_import(request: Request, collection: str, filename: str = "upload.tar.gz"):
    """A bundle's tar.gz as the raw body."""
    return await web.collection_bundle_import(collection, request, filename)


# ---- the Network --------------------------------------------------------------------

router.get("/api/node/bandwidth/stream")(web.bandwidth_stream)
router.post("/api/node/bandwidth/override")(web.set_bandwidth_override)
router.get("/api/share/seeding/show")(web.seeding_members)
router.get("/api/node/identity/show")(web.get_fetch_identity)


class Identity(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str | None = None          # None or blank: the peer id again


@router.post("/api/node/identity/set")
def identity_set(body: Identity):
    return web.set_fetch_identity(web.FetchIdentityBody(identity=body.text))


# ---- the System -----------------------------------------------------------------------

@router.get("/api/node/log")
def node_log(limit: int = 60):
    return {"events": web._recent_events_all(max(1, min(limit, 1000)))}


@router.get("/api/node/cards")
def node_cards():
    """The GPU panel: each card with its models, its memory's bar and its
    paging in system RAM, and what they gave (app/engines/gpu.py)."""
    ctx = web.gpu_context()
    cards_, bar, paging, name = (ctx.pop(k) for k in ("cards", "model_bar", "paging", "process_name"))
    ctx["models"] = _models_said(ctx.get("models"))
    ctx["throughput"] = _throughput_said(ctx.get("throughput"))
    devices = []
    for d in ctx.pop("devices", None) or ():
        here = cards_.get(d.pdev)
        devices.append({**jsonable_encoder(d), "used": d.used, "free": d.free, "used_pct": d.used_pct,
                        "attributed": d.attributed, "unattributed": d.unattributed, "models": _models_said(here),
                        "bar": bar(here, d.vram_total, d.used) if here else None,
                        "paging": paging(d) if d.vram_total else None,
                        "processes": [{**jsonable_encoder(p), "name": name(p), "pushed_off": d.pushed_off(p)}
                                      for p in d.processes]})
    return {**ctx, "devices": devices, **{k: [_model_said(r) for r in cards_.get(k) or ()] for k in ("cpu", "unplaced")}}


def _model_said(row) -> dict[str, Any]:
    """A model on a card with what its row works out (app/engines/gpu_models.py `ModelRow`)."""
    return {**jsonable_encoder(row), "louise": row.louise, "shown": row.shown}


def _models_said(models: dict | None) -> dict | None:
    return models and {**models, "rows": [_model_said(r) for r in models.get("rows") or ()]}


def _throughput_said(shown: dict | None) -> dict | None:
    """What the cards gave (app/rage/bench.py `shown`), the rates with the counts."""
    if not shown:
        return None
    return {**shown, "now": shown["now"].to_dict(), "levels": [lv.to_dict() for lv in shown["levels"]]}


def _text(form: dict[str, Any], keys, what: str) -> dict[str, str]:
    unknown = sorted(set(form) - set(keys))
    if unknown:
        raise HTTPException(400, f"{', '.join(unknown)}: not {what}; they are {', '.join(keys)}")
    bad = [k for k, v in form.items() if v is not None and (isinstance(v, bool) or not isinstance(v, (str, int, float)))]
    if bad:
        raise HTTPException(400, f"{', '.join(bad)}: a string, or null for the default")
    return {k: "" if v is None else str(v) for k, v in form.items()}


@router.post("/api/node/models/set")
def models_set(body: dict[str, Any]):
    """The node's models (`GET /api/node/show`, `system.models`), each field
    given: null or empty, its default again. In force at the next request."""
    from ..ask import voice
    form = _text(body, [f for f, _, _ in web.MODEL_FIELDS], "a model of the node")
    try:
        said = web.set_models(form)
    except (ValueError, *voice.LOAD_ERRORS) as e:
        raise HTTPException(409, str(e)) from None
    return {"ok": True, "changed": said, "models": web._node_models()}


@router.post("/api/node/modes/set")
def modes_set(body: dict[str, Any]):
    """What each mode of use sets (`system.modes`): its network choice, its
    network budget, embed mode's embedding choice. The switch is `/api/mode`."""
    from ..ask import voice
    form = _text(body, platform_config.MODES_KEYS, "a setting of a mode")
    try:
        changed = web.set_modes(form)
    except (ValueError, *voice.LOAD_ERRORS) as e:
        raise HTTPException(409, str(e)) from None
    return {"ok": True, "changed": changed, "modes": web._node_modes()}


@router.post("/api/node/pins/clear")
def pins_clear():
    from ..engines import model_pins
    n = model_pins.clear_failures()
    model_pins.node_event("info", f"model pins: {n} failure(s) cleared from the System page "
                                  f"(kept in state/model-pins.json)")
    return {"ok": True, "cleared": n, "model_pins": web._model_pins()}


# ---- the users ------------------------------------------------------------------------

@router.get("/api/users")
def users():
    """The accounts, the readers with no account, and what each may be given
    or have hidden."""
    from ..ask import users as users_mod
    return {**web.users_list(), "guest": web._users_call(users_mod.load_guest).public(), **web.user_choices()}


def _once(fn):
    """A token is printed once: never kept on the way."""
    from functools import wraps

    @wraps(fn)
    def answered(*args: Any, **kw: Any) -> JSONResponse:
        return JSONResponse(jsonable_encoder(fn(*args, **kw)), headers={"Cache-Control": "no-store"})
    return answered


router.post("/api/users")(_once(web.users_add))
router.patch("/api/users/{name}")(web.users_patch)
router.add_api_route("/api/users/{name}", web.users_remove, methods=["DELETE"])
router.post("/api/users/{name}/reissue")(_once(web.users_reissue))
router.post("/api/users/{name}/revoke")(web.users_revoke)
router.patch("/api/guest")(web.guest_patch)
