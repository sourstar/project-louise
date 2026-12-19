"""CREATING A COLLECTION ON THIS NODE, as a command or a job of the worker runs
it (07 §7.3 `hold collection create`, `new`; 02 §2.9 a deposit collection):
the Codex made or read, its calibration reference where it has a space, the
held file written, the selection of slices checked and set. The clock and
the collections root are read HERE, above `app/hold/`: nothing under it
reads either — every signed body takes its `time`, and every function its
root, from a caller. Moved out of the command module
(docs/notes/architecture-layout.md §7, stage 5): the worker's jobs imported
the command tree upward to run these."""
from __future__ import annotations

import json
import os
import sys
import tomllib
from pathlib import Path
from app.hold import codex as cx, collection as col, default_space, template as tpl
from app.hold.codex import CodexError
from app.hold import held_file


def _default_root() -> Path:
    """`<LOUISE_ROOT>/collections` — the directory app/engines/collections.py
    resolves a Codex collection under. Resolved per call, never at import:
    tests set LOUISE_ROOT after importing this module."""
    from app.store import config as _config
    return _config.louise_root() / "collections"


def _json(path: str):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _recipe(path: str) -> dict:
    """A recipe is TOML (07 §7.3). JSON is accepted for a file that is
    already a whole Codex — what `create` took before the template existed,
    and what a test fixture is easiest to write."""
    p = Path(path)
    if p.suffix == ".json":
        return _json(path)
    return tomllib.loads(p.read_text(encoding="utf-8"))


def _run_for(root, plugin: str, recipe_spec: dict | None, run: str | None, name: str | None,
             say=None):
    """`run` as given; else, where the recipe's origin names no files and the
    plugin's origin publishes dated dumps, the run the system DETERMINES
    (RULE 2; `origin_run.determine`: the corpus's complete run, a
    re-creation's predecessor's, the origin's latest complete one), said on
    stderr and to `say` (the Library's notice) in plain words — or refused
    saying what is missing and what would supply it."""
    from app.hold import origin_run
    origin_run.UNDETERMINED.set(None)            # this create's own reason only
    if run or (recipe_spec or {}).get("files"):
        return run
    from app.acquire.specs import ACQUIRE_REGISTRY
    if not origin_run.spec_dated(ACQUIRE_REGISTRY.get(plugin)):
        return run
    try:
        found, why = origin_run.determine(Path(root) if root else _default_root(), plugin, name)
    except origin_run.RunUndetermined as e:
        # refused where the Codex is made (template.pin_dated_spec), in these words
        origin_run.UNDETERMINED.set(str(e))
        return run
    line = f"run: {found} — {why}; its files written into origin.spec (09 §9.17)"
    print(line, file=sys.stderr)
    if say is not None:
        say(line)
    return found


def create_deposit(root, name: str, *, platform_image: str | None = None,
                   encoder: str | None = None, space_from: str | None = None,
                   space: str | None = None, api: str | None = None,
                   embed_model: str | None = None, query_model: str | None = None):
    """`hold collection create deposit --name N` (07 §7.3; 02 §2.9) — for the
    command line and for the LocalAGI route alike. Whatever the creator does
    not name comes from `platform.toml`'s `[deposit]`; `--api`,
    `--embed-model` and `--query-model` name what `[deposit]` would. Returns
    the Codex and the collection file it wrote."""
    from app.store import platform_config
    from app.hold import deposit
    from app.bundles import keys as node_keys

    cfg = platform_config.load().deposit
    if encoder and encoder != cfg.encoder:
        # another endpoint than [deposit]'s: its api and models are not this
        # one's to describe — the default api, and the model the URL names
        base = ("openai", None, None)
    else:
        encoder = encoder or cfg.encoder
        base = (cfg.api, cfg.embed_model, cfg.query_model)
    api = held_file.check_api(api or base[0])
    embed_model, query_model = embed_model or base[1], query_model or base[2]
    if encoder and (embed_model or query_model):
        # a key that is not the model its URL names: the file would say two things
        held_file.model_keys(encoder, embed_model=embed_model, query_model=query_model)
    # the models are settled BEFORE anything is created (07 §7.8, amended
    # 2026-10-09): a URL that names none, with no keys, is refused here
    models = (deposit.encoder_models(encoder, embed_model=embed_model, query_model=query_model)
              if encoder else None)
    space_from = space_from or cfg.by_name.get(name) or cfg.space_from
    source = col.read(root, space_from) if space_from else None
    block = None
    if source is None and deposit.space_source(root, encoder,
                                               models[0] if models else None) is None:
        path = space or (str(cfg.space) if cfg.space else None)
        block = _recipe(path) if path else None
        if block is not None and "space" in block:
            block = block["space"]
        if block is None and encoder and models:
            # RULE 2 (2026-10-25): the node determines the first deposit
            # collection's space itself — a held Codex in the space whose
            # weights the deposit encoder's stated run loads, copied whole
            source = _space_of_served_model(root, encoder, api, models[0])
    codex = deposit.create(
        root, name, platform_image=preflight_create({}, platform_image),
        encoder_url=encoder, embed_model=models[0] if models else None,
        space_from=source, space=block,
        embed=(_embed_for_recipe(block, encoder, models[0] if models else None, api=api)
               if block is not None else None),
        # the key signs the calibration member, which only the first
        # deposit collection on an encoder writes; the others copy it
        key=node_keys.load_signing_key() if block is not None else None,
        now=_utc_now())
    return codex, deposit.write_held_file(
        root, codex, encoder, api=api,
        embed_model=models[0] if models else None,
        query_model=models[1] if models else None)


