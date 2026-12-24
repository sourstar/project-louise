"""WHAT A COLLECTION'S CARD SAYS (docs/notes/architecture-layout.md §5.5): the
whole card from one place, for the command that prints it, the API that
returns it and the page that renders it. It was assembled by the page itself
(app/surfaces/web.py), which nothing but the HTTP app imports, so no command printed
that part from the same code.

The stages are app/hold/status.py's, as before; the fetch, the archive, the queue,
the pictures and the descriptions are read here."""
from __future__ import annotations

import json
import re
import os
import sqlite3
import threading
import time
import traceback
from pathlib import Path
from ..engines import collections as collections_mod
from ..store import config, db, node_state
from ..store import display_names
from ..acquire import claim
from ..acquire import engine as acquire_engine
from ..acquire import spec as acquire_spec
from ..acquire.specs import ACQUIRE_REGISTRY
from ..verify import backend_gate
from ..rage import fetch_progress
from ..store import live_counts
from ..hold import status as status_mod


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
#: current benchmark in token/s or chunk/s disappeared"), per collection,
#: over the card record's last RATE window. IN TOKENS A SECOND (operator,
#: 2026-12-20: chunks a second "is highly misleading because the chunk is
#: not a unit that has the same size across the collections"; "C") wherever
#: every answer of the window stated its tokens; chunks a second only where
#: the encoder's server states none — said as what it is, never a guess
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
    if not speeds or _reading_only.get():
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
    from ..rage import card_record
    speeds: dict[str, float] = {}
    chunks: dict[str, float] = {}
    tokens: dict[str, float] = {}
    try:
        got = card_record.gpu_time(card_record.read(now - _GPU_SPEED_WINDOW_S, now))
        speeds = {name: docs / sec for name, (docs, sec) in got.items()
                  if docs > 0 and sec >= _GPU_SPEED_MIN_S}
        last = list(card_record.read(now - _CHUNK_RATE_WINDOW_S, now))
        chunks = _chunks_a_second(last, now)
        tokens = _tokens_a_second(last, now)
    except Exception:   # noqa: BLE001 — telemetry never fails a page
        speeds = {}
    _keep_speeds(speeds, now)
    merged = {k: float(v[0]) for k, v in _kept_speeds().items()}
    merged.update(speeds)
    with _gpu_speed_lock:
        _gpu_speed_memo.update(at=now, speeds=merged, chunks=chunks, tokens=tokens)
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


def _tokens_a_second(rows, now: float) -> dict[str, float]:
    """Tokens embedded a second, per collection, over the rows given (the
    card record's `tokens`, as the encoder's server stated them) — only
    for a collection every answer of the rows stated them for: a part of
    its tokens over the whole span would be a rate that reads low."""
    from ..rage import card_record
    told: dict[str, int] = {}
    untold: set[str] = set()
    first = None
    for row in rows:
        first = row.get("t", now) if first is None else first
        for g in (row.get("gates") or {}).values():
            if not isinstance(g, dict):
                continue
            for _model, name, (tokens, _texts, _seconds, missing) in card_record.stated_of(g):
                told[name] = told.get(name, 0) + tokens
                if missing:
                    untold.add(name)
    span = max(1.0, now - float(first)) if first is not None else 0.0
    return {k: v / span for k, v in told.items() if v > 0 and span and k not in untold}


def _chunk_rate(name: str) -> str | None:
    """The current benchmark of a collection: '41.200 tokens/s' where its
    encoder's server states them, '34.2 chunks/s' where it does not, or None."""
    _gpu_speeds()
    with _gpu_speed_lock:
        t = (_gpu_speed_memo.get("tokens") or {}).get(name)
        r = (_gpu_speed_memo.get("chunks") or {}).get(name)
    if t:
        return f"{t:,.0f} tokens/s".replace(",", ".")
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


#: What the ETA slot shows when work REMAINS and there is no rate to stand
#: behind, and the compact ETA itself: THE STATUS MODULE'S (app/hold/status.py,
#: 2026-11-07 — one definition of a collection's status for every surface).
ETA_UNKNOWN = status_mod.ETA_UNKNOWN
_human_eta = status_mod.human_eta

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
    if _reading_only.get():             # a command's card samples nothing
        return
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


def _applies_to(target_id: str, served: list, relatives: list | None = None) -> list[str]:
    """The served collections an annotations target applies to — the one it
    was made for first, then the rest of its family (app/rage/family.py,
    operator 2026-11-28: "applies to all sisters and daughters") — by local
    name; [] where no relative is served."""
    from ..ask.annotations import answers_for
    from ..rage import family
    root = collections_mod.louise_root() / "collections"
    relatives = family.held_collections() if relatives is None else relatives
    own = [c.name for c in served if getattr(c.codex, "collection_id", None) == target_id]
    rest = [c.name for c in served if c.name not in own
            and target_id in answers_for(root, c.name, getattr(c.codex, "collection_id", None), relatives)]
    return own + rest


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
    from ..acquire import torrent_collection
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
    from ..engines import embed_select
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
        from ..pack import slicing
        from ..plugins.wikidata import pack as wd_pack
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


def _embed_kinds_view(collection) -> dict | None:
    """THE GROW PROFILE'S TWO BOXES, Text and Images (07 §7.8 `embed_text`,
    `embed_figures`; operator, 2026-12-24: "Embedding mode rules any kind of
    embedding. Embedding of text and images must be different check boxes in
    the grow profile page"), from the resolutions the worker and the figures
    keeper ask (`collections.text_embed_of`, `figures_embed_of`; invariant 10).
    `images` is None for a space with no figures side: no box is offered.
    None for a collection that embeds nothing of its own (annotations)."""
    if collections_mod.is_annotations(collection) or getattr(collection, "codex", None) is None:
        return None
    text_on, text_why = collections_mod.text_embed_of(collection)
    has_figures = getattr(getattr(collection.codex, "space", None), "figures", None) is not None
    images_on, images_why = collections_mod.figures_embed_of(collection)
    mode_off = (collection.embed_mode_default or collections_mod.DEFAULT_EMBED_MODE) == "off"
    return {"text": getattr(collection, "embed_text", None) is not False,
            "images": (getattr(collection, "embed_figures", None) is not False) if has_figures else None,
            "mode_off": mode_off, "text_line": text_why, "images_line": images_why if has_figures else None}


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
    from ..engines import slice_scope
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
    from ..ask import results as ask_results
    from ..hold import codex as cx, read_run, seed
    codex = getattr(collection, "codex", None)
    if codex is None or not cx.is_step(codex):
        return None
    root = ask_results._root()
    counted = read_run.counted_slices(root, collection.name)
    try:
        from ..hold import collection as col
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
    from ..rage import read_progress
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
    from ..engines import slice_scope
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
    from ..hold import codex as cx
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
    from ..acquire.specs import ACQUIRE_REGISTRY as specs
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
    from ..bundles.genesis import ARCHIVES, declared_spans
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
    if _reading_only.get():             # a command's card: the last value, no refresh begun
        return hit[1]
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
    con = _manifest(collection)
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
    if _reading_only.get():             # a command's card: counted here, in its own time
        return hit[1] if hit is not None else _fetch_ledger_query(collection, spec)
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
    # THE LIVE COUNTS' BASE (app/store/live_counts.py): the triggers' deltas and the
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
    """THE scan's SQL and parameters — app/hold/status.py `full_scan_sql`, the one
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
    """The counts with the LIVE ones laid over them (app/store/live_counts.py): the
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
    deadline = time.time() + (0.0 if _reading_only.get() else _COUNTS_COLD_WAIT_S)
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
        con = _manifest(collection)
        # the row's one reader (app/hold/status.py), which `node show` reads too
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
    if _reading_only.get():             # a command's card begins no count
        return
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
    §3.6) — from THE derivation (`app/hold/copy_state.py`), the one the worker and
    the search read. `enforced` says whether the node withholds a copy in
    quarantine or only reports it (the first of step 14's two deploys). The
    Library never raises for it."""
    from ..hold import copy_state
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
    from ..store import issues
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
    from ..hold.embedder import quant_level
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
    from ..engines import run_check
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
    from ..hold import codex as codex_mod
    codex = getattr(collection, "codex", None)
    space = getattr(codex, "space", None) if codex is not None else None
    side = space is not None and getattr(space, "figures", None) is not None
    try:
        line = int(getattr(codex, "record_line", None) or codex_mod.RECORD_LINE_BUILT)
    except (TypeError, ValueError):
        line = codex_mod.RECORD_LINE_BUILT
    if not side and line < codex_mod.FIGURES_FROM_LINE:
        return None
    from ..store import figure_vectors as fv
    from ..ask import results as ask_results
    from ..hold import figure_embed as fe
    done: int | None = 0
    if side:
        try:
            done = fv.count(collection)
        except Exception:  # noqa: BLE001 — a table being written: the row says so, the card stays
            done = None
    got = fe.read_progress(ask_results._root(), collection.name) or {}
    held = got.get("held") or {}
    ahead = _images_behind(collection)
    return {**ahead, "done": done,
            "target": got.get("target"),
            "faulted": int(got.get("faulted") or 0),
            "counted_at": got.get("counted_at"),
            "side": side,
            "held": held.get("plates"),
            "held_at": held.get("counted_at"),
            "why": None if side else _figures_missing(space)}


def _images_behind(collection) -> dict:
    """THE DOCUMENTS NO SNAPSHOT LISTS YET (docs/notes/images-follow-text.md
    F3): an image is embedded only from a snapshot, so the corpus's documents
    beyond the newest snapshot's records are the images left behind. The
    cached snapshot (`seeder.cached_snapshot`) and the cached counts, each
    with when it was true; never a part read. Empty where either is unknown."""
    from ..share import seeder
    from ..hold import collection as col, update as update_mod
    try:
        snap = seeder.cached_snapshot(col.shard_dir_of(collections_mod.louise_root() / "collections",
                                                       collection.name))
        counts, age, _live = _document_counts_dated(collection)
    except Exception:  # noqa: BLE001 — a card never fails
        return {}
    if snap is None or not counts or counts.get("in_scope") is None:
        return {}
    docs, records = int(counts["in_scope"]), int(snap.records)
    out = {"snapshot": snap.snapshot_id, "snapshot_records": records, "corpus_docs": docs,
           "corpus_counted_s_ago": round(age), "behind": max(0, docs - records)}
    # a build made beside this very count saw this corpus: what it left out
    # (a document with no record) is not behind (update.behind, F1)
    try:
        from ..hold import update_state
        last = update_mod._last_of(update_state.read(collections_mod.louise_root() / "collections",
                                                     collection.name)) or {}
        if (last.get("counts") or {}).get("corpus_docs") == docs:
            out["behind"] = 0
    except Exception:  # noqa: BLE001
        pass
    if out["behind"]:
        codex = getattr(collection, "codex", None)
        try:
            live = codex is not None and update_mod.not_updated(codex) is None and update_mod.live(codex)
        except Exception:  # noqa: BLE001
            live = False
        when = ("the next night's snapshot" if live else "the next snapshot, made with its origin's next run")
        out["behind_line"] = (f"{out['behind']:,} documents are not in a snapshot yet (the corpus holds "
                              f"{docs:,}, snapshot {snap.snapshot_id} {records:,}): their images are "
                              f"embedded after {when}")
    return out


def _figures_missing(space) -> str:
    """Why a collection whose records carry figures embeds none, and what
    would (RULE 2: plain words, what is missing and what supplies it)."""
    from ..hold import default_space
    weights = getattr(getattr(space, "encoder", None), "weights", None)
    if weights == default_space.SPACE["encoder"]["weights"]:
        return ("none embedded: the collection was made before the figures side was the default; "
                "its re-creation adds it and carries its text vectors")
    return (f"none embedded: its encoder has no image side; the platform's image embedder is "
            f"{default_space.NAME}'s")


def _collection_shelf(collection: collections_mod.Collection,
                       measured: dict | None = None,
                       worker_state: str = "running") -> dict:
    con = _manifest(collection)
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
        from ..ask import results as ask_results
        from ..rage import read_progress
        fetched = read_progress.row(ask_results._root(), collection, int(counts["rdf_done"] or 0))

    if last_discover:
        freshness = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(last_discover["ts"]))
    else:
        freshness = "never scanned"

    # ONE STATUS (operator, 2026-11-07: "The interface with which a model
    # status is queried must me common"): each stage's target, done,
    # waiting, blocked, declined, superseded, and the rate and ETA from the
    # persisted samples, are app/hold/status.py's — the definitions `node show`,
    # `/api/status` and `hold collection show` read too. This function only
    # lays them out for the card.
    _RATE_FIELDS = status_mod.STAGES
    stage_rates = {k: None for k in _RATE_FIELDS}
    stage_etas = {k: None for k in _RATE_FIELDS}
    #: Why the ETA slot says what it says, in words, for the tooltip — built
    #: in app/hold/status.py `rates`, the only place that knows which of the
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
        # and Options › unfreeze…; app/hold/status.py `frozen`, read from the
        # record the worker reads. None when it is not frozen
        "frozen": status_mod.frozen(collection.name),
        # what stops it embedding, every hold in its sentence (status
        # `holds`); "off" is the select's own word, so it adds nothing there
        "embed_blocked": ([] if embed_mode == "off"
                          else [h["says"] for h in embed_holds]),
        # THE STATUS, per stage, as `node show` reads it (app/hold/status.py)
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
        # app/engines/embed_select.py): offered where the plugin can group them
        "embed_select": _embed_select_view(collection),
        # WHICH HELD SLICES the encoder spends on (07 §7.8 `embed_slices`),
        # as the worker resolves them: the card's line, the grow dialog's
        # "embed" group (operator, 2026-11-07)
        "embed_slices": _embed_slices_view(collection,
                                           None if counts_pending else counts.get("declined")),
        # WHAT KINDS the encoder spends on (07 §7.8 `embed_text`,
        # `embed_figures`; operator, 2026-12-24): the grow profile's two boxes
        "embed_kinds": _embed_kinds_view(collection),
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
    from ..hold import update as update_mod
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
    from ..hold import cascade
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
    from ..hold import collection as col
    from ..hold.codex import targets_of
    from ..share import seeder
    codex = collection.codex
    targets = targets_of(codex)
    target = targets[0]
    root = collections_mod.louise_root() / "collections"
    from ..ask.annotations import answers_for
    # each target's local name: a collection the worker serves — itself, or
    # a records twin a carry made of it (02 §2.4 A1f: the claims apply, so
    # the card names it; Perugia, 2026-10-21: gutenberg-book-editions said
    # "a collection this node does not hold" about the retired gutenberg) —
    # else one the node holds without serving (`show` reads the tree, 09 §9.3)
    from ..rage import family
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
    from ..hold import annotation_methods as am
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
    from ..bundles.genesis import ARCHIVES, _local_shards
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
    from ..bundles.genesis import declared_spans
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
    """One resolution for every plugin (app/engines/licensing.py): the class and the
    terms come from the spec, and the ack must match them."""
    from ..engines import licensing
    cls = licensing.license_class_for(collection)
    state = licensing.state_for(collection)
    from ..ask import credits as credits_mod
    return {
        "class": None if cls == "unknown" else cls,
        "state": state,
        # whom the text is from, as its licence asks (app/ask/credits.py)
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
    from ..rage import ask_again
    try:
        return ask_again.pending(con)
    except sqlite3.Error:
        return None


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


# --- THE CARD, WHOLE, FROM ONE FUNCTION (docs/notes/architecture-layout.md §5.5) ---------
#
# The page renders it (`cards`), `hold collection show --card` prints it
# (`card(…, live=False)`), and that command is `GET /api/hold/collection/show`
# too. What the functions above keep for a page that is asked every few
# seconds — the scan behind the request, the stored row, the rate samples,
# the best speeds — is the PAGE'S PROCESS'S work. A command is one process
# that ends: its scan would die with it, its samples would be written into a
# manifest from outside the worker and the page, and `db.connect` would run
# the schema script on a collection the command was only asked to show. So:
import contextvars as _contextvars

#: A COMMAND'S CARD ONLY READS: set while `card(…, live=False)` runs. Every
#: manifest is opened read-only (`_manifest`), no count is begun, no sample
#: and no speed is kept; what was not counted is said (`not_counted`).
_reading_only: _contextvars.ContextVar[bool] = _contextvars.ContextVar("card_reading_only", default=False)

P2P_NOT_COUNTED = ("the p2p line (open parts, coverage, chunks from here and from peers) is counted "
                   "behind the Library's page — minutes on a large collection — and not by this command: "
                   "`hold vectors show <collection>` prints the coverage")
COUNTS_NOT_STORED = ("the documents: no count of them is stored yet — the Library's page counts them when "
                     "it is opened and stores the count; `node show` counts the stages live meanwhile")


def _manifest(collection):
    """The collection's manifest for a card: as the page's process opens it,
    or — for a command's card — read-only: no schema script, no folder made,
    nothing a write lock is asked for. No manifest: `db.NoManifest`."""
    if not _reading_only.get():
        return db.connect(collection)
    con = db.read_only_connect(collection)
    if con is None:
        raise db.NoManifest(f"{collection.name}: no manifest yet — nothing to read until it is made")
    return con


def card(collection, *, measured: dict | None = None, worker_state: str | None = None,
         live: bool = True) -> dict:
    """THE WHOLE CARD of one collection the node runs: its stages (app/hold/status.py),
    each count with its age, the fetch, the archive, the queue, the pictures
    and descriptions, its encoder and gates, what holds it and what it shares.

    `measured`: the worker's published snapshot (read here when not given —
    a page reads it once for all its cards); `worker_state`: the node's mode,
    the same. `live`: the page's card, served from this process's counts and
    refreshed behind the request. `live=False`: a command's card — the same
    keys from the same code, READ ONLY, plus `not_counted`: what this reading
    could not count without the page's process, and what counts it."""
    if measured is None:
        measured = _worker_stats()
    if worker_state is None:
        worker_state = node_state.worker_state()
    if live:
        return _collection_shelf(collection, measured, worker_state)
    token = _reading_only.set(True)
    try:
        out = _collection_shelf(collection, measured, worker_state)
    finally:
        _reading_only.reset(token)
    out["not_counted"] = ([COUNTS_NOT_STORED] if out.get("counts_pending") else []) + (
        [P2P_NOT_COUNTED] if (out.get("p2p") or {}).get("not_counted") else [])
    return out