def _space_of_served_model(root, encoder: str, api: str, model: str):
    """A held text Codex whose space the model at `encoder` runs — the one
    whose `space.encoder.weights` are the weights the model's stated run
    loads (app/engines/encoder_resolve.py: verified against the run id; a name never
    decides) and whose space has no query encoder of its own, since a
    deposit's encoder is symmetric (02 §2.9). The oldest by name, so the
    choice is stable; None where the model states no run or no held space
    is its."""
    from app.engines import encoder_resolve
    weights = encoder_resolve.served_weights(encoder, api, model)
    if not weights:
        return None
    found = sorted((n, c) for n, c in col._held(Path(root))
                   if getattr(c, "space", None) is not None and c.modality == "text"
                   and c.space.encoder.weights == weights and c.space.query.encoder is None)
    return found[0][1] if found else None


def annotation_targets(annotates, from_snapshot) -> list[tuple[str, str]]:
    """`--annotates C --from-snapshot S`, repeated once per target (02 §2.10,
    amended 2026-10-20), as (collection, snapshot) pairs in the order given;
    a comma-separated value is the API's spelling of the same list."""
    def items(v) -> list[str]:
        if v is None:
            return []
        parts = v if isinstance(v, (list, tuple)) else [v]
        return [x.strip() for p in parts for x in str(p).split(",") if x.strip()]
    refs, snaps = items(annotates), items(from_snapshot)
    if len(refs) != len(snaps):
        raise CodexError(f"create annotations names {len(refs)} collection(s) with --annotates and "
                         f"{len(snaps)} snapshot(s) with --from-snapshot: one --from-snapshot per "
                         f"--annotates, in the same order (02 §2.10)")
    return list(zip(refs, snaps))


def preflight_create(recipe: dict, platform_image: str | None) -> str:
    """The platform image `create` pins, or its refusal — made before any
    work. The web asks it at once, with `NO_ENCODER`, before it queues the
    create for the worker (app/node/jobs.py); `create_from` asks it again."""
    stated = (recipe.get("toolchain") or {}).get("platform_image")
    platform_image = (stated or platform_image
                      or os.environ.get("LOUISE_PLATFORM_IMAGE") or None)
    if not platform_image or platform_image == cx.digest(b""):
        raise CodexError(
            "no platform image to pin: 07 §7.3 makes `toolchain.platform_image` "
            "the digest of the platform the command runs in unless the recipe "
            "states it — the deploy sets it as LOUISE_PLATFORM_IMAGE, or give "
            "--platform-image. The SHA-256 of empty bytes is a placeholder "
            "that names no build, and a Codex is never edited")
    return platform_image