def cards(collections, *, measured: dict | None = None,
          worker_state: str | None = None) -> tuple[list[dict], list[dict]]:
    """The page's cards, one `card` each, and the collections whose card
    cannot be read, each with why (`_shelves`): one unreadable manifest never
    takes the page down."""
    return _shelves(collections, _worker_stats() if measured is None else measured,
                    node_state.worker_state() if worker_state is None else worker_state)


def annotations_card(collection, served: list) -> dict:
    """The card of an annotations collection (02 §2.10) — no stage, no
    encoder: what it annotates, from which snapshot, its claims, its copy's
    state. `served`: the collections the node runs, to name its targets."""
    return _annotations_shelf(collection, served)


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
    from ..share import precision
    if not precision.shares(collection) or _share_refused(collection):
        return None
    try:
        from ..hold import copy_state
        from ..share import seeder
        st = copy_state.of(collection)
        if not st.in_use:
            return f"not served: this copy is in {st.state} ({'; '.join(st.reasons)})"
        why = seeder.refusal(collection)
        if why:
            return f"not served: {why}"
        from ..hold import collection as col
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
    from ..share import precision
    codex = getattr(collection, "codex", None)
    if getattr(codex, "privacy", None) == "never-share":
        from ..hold import codex as cx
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
    if _reading_only.get():             # a command's card: minutes on a large collection, not counted
        return {"not_counted": P2P_NOT_COUNTED}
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
                    from app.store import identity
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