def create_from(root, plugin: str, recipe: dict, *, platform_image: str | None = None,
                space_from: str | None = None, encoder: str | None = None,
                query_encoder: str | None = None, name: str | None = None,
                calibration_set: str | None = None, api: str | None = None,
                embed_model: str | None = None, query_model: str | None = None,
                calibration_from: str | None = None, embed: str = "off",
                run: str | None = None, say=None):
    """`hold collection create <plugin> --recipe FILE` — for the command
    line and for its route alike (07 §7.4: the web interface is a client of
    the same function, not a second implementation). Returns the Codex and
    the collection file it wrote (07 §7.8).

    `api`, `embed_model`, `query_model`: the rest of the file's `[encoder]`
    (07 §7.8, amended 2026-10-09) — node-local, so flags beside `--encoder`
    and never the recipe, whose `space` block is hashed into the Codex.
    A model is required where its URL names none (`model_keys`).

    `calibration_set`: the path of a PAIR space's set (09 §9.12, amended
    2026-10-08). With `space_from` naming a pair space it is not needed: the
    source's member carries the set, and the copy embeds the same pairs."""
    pairs = Path(calibration_set).read_bytes() if calibration_set else None
    # `toolchain.platform_image` is hashed into collection_id (09 §9.3), and
    # it is "the digest of the platform the command runs in unless the
    # recipe states it" (07 §7.3): the recipe's own value, else
    # --platform-image, else the digest the deploy hands the container
    # (LOUISE_PLATFORM_IMAGE — the image it started; a container cannot see
    # its own image id). The flag used to default to digest(b""), the
    # SHA-256 of nothing, and the live gutenberg Codex carries exactly that
    # placeholder (found 2026-09-14), so no identity may name no build again.
    platform_image = preflight_create(recipe, platform_image)
    # THE RUN A DATED-DUMP CODEX NAMES (09 §9.17): `--run`, else a
    # re-creation's predecessor's; the recipe's own `files` first
    run = _run_for(root, plugin, (recipe.get("origin") or {}).get("spec"), run, name, say=say)
    # A SLICING THE PLUGIN DERIVES AT CREATION (wikidata's family map,
    # pack-format.md §2 amended 2026-10-24): the block goes into the Codex,
    # the map into the SHARD. A recipe that states its own slicing keeps it
    slicing_member = None
    source_of = tpl.source_for(plugin)
    if callable(getattr(source_of, "creation_slicing", None)) and "slicing" not in recipe:
        recipe["slicing"], slicing_member = source_of.creation_slicing(name or plugin)
    # THE DEFAULT ENCODER (02 §2.4, amended 2026-11-29; operator: "Nemotron is
    # the default embedder now", choice A) is case A's: `new` measures its
    # tolerance, which `create` never does — refused here in plain words
    default_space.refuse_create(recipe, space_from=space_from)
    if space_from:
        source = col.read(root, space_from)
        want = recipe.get("cleaning_version", 1)
        if source.cleaning_version != want:
            raise CodexError(
                f"--space-from names a Codex whose cleaning_version is "
                f"{source.cleaning_version} and this collection's is {want}. "
                f"The flag exists so that two collections land in one space by "
                f"construction (02 §2.7), and it copies no cleaner version the "
                f"plugin could not run")
        space = source.space.to_dict()
        # The two computed fields do not travel: `create` re-embeds
        # the set with this node's encoder and writes its OWN
        # reference. Neither is inside `space_id` (02 §2.4), so the
        # two collections still land in one space by construction —
        # and a difference here is real news about the encoder build,
        # which is why it is re-measured rather than copied.
        drifted = (space.pop("envelope"), space["calibration"].pop("vectors"))
        space["calibration"].pop("query_vectors", None)     # computed here too (09 §9.12)
        if isinstance(space.get("figures"), dict):          # and the figure reference too
            space["figures"]["calibration"].pop("vectors", None)
        recipe["space"] = space
        recipe["layers"] = [l.to_dict() for l in source.layers]
        from app.hold import calibration as cal, shard as shard_mod
        if pairs is None and cal.form(source) == "pair":
            # a pair space's set is in its member (09 §9.12, amended
            # 2026-10-08): the copy is embedded over the very same pairs
            member = (col.shard_dir_of(Path(root), col.name_of(root, source.collection_id))
                      / shard_mod.calibration_paths(source.space.calibration.set)[0])
            if not member.is_file():
                raise CodexError(
                    f"--space-from {space_from} is a pair space, whose calibration set "
                    f"travels in its member, and this copy holds no member at "
                    f"{member.name}: pass the set's file, --calibration-set FILE")
            pairs = cal.read_pairs(member, expect=source.space.calibration.set)

    # The file's `api`, `embed_model` / `query_model` (07 §7.8, amended
    # 2026-10-09), decided BEFORE anything is created: an endpoint that names
    # no model, and no key naming it, is refused here, not after the Codex
    # exists — and never answered with the space's label
    api = held_file.check_api(api)
    models = (held_file.model_keys(encoder, query_encoder, embed_model=embed_model,
                         query_model=query_model)
              if encoder else (None, None))
    credits = tpl.expand_archives(recipe.get("archives") or ())
    # The creator's key: 09 §9.12 makes the calibration member's `key`
    # header required and §9.4 lists its signature among a snapshot's files
    # without allowing null, so there is no unsigned collection. Loaded by
    # PATH (invariant 8) and never printed.
    from app.bundles import keys as node_keys
    codex = col.create_from_recipe(root, plugin, recipe,
                                   key=node_keys.load_signing_key(), now=_utc_now(),
                                   platform_image=platform_image,
                                   # `--name` reached this far and stopped here until 2026-10-07:
                                   # the first certified collection came up as gutenberg-<12 hex>
                                   name=name,
                                   # each side asked on the file's wire with ITS model
                                   embed=_embed_for_recipe(recipe["space"], encoder, models[0],
                                                           api=api),
                                   embed_query=(_embed_for_recipe(recipe["space"], query_encoder,
                                                                  models[1], api=api, query=True)
                                                if query_encoder else None),
                                   # the figure set, by the figure load (Codex 16, 09 §9.12)
                                   embed_figures=(_embed_figures_for_recipe(
                                       recipe["space"], encoder, models[0], api=api)
                                       if encoder else None),
                                   space_version=source.version if space_from else None,
                                   credits=credits, pairs=pairs, slicing_member=slicing_member,
                                   # RULE 1: a held twin's document-side reference reused
                                   calibration_from=(col.shard_dir_of(
                                       Path(root), col.resolve(root, calibration_from)[0])
                                       if calibration_from else None),
                                   run=run)
    if space_from and (codex.space.envelope,
                       codex.space.calibration.vectors) != drifted:
        print(f"warning: --space-from {space_from} recorded reference "
              f"vectors {drifted[1]} and this node's encoder produced "
              f"{codex.space.calibration.vectors}. Both collections are "
              f"in space {codex.space_id} — calibration is not inside "
              f"space_id — but the two builds are not the same build.",
              file=sys.stderr)
    # `embed`: what the file spends (07 §7.8) — off for the command; the
    # node's default for the Library's create from its own recipe (RULE 2)
    return codex, held_file._write_held_file(root, codex, encoder, query_encoder, api=api,
                                   embed_model=models[0], query_model=models[1],
                                   embed=embed)


def _utc_now() -> str:
    """09 §9.1's time: RFC 3339 in UTC to the second.

    THE ONE PLACE the clock is read. Nothing under `app/hold/` reads it —
    every signed body takes its `time` from a caller — so that a test can
    pin what was signed, and so that two objects signed in one command
    cannot disagree about when it ran.
    """
    import datetime
    return datetime.datetime.now(datetime.timezone.utc).replace(
        microsecond=0).isoformat().replace("+00:00", "Z")


NO_ENCODER = (
    "name the encoder: --encoder URL. There is no default encoder "
    "(operator, 2026-09-18), and the new collection's file names the one "
    "it was created with. `hold collection create` embeds the "
    "512-text calibration set with the encoder the recipe names "
    "and writes the reference vectors' hash into the Codex "
    "(06 §6.6); there is no offline path that produces a valid "
    "Codex, because a placeholder there is a collection no peer "
    "can ever join")


def _figures_weights(space: dict) -> str:
    """The figure load's weights digest from a RECIPE's space (09 §9.3; as
    `codex.figures_load_weights` from a Codex's): the text weights and the
    projector, the two files the load reads."""
    return cx.digest(cx.canonical_json({"${WEIGHTS}": (space.get("encoder") or {}).get("weights"),
                                        cx.FIGURES_PROJECTOR: (space.get("figures") or {}).get("projector")}))


def _expected_run(space: dict, query: bool, figures: bool = False) -> tuple[str | None, str | None]:
    """(`engine_id`, weights) the recipe says its reference is computed with
    — the query side's where it has its own encoder; a query encoder that
    names no engine runs on the document side's (09 §9.3). `engine_id` is
    None for a space that names an image, not an engine. `figures`: the
    figure reference's, `space.figures.engine` and the figure load's weights."""
    if figures:
        raw = (space.get("figures") or {}).get("engine")
        engine_id = (cx.engine_from_dict(tpl._engine_from_recipe(raw, "space.figures.engine"),
                                         "space.figures.engine").engine_id
                     if isinstance(raw, dict) else None)
        return engine_id, _figures_weights(space)
    enc = space.get("encoder") or {}
    q = (space.get("query") or {}).get("encoder") if query else None
    side = q if isinstance(q, dict) else enc
    raw = side.get("engine") or enc.get("engine")
    engine_id = None
    if isinstance(raw, dict):
        engine_id = cx.engine_from_dict(tpl._engine_from_recipe(raw, "space.encoder.engine"),
                                        "space.encoder.engine").engine_id
    return engine_id, side.get("weights")


def check_reference_runs(space: dict, recipe, runs: set, *, query: bool = False,
                         figures: bool = False) -> None:
    """G5 (docs/notes/v5-migration.md): the runs that embedded a new
    reference ARE the engine and the weights the recipe writes into the Codex,
    or nothing is created. A reference computed by another engine than the
    one the Codex names is a Codex whose `space.encoder.engine` is false — the
    one field written so anyone can reproduce those vectors (02 §2.4)."""
    from app.engines import run_check
    want_engine, want_weights = _expected_run(space, query, figures)
    what = "figure set" if figures else "calibration set"
    if not runs or None in runs:
        raise CodexError(f"the encoder at {recipe.url} stated no run for the {what} "
                         f"(no receipt names one): nothing ties the reference to the engine "
                         f"the recipe names. Nothing was created")
    for run_id in sorted(runs):
        try:
            stated = run_check.describe_run(recipe, run_id)
        except CodexError:
            raise
        except Exception as e:                          # noqa: BLE001
            raise CodexError(f"the run {run_id[:23]}… that embedded the {what} "
                             f"could not be described: {e}. Nothing was created") from e
        got_engine = cx.engine_from_dict(stated.engine, "engine").engine_id
        bad = []
        if want_engine is not None and got_engine != want_engine:
            bad.append(f"engine {got_engine[:23]}… (the recipe's is {want_engine[:23]}…)")
        if want_weights and stated.weights != want_weights:
            bad.append(f"weights {stated.weights[:23]}… (the recipe's are {want_weights[:23]}…)")
        if bad:
            raise CodexError(
                f"the run {run_id[:23]}… that embedded the {what} has "
                f"{' and '.join(bad)}. The Codex names the engine and the weights its "
                f"reference was computed with (02 §2.4, 09 §9.3): write the recipe from "
                f"`louise hold embedder run`, or point --encoder at the run it names. "
                f"Nothing was created")


def _embed_for_recipe(space: dict, url: str | None, model: str | None = None, *,
                      api: str = "openai", query: bool = False):
    """The encoder `create` embeds the calibration set with (06 §6.6).

    There is no Codex yet — the two hashes this produces are Codex
    fields — so the endpoint is resolved from the RECIPE's space block.
    The endpoint is `--encoder URL`, the one the new file will name. It
    was EMBED_URL; there is no default encoder now (operator, 2026-09-18).

    An unreachable encoder here is not `GateDeferred`: there is no
    collection to defer a check on. It is a plain refusal to create.
    """
    from app.engines import embeddings

    recipe = _reference_recipe(space, url, model, api=api, query=query)
    # G5: an endpoint that states its runs — VeGa's receipts — is held to
    # the engine and weights the recipe names, checked before the Codex exists
    vouched = api == embeddings.VEGA

    def embed(texts):
        runs: set = set()
        try:
            # the calibration set is no collection's chunks: text, by design
            out = (embeddings.embed_calibration(recipe, texts, runs=runs) if vouched
                   else embeddings.embed_calibration(recipe, texts))
        except Exception as e:                      # noqa: BLE001
            raise CodexError(
                f"the encoder at {url} could not embed the calibration "
                f"set: {e}. Nothing was created") from e
        if vouched:
            check_reference_runs(space, recipe, runs, query=query)
        return out

    return embed


def _embed_figures_for_recipe(space: dict, url: str | None, model: str | None = None, *,
                              api: str = "openai"):
    """The FIGURE run `create` embeds the figure set with (09 §9.12, Codex 16),
    or None for a space that embeds no figures. The document side's recipe
    asked as its figures side (`embeddings.figures_side`: the figure load,
    `<model>-figures`, one figure a request), each prepared figure a
    `vega.tag.Image`; a VeGa endpoint's runs held to `space.figures.engine`
    and the figure load's weights (text file and projector) before the Codex
    exists, as the text reference's are (G5). Without it a recipe with
    `[space.figures]` could not be created at all (2026-12-13)."""
    if not isinstance(space.get("figures"), dict):
        return None
    from app.engines import embeddings
    from app.vega import tag as vtag

    side = embeddings.figures_side(_reference_recipe(space, url, model, api=api))
    vouched = api == embeddings.VEGA

    def embed_figures(prepared):
        runs: set = set()
        try:
            out = embeddings.embed_figures([vtag.Image(text="", png=p.encoded) for p in prepared],
                                           recipe=side, runs=runs)
        except Exception as e:                      # noqa: BLE001
            raise CodexError(f"the figure load {side.model} at {url} could not embed the figure "
                             f"set: {e}. Nothing was created") from e
        if vouched:
            check_reference_runs(space, side, runs, figures=True)
        return out

    return embed_figures


def _reference_recipe(space: dict, url: str | None, model: str | None = None, *,
                      api: str = "openai", query: bool = False):
    """The recipe a new reference is embedded with, from the RECIPE's space
    block (there is no Codex yet)."""
    from app.engines import collections as collections_mod

    if not url:
        raise CodexError(NO_ENCODER)
    # `model`: the side's model as the file will name it (`model_keys`); a
    # caller that gives none asks with the URL's, and never with the space's
    # label, which names no model (amended 2026-10-09). `api`: the wire the
    # new file will name
    model = model or collections_mod.model_named_by(url)
    if not model:
        raise CodexError(f"the encoder at {url} names no model (…/upstream/<model>) and "
                         f"none was given: name it (--embed-model, 07 §7.8). Nothing "
                         f"was created")
    # THE CUT IS THE SPACE'S (09 §9.3, Codex version 8): the reference vectors
    # are made through the cut the recipe declares, or they name other inputs
    recipe = collections_mod.EmbedRecipe(
        url=url, api=api, model=model,
        dtype=space["dtype"], ctx=space["ctx"], dim=space["dim"],
        cut=space.get("cut") or "characters",
        # THE DOCUMENT INSTRUCTION IS THE SPACE'S (09 §9.3, Codex version 11):
        # the document reference is made with it, as every document is
        # embedded; the query side's own instruction is prefixed by
        # calibration.build_query_member, never here
        document_instruction=(None if query
                              else ((space.get("document") or {}).get("instruction") or None)))
    return recipe


def _check_slices(out: dict, slices) -> None:
    """A SLICE BY ITS NAME, as the snapshot just pulled lists it (07 §7.8):
    `--slice la` matched no member and fetched no part (2026-10-12). Shared
    by `share fetch` and the Library's take (app/node/jobs.py)."""
    if slices == "all":
        return
    from app.share import seeder as seeder_mod
    snap = seeder_mod.current_snapshot(Path(out["shard"])) if out.get("shard") else None
    known = sorted({s.slice for s in snap.shards}) if snap is not None else None
    bad = [v for v in slices if known is not None and v not in known]
    if bad:
        hint = [k for k in known if any(k.endswith("=" + b) for b in bad)]
        raise CodexError(f"--slice names {bad}, which snapshot {snap.snapshot_id} does not "
                         f"list; a slice is named as it is listed, e.g. {hint or known[:3]}")


def _set_held_selection(path, slices, kinds) -> dict:
    """07 §7.8: the file's `slices` and `kinds` — what `share fetch` was asked
    for, joined with what the file already said (`"all"` wins); the worker
    fetches what the SHARD lacks of it. Returns what the file says now."""
    import json
    import re
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    had_slices = raw.get("slices")
    if slices == "all" or had_slices == "all":
        now_slices = "all"
    else:
        now_slices = list(had_slices or [])
        now_slices += [s for s in slices if s not in now_slices]
    now_kinds = list(raw.get("kinds") or ["records", "vectors"])
    now_kinds += [k for k in (kinds or ()) if k not in now_kinds]

    def put(key, value_text):
        nonlocal text
        line = f"{key} = {value_text}"
        if re.search(rf"^{key}\s*=", text, flags=re.M):
            text = re.sub(rf"^{key}\s*=.*$", line, text, count=1, flags=re.M)
        else:
            head, sep, tail = text.partition("\n[")
            text = head.rstrip("\n") + "\n" + line + "\n" + (sep + tail if sep else "")
    put("slices", '"all"' if now_slices == "all" else "[" + ", ".join(json.dumps(s) for s in now_slices) + "]")
    put("kinds", "[" + ", ".join(json.dumps(k) for k in now_kinds) + "]")
    tmp = path.with_suffix(".toml.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    return {"slices": now_slices, "kinds": now_kinds}
