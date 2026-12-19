"""louise — the command line. docs/07-commands.md.

    louise hold collection create <plugin> --recipe FILE [--space-from CODEX]
                                    [--platform-image D] [--root DIR]
    louise hold collection derive <codex> (--space-from CODEX | --space FILE)
                                    [--layers FILE] [--update FILE] [--work FILE]
                                    [--encoder URL [--query-encoder URL] [--api A]
                                     [--embed-model M] [--query-model M]]
                                    [--calibration-set FILE] [--name N] --accept
    louise hold collection continue <codex> --platform-image D --through <snapshot>
                                    [--origin FILE] [--origin-reachable-until <snapshot>]
    louise hold collection replace <codex> --defect FILE [--platform-image D] [--space FILE]
    louise hold collection list
    louise hold collection show <codex>
    louise hold records build <collection> [--corpus DIR] [--snapshot ID]
    louise hold records fetch <collection> [--profile P] [--dry-run]
    louise hold records validation <collection>
    louise hold snapshot create <collection> [--snapshot ID] [--shards-from FROM[:SNAPSHOT]]
    louise hold snapshot list <collection>
    louise hold embedder check|benchmark <collection> [--accept] [--model N] [--query-model N]
    louise hold embedder run --encoder URL [--api A] [--model M] [--query] [--pair]
    louise hold embedder rebaseline <collection> [--yes]
    louise hold vectors build <collection> [--snapshot ID | --delta ID] [--shard S | --slice V...]
                                    [--dry-run]
    louise hold vectors export <collection> --shard S --out DIR [--snapshot ID]
    louise hold vectors import <collection> --bundle DIR [--snapshot ID]
                                    [--strict [--allow KEY...]] [--require-t3] [--seed HEX]
                                    [--budget]
    louise hold vectors check <collection> [--snapshot ID] [--sample F] [--seed HEX] [--drop]
    louise hold check <collection> [--checks A,B] [--sample F] [--seed HEX] [--snapshot ID] [--json]
    louise hold records show <collection> (<record-id> | --shard <slice>/<n>) [--raw]
    louise hold issues list <collection> [--code C] [--limit N] [--json]
    louise hold snapshot delta <collection> <from> <to>
    louise hold index build <collection> --vector | show <collection>
    louise hold config show|apply [<collection>]
    louise node health [<collection>] [--errors]
    louise dev genesis recheck <collection> | recount <collection> [--yes]
    louise dev carry <from> <to> [--copy] [--keep producer:ARCHIVE] [--rebuilt|--reconcile|--resign|--recut] [--yes]
    louise dev carry <from> <to> --rechunked [--dry-run | --yes] [--window N] [--processes N]

The previous tree (`python -m app.cli`, 07 §7.6) is retired (2026-10-08):
every name it had that is still useful is one of these.

One flag of §7.3's tree is accepted and refused here rather than
silently doing something else, because what it needs is not built yet:
`--encoder-image` / `--encoder-weights`, which must re-embed the
calibration set to fill the space's `calibration` and `envelope` (migration
step 3). Until then a new space is given whole, by `--space` or
`--space-from`.
"""
from __future__ import annotations

import argparse
import contextlib
import dataclasses
import json
import os
import signal
from starlette.exceptions import HTTPException as _HTTPException
import sys
import threading
import tomllib
from pathlib import Path

from app.hold import codex as cx, collection as col, default_space, template as tpl
from app.hold.codex import CodexError, Defect, Origin, Update, Work

def _default_root() -> Path:
    """`<LOUISE_ROOT>/collections` — the directory app/collections.py
    resolves a Codex collection under. Resolved per call, never at import:
    tests set LOUISE_ROOT after importing this module."""
    from app import config as _config
    return _config.louise_root() / "collections"


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False, sort_keys=True))


def _json(path: str):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _not_yet(flag: str, step: str) -> None:
    raise CodexError(f"{flag} is not built yet: it needs {step}. Give the whole "
                     f"space with --space or --space-from until it is.")


def _recipe(path: str) -> dict:
    """A recipe is TOML (07 §7.3). JSON is accepted for a file that is
    already a whole Codex — what `create` took before the template existed,
    and what a test fixture is easiest to write."""
    p = Path(path)
    if p.suffix == ".json":
        return _json(path)
    return tomllib.loads(p.read_text(encoding="utf-8"))


def cmd_create(a) -> int:
    if a.plugin == "deposit":
        return cmd_create_deposit(a)
    if a.plugin == "annotations":
        return cmd_create_annotations(a)
    if a.plugin == cx.STEP_PLUGIN:
        return cmd_create_step(a)
    if getattr(a, "prompt_file", None):
        raise CodexError("--prompt-file belongs to `create step`: the prompt her describer reads "
                         "each figure with")
    if getattr(a, "dry_run", False):
        # 2026-10-27: the flag was read by `create annotations` alone, and a
        # plain create given it minted a collection (wikidata-p2 on the node)
        raise CodexError("--dry-run belongs to `create annotations`; a plain create has no "
                         "dry run — its own pre-check refuses a bad recipe before any card time, "
                         "and anything that passes it is created")
    if not a.recipe:
        raise CodexError("--recipe is required: a collection is a plugin and a "
                         "recipe (06 §6.6); only `create deposit` needs none")
    if a.plugin is None:
        # the pre-template form: the file IS a Codex
        spec = _json(a.recipe)
        spec.setdefault("kind", cx.CODEX_KIND)
        if "version" not in spec:
            # 6 for a Codex carrying a backend engine, 5 for every other
            # (09 §9.3, amended 2026-10-08)
            spec["version"] = (cx.written_version(cx.space_from_dict(spec["space"]),
                                                  cx.CODEX_VERSION)
                               if isinstance(spec.get("space"), dict) else cx.CODEX_VERSION)
        keys = {"api": check_api(getattr(a, "api", None)),
                "embed_model": getattr(a, "embed_model", None),
                "query_model": getattr(a, "query_model", None)}
        if a.encoder:                      # refused before anything is created
            model_keys(a.encoder, embed_model=keys["embed_model"],
                       query_model=keys["query_model"])
        # A DATED-DUMP CODEX NAMES ITS RUN (09 §9.17; München, 2026-11-17: the
        # parser-3 wikidata Codex, the live one with its parser and image
        # changed, carried `{"files": null}` and its snapshot named no run)
        spec = _whole_codex_run(a.root, spec, getattr(a, "run", None), a.name)
        # its NAME and its query side as given (2026-11-08: pubmed's parser-9
        # re-creation — a whole Codex named "pubmed-<hex>", its MedCPT query
        # endpoint dropped), and the MEMBERS it names copied from the held
        # collection holding the same bytes (RULE 1; `complete_members`)
        codex = col.create(a.root, cx.from_dict(spec), name=a.name)
        for member, src in col.complete_members(a.root, codex):
            print(f"member: {member} — from {src}", file=sys.stderr)
        print(f"held: {_write_held_file(a.root, codex, a.encoder, a.query_encoder, **keys)}",
              file=sys.stderr)
        print(codex.collection_id)
        return 0
    codex, held = create_from(a.root, a.plugin, _recipe(a.recipe),
                              platform_image=a.platform_image,
                              space_from=a.space_from, encoder=a.encoder,
                              query_encoder=a.query_encoder, name=a.name,
                              calibration_set=getattr(a, "calibration_set", None),
                              api=getattr(a, "api", None),
                              embed_model=getattr(a, "embed_model", None),
                              query_model=getattr(a, "query_model", None),
                              calibration_from=getattr(a, "calibration_from", None),
                              run=getattr(a, "run", None))
    print(f"held: {held}", file=sys.stderr)
    print(codex.collection_id)
    return 0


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


def _whole_codex_run(root, spec: dict, run: str | None, name: str | None) -> dict:
    """A whole Codex given as the recipe (`create --recipe codex.json`, no
    plugin), its run pinned for a plugin whose origin publishes dated dumps
    (template.pin_dated), from `--run` or the re-creation's; the Codex as it
    is for any other plugin."""
    from app.hold import template as tpl
    origin = spec.get("origin")
    plugin = spec.get("plugin")
    if not isinstance(origin, dict) or not isinstance(plugin, str):
        return spec
    run = _run_for(root, plugin, origin.get("spec"), run, name)
    pinned = tpl.pin_dated_spec(plugin, origin.get("spec"), run)
    return spec if pinned is origin.get("spec") else {**spec, "origin": {**origin, "spec": pinned}}


def create_deposit(root, name: str, *, platform_image: str | None = None,
                   encoder: str | None = None, space_from: str | None = None,
                   space: str | None = None, api: str | None = None,
                   embed_model: str | None = None, query_model: str | None = None):
    """`hold collection create deposit --name N` (07 §7.3; 02 §2.9) — for the
    command line and for the LocalAGI route alike. Whatever the creator does
    not name comes from `platform.toml`'s `[deposit]`; `--api`,
    `--embed-model` and `--query-model` name what `[deposit]` would. Returns
    the Codex and the collection file it wrote."""
    from app import platform_config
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
    api = check_api(api or base[0])
    embed_model, query_model = embed_model or base[1], query_model or base[2]
    if encoder and (embed_model or query_model):
        # a key that is not the model its URL names: the file would say two things
        model_keys(encoder, embed_model=embed_model, query_model=query_model)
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
    loads (app/encoder_resolve.py: verified against the run id; a name never
    decides) and whose space has no query encoder of its own, since a
    deposit's encoder is symmetric (02 §2.9). The oldest by name, so the
    choice is stable; None where the model states no run or no held space
    is its."""
    from app import encoder_resolve
    weights = encoder_resolve.served_weights(encoder, api, model)
    if not weights:
        return None
    found = sorted((n, c) for n, c in col._held(Path(root))
                   if getattr(c, "space", None) is not None and c.modality == "text"
                   and c.space.encoder.weights == weights and c.space.query.encoder is None)
    return found[0][1] if found else None


def cmd_create_step(a) -> int:
    """`hold collection create step --of <source> --name <name>`: a STEP-SISTER
    (02 §2.7, 09 §9.3 version 13), every field but her name determined by the
    node (RULE 2; app/hold/step_create.py): her source's latest snapshot and
    space, the describer `[models] image_to_text` names and the run its load
    stated, its model file as served, the platform's default method and read
    set. Her prompt is her source's own, the platform's where it supplies
    none, or an operator's `--prompt-file` (operator, 2026-12-07); which one
    is said. Her space is her source's, so its calibration member is the
    source's bytes, copied (RULE 1). Prints her collection_id."""
    from app import collections as collections_mod, config
    from app.hold import step_create
    if a.recipe:
        raise CodexError("create step takes no --recipe: her Codex is determined by the node "
                         "from --of (her source) and the describer the configuration names")
    missing = [f for f, v in (("--of", getattr(a, "step_of", None)), ("--name", a.name)) if not v]
    if missing:
        raise CodexError(f"create step takes {' and '.join(missing)}: the collection she reads, "
                         f"and her local name")
    model = config.image_to_text_model()
    if not model:
        raise CodexError("no describer is configured: platform.toml [models] image_to_text names "
                         "the model that says what a picture shows (the System page sets it)")
    if not config.VEGA_URL:
        raise CodexError("VEGA_URL is unset: the describer's run is read from VeGa, and without "
                         "it nothing pins what wrote her records")
    server = config.CHAT_URL.removesuffix("/v1")
    root = a.root or _default_root()
    given = getattr(a, "prompt_file", None)
    if getattr(a, "dry_run", False):
        # SAID BEFORE IT HAPPENS (München's review, 2026-12-08: a dry run on the
        # node cold-loaded the 35B describer and unloaded the chat model): her
        # Codex names the describer's run, read from VeGa, which knows it only
        # for a LOADED model — so a dry run loads it too, and writes nothing
        print(f"dry run: {model} is loaded where it is not, to read its run "
              f"(another model may be unloaded for it); nothing is written", file=sys.stderr)
    codex = step_create.build(Path(root), a.step_of, server=server, model=model,
                              vega_url=config.VEGA_URL,
                              prompt=step_create.prompt_file(given) if given else None,
                              say=lambda line: print(line, file=sys.stderr))
    if getattr(a, "dry_run", False):
        # 2026-12-08 (München, on the node): --dry-run was never read here, and
        # `create step --of met --name met-described --dry-run` created her —
        # half, from the web container, dying on a read-only /corpora. A dry
        # run builds and prints her Codex, and writes nothing
        sys.stdout.write(cx.dumps(codex).decode("utf-8") + "\n")
        print(f"dry run: nothing written; `{a.name}` would be {codex.collection_id}", file=sys.stderr)
        return 0
    created = col.create(root, codex, name=a.name)
    for member, src in col.complete_members(root, created):
        print(f"member: {member} — from {src}", file=sys.stderr)
    # her encoder is her source's: the same space, the same [encoder]
    source = collections_mod.by_name(a.step_of)
    emb = collections_mod.recipe_for(source) if source is not None else None
    held = _write_held_file(root, created, emb.url if emb else None, None,
                            api=emb.api if emb else "openai",
                            embed_model=emb.model if emb else None,
                            query_model=getattr(emb, "query_model", None) if emb else None)
    print(f"held: {held}", file=sys.stderr)
    print(created.collection_id)
    return 0


def cmd_collection_read(a) -> int:
    """`hold collection read <name> [--gate]` (app/hold/read_run.py): exit 0
    when the gate passed or the pass ended with nothing deferred; 3 when the
    gate failed or a batch deferred (said why)."""
    from app import collections as collections_mod, config
    from app.hold import read_run
    model = config.image_to_text_model()
    if not model or not config.VEGA_URL:
        raise CodexError("the describer is named by platform.toml [models] image_to_text, and its "
                         "load read from VeGa (VEGA_URL): both are needed")
    root = Path(a.root or _default_root())
    server = config.CHAT_URL.removesuffix("/v1")
    if a.gate:
        body = read_run.gate(root, a.name, server=server, model=model, vega_url=config.VEGA_URL)
        _print({k: body[k] for k in ("passed", "readings", "figures", "slots", "run_id", "mismatches")})
        return 0 if body["passed"] else 3
    c = collections_mod.by_name(a.name)
    if c is None:
        raise CodexError(f"no collection named {a.name} is held here")
    only = None
    if getattr(a, "only", None):
        only = read_run.only_list(root, a.name, Path(a.only).read_text(encoding="utf-8"))
    out = read_run.read(root, a.name, corpus_root=Path(c.corpus_dir), server=server, model=model,
                        vega_url=config.VEGA_URL, batch=a.batch, limit=a.limit, only=only)
    _print(out)
    return 3 if out["deferred"] else 0


def cmd_create_annotations(a) -> int:
    """`hold collection create annotations --annotates C --from-snapshot S
    --claims FILE --name N` (07 §7.3; 02 §2.10): an annotations collection
    from a claims file — its Codex, the record and relations parts, the
    first snapshot (signed with the node key when there is one) and its
    collection file. Prints the new collection's id."""
    from app.hold import annotations as ann
    missing = [f for f, v in (("--claims", a.claims), ("--name", a.name)) if not v]
    if missing:
        raise CodexError(f"create annotations takes {', '.join(missing)}: the claims file and "
                         f"the new collection's name (02 §2.10); the targets and their snapshots "
                         f"are the claims' unless --annotates and --from-snapshot name them")
    if a.recipe:
        raise CodexError("create annotations takes no --recipe: its Codex is fixed by 02 §2.10 "
                         "and named by the flags")
    # named: as named, one --from-snapshot per --annotates; a target alone: its
    # newest held snapshot; none: the collections the claims name (RULE 2)
    # the claims file is streamed by path, never read whole (12.3 M claims: 4 GB)
    targets = ann.resolve_targets(a.root, Path(a.claims), a.annotates, a.from_snapshot)
    container = getattr(a, "container", None) or "jsonl"
    selects = annotation_selects(getattr(a, "select", None), len(targets))
    if getattr(a, "dry_run", False):
        _print(ann.preview(a.root, targets=targets, container=container, selects=selects,
                           claims=Path(a.claims), annotator=a.annotator,
                           repin=bool(getattr(a, "repin", False))))
        return 0
    key = None
    try:
        from app.bundles import keys as node_keys
        key = node_keys.load_signing_key()
    except Exception:   # noqa: BLE001 — no key: the snapshot is held unsigned (09 §9.4)
        print("no node key: the snapshot is written unsigned, and `signature` stays "
              "inconclusive until a key signs it", file=sys.stderr)
    codex, snap = ann.create(
        a.root, a.name, targets=targets, container=container, selects=selects,
        select_rules=ann.select_rules(getattr(a, "select", None) or ()),
        claims=Path(a.claims), platform_image=preflight_create({}, a.platform_image),
        title=a.title, summary=a.summary, annotator=a.annotator, snapshot_id=a.snapshot,
        key=key, now=_utc_now(), log=lambda m: print(m, file=sys.stderr),
        repin=bool(getattr(a, "repin", False)))
    print(codex.collection_id)
    return 0


def cmd_annotations_derive(a) -> int:
    """`hold annotations derive <collection> [--dry-run]` (2026-11-12,
    app/hold/annotation_methods.py): the method its collection file records
    run now, and the update with its whole output — what the worker does by
    itself once the collection annotated holds a newer snapshot (a monthly
    method: once a period). `--dry-run` says whether a derivation is due and
    why and, for a method with a preview, what it would change per tier;
    nothing is written."""
    from app import collections as collections_mod
    from app.hold import annotation_methods as am, collection as col
    name, _ = col.resolve(a.root, a.collection)
    served, left_out = collections_mod.annotations_and_refusals()
    why = next((r.reason for r in left_out if r.name == name), None)
    if why:
        raise CodexError(f"{name} is not served now: {why}")
    c = next((x for x in served if x.name == name), None)
    method = getattr(c, "method", None)
    if not method:
        raise CodexError(f"{name} records no method: its claims are given by hand (`hold annotations "
                         f"update --claims`). A method is recorded with `hold config apply {name} "
                         f"--set method=<{'|'.join(sorted(am.METHODS))}>`")
    if a.dry_run:
        out = am.due(a.root, name, method).to_dict()
        # a method that shows its diff (gutenberg-editions, 2026-11-17): per
        # tier what a derivation would re-derive, keep, add, withdraw, carry
        # and set aside — computed in memory, written nowhere
        shown = am.preview(a.root, name, method, log=lambda m: print(m, file=sys.stderr))
        if shown is not None:
            out["preview"] = shown
        _print(out)
        return 0
    # ONE WRITER PER COLLECTION (07 §7.7): the worker's wake of this
    # collection takes the same lock (app/hold/cascade_keeper.py `_go`)
    _take_write_lock(a.root, name, "hold annotations derive")
    key = None
    try:
        from app.bundles import keys as node_keys
        key = node_keys.load_signing_key()
    except Exception:   # noqa: BLE001 — no key: the snapshot is held unsigned (09 §9.4)
        print("no node key: the snapshot is written unsigned, and `signature` stays "
              "inconclusive until a key signs it", file=sys.stderr)
    _print(am.derive(a.root, name, method, key=key, now=_utc_now(),
                     log=lambda m: print(m, file=sys.stderr)))
    return 0


def cmd_annotations_claims(a) -> int:
    """`hold annotations claims <collection> --out FILE`
    (app/hold/annotations_export.py): the claims its latest snapshot holds,
    one per line, pinned as its records hold them — what a re-created target's
    annotations collection is created from."""
    from app.hold import annotations_export
    _print(annotations_export.export(a.root, a.collection, Path(a.out)))
    return 0


def cmd_annotations_index(a) -> int:
    """`hold annotations index <collection>`: the claim index on disk of its
    current snapshot (app/hold/claim_index.py), its work components with it
    (`claim_index.add_works_isolated`, in a capped child of its own).
    Idempotent: a built one is left as it is, and only what it lacks is
    added. THE WORKER'S KEEPER ADDS THEM ONLY WHERE THE RUN MODE INDEXES
    (`_maintenance_allowed`): in query mode, which serves questions and so
    wants them most, this is the hand that adds them (München, 2026-11-26:
    not written 18 min after the deploy, the node in query mode)."""
    from app.hold import claim_index, collection as col
    root = Path(a.root)
    tree = col.shard_dir_of(root, a.collection)
    got = claim_index.build(tree)
    place = got.get("place")
    if place and not got.get("stopped") and not claim_index.has_works(Path(place)):
        got["works"] = claim_index.add_works_isolated(tree, Path(place))
    _print(got)
    return 0


def cmd_annotations_update(a) -> int:
    """`hold annotations update <collection> [--claims FILE] [--against
    TARGET=SNAPSHOT]` (02 §2.10; operator, 2026-10-23: "annotations must be
    updated, not replaced"): the next snapshot of the same collection,
    signed with the node key when there is one. Prints what changed."""
    from app.hold import annotations as ann
    against = []
    for v in a.against or ():
        ref, sep, sid = str(v).partition("=")
        if not sep or not ref or not sid:
            raise CodexError(f"--against {v!r}: TARGET=SNAPSHOT, e.g. gutenberg=2026-10")
        against.append((ref, sid))
    # the claims file is streamed by path, never read whole (12.3 M claims: 4 GB)
    claims = Path(a.claims) if a.claims else None
    key = None
    if not a.dry_run:
        # ONE WRITER PER COLLECTION (07 §7.7): the worker's wake of this
        # collection takes the same lock (app/hold/cascade_keeper.py `_go`)
        from app.hold import collection as col
        _take_write_lock(a.root, col.resolve(a.root, a.collection)[0], "hold annotations update")
        try:
            from app.bundles import keys as node_keys
            key = node_keys.load_signing_key()
        except Exception:   # noqa: BLE001 — no key: the snapshot is held unsigned (09 §9.4)
            print("no node key: the snapshot is written unsigned, and `signature` stays "
                  "inconclusive until a key signs it", file=sys.stderr)
    # from the delta unless asked otherwise: the records the targets' snapshots
    # since the claims' pin did not change are re-pinned from the claims' own
    # pins, the same bytes (app/hold/annotations_delta.py)
    got = ann.update(a.root, a.collection, claims=claims, against=against, snapshot_id=a.snapshot,
                     key=key, now=_utc_now(), dry_run=a.dry_run, log=lambda m: print(m, file=sys.stderr),
                     since=None if getattr(a, "whole", False) else {})
    _print(got.to_dict())
    return 0


def annotation_selects(select, n_targets: int):
    """`--select FILE`, once per --annotates in the same order, `-` for a target
    the claims take whole (09 §9.3, amended 2026-11-18): each file pinned as
    {id, version, sha256}; None when no --select is given."""
    from app.hold import annotations as ann
    if not select:
        return None
    if len(select) != n_targets:
        raise CodexError(f"create annotations names {n_targets} target(s) and {len(select)} --select: "
                         f"one --select per --annotates, in the same order, '-' for a target taken whole")
    return [None if s == "-" else ann.select_of(Path(s)) for s in select]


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


def cmd_create_deposit(a) -> int:
    if not a.name:
        raise CodexError("create deposit takes --name: a deposit collection is "
                         "named by whoever creates it (07 §7.3)")
    codex, held = create_deposit(a.root, a.name, platform_image=a.platform_image,
                                 encoder=a.encoder, space_from=a.space_from,
                                 space=a.space, api=getattr(a, "api", None),
                                 embed_model=getattr(a, "embed_model", None),
                                 query_model=getattr(a, "query_model", None))
    print(f"held: {held}", file=sys.stderr)
    print(codex.collection_id)
    return 0


def cmd_deposit_add(a) -> int:
    """Queued for the node's worker unless `--here` (app/jobs.py DEPOSIT):
    on a running node only the worker writes a collection's indexes."""
    from app.hold import deposit
    path = Path(a.file)
    key, data = a.key or path.name, path.read_bytes()
    if a.here:
        _take_write_lock(None, a.collection, "hold deposit add --here")
        _print(deposit.add(a.collection, key, data))
        return 0
    from app.plugins.deposit import source as src
    try:
        src.check_content(key, data)          # refused before anything is queued
    except src.DepositError as e:
        raise CodexError(str(e)) from e
    _print(deposit.via_worker("add", a.collection, key=key,
                              staged=deposit.stage(a.collection, data)))
    return 0


def cmd_deposit_erase(a) -> int:
    from app.hold import deposit
    if not a.yes:
        raise CodexError("erase removes a deposit leaving no trace (02 §2.9): "
                         "pass --yes")
    if a.here:
        _take_write_lock(None, a.collection, "hold deposit erase --here")
    _print({"remaining": deposit.erase(a.collection, a.key) if a.here
            else deposit.via_worker("erase", a.collection, key=a.key)["remaining"]})
    return 0


def cmd_source_add(a) -> int:
    from app.hold import deposit, sources
    if a.here:
        _take_write_lock(None, a.collection, "hold source add --here")
    _print(sources.add(a.collection, a.url, a.interval) if a.here else
           deposit.via_worker("source-add", a.collection, url=a.url, interval=a.interval))
    return 0


def cmd_source_erase(a) -> int:
    from app.hold import deposit, sources
    if not a.yes:
        raise CodexError("erase removes the source's deposit leaving no trace "
                         "(02 §2.9): pass --yes")
    if a.here:
        _take_write_lock(None, a.collection, "hold source erase --here")
    _print(sources.erase(a.collection, a.url) if a.here else
           deposit.via_worker("source-erase", a.collection, url=a.url))
    return 0


def cmd_source_list(a) -> int:
    from app.hold import sources
    rows = sources.listing(a.collection)
    if a.json:
        _print(rows)
    else:
        for r in rows:
            print(f"{r['url']}\tevery {r['update_interval']} min\t{r['last_update'] or 'not yet'}")
    return 0


def cmd_deposit_list(a) -> int:
    from app.hold import deposit
    keys = deposit.keys(a.collection)
    if a.json:
        _print(keys)
    else:
        for k in keys:
            print(k)
    return 0


def cmd_issues_list(a) -> int:
    """`hold issues list <collection> [--code C] [--limit N] [--json]` (06
    §6.1, 07 §7.3, amended 2026-10-25): the origin's inconsistencies the
    last parse of each document met, by uid; the counts per code and each
    code's meaning first (on stderr, or in the JSON). Read-only: no lock."""
    from app import collections as collections_mod, issues
    from app.hold import records as rec
    name, codex = col.resolve(a.root, a.collection)
    plugin = collections_mod.PLUGIN_REGISTRY.get(codex.plugin)
    meaning = issues.declared(plugin) if plugin is not None else dict(issues.PLATFORM)
    if a.code is not None and a.code not in meaning:
        raise CodexError(f"{a.code!r} is no issue code of {name} ({codex.plugin}); its codes: "
                         f"{', '.join(sorted(meaning))}")
    con = issues.open_read(rec._paths(a.root, name)[1] / "manifest.sqlite")
    try:
        summary = issues.summary(con, plugin) if con is not None else {"total": 0, "by_code": {}}
        items = list(issues.listing(con, code=a.code, limit=a.limit)) if con is not None else []
    finally:
        if con is not None:
            con.close()
    if a.json:
        _print({"issues": {"collection": name, "codes": meaning, **summary, "items": items}})
        return 0
    for code, got in sorted(summary["by_code"].items()):
        print(f"{code}\t{got['documents']:,}\t{got['meaning']}", file=sys.stderr)
    for it in items:
        print(f"{it['uid']}\t{it['code']}\t{it['detail']}")
    return 0


def cmd_deposit_show(a) -> int:
    from app.hold import deposit
    _print(deposit.show(a.collection, a.key))
    return 0


def preflight_create(recipe: dict, platform_image: str | None) -> str:
    """The platform image `create` pins, or its refusal — made before any
    work. The web asks it at once, with `NO_ENCODER`, before it queues the
    create for the worker (app/jobs.py); `create_from` asks it again."""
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


def _default_space(recipe: dict, *, say) -> bool:
    """THE DEFAULT ENCODER (02 §2.4, 06 §6.6, amended 2026-11-29;
    app/hold/default_space.py): give a case A or case F recipe that states
    no space Nemotron's — and say so (a re-creation's is then held to its
    predecessor's space, `recreate.refusal`). A creation default only: the Codex and the
    file name it from then on, and a file naming no `[encoder]` is still
    refused at load (07 §7.8)."""
    note = default_space.apply(recipe)
    if note is not None:
        say(note)
        return True
    side = default_space.add_figures(recipe)     # its own space: the figures side by default
    if side is not None:
        say(side)
    return False


def _default_engine(space: dict, encoder: str, api: str, model: str) -> None:
    """The engine a default space freezes (09 §9.3): the one the card's run
    of its weights states at `encoder` — determined, never typed (RULE 2),
    and refused where that run loads other weights."""
    from app import collections as collections_mod, run_check
    stated = run_check.stated_run(collections_mod.EmbedRecipe(
        url=encoder, api=api, model=model, dtype="f32", ctx=int(space["ctx"]),
        document_instruction=(space.get("document") or {}).get("instruction"),
        cut=space.get("cut") or "characters"), probe_item=run_check.PROBE)
    default_space.engine_from_run(space, stated, endpoint=f"{encoder} ({model})")


def _figures_engine(space: dict, encoder: str, api: str, model: str) -> bool:
    """The engine a space's FIGURES side freezes (09 §9.3 `space.figures.
    engine`), where the recipe states none: the one the node's figure load
    (`<model>-figures`, `embeddings.figures_side`) states for its run —
    determined, never typed (RULE 2), as `_default_engine` reads the text
    side's. Refused where that run loads other files than the space's text
    weights and projector. Returns whether it wrote."""
    fi = space.get("figures")
    if not isinstance(fi, dict) or isinstance(fi.get("engine"), dict):
        return False
    from app import embeddings, run_check
    side = embeddings.figures_side(_reference_recipe(space, encoder, model, api=api))
    stated = run_check.stated_run(side, probe_item=run_check.PROBE)
    want = _figures_weights(space)
    if stated.weights != want:
        raise CodexError(
            f"{encoder} ({side.model}) runs weights {str(stated.weights)[:23]}…, and the space's "
            f"figure load is {want[:23]}… (its text weights with projector "
            f"{str(fi.get('projector'))[:23]}…): name the figure load that serves them "
            f"(`[encoder] figures_model`), or state space.figures.engine. Nothing was asked "
            f"or measured")
    fi["engine"] = dict(stated.engine)
    return True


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
    api = check_api(api)
    models = (model_keys(encoder, query_encoder, embed_model=embed_model,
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
    return codex, _write_held_file(root, codex, encoder, query_encoder, api=api,
                                   embed_model=models[0], query_model=models[1],
                                   embed=embed)


def cmd_collection_new(a) -> int:
    """`hold collection new <plugin> --recipe FILE --name N --encoder URL
    --api A --embed-model M --cpu-model T`: A NEW COLLECTION, ONE WORKFLOW
    (operator, 2026-11-06: "A mess up in a collection embedding is the most
    severe flaw we can have, this is not acceptable. I expected that a clear
    workflow for the creation of a new collection had been implemented").
    Wikidata's Nemotron collection was made by ten commands chained by hand,
    each given its own copy of what the recipe states; the calibration was
    measured on inputs cut by characters while the space cuts by tokens, and
    its CPU reference failed the gate at 0.974831.

    Case A of docs/notes/new-collection.md, its steps declared in
    app/hold/workflow.py and run in their one order, every input from the
    recipe, each step held to the one before it:
      resolve   the recipe's ctx, cut, document instruction, set, weights and
                engine; the model; the CPU twin, which must state a CPU run
                of the recipe's weights. A recipe with a `space.query.encoder`
                is case B, refused here (phase 3), before anything is asked.
      check     the platform image `create` pins; a collection of that name
                already made is held to the recipe by `space_id`, its engine
                and its calibration set (the dry Codex the recipe would make,
                `col.dry_codex`), before anything is measured.
      calibrate the card against the twin on the inputs the gate sends; the
                CPU lane kept in the node's store.
      tolerance the recipe's `space.tolerance` must be the one measured; a
                recipe that states none takes it.
      make      create (07 §7.3), or the collection already made, held to the
                measured tolerance.
      cpu-reference  INHERITED where the node's store holds the space's key
                (operator, 2026-11-22; app/rage/reference.py), else made once
                for the node; the CPU twin is the encoder's model with -cpu
                unless --cpu-model names it (RULE 2).
      gate      `hold embedder check`.
    The measurement is kept as `<collection>/state/calibration.json`, the
    run's progress as `<LOUISE_ROOT>/state/new/<name>.json`. Embedding is not
    turned on: the file says embed = "off" until the operator turns it on,
    after a pass. Exit 0 when the gate passes, 1 when it fails, 2 for a
    refusal, 3 when an endpoint cannot be reached. Run again after a stop: a
    step already done is checked, not redone (the calibration is reused when
    the card states the run it was measured on), and the CPU lane resumes
    from the store's journal.

    `--re-create` is case F, A RE-CREATION (RULE 1: a collection nothing
    official was published from is re-created, never continued by a
    daughter): the collection held under `--name` is the PREDECESSOR. The
    recipe must make its space (`space_id`) and its records; the engine, and
    what its run computes, may change (normattiva, 2026-11-07: its engine's
    files were lost). Its encoder endpoint, model and platform image are the
    predecessor's unless given. Case A's steps run under `<name>.next`,
    paused until the swap, and two more (app/hold/recreate.py):
      carry     the parts seeded from the predecessor's snapshot; `--sample`
                chunks re-encoded by the new run and held to the stored
                vectors at the space's tolerance BEFORE anything is copied
                (exit 1 below it); then the manifest, text index, vector
                table and bundles copied (hold/carry.py, the source left
                whole), proven byte for byte by digest, and the counts.
                Both collections' write locks: `node pause` them first.
      swap      after the gate: the predecessor is forgotten by the operator
                — this step prints the exact `forget` and its size and exits
                2, deleting nothing; run again after it, and the new
                collection takes the name and the predecessor's file (its
                codex, and embed "off", excepted).

    `--space-from <held collection>` is case E, A SECOND COLLECTION IN A HELD
    SPACE (the legal collections, 2026-11-08: neuris and eurlex in legi's
    Nemotron space). The space is the held collection's, copied with its
    layers (`create --space-from`, 02 §2.7), and its reference vectors are
    REUSED (`--calibration-from`, RULE 1), never re-embedded — so a copy that
    drifted from its source cannot arise (new-collection.md's review: the
    hand route re-embedded and only warned). Its endpoint, wire format and
    model are the held collection's file's unless given (they must agree).
      resolve   the held space; the plugin must cut as that space's layers do
                (its own layers, from the recipe alone, equal them) or its
                records would not be the space's; a recipe that states a
                space must state THAT space (its `space_id`); the twin states
                a CPU run of the space's weights.
      check     as case A.
      make      create, the space and layers copied, the reference reused,
                the source's measured tolerance with them; the source's
                calibration record copied beside it.
      cpu-reference, gate  as case A (the CPU lane from the node's store, so
                nothing the source's `new` computed is computed again)."""
    import argparse
    import copy
    import decimal

    from app import collections as collections_mod, node_state, run_check, vector_place
    from app.hold import calibrate as calib, codex as cx, recreate, workflow as wf
    say = (lambda line: print(line, file=sys.stderr))
    if getattr(a, "sister_of", None):
        return _sister_new(a, say)
    if getattr(a, "encoder_from", None):
        raise CodexError("--encoder-from COLLECTION is a sister's (--sister-of): her sister's layers with "
                         "that collection's encoder side")
    if not a.recipe:
        raise CodexError("--recipe FILE: the space and what the plugin does not default (only a "
                         "sister, `--sister-of`, is derived from her sister's Codex and takes none)")
    recipe = _recipe(a.recipe)
    re_create = bool(getattr(a, "re_create", False))
    space_from = getattr(a, "space_from", None)
    # THE DEFAULT ENCODER (02 §2.4, amended 2026-11-29), where the recipe
    # states no space: case A's, and case F's too (amended 2026-12-15, D7) — a
    # re-creation KEEPS its predecessor's space, so a defaulted one is held
    # to it (`recreate.refusal`, in words) and goes on only where the default
    # IS that space, with the figures side D8 adds where its records carry
    # figures (A1m: gutenberg-nemo, made by the default, re-created with
    # figures and nothing typed, RULE 2). A copy takes the held one's
    defaulted = not space_from and _default_space(recipe, say=say)
    given = copy.deepcopy(recipe)
    source = None
    if space_from and re_create:
        raise CodexError("--space-from (case E) and --re-create (case F) are two cases: a "
                         "re-creation keeps its predecessor's space, a copy takes another's")
    if space_from:
        source = _space_from_source(a, recipe)
        recipe = _space_from_recipe(a.plugin, recipe, source[1])

    # resolve: the recipe's inputs, and nothing typed twice
    space = recipe.get("space") or {}
    ctx = int(space.get("ctx") or 0)
    cut = space.get("cut") or "characters"
    instruction = (space.get("document") or {}).get("instruction")
    set_id = (space.get("calibration") or {}).get("set")
    enc = space.get("encoder") or {}
    if ctx <= 0 or not set_id or not enc.get("weights") or not (isinstance(enc.get("engine"), dict)
                                                                 or defaulted):
        raise CodexError(f"{a.recipe}: the space states ctx, calibration.set, encoder.weights and "
                         f"encoder.engine; `new` measures with those and nothing else")
    if (space.get("query") or {}).get("encoder"):
        raise CodexError(f"{a.recipe}: the space names a question encoder (space.query.encoder): that is "
                         f"case B of docs/notes/new-collection.md, whose question side is measured too, "
                         f"and the workflow does not run it yet (phase 3). Nothing was asked or measured")
    if re_create:
        _recreate_encoder(a)
    elif source is not None:
        _space_from_encoder(a, source[0])
    elif not a.encoder:
        raise CodexError("--encoder URL names the endpoint of the recipe's encoder")
    api = check_api(a.api)
    model = model_keys(a.encoder, embed_model=a.embed_model)[0]
    if defaulted:
        # the default's engine: the one the card's run of its weights states
        _default_engine(space, a.encoder, api, model)
    # the figures side's engine: the one the node's figure load states (D8)
    _figures_engine(space, a.encoder, api, model)
    # THE CPU TWIN IS DETERMINED (RULE 2; operator, 2026-11-22): the encoder's
    # name with -cpu where none is given, held below to a CPU run of the
    # recipe's own weights
    from app.rage import reference as rage_reference
    a.cpu_model = a.cpu_model or rage_reference.twin(model)
    inputs = {"plugin": a.plugin, "recipe": given, "name": a.name, "encoder": a.encoder, "api": api,
              "embed_model": model, "cpu_model": a.cpu_model, "platform_image": a.platform_image}
    if re_create:
        inputs.update(re_create=True, sample=int(a.sample))
    if source is not None:
        inputs.update(space_from=source[0], space_id=source[1].space_id)
    run = wf.Run(wf.case("F" if re_create else "E" if source is not None else "A"), a.name, inputs, say=say,
                 dry=bool(getattr(a, "dry_run", False)))
    pred = kept = None
    interim = recreate.interim_name(a.name)
    if re_create:
        pred, kept = _recreate_predecessor(a.root, a.name, run)
    set_id, texts = calib.load_set(set_id)
    twin_recipe = collections_mod.EmbedRecipe(url=a.encoder, api=api, model=a.cpu_model, dtype="f32",
                                              ctx=ctx, document_instruction=instruction, cut=cut)
    stated = run_check.stated_run(twin_recipe, probe_item=run_check.PROBE)
    if stated.driver != "cpu":
        raise CodexError(f"--cpu-model {a.cpu_model} states a run on {stated.driver!r}, not the CPU")
    if stated.weights != enc["weights"]:
        raise CodexError(f"--cpu-model {a.cpu_model} runs weights {stated.weights[:23]}…, the "
                         f"recipe's are {enc['weights'][:23]}…: a twin is the same weights")
    run.at("resolve", f"ctx {ctx}, cut {cut}, document instruction {instruction!r}, set {set_id[:23]}…; "
                      f"{model} with its CPU twin {a.cpu_model}"
                      + (f"; re-creates {a.name} ({pred.collection_id[:23]}…)" if pred is not None else
                         f"; re-creates {a.name}, forgotten since" if re_create else "")
                      + (f"; the space of {source[0]} ({source[1].space_id[:23]}…), its reference reused"
                         if source is not None else ""))
    # BOTH ENGINES AS 09 §9.3 OBJECTS NOW, through the recipe reader (TOML has
    # no null: `variant` absent is null, template._engine_from_recipe), so the
    # dry run refuses exactly what the run refuses. München, 2026-11-07: the
    # recipe's engine went to engine_from_dict raw, the dry run never built it,
    # passed, and the run stopped at calibrate on "missing field(s) variant"
    ref_engine = cx.engine_from_dict(tpl._engine_from_recipe(enc["engine"], "space.encoder.engine"),
                                     "space.encoder.engine")
    twin_engine = cx.engine_from_dict(stated.engine, "the twin's run")

    # check: BEFORE ANY MEASUREMENT, so a refusal costs no card lane
    existing = dry_codex = None
    changed: list[str] = []
    if re_create:
        existing, dry_codex, changed = _recreate_check(a, run, recipe, pred, kept, interim,
                                                       defaulted=defaulted)
    else:
        a.platform_image = preflight_create(recipe, a.platform_image)
        try:
            existing = col.resolve(a.root, a.name)
        except CodexError:
            existing = None
    if existing is not None and re_create:
        pass                                # held to the recipe by `_recreate_check`
    elif existing is not None:
        dry = copy.deepcopy(recipe)
        # the tolerance is outside space_id (02 §2.4) and not measured yet
        dry["space"].setdefault("tolerance", "0.99")
        differs = _differs_from(existing[1], col.dry_codex(a.plugin, dry, platform_image=a.platform_image))
        if differs:
            raise CodexError(f"{existing[0]} exists and is not the collection this recipe makes: "
                             f"{'; '.join(differs)}. A collection is not changed in place; forget it "
                             f"and run `new` again (RULE 1 for one nothing was published from)")
        run.at("check", f"{existing[0]} exists, space {existing[1].space_id[:23]}…: the recipe's")
    elif not re_create:
        run.at("check", f"{a.name} is new; platform image {a.platform_image[:23]}…")
    if run.dry:
        # the pilot rule: München reads a dry run before every whole run
        return _new_dry_run(a, run, recipe, pred, dry_codex, changed, existing, interim, api=api,
                            model=model, ctx=ctx, cut=cut, instruction=instruction)

    if source is not None:
        by = f"louise hold collection new {a.plugin} --name {a.name} (case E: paused until the gate)"
        paused_here = _hold_off_worker(a.root, a.name, by)
        try:
            return _space_from_make(a, run, recipe, source, existing, api=api, say=say)
        finally:
            _let_worker_back(a.name, by, paused_here)

    # calibrate, on the inputs the gate sends
    reference = calib.Endpoint(file=f"{a.recipe} (space.encoder)", url=a.encoder, api=api, model=model,
                               weights=enc["weights"],
                               engine=ref_engine)
    twin = calib.Endpoint(file=f"the CPU twin {a.cpu_model}", url=a.encoder, api=api, model=a.cpu_model,
                          weights=stated.weights, engine=twin_engine)
    measured = run.done("calibrate")
    if measured is not None:
        card = run_check.stated_run(collections_mod.EmbedRecipe(
            url=a.encoder, api=api, model=model, dtype="f32", ctx=ctx, document_instruction=instruction,
            cut=cut), probe_item=run_check.PROBE)
        if card.run_id not in ((measured.get("reference") or {}).get("runs") or ()):
            measured = None
            say("new: the card states another run than the one calibrated: measured again")
    if measured is not None:
        run.at("calibrate", "kept from the earlier run (the card states the run it was measured on)")
    else:
        run.at("calibrate", f"{model} against {a.cpu_model} (the CPU lane from the node's store when kept)")
        measured = calib.measure(reference, [twin], set_id=set_id, texts=texts,
                                 embed=calib.http_embed(ctx, document_instruction=instruction,
                                                        set_id=set_id, cut=cut))
        measured.update(ctx=ctx, cut=cut, instruction=instruction, cpu_model=a.cpu_model)
        run.record("calibrate", measured)
    tolerance = measured["tolerance"]

    # tolerance: the measured one
    said = space.get("tolerance")
    if said is None:
        space["tolerance"] = tolerance
        run.at("tolerance", f"{tolerance} (measured; the recipe stated none)")
    elif decimal.Decimal(str(said)) != decimal.Decimal(tolerance):
        raise CodexError(f"{a.recipe}: space.tolerance is {said}, and {tolerance} was measured on "
                         f"the space's own inputs: write {tolerance} (a tolerance is measured, "
                         f"never chosen)")
    else:
        run.at("tolerance", f"{tolerance} (the recipe's, measured)")
    run.record("tolerance", {"tolerance": tolerance})

    # make: create, or hold the collection already made to the measured tolerance.
    # Case A is PAUSED from before her file exists until her gate has run
    # (`_hold_off_worker`); case F's interim is paused until the swap
    by_a = f"louise hold collection new {a.plugin} --name {a.name} (case A: paused until the gate)"
    paused_here = False if re_create else _hold_off_worker(a.root, a.name, by_a)
    if existing is not None:
        name, codex = existing
        if decimal.Decimal(str(codex.space.tolerance)) != decimal.Decimal(tolerance):
            raise CodexError(f"{name} exists with tolerance {codex.space.tolerance}, and {tolerance} was "
                             f"measured on its own inputs: a collection is not changed in place; forget "
                             f"it and run `new` again (RULE 1 for one nothing was published from)")
        run.at("make", f"{name} exists, its space the recipe's: kept")
    else:
        if re_create:
            # case F: made under its interim name and PAUSED until the swap —
            # the worker must not discover, fetch or embed for a collection
            # whose manifest, index and vectors are about to be carried in
            node_state.set_paused(interim, True, by=f"louise hold collection new --re-create {a.name} "
                                                    f"{CASE_F_PAUSE}")
        # THE BUILD AREA (storage-tiering.md §8, operator 2026-11-07): the new
        # collection's vector table is built there, placed BEFORE its file
        # exists so no writer can have begun one elsewhere; it moves to the
        # data pool when it takes over (case F's swap; `hold vectors move`)
        target = interim if re_create else a.name
        placed = vector_place.place_new(a.root, target)
        try:
            codex, held = create_from(a.root, a.plugin, recipe, platform_image=a.platform_image,
                                      encoder=a.encoder, name=target, api=api,
                                      embed_model=a.embed_model)
        except BaseException:
            vector_place.unplace_new(a.root, target)
            raise
        name = col.name_of(a.root, codex.collection_id)
        run.at("make", f"{name}  {codex.collection_id}  (held: {held})"
                       + (f"; engine {codex.space.encoder.engine.engine_id[:23]}…, paused until the swap"
                          if re_create else "")
                       + (f"; its vector table built in the build area, {placed}" if placed else ""))
    state = a.root / name / "state"
    state.mkdir(parents=True, exist_ok=True)
    (state / "calibration.json").write_text(json.dumps(measured, indent=1, sort_keys=True), encoding="utf-8")
    run.record("make", {"collection_id": codex.collection_id})
    if re_create:
        # THE FAMILY LINK (app/rage/family.py): what an annotation of the
        # predecessor applies to follows the re-creation (operator, 2026-11-28)
        pred_id = pred.collection_id if pred is not None else (
            ((kept or {}).get("predecessor") or {}).get("collection_id"))
        if pred_id and pred_id != codex.collection_id:
            recreate.record_predecessor(a.root, name, pred_id)
            # ... and what the users tab hides of the predecessor (07 §7.4, by
            # id) hides this one too — here for a predecessor forgotten since,
            # whose file the create could not read (recreate.follow_hides)
            recreate.follow_hides(a.root, name, codex.collection_id, say, predecessor_id=pred_id)

    # carry (case F): what the predecessor holds that is provably identical
    if re_create:
        _recreate_carry(a, run, name, codex, pred, measured, say)

    # cpu-reference, from the store entry calibrate made, and the gate,
    # against the run that answers now: both run again on a rerun. Each runs
    # in this process and its write lock is released when it returns
    # (`_sub_command`): normattiva's swap, 2026-11-07, found the collection
    # held by the gate of its own run
    try:
        rc, stopped = _new_reference_and_gate(a, run, name, say)
    finally:
        _let_worker_back(name, by_a, paused_here)
    if stopped:
        return rc
    if not re_create and vector_place.tier(vector_place.table_dir(a.root, name)) == vector_place.BUILD:
        say(f"{name}: its vector table is built in the build area "
            f"({vector_place.physical(vector_place.table_dir(a.root, name))}); when it takes over from the "
            f"collection people search: louise hold vectors move {name} --to hot")
    # swap (case F): the predecessor forgotten by the operator, then its name
    if re_create and rc == 0:
        rc = _recreate_swap(a, run, name, codex, say)
        if rc != 0:
            return rc
        name = a.name
    # RULE 2 (2026-11-06): what would still stop it once turned on, said now —
    # wikidata was turned on after `new` and sat paused for hours. The setting
    # is said on the line above, so it is left out here
    blockers = node_state.embedding_blockers(name, None) if rc == 0 else []
    if blockers:
        say(f"{name}: turned on, it still embeds nothing until "
            f"{'this is' if len(blockers) == 1 else 'these are'} lifted:")
        for line in blockers:
            say(f"  {line}")
    return rc


#: how long `new` waits, once it has paused a collection, for the worker to
#: finish its unit and give back her writer (it does at its next round:
#: worker._hold_locks); bounded, as every wait on another subsystem
WORKER_LET_GO_S = 600.0


def _hold_off_worker(root, name: str, by: str, *, wait_s: float | None = None) -> bool:
    """The collection PAUSED while `new` makes her and runs her CPU reference
    and gate, so the worker takes none of her writers meanwhile (München,
    2026-11-08: legi's gate was refused, "held by the node (worker)", which
    took her writer the moment her file appeared). Where the worker holds it
    already (a rerun), its unit is waited for, at most `wait_s`; past that the
    gate's own refusal says who holds it. True when THIS paused her: only
    then does `_let_worker_back` resume her, so an operator's pause stands."""
    from app import node_state
    from app.hold import lock as lock_mod
    here = name not in node_state.paused_collections()
    if here:
        node_state.set_paused(name, True, by=by)
    lock_mod.wait_while_held(lock_mod.state_dir(Path(root), name),
                             WORKER_LET_GO_S if wait_s is None else wait_s)
    return here


def _let_worker_back(name: str, by: str, paused_here: bool) -> None:
    from app import node_state
    if paused_here:
        node_state.set_paused(name, False, by=by)


def _new_reference_and_gate(a, run, name: str, say) -> tuple[int, bool]:
    """`new`'s cpu-reference and gate steps, for every case that has them:
    `(rc, stopped)` — stopped when the CPU reference did not exit 0. Each runs
    in this process and its write lock is released when it returns
    (`_sub_command`): normattiva's swap, 2026-11-07, found the collection held
    by the gate of its own run. The new collection INHERITS the reference
    where the node holds it for her space's inputs (operator, 2026-11-22: "A
    collection then inherits the reference cpu model upon creation if already
    present on the node"): `cpu-reference` resolves it through RAGE's API and
    asks no twin (app/rage/reference.py)."""
    import argparse
    run.at("cpu-reference", "the node's, inherited where it holds the space's key; else made once for the node")
    with _sub_command():
        rc = cmd_embedder_cpu_reference(argparse.Namespace(root=a.root, collection=name, model=a.cpu_model,
                                                           query_model=None, again=False))
    if rc != 0:
        say(f"stopped at cpu-reference: it exited {rc}")
        return rc, True
    run.record("cpu-reference")
    if getattr(a, "no_gate", False):
        # THE TWIN AT NIGHT, THE CARD GATE PAUSED (operator, 2026-12-16): a
        # CPU twin is qualified beside embedding, a new engine's card gate
        # with the node acquire-only (approved-encoders.md, swap step 0).
        # `--no-gate` ends here; the next `new` repeats cpu-reference from
        # the store (no twin asked) and runs the gate
        say(f"{name}: stopped after cpu-reference (--no-gate): the gate runs at the next "
            f"`new` with the same flags, which takes the reference from the node's store")
        return 0, True
    run.at("gate", "hold embedder check")
    with _sub_command():
        # her statement only: the embedder's run is judged against her
        # reference, from its kept answers where another space gated it
        rc = cmd_embedder_check(argparse.Namespace(root=a.root, collection=name, accept=False,
                                                   model=None, query_model=None,
                                                   remeasure=False, only=True))
    run.record("gate", {"rc": rc})
    say(f"{name}: {'the gate PASSED; embedding stays off until the operator turns it on' if rc == 0 else f'the gate exited {rc}: nothing may be embedded'}")
    return rc, False


# ---- case J, a sister (docs/notes/new-collection.md; 02 §2.7) ----

def _index_identities(root: Path, her_sister_name: str, name: str) -> tuple[str | None, str | None]:
    """The two collections' text-index identities (app/text_index.py), from
    their held files; (None, None) where either cannot be read."""
    import dataclasses
    from app import collections as collections_mod, text_index
    from app.hold import deposit
    try:
        a = collections_mod._load_one(deposit.held_file(root, her_sister_name))
        b = collections_mod._load_one(deposit.held_file(root, name))
        # HER RUN IS HER SISTER'S: she seeds from her sister's latest snapshot,
        # so before the seed her own (the Codex's first run) is not what she
        # will hold — and the dry run, which takes her sister's, agrees
        b = dataclasses.replace(b, snapshot=a.snapshot)
        return text_index.identity(a), text_index.identity(b)
    except Exception:   # noqa: BLE001 — unknown: she is given her own copy
        return None, None


def _planned_identities_equal(root: Path, her_sister_name: str, name: str, her_sister, planned) -> bool:
    """The dry run's answer to what the carry compares (`_index_identities`):
    her text-index identity, computed from the Codex she would be — her
    sister's with the planned space (`--space-from`) or the planned Codex
    itself (`--encoder-from`, layer params) — and her sister's file (its
    slices, which she takes) against her sister's own. False where either
    cannot be computed: the room then counts the copy."""
    import dataclasses
    from app import collections as collections_mod, text_index
    from app.hold import deposit
    try:
        mine = collections_mod._load_one(deposit.held_file(root, her_sister_name))
        planned = planned if getattr(planned, "derived_from", None) == her_sister.collection_id \
            else dataclasses.replace(her_sister, space=planned.space)
        theirs = dataclasses.replace(mine, name=name, codex=planned)
        a, b = text_index.identity(mine), text_index.identity(theirs)
    except Exception:   # noqa: BLE001 — unknown: counted as a copy
        return False
    return a is not None and a == b


def _form_text_index(root: Path, her_sister_name: str, name: str, *, probe: bool = False) -> str | None:
    """A sister carried beside her sister, their index identities equal,
    READS her sister's own index from now on (app/text_index.py `share`, the
    operator's default B): a placement naming `<sister>/index`, her marks
    reconciled once from her sister's COMMITTED marks (invariant 2). It moves
    nothing and never takes her sister's index writer, so it needs no node
    stop (the coordinator's call, 2026-11-27: the operator makes
    gutenberg-nemo through the API, whose route runs inside the worker); her
    own lock is held while she is written. None: their identities differ
    (she holds a copy). `probe`: nothing to check, nothing written."""
    from app import text_index
    if probe:
        return None
    ia, ib = _index_identities(root, her_sister_name, name)
    if ia is None or ia != ib:
        return None
    return text_index.share(root, her_sister_name, name, ia, log=lambda m: None)


def cmd_collection_refit(a) -> int:
    """`hold collection refit <collection> --layer-param KEY=VALUE [...]
    [--dry-run]` — the collection's encoder window changed OFFLINE
    (app/hold/refit.py; the operator, 2026-11-27: "you fucking stop the node,
    delete the vectors and the indexing of the only book that is affected by
    the change, change the chunker offline, rewrite the codex and regenerate
    the collection's identity, then replace it's identity everywhere. You
    restart the node and it's done"). Exit 3 while the worker runs. A rerun
    continues where a crash stopped it. No rollback in code: the ZFS
    snapshot taken first is the rollback."""
    from app.hold import refit as refit_mod, reliability as rel
    root = Path(a.root)
    name = a.collection
    params = _layer_params(a.layer_param)
    given = getattr(a, "reliability", None)
    sister = getattr(a, "reliability_of", None)
    credits_of = getattr(a, "archive_credits_of", None)
    if sum(map(bool, (params, given, sister, credits_of))) != 1:
        raise CodexError("refit: --layer-param KEY=VALUE (the encoder window, max_tokens=N and "
                         "tokenizer=sha256:… together), --reliability FILE (a step-sister's default "
                         "reliability index, 09 §9.3 version 14), --reliability-of SISTER (the index of "
                         "her descriptions' author, held by SISTER or by herself) or --archive-credits-of "
                         "SISTER (the archive entries her layers read, 02 §2.7), one of the four")
    old = refit_mod.predecessor(root, name)
    make = None
    genesis = None
    if credits_of:
        from app import collections as collections_mod
        from app.hold import collection as col, deposit
        of = col.resolve(root, credits_of)[1]
        make = lambda c: refit_mod.with_archive_credits(c, of)     # noqa: E731
        layers = old.layers
        new = make(old)                                 # refused in words before anything
        # what she imports stays what she imported: her sister's space's vectors are not hers
        imported = collections_mod._load_one(deposit.held_file(root, name)).genesis_archive
        first = [c.archive for c in cx.archive_credits(new)]
        if (first[0] if first else None) != imported:
            genesis = imported or ""
    elif given or sister:
        if sister:
            from app.hold import collection as col
            of = old if sister == name else col.resolve(root, sister)[1]
            entries = rel.of_author(of, old)
        else:
            entries = rel.load(given)
        make = lambda c: rel.with_index(c, entries)     # noqa: E731
        layers = old.layers
        make(old)                                       # refused in words before anything
    else:
        layers = _layers_with(old, params)
        refit_mod.new_codex(old, layers)              # refused in words before anything
    key = None
    try:
        from app.bundles import keys as node_keys
        key = node_keys.load_signing_key()
    except Exception:   # noqa: BLE001 — no key: the plan refuses it (exit 2), naming where the key is
        key = None
    log = lambda m: print(m, flush=True)        # noqa: E731
    if a.dry_run:
        pl = refit_mod.plan(root, name, layers, key=key, processes=a.processes, dry=True,
                            affected_max=a.affected_max, log=log, make=make, genesis=genesis)
        print(f"refit {name} (a dry run: nothing written)")
        print(f"  from        {pl['from']}")
        print(f"  to          {pl['to']}")
        if credits_of:
            added = [c for c in cx.archive_credits(pl["codex"]) if c not in cx.archive_credits(old)]
            for c in added:
                print(f"  credit      archive {c.archive} from {credits_of}: coverage {json.dumps(c.coverage)}")
            print(f"  space       {pl['codex'].space_id} (unchanged)")
            print(f"  file        genesis_archive = {json.dumps(genesis)} (imports none of its vectors)"
                  if genesis is not None else "  file        genesis_archive as it is")
            print("  affected    none: a credit is in no record byte, and her stored cut is her sister's")
        elif make is not None:
            author = rel.author_of((old.step_of or {}).get("method") or {})
            print(f"  author      {author['id']} — model {author['model'][:23]}…, prompt {author['prompt'][:23]}…")
            for e in pl["codex"].reliability or ():
                print(f"  index       {e['method'][:23]}… {e['stratum'] or 'all records'}: {rel.shown(e)} "
                      f"(sample {e['sample']['id']}, scored {e['scored']}"
                      + (f", from {sister}" if sister and sister != name else "") + ")")
            print("  affected    none: the index is in no record byte and moves no cut")
        else:
            print(f"  affected    {len(pl['changed'])} of {pl['documents']} document(s) (bound {pl['bound']}): "
                  + (", ".join(c[1] for c in pl["changed"][:10]) + (" …" if len(pl["changed"]) > 10 else "")
                     if pl["changed"] else "none — nothing to refit"))
        if pl["uncut"]:
            print(f"  uncut       {len(pl['uncut'])} document(s) uncut at both layers, holding nothing: unchanged "
                  f"({', '.join(pl['uncut'][:10])}{' …' if len(pl['uncut']) > 10 else ''}; the first: "
                  f"{pl['first_uncut']})")
        if pl["kept_errors"]:
            print(f"  errors      {len(pl['kept_errors'])} affected document(s) keep their error (only the "
                  f"encoder's refusal of an over-window input is cleared): {', '.join(pl['kept_errors'][:10])}")
        print(f"  parts       " + (", ".join(p["path"] for p in pl["parts"]) or "none"))
        print(f"  others      " + (", ".join(f"{o} → {pl['others_to'][o][:23]}…" for o in pl["others"]) or "none")
              + " (re-keyed to the new id)")
        for n, table in pl["sweep"].items():       # every file naming an old id, by what is done with it
            kinds: dict = {}
            for rel, (what, said) in sorted(table.items()):
                kinds.setdefault((what, said), []).append(f"{n}/{rel}")
            for (what, said), rels in sorted(kinds.items()):
                print(f"  files       {len(rels)} {what} — {said}: {', '.join(rels[:3])}"
                      + (f" and {len(rels) - 3} more" if len(rels) > 3 else ""))
        for line in pl["effects"]:
            print(f"  changes     {line}")
        print("  first       take a ZFS snapshot of every dataset holding these — that is the rollback (the "
              "host's step, the operator's or München's):")
        for what, path in pl["datasets"]:
            print(f"                {what}: {path}")
        print(f"  runs        offline: {refit_mod.STAY_DOWN}")
        for code, why in pl["refusals"]:
            print(f"  REFUSED     (exit {code}) {why}")
        if pl["refusals"]:
            return pl["refusals"][0][0]
        print("  steps       reset those documents, write the new Codex, rewrite their parts and the snapshot, "
              "replace the old id everywhere, re-key the others and platform.toml, attest; then restart the node")
        return 0
    refit_mod.run(root, name, layers, key=key, now=_utc_now(), processes=a.processes,
                  affected_max=a.affected_max, log=log, make=make, genesis=genesis)
    return 0


def cmd_collection_refit_weights(a) -> int:
    """`hold collection refit-weights --was OLD --weights NEW [--label TEXT]
    [--dry-run]` — every held collection whose encoder is the file OLD
    adopts NEW IN PLACE, NEW being OLD with other descriptive metadata and
    every tensor byte for byte (app/hold/reweigh.py, A1m; operator,
    2026-12-14: "transform in place ... to adopt seamlessly the 3.5.1 nemo
    embedder"). Offline, as `refit`. A rerun continues where a crash
    stopped it; the ZFS snapshot taken first is the rollback."""
    from app.hold import refit as refit_mod, reweigh
    root = Path(a.root)
    key = None
    try:
        from app.bundles import keys as node_keys
        key = node_keys.load_signing_key()
    except Exception:   # noqa: BLE001 — no key: the plan refuses it (exit 2), naming where the key is
        key = None
    log = lambda m: print(m, flush=True)        # noqa: E731
    if not a.dry_run:
        reweigh.run(root, a.was, a.weights, key=key, now=_utc_now(), label=a.label, log=log)
        return 0
    pl = reweigh.plan(root, a.was, a.weights, key=key, label=a.label, dry=True, log=log)
    gib = lambda n: f"{n / (1 << 30):.2f} GiB"      # noqa: E731
    print("refit-weights (a dry run: nothing written)")
    print(f"  was         {pl['was']}  {a.was}")
    print(f"  now         {pl['now']}  {a.weights}")
    for line in pl["proof"].lines():
        print(f"  proof       {line}")
    print(f"  order       {', '.join(pl['order'])}")
    datasets: dict[str, str] = {}
    for n in pl["order"]:
        x = pl["members"][n]
        print(f"  {n}")
        print(f"    id        {x['from'][:23]}… → {x['to'][:23]}…")
        print(f"    space     {x['space_from'][:23]}… → {x['space_to'][:23]}…")
        for o, nw in x["names"]:
            print(f"    names     {o[:23]}… → {nw[:23]}… (a member it names)")
        print(f"    label     {pl['codexes'][n].space.encoder.label}")
        print(f"    snapshots {x['snapshots']['count']} written again ({gib(x['snapshots']['bytes'])}; the old "
              f"set aside), {x['seals']} seals member(s)")
        b = x["bundles"]
        print(f"    bundles   {b['own']} of this node re-keyed in place ({gib(b['bytes'])} of vectors renamed, "
              f"none copied); {len(b['aside'])} set aside"
              + (f": {', '.join(f'{r} ({w})' for r, w in b['aside'][:3])}" + (" …" if len(b["aside"]) > 3 else "")
                 if b["aside"] else ""))
        kinds: dict = {}
        for rel, (what, said) in sorted(x["sweep"].items()):
            kinds.setdefault((what, said), []).append(rel)
        for (what, said), rels in sorted(kinds.items()):
            print(f"    files     {len(rels)} {what} — {said}: {', '.join(rels[:3])}"
                  + (f" and {len(rels) - 3} more" if len(rels) > 3 else ""))
        for src, dst, there in x["references"]:
            print(f"    reference {'copied from ' + src if there else 'none held for the old weights (' + src + ')'}"
                  f" → {dst}")
        for what, path in x["datasets"]:
            datasets.setdefault(path, what)
    for o, targets in sorted(pl["others"].items()):
        print(f"  other       {o} (annotates {', '.join(targets)}) → {pl['others_to'][o][:23]}…")
    if pl["quarantine"] is not None:
        print("  platform    quarantine_in_use_before names the new ids (through its writer)")
    if pl.get("hides"):
        print(f"  users       the hide lists of {', '.join(pl['hides'])} name the new ids (through its writer): "
              f"hidden from them as before")
    print("  first       take a ZFS snapshot of every dataset holding these — that is the rollback:")
    from app import config
    datasets.setdefault(refit_mod.where(os.path.realpath(config.louise_root() / "state" / "cpu-reference")),
                        "the CPU reference store")
    # the two files outside every collection it writes, each where it is written
    if pl["quarantine"] is not None:
        from app import platform_config
        datasets.setdefault(refit_mod.where(os.path.realpath(platform_config.platform_path())), "platform.toml")
    if pl.get("hides"):
        from app import users as users_mod
        datasets.setdefault(refit_mod.where(os.path.realpath(users_mod.path())), "users.toml")
    for path, what in sorted(datasets.items(), key=lambda kv: kv[1]):
        print(f"                {what}: {path}")
    print(f"  runs        offline: {refit_mod.STAY_DOWN}")
    for code, why in pl["refusals"]:
        print(f"  REFUSED     (exit {code}) {why}")
    if pl["refusals"]:
        return pl["refusals"][0][0]
    print("  after       point the model files at the new weights; `louise hold embedder cpu-reference "
          "<collection>` once per collection; start the node: each new space is gated by the worker")
    return 0


def _layer_params(given: list[str] | None) -> dict[str, Any]:
    """`["header=false", "max_tokens=512"]` → `{"header": False, "max_tokens": 512}`:
    each value read as JSON, a bare word as a string."""
    out: dict[str, Any] = {}
    for item in given or ():
        key, sep, value = str(item).partition("=")
        key = key.strip()
        if not sep or not key:
            raise CodexError(f"--layer-param {item!r}: KEY=VALUE")
        try:
            out[key] = json.loads(value)
        except ValueError:
            out[key] = value
    return out


def _said(params: dict[str, Any]) -> str:
    return ", ".join(f"{k} = {json.dumps(v)}" for k, v in params.items())


def _layers_with(codex, params: dict[str, Any]) -> tuple:
    """The collection's layers with `params` changed in every layer whose
    chunker has them. A param the chunker already states, to another value;
    or one it TAKES without requiring it (`layers.OPTIONAL_PARAMS`: `fixed`'s
    encoder window, `max_tokens` with its `tokenizer`, both or neither —
    operator, 2026-11-27, gutenberg), checked as a Codex would check it
    (`layers.check_params`). Any other new param is a chunker's own change
    (chunking_context, the architecture session's B), and the same values
    are the same space."""
    import dataclasses

    from app import layers as layers_mod
    changed: set[str] = set()
    out = []
    for i, layer in enumerate(codex.layers):
        cur = dict(layer.chunker.params or {})
        optional = layers_mod.OPTIONAL_PARAMS.get(layer.chunker.id, ())
        mine = {k: v for k, v in params.items() if k in cur or k in optional}
        for k, v in mine.items():
            if k not in optional and cur[k] == v:
                raise CodexError(f"--layer-param {k}={json.dumps(v)}: {layer.chunker.id} has it already; "
                                 f"the same value is the same space")
        group = {k: v for k, v in mine.items() if k in optional}
        if group and all(k in cur and cur[k] == v for k, v in group.items()):
            raise CodexError(f"--layer-param {_said(group)}: {layer.chunker.id} has it already; the same "
                             f"values are the same space")
        changed |= set(mine)
        cur.update(mine)
        if group:
            try:
                layers_mod.check_params(cur, chunker=layer.chunker.id,
                                        where=f"--layer-param (layer {i}, {layer.chunker.id})")
            except layers_mod.LayerError as e:
                raise CodexError(str(e)) from None
        out.append(dataclasses.replace(layer, chunker=dataclasses.replace(layer.chunker, params=cur)))
    unknown = sorted(set(params) - changed)
    if unknown:
        have = sorted({k for l in codex.layers for k in (l.chunker.params or {})})
        takes = sorted({k for l in codex.layers for k in layers_mod.OPTIONAL_PARAMS.get(l.chunker.id, ())})
        raise CodexError(f"--layer-param {', '.join(unknown)}: no layer's chunker states it (they state "
                         f"{', '.join(have) or 'none'}" + (f"; they take {', '.join(takes)}" if takes else "")
                         + "); a new param is the chunker's own change")
    _tokenizers_load(out)
    return tuple(out)


def _tokenizers_load(layers) -> None:
    """Every tokenizer the layers pin found and loaded (`TOKENIZERS_DIR`, its
    sha256 the one named) before anything else: one the cut cannot load made
    every document a cut error (the second independent read of 5a93b7c7, 1)."""
    from app.plugins.wikidata import chunker as pinned
    for i, layer in enumerate(layers):
        sha = (layer.chunker.params or {}).get("tokenizer")
        if sha is None:
            continue
        try:
            pinned.tokenizer_for(sha)
        except Exception as e:   # noqa: BLE001 — TokenizerMissing, ChunkerError, a broken file: refused in words
            raise CodexError(f"--layer-param tokenizer={sha}: layer {i}'s tokenizer cannot be loaded "
                             f"({type(e).__name__}: {e}); nothing was written") from None


def _encoder_of(root, name: str, fallback: dict) -> dict:
    """The [encoder] of a held collection's file, as `_write_held_file` takes
    it (her sister's endpoint serves her: the same encoder and run); the
    resolved flags where the file names none."""
    path = _held_file(root, name)
    enc = (tomllib.loads(path.read_text(encoding="utf-8")).get("encoder") or {}) if path.is_file() else {}
    if not enc.get("url"):
        return {k: v for k, v in fallback.items() if v}
    return {"encoder": enc["url"], "query_encoder": enc.get("query_url"), "api": enc.get("api") or "openai",
            "embed_model": enc.get("embed_model"), "query_model": enc.get("query_model")}


def _sister_new(a, say) -> int:
    """`new <plugin> --name N --sister-of SISTER --space-from SPACE [--dry-run]`:
    case J's SISTER (02 §2.7; operator, 2026-11-08: "Make J, it is time to do
    it" — normattiva-nemo, Normattiva's records in the legal Nemotron
    space). Her sister's corpus and records, the space of a held collection;
    nothing parsed or indexed again (RULE 1), nothing of her sister's
    vectors carried (another space):
      resolve   her sister; the space's collection (as case E: its space and
                layers, reference, endpoint and model; refused for a question
                encoder or a pair set); her sister must cut as that space's
                layers do and use its cleaning, or her chunks would not be the
                new sister's; the twin states a CPU run of the space's weights.
      check     a collection of that name already made is held to being this
                sister (her sister, her space).
      make      `derive` (the space and layers copied, the reference
                inherited, never re-embedded); paused until the carry ends, so
                the worker writes nothing into the manifest the carry copies.
      carry     her parts seeded from her sister's latest snapshot (her own
                copy, each checked against its root), her sister's origin
                shared, then her manifest copied and her text index shared or
                copied (hold/carry.py
                A1i: every mark, queue, chunk-hash and bundle of her sister's
                vectors emptied in the copy) and proven (documents counted,
                the index byte for byte); the licence ack carried where the
                terms are the same bytes. Both write locks: `node pause` her
                sister first.
      cpu-reference, gate  as case A (the CPU lane from the node's store).
    A sister into a NEW space (her own recipe, calibrated here) is phase 4;
    daughters and correctives too. Embedding stays off."""
    import shutil

    from app import node_state, run_check, vector_place
    from app import collections as collections_mod
    from app.hold import carry as carry_mod, change as change_mod, lock as lock_mod, recreate, workflow as wf
    root = Path(a.root)
    if getattr(a, "re_create", False):
        raise CodexError("--sister-of (case J) and --re-create (case F) are two cases")
    layer_params = _layer_params(getattr(a, "layer_param", None))
    encoder_from = getattr(a, "encoder_from", None)
    truncate = getattr(a, "truncate", None)
    ways = [w for w, on in (("--space-from", getattr(a, "space_from", None)), ("--layer-param", layer_params),
                            ("--encoder-from", encoder_from), ("--truncate", truncate is not None)) if on]
    if len(ways) > 1:
        raise CodexError(f"--sister-of: {' and '.join(ways)} are four ways, one at a time: --space-from "
                         f"(another held space), --layer-param (her sister's space, a layer param "
                         f"changed), --encoder-from (her sister's layers, a held collection's encoder side), "
                         f"--truncate (her sister's space at fewer dimensions, her vectors derived)")
    if not ways:
        raise CodexError("--sister-of needs --space-from COLLECTION (a held space), --layer-param KEY=VALUE "
                         "(her sister's space, a layer param changed), --encoder-from COLLECTION (her "
                         "sister's layers, the encoder side of a held collection) or --truncate N (her "
                         "sister's space at N dimensions, her vectors derived from her sister's); one into "
                         "a new space calibrated here is phase 4")
    if getattr(a, "recipe", None):
        raise CodexError("--sister-of takes no --recipe: a sister is derived from her sister's Codex, and her "
                         "space is the --space-from collection's")
    try:
        her_sister_name, her_sister = col.resolve(root, a.sister_of)
    except CodexError as e:
        raise CodexError(f"--sister-of {a.sister_of}: no collection of that name is held here ({e})") from None
    if her_sister.plugin != a.plugin:
        raise CodexError(f"--sister-of {her_sister_name}: its plugin is {her_sister.plugin}, not {a.plugin}")
    if layer_params:
        # A SISTER IN A SPACE DERIVED BY LAYER PARAMS (2026-11-14, the
        # architecture session's chunker measurement: Normattiva with
        # `header = false`): her sister's layers with the params changed —
        # a new space, the same encoder, run and reference (02 §2.7: a
        # sister who changes only her layers inherits her sister's member)
        new_layers = _layers_with(her_sister, layer_params)
        source_name = her_sister_name
        source = col.derive(root, her_sister.collection_id, layers=new_layers, now=_utc_now(),
                            name=a.name, plan_only=True)
        enc_codex = None
    elif truncate is not None:
        # A TRUNCATED SISTER (02 §2.7, "a sister may DERIVE her vectors instead
        # of embedding them"; Normattiva at 1,024, Legal 2026-12-03): her
        # sister's space at `truncate` dimensions, `derivation` naming it; her
        # reference her sister's, derived; her vectors her sister's, cut
        # (app/hold/truncate.py). Her own text index, COPIED: she must stand
        # alone once her sister is shelved (the operator, 2026-12-03: "Shelf the
        # full length collection"), and a reader of her sister's index would
        # stall the day its only writer stops
        new_layers = None
        source_name, enc_codex = her_sister_name, None
        source = col.derive(root, her_sister.collection_id, truncate=truncate, now=_utc_now(),
                            name=a.name, plan_only=True)
    elif encoder_from:
        # A SISTER WHO CHANGES ONLY HER ENCODER SIDE (operator, 2026-11-27,
        # gutenberg-nemo: "Remember the indexing sharing between sisters", "Do
        # it by the books"): her sister's layers, cleaning and records; the
        # held collection's space whole for the rest — its encoder, engine,
        # window, cut, instructions, query side and its measured reference
        # and tolerance, CARRIED (RULE 1: the calibration set is the
        # platform's, no layer touches it). Her chunks are her sister's, so
        # her manifest and text index are linked, not cut again
        # (docs/notes/sister-shared-index.md: she joins her sister's group)
        new_layers = None
        source_name, enc_codex = _encoder_from_source(a.root, encoder_from)
        source = col.derive(root, her_sister.collection_id, encoder_from=enc_codex, now=_utc_now(),
                            name=a.name, plan_only=True)
        from app.hold import calibration as cal
        if source.space_id == enc_codex.space_id:
            raise CodexError(f"--encoder-from {source_name}: her sister's layers and cleaning are "
                             f"{source_name}'s too, so she would be in its space: that is `--space-from "
                             f"{source_name}`, which records where her space came from")
        if cal.form(source) != cal.form(enc_codex):
            raise CodexError(f"--encoder-from {source_name}: her calibration form is {cal.form(source)!r} and "
                             f"{source_name}'s {cal.form(enc_codex)!r}: its reference is not one she can carry")
    else:
        new_layers = None
        source_name, source = _space_from_source(a, {})
        enc_codex = None
    flag = "--encoder-from" if encoder_from else "--truncate" if truncate is not None else "--space-from"
    if source.space_id == her_sister.space_id:
        raise CodexError(f"{flag} {source_name}: {her_sister_name} is in that space already; a sister in "
                         f"{her_sister_name}'s space carries its vectors (`dev carry`)")
    # what cuts the chunks, compared as the carry compares it (hold/carry.py
    # A1h/A1i): the chunker whole, the rule, the input form — a layer written
    # before version 5 names no `input`, and its form is text — and what the
    # rule reads beyond the record (`layers.rule_input`, 2026-12-18: an
    # `archive:` rule over her own credits, which a new space does not carry;
    # wikipedia-nemo cut the archive-read articles by CDC under her sister's
    # rule and read an index cut VERBATIM)
    from app import layers as layers_mod

    def cut(c) -> list:
        return [(l.chunker.to_dict(), l.rule, l.form, layers_mod.rule_input(c, l.rule))
                for l in c.layers]
    if source.cleaning_version != her_sister.cleaning_version:
        raise CodexError(f"--sister-of {her_sister_name}: its cleaning is {her_sister.cleaning_version}, "
                         f"{source_name}'s space's {source.cleaning_version}: a sister keeps her sister's "
                         f"records, and another cleaning is other records")
    # A SISTER WHO CUTS OTHERWISE (2026-11-08: normattiva-nemo in the legal
    # space's `legal_article` layer, Normattiva's `akn_article`): her records
    # are still her sister's — the parts carry — but her chunks are not, so
    # the manifest and the text index, functions of the chunks, are NOT
    # copied: the worker builds them from her records (record_source: a
    # fresh record is read, never parsed; nothing fetched), cut by her layer
    recut = cut(her_sister) != cut(source)
    _space_from_encoder(a, source_name, flag)
    api = check_api(a.api)
    model = model_keys(a.encoder, embed_model=a.embed_model)[0]
    from app.rage import reference as rage_reference
    a.cpu_model = a.cpu_model or rage_reference.twin(model)      # RULE 2, as `new`
    inputs = {"plugin": a.plugin, "name": a.name, "sister_of": her_sister.collection_id,
              ("encoder_from" if encoder_from else "space_from"): source_name, "space_id": source.space_id,
              "encoder": a.encoder, "api": api, "embed_model": model, "cpu_model": a.cpu_model, "recut": recut,
              **({"layer_params": layer_params} if layer_params else {}),
              **({"truncate": int(truncate)} if truncate is not None else {})}
    run = wf.Run(wf.case("J"), a.name, inputs, say=say, dry=bool(getattr(a, "dry_run", False)))
    sp = source.space
    stated = run_check.stated_run(collections_mod.EmbedRecipe(
        url=a.encoder, api=api, model=a.cpu_model, dtype="f32", ctx=sp.ctx,
        document_instruction=sp.document_instruction, cut=sp.cut or "characters"),
        probe_item=run_check.PROBE)
    if stated.driver != "cpu":
        raise CodexError(f"--cpu-model {a.cpu_model} states a run on {stated.driver!r}, not the CPU")
    if stated.weights != sp.encoder.weights:
        raise CodexError(f"--cpu-model {a.cpu_model} runs weights {stated.weights[:23]}…, the space's are "
                         f"{sp.encoder.weights[:23]}…: a twin is the same weights")
    run.at("resolve", f"a sister of {her_sister_name} ({her_sister.collection_id[:23]}…) in "
                      + (f"her sister's space with {_said(layer_params)} ({source.space_id[:23]}…)"
                         if layer_params else
                         f"her sister's space at {truncate} of its {her_sister.space.dim} dimensions "
                         f"({source.space_id[:23]}…; her reference and vectors her sister's, derived, "
                         f"nothing embedded)"
                         if truncate is not None else
                         f"a new space, her sister's layers with the encoder side of {source_name} "
                         f"({source.space_id[:23]}…; its reference carried, nothing embedded)"
                         if encoder_from else f"the space of {source_name} ({source.space_id[:23]}…)")
                      + f"; {model} with its CPU twin {a.cpu_model}"
                      + ("; she cuts otherwise than her sister: her parts carry, her manifest and text "
                         "index are cut again from them by the worker" if recut else ""))

    try:
        existing = col.resolve(root, a.name)
    except CodexError:
        existing = None
    if existing is not None:
        held = existing[1]
        if getattr(held, "derived_from", None) != her_sister.collection_id or held.space_id != source.space_id:
            raise CodexError(f"{existing[0]} exists and is not {her_sister_name}'s sister in {source_name}'s "
                             f"space: forget it and run `new` again (RULE 1 for one nothing was "
                             f"published from)")
        run.at("check", f"{existing[0]} exists: {her_sister_name}'s sister in that space, kept")
    else:
        run.at("check", f"{a.name} is new")
    if run.dry:
        src = recreate.counts(root, her_sister_name, write_free=True)
        # what the carry will copy, counted as it will copy it: no vector, and
        # the index read where it lies where her index identity is her
        # sister's (compared, as the carry compares them: a copy otherwise),
        # or not copied at all (re-cut)
        by_path = not recut and truncate is None and _planned_identities_equal(
            root, her_sister_name, a.name, her_sister, source)
        need, free = recreate.room(root, her_sister_name, a.name, make=False, index_by_path=by_path,
                                   parts=recreate.RECUT_SISTER_PARTS if recut else recreate.SISTER_PARTS)
        print(f"dry run: case J, a sister of {her_sister_name}: {a.name}; it stops before make, writes "
              f"nothing and takes no lock")
        if layer_params:
            print(f"  space_id    {source.space_id} (new: {her_sister_name}'s space with "
                  f"{_said(layer_params)})")
            print(f"  layers      {her_sister_name}: {cut(her_sister)}")
            print(f"              {a.name}: {cut(source)}")
        elif truncate is not None:
            print(f"  space_id    {source.space_id} (new: {her_sister_name}'s space at {truncate} of its "
                  f"{her_sister.space.dim} dimensions)")
            print(f"  derivation  truncate, keep {truncate}, from {her_sister.space_id} (02 §2.7)")
            print(f"  reference   {her_sister_name}'s, derived (03 §3.3); her CPU reference the node's, read "
                  f"cut; nothing embedded")
            print(f"  vectors     {src['vectors'] if src['vectors'] is not None else '?'} of {her_sister_name}'s, "
                  f"each cut to its first {truncate} dimensions and re-normalised (app/hold/truncate.py)")
        elif encoder_from:
            print(f"  space_id    {source.space_id} (new: {her_sister_name}'s layers, {source_name}'s "
                  f"encoder side)")
            esp = enc_codex.space
            print(f"  encoder     {source_name}'s: {esp.encoder.label or esp.encoder.weights}; dim {esp.dim} "
                  f"{esp.dtype}, ctx {esp.ctx}, cut {esp.cut or 'characters'}, pooling {esp.pooling}; "
                  f"document instruction {esp.document_instruction!r}, query {esp.query.instruction!r}")
            print(f"  reference   {source_name}'s, carried (its tolerance {esp.tolerance}); nothing embedded")
            print(f"  layers      {her_sister_name}'s: {cut(source)}")
        else:
            print(f"  space_id    {source.space_id} ({source_name}'s)")
        if recut:
            print(f"  to carry    the parts of {her_sister_name}'s latest snapshot (her records); her manifest and "
                  f"text index are cut again from them by the worker with her own layer ({cut(source)}), "
                  f"no parse, no fetch; no vector ({her_sister_name} keeps its "
                  f"{src['vectors'] if src['vectors'] is not None else '?'})")
        else:
            print(f"  to carry    {src['documents'] if src['documents'] is not None else '?'} documents' "
                  f"manifest and the text index's catalogue, no vector ({her_sister_name} keeps its "
                  f"{src['vectors'] if src['vectors'] is not None else '?'}); her text index "
                  + (f"read from {her_sister_name}'s own index by path ({her_sister_name} stays its only "
                     f"writer; nothing moved, copied or linked; the node may run)" if by_path else
                     f"COPIED, her own: nothing of {her_sister_name}'s is read once she is made, so "
                     f"{her_sister_name} may be shelved" if truncate is not None else
                     f"COPIED: her index identity is not {her_sister_name}'s (or could not be read)"))
        print(f"  room        {recreate.human(need)} needed, {recreate.human(free)} free: "
              + ("enough" if free >= need else "SHORT, the carry refuses"))
        print(f"  locks       the carry takes {her_sister_name}'s and {a.name}'s write locks: "
              f"`louise node pause {her_sister_name}` first")
        mine = carry_mod._paths(root, a.name)["manifest"]
        if run.done("carry") is None and mine.is_file():
            # a rerun's: what the carry will find where her manifest goes
            # (München, 2026-12-16: an empty one the web had made, held open)
            print(f"  her manifest {mine} exists ({carry_mod._documents(mine) or 0} document(s)), made "
                  f"before her carry: the carry replaces it, and refuses at once while any process holds "
                  f"it open — the worker, or a web older than 2026-12-16; stop them first (RULE 1)")
        print("  steps")
        by_key = {st.key: st for st in wf.STEPS}
        for i, key in enumerate(run.steps, 1):
            state = ("ran in this dry run" if key in ("resolve", "check") else
                     "kept from an earlier run" if run.done(key) is not None else "would run")
            print(f"    {i}/{len(run.steps)} {key:<13} {state}: {by_key[key].does}")
        return 0

    by = f"louise hold collection new {a.plugin} --sister-of {her_sister_name} (case J: paused until the carry)"
    if existing is None:
        node_state.set_paused(a.name, True, by=by)
        placed = vector_place.place_new(root, a.name)
        try:
            if layer_params:
                sister = col.derive(root, her_sister.collection_id, layers=new_layers, now=_utc_now(),
                                    name=a.name)
            elif truncate is not None:
                # her member is written and signed here (09 §9.12): the
                # creator's key, by PATH (invariant 8), never printed
                from app.bundles import keys as node_keys
                sister = col.derive(root, her_sister.collection_id, truncate=truncate,
                                    key=node_keys.load_signing_key(), now=_utc_now(), name=a.name)
            elif encoder_from:
                sister = col.derive(root, her_sister.collection_id, encoder_from=enc_codex, now=_utc_now(),
                                    name=a.name)
            else:
                sister = col.derive(root, her_sister.collection_id, space_from=source, now=_utc_now(),
                                    name=a.name)
        except BaseException:
            vector_place.unplace_new(root, a.name)
            raise
        name = col.name_of(root, sister.collection_id)
        if sister.space_id != source.space_id:
            raise CodexError(f"{name}: made in space {sister.space_id[:23]}…, not {source_name}'s: forget it")
        # the archives her layers read and her sister's encoder embedded: not
        # imported into her (02 §2.7, amended 2026-12-18)
        genesis = col.imported_archive(sister, her_sister, space_from=None if (
            layer_params or truncate is not None or encoder_from) else source)
        held = _write_held_file(root, sister, selection=_sister_selection(root, her_sister_name),
                                genesis_archive=genesis,
                                **(_encoder_of(root, her_sister_name, {
                                    "encoder": a.encoder, "api": api, "embed_model": model})
                                                 if layer_params or truncate is not None else
                                                 _inherited_encoder(root, sister, her_sister,
                                                                    enc_codex if encoder_from else source)))
        run.at("make", f"{name}  {sister.collection_id}  (held: {held}); paused until the carry"
                       + (f"; its vector table built in the build area, {placed}" if placed else ""))
    else:
        name, sister = existing
        run.at("make", f"{name} exists: kept")
    run.record("make", {"collection_id": sister.collection_id})

    done = run.done("carry")
    if done is not None:
        # a copied manifest is held to its count (a re-cut sister's too: her
        # documents are her sister's, only their index marks were emptied)
        if recreate.counts(root, name)["documents"] != (done.get("counts") or {}).get("documents"):
            raise recreate.CopyMismatch(f"carry: {name} holds {recreate.counts(root, name)}, the carry "
                                        f"recorded {done.get('counts')}: something wrote to it since")
        run.at("carry", f"kept from the earlier run: {done['counts']['documents']} documents"
                        + ("; her parts built from her sister's lines, the worker indexes them"
                           if done.get("recut") else ""))
    else:
        # PAUSED FOR THE WHOLE CARRY, a rerun's too (München, 2026-12-04,
        # neuris-nemo-1024): her make pauses her, but a rerun finds her as an
        # earlier run or the operator left her; `_sister_finish` resumes her
        _hold_off_worker(root, name, by)
        locks = []
        try:
            for n in sorted({her_sister_name, name}):
                try:
                    locks.append(_take_lock(root, n,
                                            f"louise hold collection new --sister-of {her_sister_name} (carry)"))
                except lock_mod.Held as e:
                    raise _defer(f"{e}. " + ("" if e.waited is not None else
                                             f"The carry needs both collections still: `louise node pause "
                                             f"{her_sister_name}` ({name} is paused since it was made); ")
                                 + "Then run this again: it resumes at the carry") from None
            # her manifest held open elsewhere refuses NOW, not after her
            # parts are seeded (München, 2026-12-16: 34 minutes, then refused)
            carry_mod.refuse_held_open(root, name)
            run.at("carry", f"from {her_sister_name}: its parts, then its manifest and text index, none of "
                            f"its vectors")
            _whole_quota()
            # her origin and licence ack first: her parts' seeding and a records
            # build read her through THE gate (invariant 9; `seed_shards`, the
            # build's scan). Carried after the seeding, a yellow sister was
            # refused there with her sister's ack of the very terms held
            # (München, 2026-12-04: eurlex5-nemo-1024, legi_f-nemo-1024)
            origin = recreate.share_origin(root, her_sister_name, name)
            ack = recreate.carry_ack(root, her_sister_name, name, sister)
            if recut:
                # her records are her sister's, her chunks are not (A1i
                # relayered): her manifest is carried with its index marks
                # emptied and no text index, then her parts are BUILT from her
                # sister's record lines (none parsed, the same bytes; each cut
                # again by her layers for her parts' chunks, 02 §2.7 amended
                # 2026-11-08)
                # and her own snapshot made. The worker indexes every document.
                from app.hold import records as rec_mod, snapshot as sn_mod
                need, free = recreate.room(root, her_sister_name, name, parts=recreate.RECUT_SISTER_PARTS)
                if free < need:
                    raise CodexError(recreate.no_room(her_sister_name, name, need, free))
                met = change_mod.known(root, her_sister_name)
                out = carry_mod.carry(root, her_sister_name, name, copy=True, apply=True, sister=True,
                                      relayered=True, log=say)
                change_mod.held_to(root, [name, her_sister_name], verb=f"carry {her_sister_name} → {name}",
                                   known=met)
                counts = recreate.counts(root, name)
                if counts["documents"] != recreate.counts(root, her_sister_name)["documents"]:
                    raise recreate.CopyMismatch(f"carry: {name} holds {counts['documents']} documents and "
                                                f"{her_sister_name} "
                                                f"{recreate.counts(root, her_sister_name)['documents']}")
                # Invariant 2: a stop finishes the part in hand and exits 130;
                # the next run resumes the build (2026-11-08: exit 143)
                with _graceful_stop() as stop:
                    built = rec_mod.build(root, name, corpus_dir=Path(root) / name / "origin",
                                          records_from=her_sister_name, log=say, stop=stop)
                if getattr(built, "interrupted", False):
                    raise Stopped("the records build stopped after its part in hand; run the same "
                                  "command again to resume it")
                rec_mod.write_validation(root, name)
                snap = sn_mod.create(root, name, log=say)
                from app.hold import seed as seed_mod

                def by_slice(sn) -> dict[str, int]:
                    out: dict[str, int] = {}
                    for sh in sn.shards:
                        out[sh.slice] = out.get(sh.slice, 0) + int(sh.records)
                    return out
                mine, theirs = by_slice(snap), by_slice(seed_mod.latest_snapshot(root, her_sister_name))
                if mine != theirs:
                    raise recreate.CopyMismatch(f"carry: {name}'s parts hold {mine} records by slice, "
                                                f"{her_sister_name}'s {theirs}: her records are not her "
                                                f"sister's; forget her and run this again")
                parts = {"seeded": "built from her sister's record lines, none parsed",
                         "parts": len(snap.shards), "snapshot_id": snap.snapshot_id, "snapshot": snap.hash,
                         "records": sum(mine.values())}
                run.record("carry", {"from": {"name": her_sister_name, "collection_id": her_sister.collection_id},
                                     "parts": parts, "origin": origin, "recut": True, "counts": counts,
                                     "carried": out.get("done"), "reset": out.get("reset"), "ack": ack})
                run.at("carry", f"{counts['documents']} documents' manifest carried, no text index, no "
                                f"vector; her parts {parts['seeded']} ({parts['parts']} parts, "
                                f"{parts['records']} records), origin {origin}, licence ack {ack}; the "
                                f"worker indexes every document with her own layer")
            else:
                # her text index is her sister's, SHARED when their identities
                # are equal (the static share: she reads `<sister>/index` by
                # path, her sister its only writer; never copied or
                # hard-linked: operator, 2026-11-27); otherwise a copy of her
                # own. The room counts everything she copies first — her
                # SHARD's parts (her own copy, choice B), her index's
                # catalogue, her manifest — each on the filesystem it lands on
                ia, ib = _index_identities(root, her_sister_name, name)
                by_path = truncate is None and ia is not None and ia == ib
                if by_path:
                    _form_text_index(root, her_sister_name, name, probe=True)   # before anything
                need, free = recreate.room(root, her_sister_name, name, index_by_path=by_path,
                                           parts=recreate.SISTER_PARTS)
                if free < need:
                    raise CodexError(recreate.no_room(her_sister_name, name, need, free))
                parts = recreate.seed_parts(root, her_sister_name, name, now=_utc_now(), log=say)
                met = change_mod.known(root, her_sister_name)
                out = carry_mod.carry(root, her_sister_name, name, copy=True, apply=True, sister=True,
                                      index_groups=not by_path, log=say)
                counts = recreate.counts(root, name)
                if counts["documents"] != recreate.counts(root, her_sister_name)["documents"]:
                    raise recreate.CopyMismatch(f"carry: {name} holds {counts['documents']} documents and "
                                                f"{her_sister_name} "
                                                f"{recreate.counts(root, her_sister_name)['documents']}")
                # placed first, so the proof reads her index as she will
                joined = _form_text_index(root, her_sister_name, name) if by_path else None
                if by_path and not joined:
                    raise recreate.CopyMismatch(f"carry: {name} could not be placed in "
                                                f"{her_sister_name}'s text index group; nothing of it was copied")
                if joined:
                    say(f"[carry] {name} shares {her_sister_name}'s text index ({joined})")
                # the index AS EACH ONE READS IT (app/text_index.py)
                from app import text_index
                a_idx = text_index.index_digest(root, her_sister_name)
                b_idx = text_index.index_digest(root, name)
                if a_idx != b_idx:
                    raise recreate.CopyMismatch(f"carry: {name}'s text index is not {her_sister_name}'s "
                                                f"({b_idx['sha256']} against {a_idx['sha256']})")
                # THE END OF A REMAKE (app/hold/change.py): placed, she reads what
                # her marks say; her sister still does
                change_mod.held_to(root, [name, her_sister_name], verb=f"carry {her_sister_name} → {name}",
                                   known=met)
                run.record("carry", {"from": {"name": her_sister_name, "collection_id": her_sister.collection_id},
                                     "parts": parts, "origin": origin, "carried": out.get("done"),
                                     "reset": out.get("reset"), "counts": counts, "index": b_idx, "ack": ack})
                run.at("carry", f"{counts['documents']} documents' manifest and the text index "
                                f"({b_idx['files']} files, {str(b_idx['sha256'])[:23]}…) carried, no vector; "
                                f"parts {parts['seeded']}, origin {origin}, licence ack {ack}")
        finally:
            for lk in locks:
                lk.release()
    if truncate is not None:
        _truncated_vectors(run, root, her_sister_name, name, say)
    return _sister_finish(a, run, root, name, source_name, by, say)


def _truncated_vectors(run, root: Path, her_sister_name: str, name: str, say) -> None:
    """A truncated sister's vectors, derived from her sister's after the carry
    (app/hold/truncate.py), under both write locks; kept in her run as
    `vectors` once done, resumed from the pass's cursor otherwise (a stop
    raises `Stopped`, exit 130)."""
    from app.hold import lock as lock_mod, truncate as truncate_mod
    done = run.done("vectors")
    if done is not None:
        run.at("carry", f"vectors kept from the earlier run: {done.get('rows')} derived at "
                        f"{done.get('keep')} dimensions")
        return None
    locks = []
    try:
        for n in sorted({her_sister_name, name}):
            try:
                locks.append(_take_lock(root, n, f"louise hold collection new --sister-of {her_sister_name} "
                                                 f"(her vectors, derived)"))
            except lock_mod.Held as e:
                raise _defer(f"{e}. The derivation needs both collections still: `louise node pause "
                             f"{her_sister_name}`; then run this again: it resumes at her vectors") from None
        with _graceful_stop() as stop:
            got = truncate_mod.derive_vectors(root, her_sister_name, name, stop=stop, log=say)
        if got["stopped"]:
            raise Stopped("the derivation of her vectors stopped at a window boundary; run the same "
                          "command again to resume it")
        run.record("vectors", got)
        run.at("carry", f"{got['rows']} vectors of {her_sister_name}'s derived at {got['keep']} dimensions, "
                        f"{got['marked']} documents marked embedded (her table holds {got['vectors']})")
    finally:
        for lk in locks:
            lk.release()


def _sister_finish(a, run, root: Path, name: str, source_name: str, by: str, say) -> int:
    """Case J after the carry: the space's calibration record beside her,
    then her CPU reference and gate as case A's, STILL PAUSED (the worker
    would take her writer and the gate would lose it: München, legi,
    2026-11-08), then unpaused — the worker builds what was not carried;
    embedding stays off."""
    import shutil

    from app import node_state
    _hold_off_worker(root, name, by)          # a rerun's: she may have been resumed since
    state = root / name / "state"
    measured = root / source_name / "state" / "calibration.json"
    if measured.is_file() and not (state / "calibration.json").is_file():
        state.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(measured, state / "calibration.json")
    try:
        rc, stopped = _new_reference_and_gate(a, run, name, say)
    finally:
        # paused by her own make: resumed whatever the gate said
        node_state.set_paused(name, False, by=by)
    if stopped:
        return rc
    blockers = node_state.embedding_blockers(name, None) if rc == 0 else []
    if blockers:
        say(f"{name}: turned on, it still embeds nothing until "
            f"{'this is' if len(blockers) == 1 else 'these are'} lifted:")
        for line in blockers:
            say(f"  {line}")
    return rc


# ---- case E, a second collection in a held space (docs/notes/new-collection.md) ----

def _space_from_source(a, recipe: dict):
    """`(name, codex)` of the held collection whose space case E copies,
    refused where the copy could not be the source's space: a pair space
    (its set travels in its member, case C's), a space with a question
    encoder (case B's, not run yet)."""
    from app.hold import calibration as cal
    try:
        name, codex = col.resolve(a.root, a.space_from)
    except CodexError as e:
        raise CodexError(f"--space-from {a.space_from}: no collection of that name is held here ({e}); "
                         f"case E copies the space of a collection this node holds") from None
    if codex.space.query.encoder is not None:
        raise CodexError(f"--space-from {name}: its space names a question encoder "
                         f"(space.query.encoder), whose side case E does not copy yet (case B, phase 3)")
    if cal.form(codex) == "pair":
        raise CodexError(f"--space-from {name}: a pair space; its set travels in its member (case C)")
    return name, codex


def _sister_selection(root, her_sister_name: str) -> str:
    """A case-J sister's file lines for what she holds (RULE 2; gutenberg-nemo,
    2026-11-27): her sister's selection, as her sister's file spells it
    (`slices`, or the older `profile`), since she holds her sister's records
    part for part. Never the `slices = []` a new file is written with, which
    holds nothing until a hand sets it (gutenberg.next's file, 2026-11-19,
    hold/carry.py `carry_file`) and would give a same-layers sister another
    index identity (app/text_index.py: the slices held are part of it).

    No `acquire_enabled` line: who acquires the origin folder she shares
    with her sister is the loader's (`collections._one_acquirer`): her sister
    while it is held here, she once it is not, with no edit to her file
    (independent read of b28b0feb, 1; München's check, 2026-11-27: legi_F,
    whose sister is gone, must acquire)."""
    from app.hold import deposit
    path = deposit.held_file(Path(root), her_sister_name)
    raw = {}
    if path.is_file():
        with open(path, "rb") as f:
            raw = tomllib.load(f)
    if raw.get("slices") == "all" or isinstance(raw.get("slices"), list):
        line = f"slices = {json.dumps(raw['slices'])}\n"
    elif isinstance(raw.get("profile"), str) and raw["profile"]:
        line = f"profile = {json.dumps(raw['profile'])}\n"
    else:
        line = "slices = []\n"
    return line


def _encoder_from_source(root, name: str):
    """`(name, codex)` of the held collection whose ENCODER SIDE a case-J
    sister takes (`--encoder-from`), refused where its reference could not be
    carried whole: a space with a question encoder (its side is case B's,
    not built), a pair space (its set travels in its member, case C's)."""
    from app.hold import calibration as cal
    try:
        held_name, codex = col.resolve(root, name)
    except CodexError as e:
        raise CodexError(f"--encoder-from {name}: no collection of that name is held here ({e}); a sister "
                         f"takes the encoder side of a collection this node holds") from None
    if getattr(codex, "space", None) is None:
        raise CodexError(f"--encoder-from {held_name}: an annotations collection has no space, so no encoder "
                         f"side to take")
    if codex.space.query.encoder is not None:
        raise CodexError(f"--encoder-from {held_name}: its space names a question encoder "
                         f"(space.query.encoder), whose side is not carried yet (case B, phase 3)")
    if cal.form(codex) == "pair":
        raise CodexError(f"--encoder-from {held_name}: a pair space; its set travels in its member (case C)")
    return held_name, codex


def _space_from_recipe(plugin: str, recipe: dict, source) -> dict:
    """The recipe case E makes: the source's space and layers in place of
    the recipe's (02 §2.7). Refused when the plugin cuts otherwise than the
    source's layers — the layers the recipe alone makes (its own, else the
    plugin's) must equal them, or its records would not be the space's — and
    when the recipe states a space that is not the source's (`space_id`)."""
    import copy
    placeholder = "sha256:" + "00" * 32         # space_id is not a function of the image
    src = source.space.to_dict()
    src.pop("envelope", None)
    for k in ("vectors", "query_vectors"):
        (src.get("calibration") or {}).pop(k, None)
    own = copy.deepcopy(recipe)
    stated = own.get("space")
    own["space"] = copy.deepcopy(src)
    mine = col.dry_codex(plugin, own, platform_image=placeholder)
    want = [l.to_dict() for l in source.layers]
    if [l.to_dict() for l in mine.layers] != want:
        raise CodexError(f"--space-from {source.collection_id[:23]}…: the plugin {plugin} cuts its records "
                         f"as {[l.to_dict() for l in mine.layers]}, and the space's layers are {want}: its "
                         f"records would not be that space's. Case E copies a space to a plugin that "
                         f"cuts the same way")
    if stated is not None:
        given = copy.deepcopy(recipe)
        given["space"] = copy.deepcopy(stated)
        given["space"].setdefault("tolerance", str(source.space.tolerance))
        # THE ENGINE is the source's (inside collection_id, outside space_id,
        # 09 §9.3): a recipe stating the space without it — the legal recipes
        # do, the engine being read on the node — is completed from the
        # source, never refused for it (München, neuris, 2026-11-12)
        enc = given["space"].get("encoder")
        if isinstance(enc, dict) and "engine" not in enc and "engine" in (src.get("encoder") or {}):
            given["space"]["encoder"] = {**enc, "engine": copy.deepcopy(src["encoder"]["engine"])}
        dry = col.dry_codex(plugin, given, platform_image=placeholder)
        if dry.space_id != source.space_id:
            differs = _differs_from(source, dry)
            raise CodexError(f"--space-from: the recipe states a space that is not the held one "
                             f"({'; '.join(differs) or dry.space_id}). Leave the space out, or state "
                             f"the held collection's")
    out = copy.deepcopy(recipe)
    out["space"] = src
    out["layers"] = want
    return out


def _space_from_make(a, run, recipe: dict, source, existing, *, api: str, say) -> int:
    """Case E's make, then the CPU reference and the gate (as case A's). The
    space and layers copied from the source, its reference vectors reused
    (`calibration_from`: refused, naming the difference, if the document side
    is not the source's — never re-embedded in silence), the source's
    calibration record copied beside the new collection's state."""
    import shutil

    from app import node_state, vector_place
    source_name, src = source
    if existing is not None:
        name, codex = existing
        run.at("make", f"{name} exists, in the space of {source_name}: kept")
    else:
        placed = vector_place.place_new(a.root, a.name)
        try:
            codex, held = create_from(a.root, a.plugin, recipe, platform_image=a.platform_image,
                                      encoder=a.encoder, name=a.name, api=api, embed_model=a.embed_model,
                                      space_from=source_name, calibration_from=source_name)
        except BaseException:
            vector_place.unplace_new(a.root, a.name)
            raise
        name = col.name_of(a.root, codex.collection_id)
        if codex.space_id != src.space_id:
            raise CodexError(f"{name}: made in space {codex.space_id[:23]}…, not {source_name}'s "
                             f"{src.space_id[:23]}…: forget it; the copy did not hold")
        run.at("make", f"{name}  {codex.collection_id}  (held: {held}); space {codex.space_id[:23]}… of "
                       f"{source_name}, its reference reused"
                       + (f"; its vector table built in the build area, {placed}" if placed else ""))
    state = a.root / name / "state"
    state.mkdir(parents=True, exist_ok=True)
    measured = a.root / source_name / "state" / "calibration.json"
    if measured.is_file() and not (state / "calibration.json").is_file():
        shutil.copyfile(measured, state / "calibration.json")
    run.record("make", {"collection_id": codex.collection_id, "space_from": source_name})
    rc, stopped = _new_reference_and_gate(a, run, name, say)
    if stopped:
        return rc
    if vector_place.tier(vector_place.table_dir(a.root, name)) == vector_place.BUILD:
        say(f"{name}: its vector table is built in the build area "
            f"({vector_place.physical(vector_place.table_dir(a.root, name))}); when it takes over from the "
            f"collection people search: louise hold vectors move {name} --to hot")
    blockers = node_state.embedding_blockers(name, None) if rc == 0 else []
    if blockers:
        say(f"{name}: turned on, it still embeds nothing until "
            f"{'this is' if len(blockers) == 1 else 'these are'} lifted:")
        for line in blockers:
            say(f"  {line}")
    return rc


def _space_from_encoder(a, source_name: str, flag_name: str = "--space-from") -> None:
    """Case E's encoder: the source's endpoint, wire format and model, from
    its file's `[encoder]` (RULE 2: what the node knows is not asked); a flag
    given must agree, since the reference reused is that endpoint's run."""
    from app.hold import deposit
    block = deposit._encoder_block(a.root, source_name) or {}
    for attr, key, flag in (("encoder", "url", "--encoder"), ("api", "api", "--api"),
                            ("embed_model", "embed_model", "--embed-model")):
        have, given = block.get(key), getattr(a, attr, None)
        if given and have and given != have:
            raise CodexError(f"{flag_name} {source_name}: {flag} {given}, and its file's [encoder] {key} "
                             f"is {have}: the space's reference is that endpoint's run; leave {flag} out")
        setattr(a, attr, given or have)
    if not a.encoder:
        raise CodexError(f"{flag_name} {source_name}: its file names no [encoder] url; give --encoder URL")


def _differs_from(held, dry) -> list[str]:
    """How a collection already made differs from the one a recipe makes,
    in what decides whether its vectors are the recipe's: its `space_id`
    (02 §2.4: weights, settings, layers, cleaning), its engine (inside
    `collection_id`, the build the Codex freezes), its calibration set.
    The fields a person reads are named; a `space_id` that differs in
    none of them is named as itself."""
    sp, want = held.space, dry.space

    def engine(s) -> str | None:
        return getattr(getattr(getattr(s, "encoder", None), "engine", None), "engine_id", None)
    out = [f"{k} {got!r}, the recipe's {exp!r}" for k, got, exp in (
        ("encoder weights", getattr(sp.encoder, "weights", None), getattr(want.encoder, "weights", None)),
        ("ctx", sp.ctx, want.ctx), ("cut", sp.cut or "characters", want.cut or "characters"),
        ("document instruction", sp.document_instruction, want.document_instruction),
        ("dim", getattr(sp, "dim", None), getattr(want, "dim", None)),
        ("dtype", getattr(sp, "dtype", None), getattr(want, "dtype", None)),
        ("pooling", getattr(sp, "pooling", None), getattr(want, "pooling", None)),
        ("normalise", getattr(sp, "normalise", None), getattr(want, "normalise", None)))
        if got != exp]
    if held.space_id != dry.space_id and not out:
        out.append(f"space {held.space_id[:23]}…, the recipe's {dry.space_id[:23]}… (its layers or "
                   f"cleaning)")
    if engine(sp) != engine(want):
        out.append(f"engine {str(engine(sp))[:23]}…, the recipe's {str(engine(want))[:23]}…")
    if sp.calibration.set != want.calibration.set:
        out.append(f"calibration set {sp.calibration.set[:23]}…, the recipe's {want.calibration.set[:23]}…")
    return out


def _new_dry_run(a, run, recipe: dict, pred, dry, changed: list[str], existing, interim: str, *,
                 api: str, model: str, ctx: int, cut: str, instruction) -> int:
    """`new --dry-run` (the pilot rule, 2026-11-07: München reads a dry run
    before every whole run). Resolve and check have run, each refusal raised
    as the whole run raises it; this prints what the run would do and stops
    before calibrate. It WRITES NOTHING — the run's record is not kept
    (`wf.Run(dry=True)`), no directory is made (`recreate.room(make=False)`),
    the manifest is read so that no file changes
    (`recreate.counts(write_free=True)`) — and takes no lock: the counts are
    reads. For a re-creation: what the recipe changes (the engine alone is
    what is expected), the space kept, the documents, vector rows and bytes
    the carry takes, counted from the predecessor and timed, the room, the
    sample and its seed, and the steps in order. Exit 0 where the run would
    go on; 2 where the carry would refuse it (its own sentence)."""
    import time as time_mod

    from app import collections as collections_mod, run_check
    from app.hold import recreate, workflow as wf

    def out(line: str = "") -> None:
        print(line)

    def num(n) -> str:
        return "?" if n is None else f"{n:,}"
    re_create = bool(getattr(a, "re_create", False))
    if dry is None:                         # case A: the Codex the recipe makes, to name its space
        dry_recipe = dict(recipe, space=dict(recipe["space"]))
        dry_recipe["space"].setdefault("tolerance", "0.99")
        dry = col.dry_codex(a.plugin, dry_recipe, platform_image=a.platform_image)
    out(f"dry run: case {run.case.key}, {run.case.title.lower()}"
        + (f" of {a.name}, made as {existing[0] if existing else interim}" if re_create else f": {a.name}")
        + f"; it stops before {run.steps[2] if len(run.steps) > 2 else 'the next step'}, writes nothing "
          f"and takes no lock")
    refusal = None
    if re_create:
        engine = "space.encoder.engine"
        other = [c for c in changed if not (c == engine or c.startswith(engine + "."))]
        out(f"  differs     {', '.join(changed) or 'nothing'}"
            + (" (the engine alone, as expected)" if changed and not other else
               f" — NOT the engine alone: {', '.join(other)}; read them before the run" if other else ""))
        added = pred is not None and pred.space_id != dry.space_id
        out(f"  space_id    {dry.space_id} " + (
            f"{a.name}'s text space {pred.space_id[:23]}… with a figures side added: its text vectors "
            f"are carried, then only the figures embedded (A1m)" if added else
            f"kept" + (f" ({a.name}'s)" if pred is not None else "")))
        target = existing[0] if existing else interim
        carried = run.done("carry")
        if carried is not None:
            c = (carried.get("counts") or {}).get("to") or {}
            out(f"  carry       kept from the earlier run: {num(c.get('documents'))} documents, "
                f"{num(c.get('vectors'))} vector rows")
        elif pred is None:
            refusal = _no_predecessor(a.name, target)
        elif recreate.rebuilt(pred, dry):
            # NEW RECORDS (the check admitted them: the predecessor holds no vector)
            src = recreate.counts(a.root, a.name, write_free=True)
            out(f"  to carry    nothing: the records are new ({', '.join(recreate.rebuilt(pred, dry))}) and "
                f"{a.name} holds no vector; {target} reads {a.name}'s origin and builds its records from it "
                f"({num(src['documents'])} documents of {a.name} not carried)")
            out(f"  locks       the carry takes {a.name}'s and {target}'s write locks: "
                f"`louise node pause {a.name}` first (exit 3 while the worker holds one)")
        else:
            t0 = time_mod.monotonic()
            src = recreate.counts(a.root, a.name, write_free=True)
            sizes = recreate.to_copy(a.root, a.name, target, parts=recreate.RECREATE_PARTS)
            fs = recreate.rooms(a.root, a.name, target, make=False, parts=recreate.RECREATE_PARTS)
            need, free = recreate.room(a.root, a.name, target, make=False, parts=recreate.RECREATE_PARTS)
            took = time_mod.monotonic() - t0
            out(f"  to carry    {num(src['documents'])} documents, {num(src['vectors'])} vector rows; "
                f"{recreate.human(sum(sizes.values()))} to copy ("
                + ", ".join(f"{rel} {recreate.human(n)}" for rel, n in sizes.items())
                + f"); counted from {a.name} at {_utc_now()} in {took:.2f} s")
            if len(fs) == 1:
                out(f"  room        {recreate.human(need)} needed, {recreate.human(free)} free where {target} "
                    f"is made: " + ("enough" if free >= need else "SHORT, the carry refuses"))
            for r in fs if len(fs) > 1 else ():
                out(f"  room        {recreate.human(r['need'])} needed, {recreate.human(r['free'])} free at "
                    f"{r['where']}: " + ("enough" if r["free"] >= r["need"] else "SHORT, the carry refuses"))
            if free < need:
                refusal = recreate.no_room(a.name, target, need, free)
            # the seed the carry draws with: the runs calibrate measures, which
            # are the run the card states now (a calibration kept on that run
            # is reused; on another run, calibrate measures again)
            card = run_check.stated_run(collections_mod.EmbedRecipe(
                url=a.encoder, api=api, model=model, dtype="f32", ctx=ctx, document_instruction=instruction,
                cut=cut), probe_item=run_check.PROBE)
            kept_runs = ((run.done("calibrate") or {}).get("reference") or {}).get("runs") or ()
            runs = list(kept_runs) if card.run_id in kept_runs else [card.run_id]
            if recreate.vectorless_write_free(a.root, a.name):
                # as the carry says it (#600): nothing is carried that a sample would vouch for
                out(f"  sample      none: {a.name} holds no vector (no row, no document marked embedded); "
                    f"none is carried, so none is reproduced, and {target} embeds from zero")
            else:
                out(f"  sample      {int(a.sample)} chunk(s), seed {recreate.sample_seed(run.digest, runs).hex()} "
                    f"(for the run the card states now, {', '.join(runs)}; another run draws another seed)")
            out(f"  locks       the carry takes {a.name}'s and {target}'s write locks: "
                f"`louise node pause {a.name}` first (exit 3 while the worker holds one)")
    else:
        out(f"  space_id    {dry.space_id}" + (f" ({existing[0]}, held)" if existing else " (new)"))
    # where the new table is built (storage-tiering.md §8): refused here as the
    # run refuses it when the build area is named and not mounted
    from app import vector_place
    made_as = (existing[0] if existing else interim) if re_create else a.name
    if existing is None and vector_place.applies(a.root):
        vector_place.mounted()
        out(f"  vectors     built in the build area, {vector_place.home(made_as)}; "
            + ("moved to the data pool at the swap" if re_create else
               f"`louise hold vectors move {made_as} --to hot` when it takes over"))
    elif existing is None and vector_place.hot_applies(a.root):
        vector_place.hot_mounted()
        out(f"  vectors     built in the Lance root, {vector_place.hot_home(made_as)} "
            f"(no build area: LOUISE_BUILD_DIR is unset)")
    elif existing is None:
        out(f"  vectors     built beside the collection, {vector_place.table_dir(a.root, made_as)} "
            f"(no build area: LOUISE_BUILD_DIR is unset, or this is not the node's root)")
    out("  steps")
    by_key = {s.key: s for s in wf.STEPS}
    for i, key in enumerate(run.steps, 1):
        state = ("ran in this dry run" if key in ("resolve", "check") else
                 "runs again (on every run)" if key in _NEW_RERUN else
                 "kept from an earlier run" if run.done(key) is not None else "would run")
        out(f"    {i}/{len(run.steps)} {key:<13} {state}: {by_key[key].does}")
    if refusal:
        raise CodexError(refusal)
    return 0


def _no_predecessor(pred_name: str, name: str) -> str:
    return (f"carry: {pred_name}, the predecessor, is no longer held and nothing was carried from it. "
            f"Forget {name} and make the collection as case A")


# ---- case F, a re-creation (docs/notes/new-collection.md; app/hold/recreate.py) ----

def _recreate_encoder(a) -> None:
    """Case F's encoder: the predecessor's endpoint, wire format and model,
    from its file's `[encoder]` (RULE 2: what the node knows is not asked) —
    the same model, whatever engine now runs it. A flag given must agree:
    the swap carries the predecessor's file, and its `[encoder]` must be the
    endpoint the calibration and the gate measured. Between the operator's
    forget and the swap the name has no file: the interim's, written from the
    same values at make, answers."""
    from app.hold import deposit, recreate
    block = (deposit._encoder_block(a.root, a.name)
             or deposit._encoder_block(a.root, recreate.interim_name(a.name)))
    if not block:
        raise CodexError(f"--re-create: nothing held under {a.name!r} names an [encoder] "
                         f"({deposit.held_file(a.root, a.name)}): there is no predecessor to re-create")
    for attr, key, flag in (("encoder", "url", "--encoder"), ("api", "api", "--api"),
                            ("embed_model", "embed_model", "--embed-model")):
        have, given = block.get(key), getattr(a, attr, None)
        if given and have and given != have:
            raise CodexError(
                f"--re-create {a.name}: {flag} {given}, and its file's [encoder] {key} is {have}. A "
                f"re-creation keeps the predecessor's endpoint (the swap carries its file, and the "
                f"gate measures that endpoint): leave {flag} out, or move the predecessor first "
                f"(`louise hold config apply {a.name} --set encoder.{key}={given}`)")
        setattr(a, attr, given or have)


def _recreate_predecessor(root, name: str, run):
    """`(predecessor, kept)`: the collection held under `name` that case F
    re-creates, and what an earlier run of the same request recorded of it
    (its `check`). After the operator's forget the name holds nothing, and
    after the swap the re-created collection: the predecessor is then the
    record alone (None)."""
    kept = run.done("check")
    made = (run.done("make") or {}).get("collection_id")
    try:
        held_name, held = col.resolve(root, name)
    except CodexError:
        held_name, held = None, None
    if held is not None and (held_name != name or (made and held.collection_id == made)):
        held = None                         # swapped: the name holds the re-created collection
    if held is None and kept is None:
        raise CodexError(f"--re-create: nothing is held under {name!r} here, so there is nothing to "
                         f"re-create (a new collection is case A: leave --re-create out)")
    was = (kept or {}).get("predecessor") or {}
    if held is not None and was and held.collection_id != was.get("collection_id"):
        raise CodexError(f"--re-create {name}: {name} holds {held.collection_id[:23]}…, and this run "
                         f"re-creates {str(was.get('collection_id'))[:23]}…; nothing is done to either "
                         f"({run.path} is the run's record)")
    if held is not None and held.space is None:
        raise CodexError(f"--re-create {name}: an annotations collection has no space and no vectors "
                         f"to carry (case H)")
    return held, kept


def _recreate_check(a, run, recipe: dict, pred, kept, interim: str, *, defaulted: bool = False):
    """Case F's step 2, before anything is measured: the platform image the
    records were built with (the recipe's, the flag's, else the
    predecessor's — another image is other records); the recipe held to the
    predecessor (app/hold/recreate.py `refusal`: the same space, the same
    records, something to re-create); the interim name free, or holding this
    run's own collection. Returns `(the collection already made or None, the
    Codex the recipe makes, the fields it changes)`."""
    import copy

    from app.hold import recreate
    was = (kept or {}).get("predecessor") or {}
    stated = (recipe.get("toolchain") or {}).get("platform_image")
    a.platform_image = preflight_create(recipe, stated or a.platform_image or (
        pred.toolchain.platform_image if pred is not None else was.get("platform_image")))
    dry_recipe = copy.deepcopy(recipe)
    # the tolerance is outside space_id (02 §2.4) and not measured yet: the
    # predecessor's, so it is not counted as a change before it is one
    dry_recipe["space"].setdefault("tolerance", pred.space.tolerance if pred is not None
                                   else was.get("tolerance") or "0.99")
    dry = col.dry_codex(a.plugin, dry_recipe, platform_image=a.platform_image)
    new_records: list[str] = []
    if pred is not None:
        new_records = recreate.rebuilt(pred, dry)
        # read so that not a file changes: the dry run passes here too
        why = recreate.refusal(a.name, pred, dry,
                               vectorless=bool(new_records) and recreate.vectorless_write_free(a.root, a.name))
        if why:
            raise CodexError(f"--re-create {a.name}: {why}. Nothing was measured" + (
                f". The recipe states no [space], so it took the platform's default ({default_space.NAME}): "
                f"state {a.name}'s own [space] in it" if defaulted and recreate.differences(pred, dry)["space"]
                else ""))
        changed = recreate.differences(pred, dry)["changed"]
    elif not recreate.same_text_space(was.get("space_id"), dry):
        raise CodexError(f"--re-create {a.name}: the recipe's space {dry.space_id[:23]}… is not the one "
                         f"this run re-creates, {str(was.get('space_id'))[:23]}…")
    else:
        changed = list(kept.get("changed") or ())
    made = (run.done("make") or {}).get("collection_id")
    now = col.where_now(a.root, interim, made) if made else None
    existing = None
    if now is not None:
        existing = (now, col.read(a.root, now))
    else:
        try:
            existing = col.resolve(a.root, interim)
        except CodexError:
            existing = None
        if existing is not None and existing[0] != interim:
            existing = None
    if existing is not None:
        differs = _differs_from(existing[1], dry)
        if differs:
            raise CodexError(f"{existing[0]} exists and is not the collection this recipe makes: "
                             f"{'; '.join(differs)}. Forget it and run `new --re-create` again")
    run.at("check", f"the space {dry.space_id[:23]}… "
                    + (f"({a.name}'s text space with a figures side added, A1m) "
                       if pred is not None and pred.space_id != dry.space_id else "")
                    + (f"is {a.name}'s and the records are NEW ({', '.join(new_records)}): {a.name} holds no "
                       f"vector, so they are built again from its origin" if new_records else
                       f"and the records are {a.name}'s")
                    + f"; it changes {', '.join(changed)}; made as {existing[0] if existing else interim}"
                    + (" (made already)" if existing else "")
                    + f"; platform image {a.platform_image[:23]}…")
    if kept is None:
        run.record("check", {"predecessor": {"name": a.name, "collection_id": pred.collection_id,
                                             "space_id": pred.space_id, "tolerance": pred.space.tolerance,
                                             "platform_image": pred.toolchain.platform_image},
                             "interim": interim, "changed": changed, "rebuilt": new_records})
    return existing, dry, changed


def _defer(message: str) -> CodexError:
    """07 §7.7's exit 3: nothing is wrong, nothing was done; retry later."""
    e = CodexError(message)
    e.exit_code = 3                         # type: ignore[attr-defined]
    return e


def _held_text(root, name: str) -> str | None:
    from app.hold import deposit
    p = deposit.held_file(root, name)
    return p.read_text(encoding="utf-8") if p.is_file() else None


def _recreate_carry(a, run, name: str, codex, pred, measured: dict, say) -> None:
    """Case F's step 6 (RULE 1): from the predecessor, what is provably
    identical — its parts (seeded, each checked against its root), a sample
    of its vectors reproduced by the new engine's run, then its manifest,
    text index, vector table and bundles, copied and proven byte for byte
    (app/hold/recreate.py, hold/carry.py, hold/seed.py). A step already done
    is checked by its counts, never redone. Both collections' write locks are
    taken for the step and given back after it (the gate takes the new one's
    again)."""
    from app import embeddings
    from app.hold import carry as carry_mod, lock as lock_mod, recreate, records as rec, seed
    root = Path(a.root)
    done = run.done("carry")
    if done is not None and done.get("rebuilt"):
        run.at("carry", f"kept from the earlier run: nothing carried, the records are new "
                        f"({', '.join(done['rebuilt'])}); origin {done.get('origin')}")
        return
    if done is not None:
        s = done.get("sample") or {}
        if not (run.done("swap") or {}).get("done"):
            now = recreate.counts(root, name)
            if now != (done.get("counts") or {}).get("to"):
                raise recreate.CopyMismatch(
                    f"carry: {name} holds {now}, and the carry recorded {done['counts']['to']}: something "
                    f"wrote to it since. Nothing is done; pause it and look before anything else")
        run.at("carry", f"kept from the earlier run: {done['counts']['to']['documents']} documents, "
                        f"{done['counts']['to']['vectors']} vectors; sample {s.get('exact')} of "
                        f"{s.get('checked')} byte-identical, worst {s.get('worst')}")
        return
    if pred is None:
        raise CodexError(_no_predecessor(a.name, name))
    locks = []
    try:
        for n in sorted({a.name, name}):
            try:
                locks.append(_take_lock(root, n, f"louise hold collection new --re-create {a.name} (carry)"))
            except lock_mod.Held as e:
                raise _defer(f"{e}. " + ("" if e.waited is not None else
                                         f"The carry needs both collections still: `louise node pause {a.name}` "
                                         f"({name} is paused since it was made); the worker lets go at the end "
                                         f"of its unit. ")
                             + "Then run this again: it resumes at the carry") from None
        new_records = recreate.rebuilt(pred, codex)
        if new_records:
            # NEW RECORDS (the check admitted them: the predecessor holds no
            # vector): none of its parts, manifest or index is the new one's;
            # the origin is shared, and the new collection builds its own
            why = recreate.vectorless(root, a.name)
            if why is not None:
                raise CodexError(f"carry: {name}'s records are new ({', '.join(new_records)}), admitted because "
                                 f"{a.name} held no vector, and it holds some now ({why}): nothing was carried")
            origin = recreate.share_origin(root, a.name, name)
            ack = recreate.carry_ack(root, a.name, name, codex)
            run.record("carry", {
                "from": {"name": a.name, "collection_id": pred.collection_id},
                "parts": {"seeded": "none: the records are new"}, "origin": origin, "rebuilt": new_records,
                "sample": {"verdict": "vacuous", "asked": int(a.sample), "checked": 0, "exact": 0, "near": 0,
                           "worst": None, "why": f"{a.name} holds no vector: none is carried"},
                "carried": None, "counts": {"from": recreate.counts(root, a.name), "to": recreate.counts(root, name)},
                "ack": ack, "file": _held_text(root, a.name)})
            run.at("carry", f"nothing carried: the records are new ({', '.join(new_records)}) and {a.name} holds "
                            f"no vector; {name} reads {a.name}'s origin ({origin}) and builds its records "
                            f"from it; licence ack {ack}")
            return
        # the new one's manifest held open elsewhere refuses NOW, not after
        # its parts are seeded and the sample re-encoded (München, 2026-12-16)
        carry_mod.refuse_held_open(root, name)
        run.at("carry", f"from {a.name}: its parts, a sample of {a.sample} chunk(s) re-encoded by the new "
                        f"run, then its manifest, text index and vector table")
        # the pass over the parts (the snapshot's roots, the sample's cuts) on
        # the whole CPU quota, as `hold snapshot create --shards-from` runs it
        _whole_quota()
        # the room for everything the re-creation copies — its SHARD's parts
        # (the seed is a copy), bundle tree, vector table, text index and
        # manifest — before any of it is copied (finding E)
        need, free = recreate.room(root, a.name, name, parts=recreate.RECREATE_PARTS)
        if free < need:
            raise CodexError(recreate.no_room(a.name, name, need, free))
        # the licence ack first: seeding the parts builds the new one's
        # snapshot, which a yellow- or red-class collection refuses with no
        # ack (invariant 9; München, 2026-12-16: louvre.next refused at 6/9
        # with louvre's own ack of the very terms not yet carried)
        ack = recreate.carry_ack(root, a.name, name, codex)
        parts = recreate.seed_parts(root, a.name, name, now=_utc_now(), log=say)
        origin = recreate.share_origin(root, a.name, name)
        local = rec.local_collection(root, a.name, pred)
        calibrated = set(((measured or {}).get("reference") or {}).get("runs") or ())
        # the same request on the same run draws the same chunks (the dry run
        # prints this seed for the run the card states)
        sample_seed = recreate.sample_seed(run.digest, calibrated)
        # A PREDECESSOR HOLDING NO VECTOR (legi, 2026-11-13: her table lost
        # with the forget of 11-12 19:30Z, every embed mark reset): no vector
        # is carried, so there is none to reproduce — the sample vouches for
        # the vectors a carry TAKES, and it takes none. Proven as A1h proves
        # it (`carry.unembedded_why_not`: no row in the table AND no document
        # marked embedded); a table that cannot be read is not proven empty.
        # One with vectors whose draw finds none held still fails, as before.
        sp = carry_mod._paths(root, a.name)
        vectorless = carry_mod.unembedded_why_not(sp["lance"], sp["manifest"]) is None
        if vectorless:
            checked = {"verdict": "vacuous", "asked": int(a.sample), "checked": 0, "exact": 0, "near": 0,
                       "worst": None, "parts": [], "seed": sample_seed.hex(), "runs": [],
                       "why": f"{a.name} holds no vector (no row, no document marked embedded): none is "
                              f"carried, so none is reproduced; {name} embeds from zero"}
        else:
            with _carry_sample_embed(root, name, codex) as embed:
                checked = recreate.sample(
                    codex, seed.latest_snapshot(root, name), col.shard_dir_of(root, name), n=int(a.sample),
                    seed=sample_seed, embed=embed,
                    vectors_for=lambda ids: embeddings.vectors_by_chunk_id(ids, collection=local))
        if vectorless:
            say(f"[carry] sample: none — {checked['why']}")
        elif checked["verdict"] != "pass":
            raise recreate.SampleFailed(
                f"carry: {checked['why']}: the new engine's run does not reproduce {a.name}'s vectors, "
                f"and nothing was carried (seed {checked['seed']}"
                + (f"; below: {', '.join(checked.get('below_ids') or ())}" if checked.get("below_ids") else "")
                + ")")
        stray = sorted(r for r in checked.get("runs") or () if r and calibrated and r not in calibrated)
        if stray and not vectorless:
            raise recreate.SampleFailed(
                f"carry: the sample was answered by {', '.join(stray)}, not the run calibrate measured "
                f"({', '.join(sorted(calibrated))}): nothing was carried; run again on one run")
        if not vectorless:
            say(f"[carry] sample: {checked['exact']} of {checked['checked']} byte-identical, {checked['near']} "
                f"more within cos {recreate.NEAR}, worst {checked['worst']:.10f} (tolerance "
                f"{codex.space.tolerance}), over {len(checked['parts'])} part(s)")
        out = carry_mod.carry(root, a.name, name, copy=True, apply=True, unembedded=vectorless, log=say)
        proof = recreate.prove_copy(root, a.name, name, vectors=not vectorless,
                                    dropped=(out.get("done") or {}).get("dropped") or ())
        # again after the copy, which writes the new one's state: "present"
        # when it is still there, carried again when it is not
        again = recreate.carry_ack(root, a.name, name, codex)
        ack = ack if again == "present" else again
        run.record("carry", {
            "from": {"name": a.name, "collection_id": pred.collection_id}, "parts": parts,
            "origin": origin, "sample": checked, "carried": out.get("done"),
            "counts": {"from": proof["from"], "to": proof["to"]}, "lance": proof["lance"],
            "index": proof["index"], "ack": ack, "file": _held_text(root, a.name)})
        run.at("carry", f"{proof['to']['documents']} documents and {proof['to']['vectors']} vectors carried, "
                        f"none re-encoded: the vector table ({proof['lance']['files']} files, "
                        f"{str(proof['lance']['sha256'])[:23]}…) and the text index the source's byte "
                        f"for byte; parts {parts['seeded']}, origin {origin}, licence ack {ack}")
    finally:
        for lk in locks:
            lk.release()


@contextlib.contextmanager
def _carry_sample_embed(root, name: str, codex):
    """The new engine's run for the carry's sample: the collection's own
    encoder (its file's `[encoder]`), its chunks fed in their layer's form
    and normalised as a write stores them (`run_check.answers`), each
    answer's run kept (`.runs`), leased for the whole sample."""
    from app import encoder_use, run_check
    recipe = _recipe_for(codex, name)
    with encoder_use.held(recipe, collection=name, holder=_lease_holder("hold collection new")):
        yield run_check.answers(recipe, collection=codex, name=name, asked_by=f"{name}'s carry sample")


#: case F stopped at its swap, waiting for the operator's `forget` of the
#: predecessor: its OWN exit code, never a refusal's 2. legi was forgotten
#: 2026-11-12 19:30Z by a script that read every exit 2 as "the swap waits":
#: the run had been REFUSED (its recipe's engine was not the live run's), and
#: the predecessor was deleted with nothing to take its place
EXIT_SWAP_WAITS = 4


def _recreate_swap(a, run, name: str, codex, say) -> int:
    """Case F's step 9. While the predecessor is held it is FORGOTTEN BY THE
    OPERATOR, never here: the exact `forget` and what it removes and frees
    are printed and the step stops (exit EXIT_SWAP_WAITS, 4, and ONLY then:
    every refusal is 2, so a script tells "forget now" from "something stands
    in the way"). Run again
    after it: the re-created collection takes the name (`hold collection
    rename`: its directory, its shared folders, its pause) and the
    predecessor's collection file, its codex and embed mode excepted
    (recreate.carried_file)."""
    from app.hold import deposit, lock as lock_mod, recreate, rename as rename_mod
    root = Path(a.root)
    kept = run.done("swap") or {}
    if kept.get("done"):
        run.at("swap", f"done: {a.name} is {codex.collection_id[:23]}…")
        return 0
    was = (run.done("check") or {}).get("predecessor") or {}
    try:
        held_name, held = col.resolve(root, a.name)
    except CodexError:
        held_name, held = None, None
    if held is not None and held_name == a.name and held.collection_id == was.get("collection_id"):
        _swap_stops_fetch(root, a.name, say)
        plan = recreate.forget_plan(root, a.name)
        forget = f"louise hold collection forget {a.name} --yes" + (" --with-corpus" if plan.get("with_corpus")
                                                                      else "")
        run.record("swap", {"done": False, "file": _held_text(root, a.name), "forget": forget,
                            "bytes": plan["bytes"], "freed": plan["freed"]})
        run.at("swap", f"{a.name} ({held.collection_id[:23]}…) is still held: {name} takes its name once "
                       f"the operator has forgotten it. Nothing was deleted")
        say(f"  forget, with the operator's yes:  {forget}   (with --here when no worker runs)")
        say(f"  it removes {recreate.human(plan['bytes'])} in {plan['files']} file(s), of which "
            f"{recreate.human(plan['freed'])} is freed (the rest: what has another name on disk, "
            f"which stays):")
        for p in plan["would_remove"]:
            say(f"    {p}")
        for p in plan["kept"]:
            say(f"    kept: {p} " + ("(its corpus: deleted only with --with-corpus)"
                                     if p in (plan.get("corpus_kept") or ()) else f"({name} reads it)"))
        from types import SimpleNamespace

        from app import copy_state
        try:
            st = copy_state.held(root, name, codex)
        except Exception as e:                          # noqa: BLE001 — a line said, never the step
            st = SimpleNamespace(in_use=False, state="an unknown state", reasons=(f"{type(e).__name__}: {e}",))
        if not st.in_use:
            say(f"  before it: {name} is in {st.state} on this peer ({'; '.join(st.reasons)}), so "
                f"{a.name} would not be {'searched' if copy_state.enforced() else 'in use'} until that "
                f"clears (`louise hold collection show {name}`)")
        say(f"  then run this command again: {name} becomes {a.name}")
        return EXIT_SWAP_WAITS
    if held is not None and held_name == a.name and held.collection_id != codex.collection_id:
        raise CodexError(f"swap: {a.name} holds {held.collection_id[:23]}…, neither the predecessor nor "
                         f"the re-created collection: nothing is renamed over it")
    text = kept.get("file") or (run.done("carry") or {}).get("file")
    said = {"kept": kept, "release": bool(kept.get("release_pause")), "mode": None}
    # A RENAME OF THIS SWAP CUT SHORT AFTER THE FOLDER MOVED: the collection
    # is found by its folder, so it answers to the name already — with the
    # manifest's paths, the pause and the collection file still to move
    # (`rename.cut_short_from`). Until 2026-12-19 the swap renamed nothing
    # then and said done over documents pointing at a folder that was gone
    interim = name if name != a.name else rename_mod.cut_short_from(root, a.name)

    def takes_the_name(_done) -> str:
        if not interim:
            return "already"
        try:
            lk = _take_lock(root, name, f"louise hold collection new --re-create {a.name} (swap)")
        except lock_mod.Held as e:
            raise _defer(f"{e}. Then run this again: it resumes at the swap") from None
        try:
            # the rename carries the pause under its own `by`: whether it is
            # case F's own is read BEFORE, and kept for a resumed swap
            said["release"] = said["release"] or _paused_until_swap(interim)
            if said["release"]:
                said["kept"] = {**said["kept"], "release_pause": True}
                run.record("swap", {**said["kept"], "done": False})
            rename_mod.rename(root, interim, a.name)
        finally:
            lk.release()
        return "renamed"

    def takes_the_file(_done) -> bool:
        if not text:
            return False
        body, said["mode"] = recreate.carried_file(text, codex.collection_id)
        path = deposit.held_file(root, a.name)
        tmp = path.with_suffix(".toml.swap")
        tmp.write_text(body, encoding="utf-8")
        os.replace(tmp, path)
        return True

    def takes_the_hiding(_done) -> bool:
        # the users tab's hide lists named both ids since the make: the forgotten
        # predecessor's goes (and a hide set on it since follows, 07 §7.4)
        recreate.hides_after_swap(was.get("collection_id"), codex.collection_id, say)
        return True

    # THE ONE STEP (app/hold/step.py): refused over a change of either name
    # left half done — the rename it began is its own to finish — and held at
    # its end to what every remake is held to; what named the predecessor's
    # id from outside the folders and is carried (the collection file, the
    # hide lists: app/collection_refs.toml, `successor`) names it no more.
    # Its journal is the run's own record of the step: not done until
    # `run.record` below says so, so a swap that ends in words resumes here
    from app.hold import step
    pred_id = was.get("collection_id")
    step.run(step.Plan(
        verb="swap", said=f"swap: {name} takes the name {a.name}", root=root,
        start=(name,), end=(a.name,), gone=(interim,) if interim else (), word="rename",
        acts=(step.Act("name", takes_the_name), step.Act("file", takes_the_file),
              step.Act("hiding", takes_the_hiding)),
        ids={pred_id: codex.collection_id} if pred_id and pred_id != codex.collection_id else {},
        ids_word="successor"))
    kept, release, mode = said["kept"], said["release"], said["mode"]
    moved = _recreate_take_over(root, a.name, codex, say)
    if moved.get("interrupted"):
        return 130
    if release:
        _release_swap_pause(a.name, name, say)
    run.record("swap", {**kept, "done": True, "renamed": [name, a.name],
                        **({"vectors": {k: moved.get(k) for k in ("tier", "path", "rows", "freed")}}
                           if moved.get("moved") else {})})
    run.at("swap", f"{a.name} is {codex.collection_id[:23]}… now, with its predecessor's collection file "
                   + ("(its codex and embed \"off\" excepted)" if text else "(none was kept: its own)"))
    if mode and mode != "off":
        say(f"  the predecessor embedded {mode!r}; to embed so again: "
            f"louise hold config apply {a.name} --set embed={mode}")
    return 0


#: the mark of case F's own pause, in its `by`: the swap ends that pause,
#: and no other (an operator's own pause of the interim stands)
CASE_F_PAUSE = "(case F: paused until the swap)"


def _paused_until_swap(name: str) -> bool:
    """Is `name` paused by case F's own pause, the one the swap ends?"""
    from app import node_state
    pause = node_state.pause_of(name)
    return bool(pause and CASE_F_PAUSE in (pause.get("by") or ""))


def _release_swap_pause(name: str, interim: str, say) -> None:
    """Case F's pause, carried onto `name` by the rename, ended: it waited
    for the swap, and the swap is done (München, 2026-12-17: met and louvre
    kept it through `rename met.next -> met`, and the Met's fetch stopped)."""
    from app import node_state
    if name in node_state.paused_collections():
        node_state.set_paused(name, False, by=f"re-create swap: {interim} is {name}, "
                                              f"case F's pause ends")
        say(f"  {name} resumed: the pause that waited for the swap ends with it")


#: how long the swap waits for a paused predecessor's fetch to end (its
#: current unit), polled once a second; past it the step defers (exit 3)
SWAP_FETCH_WAIT_S = 120.0


def _swap_stops_fetch(root: Path, pred: str, say, *, wait_s: float | None = None) -> None:
    """The predecessor's FETCH, ended before the swap plans its forget
    (München, 2026-12-17: louvre.next's gate passed at 00:12Z and step 9
    was refused, louvre's own fetch still running, `forget`'s guard; paused
    by hand). The predecessor is about to be forgotten, so whatever it
    fetches now is fetched into a collection on its way out: it is PAUSED
    here — the pause `louise node pause` records, which its forget ends
    (`forget._release_name`) — said, and its fetch waited for, bounded. A
    fetch that outlives the wait defers the step (exit 3), never refuses
    it: run again, it resumes at the swap. Its corpus is the new one's
    too (shared), so nothing is lost: the new collection's fetch takes up
    where it stopped once it holds the name."""
    import time as _time
    from app import node_state
    from app.acquire import claim as claim_mod
    manifest = Path(root) / pred / "state" / "manifest.sqlite"
    fetching = claim_mod.held_elsewhere(manifest)
    if not fetching:
        return
    if pred not in node_state.paused_collections():
        node_state.set_paused(pred, True, by=f"re-create swap: {pred}'s fetch ends before its forget")
        say(f"  {pred}'s fetch is running ({fetching}): {pred} paused here, as it is forgotten next "
            f"(its forget ends the pause)")
    deadline = _time.monotonic() + (SWAP_FETCH_WAIT_S if wait_s is None else wait_s)
    while fetching and _time.monotonic() < deadline:
        _time.sleep(1.0)
        fetching = claim_mod.held_elsewhere(manifest)
    if fetching:
        raise _defer(f"swap: {pred} is paused and its fetch ({fetching}) has not ended its current unit "
                     f"yet. Run this again: it resumes at the swap")


def _recreate_take_over(root: Path, name: str, codex, say) -> dict:
    """Case F's swap, its last part (storage-tiering.md §8, operator
    2026-11-07): the re-created collection, now under the name people
    search, takes its vector table from the build area onto the data pool
    (`vector_place.move`) — under its write lock, paused since it was made
    (the rename carried the pause), the predecessor forgotten first, which
    is what makes the room. Nothing to do for a table already there. A
    stop (SIGTERM) finishes the file in flight and the swap is run again; a
    refusal (no room) leaves the table in the build area, searched from
    there, and the swap not done."""
    import signal
    import threading

    from app import node_state, vector_place
    from app.hold import lock as lock_mod, records as rec
    link = vector_place.table_dir(root, name)
    in_area = vector_place.tier(link) == vector_place.BUILD and vector_place.in_area(vector_place.physical(link))
    if not in_area and not vector_place.begun(lock_mod.state_dir(root, name)):
        return {"nothing": "the vector table is on the data pool"}   # or not in the build area: never moved here
    if name not in node_state.paused_collections() and node_state.worker_state() != "paused":
        raise CodexError(f"swap: {name} is not paused, and its vector table moves from the build area "
                         f"now: `louise node pause {name}`, then run this again")
    try:
        lk = _take_lock(root, name, f"louise hold collection new --re-create {name} (swap: the vector table)")
    except lock_mod.Held as e:
        raise _defer(f"{e}. Then run this again: it resumes at the swap") from None
    stop = threading.Event()
    before = {sig: signal.signal(sig, lambda *_: stop.set()) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        say(f"  the vector table moves from the build area to the data pool "
            f"({vector_place.plan(root, name, vector_place.HOT).get('say', '')})")
        return vector_place.move(root, name, vector_place.HOT, stop=stop,
                                 collection=rec._local_collection(root, name, codex),
                                 log=lambda m: say(f"  {m}"))
    finally:
        for sig, h in before.items():
            signal.signal(sig, h)
        lk.release()


def _encoder_key_args(p) -> None:
    """The rest of the collection file's `[encoder]`, beside `--encoder`
    (07 §7.8, amended 2026-10-09)."""
    p.add_argument("--api", default=None, choices=("openai", "ollama", "vega"),
                   help="the encoder's wire format, into the file's [encoder] api "
                        "(default openai; vega: LocalAI with VeGa's receipts)")
    p.add_argument("--embed-model", default=None, metavar="MODEL",
                   help="the model documents are embedded with — required when the "
                        "--encoder URL names none (LocalAI); else the one it names")
    p.add_argument("--query-model", default=None, metavar="MODEL",
                   help="the model questions are embedded with — required when a "
                        "--query-encoder URL names none; default: --embed-model's")


def check_api(api: str | None) -> str:
    """An `[encoder]`'s wire format, as `--api` gives it (07 §7.8): one set
    for every encoder block (app/hold/calibrate.py's)."""
    from app.hold.calibrate import APIS
    api = api or "openai"
    if api not in APIS:
        raise CodexError(f"--api is one of {', '.join(APIS)} (07 §7.8), got {api!r}")
    return api


def model_keys(encoder: str, query_encoder: str | None = None, *,
               embed_model: str | None = None,
               query_model: str | None = None) -> tuple[str, str]:
    """(`embed_model`, `query_model`) for a file `create` or `share fetch`
    writes (07 §7.8, amended 2026-10-09): the model each side is given
    (`--embed-model`, `--query-model`), else the model its model-container
    URL names (`…/upstream/<model>`). Settled BEFORE anything is created.

    A URL that names no model (LocalAI's one address for every model,
    api = "vega") with no key is REFUSED — never answered with the space's
    encoder label: the label is a description, not a model any server is
    asked for, and a file naming it can neither embed nor search. A key that
    differs from the model its URL names is refused too: the file would say
    two things, and the collection would be refused at load. The query side
    of a symmetric encoder is the document side's model unless named."""
    from app import collections as collections_mod

    def side(url: str, given: str | None, flag: str, key_flag: str) -> str:
        named = collections_mod.model_named_by(url)
        if given and named and given != named:
            raise CodexError(
                f"{key_flag} {given} and {flag} {url} names {named!r}: on the model "
                f"container the URL says which model, and the key must agree (07 §7.8)")
        model = given or named
        if not model:
            raise CodexError(
                f"{flag} {url} names no model (…/upstream/<model>): name it with "
                f"{key_flag} — the collection file's `{key_flag[2:].replace('-', '_')}` is "
                f"the model the server is asked for, and the space's label is no "
                f"model's name (07 §7.8, amended 2026-10-09). Nothing was created")
        return model

    embed = side(encoder, embed_model, "--encoder", "--embed-model")
    if query_encoder:
        return embed, side(query_encoder, query_model, "--query-encoder", "--query-model")
    # symmetric: one URL; a query key, where given, must agree with it too
    return embed, (side(encoder, query_model, "--encoder", "--query-model")
                   if query_model else embed)


#: 07 §7.8's embed modes as the FILE spells them (`on-demand`, not the
#: runtime's `lazy`; app/collections.py canonicalises on read)
HELD_EMBED_MODES = ("off", "on-demand", "all", "p2p")


def check_embed_mode(embed: str | None) -> str:
    """`--embed MODE` / the Library's choice, as the collection file writes
    it; absent is `off` — nothing spent until the operator says."""
    mode = (embed or "off").strip()
    if mode == "lazy":
        mode = "on-demand"
    if mode not in HELD_EMBED_MODES:
        raise CodexError(f"embed is one of {', '.join(HELD_EMBED_MODES)} (07 §7.8), got {embed!r}")
    return mode


def _write_held_file(root, codex, encoder: str | None = None,
                     query_encoder: str | None = None, *, source: str | None = None,
                     api: str = "openai", embed_model: str | None = None,
                     query_model: str | None = None, share: bool = False,
                     embed: str = "off", selection: str | None = None,
                     genesis_archive: str | None = None) -> Path:
    """07 §7.8: `hold collection create` writes `collections/<name>.toml`,
    and the file existing is the collection being held.

    It says what a new collection holds before anything is fetched: no
    slice yet (`records fetch` records the ones it takes, 07 §7.3), the
    default kinds, nothing spent on embedding, nothing shared unless
    `share` says so — `share fetch` says so for a public collection, since
    sharing is automatic after a completed fetch (04 §4.3; until 2026-10-19
    it wrote `share = false`, and a peer's bundles and records were offered
    to nobody) — and the
    encoder it was created with, in `[encoder]`: a collection names its
    own, and a file that names none is refused (no default encoder,
    operator 2026-09-18).

    Where: `<root>/<name>.toml`, the spec's path. On a node whose files
    live in CONFIG_DIR rather than under LOUISE_ROOT (the reference node:
    /config beside /data), a create in the node's own root writes where the
    node reads, `collections.config_toml_path(name)`.

    A name holds one collection for its life: a file already naming this
    Codex is left alone, and one naming another is refused.

    `embed` (07 §7.8; `share fetch --embed`, the Library's take, 2026-10-20):
    what this node's encoder spends on the collection — `off` unless said.
    `p2p` publishes, so it needs sharing: asked for on a collection that is
    not shared, it is written as `all`, which is how the worker would run it
    anyway (07 §7.8: "a file … p2p with share = false runs as all").

    `genesis_archive`: stated only where the Codex's default is not what
    this node imports (`col.imported_archive`): `""` for a sister in a new
    space whose archive credit her layers read and whose vectors are her
    sister's space's (02 §2.7, amended 2026-12-18).
    """
    embed = check_embed_mode(embed)
    if embed == "p2p" and not share:
        embed = "all"
    path = _held_file(root, col.name_of(root, codex.collection_id))
    if path.exists():
        with open(path, "rb") as f:
            held = str(tomllib.load(f).get("codex") or "")
        if held.removeprefix("sha256:") == codex.collection_id.removeprefix("sha256:"):
            return path
        raise CodexError(
            f"{path} holds {held or 'no codex'} and this is "
            f"{codex.collection_id}: a name holds one collection for its "
            f"life, and another collection is another name (07 §7.8)")
    if encoder and not query_encoder and not query_model:
        query_encoder, query_model = _inherited_query_side(codex)
    if encoder:
        api = check_api(api)
        embed_model, query_model = model_keys(encoder, query_encoder,
                                              embed_model=embed_model,
                                              query_model=query_model)
    q = json.dumps                 # a TOML basic string, quotes and backslashes escaped
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".toml.tmp")
    from app.hold import recreate
    # a re-creation's interim name: hidden from the readers its predecessor is
    # hidden from by the users tab (07 §7.4), BEFORE its file exists
    recreate.follow_hides(root, col.name_of(root, codex.collection_id), codex.collection_id,
                          lambda m: print(f"note: {m}", file=sys.stderr))
    tmp.write_text(f'codex = "{codex.collection_id}"\n'
                   # a re-creation's interim name: the predecessor's title, and its
                   # `hidden = true` (07 §7.8)
                   + recreate.display_lines(root, col.name_of(root, codex.collection_id),
                                            lambda m: print(f"note: {m}", file=sys.stderr))
                   # a case-J sister's: her sister's selection (`_sister_selection`)
                   + (selection if selection is not None
                      # a step-sister reads EVERY figure of her source (RULE 2;
                      # the operator, 2026-12-13: "the step-sisters still are
                      # not showing all the elements"): `[]` read nothing until
                      # a hand grew her, and nobody did
                      else 'slices = "all"\n' if cx.is_step(codex)
                      else "slices = []\n")
                   # an annotations collection has relations and no vectors (02 §2.10)
                   + ('kinds = ["records", "relations"]\n' if cx.is_annotations(codex)
                      else 'kinds = ["records", "vectors"]\n')
                   + f'embed = "{embed}"\n'
                   + f"share = {'true' if share else 'false'}\n"
                   + (f"genesis_archive = {q(genesis_archive)}\n" if genesis_archive is not None else "")
                   # 07 §7.8 `source`: a fetched collection reads its documents
                   # from the shards it holds (app/plugins/shard.py)
                   + (f'source = "{source}"\n' if source else "")
                   + (f'\n[encoder]\nurl = {q(encoder)}\napi = {q(api)}\n'
                      # a bi-encoder's query side, where the collection has one
                      + (f'query_url = {q(query_encoder)}\n' if query_encoder else "")
                      + f'embed_model = {q(embed_model)}\nquery_model = {q(query_model)}\n'
                      + _inherited_driving(codex, encoder, embed_model)
                      if encoder else "")
                   + _inherited_reranker(codex),
                   encoding="utf-8")
    tmp.replace(path)
    return path


#: the [encoder] keys that say HOW the node drives an encoder, not what it
#: computes: none is in the space (collections.EmbedRecipe)
DRIVING = ("batch", "concurrency", "device")


def _inherited_driving(codex, url: str | None, embed_model: str | None) -> str:
    """HOW A NEW COLLECTION DRIVES ITS ENCODER (operator, 2026-11-10: "What you
    are building for normattiva-nemo must be reusable for the other legal
    collections in the pipeline"; RULE 2): the `batch`, `concurrency` and
    `device` its [encoder] states, carried from a collection held here that
    the same encoder already serves — one in the SAME SPACE first (neuris,
    eurlex and normattiva-nemo in legi's), else one naming the same model at
    the same endpoint (a new space on wikidata's Nemotron run) — the first by
    name. Only the keys that file states (`EmbedRecipe.stated`, `device`);
    none where nothing held is served by it.

    Never in the space, and never trusted: the gate measures the run at the
    file's batching before a batched answer is written (`hold.runs`,
    `run_check.contributing`), so a carried batching the engine cannot keep
    is refused there, not written. normattiva-nemo, 2026-11-10: batch 16 /
    concurrency 4 set by hand gated exact (5,940 tokens/s against 3,948 at
    batch 1); and her file had no `device`, so the Library said CPU."""
    if cx.is_annotations(codex) or not url:
        return ""
    try:
        from app import collections as collections_mod
        held = sorted((c for c in collections_mod.load_all() if getattr(c, "embed", None) is not None),
                      key=lambda c: c.name)
    except Exception:   # noqa: BLE001 — nothing held to read: nothing carried
        return ""
    url = url.rstrip("/")
    same_space = [c for c in held if getattr(getattr(c, "codex", None), "space_id", None) == codex.space_id]
    same_model = [c for c in held if c.embed.url.rstrip("/") == url and c.embed.model == embed_model]
    for source, why in ((same_space, "the same space"), (same_model, "the same model at the same endpoint")):
        for c in source:
            lines = _driving_lines(c.embed)
            if lines:
                return "\n".join([f"# batch, concurrency, device carried from {c.name} ({why}, held here)"]
                                 + lines) + "\n"
    return ""


def _inherited_query_side(codex) -> tuple[str | None, str | None]:
    """THE QUESTION SIDE A NEW COLLECTION TAKES where the command names none:
    a collection held here in the SAME SPACE that has its own (`query_url`,
    `query_model`) — the space fixes the query encoder's weights, so the
    endpoint serving that collection's questions serves these. Never from
    another space: its query side may be another model. München,
    2026-11-10: pubmed's re-created file lost its [encoder] node keys; a
    bi-encoder's lost query side would embed questions with the document
    model."""
    try:
        from app import collections as collections_mod
        held = sorted((c for c in collections_mod.load_all()
                       if getattr(c, "embed", None) is not None and c.embed.query_url
                       and getattr(getattr(c, "codex", None), "space_id", None) == codex.space_id),
                      key=lambda c: c.name)
    except Exception:   # noqa: BLE001 — nothing held to read: nothing carried
        return None, None
    if not held:
        return None, None
    print(f"note: the question side carried from {held[0].name} (the same space, held here): "
          f"{held[0].embed.query_model}", file=sys.stderr)
    return held[0].embed.query_url, held[0].embed.query_model


def _driving_lines(embed) -> list[str]:
    out = [f"{k} = {int(getattr(embed, k))}" for k in ("batch", "concurrency") if k in embed.stated]
    if getattr(embed, "device", None) in ("gpu", "cpu"):
        out.append(f'device = "{embed.device}"')
    return out


def _inherited_reranker(codex) -> str:
    """THE RERANKER A NEW COLLECTION TAKES (RULE 2: what the system can
    determine, it determines): the `[reranker]` of a collection of the same
    plugin already held here, the first by name; none for an annotations
    collection, or where none is held. München, 2026-11-10: pubmed9 and
    wikipedia-v8 were created with no `[reranker]`, renamed over pubmed and
    wikipedia, and their searches kept the fused order unreranked and unsaid
    (05 §5.6) — 5 of 6 collections, found by the search line's verdict."""
    if cx.is_annotations(codex):
        return ""
    try:
        from app import collection_file, collections as collections_mod
        same = sorted((c for c in collections_mod.load_all()
                       if getattr(c, "plugin", None) == codex.plugin
                       and getattr(c, "reranker", None) is not None), key=lambda c: c.name)
    except Exception:   # noqa: BLE001 — nothing held to read: no reranker, said at search
        return ""
    if not same:
        return ""
    lines = collection_file._reranker_lines(same[0].reranker)
    return "\n".join([f"\n# [reranker] carried from {same[0].name} (the same plugin, held here)"]
                     + [ln for ln in lines if ln]) + "\n"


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
    from app import run_check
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
    from app import embeddings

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
    from app import embeddings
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
    from app import collections as collections_mod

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


def cmd_derive(a) -> int:
    her_sister = col.read(a.root, a.codex_id, exact=True)
    space_from = col.read(a.root, a.space_from, exact=True) if a.space_from else None
    space = cx.space_from_dict(_json(a.space)) if a.space else None
    layers = (tuple(cx.layer_from_dict(l, i) for i, l in enumerate(_json(a.layers)))
              if a.layers else None)
    update = Update(**_json(a.update)) if a.update else None
    work = Work(**_json(a.work)) if a.work else None
    pairs = Path(a.calibration_set).read_bytes() if getattr(a, "calibration_set", None) else None

    # Her encoder, as `create`'s (G4, docs/notes/v5-migration.md): a sister in
    # a NEW space embeds her own reference at this endpoint, signed with the
    # node's key at the one clock; one in a space a source holds inherits its
    # member and needs neither. The file's [encoder] is settled BEFORE
    # anything is written, as `create` settles it (07 §7.8).
    encoder = getattr(a, "encoder", None)
    query_encoder = getattr(a, "query_encoder", None)
    api = check_api(getattr(a, "api", None))
    models = (model_keys(encoder, query_encoder, embed_model=getattr(a, "embed_model", None),
                         query_model=getattr(a, "query_model", None))
              if encoder else (None, None))
    block = (space or (space_from.space if space_from else her_sister.space)).to_dict()
    key = None
    if encoder:
        from app.bundles import keys as node_keys
        key = node_keys.load_signing_key()
    sister = col.derive(a.root, a.codex_id, space=space, space_from=space_from,
                        layers=layers, update=update, work=work,
                        credits=tpl.expand_archives(a.archives) if a.archives else None,
                        embed=_embed_for_recipe(block, encoder, models[0], api=api)
                        if encoder else None,
                        embed_query=_embed_for_recipe(block, query_encoder, models[1],
                                                      api=api, query=True)
                        if query_encoder else None,
                        key=key, now=_utc_now(), pairs=pairs,
                        name=getattr(a, "name", None))
    _acceptance(her_sister, sister)
    genesis = col.imported_archive(sister, her_sister, declared=a.archives or (), space_from=space_from)
    if encoder:
        held = _write_held_file(a.root, sister, encoder, query_encoder, api=api,
                                embed_model=models[0], query_model=models[1], genesis_archive=genesis)
    else:
        held = _write_held_file(a.root, sister, genesis_archive=genesis,
                                **_inherited_encoder(a.root, sister, her_sister, space_from))
    print(f"held: {held}", file=sys.stderr)
    print(sister.collection_id)
    return 0


def _held_file(root, name: str) -> Path:
    """Where `name`'s collection file is (07 §7.8): `<root>/<name>.toml`, or
    the node's CONFIG_DIR for a collection in the node's own root."""
    from app import collections as collections_mod
    node_root = collections_mod.louise_root() / "collections"
    return (collections_mod.config_toml_path(name)
            if Path(root).resolve() == node_root.resolve()
            else Path(root) / f"{name}.toml")


def _inherited_encoder(root, sister: cx.Codex, her_sister: cx.Codex,
                       space_from: cx.Codex | None) -> dict:
    """A sister derived with no --encoder: the [encoder] of the collection
    whose ENCODER she has — her sister's, or the `--space-from` source's —
    from its file; that endpoint already serves her encoder. The same space
    has it, and so has a space that differs from it only outside the
    encoder and its query side: a layers-only sister, M1's successor at
    chunker v4 (2026-11-23: legi_F.next was refused for want of an
    [encoder] its sister's file named). `{}` when she shares neither's
    encoder (the file then names none, and says so)."""
    def serves(source: cx.Codex) -> bool:
        return source.space_id == sister.space_id or (
            source.space.encoder == sister.space.encoder and source.space.query == sister.space.query)

    for source in (her_sister, space_from):
        if source is None or not serves(source):
            continue
        path = _held_file(root, col.name_of(root, source.collection_id))
        if not path.is_file():
            continue
        enc = tomllib.loads(path.read_text(encoding="utf-8")).get("encoder") or {}
        if enc.get("url"):
            return {"encoder": enc["url"], "query_encoder": enc.get("query_url"),
                    "api": enc.get("api") or "openai", "embed_model": enc.get("embed_model"),
                    "query_model": enc.get("query_model")}
    print(f"note: {sister.collection_id[:23]}… has an encoder no collection held here "
          f"serves, and no --encoder was given: its file names no [encoder] and is "
          f"refused until one is added (07 §7.8)", file=sys.stderr)
    return {}


def _acceptance(her_sister: cx.Codex, sister: cx.Codex) -> None:
    """Creating a sister is an acceptance, of the space and of what follows
    from it (02 §2.7). What can be said without the SHARD on disk is said
    here; how many chunks are already covered arrives with the coverage map."""
    same = sister.space_id == her_sister.space_id
    verdict = "matches" if same else "DIFFERS FROM"
    consequence = ("her sister's vectors carry over; there is nothing to re-embed"
                   if same else
                   "her sister's vectors do NOT carry over: this Codex breaks "
                   "with every vector that exists")
    print(f"space_id {verdict} her sister's ({sister.space_id[:23]}…)",
          file=sys.stderr)
    print(f"  {consequence}", file=sys.stderr)
    if sister.credits:
        # every credit names itself: an archive by its id, the corpus and the
        # community entries (whose `archive` is null, 02 §2.7) by their kind
        print("  credits inherited: " + ", ".join(c.archive or f"{c.kind} ({c.producer})"
                                                  for c in sister.credits),
              file=sys.stderr)
    else:
        print("  credits: none — she owes nothing and starts from zero",
              file=sys.stderr)


def cmd_continue(a) -> int:
    origin = Origin(**_json(a.origin)) if a.origin else None
    slicing = member = None
    if getattr(a, "reslice", False):
        # the slicing the plugin gives a collection created NOW (wikidata: the
        # map of the code's family list over the pack's class tree), so the
        # daughter is what a creation from scratch would be (02 §2.7, A1g)
        mother_name, mother = col.resolve(a.root, a.codex_id, exact=True)
        source = tpl.source_for(mother.plugin)
        if not callable(getattr(source, "creation_slicing", None)):
            raise CodexError(f"--reslice: the {mother.plugin} plugin derives no slicing at creation")
        slicing, member = source.creation_slicing(mother_name)
    d = col.continue_(a.root, a.codex_id, platform_image=a.platform_image,
                      continues_through=a.continues_through, origin=origin,
                      origin_reachable_until=a.origin_reachable_until,
                      slicing=slicing, slicing_member=member)
    print(d.collection_id)
    return 0


def cmd_replace(a) -> int:
    df = _json(a.defect)
    defect = Defect(df["check"], df["toolchain"], tuple(df["witnesses"]),
                    df["expected"], df["observed"], df["rationale"])
    c = col.replace(a.root, a.codex_id, defect=defect,
                    platform_image=a.platform_image,
                    space=cx.space_from_dict(_json(a.space)) if a.space else None)
    print(c.collection_id)
    return 0


def cmd_list(a) -> int:
    res = col.resolver(a.root)
    for c in col.list_all(a.root):
        line = (f"{c.collection_id}  {c.relation:<17} {c.plugin:<12} "
                f"lineage={cx.lineage_id(c, res)}")
        if c.replaces:
            line += f"  replaces={c.replaces.codex}"
        elif c.derived_from:
            line += f"  derived_from={c.derived_from}"
        elif c.continues:
            line += f"  continues={c.continues} through={c.continues_through}"
        print(line)
    # SKIPPED, NOT HIDDEN. `_held` refuses an unreadable Codex on its own
    # behalf rather than failing the command, which is invariant 1's rule
    # — but a collection that silently stops being listed is how one gets
    # forgotten. Named here, with what to run.
    skipped = sorted(col.unreadable().items())
    if skipped:
        # ON STDOUT TOO, and that is the point. The detail belongs on
        # stderr, but a caller that reads only stdout — a script, a
        # health check, `| wc -l` — would otherwise see an empty listing
        # and exit 0, which is indistinguishable from "this node holds
        # no collections". Measured 2026-09-13: with every Codex on the
        # node unreadable, stdout was zero lines and the exit was 0.
        # That is the "idle — pipeline is caught up" failure wearing a
        # different hat, and it gets the same answer here as in
        # app/health.py: silence and success must not look alike.
        print(f"# {len(skipped)} collection(s) held but NOT listed above "
              f"(unreadable Codex) — see stderr")
    for name, reason in skipped:
        print(f"  !! {name}: not listed — {reason}", file=sys.stderr)
        print(f"     try: louise hold collection migrate {name}", file=sys.stderr)
    return 0


def _refusal_for(name: str) -> str | None:
    """Why the NODE refuses to start this collection, if it does (07 §7.8):
    its file names another Codex, its vector table is not the Codex's space
    or width, its state database is another platform's. Asked of the node's
    own loader and boot check, never re-derived; a command run where there
    is no node configuration finds none, which is the truth there."""
    import contextlib
    try:
        from app import collections as collections_mod, spaces
        # The node's loaders log as they go, on stdout. This command's stdout
        # is ONE JSON object (09 §9.3) that a script parses, so what they say
        # goes to stderr for as long as they are asked.
        with contextlib.redirect_stdout(sys.stderr):
            loaded = collections_mod.load_all(skip_unreadable=True)
            for r in collections_mod.refusals():
                if r.name == name:
                    return r.reason
            collections_mod.load_annotations()         # an annotations collection mid-refit
            for r in collections_mod.annotation_refusals():
                if r.name == name:
                    return r.reason
            mine = [c for c in loaded if c.name == name and c.codex is not None]
            for _c, reason in spaces.refuse_boot(mine) if mine else []:
                return reason
    except Exception:                                   # noqa: BLE001
        return None
    return None


def _copy_state(root, name, codex):
    """The copy's state on this peer (03 §3.6), derived now, written nowhere."""
    from app import copy_state
    from app.hold import records as rec
    try:
        local = rec._local_collection(root, name, codex)
    except Exception:                                   # noqa: BLE001
        local = None
    return copy_state.held(root, name, codex, local, refusal=_refusal_for(name))


def cmd_collection_forget(a) -> int:
    """`hold collection forget` (07 §7.3, §7.7): queued for the node's worker
    — the one writer of a collection's indexes, which retires the
    collection's threads first — unless `--here`, for a node whose worker is
    not running. `--dry-run` only names what would go."""
    from app.hold import deposit, forget as forget_mod
    try:
        name = col.name_of(a.root, a.collection, exact=True)
    except (CodexError, FileNotFoundError) as e:
        # NOT HELD BY THAT NAME (07 §7.7, amended 2026-12-16): a forget cut
        # short is finished on EXACTLY `<root>/<name>`, never on whatever
        # another form of the name would choose; a name with nothing left
        # under it is refused when it names another collection, and "gone"
        # otherwise
        name = forget_mod.unheld_name(Path(a.root) if a.root else _default_root(), a.collection, e)
    kinds = tuple(k for k in (a.kinds or "").split(",") if k)
    if not a.dry_run and not a.yes:
        if sys.stdin.isatty():
            answer = input(f"forget {name!r}: remove this peer's copy and its state? [y/N] ")
            if answer.strip().lower() != "y":
                print("nothing removed", file=sys.stderr)
                return 0
        else:
            raise CodexError("--yes is required when stdin is not a terminal (07 §7.7)")
    if a.here or a.dry_run:
        if not a.dry_run:
            _take_write_lock(a.root, name, "hold collection forget", exit_code=2)
        out = forget_mod.forget(a.root, name, kinds=kinds, dry_run=a.dry_run,
                                with_corpus=bool(getattr(a, "with_corpus", False)))
    else:
        try:
            out = deposit.via_worker("forget", name, kinds=list(kinds),
                                     with_corpus=bool(getattr(a, "with_corpus", False)))
        except deposit.DepositError as e:
            raise CodexError(str(e)) from e
    _print(out)
    return 0


def cmd_collection_unshare(a) -> int:
    """`hold collection unshare <collection>`: she reads no sister's text
    index from now on — an EMPTY index of her own, her fts marks reset and
    said; the worker indexes her again (app/text_index.py `unshare`). It
    takes HER lock only (exit 3 while the worker runs her: `node pause
    <collection>` first) and needs no node stop; routed (07 §7.3)."""
    from app import text_index
    from app.hold import lock as lock_mod
    name = col.name_of(a.root, a.collection, exact=True)
    root = Path(a.root) if a.root else _default_root()
    try:
        _take_write_lock(a.root, name, "hold collection unshare")
    except lock_mod.Held as e:
        raise _defer(f"{e}. `louise node pause {name}`, then run this again, then `louise node resume "
                     f"{name}`") from None
    _print(text_index.unshare(root, name, log=lambda m: None))
    return 0


def cmd_collection_rename(a) -> int:
    """`hold collection rename <collection> <new-name> [--dry-run]` (07 §7.3):
    the same collection under another local name — its directory, its
    shared folders, the manifest's stored paths, its pause and its held
    file (app/hold/rename.py). Takes the collection's write lock: on a
    running node, `node pause <collection>` first. Exit 2 while it is held."""
    from app.hold import rename as rename_mod
    name = col.name_of(a.root, a.collection, exact=True)
    root = Path(a.root) if a.root else _default_root()
    if not a.dry_run:
        _take_write_lock(a.root, name, "hold collection rename", exit_code=2)
    _print(rename_mod.rename(root, name, a.new_name, dry_run=a.dry_run))
    return 0


def cmd_collection_lock(a) -> int:
    """`hold collection lock <collection>` (operator, 2026-11-27; 07 §7.8
    `locked`): kept as it is — not searched or shared, nothing fetched or
    processed for it, its models not loaded for it; only renamed, exported
    or removed (app/collection_lock.py). Exit 2 refused, nothing written."""
    from app import collection_lock
    name = col.name_of(a.root, a.collection, exact=True)
    try:
        _print(collection_lock.lock(name))
    except collection_lock.LockRefused as e:
        print(f"louise hold collection lock: {e}", file=sys.stderr)
        return 2
    return 0


def cmd_collection_unlock(a) -> int:
    """`hold collection unlock <collection>`: served again from the worker's
    next round, as at a boot. Exit 2 for a name this node does not hold."""
    from app import collection_lock
    name = col.name_of(a.root, a.collection, exact=True)
    try:
        _print(collection_lock.unlock(name))
    except collection_lock.LockRefused as e:
        print(f"louise hold collection unlock: {e}", file=sys.stderr)
        return 2
    return 0


def cmd_collection_ask_again(a) -> int:
    """`hold collection ask-again <collection>` (operator, 2026-12-10; app/rage/
    ask_again.py): the next fetch pass asks the origin once more for what it
    held back — the degraded units, those it said it does not serve, those
    waiting out a backoff — and the worker starts it now. Exit 2 refused
    (not fetched here, its fetch off, its licence not acknowledged)."""
    from app import collections as collections_mod, node_state
    from app.rage import ask_again
    name = col.name_of(a.root, a.collection, exact=True)
    collection = collections_mod.by_name(name)
    if collection is None:
        print(f"louise hold collection ask-again: {name}: the node does not run it", file=sys.stderr)
        return 2
    refused = ask_again.refusal(collection)
    if refused:
        print(f"louise hold collection ask-again: {refused[1]}", file=sys.stderr)
        return 2
    _print(ask_again.ask(collection, by=f"louise hold collection ask-again ({node_state.invoker()})"))
    return 0


def cmd_collection_state(a) -> int:
    """`hold collection state <collection> ready|lazy|shelved|boxed [--apply]`
    (operator, 2026-11-29; 07 §7.8 `state`; docs/notes/collection-states.md):
    online (ready, lazy) or offline (shelved, boxed) — offline, nobody
    searches it, nothing is fetched or processed for it, its models are not
    loaded for it, and it still seeds.

    Where its bytes go, with `--apply` (without it the file says the state
    and the moves it needs are printed, as `vectors move`'s dry run):
    - `ready` / `lazy`: its vector table in the Lance root / the directory
      beside the collection — the collection paused first (exit 2
      otherwise), `vectors move --apply`'s own rule;
    - `shelved`, `boxed`: its whole folder on the archive root
      (LOUISE_ARCHIVE_ROOT, app/shelf.py), and back to the data pool when it
      comes online again — an OFFLINE pass: it moves a manifest, so it takes
      the node-wide worker lock and refuses while the worker runs (exit 3,
      `louise node stop` first). `boxed` first prunes every derived index —
      the text index, the catalogue, the facets, every Lance index — never
      the records, the vectors or the corpus (app/shelf.py `prune`); the
      worker rebuilds each once the collection is online.
    Exit 2 refused, nothing written."""
    from app import collection_lock, collections as collections_mod, node_state, shelf, vector_place
    from app.hold import lock as lock_mod, records as rec
    root = Path(a.root) if a.root else _default_root()
    name = col.name_of(a.root, a.collection, exact=True)
    apply = bool(getattr(a, "apply", False))
    offline = a.state in collections_mod.OFFLINE_STATES
    on_archive = shelf.where(root, name) == shelf.ARCHIVE
    folder_to = (shelf.ARCHIVE if offline and not on_archive and shelf.archive_root() is not None
                 else shelf.DATA if not offline and (on_archive or shelf.begun(root, name)) else None)
    to = {"ready": vector_place.HOT, "lazy": vector_place.LAZY}.get(a.state)
    link = vector_place.table_dir(root, name)
    stop = threading.Event()

    def _signals() -> None:
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stop.set())

    boxing = a.state == "boxed"
    if apply and (folder_to is not None or boxing):
        # AN OFFLINE PASS (app/shelf.py): the node-wide worker lock, or exit 3 naming its holder
        try:
            _cli_locks.append(lock_mod.take_worker(root, f"hold collection state {a.state} --apply"))
        except lock_mod.Held as e:
            print(f"louise: {e}. Shelving moves the collection's folder, its manifest with it, so the node "
                  f"is stopped first: `louise node stop`, then run this again; nothing was written",
                  file=sys.stderr)
            return 3
        if folder_to is not None:
            try:
                plan = shelf.plan(root, name, folder_to)
            except vector_place.PlaceError as e:
                print(f"louise: {e}", file=sys.stderr)
                return 2
            if plan.get("refusal") and not boxing:
                print(f"louise: {plan['refusal']}", file=sys.stderr)
                return 2
        _signals()
        if folder_to in (shelf.ARCHIVE, None):
            try:
                out = collection_lock.set_state(name, a.state)
            except collection_lock.LockRefused as e:
                print(f"louise hold collection state: {e}", file=sys.stderr)
                return 2
            if boxing:
                # pruned FIRST, where the folder is: what is pruned is never copied (RULE 1)
                out["indexes"] = shelf.prune(root, name, log=lambda m: print(m, file=sys.stderr))
            if folder_to == shelf.ARCHIVE:
                plan = shelf.plan(root, name, folder_to)
                if plan.get("refusal"):
                    print(f"louise: {plan['refusal']}", file=sys.stderr)
                    _print(out)
                    return 2
                moved = shelf.move(root, name, shelf.ARCHIVE, stop=stop,
                                   log=lambda m: print(m, file=sys.stderr))
                out["folder"] = moved
                _print(out)
                return 130 if moved.get("interrupted") else 0
            _print(out)
            return 0
        moved = shelf.move(root, name, shelf.DATA, stop=stop, log=lambda m: print(m, file=sys.stderr))
        if moved.get("interrupted"):
            _print({"collection": name, "folder": moved})
            return 130
        try:
            out = collection_lock.set_state(name, a.state)
        except collection_lock.LockRefused as e:
            print(f"louise hold collection state: {e} (its folder is back on the data pool)", file=sys.stderr)
            return 2
        out["folder"] = moved
        now = vector_place.tier(link) if (link.exists() or link.is_symlink()) else None
        if to is not None and now is not None and vector_place.hot_applies(root) and now != to:
            _, codex = col.resolve(root, a.collection, exact=True)
            got = vector_place.move(root, name, to, stop=stop, collection=rec._local_collection(root, name, codex),
                                    log=lambda m: print(m, file=sys.stderr))
            out["table"] = got
            _print(out)
            return 130 if got.get("interrupted") else 0
        _print(out)
        return 0

    now = vector_place.tier(link) if (link.exists() or link.is_symlink()) else None
    move = to is not None and now is not None and vector_place.hot_applies(root) and now != to \
        and folder_to is None
    if move and apply:
        paused = name in node_state.paused_collections() or node_state.worker_state() == "paused"
        if not paused:
            print(f"louise: {name} is not paused: `hold collection state {a.state} --apply` moves its "
                  f"vector table. `louise node pause {name}` first (it releases the collection's lock "
                  f"at the end of the current unit), then run this again; nothing was written",
                  file=sys.stderr)
            return 2
        plan = vector_place.plan(root, name, to)
        if plan.get("refusal"):
            print(f"louise: {plan['refusal']}", file=sys.stderr)
            return 2
    try:
        out = collection_lock.set_state(name, a.state)
    except collection_lock.LockRefused as e:
        print(f"louise hold collection state: {e}", file=sys.stderr)
        return 2
    if folder_to is not None:
        # without --apply: the folder's move, said
        try:
            plan = shelf.plan(root, name, folder_to)
            if plan.get("say"):
                print(plan["say"], file=sys.stderr)
            out["folder"] = {"where": shelf.where(root, name), "to": folder_to, "plan": plan,
                             "next": f"louise node stop; louise hold collection state {name} {a.state} --apply"}
        except vector_place.PlaceError as e:
            out["folder"] = {"where": shelf.where(root, name), "to": folder_to, "refusal": str(e)}
    elif offline and shelf.archive_root() is None:
        out["folder"] = {"where": shelf.DATA, "says": "this node names no archive root (LOUISE_ARCHIVE_ROOT): "
                                                      "an offline collection stays where it is"}
    if to is not None and not vector_place.hot_applies(root):
        out["table"] = {"tier": now, "says": "this node names no Lance root (LOUISE_LANCE_ROOT): every "
                                            "table is beside its collection, so ready and lazy are one place"}
    elif move and not apply:
        plan = vector_place.plan(root, name, to)
        if plan.get("say"):
            print(plan["say"], file=sys.stderr)
        out["table"] = {"tier": now, "to": to, "plan": plan,
                        "next": f"louise node pause {name}; louise hold collection state {name} {a.state} --apply"}
    elif move:
        _, codex = col.resolve(root, a.collection, exact=True)
        _take_write_lock(root, name, "hold collection state", exit_code=2)
        _signals()
        moved = vector_place.move(root, name, to, stop=stop, collection=rec._local_collection(root, name, codex),
                                  log=lambda m: print(m, file=sys.stderr))
        out["table"] = moved
        _print(out)
        return 130 if moved.get("interrupted") else 0
    elif now is not None and to is not None:
        out["table"] = {"tier": now}
    _print(out)
    return 0


#: what a LOCKED collection still allows from the command line (operator,
#: 2026-11-27: "It can only be renamed, exported or removed"), and what
#: only reads it. Every other command naming a locked collection is
#: refused before it acts (`_locked_refusal`): a whitelist, so a command
#: added tomorrow is refused on a locked collection until it is listed
_LOCK_ALLOWS = frozenset({
    "cmd_collection_rename", "cmd_collection_forget", "cmd_vectors_export",
    "cmd_annotations_claims",                            # an export: its claims to a file
    "cmd_deposit_erase",                                 # a removal, and a privacy duty (02 §2.9)
    "cmd_collection_lock", "cmd_collection_unlock",
    "cmd_collection_state",                              # online again, or the other offline state
    # a pause LIFTED from a kept collection works on nothing: it stays kept by its
    # lock or its state, and a pause left from before is not left for ever
    # (operator, 2026-12-07, "A": Normattiva-DAR's, left by its boxing on 11-29,
    # refused here as "not worked on"). `node pause` of one stays refused
    "cmd_node_resume",
    # read only
    "cmd_source_list", "cmd_deposit_list", "cmd_deposit_show",
    "cmd_records_show", "cmd_issues_list", "cmd_config_show", "cmd_rage_settings_show",
    "cmd_vectors_show", "cmd_snapshot_list", "cmd_snapshot_delta", "cmd_index_show",
})
#: the arguments that name a collection, where a command names it otherwise
#: than `collection` (the second read of the lock, 2026-11-28): each is
#: checked as `collection` is
_LOCK_ARGS: dict[str, tuple[str, ...]] = {
    "cmd_collection_migrate": ("name",),
    "cmd_collection_new": ("name", "sister_of"),         # --re-create --name, --sister-of
    "cmd_create": ("name",),
    "cmd_derive": ("collection", "name"),
    "cmd_share_fetch": ("collection", "name"),
    "cmd_dev_carry": ("source", "target"),
}


def _locked_refusal(a) -> str | None:
    """Why this command may not run — it names a locked collection and is
    not one of `_LOCK_ALLOWS` — or None. `hold config apply --set
    locked=false` is the unlock by its key, and is let through to
    `collection_file.set_values`, which refuses any other value of a locked
    file (app/collection_lock.py)."""
    fn = getattr(getattr(a, "fn", None), "__name__", "")
    if not fn or fn in _LOCK_ALLOWS or fn == "cmd_config_apply":
        return None
    named: list = []
    for attr in _LOCK_ARGS.get(fn, ("collection",)):
        v = getattr(a, attr, None)
        named += list(v) if isinstance(v, (list, tuple)) else [v]
    from app import collection_lock
    for n in named:
        if not isinstance(n, str) or not n:
            continue
        try:
            name = col.name_of(getattr(a, "root", None), n)
        except Exception:                               # noqa: BLE001 — the command says it
            name = n
        why = collection_lock.refusal(name, "worked on")
        if why:
            return why
    return None


# ---- the one writer per collection (07 §7.7) ---------------------------------
_cli_locks: list = []


def _take_write_lock(root, name: str, what: str, *, exit_code: int = 3):
    """A `hold` command that writes takes the collection's lock or exits 3
    naming the holder — 2 for the four whose later retry is not the answer
    (07 §7.7). Held until the command ends: `main` releases. A paused
    collection the worker still holds is waited for (`_take_lock`)."""
    root = Path(root) if root else _default_root()
    lock = _take_lock(root, name, what, exit_code=exit_code)
    _cli_locks.append(lock)
    return lock


def _take_figures_lease(root, name: str):
    """`hold figures embed`'s lease (app/hold/lock.py `FIGURES_LOCK`): taken
    alone, so the worker holding the collection does not refuse it, while a
    whole-collection writer or another figures pass does (exit 3, naming
    it). Held until the command ends: `main` releases."""
    from app.hold import lock as lock_mod
    root = Path(root) if root else _default_root()
    lock = lock_mod.take(lock_mod.state_dir(root, name), name, "hold figures embed",
                         file=lock_mod.FIGURES_LOCK)
    _cli_locks.append(lock)
    return lock


#: THE PAUSE'S BOUND (docs/notes/manual-steps.md, 5): how long `node pause
#: <collection>` waits for the worker to let go of the collection's write
#: lock, and how long a writing command that finds a PAUSED collection still
#: the worker's waits for it. The worker lets go at its next round
#: (worker._hold_locks), once `retire_collection` has waited for the
#: collection's threads to finish their unit — at most 60 s, its own deadline,
#: after which it lets go whatever they do: 60 s for the retirement and 60 s
#: for the round in hand to reach it. Measured on the node (München,
#: 2026-11-28): 80 s from the pause to the release, 20-90 s earlier that
#: night. tests/hold/test_write_lock.py holds it above the retirement's.
PAUSE_WAIT_S = 120.0


def _say_err(message: str) -> None:
    print(f"louise: {message}", file=sys.stderr, flush=True)


def _take_lock(root, name: str, what: str, *, exit_code: int = 3):
    """The collection's write lock under `root`, now, or `Held` — except
    where the collection's pause is recorded and the worker still holds it,
    finishing its unit: it is waited for, at most PAUSE_WAIT_S, said once
    (`lock.take_waiting`). Another holder, or a collection not paused, is
    refused at once. Not added to the command's locks: the caller releases."""
    from app import collections as collections_mod, node_state
    from app.hold import lock as lock_mod
    # a LOCKED collection the worker still holds is let go at its next round,
    # as a paused one is: waited for the same way (rename and forget, the acts
    # a lock allows, right after the lock box is ticked)
    return lock_mod.take_waiting(lock_mod.state_dir(Path(root), name), name, what,
                                 exit_code=exit_code, wait_s=PAUSE_WAIT_S,
                                 still=lambda: (name in node_state.paused_collections()
                                                or collections_mod.is_locked(name)), say=_say_err)


def _release_cli_locks() -> None:
    while _cli_locks:
        _cli_locks.pop().release()


#: `new`'s steps run on every run, a rerun included: the CPU reference from
#: the node's store and the gate against the run that answers now (03 §3.3)
_NEW_RERUN = ("cpu-reference", "gate")


@contextlib.contextmanager
def _sub_command():
    """A command another runs in-process (`new`'s cpu-reference and gate):
    the write locks it takes are released when it returns, as `main`
    releases a command's own at its end. Without it the next step finds the
    collection held by this very process — normattiva's swap, 2026-11-07,
    refused by the gate of its own run, rerun after rerun."""
    n = len(_cli_locks)
    try:
        yield
    finally:
        while len(_cli_locks) > n:
            _cli_locks.pop().release()


class Stopped(KeyboardInterrupt):
    """SIGTERM to a command that installs no handler of its own: raised in
    the main thread as SIGINT's KeyboardInterrupt is, so the command unwinds
    (its transactions roll back, its pools shut down) and exits 130
    (invariant 2, 07 §7.7). 2026-11-08: `hold collection new` installed none,
    and a SIGTERM killed it at once — exit 143, its parse children orphaned."""


def _stopped(signum, _frame) -> None:
    raise Stopped(signal.Signals(signum).name)


@contextlib.contextmanager
def _graceful_stop():
    """A stop event SIGTERM and SIGINT set while the block runs — for a step
    that finishes its unit and returns (`rec.build(stop=…)`) — and the
    handlers there before it restored after."""
    stop = threading.Event()
    before = {}
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            before[sig] = signal.signal(sig, lambda *_a: stop.set())
        except (ValueError, OSError):                # not the main thread
            pass
    try:
        yield stop
    finally:
        for sig, h in before.items():
            signal.signal(sig, h)


def _is_deferral(e: BaseException) -> bool:
    """An origin's episode, never the command's fault (exit 3): a
    TransportError the engine reads as transient, the backoff's Deferred, or
    an httpx transport fault (a timeout, a refused or dropped connection)."""
    try:
        import httpx
        from app.acquire import backoff, engine
        from app.acquire.spec import TransferAborted, TransportError
    except ImportError:                                  # pragma: no cover
        return False
    if isinstance(e, TransferAborted):
        return False                                     # the stop, said as 130 elsewhere
    if isinstance(e, backoff.Deferred):
        return True
    from app.acquire.cutoff_hold import CutoffHold
    if isinstance(e, CutoffHold):
        # A PERIOD'S CUTOFF HOLDS THE FETCH until its snapshot is made
        # (app/acquire/cutoff_hold.py): asked again later, never a defect
        return True
    from app.acquire.claim import AcquisitionBusy
    if isinstance(e, AcquisitionBusy):
        # ANOTHER PROCESS FETCHES THIS COLLECTION NOW (the worker's pass): asked
        # again later, never a defect for `supervise-pass.sh` (the seventh read)
        return True
    if isinstance(e, TransportError):
        return engine.transient(str(e))
    return isinstance(e, (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError))


def _run_releasing(a) -> int:
    before = None
    try:
        if signal.getsignal(signal.SIGTERM) in (signal.SIG_DFL, None):
            before = signal.signal(signal.SIGTERM, _stopped)
    except (ValueError, OSError):                    # not the main thread
        pass
    try:
        return a.fn(a)
    finally:
        _release_cli_locks()
        if before is not None:
            signal.signal(signal.SIGTERM, before)


def cmd_node_ask_hold(a) -> int:
    """`node ask-hold --minutes N [--why …] | --off` (app/ask_hold.py): Ask's
    questions answered "on hold" with the reason, every page up — what a gate
    sets instead of stopping the web container (operator, 2026-12-06)."""
    from app import ask_hold, node_state
    if a.off:
        ask_hold.clear()
        _print({"ask_hold": None})
        return 0
    if not a.minutes or a.minutes <= 0:
        print("node ask-hold: give --minutes N (it is lifted by itself after them), or --off", file=sys.stderr)
        return 2
    _print({"ask_hold": ask_hold.set_hold(a.minutes, a.why, by=f"louise node ask-hold ({node_state.invoker()})")})
    return 0


def cmd_node_pause(a) -> int:
    """`node pause [<collection>] [--acquire-only | --seed-only] [--wait S]`
    (07 §7.3): the node's mode, or one collection — whose write lock the
    worker releases at the end of its current unit and runs nothing for until
    `resume`; that release is waited for (`_pause_applied`). The node's own
    pause releases no lock — the worker keeps every collection's writer while
    paused — so it has nothing to wait for and `--wait` is not read there."""
    from app import node_state
    if a.collection:
        names = node_state.set_paused(a.collection, True,
                                      by=f"louise node pause {a.collection} ({node_state.invoker()})")
        wait_s = PAUSE_WAIT_S if a.wait is None else a.wait
        if wait_s <= 0:
            _print({"paused": sorted(names)})
            return 0
        return _pause_applied(a.collection, names, wait_s)
    state = "acquire-only" if a.acquire_only else "seed-only" if a.seed_only else "paused"
    node_state.set_worker_state(state, by=f"louise node pause{' --acquire-only' if a.acquire_only else ' --seed-only' if a.seed_only else ''}")
    _print({"node": state, "store": str(node_state.path())})
    return 0


def _pause_applied(name: str, names: set[str], wait_s: float) -> int:
    """A collection's pause, waited for until it is APPLIED: the worker has
    let go of the collection's write lock, or no worker runs it (its lock is
    free or another writer's). München, 2026-11-28: the pause returned at
    once, the jobs POSTed 1-5 s after it were refused at the carry, and the
    worker let go 80 s later (docs/notes/manual-steps.md, 5). 0 once applied;
    past `wait_s`, 3 — a deferral, the route's 503 — the pause recorded and
    still being applied. Said once, on stderr; stdout is the answer."""
    import time as _time
    from app import node_state
    from app.hold import lock as lock_mod
    state = lock_mod.state_dir(_default_root(), name)
    t0 = _time.monotonic()
    who = lock_mod.holder(state)
    if who is not None and who.get("what") == lock_mod.WORKER:
        _say_err(f"waiting for the worker to finish {name}'s current unit (at most {wait_s:g} s)…")
        who = lock_mod.wait_while_held(state, wait_s,
                                       still=lambda: name in node_state.paused_collections())
    else:
        who = None
    waited = round(_time.monotonic() - t0, 1)
    if who is not None:
        if name not in node_state.paused_collections():
            _say_err(f"deferred: {name}'s pause was withdrawn (`node resume {name}`) before the worker "
                     f"let go of it: the worker keeps running it")
        else:
            _say_err(f"deferred: {name}'s pause is recorded and still being applied: the worker has not "
                     f"let go of its write lock after {wait_s:g} s; it does at the end of its current "
                     f"unit. A command that needs the lock waits for it itself, {PAUSE_WAIT_S:g} s more")
    _print({"paused": sorted(names), "applied": who is None, "waited_s": waited})
    return 0 if who is None else 3


#: `louise dev`'s instruments (07 §7.3, §7.6): verb -> the tools module it
#: runs. Wrapped, not rewritten — the module keeps its own flags, and
#: `python -m tools.<module>` keeps working until step 12 retires it.
DEV_TOOLS = {"schedule-report": "sched_report", "embedder-profile": "profile_embed",
             "refs-sync": "sync_refs", "wikidata-classes": "wikidata_classes"}


def cmd_dev_tool(a) -> int:
    """`louise dev <instrument> [its flags]`: the tools module, given the
    rest of the line as its own arguments."""
    import importlib
    import inspect
    module = importlib.import_module(f"tools.{DEV_TOOLS[a.verb]}")
    argv = [x for x in (a.rest or []) if x != "--"]
    if inspect.signature(module.main).parameters:
        rc = module.main(argv)
    else:
        # a module whose main reads sys.argv: given the line it would have had
        saved = sys.argv
        sys.argv = [f"louise dev {a.verb}", *argv]
        try:
            rc = module.main()
        finally:
            sys.argv = saved
    return int(rc or 0)


def cmd_dev_embed_select(a) -> int:
    """`louise dev embed-select <collection> [--apply]` (app/embed_select.py;
    operator, 2026-11-02): what the collection's embed selection chooses —
    documents, embedded here, declined, with a Wikidata item, English — read
    from the manifest opened read-only and its page_props, writing nothing.
    `--apply` writes the marks now, as the worker does after a scan, under
    the collection's lock."""
    import sqlite3

    from app import collections as _cm, embed_select
    c = _cm.by_name(a.collection)
    if c is None:
        raise CodexError(f"{a.collection}: not a collection this node holds")
    out = {"collection": c.name, "policy": embed_select.policy(c)}
    if not embed_select.owns_marks(c):
        print(json.dumps({**out, "note": "every document held is embedded"}, indent=2))
        return 0
    if getattr(a, "redo", False) and not a.apply:
        raise CodexError("--redo goes with --apply")
    if a.apply:
        from app import db as _db
        _take_write_lock(a.root, c.name, "dev embed-select")
        with _closing(_db.connect(c)) as con:
            out.update(embed_select.apply(con, c, log=lambda m: print(m, file=sys.stderr),
                                          force=bool(getattr(a, "redo", False))))
    else:
        con = sqlite3.connect(f"file:{c.manifest_path}?mode=ro", uri=True)
        try:
            _, _, counts = embed_select.decide(c, con)
        except embed_select.Unavailable as e:
            raise CodexError(f"{c.name}: {e}") from None
        finally:
            con.close()
        out.update(counts)
    print(json.dumps(out, indent=2))
    return 0


def cmd_dev_embed_first(a) -> int:
    """`louise dev embed-first <collection> (--native-range LO:HI | --ids FILE)`
    (app/embed_first.py; operator, 2026-12-02): these documents into the
    worker's embed queue, so the worker embeds them before the rest, under
    its own gates. Held and not embedded only; the rest counted by why.
    Writes the manifest's queue only, in short windows; nothing to stop."""
    from app import collections as _cm, embed_first
    from app import db as _db
    c = _cm.by_name(a.collection)
    if c is None:
        raise CodexError(f"{a.collection}: not a collection this node holds")
    if (a.native_range is None) == (a.ids is None):
        raise CodexError("give one of --native-range LO:HI and --ids FILE")
    read = [0]
    with _closing(_db.connect(c)) as con:
        if a.native_range is not None:
            try:
                lo, hi = embed_first.parse_range(a.native_range)
            except ValueError as e:
                raise CodexError(str(e)) from None
            uids = embed_first.uids_in_range(con, c.plugin, lo, hi, read)
        else:
            with open(a.ids, encoding="utf-8") as f:
                lines = f.read().splitlines()
            read[0] = len(lines)
            uids = embed_first.uids_of(lines, c.plugin)
        got = embed_first.queue(con, uids)
        waiting = con.execute("SELECT COUNT(*) FROM embed_queue").fetchone()[0]
    print(json.dumps({"collection": c.name, "read": read[0], **got.as_dict(), "queue_now": waiting}, indent=2))
    return 0


def cmd_dev_fetch_first(a) -> int:
    """`louise dev fetch-first <collection> --ids FILE | --clear` (app/acquire/
    met.py `FIRST`; operator, 2026-12-07): these Met objects taken first by
    the collection's next acquisition pass, through its own unit fetch. Writes
    the list beside the corpus; a running pass takes it once restarted."""
    from app import collections as _cm
    from app.acquire import met as _met
    c = _cm.by_name(a.collection)
    if c is None:
        raise CodexError(f"{a.collection}: not a collection this node holds")
    if c.plugin != "met":
        raise CodexError(f"{c.name}: fetch-first orders the Met's pass only (its plugin is {c.plugin})")
    if a.clear == (a.ids is not None):
        raise CodexError("give one of --ids FILE and --clear")
    corpus = Path(c.corpus_dir)
    ids: list[int] = []
    if a.ids is not None:
        with open(a.ids, encoding="utf-8") as f:
            for line in f:
                s = line.split("#", 1)[0].strip().removeprefix("met:")
                if not s:
                    continue
                if not s.isdigit():
                    raise CodexError(f"{a.ids}: {s!r} is not an objectID")
                ids.append(int(s))
    _met.write_first(corpus, ids)
    ids = list(dict.fromkeys(ids))
    held = sum((corpus / _met.unit_path(i)).is_file() for i in ids)
    print(json.dumps({"collection": c.name, "first": len(ids), "held_already": held,
                      "to_fetch": len(ids) - held,
                      "note": "taken at the start of the next pass; restart a running one"}, indent=2))
    return 0


def cmd_dev_wikipedia_coverage(a) -> int:
    """`louise dev wikipedia-coverage [<collection>] [--lang L] [--samples N]`
    (app/wikipedia_coverage.py; 2026-11-17): per wiki of the collection's run,
    the pages its multistream index lists among the articles against the rows
    the manifest holds in either layer — how many no row holds, how many of
    those the archive covers (held by neither layer), and a sample with their
    titles. Read-only: the manifest opened read-only, nothing written."""
    from app import collections as _cm
    from app import wikipedia_coverage
    if a.collection:
        c = _cm.by_name(a.collection)
        if c is None or c.plugin != "wikipedia":
            raise CodexError(f"{a.collection}: not a wikipedia collection this node holds")
    else:
        served, _ = _cm.load_all(skip_unreadable=True)
        found = [c for c in served if c.plugin == "wikipedia"]
        if len(found) != 1:
            raise CodexError(f"this node holds {len(found)} wikipedia collections"
                             + (f" ({', '.join(sorted(c.name for c in found))}): name one" if found else ""))
        c = found[0]
    if a.samples < 0:
        raise CodexError("--samples is a count, 0 or more")
    out = wikipedia_coverage.coverage(c, lang=a.lang, samples=a.samples, log=lambda m: print(m, file=sys.stderr))
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


def cmd_dev_cache_evict(a) -> int:
    """`louise dev cache-evict [--idle-hours H] [--dry-run]`: what the
    worker's maintainer does once an hour (app/derived.py `evict_idle`), now
    and at the age asked: every pack built from a source download, idle
    that long, removed and built again upon need (operator, 2026-11-14: "only
    upon need"). Never one being built, nor one a reader asked for."""
    from app import derived
    idle_s = derived.IDLE_S if a.idle_hours is None else a.idle_hours * 3600
    rows = derived.evict_idle(idle_s, dry_run=a.dry_run, log=None if a.dry_run else print)
    out = {"idle_hours": idle_s / 3600, "dry_run": bool(a.dry_run), "units": len(rows),
           "bytes": sum(r["bytes"] for r in rows), "removed" if not a.dry_run else "would_remove": rows}
    _print(out)
    return 0


def cmd_dev_mark_embedded(a) -> int:  # noqa: C901
    """`louise dev mark-embedded <collection>`: the one-off reconcile for the
    documents `share contribute`'s build embedded and never marked (372 on
    the node, 2026-10-19). ONE scan of the vector table's `id` column,
    keeping the ids of the candidate documents (`embed_done = 0`), then per
    shard of the snapshot the candidates whose every layer-derived chunk id
    is among them, marked as the embed stage marks them. The first form
    looked the chunk ids up per shard — 1,600 lookups over a 10.5 M-row
    table, 54 minutes and no end in sight (München) — a cost of shards ×
    table; this one is the table once plus the shards once. Takes the
    collection's lock unless `--dry-run`; progress on stderr."""
    import time
    from app import db as _db, embed_marks, embeddings, layers as layers_mod
    from app.hold import land as landing, records as rec
    from app.share import seeder
    name, codex = col.resolve(a.root, a.collection, exact=True)
    snapshot = seeder.current_snapshot(col.shard_dir_of(a.root, name))
    if snapshot is None:
        raise CodexError(f"{name}: no snapshot in the SHARD")
    local = rec.local_collection(a.root, name, codex)
    if not a.dry_run:
        _take_write_lock(a.root, name, "dev mark-embedded")
    out = {"collection": name, "candidates": 0, "rows_scanned": 0, "shards": 0, "complete_unmarked": 0,
           "marked": 0, "dry_run": bool(a.dry_run)}
    t0 = time.time()
    with _closing(_db.connect(local)) as con:
        candidates = {r["uid"] for r in con.execute(
            "SELECT uid FROM documents WHERE in_scope=1 AND embed_done=0 AND error IS NULL").fetchall()}
        out["candidates"] = len(candidates)
        if not candidates:
            _print(out)
            return 0
        held: dict[str, set[str]] = {}
        for batch in embeddings.scan_columns(local, ("id",)):
            ids = batch.column("id").to_pylist()
            out["rows_scanned"] += len(ids)
            for cid in ids:
                uid = cid.rsplit(":", 2)[0] if isinstance(cid, str) else None
                if uid in candidates:
                    held.setdefault(uid, set()).add(cid)
            if out["rows_scanned"] % (65_536 * 16) < 65_536:
                print(f"  scanned {out['rows_scanned']:,} rows, {len(held):,} candidate(s) with vectors, "
                      f"{time.time() - t0:.0f} s", file=sys.stderr)
        print(f"  table scanned: {out['rows_scanned']:,} rows in {time.time() - t0:.0f} s; "
              f"{len(held):,} of {len(candidates):,} candidate(s) have vectors", file=sys.stderr)
        for shard in snapshot.shards:
            sid = f"{shard.slice}/{shard.n:05d}"
            out["shards"] += 1
            records = [r for r in landing.records_for(a.root, name, snapshot, sid, None) if r["uid"] in held]
            complete = []
            for r in records:
                row = {"uid": r["uid"], "native_id": r.get("native_id", 0)}
                sections = [tuple(x) for x in r.get("sections") or []]
                wanted = [c["id"] for c in layers_mod.chunks_for_document(codex, row, sections,
                                                                          title=r.get("title"))]
                if wanted and all(c in held[r["uid"]] for c in wanted):
                    complete.append(r["uid"])
            if not complete:
                continue
            out["complete_unmarked"] += len(complete)
            if not a.dry_run:
                out["marked"] += embed_marks.mark_embedded(con, local, complete, synced=False)
            if out["shards"] % 200 == 0:
                print(f"  {out['shards']} shard(s): {out['complete_unmarked']} complete and unmarked so far",
                      file=sys.stderr)
    out["seconds"] = round(time.time() - t0, 1)
    _print(out)
    return 0


def cmd_dev_deprecate_duplicates(a) -> int:
    """`louise dev deprecate-duplicates <collection>` (03 §3.6; 09 §9.8;
    operator, 2026-10-19): this peer's accepted bundles that share a
    `content_digest` with another of its own for the same part — the holder
    pass bundled 418 partially held parts again after every restart — the
    later of each pair DEPRECATED: one attestation pairing each with the
    kept copy, published for peers; nothing removed here — the copies are
    served one more day (`deprecate.KEEP_S`) for fetches in flight, never
    offered for a new one, and go at the beat after the window. Takes the
    collection's lock."""
    from app import identity
    from app.bundles import keys as node_keys
    from app.hold import equivalence, records as rec
    from app.share import coverage as cov, deprecate as deprecate_mod, peers, seeder, withdraw as withdraw_mod
    name, codex = col.resolve(a.root, a.collection, exact=True)
    try:
        key = node_keys.load_signing_key()
        own_key = identity.own()
    except Exception as e:   # noqa: BLE001
        raise CodexError(f"a deprecation is signed and this peer has no key: {e}") from None
    image = equivalence.running_image()
    if not image:
        raise CodexError("this process does not know the image it runs (LOUISE_PLATFORM_IMAGE): an attestation "
                         "names it (09 §9.8), so nothing is deprecated")
    snapshot = seeder.current_snapshot(col.shard_dir_of(a.root, name))
    if snapshot is None:
        raise CodexError(f"{name}: no snapshot in the SHARD")
    local = rec.local_collection(a.root, name, codex)
    from app import db as _db
    with _closing(_db.connect(local)) as con:
        already = deprecate_mod.deprecated(a.root, name, codex)
        groups = [dict(d, withdraw=[b for b in d["withdraw"] if not deprecate_mod.by_producer(already, b, own_key)])
                  for d in withdraw_mod.duplicates(a.root, name, codex, con, own_key=own_key)]
        groups = [d for d in groups if d["withdraw"]]        # stated already: not stated twice
        for d in groups:
            print(f"  {d['shard'].rsplit('/', 2)[1]}/{d['shard'].rsplit('/', 1)[1]}  current {d['keep'][:23]}…  "
                  f"deprecate {', '.join(b[:23] + '…' for b in d['withdraw'])}  ({d['chunks']} chunks)",
                  file=sys.stderr)
        pairs = {b: d["keep"] for d in groups for b in d["withdraw"]}
        # and this peer's copies of ANOTHER producer's earlier bundle — the
        # same chunk rows re-signed (Perugia, 2026-10-19: 44 of the node's)
        foreign = deprecate_mod.foreign_duplicates(a.root, name, codex, con, own_key=own_key,
                                                   log=lambda m: print(m, file=sys.stderr))
        foreign = {b: c for b, c in foreign.items() if not deprecate_mod.by_producer(already, b, own_key)}
        shards = {d["shard"] for d in groups}
        chunks = sum(d["chunks"] for d in groups)
        for b, c in foreign.items():
            r = cov.row(con, b)
            shards.add(r["shard"])
            chunks += int(r["chunks"] or 0)
            print(f"  {r['shard'].rsplit('/', 2)[1]}/{r['shard'].rsplit('/', 1)[1]}  current {c[:23]}… (another "
                  f"producer's)  deprecate {b[:23]}…  ({r['chunks']} chunks)", file=sys.stderr)
            pairs[b] = c
        # `parts` are distinct parts; a part held as two bundles, both
        # duplicated, is one part and two groups (en/00013 on the node)
        summary = {"collection": name, "parts": len(shards), "groups": len(groups), "foreign": len(foreign),
                   "bundles": len(pairs), "chunks": chunks}
        if not pairs or a.dry_run:
            _print({**summary, "deprecated": False})
            return 0
        if not a.yes:
            reply = _ask(f"Deprecate {len(pairs)} duplicate copy(ies) over {len(groups)} part(s) of {name}? They stay "
                         f"served for a day and are never offered for a new fetch. [y/N] ")
            if reply not in ("y", "yes"):
                print("not deprecated; nothing was written", file=sys.stderr)
                return 2
        _take_write_lock(a.root, name, "dev deprecate-duplicates")
        with _closing(peers.connect()) as node_con:
            out = deprecate_mod.publish(a.root, name, codex, snapshot, pairs, key=key, own_key=own_key, con=con,
                                        node_con=node_con, platform_image=image,
                                        log=lambda m: print(m, file=sys.stderr))
        _print({**summary, "deprecated": True, **out,
                "note": "the worker forwards the attestation at its next beat; the digest lists the copies under "
                        "deprecated_members from its next send; they are removed at the beat after keep_until"})
    return 0


def cmd_dev_withdraw_covered(a) -> int:
    """`louise dev withdraw-covered <collection> [--dry-run] [--yes]` (03 §3.6;
    09 §9.8): this peer's accepted bundles of the collection whose every
    record is already held, with the same content hash, by bundles that are
    not among them — another producer's or a same-space predecessor's
    (app/share/possession.py). WITHDRAWN: one attestation, published for
    peers; their directories and coverage rows go here, their vectors stay
    (the other bundles cover them). Not a deprecation: there is no single
    current copy of the same part to name (the predecessor's bundles span the
    re-cut parts). First use: gutenberg 6f030405's 117 bundles of 2026-10-22,
    made by the held path after the carry cleared the predecessor's rows.
    Takes the collection's lock."""
    from app import db as _db, identity
    from app.bundles import keys as node_keys
    from app.hold import equivalence, records as rec
    from app.share import peers, possession, seeder, withdraw as withdraw_mod
    name, codex = col.resolve(a.root, a.collection, exact=True)
    try:
        key = node_keys.load_signing_key()
        own_key = identity.own()
    except Exception as e:   # noqa: BLE001
        raise CodexError(f"a withdrawal is signed and this peer has no key: {e}") from None
    image = equivalence.running_image()
    if not image:
        raise CodexError("this process does not know the image it runs (LOUISE_PLATFORM_IMAGE): an attestation "
                         "names it (09 §9.8), so nothing is withdrawn")
    snapshot = seeder.current_snapshot(col.shard_dir_of(a.root, name))
    if snapshot is None:
        raise CodexError(f"{name}: no snapshot in the SHARD")
    local = rec.local_collection(a.root, name, codex)
    with _closing(_db.connect(local)) as con:
        found = possession.covered_by_others(a.root, name, codex, con, own_key=own_key)
        summary = {"collection": name, "bundles": len(found), "uids": sum(f["uids"] for f in found),
                   "parts": len({f["shard"] for f in found})}
        if not found or a.dry_run:
            _print({**summary, "withdrawn": False})
            return 0
        if not a.yes:
            reply = _ask(f"Withdraw {len(found)} bundle(s) of {name} whose every record another bundle held here "
                         f"covers? [y/N] ")
            if reply not in ("y", "yes"):
                print("not withdrawn; nothing was written", file=sys.stderr)
                return 2
        _take_write_lock(a.root, name, "dev withdraw-covered")
        with _closing(peers.connect()) as node_con:
            out = withdraw_mod.publish(a.root, name, codex, snapshot, [f["bundle_id"] for f in found], key=key,
                                       own_key=own_key, con=con, node_con=node_con, platform_image=image,
                                       log=lambda m: print(m, file=sys.stderr))
        _print({**summary, "withdrawn": True, **out})
    return 0


def cmd_dev_adopt_bundles(a) -> int:
    """`louise dev adopt-bundles <collection>` (07 §7.8, 2026-10-19): the
    collection's `state/bundles` copied under `<BUNDLES_ROOT>/<name>`,
    verified, set aside, and linked the way `create` links a new one."""
    name, _codex = col.resolve(a.root, a.collection, exact=True)
    _print(col.adopt_bundles_root(a.root, name, log=lambda m: print(m, file=sys.stderr)))
    return 0


def cmd_dev_migrate_schema(a) -> int:
    """`louise dev migrate schema [<collection>]`: pending schema changes
    applied to a collection's state database (tools/migrate_manifest.py),
    every collection's when none is named. Writes; never runs on its own."""
    from app import collections as collections_mod
    from tools import migrate_manifest
    if a.collection:
        c = collections_mod.by_name(a.collection)
        if c is None:
            raise CodexError(f"{a.collection}: no such collection on this node")
        targets = [c]
    else:
        targets = collections_mod.load_all()
    out = {}
    for c in targets:
        out[c.name] = migrate_manifest.run(Path(c.manifest_path), c.plugin, a.dry_run, not a.no_backup)
    _print(out)
    return 0


def cmd_dev_drop_rows(a) -> int:
    """`louise dev drop-rows <collection> --ids FILE [--yes]` (02 §2.4's remedy,
    07 §7.3): the rows FILE lists (one chunk id a line) dropped and their
    documents embedded again — for rows that are not the space's function,
    found by a check or a scan. The collection's write lock held. A dry run
    without --yes. Writes; never runs on its own."""
    from app.hold import carry as carry_mod
    name, _ = col.resolve(a.root, a.collection, exact=True)
    ids = sorted({line.strip() for line in Path(a.ids).read_text(encoding="utf-8").splitlines()
                  if line.strip()})
    if not a.yes:
        print(f"[drop] would drop {len(ids)} row(s) of {name} and embed their documents "
              f"again (--yes)", file=sys.stderr)
        return 0
    _take_write_lock(a.root, name, "louise dev drop-rows", exit_code=2)
    _print(carry_mod.drop_rows(a.root, name, ids,
                               log=lambda m: print(m, file=sys.stderr)))
    return 0


def cmd_dev_superseded_repair(a) -> int:
    """`louise dev superseded-repair <collection> [--done-without-vectors]
    [--apply]` (07 §7.3; app/hold/superseded_repair.py): the documents
    counted as an earlier version still held (the Library's grey) that hold
    no vector, and with --apply their embed_version set to 0 — or, with
    --done-without-vectors, the documents marked embedded that hold none,
    marked not embedded. Short windows, resumable from each mode's cursor.
    Beside a running worker — no lock is taken and no stop is needed (the
    module says why); SIGINT/SIGTERM end it after the window in flight,
    exit 130. Read-only without --apply."""
    import signal
    import threading
    from app.hold import records as rec, superseded_repair
    name, codex = col.resolve(a.root, a.collection, exact=True)
    coll = rec.local_collection(a.root, name, codex)
    stop = threading.Event()
    before = {}
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            before[sig] = signal.signal(sig, lambda *_a: stop.set())
        except (ValueError, OSError):    # not the main thread
            pass
    mode = "done" if getattr(a, "done_without_vectors", False) else "superseded"
    tag = "done-without-vectors" if mode == "done" else "superseded-repair"
    try:
        out = superseded_repair.repair(coll, apply=a.apply, mode=mode, stop=stop.is_set,
                                       log=lambda m: print(f"[{tag}] {name}: {m}",
                                                           file=sys.stderr, flush=True))
    finally:
        for sig, handler in before.items():
            signal.signal(sig, handler)
    print(superseded_repair.summary(out), file=sys.stderr)
    _print(out)
    return 130 if out["interrupted"] else 0


def cmd_dev_wikidata_regroup(a) -> int:
    """`louise dev wikidata-regroup <collection> [--row-group N] [--workers N]`:
    the collection's wikidata pack rewritten file by file with small row
    groups, the lines byte for byte (app/plugins/wikidata/pack.py `regroup`).
    Resumable, safe beside a running records build; read-only for the
    collection itself. A sparse family read 1,000 lines for each it kept."""
    from app import collections as collections_mod
    from app.plugins.wikidata import pack, source as wd
    name, _codex = col.resolve(a.root, a.collection)
    collection = collections_mod.by_name(name)
    dumps = wd.find_dumps(Path(collection.corpus_dir), getattr(collection, "snapshot", None))
    if not dumps:
        print(f"[regroup] {name}: no wikidata dump under {collection.corpus_dir}", file=sys.stderr)
        return 2
    _whole_quota()
    from app import config
    out = pack.regroup(dumps[0], row_group=a.row_group, workers=a.workers or config.PARSE_PROCESSES,
                       log=lambda m: print(m, file=sys.stderr, flush=True))
    _print({"collection": name, "dump": dumps[0].name, **out})
    return 0


def cmd_dev_reindex(a) -> int:
    """`louise dev reindex <collection> --ids FILE [--yes]`: the documents
    FILE lists (one uid a line) queued for the text-index stage again —
    `fts_done = 0`, nothing else — so the worker re-cuts them from the live
    parse, rewrites their text-index entries (delete-then-insert) and their
    `documents.chunks`. Embedding is untouched: their vectors are the
    records' (2026-10-25: gutenberg rows indexed under an earlier parse kept
    stale chunk counts and text, `tools/measure/chunks_drift.py` lists them).
    A document out of scope or not yet extracted is left alone and counted.
    The collection's write lock held. A dry run without --yes."""
    import time
    from app import db
    from app.hold import records as rec
    name, codex = col.resolve(a.root, a.collection, exact=True)
    uids = sorted({line.strip() for line in Path(a.ids).read_text(encoding="utf-8").splitlines()
                   if line.strip()})
    coll = rec.local_collection(a.root, name, codex)
    if a.yes:
        _take_write_lock(a.root, name, "louise dev reindex", exit_code=2)
    con = db.connect(coll)
    try:
        eligible = 0
        for i in range(0, len(uids), 900):
            part = uids[i:i + 900]
            eligible += con.execute(
                f"SELECT COUNT(*) FROM documents WHERE uid IN ({','.join('?' * len(part))}) "
                f"AND in_scope=1 AND rdf_done=1", part).fetchone()[0]
        if not a.yes:
            print(f"[reindex] would queue {eligible} of {len(uids)} listed document(s) of {name} for the "
                  f"text-index stage (fts_done = 0; embedding untouched) — --yes", file=sys.stderr)
            return 0
        con.execute("BEGIN IMMEDIATE")
        queued = 0
        for i in range(0, len(uids), 900):
            part = uids[i:i + 900]
            queued += con.execute(
                f"UPDATE documents SET fts_done=0, updated_at=? WHERE uid IN ({','.join('?' * len(part))}) "
                f"AND in_scope=1 AND rdf_done=1", [int(time.time()), *part]).rowcount
        con.execute("COMMIT")
    finally:
        con.close()
    _print({"collection": name, "listed": len(uids), "queued": queued, "left_alone": len(uids) - queued,
            "note": "the worker's text-index stage re-cuts them; embedding untouched"})
    return 0


def cmd_dev_index_drift(a) -> int:
    """`louise dev index-drift <collection> [--shards S,…] [--cut-all]
    [--sample F] [--seed HEX] [--snapshot ID] [--ids-out FILE]`: the
    documents whose served state — the manifest's chunk count and hashes,
    the text index — disagrees with the latest held snapshot's records
    (app/hold/drift.py; the 127-part gap, STATUS 2026-10-25). Read-only;
    exit 1 when a document is named, 0 when every one agrees, 130 when a
    signal ended the walk at a part boundary. `--ids-out` is `dev reindex
    --ids`'s input."""
    from app.hold import drift, records as rec, seed as seed_mod
    name, codex = col.resolve(a.root, a.collection)
    snapshot = seed_mod.latest_snapshot(Path(a.root), name, a.snapshot)
    local = rec.local_collection(a.root, name, codex)
    shards = [s.strip() for s in a.shards.split(",") if s.strip()] if a.shards else None
    try:
        seed = bytes.fromhex(a.seed) if a.seed else os.urandom(32)
    except ValueError:
        raise CodexError(f"--seed is 32 bytes as hex, got {a.seed!r}") from None
    stop = threading.Event()             # 07 §7.7: a signal ends the walk at the next part
    before = {}
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            before[sig] = signal.signal(sig, lambda *_a: stop.set())
        except (ValueError, OSError):    # not the main thread
            pass
    try:
        # the uids are streamed to --ids-out part by part, never held whole
        # (2026-10-31: wikipedia's 8.6 M named took the walk past 8 GB)
        report = drift.run(a.root, name, codex, snapshot, local, shards=shards, cut_all=a.cut_all,
                           sample=a.sample, seed=seed, log=lambda m: print(m, file=sys.stderr),
                           stop=stop.is_set, ids_out=Path(a.ids_out) if a.ids_out else None)
    finally:
        for sig, handler in before.items():
            signal.signal(sig, handler)
    report.pop("ids", None)
    if a.ids_out:
        report["ids_out"] = str(a.ids_out)
    print(drift.summary_line(report), file=sys.stderr)
    _print(report)
    if report["interrupted"]:
        print("[index-drift] interrupted at a part boundary: the report covers the parts walked", file=sys.stderr)
        return 130
    return 1 if report["named"] else 0


def cmd_dev_unindexable(a) -> int:
    """`louise dev unindexable <collection> <uid> [--yes]`: a document this
    image's plugin now refuses (`UnindexableDocument`, e.g. gutenberg's parser
    10 on pg673) withdrawn from every index at once and its error written, as
    the worker does when a stage meets it (app/unindexable.py) — not left to
    the next scan. Refused for a document the plugin still parses. The
    collection's write lock held. A dry run without --yes."""
    import time
    from app import db, plugin_io, unindexable
    from app.hold import records as rec
    from app.plugins.base import UnindexableDocument
    name, codex = col.resolve(a.root, a.collection, exact=True)
    coll = rec.local_collection(a.root, name, codex)
    if a.yes:
        _take_write_lock(a.root, name, "louise dev unindexable", exit_code=2)
    con = db.connect(coll)
    try:
        row = con.execute("SELECT rowid, uid, native_id, path, lang FROM documents WHERE uid=?",
                          (a.uid,)).fetchone()
        if row is None:
            raise CodexError(f"{name}: no document {a.uid}")
        try:
            plugin_io.canonical_doc(coll.plugin_instance(), row)
        except UnindexableDocument as e:
            reason = str(e)[:500]
        else:
            raise CodexError(f"{name}: {a.uid} parses under this image — it is not unindexable")
        if not a.yes:
            print(f"[unindexable] would withdraw {a.uid} from {name}'s indexes and record: "
                  f"{reason} (--yes)", file=sys.stderr)
            return 0
        out = unindexable.withdraw(con, coll, a.uid)
        con.execute("BEGIN IMMEDIATE")
        # its vectors are gone (withdraw, just above), and its marks say so:
        # written by the one door (app/vector_removal.py), as the worker's
        # own withdraw — a declined document (-1) kept as it was
        con.execute("UPDATE documents SET error=?, updated_at=? WHERE uid=?",
                    (reason, int(time.time()), a.uid))
        con.execute("COMMIT")
        db.log_event(con, "info", "unindexable", f"not indexable: {reason}", a.uid)
        _print({**out, "collection": name, "error": reason})
    finally:
        con.close()
    return 0


def cmd_dev_rewrite_vectors(a) -> int:
    """`louise dev rewrite-vectors <collection> [--yes] [--restart] [--drop-old]`
    (operator, 2026-10-31: "Rewrite wikipedia now"): the vector table copied
    into one with Lance's stable row ids, indexed, verified and swapped in
    (app/vector_rewrite.py). Without --yes, the plan. Only on a PAUSED
    collection; SIGTERM finishes the group in flight and exits 130."""
    import signal
    import threading
    from app import db, node_state, vector_rewrite
    collection = _node_collections(a.collection)[0]
    say = lambda m: print(f"[rewrite-vectors] {collection.name}: {m}", file=sys.stderr)  # noqa: E731
    if a.drop_old:
        _print(vector_rewrite.drop_old(collection, log=say))
        return 0
    if not a.yes:
        _print(vector_rewrite.plan(collection))
        return 0
    if collection.name not in node_state.paused_collections():
        print(f"louise: {collection.name} is not paused: `louise node pause {collection.name}` "
              f"first — nothing may write its vector table while it is copied", file=sys.stderr)
        return 2
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    with _closing(db.connect(collection)) as con:
        try:
            out = vector_rewrite.run(collection, con, stop=stop, log=say, group=a.group,
                                     restart=a.restart)
        except vector_rewrite.RewriteError as e:
            print(f"louise: {collection.name}: {e}", file=sys.stderr)
            return 2
    _print(out)
    return 130 if out.get("interrupted") else 0


def cmd_dev_eurlex_dump(a) -> int:
    """`louise dev eurlex-dump <collection> [--dump DIR] [--languages it,fr]
    [--carry-from DIR]` (operator, 2026-11-15, B): every EUR-Lex unit the Data
    Dump gives, built from it alone into the collection's corpus — no Cellar
    request (app/acquire/eurlex_dump.py). The languages are the collection's
    held ones the dump holds; the dump is `EURLEX_DATADUMP_DIR` unless --dump.
    `--carry-from`: then an earlier corpus's units the dump did not give are
    linked in without their notice (RULE 1), in the base or the history
    slice. Resumable: a landed unit is never written again. SIGTERM or
    SIGINT: the build stops at its next chunk boundary, what it built landed
    and its chunks recorded, the stamp unwritten, exit 130; the next run
    resumes after the chunks done (invariant 2; review 2026-11-21, Q7)."""
    import signal
    import threading
    from app.acquire import datadump, eurlex_dump
    from app import collections as collections_mod
    c = collections_mod.by_name(a.collection)
    if c is None or c.plugin != "eurlex":
        raise SystemExit(f"{a.collection}: not a held eurlex collection")
    version = getattr(getattr(c.codex, "parser", None), "version", None)
    if version is not None and int(version) < 4:
        raise SystemExit(f"{a.collection}: its Codex names parser {version}, which reads a unit's "
                         f"notice; a unit of the dump holds none. Re-create it on parser 4 (A1c)")
    dump = Path(a.dump) if a.dump else Path(os.environ.get(datadump.ENV, "").strip() or ".")
    if not a.dump and not os.environ.get(datadump.ENV, "").strip():
        raise SystemExit(f"no dump: set {datadump.ENV} or pass --dump")
    say = lambda m: print(m, file=sys.stderr, flush=True)   # noqa: E731
    langs = [x.strip() for x in a.languages.split(",") if x.strip()] if a.languages else None
    if langs is None:
        from app.acquire import cellar
        langs = cellar.held_languages(c)
    corpus = Path(c.corpus_dir)
    stop = threading.Event()
    before = {sig: signal.signal(sig, lambda *_: stop.set()) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        built = eurlex_dump.build(dump, corpus, langs, log=say, stop=stop.is_set)
    except eurlex_dump.BuildRunning as e:
        say(f"[eurlex-dump] {e}")
        return 3                            # deferred: another build of the corpus holds it
    except eurlex_dump.Stopped as e:
        say(f"[eurlex-dump] {e}")
        return 130
    finally:
        for sig, handler in before.items():
            signal.signal(sig, handler)
    out: dict = {"built": {l: dict(n) for l, n in built.items()}}
    if a.carry_from:
        out["carried"] = dict(eurlex_dump.carry(Path(a.carry_from), corpus, log=say))
    _print(out)
    return 0


def cmd_dev_retire_superseded(a) -> int:
    """`louise dev retire-superseded <collection> [--yes]`: a unit held under
    two ids keeps the one it has now; the other rows are retired from every
    index and tombstoned (app/hold/identity.py; 2026-11-21, EUR-Lex5's
    37,695). A dry run without --yes; with it, the collection's write lock."""
    from app.hold import identity
    name, _ = col.resolve(a.root, a.collection, exact=True)
    if a.yes:
        _take_write_lock(a.root, name, "louise dev retire-superseded", exit_code=2)
    say = lambda m: print(m, file=sys.stderr)              # noqa: E731
    _print({"retire_superseded": identity.retire_superseded(a.root, name, apply_it=a.yes, log=say)})
    return 0
def cmd_dev_cpu_reference_legacy(a) -> int:
    """`louise dev cpu-reference-legacy` (operator, 2026-11-22: "The CPU
    reference is per model, not per collection"): what each collection kept
    under its own state before the node's store (2026-11-06), held to the
    store RAGE resolves from (app/rage/reference.py `legacy`). Read-only:
    such a copy names no inputs, so it is never filed under a key. Exit 1
    when a copy is one the store does not hold (`unproven`: that encoder's
    next new run is not gated until `hold embedder cpu-reference` makes it
    for the node) or holds otherwise (`differs`), 0 otherwise."""
    from app.hold import collection as col
    from app.rage import reference as rage_reference
    rows = [rage_reference.legacy(a.root, name, codex)
            for name, codex in col._held(a.root) if codex.space is not None]
    rows = [r for r in rows if r["identical"] or r["differs"] or r["unproven"] or r["refused"]]
    _print({"collections": rows, "identical": sum(r["identical"] for r in rows),
            "unproven": sum(len(r["unproven"]) for r in rows),
            "differs": sum(len(r["differs"]) for r in rows)})
    return 1 if any(r["unproven"] or r["differs"] for r in rows) else 0


def cmd_dev_rederive(a) -> int:
    """`louise dev rederive <collection> [--yes] [--again]`: every document's
    derived marks reset, so the worker parses each again at the collection's
    parser and writes its validity, catalogue and text-index rows again
    (app/hold/carry.py `rederive`; the A1c repair where no source snapshot is
    left, 2026-11-19). A dry run without --yes; its vectors are kept."""
    from app.hold import carry as carry_mod
    say = lambda m: print(m, file=sys.stderr)              # noqa: E731
    if getattr(a, "release", False):
        # `--first`'s hold lifted: the held rows back in every stage's selection
        if a.verify or a.again:
            print("louise dev rederive: --release takes no --verify or --again", file=sys.stderr)
            return 2
        keep = Path(a.ids).read_text(encoding="utf-8").splitlines() if a.ids else None
        _print({"release": carry_mod.release_first(a.root, a.collection, apply=a.yes, keep=keep, log=say)})
        return 0
    if getattr(a, "first", False) and not a.ids:
        print("louise dev rederive: --first holds every row but the ones --ids FILE lists; it takes --ids",
              file=sys.stderr)
        return 2
    if a.ids:
        # the documents a list names: a uid or a document's path a line (the
        # EUR-Lex units check's --list-included); their embedding too where
        # the collection holds no records
        if a.verify or a.again or a.every != 1 or a.limit is not None:
            print("louise dev rederive: --ids derives the listed documents again; it takes no --verify, "
                  "--again, --every or --limit", file=sys.stderr)
            return 2
        import signal
        import threading
        stop = threading.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stop.set())
        lines = Path(a.ids).read_text(encoding="utf-8").splitlines()
        out = carry_mod.rederive_listed(a.root, a.collection, lines, apply=a.yes, stop=stop, log=say,
                                        retry_errors=bool(getattr(a, "retry_errors", False)),
                                        first=bool(getattr(a, "first", False)))
        _print({"rederive": out})
        return 130 if stop.is_set() else 0
    if a.verify:
        # pubmed, wikidata: only what differs from what the worker would derive now
        import signal
        import threading
        from app.hold import derived_check
        stop = threading.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stop.set())
        out = derived_check.verify(a.root, a.collection, apply=a.yes, every=a.every, limit=a.limit,
                                   again=a.again, stop=stop, log=say)
        _print({"verify": out})
        return 130 if stop.is_set() else 0
    _print({"rederive": carry_mod.rederive(a.root, a.collection, apply=a.yes, again=a.again, log=say)})
    return 0


def cmd_dev_carry(a) -> int:
    """`louise dev carry <from> <to> [--copy] [--keep producer:<archive>] --yes`
    (07 §7.3; docs/notes/v5-migration.md G1, G2; amendment A1): the source's
    manifest, text index and vector table into a new collection with the same
    records, with both collections' write locks held. A dry run without --yes.
    Writes; never runs on its own."""
    from app.hold import carry as carry_mod
    from_name, _ = col.resolve(a.root, a.source, exact=True)
    to_name, _ = col.resolve(a.root, a.target, exact=True)
    producer = carry_mod.producer_of(a.keep) if a.keep else None
    if a.yes:
        # one writer per collection (07 §7.7), both of them, in name order
        for name in sorted({from_name, to_name}):
            _take_write_lock(a.root, name, "louise dev carry", exit_code=2)
    say = lambda m: print(m, file=sys.stderr)              # noqa: E731
    if getattr(a, "rechunked", False):
        return _dev_carry_rechunked(a, from_name, to_name, say)
    if getattr(a, "dry_run", False):
        raise CodexError("--dry-run is --rechunked's whole pass with nothing written; every other carry's "
                         "dry run is the command without --yes")
    if getattr(a, "predecessor_rows", False):
        _print({"predecessor_rows": carry_mod.keep_predecessor_rows(a.root, from_name, to_name,
                                                                    apply=a.yes, log=say)})
        return 0
    if getattr(a, "share_origin", False):
        # a carry finished before the carry shared the origin (Normattiva on
        # parser 10, NeuRIS5, 2026-11-15): the repair alone, idempotent
        _print({"share_origin": carry_mod.share_origin(a.root, from_name, to_name,
                                                       apply=a.yes, log=say)})
        return 0
    if getattr(a, "reconcile", False):
        # without --yes, the DRY RUN: the pass's own judgment counted, nothing
        # moved but the derived side table, kept for the run (2026-12-14)
        _print({"reconcile": carry_mod.reconcile(a.root, from_name, to_name, apply=a.yes, log=say)})
        return 0
    if getattr(a, "resign", False):
        if not a.yes:
            say(f"[carry] would re-sign {to_name}'s documents by its own discovery and prove "
                f"their chunks unchanged (A1d; --yes)")
            return 0
        _print({"resign": carry_mod.resign(a.root, from_name, to_name, log=say)})
        return 0
    recut = getattr(a, "recut", False)
    # --recut WITH --keep (2026-10-21, wikipedia's parser-5 switch: the cut, the
    # weights and the parser move at once): keeping only an archive's rows drops
    # every row that is not the archive's — a superset of what the recut drops
    # (rows NOT an archive's that the character cut shortened) — so the cut is
    # crossed and the recut pass has nothing left to do. Without --keep, --recut
    # stands alone, as before.
    if recut and getattr(a, "rebuilt", False) and not producer:
        raise CodexError("--recut with --rebuilt needs --keep producer:<archive>: on its own "
                         "it drops the rows the character cut shortened and keeps every other (A1e)")
    out = {"carry": carry_mod.carry(a.root, from_name, to_name, copy=a.copy,
                                    apply=a.yes, keep=producer,
                                    rebuilt=getattr(a, "rebuilt", False), recut=recut,
                                    resliced=getattr(a, "resliced", False),
                                    unembedded=getattr(a, "unembedded", False), log=say)}
    if recut and producer:
        say(f"[carry] the cut is crossed with --keep {a.keep}: only that archive's rows stay, "
            f"so no row the character cut shortened is left to recut (A1e)")
    elif recut:
        # the SOURCE's budget: the character cut its rows went through
        _, src_codex = col.resolve(a.root, from_name, exact=True)
        out["recut"] = carry_mod.recut(a.root, to_name, budget=src_codex.space.ctx * 4,
                                       apply=a.yes, log=say)
    if producer and a.yes:
        keep = carry_mod.keep_producer_scan if getattr(a, "scan", False) else carry_mod.keep_producer
        out["keep"] = keep(a.root, to_name, producer, log=say)
    elif producer:
        say(f"[carry] then: keep only {producer}'s vectors in {to_name} (--yes)")
    if a.yes:
        # THE ACKNOWLEDGEMENT OUTLIVES THE SOURCE (2026-11-08): a yellow
        # collection carried into another that pins the same terms text keeps
        # this peer's record of it, as a re-creation does (`carry_ack`) — read
        # peer-wide, the source's record lapsed with its forget
        from app.hold import recreate
        _, to_codex = col.resolve(a.root, to_name, exact=True)
        out["ack"] = recreate.carry_ack(a.root, from_name, to_name, to_codex)
        say(f"[carry] licence acknowledgement: {out['ack']}")
    _print(out)
    return 0


#: what `dev carry --rechunked` takes nothing else with: each is another carry
_NOT_WITH_RECHUNKED = ("keep", "rebuilt", "recut", "resliced", "unembedded", "reconcile", "resign", "scan",
                       "predecessor_rows", "share_origin")


def _dev_carry_rechunked(a, from_name: str, to_name: str, say) -> int:
    """`louise dev carry <from> <to> --rechunked [--dry-run | --yes]` (A1k,
    PROPOSED 2026-11-21; app/hold/rechunk.py): into a successor whose space
    differs only by its layers' chunker version. Without --yes, the refusals
    and the plan; with --dry-run, the whole pass — per language, the chunks
    carried, to embed and dropped — writing nothing; with --yes (both write
    locks, taken above), the manifest copied, the licence acknowledgement
    carried, then the re-key, resumable, SIGTERM at a window boundary (exit
    130). Always copies: the source keeps everything until its forget."""
    import signal
    import threading

    from app.hold import carry as carry_mod, rechunk, recreate
    others = [f"--{f.replace('_', '-')}" for f in _NOT_WITH_RECHUNKED if getattr(a, f, None)]
    if others:
        raise CodexError(f"--rechunked moves the layers' version alone: no {', '.join(others)} with it")
    if getattr(a, "dry_run", False) and a.yes:
        raise CodexError("--dry-run writes nothing and --yes writes: one or the other")
    window = int(getattr(a, "window", None) or rechunk.WINDOW)
    processes = getattr(a, "processes", None)
    if getattr(a, "dry_run", False):
        _print({"rechunked": rechunk.rekey(a.root, from_name, to_name, apply=False, window=window,
                                           processes=processes, log=say)})
        return 0
    if not a.yes:
        _print({"carry": carry_mod.carry(a.root, from_name, to_name, copy=True, rechunked=True, apply=False,
                                         log=say)})
        say("[carry] then the re-key writes every vector whose text the new version cuts again under its new "
            "id; `--dry-run` counts it per language, `--yes` does both (A1k)")
        return 0
    stop = threading.Event()
    before = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT)}
    for sig in before:
        signal.signal(sig, lambda *_: stop.set())
    try:
        out: dict = {"carry": carry_mod.carry(a.root, from_name, to_name, copy=True, rechunked=True,
                                              apply=True, log=say)}
        # the acknowledgement BEFORE the re-key, which uses the target's data (invariant 9)
        _, to_codex = col.resolve(a.root, to_name)
        out["ack"] = recreate.carry_ack(a.root, from_name, to_name, to_codex)
        say(f"[carry] licence acknowledgement: {out['ack']}")
        out["rechunked"] = rechunk.rekey(a.root, from_name, to_name, apply=True, window=window,
                                         processes=processes, stop=stop, log=say)
    finally:
        for sig, handler in before.items():
            signal.signal(sig, handler)
    _print(out)
    return 130 if stop.is_set() else 0


def cmd_dev_pin_run(a) -> int:
    """`louise dev pin-run <collection> [--run R] [--dry-run | --yes]`
    (app/hold/pin_run.py; München, 2026-11-17): an UNPUBLISHED collection
    whose dated-dump Codex names no run, given the Codex that names the run
    its records were read in — its snapshot frozen again over the same
    parts, re-signed, and what named the old id re-pointed. The plan without
    --yes, and always with --dry-run (refusals included); with --yes, under
    the collection's write lock. Refused (exit 2) for anything published or
    shared, and for a file naming the old id the pass does not know."""
    from app.hold import pin_run
    name, _ = col.resolve(a.root, a.collection, exact=True)

    def say(m: str) -> None:
        print(m, file=sys.stderr)
    if getattr(a, "dry_run", False) or not a.yes:
        under_way = pin_run.under_way(a.root, name)
        if under_way is not None:
            say(f"[pin-run] {name}: a pin to run {under_way['run']} is under way at step {under_way['step']} "
                f"({under_way['from'][:23]}… -> {under_way['to'][:23]}…); `--yes` finishes it; nothing written")
            _print({"under_way": under_way})
            return 0
        out = pin_run.plan(a.root, name, run=a.run)
        same = out["space_id"]["from"] == out["space_id"]["to"]
        removed = out["removed"]
        say(f"[pin-run] {name}: would pin run {out['run']} ({'; '.join(out['run_said_by'])}): "
            f"{out['from'][:23]}… -> {out['to'][:23]}…, space {'unchanged' if same else 'MOVED'}; "
            f"snapshot {out['snapshot']['id']} ({out['snapshot']['parts']:,} parts, "
            f"{out['snapshot']['records']:,} records, {out['snapshot']['bytes'] / 2**20:,.1f} MiB) written "
            f"again with origin_run beside the old until the swap ({out['snapshot']['bytes'] / 2**20:,.1f} MiB "
            f"more for a moment), re-signed; {len(out['naming'])} small file(s) naming the old id, each "
            f"known (swept in {out['swept_s']:.1f} s); removed: its sidecar, "
            f"{len(removed['attestations'])} attestation(s) of the old id"
            f"{', the note of an origin check that could not run' if removed['origin_attempt'] else ''}"
            f"{'; platform.toml quarantine_in_use_before re-keyed' if out['quarantine'] else ''}"
            f"{'; the hide lists of ' + ', '.join(out['hides']) + ' (users.toml) follow' if out['hides'] else ''}; "
            f"the run's files in the corpus: {len(out['dump']['held'])} held, {len(out['dump']['missing'])} "
            f"missing; nothing written (--yes does it)")
        _print({"plan": out})
        return 0
    _take_write_lock(a.root, name, "louise dev pin-run", exit_code=2)
    key = None
    try:
        from app.bundles import keys as node_keys
        key = node_keys.load_signing_key()
    except Exception as e:                              # noqa: BLE001 — an unsigned peer still works
        say(f"note: unsigned — {e}")
    _print({"pin_run": pin_run.apply(a.root, name, run=a.run, key=key, now=_utc_now(), log=say)})
    return 0


def cmd_embedder_run(a) -> int:
    """`hold embedder run --encoder URL [--api A] [--model M] [--query] [--pair]`
    (07 §7.3; docs/notes/v5-migration.md G5): the run the endpoint states now
    — its id and what it stands for (engine, weights, driver), verified
    against the id — as JSON, for writing a recipe's `space.encoder`."""
    import httpx

    from app import collections as collections_mod, run_check
    model = a.model or collections_mod.model_named_by(a.encoder)
    if not model:
        raise CodexError(f"--encoder {a.encoder} names no model (…/upstream/<model>): name "
                         f"it with --model (07 §7.8)")
    if a.query and a.pair:
        raise CodexError("--query and --pair: a query is one text in every space; a text "
                         "pair is a document's form (09 §9.3)")
    recipe = collections_mod.EmbedRecipe(url=a.encoder, api=check_api(a.api), model=model,
                                         dtype="f32", ctx=8192, query_model=model)
    try:
        stated = run_check.stated_run(recipe, query=a.query,
                                      probe_item=run_check.PAIR_PROBE if a.pair
                                      else run_check.PROBE)
    except CodexError:
        raise
    except (ConnectionError, httpx.TransportError) as e:
        print(f"louise: deferred: {a.encoder}: {e}", file=sys.stderr)
        return 3
    except Exception as e:                              # noqa: BLE001
        raise CodexError(f"{a.encoder}: {type(e).__name__}: {e}") from e
    _print({"run": stated.run_id, "engine": stated.engine, "weights": stated.weights,
            "driver": stated.driver})
    return 0


def cmd_embedder_tree_diff(a) -> int:
    """`hold embedder tree-diff BEFORE AFTER [--json]` (vega.md §12): the
    per-file lists two engine images are the digests of — read from VeGa
    (`<VEGA_URL>/vega/trees/<image>`) for a digest, from a JSON file
    otherwise — and what differs between them, path by path. Exit 0 when the
    two are the same list, 1 when they differ, 2 when one cannot be read."""
    from app import config
    from app.vega import trees
    try:
        before = trees.read(a.before, vega_url=config.VEGA_URL)
        after = trees.read(a.after, vega_url=config.VEGA_URL)
    except (OSError, ValueError) as e:
        print(f"louise: {e}", file=sys.stderr)
        return 2
    d = trees.diff(before, after)
    if a.as_json:
        _print(d)
    else:
        for line in trees.lines(d):
            print(line)
    return 0 if not (d["added"] or d["removed"] or d["changed"]) else 1


def cmd_node_release_oom(a) -> int:
    """`node release-oom --cause TEXT | --diagnostic TEXT` (07 §7.3): the
    worker's OOM hold lifted, naming which (app/oom_hold.py); its guard
    starts the worker within HOLD_POLL_S. Exit 2 where no hold is in force.
    With `--check NAME`: that collection's scheduled check, held after the
    kernel killed it for memory (app/scheduled_checks.py `release`); it runs
    again at the worker's next beat."""
    from app import oom_hold
    if getattr(a, "check", None):
        from app import collections as collections_mod, scheduled_checks
        try:
            out = scheduled_checks.release(collections_mod.louise_root() / "collections", a.check,
                                           cause=a.cause, diagnostic=a.diagnostic)
        except ValueError as e:
            print(f"louise node release-oom: {e}", file=sys.stderr)
            return 2
        if out is None:
            print(f"louise node release-oom: {a.check}: its scheduled check is not held for memory",
                  file=sys.stderr)
            return 2
        _print({"collection": a.check, "released": out["released"],
                "says": "its scheduled check runs again at the worker's next beat, admitted at the default "
                        "until it measures its own peak"})
        return 0
    try:
        out = oom_hold.release(cause=a.cause, diagnostic=a.diagnostic)
    except ValueError as e:
        print(f"louise node release-oom: {e}", file=sys.stderr)
        return 2
    _print({"released": out["released"].get("at"), **{k: out[k] for k in ("cause", "diagnostic") if k in out},
            "says": "the worker's guard starts it again within seconds"})
    return 0


def cmd_node_show(a) -> int:
    """`node show` (07 §7.3): state per collection, the current stage, the
    last round's cost, the overrides in force, the verbs running under the
    node. Read-only; creates nothing."""
    from app import node_show
    _print(node_show.show())
    return 0


def cmd_node_speech(a) -> int:
    """`node speech show`, `set` and `synthetic` (07 §7.3): the Ask page's
    voice — its models the node's, in platform.toml's `[speech]` (07 §7.8;
    app/voice.py, the one resolution). `set` is desired state written into
    the file; the page offers what it says at its next load."""
    from app import platform_config, voice
    from app.platform_config import SPEECH_KEYS
    if a.speech_verb == "synthetic":
        from app import synthetic_voice as sv
        try:
            if a.use is not None:
                _print(sv.use(a.lang, a.use))
            else:
                _print(sv.make(a.lang, candidates=a.candidates,
                               designs=a.designs.split(";") if a.designs else None, text=a.text, tag=a.tag,
                               log=lambda m: print(m, file=sys.stderr)))
            return 0
        except sv.Deferred as e:
            print(f"louise node speech synthetic: {e}", file=sys.stderr)
            return 3                                  # no room on the card now: a deferral (503)
        except (sv.SyntheticError, *voice.LOAD_ERRORS) as e:
            print(f"louise node speech synthetic: {e}", file=sys.stderr)
            return 2
    try:
        if a.speech_verb == "set":
            changes = {k: getattr(a, k) for k in SPEECH_KEYS if getattr(a, k) is not None}
            if not changes:
                print("louise node speech set: nothing to set — give --stt, --vad, --tts, --voice, --synthetic, --steps or --name "
                      "(an empty value removes one)", file=sys.stderr)
                return 2
            out = voice.write(platform_config.platform_path(), changes)
            shown = voice.show()
            out.update({k: shown[k] for k in ("server", "offered", "listed", "note", "listed_note")
                        if k in shown})
            _print(out)
            return 0
        _print(voice.show())
        return 0
    except voice.LOAD_ERRORS as e:
        print(f"louise node speech {a.speech_verb}: {e}", file=sys.stderr)
        return 2


def cmd_node_title(a) -> int:
    """`node title show|set|reset` (07 §7.3): the node's title — the label at
    the top left of every page, the browser tab's name and a saved PDF's
    header — in platform.toml `[node] title` (07 §7.8; app/site_title.py).
    Desired state written into the file; every page shows it at its next
    load. `reset` removes the key: "Project Louise" again."""
    from app import platform_config, site_title
    try:
        if a.title_verb == "show":
            _print({"title": site_title.title(), "default": site_title.DEFAULT,
                    "file": str(platform_config.platform_path())})
            return 0
        value = a.text if a.title_verb == "set" else None
        _print(site_title.write(platform_config.platform_path(), value))
        return 0
    except platform_config.schedule_mod.ScheduleError as e:
        print(f"louise node title {a.title_verb}: {e}", file=sys.stderr)
        return 2


def cmd_node_identity(a) -> int:
    """`node identity show|set|reset` (07 §7.3): the name this node declares
    to an origin that asks a client who it is — the User-Agent, NCBI's
    `tool` — in platform.toml `[node] fetch_identity` (07 §7.8;
    app/fetch_identity.py; operator, 2026-12-08). Unset, it is the node's
    peer id. In force at the next request, no restart (a torrent session's
    trackers: at its next start)."""
    from app import fetch_identity, platform_config
    try:
        if a.identity_verb == "show":
            shown, source = fetch_identity.resolved()
            _print({"identity": shown, "from": source, "user_agent": fetch_identity.user_agent(),
                    "peer_id": fetch_identity.peer_id(), "file": str(platform_config.platform_path())})
            return 0
        _print(fetch_identity.write(a.text if a.identity_verb == "set" else None))
        return 0
    except (ValueError, platform_config.schedule_mod.ScheduleError) as e:
        print(f"louise node identity {a.identity_verb}: {e}", file=sys.stderr)
        return 2


def cmd_node_pins(a) -> int:
    """`node pins` (07 §7.3): the models Louise holds pinned in LocalAI now,
    each with its holders and since when, those left pinned whose restore is
    failing, and the pin failures (app/model_pins.py's record,
    state/model-pins.json; München, 2026-11-09: it was readable only from
    the file). Read-only."""
    from app import model_pins
    _print(model_pins.status())
    return 0


def cmd_node_resident(a) -> int:
    """`node resident show` (07 §7.3): the models the worker preloads on
    the card for Ask — a trial (operator, 2026-11-08: "keep every model Ask
    uses resident on the card"; app/resident.py, the one resolution) —
    beside platform.toml's `[models] keep_ask_resident` and
    `preload_speech`, the node's mode, the budget the set is preloaded
    within (the line, the working margin measured over 6 h or its default),
    and each model's rank, loaded state, at-rest and largest sizes, place in the
    budget and why, and pin holders. Read-only."""
    from app import platform_config, resident
    try:
        _print(resident.show())
        return 0
    except (platform_config.schedule_mod.ScheduleError, OSError) as e:
        print(f"louise node resident show: {e}", file=sys.stderr)
        return 2


#: The web process `node start` runs beside the worker: the image's own
#: command (Dockerfile), so one node started either way serves the same app.
WEB_COMMAND = ("-m", "app.web_main", "app.api:app", "--host", "0.0.0.0")
WEB_STOP_WAIT_S = 30.0


def cmd_node_start(a) -> int:
    """`node start [--acquire-only | --seed-only] [--only worker|web]` (07
    §7.3): the daemon — the worker's rounds and the web interface — until
    stopped. A mode flag sets the node's mode as `node pause` does (it
    survives a restart, §7.8). `--only` runs one of the two, which is how a
    deployment with one container each runs them. Exit: the worker's —
    0 after `node stop`, 130 on a signal (§7.7)."""
    import subprocess
    from app import config, node_state
    if a.acquire_only or a.seed_only:
        state = "acquire-only" if a.acquire_only else "seed-only"
        node_state.set_worker_state(state, by=f"louise node start --{state}")
    web_argv = [sys.executable, *WEB_COMMAND, "--port", str(config.PORT)]
    if a.only == "web":
        os.execv(sys.executable, web_argv)
    web = subprocess.Popen(web_argv) if a.only is None else None
    try:
        from app import worker
        return worker.main()
    finally:
        if web is not None and web.poll() is None:
            web.terminate()
            try:
                web.wait(timeout=WEB_STOP_WAIT_S)
            except subprocess.TimeoutExpired:
                web.kill()
                web.wait()


def cmd_node_stop(a) -> int:
    """`node stop` (07 §7.3): asks the worker to finish its current units,
    commit and exit 0 — through the node's state, which every container of
    the node shares; it does not wait for the exit."""
    from app import node_state
    node_state.request_stop()
    _print({"node": "stopping", "store": str(node_state.path()),
            "says": "the worker finishes its current units, commits and exits 0"})
    return 0


def cmd_node_resume(a) -> int:
    from app import node_state
    if a.collection:
        names = node_state.set_paused(a.collection, False,
                                      by=f"louise node resume {a.collection} ({node_state.invoker()})")
        _print({"paused": sorted(names)})
        return 0
    # back to what the node's MODE runs (app/node_mode.py): everything in
    # embed mode, query mode's own run mode in query mode — where running
    # everything would start the embedders under the large chat model — and
    # everything in custom mode, where resume means what it always meant
    from app import node_mode
    mode = node_mode.current()
    state = node_mode.run_of(mode) or "running"
    node_state.set_worker_state(state, by=f"louise node resume ({mode} mode)")
    # the store written, said: the worker obeys the one it reads (its log
    # names it: "node mode … (read from …)"), and a command run with another
    # LOUISE_ROOT writes another (2026-10-23)
    _print({"node": state, "store": str(node_state.path())}
           | ({"mode": mode} if mode != node_mode.DEFAULT else {}))
    return 0


def cmd_node_mode(a) -> int:
    """`node mode [embed|query|custom]` (07 §7.3): the node's mode of use,
    read or switched. A switch sets the chat model, the run mode (not in
    custom mode, where it is the operator's own) and the network budget of
    the mode together (app/node_mode.py) and survives a restart. `chat`, the
    first word for query mode, is still taken."""
    from app import node_mode, node_state
    if a.mode:
        got = node_mode.switch(a.mode, by=f"louise node mode {a.mode} ({node_state.invoker()})")
        _print({**node_mode.shown(), "before": got["before"], "run_before": got["run_before"],
                "changed": got["changed"], "store": str(node_state.path())})
        return 0
    _print({**node_mode.shown(), "store": str(node_state.path())})
    return 0


def cmd_node_freeze(a) -> int:
    """`node freeze <collection>` (07 §7.3; docs/notes/collection-freeze.md):
    the collection keeps the version it holds — nothing is fetched from its
    origin, its origin is not scanned, nothing is taken in from peers — and
    everything else runs on that version; shared, only its aligned parts are
    offered. A runtime override that survives a restart (07 §7.8). Exit 2
    for a name this node does not hold: a typo would freeze nothing and say
    it had."""
    from app import collections as collections_mod, node_state
    if not collections_mod.config_toml_path(a.collection).is_file():
        print(f"louise node freeze: no collection {a.collection!r} is held here "
              f"({collections_mod.config_toml_path(a.collection)} does not exist)", file=sys.stderr)
        return 2
    names = node_state.set_frozen(a.collection, True,
                                  by=f"louise node freeze {a.collection} ({node_state.invoker()})")
    _print({"frozen": sorted(names), "store": str(node_state.path()),
            "says": f"{a.collection} keeps the version it holds: nothing is fetched or taken in; "
                    f"it is parsed, indexed, embedded here and searched as it is"})
    return 0


def cmd_node_unfreeze(a) -> int:
    """`node unfreeze <collection>`: everything resumes and catches up — the
    worker asks a fetch and a scan, the newer snapshot and its members follow."""
    from app import node_state
    names = node_state.set_frozen(a.collection, False,
                                  by=f"louise node unfreeze {a.collection} ({node_state.invoker()})")
    _print({"frozen": sorted(names), "store": str(node_state.path())})
    return 0


def cmd_node_checkpoint(a) -> int:
    """`node checkpoint save|beat|run|status|restore|close|watch` (07 §7.3;
    operator, 2026-11-07: "when the limit of usage approaches, and you are
    going to be frozen for more than 2 hours, put all the developments on
    hold and resume the last working state before freezing"). The record
    and its rules are app/working_state.py; the host's half is
    deploy/watchdog/. Exit 2 refused, 3 another checkpoint command holds the
    record; `watch` also 10 (restored) and 11 (expired, dry run); `run` the
    step's own."""
    from app import node_state, working_state as ws
    verb = a.checkpoint_verb
    try:
        if verb == "save":
            rec = ws.save(note=a.note or "", units=a.dev_unit or [], replace=a.replace,
                          by=f"louise node checkpoint save ({node_state.invoker()})")
            _print({"checkpoint": "open", "file": str(ws.path()), "saved_at": ws.iso(rec["saved_at"]),
                    "deadline": ws.iso(ws.deadline(rec)), "dev_units": rec["dev_units"],
                    "state": rec["state"], "note": rec["note"],
                    "says": "beat at least every hour (`louise node checkpoint beat`); no beat for 2 h "
                            "and the watchdog restores this state and stops the dev units"})
            return 0
        if verb == "beat":
            for_s = ws.parse_duration(a.for_) if a.for_ is not None else None
            until = ws.parse_when(a.hold_until) if a.hold_until is not None else None
            rec = ws.beat(for_s=for_s, until=until, units=a.dev_unit or [], pids=a.dev_pid or [])
            out = {"checkpoint": rec["status"], "last_beat": ws.iso(rec["last_beat"]),
                   "hold_until": ws.iso(rec.get("hold_until")),
                   "deadline": ws.iso(ws.deadline(rec)), "dev_units": rec["dev_units"],
                   "dev_processes": [{"pid": e["pid"], "cmdline": " ".join(e["cmdline"])[:200]}
                                     for e in rec.get("dev_processes") or []]}
            if rec["capped"]:
                out["says"] = f"capped: an unattended step is declared for {ws.span(ws.MAX_HOLD_S)} at most"
            _print(out)
            return 0
        if verb == "run":
            cmd = list(a.command or [])
            return ws.run(cmd[1:] if cmd[:1] == ["--"] else cmd, note=a.note or "")
        if verb == "status":
            st = ws.status()
            if a.json:
                _print(st)
            else:
                print("\n".join(ws.lines(st)))
            return 0
        if verb == "restore":
            got = ws.restore(by=a.by or f"louise node checkpoint restore ({node_state.invoker()})",
                             dry_run=a.dry_run)
            _print(got if got is not None else
                   {"restored": None, "says": "no checkpoint is open: nothing to restore"})
            return 1 if got is not None and got.get("failed") else 0
        if verb == "close":
            rec = ws.close(by=f"louise node checkpoint close ({node_state.invoker()})")
            _print({"closed": None, "says": "no checkpoint is open: nothing to close"} if rec is None else
                   {"closed": ws.iso(rec["closed_at"]), "dev_units": rec["dev_units"],
                    "says": "the current state is the working state; the dev units are not stopped "
                            "by this" if rec["dev_units"] else "the current state is the working state"})
            return 0
        # watch: the units on stdout one a line, or the whole answer as JSON
        code, out = ws.watch(after_s=ws.parse_duration(a.after), dry_run=a.dry_run)
        if a.json:
            _print(out)
        else:
            for unit in out["units"]:
                print(unit)
            print(f"louise node checkpoint watch: {out['says']}", file=sys.stderr)
        return code
    except ws.Refused as e:
        print(f"louise node checkpoint {verb}: {e}", file=sys.stderr)
        return 2
    except ws.Busy as e:
        print(f"louise node checkpoint {verb}: deferred: {e}", file=sys.stderr)
        return 3


#: 07 §7.3 writes `share <collection>`: the collection stands where a verb would
_SHARE_VERBS = ("collection", "serve", "fetch", "contribute", "attest", "peers", "-h", "--help", "offer")


def cmd_share(a) -> int:
    """`share <collection> [--stop]` (07 §7.3; 04 §4.3): the desired state —
    `share = true` (or false) in the collection's file — which the worker
    serves at its next beat (app/share/seeder.py). A `hold` command never
    opens a port (07 §7.4), and neither does this one. `--slices` and
    `--kinds` narrow what is served: `share_slices` and `share_kinds` in the
    same file (07 §7.8), comma-separated; `all` lifts a narrowing. A
    whole-collection member — terms, validation, the slicing map, calibration, seals — is
    always served (app/share/seeder.py `serves`)."""
    import re
    from app.hold import deposit
    name, codex = col.resolve(a.root, a.collection)
    if codex.privacy != "public":
        raise CodexError(f"{name!r} is {codex.privacy}: only a public collection is "
                         f"shared (04 §4.4)")
    path = deposit.held_file(a.root, name)
    if not path.is_file():
        raise CodexError(f"{name!r} is not held: no {path}")
    text = path.read_text(encoding="utf-8")
    want = "share = false" if a.stop else "share = true"
    if re.search(r"^share\s*=", text, flags=re.M):
        text = re.sub(r"^share\s*=.*$", want, text, count=1, flags=re.M)
    else:
        head, sep, tail = text.partition("\n[")
        text = head.rstrip("\n") + "\n" + want + "\n" + (sep + tail if sep else "")
    from app import collections as collections_mod
    narrowed = {}
    for flag, key in ((a.slices, "share_slices"), (a.kinds, "share_kinds")):
        if flag is None:
            continue
        values = [v.strip() for v in flag.split(",") if v.strip()]
        if key == "share_kinds":
            bad = [v for v in values if v not in collections_mod.SHARE_KINDS and v != "all"]
            if bad:
                raise CodexError(f"--kinds names {bad}; the member kinds are "
                                 f"{', '.join(collections_mod.SHARE_KINDS)} (02 §2.6)")
        elif values != ["all"]:
            # A SLICE BY ITS NAME, as the snapshot lists it: `--slices la`
            # matched no member (`records-lang=la`) and served no part at all,
            # silently (2026-10-12)
            from app.share import seeder as seeder_mod
            snap = seeder_mod.current_snapshot(col.shard_dir_of(a.root, name))
            known = sorted({s.slice for s in snap.shards}) if snap is not None else None
            bad = [v for v in values if known is not None and v not in known]
            if bad:
                hint = [k for k in known if any(k.endswith("=" + b) for b in bad)]
                raise CodexError(f"--slices names {bad}, which the snapshot does not list; a slice "
                                 f"is named as it is listed, e.g. {hint or known[:3]}")
        line = None if values == ["all"] else f"{key} = [" + ", ".join(json.dumps(v) for v in values) + "]"
        narrowed[key] = None if line is None else values
        if re.search(rf"^{key}\s*=", text, flags=re.M):
            text = re.sub(rf"^{key}\s*=.*\n?", "" if line is None else line + "\n", text,
                          count=1, flags=re.M)
        elif line is not None:
            text = re.sub(r"^share\s*=.*$", lambda m: m.group(0) + "\n" + line, text,
                          count=1, flags=re.M)
    tmp = path.with_suffix(".toml.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    _print({"collection": name, "share": not a.stop, "file": str(path),
            **narrowed,
            "note": "the worker serves and announces it at its next beat; "
                    "`hold collection show` names the state it publishes"})
    return 0


def _check_slices(out: dict, slices) -> None:
    """A SLICE BY ITS NAME, as the snapshot just pulled lists it (07 §7.8):
    `--slice la` matched no member and fetched no part (2026-10-12). Shared
    by `share fetch` and the Library's take (app/jobs.py)."""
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


def cmd_share_fetch(a) -> int:
    """`share fetch <collection>` (07 §7.3; 04 §4.2, §4.3): the peers that
    hold it found, its Codex chain and snapshot chain pulled and verified,
    the collection held — codex.json and snapshots/*, the
    pre-acknowledgement set — and the slices and kinds asked for written
    into its file; the worker fetches the members at its next beat, or
    `--here` does, in this process, for a node whose worker is not
    running."""
    from app.share import fetch as fetch_mod
    locked = False
    try:                                   # held here already: a name or a prefix resolves (07 §7.6)
        name, codex = col.resolve(a.root, a.collection)
        ref = codex.collection_id
        _take_write_lock(a.root, name, "share fetch")
        locked = True
    except (CodexError, FileNotFoundError, OSError):
        ref = a.collection if a.collection.startswith("sha256:") else "sha256:" + a.collection
    session = None
    if getattr(a, "dht", False):
        from app.acquire import transport_torrent as _tt
        session = _tt.get_session()
    slices = "all" if a.slice is None else tuple(a.slice)
    kinds = tuple(k for k in (a.kinds or "records").split(",") if k)
    encoder_keys = {"api": check_api(getattr(a, "api", None)),
                    "embed_model": getattr(a, "embed_model", None),
                    "query_model": getattr(a, "query_model", None)}
    if a.encoder:          # refused before anything is pulled (07 §7.8, amended 2026-10-09)
        model_keys(a.encoder, embed_model=encoder_keys["embed_model"],
                   query_model=encoder_keys["query_model"])
    out = fetch_mod.fetch(a.root, ref, snapshot_id=a.snapshot, from_address=getattr(a, "from_", None),
                          encoder=a.encoder, encoder_keys=encoder_keys, name=a.name, session=session,
                          embed=check_embed_mode(getattr(a, "embed", None)),
                          log=lambda m: print(m, file=sys.stderr))
    _check_slices(out, slices)
    out["selection"] = _set_held_selection(out["file"], slices, kinds)
    if a.here:
        if not locked:
            _take_write_lock(a.root, out["name"], "share fetch --here")
        out["members"] = _fetch_members_here(a.root, out["name"], slices=out["selection"]["slices"],
                                             kinds=out["selection"]["kinds"], session=session)
        out["note"] = "the members fetched here; `hold collection show` lists the holdings"
    else:
        out["note"] = ("the worker fetches the members the file asks for at its next beat; "
                       "`hold collection show` lists the holdings")
    _print(out)
    return 0


def _fetch_members_here(root, name: str, *, slices, kinds, session=None) -> dict:
    """`share fetch --here`: the members in this process, on this process's
    session and budget (07 §7.7: the one writer — the caller holds the lock)."""
    import sqlite3
    import time
    from app import collections as collections_mod, licensing
    from app.acquire import transport_torrent as _tt
    from app.share import transport
    root = Path(root)
    codex = col.read(root, name)
    c = collections_mod.by_name(name) if root.resolve() == (collections_mod.louise_root() / "collections").resolve() else None
    if c is not None:
        ack_missing = licensing.state_for(c) == licensing.MISSING
    else:
        state = root / name / "state"
        ack_missing = codex.license.cls != "green" and collections_mod._codex_ack(codex, state) is None
    manifest = root / name / "state" / "manifest.sqlite"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(manifest, isolation_level=None)
    con.row_factory = sqlite3.Row
    try:
        from app import db
        db.wal(con)            # invariant 6: the first opener of a fresh manifest decides its mode
        with peers_connection() as node_con:
            hints = transport.hints_for(node_con, codex.collection_id, now=time.time())
        return transport.fetch_members(root, name, codex, slices=slices, kinds=tuple(kinds),
                                       ack_missing=ack_missing, session=session or _tt.get_session(),
                                       con=con, hints=hints, log=lambda m: print(m, file=sys.stderr))
    finally:
        con.close()


def peers_connection():
    from contextlib import closing
    from app.share import peers
    return closing(peers.connect())


def _whole_quota() -> None:
    """An operator's pass over a collection's parts takes the whole CPU
    quota, as `hold records build` does (config.build_parse_processes): the
    worker keeps quota − 1 because its main thread runs the rounds and the
    API, a command has nothing else to run (docs/notes/multicore-audit.md)."""
    from app import config
    if config.BUILD_WHOLE_QUOTA:
        config.PARSE_PROCESSES = config.build_parse_processes()
        # a child retires after PARSE_TASKS_PER_CHILD tasks (its caches grow
        # with what it parsed): 500 replaced every child of wikidata's build
        # every few seconds, each paying the spawn import; 20,000 kept the
        # same children for the run at +10–30 MB each per 5 min, records/s
        # +10 % (München, 2026-10-30). The worker's env sets its own.
        if not os.getenv("PARSE_TASKS_PER_CHILD"):
            config.PARSE_TASKS_PER_CHILD = max(int(config.PARSE_TASKS_PER_CHILD), CLI_TASKS_PER_CHILD)


#: an operator pass's children live this many tasks unless the env says otherwise
CLI_TASKS_PER_CHILD = 20_000


def cmd_share_attest(a) -> int:
    """`share attest <collection> [--checks …]` (07 §7.3; 04 §4.2): `hold
    check` with the named checks and a fresh seed, then every attestation
    it wrote published as an `attestation` event for the worker's beat to
    forward — once each; an attestation published before is never
    republished. Exit 0 when nothing failed, 1 when a check did.
    `--republish`: no check; this key's held attestations that no event of
    this peer ever carried are published now (added 2026-10-19: a peer that
    joined after the node's checks could not contribute until the node's
    operator published them by hand)."""
    from app import identity
    from app.bundles import keys as node_keys
    from app.share import attest as attest_mod, peers
    try:
        key = node_keys.load_signing_key()
        own_key = identity.own()
    except Exception as e:   # noqa: BLE001 — a peer with no key attests nothing (07 §7.8)
        raise CodexError(f"share attest publishes signed events and this peer has no key: "
                         f"{e}") from None
    if getattr(a, "republish", False):
        name, codex = col.resolve(a.root, a.collection)
        with _closing(peers.connect()) as con:
            ids = attest_mod.own_unpublished(a.root, name, codex, own_key=own_key, con=con)
            out = attest_mod.publish(a.root, name, codex, ids, key=key, own_key=own_key, con=con,
                                     log=lambda m: print(m, file=sys.stderr))
        _print({"republish": True, "held_by_this_key_unpublished": len(ids), **out,
                "note": "the worker forwards the events to every neighbour at its next beat"})
        return 0
    _whole_quota()
    name, codex, snapshot, seed, report = run_check(a)
    with _closing(peers.connect()) as con:
        out = attest_mod.publish(a.root, name, codex, list(report.attestations.values()),
                                 key=key, own_key=own_key, con=con,
                                 log=lambda m: print(m, file=sys.stderr))
    _print({"check": report.to_json(), "seed": seed.hex(), **out,
            "note": "the worker forwards the events to every neighbour at its next beat"})
    return 0 if report.ok else 1


def _serves_here(root, name: str, node_con) -> bool:
    """Whether a bundle this peer accepts can be fetched from it (04 §4.2:
    announcing what you do not serve would be a lie): `share = true` in the
    collection's file, and a node mode that seeds (07 §7.8). The Perugia
    peer announced bundles under `share = false`, and the node waited two
    minutes on each (2026-10-19)."""
    from app import node_state
    try:
        with open(_held_file(root, name), "rb") as f:
            share = bool(tomllib.load(f).get("share", False))
    except (OSError, ValueError, CodexError):
        share = False
    try:
        seeds = node_state.runs(node_state.worker_state(node_con), node_state.SEED)
    except Exception:   # noqa: BLE001 — no state: the mode is unknown, and an unknown mode runs nothing
        seeds = False
    return share and seeds


def _lease_holder(command: str) -> str:
    from app import encoder_use
    return encoder_use.holder(command)


def _leasing(embed, recipe, *, holder: str):
    from app import encoder_use
    return encoder_use.leasing(embed, recipe, holder=holder)


def _release_lease(holder: str) -> None:
    from app import encoder_use
    encoder_use.release(holder)


def _embedding_callables(root, name: str, codex, *, stop, holder: str | None = None):
    """What `share contribute` embeds with (03 §3.3; app/encoder_use.py):
    the collection's own encoder through its recipe and, for a collection
    gated per answer, the guard that stands between a batch's answers and
    its write. Raises `embedder.GateDeferred` when the encoder is not there
    to ask. `holder` names the encoder lease the batches renew."""
    from app import encoder_use
    recipe = _recipe_for(codex, name)
    return encoder_use.callables(codex, recipe, root=root, name=name, stop=stop,
                                 holder=holder or _lease_holder("embed"),
                                 log=lambda m: print(m, file=sys.stderr))


def cmd_share_contribute(a) -> int:
    """`share contribute [<collection>] [--once] [--interval S]` (07 §7.3;
    04 §4.5): for the collection named, or every public one held here, the
    shards this peer leads — built, bundled, passed through its own ladder
    and announced (app/share/contribute.py). `--once` runs one pass and
    exits; otherwise the pass repeats every interval until a signal, which
    finishes the batch in flight and exits 130 (07 §7.7). Exit 2 when a
    precondition stands in the way, 3 when the encoder is not there."""
    import json
    import threading
    from app import collections as collections_mod, config, copy_state, embeddings, identity, \
        licensing
    from app.bundles import keys as node_keys
    from app.hold import embedder as emb, records as rec
    from app.share import contribute as contrib, coverage as cov, peers
    if a.collection:
        refs = [a.collection]
    else:
        node_root = (collections_mod.louise_root() / "collections").resolve()
        if Path(a.root).resolve() != node_root:
            raise CodexError("share contribute without a collection takes the node's own root; "
                             "name a collection here")
        refs = [c.name for c in collections_mod.load_all()
                if getattr(c, "codex", None) is not None and c.codex.privacy == "public"]
    try:
        key = node_keys.load_signing_key()
        own_key = identity.own()
    except Exception as e:   # noqa: BLE001
        raise CodexError(f"share contribute signs bundles and this peer has no key: {e}") from None
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, lambda *_a: stop.set())
        except (ValueError, OSError):                # not the main thread
            pass
    locked: set[str] = set()
    holder = _lease_holder("share contribute")

    def one_pass() -> dict:
        results: dict[str, object] = {}
        for ref in refs:
            name, codex = col.resolve(a.root, ref)
            if codex.privacy != "public":
                results[name] = {"skipped": f"{codex.privacy}: bundles of it leave for nobody (04 §4.4)"}
                continue
            if name not in locked:
                _take_write_lock(a.root, name, "share contribute")
                locked.add(name)
            local = rec.local_collection(a.root, name, codex)
            # invariant 9: embedding is a use, and a bundle is an exchange.
            # `vectors build` asks; this wrapper of it did not, which left
            # the gate to quarantine — and quarantine only reports on a node
            # that does not enforce it (found retiring app/cli.py, whose
            # `contribute` asked: 2026-10-08)
            licensing.require_ack(local, use="its text is embedded and shared as bundles")
            copy_state.require_in_use(a.root, name, codex, local, use="contributing vectors for it")
            embed, before_write = _embedding_callables(a.root, name, codex, stop=stop, holder=holder)
            now = __import__("time").time()
            with _closing(peers.connect()) as node_con:
                live = cov.live_peers(codex, node_con, now=now, own_key=own_key,
                                      own_benchmarks=cov.own_benchmarks(a.root, name, codex, own_key))
                from app import db as _db
                with _closing(_db.connect(local)) as mcon:
                    results[name] = contrib.once(
                        a.root, name, codex, key=key, own_key=own_key, embed=embed,
                        vectors_for=lambda ids: embeddings.vectors_by_chunk_id(ids, collection=local),
                        held_books=lambda ids: embeddings.books_with_vectors(ids, collection=local),
                        write=lambda rows: embeddings.upsert_chunks(rows, collection=local,
                                                                    dtype=codex.space.dtype),
                        live=live, con=mcon, node_con=node_con, now=now, stop=stop,
                        log=lambda m: print(m, file=sys.stderr), batch=config.EMBED_SLICE_CHUNKS,
                        before_write=before_write, serving=_serves_here(a.root, name, node_con))
            if stop.is_set():
                break
        return results

    try:
        if a.once:
            _print(one_pass())
            # 07 §7.7: a signal finishes the unit and exits 130 — `--once`
            # returned 0 after SIGTERM (Perugia, 2026-10-19)
            return 130 if stop.is_set() else 0
        while not stop.is_set():
            out = one_pass()
            print(json.dumps(out, sort_keys=True), file=sys.stderr)
            if stop.is_set():
                break
            stop.wait(max(1.0, float(a.interval)))
        return 130
    except emb.GateDeferred as e:
        print(f"louise: deferred: {e}", file=sys.stderr)
        return 3
    finally:
        _release_lease(holder)


# ---- ask (07 §7.3; 05) ----------------------------------------------------------------

def cmd_ask_search(a) -> int:
    """`ask search <query>`: 05 §5.4's `louise_search`, printed."""
    from app.ask import results
    filters = None
    if a.filter:
        filters = {}
        for item in a.filter:
            field, _, value = item.partition("=")
            if not field or not value:
                raise CodexError(f"--filter takes <facet>=<value>, got {item!r}")
            filters[field] = {"not": value[1:]} if value.startswith("!") else value
    out = results.search(" ".join(a.query), collections=a.collections or None, space=a.space, filters=filters,
                         limit=a.limit, rerank_depth=a.rerank_depth, as_of=a.as_of, freshness=a.freshness,
                         translate=a.translate, all_languages=a.all_languages, root=getattr(a, "root", None),
                         history=bool(getattr(a, "history", False)), kind=getattr(a, "kind", "auto"))
    _print(out)
    return 0


def cmd_ask_facets(a) -> int:
    from app.ask import facets
    _print(facets.listing(a.collection, a.field, a.under, root=a.root))
    return 0


def cmd_ask_lookup(a) -> int:
    from app.ask import lookup
    _print(lookup.lookup(a.id))
    return 0


def cmd_ask_traverse(a) -> int:
    from app.ask import traverse
    _print(traverse.traverse(a.id, relation=a.relation, depth=a.depth, collection=a.collection, root=a.root,
                             resolve_in=a.resolve_in))
    return 0


def cmd_ask_serve(a) -> int:
    """`ask serve`: the three tools of 05 §5.4 over MCP on stdio; needs
    nothing but what is held (07 §7.3)."""
    from app.ask import mcp
    return mcp.serve_stdio()


def cmd_ask_pdf(a) -> int:
    """`ask pdf <question>` (07 §7.3; operator, 2026-11-11: the PDF
    "available through the other interfaces too"): Louise answers, as `ask
    chat`, and the answer with every reference and its original source's
    link is written as a PDF (app/ask_pdf.py) — `--out`, else the name the
    Ask page gives it, in the current directory. Needs CHAT_URL."""
    from pathlib import Path
    from app import ask_pdf
    from app.ask import chat
    question = " ".join(a.question)
    out = chat.ask(question, collections=a.collections or None, answer_lang=a.answer_lang, passages=True)
    doc = ask_pdf.from_chat(question, out, paper=a.paper, collections=a.collections or None)
    try:
        name, data = ask_pdf.make(doc, base_url=ask_pdf.node_base())
    except (ask_pdf.Busy, ask_pdf.Unavailable) as e:
        print(f"louise ask pdf: {e}", file=sys.stderr)
        return 3
    path = Path(a.out) if a.out else Path(name)
    path.write_bytes(data)
    _print({"file": str(path), "bytes": len(data), "references": len(doc.references),
            "cited": out.get("cited") or [], "paper": a.paper})
    return 0


def cmd_ask_chat(a) -> int:
    """`ask chat <question>`: the chat model with the three tools of 05
    §5.4; needs CHAT_URL (07 §7.8). The answer, then every tool call made
    on stderr; `--json` prints the whole object, results included."""
    from app.ask import chat
    out = chat.ask(" ".join(a.question), collections=a.collections or None)
    if a.json:
        _print(out)
        return 0
    print(out["answer"])
    for c in out.get("cited") or []:
        # what each [n] of the answer is (05 §5.4, amended 2026-11-03)
        print(f"[{c['n']}] {c['uid']} — {c.get('title') or ''}" if "n" in c else f"[{c['id']}]")
    for t in out["turns"]:
        line = f"[{t.get('by', 'model')} {t['tool']} {json.dumps(t['arguments'], ensure_ascii=False)}]"
        if t.get("error"):
            line += f" refused: {t['error']}"
        print(line, file=sys.stderr)
    if out.get("exhausted"):
        print(f"[{out['rounds']} rounds: the model was asked to answer with what it had]", file=sys.stderr)
    return 0


def _collections_root(a) -> Path:
    from app import collections as collections_mod
    root = getattr(a, "root", None)
    return Path(root) if root else collections_mod.louise_root() / "collections"


def cmd_collection_certify(a) -> int:
    """`hold collection certify <collection> <snapshot>` (07 §7.3): the
    certifier's signature into the sidecar and the pointer of 09 §9.11
    written for `share` to publish; refused when this peer's key is not
    the Codex's `certifier.key`."""
    import time
    from app.bundles import keys as node_keys
    from app.hold import certify
    root = _collections_root(a)
    name, codex = col.resolve(root, a.collection, exact=True)
    out = certify.certify(root, name, codex, a.snapshot, node_keys.load_signing_key(), now=time.time())
    _print(out)
    return 0


def cmd_key_create(a) -> int:
    """`hold key create`: this peer's key at NODE_KEY_PATH, once (07 §7.3)."""
    from app.hold import node_key
    _print({"key": node_key.create()})
    return 0


def cmd_key_trust(a) -> int:
    """`hold key trust <key> [--deny | --remove | --restore]` over
    `state/trust.json` (09 §9.8)."""
    from app.hold import node_key
    _print(node_key.trust(a.key, deny=a.deny, remove=a.remove, restore=a.restore,
                          root=_collections_root(a).parent))
    return 0


def cmd_key_show(a) -> int:
    """`hold key show`: this peer's public key and the trust list with each
    key's state."""
    from app.hold import node_key
    _print(node_key.show(_collections_root(a).parent))
    return 0


def cmd_key_anchor(a) -> int:
    """`hold key anchor <collection>`: fetch the certifier's anchor document
    now and judge the key against it (03 §3.7; 09 §9.11). Exit 0 anchored
    or stale, 2 mismatch, 3 when nothing could be fetched and nothing is
    held."""
    import time
    from app.hold import anchor
    root = _collections_root(a)
    name, codex = col.resolve(root, a.collection, exact=True)
    if codex.publication != "certified" or codex.certifier is None:
        raise CodexError(f"{name}: an open collection has no anchor (02 §2.8)")
    st = anchor.refresh(root, name, codex, now=time.time(), log=lambda m: print(m, file=sys.stderr))
    _print({"collection_id": codex.collection_id, "certifier": codex.certifier.key,
            "anchor": codex.certifier.anchor, **st})
    return {"anchored": 0, "stale": 0, "mismatch": 2}.get(st["state"], 3)


def cmd_share_offer(a) -> int:
    """`share offer` (07 §7.3; 04 §4.2): the collections neighbours announce
    that this node does not hold — the catalogue minus what is held — with
    who serves each; `share fetch` takes one. The Library's "Offered by
    peers" reads the same function (app/share/offer.py)."""
    from app.share import offer
    _print({"offered": offer.offered_for_node(),
            "note": "`share fetch <collection id> [--slice …] [--kinds …] [--encoder URL]` takes one; "
                    "nothing is fetched that was not chosen"})
    return 0


def cmd_share_peers(a) -> int:
    """`share peers add <address> [--key]` writes the bootstrap of 04 §4.2
    into platform.toml's `[peers]` (07 §7.8) — desired state, in the file;
    the worker sends its next digest there. `share peers show` lists the
    peer list and every peer heard from, with what its last digest says it
    holds."""
    from app import platform_config
    from app.share import peers
    if a.peers_verb == "add":
        out = peers.add_to_peer_list(platform_config.platform_path(), a.address, key=a.key)
        out["note"] = ("the worker sends its digest there at its next beat; the peer is a "
                       "neighbour once its own digest arrives")
        _print(out)
        return 0
    _print(peers.with_connection(peers.show, now=peers.now()))
    return 0


def cmd_show(a) -> int:
    out = col.show(a.root, a.codex_id)
    name, codex = col.resolve(a.root, a.codex_id)
    # 09 §9.3: `state`, `reasons` and `origin_check`, where this object
    # carried `refused: string or null` until 2026-09-19
    out.pop("refused", None)
    out.update(_copy_state(a.root, name, codex).to_json())
    out.update(_show_shard(a.root, name))
    # 06 §6.1 (amended 2026-10-25): the origin's inconsistencies the last
    # parse of each document met, counted per code (`hold issues list`)
    out["issues"] = _issues_summary(a.root, name, codex)
    # 07 §7.3 (2026-11-07, one status): the copy's stages as `node show`
    # counts them and with what holds each — app/status.py, live and bounded
    out["status"] = _collection_status(a.root, name, codex)
    # 07 §7.8 (2026-11-07): what the encoder spends on, out of what is held —
    # the slice scope's own reading (`slice_scope.embed_view`), the one the
    # Library's card and grow dialog show
    out.update(_embed_choice(a.root, name))
    # the update by cadence, in plain words (app/hold/update.py; 2026-11-17):
    # "update 2026-11: fetching 7 of 11 languages, 41 of 62 GB"
    out["update"] = _update_state(a.root, name, codex)
    # the annotations cascade (app/hold/cascade.py; 2026-11-17): as a source,
    # "woke 2 annotations (snapshot 2026-11)"; as an annotations collection,
    # "woken by wikipedia 2026-11 — running, started 03:12"
    out["cascade"] = _cascade_state(a.root, name, codex)
    # a step-sister's method run (app/hold/read_run.py; 2026-11-29): the last
    # read gate, and each figure recorded as a fault, named
    if cx.is_step(codex):
        from app.hold import read_run
        out["read"] = read_run.status(Path(a.root or _default_root()), name)
    # the historical reader (app/reading.py; RULE 2): its tables, or that none
    # is synced and what supplies them — for a collection whose plugin dates
    # its records (gutenberg), absent otherwise
    from app import reading
    line = reading.status([getattr(codex, "plugin", None) or _plugin_of(codex)])
    if line:
        out["historical_reading"] = line
    # 07 §7.3 `--card` (2026-12-19; docs/notes/architecture-layout.md §5.5):
    # the collection's card, whole, from the function the Library's page
    # renders — read only, with what this reading could not count
    if getattr(a, "card", False):
        out["card"] = _card(a.root, name, codex)
    _print(out)
    return 0


def _card(root, name: str, codex) -> dict:
    """`hold collection show --card`: app/collection_card.py's card of the
    collection this node runs under that name — the one the page shows — or
    an annotations collection's own; `{"says": …}` for a tree that is not
    this node's (a card is the node's reading of its own collection: its
    mode, its settings, its encoder) and for a card that cannot be read.
    Never fails the show."""
    import sqlite3
    from app import collection_card, collections as collections_mod, db
    from app.hold import records as rec
    here = Path(root or _default_root())
    manifest = rec._paths(root, name)[1] / "manifest.sqlite"
    try:
        if cx.is_annotations(codex):
            if here.resolve() == (collections_mod.louise_root() / "collections").resolve():
                for held in collections_mod.load_annotations():
                    if held.name == name:
                        return collection_card.annotations_card(held, collections_mod.load_all())
        else:
            held = collections_mod.by_name(name)
            if held is not None and Path(held.manifest_path).resolve() == manifest.resolve():
                return collection_card.card(held, live=False)
    except (db.NoManifest, sqlite3.DatabaseError, OSError) as e:
        return {"says": f"its card cannot be read ({type(e).__name__}: {e})"}
    except Exception as e:   # noqa: BLE001 — no node here, a file that does not load: said, never raised
        return {"says": f"no card: this node's collections cannot be read here ({type(e).__name__}: {e})"}
    return {"says": f"no card: {name} under {here} is not a collection this node runs — a card is the "
                    f"node's reading of its own collection (its mode, its settings, its encoder)"}


def _plugin_of(codex) -> str | None:
    try:
        return codex.get("plugin") if isinstance(codex, dict) else getattr(codex, "plugin", None)
    except Exception:   # noqa: BLE001
        return None


def _cascade_state(root, name: str, codex) -> dict | None:
    from app.hold import cascade
    return cascade.shown(root, name, codex)


def _update_state(root, name: str, codex) -> dict:
    from app.hold import update as update_mod
    try:
        return update_mod.describe(root, name, codex)
    except Exception as e:   # noqa: BLE001 — show never fails on it
        return {"state": "unknown", "says": f"unknown ({type(e).__name__}: {e})"}


def _embed_choice(root, name: str) -> dict:
    """`embed_slices`: the slices embedded here, as the passes resolve them
    — the held ones the file names, every held one where it names none
    (`"all"` where the held slices cannot be listed); `embed_slices_not_held`
    what the file names that is not held; `embed_select`: "all" or "smart".
    All null for a copy this node's collection files do not name."""
    from app import collections as collections_mod, slice_scope
    from app.hold import records as rec
    none = {"embed_slices": None, "embed_slices_not_held": [], "embed_select": None}
    try:
        held = collections_mod.by_name(name)
    except Exception:   # noqa: BLE001 — no node here: nothing embeds
        return none
    manifest = rec._paths(root, name)[1] / "manifest.sqlite"
    if held is None or Path(held.manifest_path).resolve() != manifest.resolve():
        return none
    view = slice_scope.embed_view(held)
    return {"embed_slices": view["embedded"] if view["embedded"] is not None else "all",
            "embed_slices_not_held": view["not_held"], "embed_select": view["select"]}


def _collection_status(root, name: str, codex) -> dict:
    """The stages of the manifest under `root` (app/status.py `view`): the
    node's own collection when it is this one — the license, the copy's
    state and the disk judged too — else the manifest alone."""
    from types import SimpleNamespace
    from app import collections as collections_mod, status
    from app.hold import records as rec
    manifest = rec._paths(root, name)[1] / "manifest.sqlite"
    try:
        held = collections_mod.by_name(name)
    except Exception:   # noqa: BLE001 — no node here: the manifest alone
        held = None
    if held is not None and Path(held.manifest_path).resolve() == manifest.resolve():
        return status.view(held)
    return status.view(SimpleNamespace(name=name, manifest_path=manifest), gates=False)


def _issues_summary(root, name: str, codex) -> dict:
    from app import collections as collections_mod, issues
    from app.hold import records as rec
    return issues.summary_at(rec._paths(root, name)[1] / "manifest.sqlite",
                             collections_mod.PLUGIN_REGISTRY.get(codex.plugin))


def _show_shard(root, name: str) -> dict:
    """09 §9.3's `snapshots` and `holdings`, read off the SHARD: every
    snapshot in the chain with its verified signatures and whether its
    record members are all held; what the SHARD holds of the current one."""
    import json
    from app.hold import snapshot as sn
    from app.share import holdings, members as mem, seeder
    shard_dir = col.shard_dir_of(Path(root), name)
    sdir = shard_dir / "snapshots"
    snaps = []
    for p in sorted(sdir.glob("*.json")) if sdir.is_dir() else []:
        if p.name.endswith(".sig.json"):
            continue
        try:
            snap = sn.load(p)
        except Exception:   # noqa: BLE001 — a file that is no snapshot is not listed
            continue
        n = 0
        sig = sdir / f"{snap.snapshot_id}.sig.json"
        if sig.is_file():
            try:
                n = len(sn.sidecar_keys(json.loads(sig.read_bytes()), snap.hash)[0])
            except Exception:   # noqa: BLE001
                n = 0
        records = [m for m in mem.members_of(snap) if holdings.kind_of(m.name) == "records"]
        snaps.append({"snapshot_id": snap.snapshot_id, "hash": snap.hash, "signatures": n,
                      "held": bool(records) and all(holdings.held(shard_dir, m) for m in records)})
    current = seeder.current_snapshot(shard_dir)
    from app.hold import anchor
    codex = col.read(Path(root), name)
    return {"snapshots": snaps, "holdings": holdings.summary(shard_dir, current),
            **_trust_level(root, name, current),
            # 05 §5.3, 03 §3.8: certification beside the trust level — two axes
            "certification": anchor.certification(Path(root), name, codex, current),
            "anchor": anchor.status(Path(root), name, codex),
            # 03 §3.8: the record shards no certifier-signed snapshot lists —
            # non-empty, the copy is integrity violated on this peer
            "integrity_violated": list(_integrity_violations(Path(root), name, codex)),
            # 03 §3.2: the last plan the worker ran in the background
            "scheduled_check": _scheduled_check(Path(root), name, codex)}


def _scheduled_check(root, name, codex=None):
    """The last scheduled check; one the worker died under says so in plain
    words, with when it is retried (app/scheduled_checks.py `summary`)."""
    from app import scheduled_checks
    return scheduled_checks.summary(root, name, codex)


def _integrity_violations(root, name, codex):
    from app.hold import integrity
    return integrity.violations(root, name, codex)


def _trust_level(root, name: str, current) -> dict:
    """09 §9.3's `trust_level` (03 §3.6), from the attestations held and the
    bundles accepted here; `trust_detail` says what holds it where it is."""
    from app import copy_state, identity
    from app.hold import equivalence, trust_file
    from app.share import coverage as cov, levels
    codex = col.read(Path(root), name)
    bodies = copy_state.attestations(Path(root), name, codex)
    try:
        own = identity.own()
    except Exception:   # noqa: BLE001 — no key: the Codex's image alone counts
        own = None
    rows = []
    if (Path(root) / name / "state" / "manifest.sqlite").is_file():
        with _closing(cov.manifest(root, name)) as mcon:
            rows = cov.rows(mcon)
    out = levels.level(codex, current, bodies, rows, own_key=own,
                       trust=trust_file.as_filter(Path(root).parent),
                       reference_images=equivalence.reference_images(bodies, own, codex))
    return {"trust_level": out["level"], "trust_detail": out}


def cmd_collection_update(a) -> int:
    """`hold collection update <collection> [--dry-run] [--retry] [--json]`
    (app/hold/update.py; docs/notes/collection-updates.md §1): the update by
    cadence, from the step its marker names to as far as it goes now. Exit
    0 done or nothing due, 1 a step failed (said, counted), 2 refused, 3
    waiting, 130 stopped (07 §7.7) — what deploy/supervise-pass.sh reads.
    SIGTERM, SIGINT or SIGHUP finish the current unit (a file's bytes, a
    scan's batch, a build's part)."""
    import json as _json

    from app.hold import update as update_mod
    from app.transfer.manager import get_manager
    if getattr(a, "release_oom", None):
        if not (a.text or "").strip():
            print(f"{a.collection}: --release-oom says it in words (--text)", file=sys.stderr)
            return 2
        got = update_mod.release_memory_hold(Path(a.root), a.collection,
                                             **{a.release_oom: a.text.strip()})
        if got is None:
            print(f"{a.collection}: no memory hold on its update pass")
            return 2
        print(f"{a.collection}: the update pass's memory hold (step {got.get('step')}) released "
              f"({a.release_oom}: {a.text.strip()}); kept in its state/oom-holds.log")
        return 0
    update_mod.raise_oom_score()
    stop = threading.Event()

    def on_stop(*_a) -> None:
        stop.set()
        with contextlib.suppress(Exception):   # workers parked in the budget see it
            get_manager().wake_all()
    if not a.dry_run:
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            try:
                signal.signal(sig, on_stop)
            except (ValueError, OSError):   # not the main thread
                pass
        _whole_quota()
    got = update_mod.run(a.root, a.collection, stop=stop, dry_run=a.dry_run, retry=a.retry)
    if a.json:
        print(_json.dumps(got.to_dict(), sort_keys=True))
    else:
        print(f"{a.collection}: {got.says}")
        fetch = (got.plan or {}).get("fetch")
        if fetch:
            print(f"  fetch:   {fetch['files_pending']} of {fetch['files']} file(s), "
                  f"{fetch['bytes_pending']} of {fetch['bytes_total']} bytes listed "
                  f"(estimated {fetch['bytes_estimated']}), profile {fetch['profile']}")
            print(f"  disk:    {fetch['free']} bytes free, {fetch['need']} needed")
    return got.exit


def cmd_collection_migrate(a) -> int:
    if a.apply:
        _take_write_lock(a.root, a.name, "hold collection migrate --apply", exit_code=2)
    got = col.migrate(a.root, a.name, apply=a.apply)
    if not got["added"]:
        print(f"{got['name']}: already carries every §9.3 field")
        return 0
    print(f"{got['name']}: adding {', '.join(got['added'])} as null")
    print(f"  collection_id  {got['before']}")
    print(f"              -> {got['after']}")
    # WHAT ELSE NAMES THE OLD ID. Not a refusal — the identity change is
    # the point — but an operator told "collection_id moves" deserves to
    # know what else says it, rather than meeting it later as an error.
    for consequence in got.get("carries_old_id") or ():
        print(f"  note: {consequence}")
    if not got["written"]:
        print("  (dry run — re-run with --apply to write it)")
        return 0
    print(f"  written: {got['path']}")
    print(f"\nNow set this in the collection's TOML, or it is refused:\n"
          f'  codex = "{got["after"]}"')
    return 0


def cmd_records_build(a) -> int:
    from app.hold import equivalence, records as rec
    name, codex = col.resolve(a.root, a.collection, exact=True)
    _take_write_lock(a.root, name, "hold records build")
    # 03 §3.4: records are built by the Codex's image or an equivalent one
    equivalence.require_reference(a.root, name, codex, use="build its records")
    # 07 §7.3's `build <collection> [--snapshot ID]`: the origin is the
    # collection's own, `<root>/<name>/origin` (07 §7.8); --corpus names
    # another, for a node whose origins are not there yet
    corpus = a.corpus or (Path(a.root) / name / "origin")
    _whole_quota()
    # Invariant 2: SIGTERM or SIGINT finishes the current unit and exits 130.
    # Without this a stop KILLED the build: its parse pool's children were
    # re-parented to init and kept running (2026-09-21).
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, lambda *_a: stop.set())
        except (ValueError, OSError):                # not the main thread
            pass
    result = rec.build(a.root, a.collection, corpus_dir=corpus,
                       snapshot_id=a.snapshot_id,
                       records_per_shard=a.records_per_shard, stop=stop,
                       records_from=getattr(a, "records_from", None),
                       records_from_discarded=getattr(a, "records_from_discarded", None))
    return 130 if result.interrupted else 0


def cmd_snapshot_discard(a) -> int:
    """`hold snapshot discard <collection> <snapshot> [--yes]`
    (app/hold/discard.py): the latest snapshot, which this node never served
    and attested nothing of, moved aside with its parts under
    `<SHARD>/.discarded/<snapshot>/`; its derived indexes go. A dry run without
    --yes. Takes the collection's lock."""
    from app import db as _db
    from app.hold import discard as discard_mod, records as rec
    from app.share import peers
    name, codex = col.resolve(a.root, a.collection, exact=True)
    root = Path(a.root)
    if a.yes:
        _take_write_lock(root, name, "hold snapshot discard")
    if getattr(a, "repair", False):
        _print(discard_mod.repair(root, name, a.snapshot_id, dry_run=not a.yes))
        return 0
    local = rec.local_collection(root, name, codex)
    with _closing(_db.connect(local)) as con, _closing(peers.connect()) as node_con:
        _print(discard_mod.discard(root, name, a.snapshot_id, con=con, node_con=node_con,
                                   dry_run=not a.yes))
    return 0


def cmd_records_relocate(a) -> int:
    from app.hold import collection as c, relocate as rl
    name, _codex = c.resolve(a.root, a.collection)
    _take_write_lock(a.root, name, "hold records relocate")
    # Invariant 2: SIGTERM or SIGINT finishes the parts in hand and exits 130
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, lambda *_a: stop.set())
        except (ValueError, OSError):                # not the main thread
            pass
    got = rl.relocate(a.root, a.collection, corpus_dir=a.corpus, workers=a.workers,
                      dry_run=a.dry_run, stop=stop)
    return 130 if got.interrupted else 0


def cmd_records_carry(a) -> int:
    """`hold records carry <to> --from <from>` (app/hold/line_carry.py): the
    re-created collection's parts from its predecessor's, each line's origin
    rewritten by the plugin and every other byte taken; then its first
    snapshot. Takes the target's lock; SIGTERM or SIGINT finishes the parts in
    hand and exits 130 (invariant 2); a refusal exits 2."""
    from app.hold import line_carry
    name, _codex = col.resolve(a.root, a.collection, exact=True)
    if not a.dry_run:
        _take_write_lock(a.root, name, "hold records carry")
    with _graceful_stop() as stop:
        try:
            got = line_carry.carry(a.root, a.collection, a.from_ref, workers=a.workers, dry_run=a.dry_run,
                                   stop=stop)
        except line_carry.CarryRefused as e:
            print(str(e), file=sys.stderr)
            return 2
    _print(got.to_dict())
    return 130 if got.interrupted else 0


def cmd_records_relations(a) -> int:
    """`hold records relations <collection> [--snapshot ID]` (app/hold/
    relations.py `backfill`): the relations parts of the record parts the
    build database names, into the SHARD, for `snapshot create` to list.
    Takes the collection's lock; SIGTERM or SIGINT finishes the part in
    hand and exits 130 (invariant 2)."""
    from app.hold import relations as rel
    name, _codex = col.resolve(a.root, a.collection, exact=True)
    _take_write_lock(a.root, name, "hold records relations")
    with _graceful_stop() as stop:
        got = rel.backfill(a.root, a.collection, snapshot_id=a.snapshot_id, stop=stop)
    return 130 if got.interrupted else 0


def cmd_records_validation(a) -> int:
    from app.hold import records as rec
    n = rec.write_validation(a.root, a.collection)
    print(f"validation.json: {n} bytes")
    return 0


def cmd_snapshot_create(a) -> int:
    from app.hold import collection as c, equivalence, snapshot as sn
    ref_name, ref_codex = c.resolve(a.root, a.collection)
    _take_write_lock(a.root, ref_name, "hold snapshot create")
    seeding = bool(getattr(a, "shards_from", None))
    if not seeding:
        equivalence.require_reference(a.root, ref_name, ref_codex,
                                      use="create its snapshots")
    # SEEDING BUILDS NO RECORD (03 §3.4, amended 2026-10-09): the parts are
    # the source's own, byte for byte (pieces roots checked), and the source
    # names the SAME reference image (`refuse_unless_same_records`), so they
    # are that image's work, not this one's. What this image does compute —
    # each part's records_root and chunks_root — must then equal the source
    # snapshot's, or the snapshot is withdrawn: an image that cuts the chunks
    # differently is caught here, where the equivalence proof would have
    # caught it. (Live: gutenberg6, whose check needs a snapshot first.)
    snapshot_id = a.snapshot_id
    if seeding:
        # G3 (docs/notes/v5-migration.md): the parts are another collection's
        # byte-identical ones, linked and checked, its staging written as a
        # build would leave it; the snapshot below is the ordinary one, of the
        # source snapshot's period unless --snapshot names another
        from app.hold import seed
        source, source_snapshot = seed.split_ref(a.shards_from)
        src_snap = seed.latest_snapshot(a.root, c.name_of(a.root, source), source_snapshot)
        if seed.holds_the_snapshot(a.root, ref_name, src_snap):
            # a HOLDER (2026-10-21): the snapshot is held already, fetched and
            # signed by its creator — the parts this peer has are linked, the
            # rest are its selection's to fetch; nothing is computed or signed
            held = seed.seed_holder(a.root, ref_name, source, from_snapshot=source_snapshot,
                                    log=lambda m: print(m, file=sys.stderr))
            print(held["snapshot"])
            _attest_seeded(a.root, ref_name, ref_codex, seed.latest_snapshot(a.root, ref_name, src_snap.snapshot_id),
                           source=source, verified=held["verified"])
            return 0
        seeded = seed.seed_shards(a.root, ref_name, source, from_snapshot=source_snapshot,
                                  log=lambda m: print(m, file=sys.stderr))
        verified = seeded["verified"]
        snapshot_id = snapshot_id or seeded["snapshot_id"]
        # the parts are held to the SOURCE's snapshot, whose id the seeded one
        # need not share (seed.seeded_snapshot_id)
        source_snapshot = source_snapshot or seeded["source_snapshot_id"]
    _whole_quota()
    snap = sn.create(a.root, a.collection, snapshot_id=snapshot_id)
    if seeding:
        bad = seed.same_parts_or_withdraw(a.root, ref_name, snap, source, source_snapshot)
        if bad:
            print(f"louise: {ref_name}: the seeded snapshot does not reproduce "
                  f"{source}'s parts under this image, so it is withdrawn: "
                  + "; ".join(bad[:5]), file=sys.stderr)
            return 1
    print(snap.hash)
    # 09 §9.4's sidecar, and 02 §2.2's meaning: "a signature says *I
    # computed this too*" — so it is written where the snapshot was
    # computed, and merged rather than replaced, because a sidecar is a
    # set two peers join by union. A peer with no key still produces the
    # snapshot: 07 §7.8 says an unsigned peer's check and search work, and
    # §9.4 holds an unsigned snapshot rather than refusing it.
    name, _ = c.resolve(a.root, a.collection)
    from app.bundles import keys as node_keys
    try:
        key = node_keys.load_signing_key()
    except Exception as e:                              # noqa: BLE001
        print(f"note: unsigned — {e}", file=sys.stderr)
        return 0
    doc = sn.sign_snapshot(a.root, name, snap, key, now=_utc_now())
    print(f"  signed by   {len(doc['signatures'])} key(s)")
    if seeding:
        _attest_seeded(a.root, name, ref_codex, snap, source=source, verified=verified, key=key)
    return 0


def _attest_seeded(root, name: str, codex, snap, *, source: str, verified, key=None) -> dict:
    """A seeded snapshot's checks from what its seed proved (03 §3.4, amended
    2026-12-18; app/hold/seeded_checks.py): roots from the seed's own hashes,
    the source's verdicts by this key carried. A peer with no key or no known
    image attests nothing, and the scheduled plan checks it as before."""
    from app.hold import equivalence, seeded_checks
    if key is None:
        from app.bundles import keys as node_keys
        try:
            key = node_keys.load_signing_key()
        except Exception as e:                          # noqa: BLE001 — an unsigned peer still works
            print(f"note: seeded checks not attested — {e}", file=sys.stderr)
            return {}
    got = seeded_checks.attest_seeded(root, name, codex, snap, source=source, verified=verified,
                                      key=key, platform_image=equivalence.running_image(),
                                      log=lambda m: print(m, file=sys.stderr))
    if got.get("why"):
        print(f"note: seeded checks — {got['why']}", file=sys.stderr)
    return got


def cmd_vectors_export(a) -> int:
    """`hold vectors export` — one shard's vectors as 09 §9.7's bundle.

    Exit 3 when the encoder is unreachable, not 1: a bundle needs the
    sixteen challenge rows embedded now (§9.7's T2), so an absent encoder
    makes this INCONCLUSIVE in 03 §3.1's sense — nothing is wrong with
    the collection — and 07 §7.7 reserves 3 for that.
    """
    from pathlib import Path

    from app import embeddings
    from app.bundles.keys import load_signing_key
    from app.hold import collection as col, embedder as emb, export as exp, \
        records as rec

    name, codex = col.resolve(a.root, a.collection)
    # The local side of the collection — manifest, index, vector table —
    # built the one way every stage builds it (07 §7.8, records.local_collection).
    local = rec.local_collection(a.root, name, codex)
    # Invariant 9, "not exchanged": the one `hold vectors` command that never
    # asked — import and build do (verification pass, 2026-09-13)
    from app import licensing
    licensing.require_ack(local, use="its vectors are exported as a bundle")
    from app import copy_state
    copy_state.require_in_use(a.root, name, codex, local,
                              use="exporting its vectors")     # 03 §3.6: not served
    try:
        recipe = _recipe_for(codex, name)
    except emb.GateDeferred as e:
        print(f"louise: deferred: {e}", file=sys.stderr)
        return 3

    # the challenge's vectors LEAVE this peer: from a version-3 collection
    # they come from a validated run or not at all (03 §3.3)
    from app import run_check
    under_a_validated_run = run_check.checking(a.root, name, codex, recipe)

    def embed(texts):
        try:
            return under_a_validated_run(texts)
        except emb.GateDeferred:
            raise
        except Exception as e:                      # noqa: BLE001
            raise emb.GateDeferred(
                f"the encoder at {recipe.url} could not embed the challenge "
                f"texts: {e}") from e

    try:
        out = exp.export(
            a.root, a.collection, shard=a.shard, dest=Path(a.out),
            vectors_for=lambda ids: embeddings.vectors_by_chunk_id(
                ids, collection=local),
            embed=embed, key=load_signing_key(), snapshot_id=a.snapshot,
            max_chunks=a.max_chunks or exp.BUNDLE_CHUNKS)
    except emb.GateDeferred as e:
        print(f"louise: deferred: {e}", file=sys.stderr)
        return 3

    # 09 §9.10: a `local` row per bundle, accepted once this peer's own ladder
    # has run over it (`share contribute`), not before
    from app import db as _db
    from app.share import coverage as cov
    with _closing(_db.connect(local)) as mcon:
        cov.record_exported(mcon, codex, out, producer=env_key_text(load_signing_key()),
                            now=_utc_now())
    for b in out["bundles"]:
        print(f"{b['bundle_id']}")
        print(f"  {b['path']}  —  {b['chunks']} chunks over {b['uids']} records")
    print(f"  shard       {out['shard']}  of snapshot {out['snapshot_id']}")
    print(f"  carries     {out['chunks']} chunks over {out['uids']} of "
          f"{out['records_in_shard']} records in "
          f"{len(out['bundles'])} bundle(s)")
    print(f"  space       {out['dim']} x {out['dtype']}")
    return 0


def _ack_origin_unchecked(a, name, codex) -> int:
    """`hold collection ack <collection> --origin-unchecked` — NO LONGER
    NEEDED since 2026-11-01 (03 §3.6 amended, operator: the origin check is
    shown and never waited for); kept so a decision already recorded reads
    the same. The other thing an operator may acknowledge: that this peer's own
    `records-vs-origin` COULD NOT RUN while every other test of the copy
    passed. It prints what passed, what could not run and when it was last
    tried, waits for consent, and records the decision with its time and the
    peer's key beside the licence acknowledgement. The copy is then in use
    like any other, with no mark.

    Refused (exit 2) while another test is open or has failed, when the
    origin check has in fact run, and when it has never been tried: "a
    decision stands in for a test that cannot run, never for one that
    failed". There is no timeout and no default, as there is none for a
    licence."""
    from app import copy_state
    state = _copy_state(a.root, name, codex)
    for t in state.tests:
        print(f"  {t.status:<13} {t.name:<17} {t.detail}")
    why_not = copy_state.origin_ack_refusal(state)
    if why_not:
        raise CodexError(f"{name}: not recorded — {why_not}")
    if not a.yes:
        print("-" * 72)
        reply = _ask(f"Use {name} although its origin could not be checked? The "
                     f"check still runs when it can. [y/N] ")
        if reply not in ("y", "yes"):
            print("not acknowledged; nothing was written. `louise hold collection "
                  f"forget {name}` rejects the copy", file=sys.stderr)
            return 2
    out = copy_state.record_origin_ack(a.root, name, codex, now=_utc_now())
    print(f"acknowledged  origin unchecked  {out}")
    return 0


def _ask(question: str) -> str:
    """A yes/no a person answers — never one read from a pipe: without a
    terminal it is a refusal naming `--yes` (07 §7.7), as `forget` says it.
    The acknowledgements read stdin regardless and ended in a traceback
    (EOFError) when run with `docker exec` (second peer, 2026-10-07)."""
    if not sys.stdin.isatty():
        raise CodexError("--yes is required when stdin is not a terminal (07 §7.7)")
    return input(question).strip().lower()


def _ack_web_sources(a) -> int:
    """`hold collection ack --web-sources`: the node's one acceptance of the
    web-sources disclaimer (04 §4.4, 09 §9.13). Printed unless `--yes`, like
    every acknowledgement: one nobody read is a checkbox."""
    from app import licensing
    if not a.yes:
        print(licensing.WEB_DISCLAIMER.read_text(encoding="utf-8"))
    ack = licensing.accept_web_sources(_utc_now())
    print(f"accepted: {ack['terms_sha256']} at {ack['time']}", file=sys.stderr)
    return 0


def cmd_collection_ack(a) -> int:
    """`hold collection ack <collection>` — record 09 §9.13's acknowledgement.

    Invariant 9: a yellow- or red-class collection's data is not USED —
    not built, not imported, not exchanged — until a peer has recorded
    that it read the terms. The record is a timestamp and the sha256 of
    the terms TEXT, so it is an acknowledgement OF A TEXT and not of a
    collection: "a collection whose Codex names a hash this peer has
    acknowledged under any collection is acknowledged" (§9.13).

    The terms are PRINTED unless `--yes`, because an acknowledgement
    nobody read is a checkbox, and 07 §7.7 says `ack --yes` "records
    without printing the terms" — which is the flag a script uses, not
    the default a person gets.
    """
    import json

    from app.hold import collection as col, shard as shard_mod

    if getattr(a, "web_sources", False):
        return _ack_web_sources(a)
    if not a.collection:
        raise CodexError("ack names a collection, or takes --web-sources (04 §4.4)")
    name, codex = col.resolve(a.root, a.collection, exact=True)
    if getattr(a, "origin_unchecked", False):
        return _ack_origin_unchecked(a, name, codex)
    want = codex.license.terms_sha256
    if not want:
        print(f"{name} is {codex.license.cls}-class and names no terms text; "
              f"there is nothing to acknowledge (09 §9.13)")
        return 0

    # every terms text the Codex pins (`shard.terms_members`): one, or a
    # step-sister's two — her source's and her own, ODbL 1.0 — under ONE
    # acknowledgement whose hash is the Codex's `terms_sha256` (09 §9.13)
    import hashlib
    texts: list[tuple[str, Path]] = []
    for member, pin in shard_mod.terms_members(codex):
        if not pin:
            continue
        terms = a.root / name / "shard" / member
        if not terms.is_file():
            raise CodexError(
                f"{name}: the Codex pins terms {pin[:23]}… and this copy has no "
                f"shard/{member}. It is one of the members fetchable BEFORE an "
                f"acknowledgement (04 §4.4), so a copy without it cannot be "
                f"acknowledged — fetch it first")
        got = "sha256:" + hashlib.sha256(terms.read_bytes()).hexdigest()
        if got != pin:
            raise CodexError(
                f"{name}: shard/{member} hashes to {got[:23]}… and the Codex "
                f"pins {pin[:23]}…. Terms are byte-exact and never converted — a "
                f"CRLF checkout silently invalidates every recorded ack (09 §9.13). "
                f"Nothing is recorded")
        texts.append((member, terms))

    if not a.yes:
        for member, terms in texts:
            if len(texts) > 1:
                print(f"== {member} " + "=" * max(0, 68 - len(member)))
            print(terms.read_text(encoding="utf-8", errors="replace"))
            print("-" * 72)
        reply = _ask(f"Acknowledge these terms for {name}? [y/N] ")
        if reply not in ("y", "yes"):
            print("not acknowledged; nothing was written", file=sys.stderr)
            return 2

    out = a.root / name / "state" / "ack.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(cx.canonical_json({
        "kind": "louise-ack", "version": 1,
        "terms_sha256": want, "time": _utc_now(),
        "collection_id": codex.collection_id,
    }))
    print(f"acknowledged  {want}")
    print(f"  {out}")
    return 0


def archive_is_local(archive_id: str) -> bool:
    """True when the archive's vectors live in the CORPUS rather than in
    downloaded shards — `adapter="corpus-embedded"`, which is how the
    Upstash Wikipedia set is carried. Such an archive is unreachable
    without a corpus directory, and saying so beats finding nothing."""
    from app.bundles import genesis
    archive = genesis.ARCHIVES.get(archive_id)
    return bool(archive is not None and getattr(archive, "local", False))


def cmd_vectors_archive_import(a) -> int:
    """`hold vectors import <collection> --archive ID` — a published
    pre-embedded set, through the archive route.

    THIS ONE WRAPS, and deliberately: 07 §7.3 gives `import` one shape for
    "a signed bundle, or a public pre-embedded archive", but they are not
    one mechanism. A bundle is 09 §9.7's four files and goes through
    `app/hold/admit.py`'s ladder; an archive is millions of vectors in
    someone else's format, discovered or downloaded shard by shard, and
    `app/bundles/genesis.py` already does that — resumably, with a
    same-function proof per archive and a cache bound. The migration
    plan's own rule is wrap, do not rewrite, and step 4's note says this
    path SURVIVES the ladder rewrite.

    What the new command adds is the gate the old path never had: 03
    §3.5's archive refusal. "A key that resolves through the platform's
    registry to an archive this collection's `credits` does not name" is
    refused, because a Codex is written once and a collection cannot come
    to stand on work it never declared.
    """
    from app import db, embeddings, licensing
    from app.bundles import genesis
    from app.hold import collection as col, embedder as emb, records as rec, \
        template as tpl

    name, codex = col.resolve(a.root, a.collection, exact=True)
    # `corpus_dir` matters for a LOCAL archive — one whose vectors live in
    # the corpus itself (`adapter="corpus-embedded"`, the Upstash set).
    # `_local_shards` reads `collection.corpus_dir`, so without one this
    # command could not reach such an archive at all: it resolved None and
    # found nothing, silently. A fetched archive is unaffected, which is
    # why it went unnoticed.
    local = rec.local_collection(a.root, name, codex, corpus_dir=a.corpus)
    if archive_is_local(a.archive) and not a.corpus:
        raise CodexError(
            f"archive {a.archive!r} keeps its vectors in the corpus itself, "
            f"so --corpus DIR is required: there is nowhere else to read "
            f"them from")
    licensing.require_ack(
        local, use="an archive's vectors are imported into this collection")
    from app import copy_state
    copy_state.require_in_use(a.root, name, codex, local,
                              use="importing an archive's vectors into it")

    archive = genesis.ARCHIVES.get(a.archive)
    if archive is None:
        raise CodexError(
            f"no archive {a.archive!r} in the platform's registry; it has "
            f"{', '.join(sorted(genesis.ARCHIVES)) or 'none'}")

    # 06 §6.6 and 03 §3.5: the archive must be one this Codex CREDITS.
    # `credits` is hashed into `collection_id`, so this cannot be satisfied
    # after the fact by editing anything — which is the point.
    credited = {c.archive for c in cx.archive_credits(codex)}
    if archive.archive_id not in credited:
        raise CodexError(
            f"{name} does not credit archive {archive.archive_id!r} (06 "
            f"§6.6). It credits {', '.join(sorted(credited)) or 'no archive'}. "
            f"A Codex is written once, so a collection cannot come to stand "
            f"on work it never declared; a collection that should draw on "
            f"this archive is a different collection, created naming it")

    embed_fn = None
    try:
        recipe = _recipe_for(codex, name)
        embed_fn = _checking_embed(a.root, name, codex, recipe)
    except emb.GateDeferred as e:
        # The same-function proof needs the encoder. genesis DEFERS a shard
        # rather than admitting it unproven, which is the right refusal —
        # so say so here rather than letting it look like a failure.
        print(f"louise: deferred: {e}", file=sys.stderr)
        return 3

    con = db.connect(local)
    try:
        out = genesis.import_archive(
            con, local, archive, shards=a.shards or None, embed_fn=embed_fn)
    finally:
        con.close()

    ok = [s for s in out["shards"] if s.get("ok")]
    print(f"{archive.archive_id}")
    print(f"  shards      {len(ok)} of {len(out['shards'])} admitted")
    print(f"  landed      {out['chunks']} chunks over {out['docs']} documents")
    for s in out["shards"]:
        if not s.get("ok"):
            print(f"  refused     {s.get('shard')}: {s.get('detail') or s}",
                  file=sys.stderr)
    return 0 if len(ok) == len(out["shards"]) else 1


def cmd_vectors_import(a) -> int:
    """`hold vectors import` — a peer's bundle through 03 §3.5's ladder.

    Exit 0 when the bundle landed (T3 may be SKIPPED — the chunks are
    then *unverified here*, which §3.5 allows and names), 1 when a tier
    refused it, 2 on a malformed or inadmissible bundle, 3 when the
    encoder was unreachable AND `--require-t3` asked for the spot
    recompute. Without that flag an absent encoder is not a deferral: the
    other three tiers are what make a bundle usable, and refusing to
    import for want of a GPU would make importing a privilege of the
    nodes that need it least.
    """
    import os
    from pathlib import Path

    from app import embeddings, licensing
    from app.hold import admission as adms, admit as adm, collection as col, \
        shard as shard_mod, embedder as emb, land as landing, records as rec, vectors as vec

    if getattr(a, "retry", False):
        if not getattr(a, "archive", None):
            raise CodexError("--retry puts an ARCHIVE's rejected shards back in line; "
                             "it needs --archive ID")
        return cmd_vectors_archive_retry(a)
    if getattr(a, "archive", None):
        return cmd_vectors_archive_import(a)

    name, codex = col.resolve(a.root, a.collection, exact=True)
    _take_write_lock(a.root, name, "hold vectors import")
    local = rec.local_collection(a.root, name, codex)
    # Invariant 9, the IMPORTER half (migration plan step 4f). However the
    # bundle arrived — a peer copy, a hand-populated folder — a yellow- or
    # red-class collection without a recorded acknowledgement is not
    # imported. The archive half already sits at `genesis.import_shard`.
    licensing.require_ack(
        local, use="a peer's vectors are imported into this collection")
    from app import copy_state
    copy_state.require_in_use(a.root, name, codex, local,
                              use="importing a peer's vectors into it")

    member = a.root / name / "shard" / \
        shard_mod.calibration_paths(codex.space.calibration.set)[0]
    if not member.is_file():
        raise CodexError(
            f"{name}: no calibration member at {member.name}. T0's envelope "
            f"and T2's challenge are both read from it (09 §9.12), so a peer "
            f"without one cannot judge a bundle at all")
    reference, envelope = _read_member(member)

    node = adms.connect(a.root)
    header, rows, possession, bundle_id = vec.read(Path(a.bundle))

    # 03 §3.5: a key this peer denied, or one a proof of forgery burned, is
    # one it accepts no traffic from at all, bundles included — the same
    # peer-wide list the legacy inbox reads (app/bundles/trust.py)
    from app.hold import trust_file
    muted = trust_file.refusal(header["producer_pubkey"], Path(a.root).parent)
    if muted is not None:
        print(f"louise: {muted}; nothing was written", file=sys.stderr)
        return 2

    # 08 §8.2's aggregate limit. OFF unless asked for, because an operator
    # naming a path is not material "arriving from other peers": §8.2
    # governs what this peer accepts and forwards on its own initiative,
    # and rate-limiting the operator's own command would refuse the one
    # arrival nobody needs protecting from. Step 9's `share fetch` is the
    # caller that passes it always.
    if a.budget:
        limits = _admission_limits()
        verdict = adms.offer(node, header["producer_pubkey"],
                             _bundle_bytes(Path(a.bundle)), kind="bundle",
                             ref=bundle_id, limits=limits)
        if verdict in (adms.QUEUED, adms.REFUSED):
            b, n = adms.spent(node)
            print(f"louise: {verdict}: 08 §8.2's hourly allowance for keys "
                  f"whose work this peer has not seen reproduced is spent "
                  f"({b} of {limits.bytes_per_hour} bytes, {n} of "
                  f"{limits.objects_per_hour} objects). This is not a "
                  f"judgement about the sender and is not remembered.",
                  file=sys.stderr)
            return 2

    # What this peer knows, looked up from the VERIFIED header and not a
    # moment earlier (`admit.judge`'s note).
    snapshot = landing.snapshot_named(a.root, name,
                                      a.snapshot or header["snapshot_id"])
    records = landing.records_for(a.root, name, snapshot, header["shard"],
                                  header["uids"])
    mine = {r["uid"]: r["content_hash"] for r in records}
    cut = landing.cut(codex, records)

    embed = None
    try:
        recipe = _recipe_for(codex, name)
        embed = _checking_embed(a.root, name, codex, recipe)
    except emb.GateDeferred as e:
        if a.require_t3:
            print(f"louise: deferred: {e}", file=sys.stderr)
            return 3

    # 03 §3.5: the T3 sample is drawn with this peer's PRIVATE randomness
    # and never from the bundle — a producer who could predict it would
    # re-roll a nonce until the sample missed its corruption. Fresh per
    # run, like `embedder.run_gate`'s, and printed so the check can be
    # repeated deliberately with `--seed`.
    seed = bytes.fromhex(a.seed) if a.seed else os.urandom(32)

    report = adm.judge(codex, header, rows, possession, bundle_id,
                       envelope=envelope, reference=reference, mine=mine,
                       # T3 re-embeds what the record gives back: a pair
                       # layer's chunk with its `fields` (09 §9.3)
                       text_of=lambda cid: landing.input_of(cut, cid),
                       embed=embed, seed=seed,
                       strict_allow=set(a.allow) if a.strict else None)
    t3 = report.tier(adm.T3)
    if (a.require_t3 and t3 is not None and t3.verdict == adm.SKIPPED
            and "no compliant encoder" in t3.why):
        # `--require-t3` ASKED for the spot recompute: a T3 that could not run
        # — no encoder, or one that is not a validated run (03 §3.3) — defers
        # the import instead of landing chunks "unverified here"
        print(f"louise: deferred: T3 could not run — {t3.why}; nothing was written",
              file=sys.stderr)
        return 3

    known = adms.reproduced(node, report.producer)
    # 08 §8.1: "no countermeasure may require knowing whom to trust in
    # advance". A first-seen key is reported as such and admitted anyway;
    # the old importer refused it, which is the TOFU this replaces.
    standing = (f"{known['bundles']} bundle(s) accepted here before" if known
                else "FIRST SEEN — and admitted, which is the point (08 §8.1)")
    print(f"{report.bundle_id}")
    print(f"  producer    {report.producer[:31]}…  {standing}")
    print(f"  shard       {header['shard']}  of snapshot {header['snapshot_id']}")
    for t in report.tiers:
        print(f"  {t.tier:<11} {t.verdict.upper():<8} {t.why}")
    for uid, why in report.refused:
        print(f"  refused     {uid}: {why}")
    if not report.ok:
        print(f"  seed        {seed.hex()}")
        print("REFUSED — nothing was written", file=sys.stderr)
        return 1

    out = landing.land(
        codex, report, records=records,
        write=lambda r: embeddings.upsert_chunks(r, collection=local,
                                                 dtype=codex.space.dtype))
    # 08 §8.2's one durable fact, and it is recorded only on a bundle that
    # PASSED: a key is known here by what it produced, never by having
    # sent something. This is what later makes its material not
    # "unverified" and so never queued.
    adms.record_reproduced(node, report.producer, ref=report.bundle_id,
                           chunks=out["written"])
    # 09 §9.10: the coverage map's row — this bundle, accepted here, now
    from app import db as _db
    from app.share import coverage as cov
    with _closing(_db.connect(local)) as mcon:
        cov.record_from_report(mcon, codex, report, header, source=cov.FETCHED, now=_utc_now())
    for cid, why in out["unplaceable"]:
        print(f"  unplaceable {cid}: {why}", file=sys.stderr)
    print(f"  seed        {seed.hex()}")
    print(f"  landed      {out['written']} chunks over {len(mine)} records"
          f"{f', {report.padded} row(s) dropped before the tiers' if report.padded else ''}")
    return 0


def _closing(con):
    from contextlib import closing
    return closing(con)


def env_key_text(key) -> str:
    from app.hold import envelope as env
    return env.key_text(key.verify_key)


def cmd_vectors_show(a) -> int:
    """`hold vectors show` (07 §7.3; 09 §9.10): the coverage map — per
    shard the chunks covered here, the leader and its window among the
    live peers, the producers and their signed work, and the collection's
    vitality (04 §4.7). Inspection, not use: it reads what is held."""
    import time as _time
    from app import copy_state, identity
    from app.share import coverage as cov, peers
    name, codex = col.resolve(a.root, a.collection)
    snapshot = None
    try:
        snapshot = _latest_snapshot(a.root, name, None)
    except CodexError:
        pass
    now = _time.time()
    try:
        own_key = identity.own()
    except Exception:   # noqa: BLE001 — a peer with no key leads nothing
        own_key = None
    with _closing(peers.connect()) as node_con:
        live = cov.live_peers(codex, node_con, now=now, own_key=own_key,
                              own_benchmarks=cov.own_benchmarks(a.root, name, codex, own_key))
    # the manifest opened for READING what the map says, ack or no ack: an
    # inspection, not a use (invariant 9 gates the stages, not `show`)
    with _closing(cov.manifest(a.root, name)) as mcon:
        from app.share import counting
        out = cov.show(codex, snapshot, mcon,
                       attestations=copy_state.attestations(a.root, name, codex),
                       peers=live, now=now, **counting.view_kwargs(a.root, name, codex, mcon))
    _print(out)
    return 0


def cmd_vectors_validity_columns(a) -> int:
    """`hold vectors validity-columns <collection>`: the repair for a
    versioned collection whose vector table was written without its validity
    columns — dense search as of a date withheld, the embed stage deferring
    every document (Normattiva, 2026-10-13: the batched path passed none).
    The table is rebuilt with the three columns read from the manifest's
    version table, EVERY VECTOR KEPT (RULE 1: nothing is re-embedded). Its
    vector index is not carried: `hold index build <collection> --vector`
    afterwards. Exit 1 for a collection that declares no validity."""
    from app import db, embeddings, validity
    from app.hold import collection as col, records as rec

    name, codex = col.resolve(a.root, a.collection, exact=True)
    _take_write_lock(a.root, name, "hold vectors validity-columns")
    local = rec.local_collection(a.root, name, codex)
    if validity.declared(local) is None:
        print(f"louise: {name} declares no validity: its vector table carries no columns "
              f"by design", file=sys.stderr)
        return 1
    con = db.connect(local)
    log = lambda m: print(m, file=sys.stderr)       # noqa: E731
    out = embeddings.add_validity_columns(local, con, lock_con=con, log=log)
    _print({"collection": name, **out,
            "next": None if out.get("unchanged") else f"hold index build {name} --vector"})
    return 0


def cmd_vectors_source_hashes(a) -> int:
    """`hold vectors source-hashes <collection> [--apply]` (07 §7.3; 09 §9.6,
    amended 2026-11-07, operator: A): the `source_hash` column a vector table
    written before it lacks — the record each row's vector was made for, from
    the current snapshot's lines and the manifest, never the encoder
    (app/vector_sources.py). A dry run by default: what it would do. With
    `--apply` it writes the table, so the collection must be paused (`node
    pause <collection>`, which releases its lock) and its write lock is
    taken; exit 2 otherwise. A legacy-format table with deletions is
    compacted first, every deletion made physical (Lance cannot merge the
    column beside them; the dry run says what it rewrites); exit 2, nothing
    written, when the disk cannot hold that. Resumable; a table that has
    the column is left as it is."""
    from app import db, node_state, vector_index, vector_sources
    from app.hold import collection as col, lock as lock_mod, records as rec

    name, codex = col.resolve(a.root, a.collection, exact=True)
    local = rec.local_collection(a.root, name, codex)
    con = db.connect(local)
    if not a.apply:
        out = vector_sources.survey(a.root, name, local, con)
        _print({**out, "dry_run": True,
                "next": f"louise node pause {name}; louise hold vectors source-hashes {name} --apply"
                        + ("  (compacts first: see `compaction`)" if out.get("compaction_needed") else "")})
        return 0
    paused = name in node_state.paused_collections() or node_state.worker_state() == "paused"
    if not paused:
        print(f"louise: {name} is not paused: `hold vectors source-hashes --apply` writes its "
              f"vector table. `louise node pause {name}` first (it releases the collection's "
              f"lock at the end of the current unit), then run this again", file=sys.stderr)
        return 2
    _take_write_lock(a.root, name, "hold vectors source-hashes", exit_code=2)
    log = lambda m: print(m, file=sys.stderr)       # noqa: E731
    try:
        out = vector_sources.apply(a.root, name, local, con,
                                   state_dir=lock_mod.state_dir(a.root, name), log=log)
    except vector_index.CompactionNoRoom as e:
        print(f"louise: {name}: {e}. Nothing was written; free the space and run this again "
              f"(phase 1's sources are kept)", file=sys.stderr)
        return 2
    _print(out)
    return 0


def cmd_vectors_reembed(a) -> int:
    """`hold vectors reembed <collection>`: every vector of the collection
    made again by the encoder that serves it now — for vectors a run made
    that does not give back its own bytes (CLAUDE.md invariant 12;
    Normattiva's DAR-legal-it, 2026-10-21: 1 in 4 repeats bit-identical).
    Every embedded document is marked `embeddings.REPLACED_VERSION`; the
    embed stage's version walk selects it and keeps nothing of its own
    (`may_reuse`), and in a versioned collection a text another document
    has already re-embedded is carried from that one, never from a vector
    being replaced (06 §6.3, amended 2026-10-21). The old vectors serve
    search until each document's are replaced. Needs no lock: windows of
    rowids, one transaction each. The worker's version walk finds them
    within an hour, at once when it next starts."""
    from app import db, embeddings
    from app.hold import collection as col, records as rec

    name, codex = col.resolve(a.root, a.collection, exact=True)
    local = rec.local_collection(a.root, name, codex)
    con = db.connect(local)
    n = embeddings.mark_for_reembed(con)
    _print({"collection": name, "marked": n,
            "next": "the embed stage re-embeds them: within the hour, at once on the "
                    "worker's next start"})
    return 0


def cmd_vectors_move(a) -> int:
    """`hold vectors move <collection> --to hot|build [--apply]` (07 §7.3;
    storage-tiering.md §8, operator 2026-11-07): the collection's vector
    table moved between the data pool (`hot`, where searches read it: beside
    the collection, or in the Lance root, LOUISE_LANCE_ROOT, where one is
    set) and the build area (`build`, LOUISE_BUILD_DIR) — app/vector_place.py.
    With a Lance root set, `--to hot` of a table that is still the directory
    beside its collection ADOPTS it into the root by a rename, nothing
    copied (storage-tiering.md §12, operator 2026-11-23: "A"). A dry
    run by default: the bytes, the room on the destination, the time at the
    rates measured on the node, and the bytes the source's removal frees
    (exit 2 when it would be refused). `--apply` needs the collection paused
    (`node pause <collection>`; exit 2 otherwise) and takes its lock: a copy,
    verified by tree digest and rows, an atomic switch under the vector
    write lock, then the source removed — the removal is part of the move.
    Resumable at every step: a stop (SIGTERM) finishes the file in flight
    and exits 130, and a run again goes on from there."""
    from app import node_state, vector_place
    from app.hold import collection as col, records as rec

    root = Path(a.root) if a.root else _default_root()
    name, codex = col.resolve(root, a.collection, exact=True)
    if not a.apply:
        out = vector_place.plan(root, name, a.to)
        if out.get("say"):
            print(out["say"], file=sys.stderr)
        _print(out)
        if out.get("refusal"):
            print(f"louise: {out['refusal']}", file=sys.stderr)
            return 2
        return 0
    paused = name in node_state.paused_collections() or node_state.worker_state() == "paused"
    if not paused:
        print(f"louise: {name} is not paused: `hold vectors move --apply` copies its vector table and "
              f"switches it. `louise node pause {name}` first (it releases the collection's lock at "
              f"the end of the current unit), then run this again", file=sys.stderr)
        return 2
    _take_write_lock(root, name, "hold vectors move", exit_code=2)
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    out = vector_place.move(root, name, a.to, stop=stop, collection=rec._local_collection(root, name, codex),
                            log=lambda m: print(m, file=sys.stderr))
    _print(out)
    return 130 if out.get("interrupted") else 0


def cmd_vectors_build(a) -> int:
    """`hold vectors build` — this peer's own chunks, embedded here.

    Exit 0 when it finished (including "nothing to do"), 2 when a rule
    stood in the way — the licence, or no passing calibration check for
    this space — 3 when the encoder is unreachable, 130 when a signal
    arrived and the batches already written stayed written.
    """
    import threading

    from app import config, embeddings, licensing
    from app.hold import collection as col, embedder as emb, land as landing, \
        records as rec, vectors_build as vb

    name, codex = col.resolve(a.root, a.collection, exact=True)
    _take_write_lock(a.root, name, "hold vectors build")
    local = rec.local_collection(a.root, name, codex)
    # Embedding is a USE of the text (invariant 9): a corpus that may not
    # be read may not be embedded either.
    licensing.require_ack(local, use="this collection's text is embedded")
    from app import copy_state
    copy_state.require_in_use(a.root, name, codex, local, use="embedding for it")
    # 07 §7.3's gate, and the one b10630 cost: an encoder that drifted
    # produces vectors nobody can tell from good ones.
    #
    # FROM CODEX VERSION 3 THE GATE IS PER ANSWER (03 §3.3): every batch's
    # answers must name a run this peer has validated, checked before that
    # batch is written (`before_write` below). A run it has not tested is
    # gated at once and the build goes on under it; an endpoint that states
    # no run writes nothing, exit 2. There is no single statement to require
    # first, and nothing to accept.
    from app.hold import runs as hold_runs
    by_run = hold_runs.applies(codex)
    if not by_run:
        vb.require_statement(a.root, name, codex)

    snapshot = _latest_snapshot(a.root, name, a.snapshot)
    if a.delta:
        previous = _snapshot_before(a.root, name, a.delta)
        shards = vb.delta_shards(previous, _latest_snapshot(a.root, name, a.delta))
    elif a.shard:
        from app.hold import export as exp
        shards = [exp._shard_of(snapshot, a.shard)]
    elif a.slice:
        shards = [s for s in snapshot.shards if s.slice in set(a.slice)]
        if not shards:
            raise CodexError(
                f"{name}: snapshot {snapshot.snapshot_id} has no shard in "
                f"{', '.join(a.slice)}")
    else:
        shards = sorted(snapshot.shards, key=lambda s: (s.slice, s.n))

    embed = None
    holder = _lease_holder("hold vectors build")
    if not a.dry_run:
        try:
            recipe = _recipe_for(codex, name)
        except emb.GateDeferred as e:
            print(f"louise: deferred: {e}", file=sys.stderr)
            return 3

        seen: set = set()

        def embed(chunks):                           # noqa: F811
            seen.clear()
            try:
                # each chunk in its layer's form (input forms, 09 §9.3)
                if by_run:
                    return embeddings.embed_chunks(codex, chunks, recipe=recipe, runs=seen)
                return embeddings.embed_chunks(codex, chunks, recipe=recipe)
            except Exception as e:                   # noqa: BLE001
                raise emb.GateDeferred(
                    f"the encoder at {recipe.url} could not embed: {e}") from e
        embed = _leasing(embed, recipe, holder=holder)

    stop = threading.Event()
    before_write = None
    if by_run and not a.dry_run:
        from app import run_check

        def before_write():
            run_check.guard(a.root, name, codex, recipe, set(seen), stop=stop.is_set,
                            log=lambda m: print(m, file=sys.stderr))
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, lambda *_a: stop.set())
        except (ValueError, OSError):                # not the main thread
            pass

    try:
        out = vb.build(
            codex, shards=shards,
            records_for=lambda s: landing.records_for(
                a.root, name, snapshot, f"{s.slice}/{s.n:05d}", None),
            vectors_for=lambda ids: embeddings.vectors_by_chunk_id(
                ids, collection=local),
            embed=embed or (lambda t: []),
            write=lambda rows: embeddings.upsert_chunks(
                rows, collection=local, dtype=codex.space.dtype),
            batch=config.EMBED_SLICE_CHUNKS, stop=stop,
            log=lambda m: print(m, file=sys.stderr), dry_run=a.dry_run,
            before_write=before_write)
    except emb.GateDeferred as e:
        print(f"louise: deferred: {e}", file=sys.stderr)
        return 3
    finally:
        _release_lease(holder)

    what = "would embed" if a.dry_run else "embedded"
    print(f"{out.chunks_written if not a.dry_run else out.chunks_seen} "
          f"chunk(s) {what} over {out.shards} shard(s)")
    print(f"  missing     {out.chunks_seen} of the shards' chunks had no vector here")
    print(f"  tokens      ~{out.tokens} (the chunker's estimate)")
    if out.interrupted:
        print("  interrupted at a batch boundary; what was written stayed "
              "written and a re-run continues (07 §7.7)", file=sys.stderr)
        return 130
    return 0


def cmd_figures_embed(a) -> int:
    """`hold figures embed <collection>` — the collection's carried figures,
    embedded into its own space by the figure load (docs/notes/figure-
    embeddings.md D2, D3; 07 §7.3 amended 2026-12-13; app/hold/figure_embed.py).

    Exit 0 when it finished (including "nothing to do"), 2 when a rule stood
    in the way — the space has no figures side, the licence, a platform that
    would prepare other pixels, an endpoint that states no run — 3 when the
    encoder is unreachable, 130 when a signal arrived and what was answered
    was written."""
    import threading

    from app import config, copy_state, cpu_limit, embeddings, figure_vectors as fv, licensing
    from app.collections import PLUGIN_REGISTRY
    from app.hold import collection as col, embedder as emb, figure_embed as fe, \
        land as landing, read_run, records as rec, runs as hold_runs, shard as shard_mod

    name, codex = col.resolve(a.root, a.collection, exact=True)
    if getattr(codex.space, "figures", None) is None and a.dry_run:
        return _figures_count_only(a, name, codex)
    fe.rule_of(codex)                   # a space with no figures side: refused before anything
    if not hold_runs.applies(codex):
        raise CodexError(f"{name}: a figure is written only from an answer whose run was "
                         f"validated (03 §3.3), and this Codex states no runs")
    # THE FIGURES PASS'S OWN LEASE, never the collection's write lock: it
    # writes the `figures` table, which the worker never touches, so it runs
    # beside the worker (a fetch goes on), while every other writer still
    # excludes it (app/hold/lock.py `FIGURES_LOCK`; München, 2026-12-17)
    local = rec.local_collection(a.root, name, codex)
    # EMBED OFF EMBEDS NO IMAGE (db.model_work_off: the one rule for every
    # model path of a collection; operator, 2026-12-18)
    from app import db as db_mod
    off = db_mod.model_work_off(local) if not a.dry_run else None
    if off:
        print(f"louise: {off} — its images are not embedded", file=sys.stderr)
        return 3 if db_mod.MODE_UNREAD in off else 2      # a lock waits (07 §7.7: deferred)
    _take_figures_lease(a.root, name)
    # embedding a figure is a USE of it (invariant 9)
    licensing.require_ack(local, use="this collection's figures are embedded")
    copy_state.require_in_use(a.root, name, codex, local, use="embedding its figures")

    snapshot = _latest_snapshot(a.root, name, a.snapshot)
    if a.shard:
        from app.hold import export as exp
        parts = [exp._shard_of(snapshot, a.shard)]
    elif a.slice:
        parts = [s for s in snapshot.shards if s.slice in set(a.slice)]
        if not parts:
            raise CodexError(f"{name}: snapshot {snapshot.snapshot_id} has no shard in "
                             f"{', '.join(a.slice)}")
    else:
        parts = sorted(snapshot.shards, key=lambda s: (s.slice, s.n))
    d = col.shard_dir_of(Path(a.root), name)
    renditions, _sliced = read_run._hooks(PLUGIN_REGISTRY.get(getattr(codex, "plugin", None)))

    place = fe.placer(local)

    def figures_for(s, held):
        records = landing.records_for(a.root, name, snapshot, f"{s.slice}/{s.n:05d}", None)
        return fe.figures_of(records, d / shard_mod.figures_path(s.slice, s.n),
                             renditions=renditions, place=place, held=held)

    holder = _lease_holder("hold figures embed")
    stop = _ModeStop(local) if not a.dry_run else threading.Event()
    seen: set = set()
    recipe = None
    embed = lambda images: []                       # noqa: E731 — a dry run asks nothing
    before_write = None
    if not a.dry_run:
        try:
            recipe = embeddings.figures_side(_recipe_for(codex, name))
        except emb.GateDeferred as e:
            print(f"louise: deferred: {e}", file=sys.stderr)
            return 3

        def asked(images):
            # `seen` gathers every run that answered this pass and is never
            # cleared: groups are asked `lanes` at a time, so a clear would drop
            # a run another group just named before its guard read it — the
            # guard then checks a superset, never less (invariant 1)
            try:
                return embeddings.embed_figures(images, recipe=recipe, runs=seen)
            except Exception as e:                   # noqa: BLE001
                raise emb.GateDeferred(f"the figure load {recipe.model} at {recipe.url} "
                                       f"could not embed: {e}") from e
        embed = _leasing(asked, recipe, holder=holder)
        from app import run_check

        def before_write():                          # noqa: F811
            run_check.guard(a.root, name, codex, recipe, set(seen), role="figures",
                            stop=stop.is_set, log=lambda m: print(m, file=sys.stderr))
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, lambda *_a: stop.set())
        except (ValueError, OSError):                # not the main thread
            pass

    faults = fe.read_faults(a.root, name)
    cores = cpu_limit.current().cores           # None: no limit; 0: paused (one thread)
    # the cores this process may use, not the host's (config.available_cpus)
    threads = config.available_cpus() if cores is None else max(1, int(cores))
    try:
        out = fe.build(
            codex, parts=parts, figures_for=figures_for, held=fv.held(local), embed=embed,
            write=lambda rows, replace: fv.write(local, rows, dim=codex.space.dim,
                                                 dtype=codex.space.dtype, replace=replace),
            drop=lambda ids: fv.drop(local, ids), kept=lambda ids: fv.vectors_of(local, ids),
            faults=faults, before_write=before_write,
            threads=threads, lanes=recipe.concurrency if recipe is not None else 1, stop=stop,
            log=lambda m: print(m, file=sys.stderr), dry_run=a.dry_run)
    except emb.GateDeferred as e:
        print(f"louise: deferred: {e}", file=sys.stderr)
        return 3
    finally:
        _release_lease(holder)
        if not a.dry_run:
            fe.write_faults(a.root, name, faults)
    if not out.interrupted and _figures_pass_is_whole(a, name, snapshot):
        import time as _time
        # the card's target (operator, 2026-12-17: the figures were missing
        # from the progress bar): every part of the latest snapshot was
        # read, so `seen` is whole — never one shard's or slice's count
        fe.write_progress(a.root, name, target=out.seen,
                          faulted=len(faults) if not a.dry_run else out.faulted + out.skipped_faults,
                          at=_time.time())
    if not a.dry_run and (out.written or out.dropped or out.moved) and not out.interrupted:
        print(f"  compacted   {fv.compact(local)}")
    what = "would embed" if a.dry_run else "embedded"
    print(f"{out.would_embed if a.dry_run else out.written} figure(s) {what} over {out.parts} part(s)"
          + (f", {out.replaced} replaced" if out.replaced else ""))
    print(f"  carried     {out.seen} figure(s) the parts name; the table holds {fv.count(local)}")
    if out.moved:
        print(f"  moved       {out.moved} row(s) whose record changed and figure did not: "
              f"placed again, the vector kept")
    if out.dropped:
        print(f"  dropped     {out.dropped} row(s) no record names any more")
    if out.faulted or out.skipped_faults:
        print(f"  faults      {out.faulted} new, {out.skipped_faults} kept from before "
              f"({fe.faults_path(a.root, name)})")
        for line in out.faults[:10]:
            print(f"    {line}", file=sys.stderr)
    if out.interrupted:
        why = getattr(stop, "off", None)
        if why:
            print(f"louise: {why} — set during the pass: stopped after the batch in flight, "
                  f"what was answered was written", file=sys.stderr)
            return 2
        print("  interrupted between requests; what was answered was written and a re-run "
              "continues (07 §7.7)", file=sys.stderr)
        return 130
    return 0


class _ModeStop:
    """`hold figures embed`'s stop: a signal, or the collection's embed mode
    turned "off" during the pass (`db.model_work_off`, asked at most every
    MODE_EVERY_S) — the pass then stops between requests, what was answered
    committed (invariant 2)."""

    MODE_EVERY_S = 30.0

    def __init__(self, collection) -> None:
        import threading
        self._event = threading.Event()
        self._collection = collection
        self._asked = 0.0
        self.off: str | None = None

    def set(self) -> None:
        self._event.set()

    def is_set(self) -> bool:
        import time as _time
        if self._event.is_set():
            return True
        now = _time.monotonic()
        if now - self._asked >= self.MODE_EVERY_S:
            self._asked = now
            from app import db as db_mod
            off = db_mod.model_work_off(self._collection, unread_is_off=False)
            if off:
                self.off = off
                self._event.set()
                return True
        return False

    def wait(self, timeout: float | None = None) -> bool:
        return self._event.wait(timeout) or self.is_set()


def _figures_count_only(a, name: str, codex) -> int:
    """`hold figures embed --dry-run` where the space has no figures side:
    nothing could be embedded, so the images the latest snapshot holds are
    counted for the card (`figure_embed.write_held`) and the reason said —
    the card's row for a collection made before the figures side was the
    default (operator, 2026-12-17). Exit 0; 2 where the records carry none."""
    import time as _time

    from app.hold import codex as codex_mod, figure_embed as fe
    if int(getattr(codex, "record_line", None) or 1) < codex_mod.FIGURES_FROM_LINE:
        raise CodexError(f"{name}: its records carry no figures (record_line "
                         f"{getattr(codex, 'record_line', None) or 1}, 09 §9.3): nothing to count")
    snapshot = _latest_snapshot(a.root, name, a.snapshot)
    # a snapshot that lists no container its SHARD holds counts 0 images and
    # is wrong, never "none held" (EUR-Lex5's 2026-11, 2026-12-17): said, and
    # nothing written to the card
    from app.hold import collection as col, snapshot as snap_mod
    shard_dir = col.shard_dir_of(Path(a.root), name)
    unlisted = snap_mod.figures_unlisted(shard_dir, codex, snapshot)
    if unlisted:
        raise CodexError(snap_mod.unlisted_said(name, shard_dir, codex, snapshot, unlisted))
    plates = fe.plates_of(snapshot)
    if _figures_pass_is_whole(a, name, snapshot):
        fe.write_held(a.root, name, plates=plates, snapshot_id=snapshot.snapshot_id, at=_time.time())
    print(f"0 figure(s) would embed: {name}'s space has no figures side (09 §9.3 `space.figures`); "
          f"it is re-created with one to embed them (docs/notes/figure-embeddings.md D7)")
    print(f"  held        {plates} distinct image(s) in snapshot {snapshot.snapshot_id}")
    return 0


def _figures_pass_is_whole(a, name: str, snapshot) -> bool:
    """A figures pass counted the card's target only when it read every
    part of the latest snapshot: no --shard, no --slice, and no older
    snapshot named (München's review of 5f4677f3)."""
    if getattr(a, "shard", None) or getattr(a, "slice", None):
        return False
    if not getattr(a, "snapshot", None):
        return True
    return snapshot.snapshot_id == _latest_snapshot(a.root, name).snapshot_id


def _snapshot_before(root, name, snapshot_id):
    """The snapshot before `snapshot_id` in this peer's copy, or None.

    Ids sort chronologically by construction (09 §9.4), so "before" is a
    name comparison and not a chain walk.
    """
    from app.hold import collection as col, snapshot as snap
    d = col.shard_dir_of(Path(root), name) / "snapshots"
    ids = sorted(p.stem for p in d.glob("*.json")
                 if not p.name.endswith(".sig.json")) if d.is_dir() else []
    earlier = [i for i in ids if i < snapshot_id]
    return snap.load(d / f"{earlier[-1]}.json") if earlier else None


def cmd_vectors_check(a) -> int:
    """`hold vectors check [--drop]` — 03 §3.2's `vectors-sample`, locally.

    Exit 0 on a pass, 1 on a fail, 3 when the encoder was unreachable or
    the sample turned up nothing to reproduce: 03 §3.1's third outcome is
    INCONCLUSIVE, "neither a failure nor a pass", and reporting that as a
    pass is the one outcome that would let an empty table certify itself.
    """
    import os

    from app import embeddings
    from app.hold import collection as col, embedder as emb, \
        records as rec, vectors_check as vck

    name, codex = col.resolve(a.root, a.collection)
    if getattr(a, "drop", False):          # a Namespace built by hand may lack it
        _take_write_lock(a.root, name, "hold vectors check --drop", exit_code=2)
    local = rec.local_collection(a.root, name, codex)
    # Invariant 9: the sample's text is embedded (and --drop deletes
    # vectors) — use of the corpus, as the retired `bundle resweep` was
    from app import licensing
    licensing.require_ack(local, use="its text is embedded to check its vectors")
    snapshot = _latest_snapshot(a.root, name, a.snapshot)

    embed = None
    try:
        recipe = _recipe_for(codex, name)
        embed = _checking_embed(a.root, name, codex, recipe)
    except emb.GateDeferred:
        pass

    _whole_quota()
    from app.hold import carry
    report = vck.check(
        codex, snapshot, seed=bytes.fromhex(a.seed) if a.seed else os.urandom(32),
        shard_tree=col.shard_dir_of(Path(a.root), name),
        vectors_for=lambda ids: embeddings.vectors_by_chunk_id(ids, collection=local),
        embed=embed, fraction=a.sample,
        # the rows emptied AND their documents marked not embedded, as
        # `dev drop-rows` does (carry.drop_and_reset, 2026-11-07)
        drop=(lambda ids: carry.drop_and_reset(
            local, ids, log=lambda m: print(f"[drop] {name}: {m}", file=sys.stderr)))
        if a.drop else None)

    print(f"{report.verdict.upper()}  {report.why}")
    print(f"  seed        {report.seed.hex()}")
    print(f"  tolerance   {report.tolerance}  quorum {report.min_pass}/{report.n}")
    for s in report.shards:
        print(f"  {s.verdict:<13} {s.shard}  {s.passed}/{s.checked} of "
              f"{s.sampled} drawn, median {s.median:.4f}, worst {s.worst:.4f}")
    for cid in report.failing:
        print(f"  failing     {cid}", file=sys.stderr)
    if report.verdict == vck.INCONCLUSIVE:
        return 3
    return 1 if report.verdict == vck.FAIL else 0


def _checking_embed(root, name, codex, recipe):
    """The encoder, for a CHECK (03 §3.3): "a check runs under a validated
    run. An answer that names another makes the check inconclusive." From
    Codex version 3; an older collection embeds as it always did
    (`app/run_check.py`: `checking`)."""
    from app import run_check
    return run_check.checking(root, name, codex, recipe,
                              log=lambda m: print(m, file=sys.stderr))


def _latest_snapshot(root, name, snapshot_id=None):
    """The named snapshot, or the latest this peer holds.

    Snapshot ids sort chronologically by construction (09 §9.4), so the
    last name IS the latest — no need to open every file to find out.
    """
    from app.hold import collection as col, shard as shard_mod, snapshot as snap
    d = col.shard_dir_of(Path(root), name) / "snapshots"
    if snapshot_id:
        p = col.shard_dir_of(Path(root), name) / shard_mod.snapshot_path(snapshot_id)
        if not p.is_file():
            raise CodexError(f"no snapshot {snapshot_id!r} in this copy")
        return snap.load(p)
    ids = sorted(p.stem for p in d.glob("*.json")
                 if not p.name.endswith(".sig.json")) if d.is_dir() else []
    if not ids:
        raise CodexError(
            f"{name} holds no snapshot; a sampled check draws over a "
            f"snapshot's shards (03 §3.2) and there is not one yet")
    return snap.load(d / f"{ids[-1]}.json")


def run_check(a):
    """`hold check`'s work (03 §3.2), shared with `share attest`: the plan
    run and every completed check attested. Returns (name, codex, snapshot,
    seed, report) with the attestation ids on the report."""
    import os

    from app import embeddings
    from app.hold import check as chk, collection as col, shard as shard_mod, \
        embedder as emb, records as rec

    name, codex = col.resolve(a.root, a.collection)
    local = rec.local_collection(a.root, name, codex)
    # Invariant 9: the plan embeds sampled text, and its attestations are
    # made to be exchanged — use of the corpus either way
    from app import licensing
    licensing.require_ack(local, use="its text is embedded to check it")
    snapshot = _latest_snapshot(a.root, name, a.snapshot)
    seed = bytes.fromhex(a.seed) if a.seed else os.urandom(32)

    reference = embed = recipe = None
    if codex.space is not None:
        # an annotations collection (02 §2.10) has no space: no reference,
        # nothing to embed, and its plan names no check that would
        member = a.root / name / "shard" / \
            shard_mod.calibration_paths(codex.space.calibration.set)[0]
        reference = _read_member(member)[0] if member.is_file() else None
        try:
            recipe = _recipe_for(codex, name)
            embed = _checking_embed(a.root, name, codex, recipe)
        except emb.GateDeferred:
            pass
    # `calibration` asks the run its own gate measured exact through the
    # answers that gate kept, after a tripwire asked now (run_check.check_answers)
    calibration_answers = None
    if embed is not None and recipe is not None:
        from app import run_check as _run_check

        def calibration_answers(root=a.root, name=name, codex=codex, recipe=recipe):
            return _run_check.check_answers(root, name, codex, recipe,
                                            log=lambda m: print(m, file=sys.stderr))

    # the run the snapshot's records were read from: an origin naming a unit
    # by the origin's own key is resolved in it (09 §9.5, amended 2026-11-17)
    from app.hold import origin_run as origin_run_mod
    run = origin_run_mod.run_of(codex, snapshot)
    origin_dir = _check_origin(a, codex, local=local, run=run)
    attest = _Attester(a.root, name, codex, snapshot)
    report = chk.run(
        a.root, name, codex, snapshot, seed=seed, keep=_kept_checks(a, name, codex, snapshot),
        checks=a.checks.split(",") if a.checks else None, sample=a.sample,
        embed=embed, reference=reference,
        reparse=_reparse_from(codex, name, origin_dir, run=run),
        reparse_many=_reparse_many_from(codex, name, origin_dir, run=run),
        origin_unit=_origin_unit_from(codex, name, origin_dir, run=run),
        weigh_unit=_weigh_from(codex, origin_dir),
        origin_bytes=(int(a.origin_mib) << 20) if getattr(a, "origin_mib", None) else None,
        against=_json(a.against) if getattr(a, "against", None) else None,
        only_shards=([s for s in a.shards.split(",") if s] if getattr(a, "shards", None) else None),
        live=getattr(a, "live", None),
        vectors_for=lambda ids: embeddings.vectors_by_chunk_id(
            ids, collection=local),
        origin_is_copy=_is_kept_copy(local, origin_dir, root=a.root, name=name),
        calibration_answers=calibration_answers,
        on_outcome=attest,
        log=lambda m: print(m, file=sys.stderr))
    report = dataclasses.replace(report, attestations=attest.written)
    return name, codex, snapshot, seed, report


class _Attester:
    """Each check's attestation written AS THE CHECK ENDS (`chk.run`'s
    `on_outcome`), not when the run ends: a run stopped at its bound or by a
    signal keeps what it proved (2026-12-18: wikidata's roots and chunks
    passed on 12-16 and the 3 h bound ended the run during the next check,
    so neither was written, and the copy stayed in quarantine). The key and
    the image are read at the first attestable outcome, and their notes
    said once, as before."""

    def __init__(self, root, name: str, codex, snapshot) -> None:
        self.root, self.name, self.codex, self.snapshot = root, name, codex, snapshot
        self.written: dict[str, str] = {}
        self._ready = False
        self._key = self._image = None

    def _prepare(self) -> None:
        self._ready = True
        from app.bundles import keys as node_keys
        try:
            self._key = node_keys.load_signing_key()
        except Exception as e:                          # noqa: BLE001
            # 07 §7.8: "`NODE_KEY_PATH` unset means this peer cannot sign …
            # import, check and search work without it". The report counts
            # on this peer alone, which is what §7.3 says it does.
            print(f"note: unsigned — {e}", file=sys.stderr)
            return
        # 09 §9.8: `platform_image` is "the image the verifier ran" — never
        # the Codex's, which it wrote until 2026-09-21 and so turned a new
        # image's equivalence failure into the collection's own (03 §3.4).
        # A process that cannot name its image attests nothing.
        from app.hold import equivalence
        self._image = equivalence.running_image()
        if self._image is None:
            print("note: unattested — this process does not know the image it "
                  "runs in (LOUISE_PLATFORM_IMAGE, which the deploy sets), and an "
                  "attestation names it (09 §9.8)", file=sys.stderr)

    def __call__(self, outcome) -> None:
        if not (outcome.attestable or outcome.kept):
            return
        if not self._ready:
            self._prepare()
        if self._key is None or self._image is None:
            return
        # by identity at each write, not by the name the check started under
        # (a scheduled check runs for hours; the gutenberg re-pin renamed its
        # collection meanwhile, 2026-10-20)
        name_now = col.where_now(self.root, self.name, self.codex.collection_id)
        if name_now is None:
            print(f"note: unattested — {self.name} is held under no name now (forgotten while it was "
                  f"checked); nothing written for {outcome.check}", file=sys.stderr)
            return
        if name_now != self.name:
            print(f"note: {self.name} was renamed {name_now} while it was checked; the attestations "
                  f"are kept there", file=sys.stderr)
            self.name = name_now
        from app.hold import check as chk
        one = chk.Report(self.codex.collection_id, self.snapshot.snapshot_id, self.snapshot.hash,
                         (outcome,))
        self.written.update(chk.write_attestations(
            self.root, name_now, one, self.codex, self.snapshot, self._key,
            platform_image=self._image, now=_utc_now()))


def _kept_checks(a, name: str, codex, snapshot):
    """`--keep-attested` (the scheduled check's first run of a snapshot): a
    check this peer's own PASS attestation of this very snapshot, younger than
    one cadence, already covers is reported from it and not run again (03
    §3.4, amended 2026-12-18; app/hold/seeded_checks.py `kept`). Without a
    key nothing of this peer's is held, and every check runs."""
    if not getattr(a, "keep_attested", False):
        return None
    from app import scheduled_checks
    from app.bundles import keys as node_keys
    from app.hold import envelope as env, seeded_checks
    try:
        key = node_keys.load_signing_key()
    except Exception:                                   # noqa: BLE001 — nothing of ours to keep
        return None
    return seeded_checks.kept(a.root, name, codex, snapshot, key_text=env.key_text(key.verify_key),
                              period_s=scheduled_checks.period_of(codex))


def _check_build(a) -> int:
    """`hold check <collection> --build` (07 §7.3; operator, 2026-11-25: "a
    consistency check shall be available also for whom is willing to create a
    compliant collection"): the BUILD's checks (app/build_check.py) — how the
    collection was made on this node, from its manifest, read-only; in no
    Codex, never attested. `--checks` names some of them. Exit 1 when one
    failed; an inconclusive one says why and is neither."""
    from app import build_check, collections as collections_mod
    name, _ = col.resolve(a.root, a.collection)
    c = collections_mod.by_name(name)
    if c is None:
        raise CodexError(f"{name}: no such collection on this node")
    try:
        verdicts = build_check.run(c, [x for x in (a.checks or "").split(",") if x] or None)
    except ValueError as e:
        raise CodexError(str(e)) from None
    _print({"collection": name, "build": [v.shown() for v in verdicts],
            "failed": [v.check for v in verdicts if v.result == build_check.FAIL]})
    return 1 if any(v.result == build_check.FAIL for v in verdicts) else 0


def cmd_check(a) -> int:
    """`hold check` — run the plan (03 §3.2) and attest what completed.

    Exit 0 when nothing failed, 1 when a check did. An INCONCLUSIVE check
    is neither (03 §3.1) and does not fail the run: it produces no
    attestation, is reported with its reason, and is retried.
    """
    from app.hold import check as chk
    if getattr(a, "build", False):
        return _check_build(a)
    _whole_quota()
    name, codex, snapshot, seed, report = run_check(a)
    written = report.attestations

    # 03 §3.6: an origin check that COULD NOT RUN yields no attestation, and
    # the operator who is asked to decide is shown "when it was last tried" —
    # so that, and only that, is noted in `state/`. Never sent, never a verdict.
    tried = report.outcome("records-vs-origin")
    if tried is not None and tried.result == chk.INCONCLUSIVE:
        from app import copy_state
        copy_state.note_origin_attempt(a.root, name, codex, why=tried.why, now=_utc_now())
    elif tried is not None:
        # a verdict: the note of an earlier attempt that could not run is gone
        from app import copy_state
        copy_state.clear_origin_attempt(a.root, name)

    if a.json:
        _print(report.to_json())
    else:
        print(f"{'PASS' if report.ok else 'FAIL'}  {name}  "
              f"snapshot {snapshot.snapshot_id}  seed {seed.hex()}")
        for o in report.outcomes:
            aid = written.get(o.check)
            print(f"  {o.result.upper():<13} {o.check:<18} {o.why}"
                  f"{f'  [{aid[:20]}…]' if aid else ''}")
        print(_issues_line(a.root, name, codex))
    return 0 if report.ok else 1


def _issues_line(root, name: str, codex) -> str:
    """THE ORIGIN'S INCONSISTENCIES, COUNTED PER CODE, on `hold check`'s own
    output by default (operator, 2026-11-26, of the orphan images: "Add this
    check to the collections' parsing consistency checks" — and a signal
    nobody is shown is no signal: until now the counts were in `hold
    collection show` and `hold issues list` only). The most frequent first.
    A count, never a verdict: it fails no check and writes nothing; one that
    cannot be read says so. The `--json` form is 09 §9.8's and is unchanged."""
    try:
        got = _issues_summary(root, name, codex)
    except Exception as e:   # noqa: BLE001 — a count never costs the check its report
        return f"  {'ISSUES':<13} not counted ({type(e).__name__})"
    by_code = sorted(got.get("by_code", {}).items(), key=lambda kv: (-kv[1]["documents"], kv[0]))
    if not by_code:
        return f"  {'ISSUES':<13} none recorded by the parses"
    return (f"  {'ISSUES':<13} {got['total']:,} recorded by the parses: "
            + "; ".join(f"{code} {v['documents']:,}" for code, v in by_code)
            + f"  (`louise hold issues list {name} --code <code>`)")


def _check_origin(a, codex, *, local=None, run: str | None = None):
    """The origin `hold check` re-parses from: the one given (`--origin`);
    else the Codex's own network origin, which `_reparse_from` reaches with
    none given; else, for the nightly check (`--origin-else`), the copy this
    node keeps — a re-parse that proves the parser and the copy agree and is
    said so (`check.Ctx.origin_is_copy`), never a pass of records-vs-origin.

    A DATED ONE-STREAM BZIP2 DUMP (app/acquire/block_origin.py) is asked by
    its blocks, which the copy's block index finds: the index is loaded, or
    built here — never on the worker's round path — on the cores the node
    allows. The nightly check builds it for at most `NIGHTLY_BUILD_S` and,
    while it is not whole, re-parses the kept copy as before and says why
    (the next night resumes the build); any other check builds it whole. A
    stop (SIGTERM, SIGINT) ends the build at its next step, its state
    written, and the command exits 130 (invariant 2)."""
    given = getattr(a, "origin_dir", None)
    if given:
        return given
    fallback = getattr(a, "origin_else", None)
    mo = _member_origin(codex)
    if mo is not None and callable(getattr(mo, "prepare", None)):
        import time

        from app import bz2_blocks
        from app.acquire import block_origin
        wanted = (str(a.checks).split(",") if getattr(a, "checks", None)
                  else list(getattr(getattr(codex, "validation", None), "checks", None) or ()))
        if not {"records-vs-origin", "image-equivalence"} & set(wanted):
            return None                     # nothing re-parsed from the origin: no index to build
        copy = fallback or _kept_copy_dir(a, local)
        deadline = time.monotonic() + block_origin.NIGHTLY_BUILD_S if fallback else None
        with _graceful_stop() as stop:
            try:
                why = mo.prepare(copy, run, stop=stop.is_set, deadline=deadline,
                                 log=lambda m: print(m, file=sys.stderr))
            except bz2_blocks.Incomplete as e:
                print(f"note: {e}", file=sys.stderr)
                raise Stopped("SIGTERM") from None
        if why is not None:
            how = "by its blocks" if isinstance(mo, block_origin.BlockOrigin) else "by Range"
            print(f"note: records-vs-origin cannot ask the origin {how}: {why}"
                  + ("; the copy this node keeps is re-parsed meanwhile" if fallback else ""), file=sys.stderr)
            if fallback:
                return fallback
        return None
    if fallback and mo is None:
        return fallback
    return None


def _kept_copy_dir(a, local):
    """The copy this node keeps of a collection's origin, for a check by hand
    (the nightly names it, `--origin-else`): the local side's corpus where it
    names one, the collection's file's (`collections.by_name`), else the
    collection's own `<root>/<name>/origin` (collections.origin_dir) — the
    first that is a directory, or None."""
    from pathlib import Path

    from app import collections as collections_mod
    name = getattr(local, "name", None) or getattr(a, "collection", None)
    found = [getattr(local, "corpus_dir", None)]
    try:
        c = collections_mod.by_name(name) if name else None
    except Exception:                                   # noqa: BLE001 — another place to look, not a fault
        c = None
    found.append(getattr(c, "corpus_dir", None))
    root = getattr(a, "root", None)
    found.append((Path(root) if root is not None else collections_mod.louise_root() / "collections")
                 / str(name) / "origin")
    for d in found:
        if d and Path(d).is_dir():
            return Path(d)
    return None


def _is_kept_copy(local, origin_dir, *, root=None, name: str | None = None) -> bool:
    """`origin_dir` is the copy this node keeps of the collection's origin, so
    a re-parse from it says nothing of the origin (`check.Ctx.origin_is_copy`).

    THE KEPT COPY IS FOUND, NEVER ASSUMED ABSENT (2026-11-17): `hold records
    check` builds its local side with no corpus directory, so the first form
    of this test (7682c22) compared against None, swallowed the TypeError and
    answered "not the copy" for every check, and every re-parse of a kept
    copy since 2026-11-14 was recorded as a PASS (wikipedia's, München). The
    copy is the local side's corpus where it names one, and the collection's
    own `<root>/<name>/origin` (collections.origin_dir) always. It is known by
    PHYSICAL identity (CLAUDE.md): the same directory by its resolved path,
    by device and inode (a second mount of it), or one inside the other."""
    import os
    from pathlib import Path
    if not origin_dir:
        return False
    kept: list[Path] = []
    if getattr(local, "corpus_dir", None):
        kept.append(Path(local.corpus_dir))
    if root is not None and name:
        kept.append(Path(root) / name / "origin")
    try:
        given = Path(origin_dir).resolve()
        given_id = os.stat(given)
    except (OSError, TypeError, ValueError):
        return False
    for k in kept:
        try:
            k = k.resolve()
            k_id = os.stat(k)
        except (OSError, ValueError):
            continue
        if given == k or given.is_relative_to(k) or k.is_relative_to(given):
            return True
        if (given_id.st_dev, given_id.st_ino) == (k_id.st_dev, k_id.st_ino):
            return True
    return False


def _reparse_from(codex, name: str, origin_dir, *, run: str | None = None):
    """`(uid, origin locator) -> the record line that origin produces now`.

    `run`: the dump run the snapshot's records were read from (09 §9.4
    `origin_run`, else the Codex's), in which an origin naming its unit by
    the origin's own key is resolved (09 §9.5, amended 2026-11-17).

    03 §3.2 wants the origin "re-fetched … and re-parsed with the Codex's
    toolchain". `origin_dir` is that origin as a local base — a fresh
    mirror, a re-download, or the corpus directory itself. The last is
    weaker and worth naming: re-parsing the copy we kept proves the parser
    is deterministic and that the line matches the bytes on disk, not that
    those bytes are still what the origin serves. It is what an offline
    peer can do, and `origin_hash` is what makes even that meaningful.
    """
    from pathlib import Path

    from app import plugin_io
    from app.pack import build as pack_build, records as pack_records

    prepare = None
    if origin_dir:
        base = Path(origin_dir)
    else:
        # no local origin given: a Codex whose `origin.unit` is `index-page`
        # re-fetches each sampled record's MEMBER by Range into a temporary
        # base (app/acquire/member_origin.py; 02 §2.3; review §3.10); one of
        # a directory per document, its files by the plugin's own transport
        # (app/acquire/file_origin.py: a copy fetched as a SHARD)
        mo = _member_origin(codex)
        if mo is None:
            return None
        if mo.base is None:
            # a block origin with no copy to place its records in (it says
            # why): nothing re-fetched, each record unreachable for that reason
            why = getattr(mo, "why_not", None) or "the origin cannot be read here"

            def unplaced(uid: str, locator: str) -> bytes:
                from app.hold.check import OriginAway
                raise OriginAway(why)
            return unplaced
        base, prepare = mo.base, mo.materialise
    # THE CODEX COMES WITH IT. 03 §3.2 asks for the origin "re-parsed with
    # the Codex's toolchain", and two of the things that decides are in the
    # Codex and nowhere else: the layer rules (invariant 1) and
    # `record_line` — a shape-2 collection writes `figures` on every line,
    # so a re-parse that produced shape 1 would differ from every record it
    # was checking and report the whole sample as failing.
    collection = _reparse_collection(codex, name, base)
    plugin = collection.plugin_instance()

    def reparse(uid: str, locator: str) -> bytes:
        if prepare is not None:
            prepare(locator)
        local, path = plugin_io.local_locator(plugin, locator, base, run=run)
        if not local.exists():
            raise FileNotFoundError(str(local))
        row = {"uid": uid, "native_id": uid.rsplit(":", 1)[-1], "path": path}
        record, _layer, _blob, _plates = pack_build._record_of(
            collection, plugin, row)
        return pack_records.canonical_line(
            record, record_line=int(getattr(codex, "record_line", 1) or 1))

    return reparse


def _reparse_collection(codex, name: str, base):
    """The collection a re-parse runs as: the origin at `base`, the Codex's
    layers and record shape (`_reparse_from` explains why both)."""
    from pathlib import Path

    from app import collections as collections_mod, layers as layers_mod
    base = Path(base)
    return collections_mod.Collection(
        name=name, plugin=codex.plugin, profile=None,
        embed_mode_default=None, corpus_dir=base,
        manifest_path=base / "manifest.sqlite", fts_dir=base,
        lance_dir=base, acquire_enabled=False, license_ack=None,
        layers=layers_mod.layers_for(codex), codex=codex)


#: records handed to the parse pool per page by `_reparse_many_from`
REPARSE_PAGE = 256


def _reparse_many_from(codex, name: str, origin_dir, *, run: str | None = None):
    """`Ctx.reparse_many` for a LOCAL origin: the comparisons of
    `records-vs-origin` in the parse pool's processes, in order (CLAUDE.md,
    multi-core — one wikidata check ran at 38 records/s on one core, ~27 h;
    München, 2026-11-01). The pool's window, profile cap, watchdog and
    fallback are `parallel.compute_pages`'. None for a network origin: its
    members are fetched under this process's transfer budget, and children
    fetching at once would each draw a budget of their own (invariant 5)."""
    from collections import deque

    from app import parallel
    if not origin_dir:
        # a one-stream dump asked by its blocks (app/acquire/block_origin.py):
        # the blocks compared here, under this process's budget, and the
        # records whose blocks are the origin's re-parsed from the copy in
        # the pool — the comparison below, over the copy
        mo = _member_origin(codex)
        with_local = getattr(mo, "many_with", None)
        if with_local is None or getattr(mo, "base", None) is None:
            return None
        return with_local(_reparse_many_from(codex, name, mo.base, run=run))
    collection = _reparse_collection(codex, name, origin_dir)

    def many(items):
        pending: deque = deque()

        def pages():
            page: list[dict] = []
            for uid, locator, line in items:
                page.append({"uid": uid, "locator": locator, "line": line, "run": run})
                if len(page) >= REPARSE_PAGE:
                    pending.append(page)
                    yield page
                    page = []
            if page:
                pending.append(page)
                yield page
        for results in parallel.compute_pages("origin-line", collection, pages()):
            page = pending.popleft()
            for row, (ok, value) in zip(page, results):
                if ok:
                    yield row["uid"], value, None
                elif value.get("type") == "FileNotFoundError":
                    yield row["uid"], "unreachable", None
                else:
                    yield row["uid"], "errored", f"{row['uid']}: {value.get('type')}: {value.get('msg')}"[:200]
    return many


_member_origins: dict = {}


def _member_origin(codex):
    """One network origin per Codex for a run — its members by Range
    (app/acquire/member_origin.py) or its documents' files
    (app/acquire/file_origin.py): `_reparse_from`, `_origin_unit_from` and
    `_weigh_from` share its listings and its temporary base."""
    from app.acquire import block_origin, file_origin, member_origin, range_origin, unit_origin
    key = getattr(codex, "collection_id", id(codex))
    if key not in _member_origins:
        # by what the spec declares: zip members, a mirror tree, a unit its
        # UnitFetcher fetches again (app/acquire/unit_origin.py), the
        # blocks of a dated one-stream bzip2 dump (app/acquire/block_origin.py),
        # or the byte ranges a plugin says a record reads of a dated run's
        # container files (app/acquire/range_origin.py)
        _member_origins[key] = (member_origin.for_codex(codex) or file_origin.for_codex(codex)
                                or unit_origin.for_codex(codex) or block_origin.for_codex(codex)
                                or range_origin.for_codex(codex))
    return _member_origins[key]


def _weigh_from(codex, origin_dir):
    """`origin unit -> its size`, for a network origin that weighs a unit
    only when the check's bound reaches it (a listing per unit); None for a
    local origin, which `_origin_unit_from` weighs by `stat`."""
    if origin_dir:
        return None
    mo = _member_origin(codex)
    return getattr(mo, "weigh", None)


def _origin_unit_from(codex, name: str, origin_dir, *, run: str | None = None):
    """`origin locator -> (the origin file it points into, its size in bytes)`,
    for `records-vs-origin`'s bound (app/hold/check.py: `ORIGIN_BYTES`). With
    the origin as a local base the size is the file's; a file that is not
    there has none, and its records are reported as not there, as before."""
    if not origin_dir:
        mo = _member_origin(codex)
        return mo.unit if mo is not None else None
    from pathlib import Path

    from app import collections as collections_mod, plugin_io
    base = Path(origin_dir)
    plugin = collections_mod.PLUGIN_REGISTRY[codex.plugin]
    version = getattr(getattr(codex, "parser", None), "version", None)
    if version is not None:
        plugin = collections_mod.plugin_at(plugin, int(version)) or plugin
    #: an origin resolved in a run is weighed in that run's files
    in_run = {"run": run} if run else {}
    # WHAT A VERIFIER READS, where the plugin can say (03 §3.2 amended
    # 2026-11-17): a Range-readable piece by its range, a piece its units
    # share once (wikipedia: a page's stream, its run's index and page_props)
    weigher = plugin_io.origin_weigher(plugin, base, run=run)
    if weigher is not None:
        return weigher

    # ONE `stat` PER FILE, NOT PER RECORD. Measured on the node (pubmed,
    # 2026-09-20): 1,998,732 sampled records point into 651 files, and weighing
    # the file again for every record took 51 s of a check that reads the
    # shards themselves in 34. A unit and its size depend on the locator's file
    # part alone — what comes after §9.5's `#` is a member inside it.
    seg = getattr(plugin, "LOCATOR_SEGMENT_SEP", None)
    weighed: dict[str, tuple[str, int | None]] = {}

    def origin_unit(locator: str) -> tuple[str, int | None]:
        # the FILES of every piece: wikipedia's page_props segment (parser 5)
        # puts a piece in nearly every locator, and a key with the members in
        # it would weigh each record again
        pieces = locator.split(seg) if seg and seg in locator else [locator]
        key = (seg or "").join(p.partition(plugin_io.DEFAULT_MEMBER_SEP)[0] for p in pieces)
        if key not in weighed:
            weighed[key] = plugin_io.origin_unit(plugin, locator, base, **in_run)
        return weighed[key]

    return origin_unit


def cmd_records_check(a) -> int:
    """`hold records check` — 07 §7.3's alias, with `records` included.

    "`records check` is `hold check --checks roots,records[,
    records-vs-origin][,origin-seal]` and nothing else — `records` (03
    §3.2) is the only local check that proves what is inside a shard
    rather than that the file matches the snapshot, and leaving it out
    made `--sample F` on this command affect nothing unless `--origin`
    was given."
    """
    checks = ["roots", "records"]
    if a.origin_dir:
        checks.append("records-vs-origin")
    if getattr(a, "seal", False):
        checks.append("origin-seal")
    a.checks = ",".join(checks)
    # `--shards SLICE/NNNNN …` (2026-11-17): the parts named, in place of the
    # seeded sample — `hold check --shards`'s comma form taken too
    named = getattr(a, "shards", None)
    if isinstance(named, (list, tuple)):
        a.shards = ",".join(x for tok in named for x in str(tok).split(",") if x)
    return cmd_check(a)


def cmd_records_seal(a) -> int:
    """`hold records seal <collection> <snapshot> --files DIR --trusted-list
    FILE --lotl FILE --lotl-signers FILE` (07 §7.3; 03 §3.7; 09 §9.15): the
    certifier's capture of the seals' evidence. The lists first: the LOTL
    verified by a certificate the Official Journal announced, the national
    list by one the LOTL's pointer for its territory names — a list is
    trusted for who signed it, not for its hash — both kept by their hash.
    Then one entry per sealed file under DIR, its revocation responses
    embedded, given (`--revocation`) or asked of each certificate's
    responder now (`--fetch-revocation`, on the budget), each entry
    validated in archival mode BEFORE the member is written — hard-fail on
    revocation when it carries any: a seal that does not validate is
    refused, never recorded."""
    import time
    from app.hold import revocation as rev, seals, tsl
    root = _collections_root(a)
    name, codex = col.resolve(root, a.collection, exact=True)
    if codex.publication != "certified":
        raise CodexError(f"{name}: an open collection carries no seals (09 §9.15)")
    tl_bytes = Path(a.trusted_list).read_bytes()
    lotl_bytes = Path(a.lotl).read_bytes()
    try:
        lotl_said = tsl.verify_lotl(lotl_bytes, tsl.load_certificates(Path(a.lotl_signers).read_bytes()))
        tl_said = tsl.verify_against_lotl(tl_bytes, lotl_bytes)
    except tsl.XmlSigError as e:
        raise CodexError(f"seals not written — {e}") from None
    tl_digest, _ = seals.keep_trusted_list(root, name, tl_bytes)
    lotl_digest, _ = seals.keep_trusted_list(root, name, lotl_bytes)
    anchors = seals.anchors_from_trusted_list(tl_bytes)
    if not anchors:
        raise CodexError(f"{a.trusted_list}: the trusted list grants no CA; nothing could validate against it")
    given = []
    for f in a.revocation or []:
        raw = Path(f).read_bytes()
        e = rev.entry("ocsp", raw) or rev.entry("crl", raw)
        if e is None:
            raise CodexError(f"{f}: neither an OCSP response nor a CRL")
        given.append(e)
    files = sorted(p for p in Path(a.files).rglob("*") if p.is_file())
    if not files:
        raise CodexError(f"no sealed file under {a.files}")
    entries, refused = [], []
    fetched: dict[tuple, tuple] = {}
    now = time.time()
    for p in files:
        try:
            e = seals.capture(p, format=a.format, now=now, revocation=given,
                              trusted_list={"lotl_sha256": lotl_digest, "tl_sha256": tl_digest, "url": a.url or ""})
            if a.fetch_revocation:
                key = tuple(e["chain"])
                if key not in fetched:
                    fetched[key] = rev.fetch([seals._unb64(c, "chain") for c in e["chain"]], anchors)
                got, unanswered = fetched[key]
                if unanswered:
                    raise seals.SealError(f"no revocation responder answered for {', '.join(unanswered)[:300]}")
                e["revocation"] = rev.merge(e["revocation"], got)
            e["revocation"] = rev.relevant(e["revocation"], [seals._unb64(c, "chain") for c in e["chain"]])
            got = seals.validate(e, anchors=anchors)
        except seals.SealError as ex:
            refused.append(f"{p.name}: {ex}")
            continue
        if not got["ok"]:
            refused.append(f"{p.name}: {got['why']}")
            continue
        entries.append(e)
    if refused:
        raise CodexError("seals not written — " + "; ".join(refused)[:1500])
    path = seals.write(col.shard_dir_of(root, name), codex, a.snapshot, entries)
    _print({"collection_id": codex.collection_id, "snapshot_id": a.snapshot, "entries": len(entries),
            "trusted_list": tl_digest, "lotl": lotl_digest, "trusted_list_signed_by": tl_said["signer"],
            "lotl_signed_by": lotl_said["signer"],
            "revocation": sum(len(e["revocation"]) for e in entries), "path": str(path)})
    return 0


def _admission_limits():
    """`platform.toml`'s `[admission]`, or 08 §8.2's defaults."""
    from app import platform_config
    from app.hold import admission as adms
    c = platform_config.load().admission
    return adms.Limits(bytes_per_hour=c.bytes_per_hour,
                       objects_per_hour=c.objects_per_hour,
                       queue_bytes=c.queue_bytes)


def _bundle_bytes(src) -> int:
    """What this bundle costs the hourly allowance: its four files (09
    §9.7), not the header's `parquet_bytes` alone."""
    from app.hold import bundle as bd
    return sum((src / n).stat().st_size for n in bd.FILES
               if (src / n).is_file())


def _read_member(member):
    """`(vectors, envelope)` — 09 §9.12's two tensors, read once."""
    from safetensors.numpy import load_file
    tensors = load_file(str(member))
    for want in ("vectors", "envelope"):
        if want not in tensors:
            raise CodexError(f"{member.name}: no `{want}` tensor (09 §9.12)")
    return tensors["vectors"].tolist(), tensors["envelope"]


def cmd_embedder_check(a) -> int:
    """`hold embedder check <embedder>` — the calibration gate of 03 §3.3,
    PER EMBEDDER (operator, 2026-12-05: "The gate is per embedder, not per
    collection"; 2026-12-06: "delete any trace of the per collection
    gating").

    `<embedder>` is the encoder's model as the collection files name it
    (`embed_model`), or any held collection on it. ONE call gates the
    embedder for every held collection on it: the run is measured once, on
    the collection with the longest window (its sweep covers every other's),
    and every other collection's statement is that run's answers judged
    against its own reference — the answers kept on the node
    (app/hold/gate_answers.py), so the encoder is asked only for a request
    the run never answered. `collection new` gates its one new collection the
    same way (`only`).

    Exit 0 when every collection checked passed, 1 when one failed, 2 for a
    rule in the way, 3 when the encoder could not be asked: 03 §3.1's third
    outcome is INCONCLUSIVE, "neither a failure nor a pass", and 07 §7.7
    reserves 3 for exactly that. A deferral ends the call: the next
    collection would meet the same encoder.

    A MEMBER THE WORKER HOLDS IS SKIPPED, said, and the next one measured
    (München, 2026-12-11: the call exited 3 at the first member the worker
    held, so a hand gate of a paused collection sorted after it never got
    through). The worker gates what it holds itself — its settle asks every
    held version-3 collection after a run change. The collection NAMED on
    the command line is never skipped: held, the call exits 3 as before,
    naming the holder (`node pause <collection>` releases it). Nothing left
    to check: 3.
    """
    # a CANDIDATE model (`--model`, `--query-model`) is gated for the one
    # collection named: no held collection is on it yet
    members = _embedder_members(a.root, a.collection,
                                only=bool(getattr(a, "only", False) or getattr(a, "model", None)
                                          or getattr(a, "query_model", None)))
    if isinstance(members, int):
        return members
    from app.hold import lock as lock_mod
    named = _named_collection(a.root, a.collection)
    worst, checked, skipped = 0, 0, []
    for name, codex, roles in members:
        if len(members) > 1:
            print(f"== {name}" + (f" ({', '.join(roles)})" if roles else "")
                  + ("" if checked else "  — the embedder's gate"))
        try:
            rc = _embedder_check_one(a, name, codex, served=checked > 0, roles=roles)
        except lock_mod.Held as e:
            if len(members) == 1 or name == named or e.holder.get("what") != lock_mod.WORKER:
                raise
            print(f"  skipped     the worker holds {name}: it gates it itself after a run change "
                  f"(`node pause {name}` to gate it here)")
            skipped.append(name)
            continue
        checked += 1
        worst = max(worst, rc)
        if rc == 3:
            break
    if skipped and not checked:
        worst = 3
    if len(members) > 1:
        print(f"{'PASS' if worst == 0 else 'NOT ALL PASSED'}  "
              + (f"{checked} of {len(members)} collection(s) on the embedder checked, one gate of its run; "
                 f"skipped, held by the worker: {', '.join(skipped)}" if skipped else
                 f"{len(members)} collection(s) on the embedder, one gate of its run"))
    return worst


def _named_collection(root, arg: str) -> str | None:
    """The held collection `arg` names, or None where it names an embedder."""
    from app.hold import collection as col
    try:
        return col.resolve(Path(root) if root else _default_root(), arg)[0]
    except Exception:       # noqa: BLE001 — an embedder's model name
        return None


def _embedders_of(name: str, codex) -> dict[str, str]:
    """{role: model} — the embedder each side of the collection asks, as its
    file names it (the document side's `embed_model`, the query side's
    `query_model` where the space has one); empty where the file names none."""
    from app import embeddings
    try:
        recipe = _recipe_for(codex, name)
        doc = getattr(recipe, "model", None)
        out = {"document": doc} if doc else {}
        if codex.space.query.encoder is not None:
            q = getattr(embeddings._side(recipe, True), "model", None)
            if q:
                out["query"] = q
        if getattr(codex.space, "figures", None) is not None:
            # the figure load (09 §9.3 `space.figures`): the file's
            # `figures_model`, else the encoder's name with -figures
            out["figures"] = embeddings.figures_model_of(recipe)
    except Exception:       # noqa: BLE001 — no file, no encoder named: on no embedder,
        return {}           # and the collection is checked alone (its refusal says why)
    return out


def _embedder_members(root, arg: str, *, only: bool = False):
    """The held collections a gate of `arg` covers, each with the sides
    (roles) that ask the embedder, the run measured on the first: `arg` an
    embedder's model name (a document or a query model), or a held
    collection — its embedders, or the collection alone with `only`. Ordered
    by window, longest first (`runs.carrier` carries a sweep only to windows
    it reached), then a collection that already holds statements (its
    statement of the run, when it has one, is taken and re-checked rather
    than the run measured again), then name. An int (exit 2) where nothing
    is held on it."""
    from app.hold import collection as col
    from app.hold import runs as hold_runs
    root = Path(root) if root else _default_root()
    try:
        name, codex = col.resolve(root, arg)
    except Exception:       # noqa: BLE001 — not a collection: an embedder's name
        name, codex = None, None
    if name is not None and (only or not hold_runs.applies(codex)):
        return [(name, codex, None)]
    models = set(_embedders_of(name, codex).values()) if name is not None else {arg}
    if not models:
        return [(name, codex, None)]         # its own refusal says why (no encoder named)
    members = []
    for n, c in col._held(root):
        if not hold_runs.applies(c):
            continue
        roles = [r for r, m in _embedders_of(n, c).items() if m in models]
        if roles:
            members.append((n, c, roles))
    if not members:
        print(f"louise: no held collection embeds with {arg!r}: name a collection, or a model "
              f"its file names (`embed_model`, `query_model`)", file=sys.stderr)
        return 2
    def stated(n: str) -> bool:
        return any((root / n / "state" / "calibration").glob("*.json"))
    return sorted(members, key=lambda m: (-int(m[1].space.ctx), not stated(m[0]), m[0]))


def _embedder_check_one(a, name: str, codex, *, served: bool = False,
                        roles: list[str] | None = None) -> int:
    """One collection of the embedder's gate, on the sides that ask it
    (`roles`, all where None). `served`: the embedder's run was asked
    earlier in this call, so what this collection asks of it is taken from
    the run's kept answers where it is the same request."""
    from app.hold import embedder as emb, runs as hold_runs
    _take_write_lock(a.root, name, "hold embedder check")     # it writes a statement (07 §7.7)
    if hold_runs.applies(codex):
        return _embedder_check_runs(a, name, codex, served=served, only_roles=roles)
    if a.model or a.query_model:
        print(f"louise: {name} is a Codex version {codex.version} collection: a candidate "
              f"model is gated as a RUN, and only a version-3 collection states runs",
              file=sys.stderr)
        return 2
    try:
        run, codex = _gate(a)
    except emb.GateDeferred as e:
        print(f"louise: deferred: {e}", file=sys.stderr)
        return 3
    verdict = "PASS" if run.ok else "FAIL"
    print(f"{verdict}  {run.why()}")
    print(f"  space       {run.space_id[:23]}…")
    print(f"  encoder     {codex.space.encoder.label or cx.encoder_field(codex)[1][:23]}")
    print(f"  tolerance   {run.tolerance}")
    print(f"  seed        {run.seed.hex()}")
    print(f"  sampled     {len(run.sampled)} of 512, worst {run.worst:.4f}, "
          f"median {run.median:.4f}")
    print(f"  whole set   worst {min(run.all_cosines):.4f}, "
          f"median {__import__('statistics').median(run.all_cosines):.4f}")
    print(f"  benchmark   {run.tokens_per_s} tokens/s")
    if not run.ok:
        return 1
    if a.accept:
        _write_statement(a, run, codex)
    return 0


def _space_statement(root, name: str, codex, recipe, role: str, *, serve: bool = False) -> dict | None:
    """The space's passing statement for the run answering now, taken as
    the worker takes it (`run_check._look`): this collection's or another's
    of the same space (`runs.statements_for_space`, one borrowed is one
    kept), at the batching this peer contributes (`runs.check`, #574), then
    its sixteen texts re-checked on this load (`run_check.recheck`). None
    where there is none to take, or anything stands in the way: the gate
    measures, as it always did.

    NeuRIS's `new`, 2026-11-12: step 5 measured for 27 minutes, reloading
    the shared Nemotron three times, a run the space had validated hours
    before for normattiva-nemo — the redundant gate the operator named that
    morning, by the command line's door."""
    from app import run_check
    from app.hold import runs as hold_runs
    try:
        query = role == "query"
        run_id = run_check.answering_run(recipe, query=query,
                                         probe_item=run_check.probe_for(codex, role))
        who = run_check.signer()
        # `serve`: the embedder's run was asked earlier in this call, so its
        # sixteen are not asked of it again for this space (gate_answers)
        from app.hold import gate_answers
        carried = (hold_runs.carrier(root, name, codex, role, run_id, signer=who, loads_wanted=1)
                   if serve else None)
        with gate_answers.session(root, run_id, serve=carried is not None,
                                  batches=bool(carried is not None and carried.batch_invariant)):
            return _space_statement_of(root, name, codex, recipe, role, run_id, who)
    except Exception:                       # noqa: BLE001 — nothing taken: the gate decides
        return None


def _space_statement_of(root, name: str, codex, recipe, role: str, run_id: str, who) -> dict | None:
    from app import run_check
    from app.hold import runs as hold_runs
    query = role == "query"
    try:
        if query:
            kept = hold_runs.statements_for_space(root, name, codex, role, signer=who)
            if run_id not in kept or not hold_runs.passing(kept[run_id], codex):
                return None
        else:
            hold_runs.check(root, name, codex, {run_id}, signer=who, role=role,
                            batched=run_check.batched(recipe),
                            contributes=run_check.contributing(recipe),
                            parks=run_check.parks_now(recipe))
        if not run_check.recheck(root, name, codex, recipe, run_id, role=role):
            return None                     # set aside: the gate measures from scratch
        return hold_runs.statements_for_space(root, name, codex, role, signer=who).get(run_id)
    except Exception:                       # noqa: BLE001 — nothing taken: the gate decides
        return None


def _embedder_check_runs(a, name, codex, *, served: bool = False,
                         only_roles: list[str] | None = None) -> int:
    """`hold embedder check` for a version-3 collection: the gate against
    THE RUN THAT ANSWERS NOW, for the document encoder and — in an
    asymmetric space — the query encoder, each a run of its own (03 §3.3).

    The statement is kept either way, one per run and role under
    `state/calibration/` (07 §7.3), so `--accept` has nothing left to do: a
    pass needs nobody's word, and a failure is kept so the run is not tried
    again against the same set. Exit 0 when every role passed, 1 when one
    failed, 2 when the endpoint states no run, 3 when it could not be asked.
    """
    from app import run_check
    from app.hold import embedder as emb, runs as hold_runs

    # THE FIGURES ROLE (03 §3.3, 09 §9.12; 2026-12-13): a space that embeds
    # its records' figures gates the figure load as a run of its own
    roles = (["document"] + (["query"] if codex.space.query.encoder is not None else [])
             + (["figures"] if getattr(codex.space, "figures", None) is not None else []))
    if only_roles is not None:
        roles = [r for r in roles if r in only_roles]
    # THE MEMBER FIRST, before the encoder is even looked for: without it
    # there is nothing to compare against, which is a rule in the way (exit
    # 2) and never a deferral. Asked in the other order, a node with no
    # encoder configured read "deferred" for a SHARD that had lost its member
    # — found on the reference node, where the test that holds this ran with
    # no collection file beside it (2026-09-19).
    for role in roles:
        run_check.reference(a.root, name, codex, role)
    if a.query_model and "query" not in roles:
        print(f"louise: {name}: --query-model names a query side, and this space has none "
              f"(its questions are embedded by the document encoder)", file=sys.stderr)
        return 2
    try:
        recipe = _as_candidate(_recipe_for(codex, name), a)
    except emb.GateDeferred as e:
        print(f"louise: deferred: {e}", file=sys.stderr)
        return 3
    worst = 0
    from app import embeddings, encoder_use
    for role in roles:
        passes: list = []
        taken = None
        # the figure load is asked as the figures side (`embeddings.figures_side`)
        side = embeddings.figures_side(recipe) if role == "figures" else recipe
        try:
            # leased for the whole gate: the worker's idle sweep leaves it loaded
            with encoder_use.held(side, query=role == "query", collection=name,
                                  holder=_lease_holder("hold embedder check")):
                if not getattr(a, "remeasure", False):
                    taken = _space_statement(a.root, name, codex, side, role, serve=served)
                body = taken or run_check.validate(a.root, name, codex, side, role=role,
                                                   on_run=passes.append,
                                                   carry=not getattr(a, "remeasure", False))
        except emb.GateDeferred as e:
            print(f"louise: deferred: {role}: {e}", file=sys.stderr)
            return 3
        ok = hold_runs.passing(body, codex)
        print(f"{'PASS' if ok else 'FAIL'}  {role}")
        if taken is not None:
            print("  taken       the space's statement for this run, as the worker takes it "
                  "(03 §3.3: a pass validates the run for the space); its sixteen texts "
                  "re-checked on this load. `--remeasure` gates it again")
        print(f"  space       {body['space_id'][:23]}…")
        print(f"  run         {body['run']}")
        print(f"  engine      {body['engine'].get('image', '')[:60]}")
        print(f"  driver      {body['driver']}")
        print(f"  tolerance   {codex.space.tolerance}")
        print(f"  sampled     {body['passed']} of {len(body['sampled'])} passed, "
              f"worst {body['worst']}, median {body['median']}")
        for run in passes:                  # all 512 against the reference: the
            print(f"  whole set   worst {min(run.all_cosines):.6f}, "      # cross-vendor table's row
                  f"median {__import__('statistics').median(run.all_cosines):.6f}, "
                  f"below 0.995: {sum(c < 0.995 for c in run.all_cosines)} of {len(run.all_cosines)}")
        if "exactness" in body:
            print(f"  exactness   {body['exactness']}, {body['loads']} fresh load(s), "
                  f"closest answers {body['load_variation']}")
        # THE GATE PER EMBEDDER (operator, 2026-12-05): the run's own
        # measurements carried from another collection's full gate of it
        carried = None if taken is not None else hold_runs.carried_measured(a.root, name, role, body["run"])
        if carried and carried.get("from"):
            print(f"  embedder    this run was gated under {carried['from']}: its {carried.get('loads')} "
                  f"fresh load(s), {carried.get('contexts')} fresh context(s)"
                  + (f", {carried['parks']} park cycles" if carried.get("parks") else "")
                  + " and its answers, judged here against this space's reference (the gate per "
                  "embedder, 03 §3.3); `--remeasure` asks the encoder again")
        # the fresh contexts, counted by the engine: the signed statement's
        # (version 6), else the pass's own; a report that carries neither says none
        n, closest = body.get("contexts"), body.get("context_variation")
        if n is None:
            n = next((getattr(r, "contexts", 0) for r in passes), 0) or 0
            closest = next((getattr(r, "context_variation", 1.0) for r in passes), 1.0)
        print(f"  contexts    " + (f"{n} fresh, each counted as created by the engine; "
                                   f"closest {float(closest):.7f}" if n else
                                   "none asked: the run does not create its context per request"))
        # the park cycles, counted by the engine: the pass's own, else the
        # record its last gate kept (local: the statement has no field for it)
        parks = next(({"cycles": r.park_cycles, "closest": r.park_variation, "park_s": r.park_s,
                       "return_s": r.return_s} for r in passes if getattr(r, "park_cycles", 0)), None) \
            or hold_runs.parks_measured(a.root, name, role, body["run"])
        if parks and parks.get("cycles"):
            took = ("" if parks.get("park_s") is None or parks.get("return_s") is None else
                    f"; a park {float(parks['park_s']):.2f} s, a return {float(parks['return_s']):.2f} s "
                    f"at the median")
            print(f"  parking     {parks['cycles']} park cycles, each counted by the engine; "
                  f"closest {float(parks.get('closest', 1.0)):.7f}{took}")
        else:
            print("  parking     none asked: the model did not park when it was gated")
        cpu = body.get("cpu_reference")
        print(f"  cpu         " + (f"worst {cpu['worst']}, median {cpu['median']} against the "
                                   f"stored CPU reference (run {cpu['run'][:23]}…)" if cpu else
                                   "no stored CPU reference for these weights "
                                   "(`hold embedder cpu-reference`)"))
        print(f"  fingerprint {body['fingerprint']}")
        print(f"  batches     {'as one text at a time' if body['batch_invariant'] else 'DIFFER from one text at a time: validated for single-text work only'}")
        print(f"  benchmark   {body['tokens_per_s']} tokens/s")
        print(f"  statement   {hold_runs.path_for(a.root, name, body['run'], role)}")
        worst = max(worst, 0 if ok else 1)
    return worst


def _cpu_reference_check(root, names: list[str] | None) -> int:
    """`hold embedder cpu-reference [<collection>] --check` (München,
    2026-11-24, after an engine cut-over backed out at its first gate for a
    reference the node had never made): per collection held (or the one
    named), per role its space declares, whether the gate would find its CPU
    reference — the same `reference.resolve` the gate asks, which creates
    nothing on a miss — and, where not, the command that makes it. Read-only.
    Exit 0 when every role finds one, 1 otherwise. A run that states other
    weights than its Codex is the one case it cannot see: the gate resolves
    by the run's stated weights."""
    from app import run_check
    from app.hold import collection as col
    from app.rage import reference as rage_reference
    held = ([col.resolve(root, n) for n in names] if names is not None else col.list_named(root))
    rows: list[dict] = []
    for name, codex in held:
        if getattr(codex, "space", None) is None:
            # an annotations collection embeds nothing: no gate, no reference
            # (2026-11-24: gutenberg-book-editions crashed the first --check)
            rows.append({"collection": name, "found": None, "why": "no space: it embeds nothing"})
            continue
        roles = [("document", codex.space.encoder.weights)]
        if codex.space.query.encoder is not None:
            roles.append(("query", codex.space.query.encoder.weights))
        if getattr(codex.space, "figures", None) is not None:
            roles.append(("figures", cx.figures_load_weights(codex.space)))
        try:
            counts = {role: len(run_check.calibration_items(root, name, codex, role))
                      for role in {r for r, _ in roles}}
        except Exception as e:   # noqa: BLE001 — said for the collection, the others still read
            rows.append({"collection": name, "space": getattr(codex, "space_id", None), "found": False,
                         "why": f"its calibration set does not read: {type(e).__name__}: {e}"})
            continue
        for role, weights in roles:
            got = rage_reference.resolve(codex, role, weights, counts[role])
            rows.append({"collection": name, "space": getattr(codex, "space_id", None), "role": role, "weights": weights,
                         "found": got is not None,
                         **({"path": str(got.path)} if got is not None else
                            {"make": f"louise hold embedder cpu-reference {name}",
                             "key": rage_reference.key(codex, role, weights)})})
    missing = sum(1 for r in rows if r["found"] is False)
    _print({"references": rows, "missing": missing})
    return 1 if missing else 0


def cmd_embedder_cpu_reference(a) -> int:
    """`hold embedder cpu-reference <collection> [--model M] [--query-model Q]`
    (operator, 2026-10-31; docs/notes/near-exact-runs.md §2): the 512
    calibration items as the encoder's CPU TWIN embeds them, kept so that
    every gate compares its run with them without the CPU's hours. The twin
    must state a CPU run and give back its own bytes (the sixteen fingerprint
    texts, one at a time, again in reverse order). PER MODEL, NOT PER
    COLLECTION (operator, 2026-11-22): kept once in the node's store by its
    key, through RAGE's API (app/rage/reference.py); a role whose key the
    store holds is taken from it, whichever collection made it, and no twin
    is asked. The twin is the encoder's model with -cpu unless --model names
    it, and must run the space's weights. Exit 0 when kept, 1 when the twin is
    not reproducible, 2 when it is not a CPU run of the space's weights, 3
    when it could not be asked.

    `--compare` (München, 2026-12-15, before the CPU twins move to the engine
    of bec12474de55) writes nothing: per role whose reference the node keeps,
    the twin's answers to the sixteen fingerprint texts against the kept
    rows, byte for byte (`cpu_reference.compare`). Exit 0 when every role's
    sixteen are the kept bytes, 1 when one differs or has no reference. A
    gate reads the reference by the space's key, never by the twin's run, so
    a difference changes no gate: it says that this twin would not carry
    the file, and that `--again` would make another."""
    import httpx

    from app import config, embeddings, encoder_use, run_check
    from app.hold import collection as col, cpu_reference as cpu_ref, embedder as emb
    from app.rage import reference as rage_reference
    compare = bool(getattr(a, "compare", False))
    if compare and (getattr(a, "check", False) or getattr(a, "again", False)):
        print("louise: hold embedder cpu-reference --compare writes nothing: it takes no --check "
              "or --again", file=sys.stderr)
        return 2
    if getattr(a, "check", False):
        return _cpu_reference_check(a.root, [a.collection] if a.collection else None)
    if not a.collection:
        print("louise: hold embedder cpu-reference names a collection (or --check, for all of them)",
              file=sys.stderr)
        return 2
    name, codex = col.resolve(a.root, a.collection)
    if a.query_model and codex.space.query.encoder is None:
        print(f"louise: {name}: --query-model names a query side, and this space has none",
              file=sys.stderr)
        return 2
    try:
        base = _recipe_for(codex, name)
        # THE CPU TWIN IS DETERMINED (RULE 2; operator, 2026-11-22): the
        # encoder's own name with -cpu where none is given, held below to a
        # CPU run of the space's own weights
        if not a.model:
            a.model = rage_reference.twin(base.model)
        if codex.space.query.encoder is not None and not a.query_model:
            a.query_model = rage_reference.twin(base.query_model or base.model)
        roles = (["document"] + (["query"] if a.query_model else [])
                 + (["figures"] if getattr(codex.space, "figures", None) is not None else []))
        recipe = _as_candidate(base, a)
    except emb.GateDeferred as e:
        print(f"louise: deferred: {e}", file=sys.stderr)
        return 3
    unlike = 0   # --compare: roles whose sixteen are not the kept bytes, or have none kept
    for role in roles:
        query = role == "query"
        items = run_check.calibration_items(a.root, name, codex, role)
        if role == "figures":
            # THE FIGURE LOAD'S CPU TWIN (2026-12-13): the figure model's name
            # with -cpu, holding the figure load's weights (text file and
            # projector, 09 §9.3 `figures_load_weights`)
            recipe = embeddings.figures_side(dataclasses.replace(
                base, figures_model=rage_reference.twin(embeddings.figures_model_of(base))))
        # THE NODE HOLDS IT ALREADY (operator, 2026-11-22: "A collection then
        # inherits the reference cpu model upon creation if already present on
        # the node"): resolved by the space's key through RAGE's API, the one
        # lookup every gate makes; no twin asked. `--again` makes it anew
        want = (codex.space.query.encoder.weights if query and codex.space.query.encoder
                else cx.figures_load_weights(codex.space) if role == "figures"
                else codex.space.encoder.weights)
        if compare:
            # at the encoder's width, as the store keeps it and as the twin
            # answers below (keep=None), uncut for a truncated space
            kept = rage_reference.resolve(codex, role, want, len(items), whole=True)
            if kept is None:
                print(f"none     {role}  the node keeps no reference for it: nothing to compare "
                      f"(`louise hold embedder cpu-reference {name}` makes it)")
                unlike += 1
                continue
        held = (None if compare or getattr(a, "again", False)
                else rage_reference.resolve(codex, role, want, len(items)))
        if held is not None:
            print(f"kept  {role}  run {held.run_id[:23]}…  {len(held.vectors)} vectors  "
                  f"(inherited: the node's store holds it for these inputs: {held.path})")
            continue
        try:
            # the twin leased for the role's whole pass: one call is the 512
            # items on the CPU, hours, past any lease renewed per batch
            with encoder_use.held(recipe, query=query, collection=name,
                                  holder=_lease_holder("hold embedder cpu-reference")):
                stated = run_check.stated_run(recipe, query=query,
                                              probe_item=run_check.probe_for(codex, role))
                if stated.driver != "cpu":
                    print(f"louise: {role}: the model states a run on {stated.driver!r}, not the "
                          f"CPU: a CPU reference is made by the CPU twin", file=sys.stderr)
                    return 2
                # A TWIN IS THE SAME WEIGHTS: a reference of others would be kept
                # under their key, where no gate of this space looks
                if stated.weights != want:
                    print(f"louise: {role}: {recipe.query_model if query else recipe.model} runs weights "
                          f"{str(stated.weights)[:23]}…, the space's are {str(want)[:23]}…: a CPU twin "
                          f"is the same weights", file=sys.stderr)
                    return 2
                set_id = rage_reference.set_of(codex, role)
                texts = emb.gate_texts(codex, role, items)
                # ONE TEXT A REQUEST, each bounded by the space's window: the
                # collection's `[encoder] batch` is the card's (wikidata's 16
                # texts of up to 8,191 tokens outlived the card's 300 s on the
                # CPU, three times, München 2026-11-01), and one text a
                # request is the CPU's own answer, no batch composition in it
                # — and AT THE ENCODER'S WIDTH: the store's key names no dim, so
                # a derived space's reference is its source's, cut when the gate
                # reads it (`reference.resolve`), never a cut one kept here
                cpu = dataclasses.replace(recipe, batch=1, keep=None)
                timeout = cpu_ref.request_timeout(recipe.ctx, config.EMBED_CONCURRENCY)
                embed = run_check.answers(cpu, query=query, name=name, timeout=timeout)
                one = run_check.answers(cpu, how="one", query=query, name=name,
                                        timeout=timeout)
                if compare:
                    seen = cpu_ref.compare(kept, texts, run_id=stated.run_id, embed=embed)
                    unlike += 0 if seen.identical else 1
                    print(f"{'same    ' if seen.identical else 'differs '} {role}  {seen.same} of "
                          f"{seen.total} fingerprint answers are the kept bytes, worst cosine "
                          f"{seen.worst:.9f}  (this run {stated.run_id[:23]}…, kept from run "
                          f"{kept.run_id[:23]}…: {kept.path}; nothing written)")
                    continue
                # THE NODE'S STORE, BY ITS KEY, through RAGE's API (operator,
                # 2026-11-06 and 2026-11-22): what `hold embedder calibrate` or
                # another collection of this encoder already made is taken
                # (this run's file, or carried when its sixteen fingerprint
                # answers are its bytes), never made again; journalled a
                # window at a time, so a stop costs the window in flight
                store = rage_reference.store(codex, role, stated.weights)
                got = cpu_ref.obtain(store, role, set_id=set_id, texts=texts,
                                     run_id=stated.run_id,
                                     run={"driver": stated.driver, "engine": stated.engine,
                                          "weights": stated.weights},
                                     embed=embed, one=one,
                                     again=bool(getattr(a, "again", False)), say=print)
        except (emb.GateDeferred, cpu_ref.Deferred, embeddings.ReceiptDeferred,
                embeddings.EndpointDeferred, httpx.TransportError) as e:
            # not now: VeGa away, a receipt expired, the twin busy. The
            # journal keeps every window already answered; exit 3 reruns
            print(f"louise: deferred: {role}: {e}; the answers journalled so far are "
                  f"kept", file=sys.stderr)
            return 3
        except cpu_ref.NotReproducible as e:
            print(f"louise: {e}", file=sys.stderr)
            return 1
        # the node's store only: every collection of this key finds it there
        # (app/rage/reference.py), none keeps a copy
        print(f"kept  {role}  run {got.run_id[:23]}…  {len(got.vectors)} vectors  "
              f"({got.how}; the node's store: {got.path})")
    return 1 if compare and unlike else 0


def cmd_embedder_benchmark(a) -> int:
    """`hold embedder benchmark` — the same run, reporting the rate.

    03 §3.3 measures it on the same pass as the gate, so this is not a
    second measurement: it runs the gate and reports the number the
    statement would carry.
    """
    from app.hold import embedder as emb
    try:
        run, _ = _gate(a)
    except emb.GateDeferred as e:
        print(f"louise: deferred: {e}", file=sys.stderr)
        return 3
    print(f"{run.tokens_per_s} tokens/s over {512} calibration texts "
          f"({'compliant' if run.ok else 'NOT COMPLIANT — the rate of a '
             'non-compliant encoder weights nothing (04 §4.5)'})")
    return 0 if run.ok else 1


def cmd_embedder_calibrate(a) -> int:
    """`hold embedder calibrate` (07 §7.3, 03 §3.3): the tolerance a space
    can bear, before `collection create`. Prints JSON; its `tolerance` is
    the recipe's `space.tolerance`. Exit 3 when an endpoint is unreachable
    (raised as CalibrateUnreachable), 2 for a file or set refused."""
    from app.hold import calibrate as calib
    if a.ctx <= 0:
        raise CodexError(f"--ctx is the space's input window in tokens, got {a.ctx}")
    reference = calib.read_endpoint(a.engine, weights=a.encoder_weights)
    against = [calib.read_endpoint(f) for f in a.against]
    if getattr(a, "pairs", None):
        if a.set_id:
            raise CodexError("--pairs names the set by its file; --set is the "
                             "platform's text set: one or the other")
        set_id, texts = calib.load_pairs(a.pairs)
    else:
        set_id, texts = calib.load_set(a.set_id)
    instruction = getattr(a, "document_instruction", None) or None
    if instruction and getattr(a, "pairs", None):
        raise CodexError("--document-instruction prefixes a text; a pair space's documents "
                         "are pairs (09 §9.3)")
    measured = calib.measure(reference, against, set_id=set_id, texts=texts,
                             embed=calib.http_embed(a.ctx, document_instruction=instruction,
                                                    set_id=set_id, cut=a.cut))
    # the inputs the tolerance was measured on: the recipe's `cut` must be this
    _print({**measured, "ctx": a.ctx, "cut": a.cut})
    return 0


def _gate(a):
    """Run the gate for a collection, resolving its encoder the way 07 §7.8
    resolves one: the collection's own endpoint, and nothing else — there
    is no default encoder (operator, 2026-09-18)."""
    from app import embeddings
    from app.hold import collection as col, shard as shard_mod, embedder as emb

    name, codex = col.resolve(a.root, a.collection)
    member = a.root / name / "shard" / \
        shard_mod.calibration_paths(codex.space.calibration.set)[0]
    if not member.is_file():
        raise CodexError(
            f"{name}: no calibration member at {member.name}. It is written "
            f"by `hold collection create` (09 §9.12) and is a member of every "
            f"snapshot; without it there is nothing to compare against")
    reference = _read_reference(member, codex)

    recipe = _recipe_for(codex, name)      # raises GateDeferred if unset
    from app.hold import calibration as cal
    # the set as the space's encoder is fed it: a pair space's pairs, from
    # its member (09 §9.12, amended 2026-10-08)
    items = cal.items(codex, member)

    def embed(texts):
        try:
            # the gate embeds the calibration set, in the space's form
            return embeddings.embed_calibration(recipe, texts)
        except emb.GateDeferred:
            raise
        except Exception as e:                      # noqa: BLE001
            # 03 §3.1: an unreachable encoder is INCONCLUSIVE, not a
            # failure — "it produces no attestation and no flag, it is
            # reported with its reason, and it is retried".
            raise emb.GateDeferred(
                f"the encoder for {name} was unreachable or failed: {e}") from e

    from app import encoder_use
    with encoder_use.held(recipe, collection=name, holder=_lease_holder("hold embedder")):
        return emb.run_gate(codex, reference=reference, embed=embed, items=items), codex


def _as_candidate(recipe, a):
    """`--model` / `--query-model`: the gate asks a CANDIDATE model name
    instead of the one the collection's file names — a model YAML gated
    before the live one moves to it, so the collection's searches never wait
    on a run that is still being gated, or that fails. On 2026-10-31
    gutenberg's YAML moved first and was gated after: for 25 minutes its
    searches had no vector leg (an untested run answers no query, 03 §3.3),
    and the run failed — its vectors had cosine 0.12 to the reference.

    The statement is the RUN's, and a run is its engine, not its name (the
    wrapper's `run_object`: backend, tree, env, options, weights, driver):
    once the live YAML equals the candidate's but for the name, the run it
    answers with is the one already stated. A candidate that differs in
    anything else is another run, and the live one is gated anew."""
    from dataclasses import replace
    if not (a.model or a.query_model):
        return recipe
    return replace(recipe, model=a.model or recipe.model,
                   query_model=a.query_model or recipe.query_model)


def _read_reference(member, codex):
    from safetensors.numpy import load_file
    tensors = load_file(str(member))
    if "vectors" not in tensors:
        raise CodexError(f"{member.name}: no `vectors` tensor (09 §9.12)")
    return tensors["vectors"].tolist()


def _recipe_for(codex, name):
    """The endpoint that serves this space's encoder.

    The one the collection's own file names, through
    `collections.recipe_for` — THE resolution its worker embeds with
    (invariant 10). A collection whose file names none, or that has no
    file, is non-compliant: everything that needs its encoder defers (exit
    3) and says why. There were two fallbacks, `[encoder_defaults.<plugin>]`
    and EMBED_URL, until "a default embedder is wrong" (operator,
    2026-09-18).

    It once read `EMBED_URL` alone. On the node that is the Qwen3-4B
    endpoint, so `hold check pubmed` sent MedCPT's texts there ("the encoder
    returned 2560 dimensions, the space is 768", 2026-09-18) and its
    calibration and vectors-sample could never pass. Behind a 768-wide
    endpoint the check would have compared pubmed's vectors with another
    model's.

    The rest of the recipe comes from the Codex and not from any file: the
    dtype, ctx and dim are inside `space_id`, so a file that disagreed with
    them would be describing another space (02 §2.4).
    """
    from dataclasses import replace
    from app import collections as collections_mod
    from app.hold import embedder as emb
    # a LOCKED collection reaches here only for the acts it allows
    # (`_locked_refusal`): `vectors export`'s challenge rows (09 §9.7)
    collection = collections_mod.by_name(name) or collections_mod.locked_by_name(name)
    if collection is None or getattr(collection, "embed", None) is None:
        # non-compliant: it names no encoder, and there is no default one
        # (operator, 2026-09-18) — everything that needs it defers, exit 3
        raise emb.GateDeferred(f"{name}: {collections_mod.NO_ENCODER}")
    recipe = collections_mod.recipe_for(collection)
    return replace(recipe, dtype=codex.space.dtype, ctx=int(codex.space.ctx),
                   dim=int(codex.space.dim))


def _card_types(a):
    """This node's card types (the GPU probe's /gpu), or the one `--card`
    names as `driver:vendor:device`."""
    from app.rage import settings as rec
    from app.hold import rage_settings as es
    if getattr(a, "card", None):
        parts = a.card.split(":")
        if len(parts) != 3:
            raise ValueError("--card is driver:vendor:device, e.g. xe:8086:e223")
        return (es.Card(*[x.strip().lower().removeprefix("0x") for x in parts]),)
    return rec.node_cards()


def cmd_rage_settings_show(a) -> int:
    """`hold rage-settings show <collection>` (09 §9.19): every signer's
    recommended RAGE settings in the collection's SHARD, which one this node
    takes for its card, and what its collection file states — the file's
    own keys win. Exit 0; 1 when a file was set aside."""
    from app import collections as collections_mod
    from app.rage import settings as rec
    from app.hold import rage_settings as es
    name, codex = col.resolve(a.root, a.collection)
    shard = col.shard_dir_of(a.root, name)
    bodies, refused = es.read_all(shard, collection_id=codex.collection_id,
                                  space_id=codex.space_id)
    for body in bodies:
        print(f"signed by {body['key']} at {body['time']}")
        for e in body["entries"]:
            c = e["card"]
            print(f"  {c['driver']} {c['vendor_id']}:{c['device_id']}  "
                  + ", ".join(f"{k} {v}" for k, v in sorted(e["settings"].items()))
                  + f"  measured {e['measured']}  engine {e['engine_id'][:23]}…")
    for why in refused:
        print(f"set aside: {why}")
    if not bodies and not refused:
        print(f"{name}: no recommended RAGE settings in {shard / es.DIR}")
    try:
        cards = _card_types(a)
    except ValueError as e:
        print(f"louise: {e}", file=sys.stderr)
        return 2
    if not cards:
        print("this node's card type is not known (GPU_PROBE_URL unset or silent; "
              "--card names one): no recommendation applies")
        return 1 if refused else 0
    from app import run_check
    chosen = es.recommend(bodies, cards, own=run_check.signer())
    collection = collections_mod.by_name(name)
    embed = getattr(collection, "embed", None)
    stated = sorted(getattr(embed, "stated", ())) if embed is not None else []
    print("this node's card: " + ", ".join(f"{c.driver} {c.vendor_id}:{c.device_id}"
                                           for c in cards))
    if chosen is None:
        print("no entry for it: the collection file's settings apply")
    else:
        print(f"recommended for it by {chosen.signer}: batch {chosen.batch}, "
              f"concurrency {chosen.concurrency}")
    if embed is not None:
        print(f"the collection file states: {', '.join(stated) or 'neither'} "
              f"(batch {embed.batch}, concurrency {embed.concurrency}); what it leaves "
              f"unset takes the recommendation")
        if not getattr(a, "card", None):
            used = rec.applied(collection, embed)
            print(f"in effect here: batch {used.batch}, concurrency {used.concurrency}")
    return 1 if refused else 0


def cmd_rage_settings_record(a) -> int:
    """`hold rage-settings record <collection> --batch N --concurrency M
    [--busy F --chunks-per-s F --window-s S] [--card driver:vendor:device]`
    (09 §9.19): sign this node's measured settings for its card type into
    the collection's SHARD, replacing its own earlier entry for that card.
    The `engine_id` recorded is the encoder's engine (09 §9.3) in the run
    that answers now, and that run must be one this node has validated for
    the space: a setting is recorded only from a gated run. Exit 0 recorded; 2 a usage error or no validated run; 3 the
    encoder or the probe could not be asked."""
    from app import run_check
    from app.bundles import keys as node_keys
    from app.hold import embedder as emb, rage_settings as es, runs as runs_mod
    name, codex = col.resolve(a.root, a.collection)
    if a.batch is None and a.concurrency is None:
        print("louise: name --batch, --concurrency or both: what is recommended",
              file=sys.stderr)
        return 2
    try:
        cards = _card_types(a)
    except ValueError as e:
        print(f"louise: {e}", file=sys.stderr)
        return 2
    if len(cards) != 1:
        print("louise: " + ("this node's card type is not known (GPU_PROBE_URL unset or "
                            "silent)" if not cards else "this node has several card types")
              + ": --card driver:vendor:device names the one measured", file=sys.stderr)
        return 3 if not cards else 2
    try:
        recipe = _recipe_for(codex, name)
        stated = run_check.stated_run(recipe, probe_item=run_check.probe_for(codex))
    except emb.GateDeferred as e:
        print(f"louise: deferred: {e}", file=sys.stderr)
        return 3
    except Exception as e:   # noqa: BLE001 — the encoder away: nothing recorded
        print(f"louise: the encoder could not be asked: {type(e).__name__}: {e}",
              file=sys.stderr)
        return 3
    kept = runs_mod.statements(a.root, name, codex, "document", signer=run_check.signer())
    if stated.run_id not in kept:
        print(f"louise: {name}: run {stated.run_id[:23]}… is not validated on this node "
              f"(`hold embedder check {name}`): settings are recorded from a gated run",
              file=sys.stderr)
        return 2
    try:
        now = _utc_now()
        entry = es.entry(cards[0], engine_id=es.engine_id_of(stated.engine),
                         batch=a.batch, concurrency=a.concurrency, busy=a.busy,
                         chunks_per_s=a.chunks_per_s, window_s=a.window_s, time=now)
        key = node_keys.load_signing_key()
        path = es.record(col.shard_dir_of(a.root, name), key,
                         collection_id=codex.collection_id, space_id=codex.space_id,
                         new=entry, time=now)
    except (CodexError, node_keys.NodeKeyError) as e:
        print(f"louise: {e}", file=sys.stderr)
        return 2
    print(f"{name}: recorded in {path}")
    return 0


def cmd_embedder_rebaseline(a) -> int:
    """`hold embedder rebaseline <collection> [--yes]` (07 §7.3): for a
    Codex version 1 or 2 collection, re-record the backend gate's probe
    baseline (app/verify/backend_gate.py) — the operator's explicit
    acceptance of a CHANGED backend. Vectors embedded under the old one
    belong to another function, so accepting means planning their re-embed.
    What `backend rebaseline` did before app/cli.py went (2026-10-08).

    Exit 0 recorded, 1 a baseline exists and `--yes` was not given, 2 for a
    version-3 collection (held to a validated run, 03 §3.3 — `hold embedder
    check`; no baseline is taken for it) or one with no encoder, 3 when the
    encoder could not be reached (07 §7.7)."""
    from app import collections as collections_mod, run_check
    from app.hold import collection as col
    from app.verify import backend_gate
    name, codex = col.resolve(a.root, a.collection, exact=True)
    collection = collections_mod.by_name(name)
    if collection is None:
        print(f"louise: {name}: no collection of that name on this node", file=sys.stderr)
        return 2
    if run_check.applies(collection):
        print(f"louise: {name} is a Codex version {codex.version} collection: its "
              f"writes are held to a validated run (03 §3.3), not to a probe "
              f"baseline — `louise hold embedder check {name}`", file=sys.stderr)
        return 2
    if getattr(collection, "embed", None) is None:
        print(f"louise: {name}: {collections_mod.NO_ENCODER}", file=sys.stderr)
        return 2
    path = backend_gate.baseline_path(collection)
    existed = path.exists()
    if existed and not a.yes:
        print("louise: a baseline already exists. Re-recording declares the CURRENT "
              "endpoint authoritative; vectors embedded under the old backend "
              "become foreign to every future query. Re-run with --yes if that "
              "is intended (and plan a re-embed).", file=sys.stderr)
        return 1
    try:
        baseline = backend_gate.record_baseline(collection)
    except backend_gate.BackendUnavailable as e:
        print(f"louise: deferred: {e}", file=sys.stderr)
        return 3
    backend_gate.reset_cache()
    print(f"{'re-recorded' if existed else 'recorded'} baseline "
          f"(dim {baseline['dim']}, {len(baseline['probes'])} probes) at {path}")
    return 0


def _write_statement(a, run, codex):
    """`--accept`. 09 §9.12: the statement is "kept in `state/`"."""
    from app.bundles import keys as node_keys
    from app.hold import collection as col, embedder as emb

    name, _ = col.resolve(a.root, a.collection)
    key = node_keys.load_signing_key()
    now = _utc_now()
    stmt = emb.statement(run, codex, key, now=now)
    out = a.root / name / "state" / "calibration.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(cx.canonical_json(stmt))
    from app.hold import envelope as env
    print(f"  statement   {out}")
    print(f"              {env.body_id(stmt['body'])}")


def cmd_snapshot_list(a) -> int:
    from app.hold import collection as c, snapshot as sn
    name, _ = c.resolve(a.root, a.collection)
    d = a.root / name / "shard" / "snapshots"
    for f in sorted(d.glob("*.json")) if d.is_dir() else []:
        if f.name.endswith(".sig.json"):
            continue
        s = sn.load(f)
        print(f"{s.snapshot_id}  {s.hash}  {s.records:>9} records  "
              f"{len(s.shards):>5} shards")
    return 0


# ---- the old `python -m app.cli` commands, given their homes (step 12) -------
# Carried over from app/cli.py, never imported from it; that module is gone.

def cmd_snapshot_delta(a) -> int:
    """`hold snapshot delta <collection> <from> <to>` (07 §7.3): what changed
    between two held snapshots — their own deltas composed along the chain
    (app/hold/chain.py). A gap in the chain is exit 2. Read-only: it writes
    no delta file, since every snapshot already carries its own."""
    from app.hold import chain
    name, _ = col.resolve(a.root, a.collection)
    _print(chain.delta(a.root, name, a.from_snapshot, a.to_snapshot))
    return 0


def cmd_records_show(a) -> int:
    """`hold records show <collection> (<record-id> | --shard <slice>/<n>)
    [--raw]` (07 §7.3): one record of the current snapshot with the layer
    and chunker derived for it and its chunks (02 §2.3), or `--shard` the
    whole shard as stored, as JSON Lines (09 §9.5). Was `pack cat` / `pack
    dump`."""
    from app import layers as layers_mod
    from app.ask import figures
    from app.hold import shard as shard_mod, export as exp
    from app.pack import records as pack_records
    name, codex = col.resolve(a.root, a.collection)
    snapshot = _latest_snapshot(a.root, name)
    shard_dir = col.shard_dir_of(Path(a.root), name)
    if a.shard:
        entry = exp._shard_of(snapshot, a.shard)
        path = shard_dir / entry.path
        if not path.is_file():
            raise CodexError(f"{entry.path} is in snapshot {snapshot.snapshot_id} "
                             f"but not in this copy")
        sys.stdout.flush()
        n = pack_records.dump_jsonl(path, sys.stdout.buffer)
        sys.stdout.buffer.flush()
        print(f"{n} records", file=sys.stderr)
        return 0
    if not a.record_id:
        raise CodexError("name a record id (e.g. pubmed:38112034) or --shard <slice>/<n>")
    order = (getattr(codex, "slicing", None) or {}).get("order", "bytes")
    got = figures.record_of(shard_dir, snapshot, a.record_id, order)
    if got is None:
        print(f"louise: {a.record_id}: in no shard of snapshot "
              f"{snapshot.snapshot_id} this copy holds", file=sys.stderr)
        return 1
    record, shard = got
    if a.raw:
        _print(record)
        return 0
    row = {"uid": record["uid"], "native_id": record.get("native_id", 0)}
    i = layers_mod.layer_index(codex, row["native_id"], row)
    layer = layers_mod.layers_for(codex)[i]
    sections = [tuple(s) for s in record.get("sections") or []]
    _print({"snapshot": snapshot.snapshot_id,
            "shard": shard_mod.shard_path(shard.slice, shard.n),
            "layer": {"index": i, **layer.as_manifest()},
            "record": record,
            "chunks": layers_mod.chunks_for_document(codex, row, sections, title=record.get("title"))})
    return 0


def cmd_index_build(a) -> int:
    """`hold index build <collection> [--text | --vector]` (07 §7.3): the
    vector table's indexes now — the book_id index every delete-then-insert
    write filters on, the lang bitmap a language filter reads, then the
    vector index queries probe (app/vector_index.py,
    as `index vector build` built them). The text index is the worker's fts
    stage's, shard by shard as documents land; nothing rebuilds it on
    demand, so `--text` says so (exit 2) rather than pretending."""
    from app import vector_index
    from app.hold import records as rec
    if not a.vector:
        raise CodexError("the text index is built by the node's fts stage as documents "
                         "land; there is no on-demand build. `hold index build "
                         f"{a.collection} --vector` builds the vector table's indexes")
    name, codex = col.resolve(a.root, a.collection, exact=True)
    _take_write_lock(a.root, name, "hold index build")
    local = rec.local_collection(a.root, name, codex)
    if a.dry_run:
        _print({"collection": name, "would_build": ["book_id", "vector"],
                "stats": vector_index.stats(local)})
        return 0
    log = lambda *x: print(*x, file=sys.stderr)       # noqa: E731
    out = vector_index.build_scalar(local, log=log)
    if not out.get("built"):
        print(f"louise: book_id index not built: {out.get('reason')}", file=sys.stderr)
        return 1
    # the lang BITMAP too, as the worker's pass builds it after the book_id
    # index (2026-11-24: Normattiva's hand build left it out, and a language
    # filter read every row until the worker's next pass). `is False`: a
    # table without the column has none to build
    if (vector_index.stats(local) or {}).get("lang_indexed") is False:
        vector_index.build_lang(local, log=log)
    out = vector_index.build(local, index_type=a.type, partitions=a.partitions, log=log)
    if not out.get("built"):
        print(f"louise: vector index not built: {out.get('reason')}", file=sys.stderr)
        return 1
    _print({"collection": name, "vector_index": out})
    return 0


def cmd_index_show(a) -> int:
    """`hold index show <collection>`: the vector table's rows, its vector
    index and the rows not yet folded in, and whether the book_id index
    exists. Read-only; takes no lock (07 §7.7)."""
    from app import config, vector_index
    from app.hold import records as rec
    name, codex = col.resolve(a.root, a.collection)
    local = rec._local_collection(a.root, name, codex)
    st = vector_index.stats(local)
    out: dict = {"collection": name, "vector_table": st is not None}
    if st is not None:
        out.update(rows=st["rows"], vector_index=(
            {"name": st["name"], "type": st["type"], "unindexed_rows": st["unindexed_rows"]}
            if st["indexed"] else None),
            book_id_index=bool(st.get("book_id_indexed")),
            auto_build_at_rows=config.VECTOR_INDEX_MIN_ROWS)
        from app import embeddings, validity
        if validity.declared(local) is not None:
            # the first check of a versioned collection's table (2026-10-13:
            # a table written without them is withheld from every as-of search)
            from app import vector_parts
            first = vector_parts.views(local)[:1] or [local]
            names = embeddings._conn(first[0]).open_table(embeddings.TABLE).schema.names
            out["validity_columns"] = set(embeddings.VALIDITY_COLUMNS) <= set(names)
    _print(out)
    return 0


def cmd_config_show(a) -> int:
    """`hold config show [<collection>]` (07 §7.8): the effective
    configuration, each value with its tier, from the resolution the node
    itself uses (app/effective_config.py)."""
    from app import effective_config
    _print(effective_config.show(a.collection))
    return 0


def cmd_config_apply(a) -> int:
    """`hold config apply [<collection>]` (07 §7.8): the files applied now,
    as the node applies them at start — a runtime embed-mode override gives
    way to the file's value. Exit 1 when a named file is refused (an
    `[encoder]` it does not name: what `embed materialize` reported).

    `--set KEY=VALUE …` (07 §7.8 "Pickup", 2026-10-25) writes the values into
    the collection's file first, through its one writer — the Library's
    (app/collection_file.py) — then applies it. A key that is not a value of
    the file, a value the node would refuse, or `--set` with no collection
    is exit 2 with nothing written, the keys named. Desired state goes into
    the file only (invariant 10): the state database changes only by the
    apply, as at start."""
    from app import collection_file, effective_config
    if getattr(a, "set", None):
        if not a.collection:
            raise CodexError("--set writes one collection's file: `hold config apply <collection> "
                             f"--set KEY=VALUE`; the keys are {collection_file.accepted()} (07 §7.8)")
        try:
            out = effective_config.set_and_apply(a.collection,
                                                 collection_file.parse_assignments(a.set))
        except collection_file.SetRefused as e:
            raise CodexError(str(e)) from None
    else:
        out = effective_config.apply(a.collection)
    _print(out)
    return 1 if out["refused"] else 0


def _node_collections(name: str | None) -> list:
    from app import collections as collections_mod
    if name:
        c = collections_mod.by_name(name)
        if c is None:
            raise CodexError(f"{name}: no such collection on this node")
        return [c]
    got = collections_mod.load_all(skip_unreadable=True)
    return got[0] if isinstance(got, tuple) else got


def cmd_records_fetch(a) -> int:
    """`hold records fetch <collection> [--slice … | --profile P] [--snapshot
    ID] [--dry-run]` (07 §7.3): the acquisition spec run for slices or a
    profile — the file's, unless one is named — to a snapshot's cutoff when
    one is named; the slices a complete fetch took recorded in the file
    (app/hold/records_fetch.py). Was `corpus add` / `corpus grow`."""
    from app import db
    from app.acquire.specs import ACQUIRE_REGISTRY
    from app.hold import records_fetch
    collection = _node_collections(a.collection)[0]
    from app import collections as collections_mod
    why = collections_mod.sister_refusal(collection)
    if why:
        raise CodexError(why)
    if getattr(collection, "source", "origin") == "shard":
        # the loader's own rule (acquire_enabled with source = "shard"):
        # the origin's files would land in the SHARD this copy reads
        raise CodexError(f"{collection.name} is held from peers (source = \"shard\", 07 §7.8): "
                         f"its corpus is the SHARD, and `share fetch {collection.name} --slice …` "
                         f"takes more of it, not the origin")
    if a.slice is None and a.snapshot is None:
        profile = a.profile or collection.profile or "demo"
        # a NAMED profile is recorded in the file as the slices it spells
        record, said = records_fetch.record_for_profile(
            collection, ACQUIRE_REGISTRY.get(collection.plugin), a.profile)
        for note in said:
            print(f"louise: {collection.name}: {note}", file=sys.stderr)
        kw = {"record": record} if record is not None else {}
        with _closing(db.connect(collection)) as con:
            return records_fetch.fetch(collection, con, profile, dry_run=a.dry_run, **kw)
    spec = ACQUIRE_REGISTRY.get(collection.plugin)
    if spec is None:
        raise CodexError(f"{collection.name}: no acquisition spec is registered for "
                         f"plugin {collection.plugin!r}")
    sel = records_fetch.select(collection, spec, slices=a.slice, profile=a.profile,
                               snapshot_id=a.snapshot)
    for note in sel.notes:
        print(f"louise: {collection.name}: {note}", file=sys.stderr)
    with _closing(db.connect(collection)) as con:
        return records_fetch.fetch(collection, con, sel.profile, dry_run=a.dry_run,
                                   until=sel.until, record=sel.record)


def cmd_node_health(a) -> int:
    """`node health [<collection>] [--errors]`: every stage's state, and
    exit 1 when a stage has work it cannot start — a CHECK, not only a page
    (app/health.py). A stage with nothing to do exits 0 whether or not it is
    switched off: "off and finished" is not a problem. Was `health`."""
    from app import health
    reports, blocking = health.check(_node_collections(a.collection), errors=a.errors)
    print(health.render(reports), end="")
    if not blocking:
        return 0
    print("\nBLOCKED:", file=sys.stderr)
    for line in blocking:
        print(f"  {line}", file=sys.stderr)
    return 1


def cmd_dev_genesis_recheck(a) -> int:
    """`dev genesis recheck <collection>`: reopen FINAL archive shards that
    still have documents the archive could serve (genesis.reopen_finals_
    with_unserved). Writes; one indexed range count per final shard, which
    is why it is a command and not a round."""
    from app import db
    from app.bundles import genesis
    collection = _node_collections(a.collection)[0]
    with _closing(db.connect(collection)) as con:
        con.execute("BEGIN IMMEDIATE")
        try:
            found = genesis.reopen_finals_with_unserved(con, collection)
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise
    if not found:
        print("every final shard has served every document in its range")
        return 0
    for shard, n in sorted(found.items(), key=lambda kv: -kv[1]):
        print(f"shard {shard}: {n:,} unserved -> reopened")
    print(f"{len(found)} shard(s) reopened, {sum(found.values()):,} documents; "
          f"the fetcher re-fetches them and the worker imports their vectors")
    return 0


def cmd_dev_genesis_recount(a) -> int:
    """`dev genesis recount <collection> [--yes]`: the archive ledger's
    docs/chunks recomputed from chunk_verification (genesis.recount_ledger).
    A dry run that measures the walk unless --yes; with --yes, stop the
    worker first. Exit 2 when rows differ and nothing was written."""
    import time
    from app import db
    from app.bundles import genesis
    collection = _node_collections(a.collection)[0]
    with _closing(db.connect(collection)) as con:
        t0 = time.monotonic()
        out = genesis.recount_ledger(con, write=a.yes)
    print(f"walked chunk_verification in {time.monotonic() - t0:.1f} s")
    changed = [rc for rc in out if rc.changed]
    if not changed:
        print(f"{len(out)} ledger row(s) already match chunk_verification")
        return 0
    for rc in changed:
        print(f"{rc.archive}/{rc.shard}: docs {rc.docs:,} -> {rc.held_docs:,}, "
              f"chunks {rc.chunks:,} -> {rc.held_chunks:,}")
    if not a.yes:
        print(f"{len(changed)} row(s) differ; nothing written. Re-run with --yes "
              f"(worker stopped) to set them.")
        return 2
    print(f"{len(changed)} row(s) set from chunk_verification")
    return 0


def cmd_vectors_archive_retry(a) -> int:
    """`hold vectors import <collection> --archive ID --retry` (07 §7.3):
    the archive's REJECTED shards put back in line — state `fetched`, the
    verdict cleared — for the worker to retry on real evidence
    (genesis.retry_rejected). Was `genesis retry`."""
    from app import db
    from app.bundles import genesis
    from app.hold import records as rec
    name, codex = col.resolve(a.root, a.collection, exact=True)
    _take_write_lock(a.root, name, "hold vectors import --retry")
    local = rec.local_collection(a.root, name, codex)
    reset: list = []
    with _closing(db.connect(local)) as con:
        con.execute("BEGIN IMMEDIATE")
        try:
            for shard in (a.shards or [None]):
                reset += genesis.retry_rejected(con, archive_id=a.archive, shard=shard)
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise
    if not reset:
        print(f"{a.archive}: nothing rejected"
              + (f" among shards {', '.join(a.shards)}" if a.shards else ""))
        return 0
    for archive_id, shard in reset:
        print(f"{archive_id}/{shard}: rejected -> fetched (the worker retries it)")
    return 0


def cmd_user(a) -> int:
    """`louise user add | list | role | expire | voice | voiceprint | hides | reissue | revoke | remove`
    (07 §7.3, amended 2026-10-22): the users of app/users.py. A token is
    printed by `add` and `reissue` only, once; nothing else ever shows it."""
    from app import users
    try:
        if a.verb == "add":
            u, token = users.add(a.name, role=a.role, expires=a.expires)
            print(f"{u.name} ({u.role}), expires {u.expires or 'never'}. Token — shown once, give it to them:")
            print(token)
        elif a.verb == "reissue":
            u, token = users.reissue(a.name)
            print(f"{u.name}: a new token; the old one no longer works. Shown once:")
            print(token)
        elif a.verb == "list":
            rows = users.listing()
            if getattr(a, "json", False):
                print(json.dumps(rows, indent=2))
            elif not rows:
                print("no users: Ask is open to anyone on the network (`louise user add <name>` closes it)")
            else:
                for r in rows:
                    print(f"{r['name']:<20} {r['role']:<6} {r['state']:<8} expires {r['expires'] or 'never':<21} "
                          f"last seen {r['last_seen'] or '—'}")
        elif a.verb == "role":
            u = users.set_role(a.name, a.role)
            print(f"{u.name}: role {u.role}")
        elif a.verb == "expire":
            u = users.set_expiry(a.name, a.expires)
            print(f"{u.name}: expires {u.expires or 'never'}")
        elif a.verb == "voice":
            u = users.set_voice(a.name, None if a.voice in ("none", "") else a.voice)
            print(f"{u.name}: the answer read in {u.voice or 'the node’s voice'}")
        elif a.verb == "revoke":
            u = users.revoke(a.name)
            print(f"{u.name}: revoked at {u.revoked}; `louise user reissue {u.name}` restores it")
        elif a.verb == "remove":
            users.remove(a.name)
            print(f"{a.name}: removed")
        elif a.verb == "voiceprint":
            return _user_voiceprint(a.name, forget=a.forget)
        elif a.verb == "hides":
            return _user_hides(a)
    except users.UserError as e:
        print(f"louise user {a.verb}: {e}", file=sys.stderr)
        return 2
    return 0


def _user_hides(a) -> int:
    """`louise user hides [--repair] [--json]` (07 §7.3, added 2026-12-19;
    app/hide_lists.py): what each id of the users tab's hide lists is today —
    held, an id a held collection HAD (its own folder proves it), or gone —
    and, with --repair, the lost ones re-pointed to the id their collection
    has now. Read-only without --repair. Exit 1 while a list names an id
    nothing holds, so a script sees it."""
    from app import hide_lists
    changed: list[str] = []
    if a.repair:
        changed, rows = hide_lists.repair(a.root)
        after = hide_lists.report(a.root)
    else:
        rows = after = hide_lists.report(a.root)
    if getattr(a, "json", False):
        print(json.dumps({"hides": rows, **({"repaired": changed, "after": after} if a.repair else {})}, indent=2))
    else:
        if not rows:
            print("no reader's list hides anything")
        for r in rows:
            head = f"{r['reader']:<20} {r['list']:<17} {r['id'][:20]}…  "
            if r["state"] == "held":
                print(head + f"held: {r['collection']}")
            elif r["state"] == "was":
                print(head + f"LOST: was {r['collection']}'s — {r['how']}; it is {r['now'][:20]}… now"
                      + (" — re-pointed" if a.repair else " (`--repair` re-points it)"))
            elif r["state"] == "ambiguous":
                print(head + f"LOST: {', '.join(r['collections'])} each had it — left; tick the right one in "
                             f"the users tab")
            else:
                print(head + "GONE: nothing held ever had it here (a forgotten collection's); if what replaced "
                             "it is to be hidden, tick it in the users tab")
        if a.repair:
            print(f"re-pointed in the lists of: {', '.join(changed) or 'nobody'}")
    return 1 if any(r["state"] != "held" for r in after) else 0


def _user_voiceprint(name: str, *, forget: bool) -> int:
    """`louise user voiceprint <name> [--forget]` (docs/notes/speechbrain-stt-
    and-speaker-id.md §3.3 items 3-4): whether the account has a voiceprint
    and when it was made — never its vector — or, with --forget, deleted. The
    operator cannot enrol anyone: consent is the reader's, in Settings."""
    from app import config, voiceprints
    if forget:
        try:
            gone = voiceprints.forget(name)
        except OSError as e:
            print(f"louise user voiceprint: {name}'s voiceprint was not deleted ({e.strerror})", file=sys.stderr)
            return 1
        print(f"{name}: voiceprint deleted" if gone else f"{name}: no voiceprint to delete")
        return 0
    model = config.speaker_model()
    st = voiceprints.status(name, model)
    if not st["enrolled"]:
        print(f"{name}: no voiceprint" + ("" if model else
              " (speaker recognition is off: platform.toml [models] speaker names no model)"))
    else:
        vp = voiceprints.load(name)
        print(f"{name}: a voiceprint made {st['enrolled_at'] or 'at an unknown time'}"
              + (f" with {vp.encoder}, {vp.clips} recordings, {vp.seconds:.0f} s of speech" if vp else
                 " that does not read (never compared; --forget deletes it)")
              + ("; the node's speaker model is now another: the reader is asked to enrol again"
                 if st["again"] else ""))
    return 0


def build_parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="louise", description="Louise — knowledge, kept.")
    surfaces = top.add_subparsers(dest="surface", required=True, metavar="hold|share|node|user")
    node = surfaces.add_parser("node", help="the node's mode, or one collection paused (07 §7.3, §7.7)")
    nverbs = node.add_subparsers(dest="verb", required=True)
    p = nverbs.add_parser("start", help="the daemon: the worker's rounds and the web interface, until stopped")
    p.add_argument("--acquire-only", action="store_true", dest="acquire_only")
    p.add_argument("--seed-only", action="store_true", dest="seed_only")
    p.add_argument("--only", choices=("worker", "web"), default=None,
                   help="run one of the two (a deployment with a container each)")
    p.set_defaults(fn=cmd_node_start)
    p = nverbs.add_parser("stop", help="the worker finishes its current units, commits and exits 0")
    p.set_defaults(fn=cmd_node_stop)
    p = nverbs.add_parser("pause", help="the node: nothing, seeding only, or download and seeding only, "
                                       "until resume; or ONE collection: its write lock released at "
                                       "the end of the current unit, nothing run for it until resume")
    p.add_argument("collection", nargs="?", default=None)
    p.add_argument("--acquire-only", action="store_true", dest="acquire_only")
    p.add_argument("--seed-only", action="store_true", dest="seed_only")
    p.add_argument("--wait", type=float, default=None, metavar="SECONDS",
                   help=f"one collection's pause: wait at most this long for the worker to let go of its "
                        f"write lock (default {PAUSE_WAIT_S:g}; 0: do not wait); exit 3 past it")
    p.set_defaults(fn=cmd_node_pause)
    p = nverbs.add_parser("ask-hold", help="Ask's questions wait, every page stays up (a gate measuring an "
                                          "engine): for at most MINUTES, or --off")
    p.add_argument("--minutes", type=float, default=None, help="lifted by itself after this long")
    p.add_argument("--why", default="the node is measuring an engine", help="the reader's reason")
    p.add_argument("--off", action="store_true", help="lift the hold now")
    p.set_defaults(fn=cmd_node_ask_hold)
    p = nverbs.add_parser("show", help="state per collection, the current stage, the last round's cost, "
                                      "the overrides in force, the verbs running under the node")
    p.set_defaults(fn=cmd_node_show)
    p = nverbs.add_parser("release-oom", help="lift the hold a memory kill put on the worker (operator, "
                                             "2026-11-19): name the cause determined or the diagnostic added")
    rel = p.add_mutually_exclusive_group(required=True)
    rel.add_argument("--cause", default=None, help="what it was processing and its measured peak, in words")
    rel.add_argument("--diagnostic", default=None, help="what was added that will name it the next time")
    p.add_argument("--check", default=None, metavar="COLLECTION",
                   help="lift the hold on this collection's scheduled check instead (the kernel killed it "
                        "for memory; the worker went on)")
    p.set_defaults(fn=cmd_node_release_oom)
    p = nverbs.add_parser("resume", help="the node — back to what its mode runs — or one collection")
    p.add_argument("collection", nargs="?", default=None)
    p.set_defaults(fn=cmd_node_resume)
    p = nverbs.add_parser("mode", help="the node's mode of use, read or switched: embed (heavy embedding: "
                                      "the small chat model, everything runs) or chat (the large chat "
                                      "model; download/seeding, seeding or pause); each with its own "
                                      "network budget; across restarts")
    p.add_argument("mode", nargs="?", default=None, choices=("embed", "query", "custom", "chat"))
    p.set_defaults(fn=cmd_node_mode)
    p = nverbs.add_parser("freeze", help="ONE collection keeps the version it holds: nothing fetched, "
                                        "scanned or taken in from peers; parsed, indexed, embedded here "
                                        "and searched as it is; shared, only its parts still current "
                                        "upstream; until unfreeze, across restarts")
    p.add_argument("collection")
    p.set_defaults(fn=cmd_node_freeze)
    p = nverbs.add_parser("unfreeze", help="the collection follows its origin and its peers again, "
                                          "and catches up")
    p.add_argument("collection")
    p.set_defaults(fn=cmd_node_unfreeze)
    ck = nverbs.add_parser("checkpoint", help="the node's last working state and an agent's heartbeat: "
                                             "no beat for 2 h and the watchdog restores the state "
                                             "(operator, 2026-11-07)")
    cverbs = ck.add_subparsers(dest="checkpoint_verb", required=True)
    p = cverbs.add_parser("save", help="record the current state as the working state, open the "
                                       "checkpoint and beat")
    p.add_argument("--note", default=None, metavar="TEXT", help="what the development is, who runs it")
    p.add_argument("--dev-unit", dest="dev_unit", action="extend", nargs="+", default=None,
                   metavar="UNIT", help="a host systemd unit of the development (louise-…): stopped "
                                        "by the watchdog when it restores")
    p.add_argument("--replace", action="store_true",
                   help="while one is open: the current state IS the working state (its units carried)")
    p.set_defaults(fn=cmd_node_checkpoint)
    p = cverbs.add_parser("beat", help="the heartbeat; refused with no checkpoint open")
    hold_for = p.add_mutually_exclusive_group()
    hold_for.add_argument("--for", dest="for_", default=None, metavar="DURATION",
                          help="a known-long unattended step: the watchdog waits for it too (at most "
                               "24 h; 0 withdraws one)")
    hold_for.add_argument("--hold-until", dest="hold_until", default=None, metavar="ISO",
                          help="the same, until a time with its offset (…Z, …+01:00)")
    p.add_argument("--dev-unit", dest="dev_unit", action="extend", nargs="+", default=None,
                   metavar="UNIT", help="a development unit started since the save")
    p.add_argument("--dev-pid", dest="dev_pid", action="extend", nargs="+", type=int, default=None,
                   metavar="PID", help="a process of this container a step runs (not started by "
                                       "`run`): stopped by the restore")
    p.set_defaults(fn=cmd_node_checkpoint)
    p = cverbs.add_parser("run", help="run a development step as a child recorded in the open "
                                      "checkpoint (pid, command line, start time): the restore stops "
                                      "it; SIGTERM/SIGINT forwarded; exits with its code")
    p.add_argument("--note", default=None, metavar="TEXT")
    p.add_argument("command", nargs=argparse.REMAINDER, help="-- then the command and its arguments")
    p.set_defaults(fn=cmd_node_checkpoint)
    p = cverbs.add_parser("status", help="open or closed, the last beat, the deadline, the dev units, "
                                         "what restore would change")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_node_checkpoint)
    p = cverbs.add_parser("restore", help="put the node back to the checkpoint's state, then close it")
    p.add_argument("--dry-run", dest="dry_run", action="store_true")
    p.add_argument("--by", default=None, metavar="TEXT", help="who restores, for the history entries")
    p.set_defaults(fn=cmd_node_checkpoint)
    p = cverbs.add_parser("close", help="development finished, the node in a good state: nothing to "
                                        "restore")
    p.set_defaults(fn=cmd_node_checkpoint)
    p = cverbs.add_parser("watch", help="the watchdog's check: no beat for --after (2h) -> the dev "
                                        "units printed and the state restored; exit 0, 10, 11")
    p.add_argument("--after", default="2h", metavar="DURATION")
    p.add_argument("--dry-run", dest="dry_run", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_node_checkpoint)
    p = nverbs.add_parser("health", help="every stage's state per collection; exit 1 when a stage has "
                                        "work it cannot start")
    p.add_argument("collection", nargs="?", default=None)
    p.add_argument("--errors", action="store_true", help="also count errored documents (43 s on a 40M manifest: `error` is in "
                        "no index, so proving there are none walks the whole scope range)")
    p.set_defaults(fn=cmd_node_health)
    p = nverbs.add_parser("speech", help="the Ask page's voice: the node's speech models, in platform.toml [speech]")
    spverbs = p.add_subparsers(dest="speech_verb", required=True)
    q = spverbs.add_parser("show", help="the speech models as the node resolves them, what the Ask page offers, "
                                        "and whether the model server lists each")
    q.set_defaults(fn=cmd_node_speech)
    q = spverbs.add_parser("set", help="write the speech models into platform.toml [speech]; an empty value "
                                       "removes one, and its voice is no longer offered")
    q.add_argument("--stt", dest="stt_model", default=None, metavar="MODEL",
                   help="speech to text (/v1/audio/transcriptions): the microphone is offered with it")
    q.add_argument("--vad", dest="vad_model", default=None, metavar="MODEL",
                   help="voice activity (LocalAI's /v1/vad): a clip trimmed to its speech, silence never transcribed")
    q.add_argument("--tts", dest="tts_model", default=None, metavar="MODEL",
                   help="text to speech (/v1/audio/speech): the answer is read aloud with it")
    q.add_argument("--voice", dest="tts_voice", default=None, metavar="VOICE",
                   help="an admin's voice, for every language --admin-voices does not name, and every "
                        "reader's fallback where their language has no voice; unset, the model server's "
                        "first voice profile")
    q.add_argument("--admin-voices", dest="admin_voices", default=None, metavar="LANG=VOICE,…",
                   help="an admin's voice in a language, before --voice (\"it=<voice>\")")
    q.add_argument("--synthetic", dest="synthetic_voices", default=None, metavar="LANG=VOICE,…",
                   help="the synthetic voice of each language, which every reader but an admin hears "
                        "(\"it=<voice>, en=<voice>\"); unset, the answer is read aloud to admins only")
    q.add_argument("--steps", dest="tts_steps", default=None, metavar="N",
                   help="the steps of one synthesis (4 to 64): fewer are faster and coarser; unset, the "
                        "model's own default (32)")
    q.add_argument("--name", dest="wake_name", default=None, metavar="NAME",
                   help="the name a hands-free reader calls the page by (\"Philippe, …\"); unset, Philippe")
    q.set_defaults(fn=cmd_node_speech)
    q = spverbs.add_parser("synthetic", help="make a language's synthetic voice on this node: the text-to-speech "
                                             "model reads a fixed sentence with no voice, the clip is heard back "
                                             "by the speech-to-text model, recorded as a voice profile on the "
                                             "model server and set in [speech] synthetic_voices "
                                             "(app/synthetic_voice.py)")
    q.add_argument("lang", help="the language, by its ISO code: es, pt, nl, …")
    q.add_argument("--candidates", type=int, default=1, metavar="N",
                   help="make N voices (\"Synthetic es A\", \"B\", …) from the first N of Louise's designs "
                        "(\"male, middle-aged, low pitch\", …) and set none, to choose one by ear with --use; "
                        "unset, one voice in the model's own default speaker, made and set")
    q.add_argument("--designs", default=None, metavar="\"D; D; …\"",
                   help="the voices to design, separated by \";\" (\"female, middle-aged, low pitch; male, "
                        "elderly\"): one is made and set, several are candidates")
    q.add_argument("--use", default=None, metavar="NAME",
                   help="set the voice profile NAME (or its voice) as the language's synthetic voice; nothing "
                        "is made")
    q.add_argument("--text", default=None, metavar="TEXT",
                   help="the sentence the reference clip reads, for a language Louise has none for")
    q.add_argument("--tag", default=None, metavar="TAG",
                   help="the profile's language tag (es-ES); unset, Louise's for the language")
    q.set_defaults(fn=cmd_node_speech)

    p = nverbs.add_parser("title", help="the node's title: the label at the top left of every page and a "
                                        "saved PDF's header, in platform.toml [node] title")
    tverbs = p.add_subparsers(dest="title_verb", required=True)
    q = tverbs.add_parser("show", help="the title the pages show, and the file it comes from")
    q.set_defaults(fn=cmd_node_title)
    q = tverbs.add_parser("set", help="write the title into platform.toml [node] title; one line, at most 80 characters")
    q.add_argument("text", help='the title, e.g. "Biblioteca di casa"')
    q.set_defaults(fn=cmd_node_title)
    q = tverbs.add_parser("reset", help='remove [node] title: "Project Louise" again')
    q.set_defaults(fn=cmd_node_title)

    p = nverbs.add_parser("identity", help="the name this node declares to an origin that asks who is fetching "
                                           "(User-Agent, NCBI's tool), in platform.toml [node] fetch_identity")
    iverbs = p.add_subparsers(dest="identity_verb", required=True)
    q = iverbs.add_parser("show", help="the name declared now, where it comes from (yours or the peer id), "
                                       "and the User-Agent it makes")
    q.set_defaults(fn=cmd_node_identity)
    q = iverbs.add_parser("set", help="write your own name into platform.toml [node] fetch_identity; one line "
                                      "of printable ASCII, at most 100 characters")
    q.add_argument("text", help='the name, e.g. "Project Louise"')
    q.set_defaults(fn=cmd_node_identity)
    q = iverbs.add_parser("reset", help="remove [node] fetch_identity: the node's peer id again")
    q.set_defaults(fn=cmd_node_identity)

    p = nverbs.add_parser("pins", help="the models Louise holds pinned in LocalAI: holders, stuck restores, "
                                       "failures (state/model-pins.json); read-only")
    p.set_defaults(fn=cmd_node_pins)
    p = nverbs.add_parser("resident", help="the models preloaded on the card for Ask (a trial): platform.toml "
                                           "[models] keep_ask_resident, preload_speech")
    rverbs = p.add_subparsers(dest="resident_verb", required=True)
    q = rverbs.add_parser("show", help="the switches, the node's mode, the budget (line, measured margin), and "
                                       "each model of the set in priority order with its roles, collections, "
                                       "loaded state, size, in the budget or not and why, and pin holders")
    q.set_defaults(fn=cmd_node_resident)

    hold = surfaces.add_parser("hold", help="your own copy: complete, current, checked")
    nouns = hold.add_subparsers(dest="noun", required=True)
    coll = nouns.add_parser("collection", help="a Codex and what derives from it")
    verbs = coll.add_subparsers(dest="verb", required=True)

    def root_arg(p):
        p.add_argument("--root", type=Path, default=None,
                       help="where collections live (default: ./collections or $LOUISE_ROOT)")

    p = verbs.add_parser("certify", help="sign a snapshot as this collection's certifier and write the "
                                         "pointer (03 §3.7; 09 §9.11)")
    root_arg(p); p.add_argument("collection"); p.add_argument("snapshot")
    p.set_defaults(fn=cmd_collection_certify)
    p = verbs.add_parser("new", help="a new collection, one workflow: calibrate, tolerance, create, CPU "
                                     "reference, gate, every input from the recipe (embedding stays off)")
    root_arg(p)
    p.add_argument("plugin")
    p.add_argument("--recipe", default=None, metavar="FILE",
                   help="the recipe (every case but a sister, `--sister-of`)")
    p.add_argument("--name", required=True, help="the collection's local name: the one thing only the "
                                                  "operator knows (RULE 2)")
    p.add_argument("--encoder", default=None, metavar="URL",
                   help="the endpoint of the recipe's encoder (required; with --re-create, the "
                        "predecessor's file's unless given)")
    p.add_argument("--cpu-model", default=None, metavar="NAME",
                   help="its CPU twin (gpu_layers 0): the tolerance and the CPU reference (default: the "
                        "encoder's name with -cpu, held to a CPU run of the same weights)")
    p.add_argument("--platform-image", default=None)
    p.add_argument("--no-gate", dest="no_gate", action="store_true",
                   help="stop after the CPU reference: its twin is qualified beside embedding, the "
                        "gate later with the node acquire-only (operator, 2026-12-16); run `new` again "
                        "with the same flags for the gate")
    p.add_argument("--re-create", dest="re_create", action="store_true",
                   help="case F: re-create the collection held under --name (RULE 1): its parts, "
                        "manifest, index and vectors carried, then its name")
    p.add_argument("--sister-of", dest="sister_of", default=None, metavar="COLLECTION",
                   help="case J: a sister of the held COLLECTION — its records, parts, manifest and "
                        "text index carried, none of its vectors — in the space of --space-from")
    p.add_argument("--space-from", dest="space_from", default=None, metavar="COLLECTION",
                   help="case E: a second collection in the space of the held COLLECTION — its space "
                        "and layers copied, its reference vectors reused, its endpoint and model")
    p.add_argument("--layer-param", dest="layer_param", action="append", default=None, metavar="KEY=VALUE",
                   help="with --sister-of, in place of --space-from: a sister in her sister's space with "
                        "this layer param changed (a new space: the same encoder, run and reference; "
                        "the value read as JSON, e.g. header=false). Repeatable")
    p.add_argument("--encoder-from", dest="encoder_from", default=None, metavar="COLLECTION",
                   help="with --sister-of, in place of --space-from: her sister's layers in a new space "
                        "with the held COLLECTION's encoder side (its encoder, window, instructions, "
                        "reference and tolerance, carried); her manifest and text index linked, she joins "
                        "her sister's index group")
    p.add_argument("--truncate", dest="truncate", type=int, default=None, metavar="N",
                   help="with --sister-of, in place of --space-from: her sister's space at its first N "
                        "dimensions (02 §2.7, a Matryoshka prefix): her reference and vectors her sister's, "
                        "derived, nothing embedded; her own text index, so her sister may be shelved")
    from app.hold.recreate import SAMPLE
    p.add_argument("--sample", type=int, default=SAMPLE, metavar="N",
                   help=f"with --re-create: chunks re-encoded by the new run and held to the stored "
                        f"vectors before the carry (default {SAMPLE})")
    p.add_argument("--dry-run", dest="dry_run", action="store_true",
                   help="resolve and check, then print what the run would do (with --re-create: what "
                        "differs, the space kept, the counts and bytes to carry, the room, the sample "
                        "and its seed) and the steps; stops before calibrate, writes nothing, takes no lock")
    _encoder_key_args(p)
    p.set_defaults(fn=cmd_collection_new)

    p = verbs.add_parser("create", help="write a Codex from a plugin and a recipe; print its id")
    root_arg(p)
    p.add_argument("plugin", nargs="?", default=None,
                   help="the plugin the collection is of; omit when the file is a whole Codex")
    p.add_argument("--recipe", default=None,
                   help="TOML with every Codex field the plugin does not default (06 §6.6); "
                        "`create deposit` takes none")
    p.add_argument("--name", default=None,
                   help="the collection's name; `create deposit` requires it (02 §2.9)")
    p.add_argument("--space", default=None, metavar="FILE",
                   help="create deposit: the space block, for the first deposit "
                        "collection on an encoder (later ones copy its space)")
    p.add_argument("--space-from", help="a Codex whose space and layers to copy byte for byte")
    p.add_argument("--platform-image", default=None,
                   help="the digest of the platform image this command runs in "
                        "(required with --recipe; hashed into collection_id)")
    p.add_argument("--encoder", default=None, metavar="URL",
                   help="this node's endpoint for the recipe's encoder: it embeds the "
                        "calibration set, and the collection file names it (a "
                        "collection names its own encoder; there is no default)")
    p.add_argument("--query-encoder", default=None, metavar="URL",
                   help="a bi-encoder's query side (MedCPT): its endpoint. The Codex pins "
                        "its reference vectors too (09 §9.12), and the collection "
                        "file names it as query_url")
    _encoder_key_args(p)
    p.add_argument("--calibration-set", default=None, metavar="FILE",
                   help="a PAIR space's calibration set: the 512 title-and-abstract pairs "
                        "tools/build_pair_calibration_set.py drew from the collection's "
                        "records, whose sha256 the recipe names as space.calibration.set "
                        "(09 §9.12); the member carries it")
    p.add_argument("--calibration-from", default=None, metavar="NAME",
                   help="a held collection whose document-side reference vectors and "
                        "envelope the new Codex reuses (RULE 1): its space must be the "
                        "recipe's but for the query side, the document engine included; "
                        "only the query side is embedded")
    p.add_argument("--run", default=None, metavar="YYYYMMDD",
                   help="for a plugin whose origin publishes dated dumps (wikipedia, wikidata): the "
                        "FIRST run the collection's records are built from, written into "
                        "origin.spec.files with delta.mode dated-dumps (09 §9.17) where the recipe "
                        "names none; a re-creation <name>.next takes the run <name> holds")
    # `create step` (02 §2.7, version 13): a step-sister over a held collection
    p.add_argument("--of", default=None, dest="step_of", metavar="COLLECTION",
                   help="create step: the held collection her method reads (its latest snapshot); "
                        "everything else is the node's (RULE 2)")
    p.add_argument("--prompt-file", default=None, dest="prompt_file", metavar="FILE",
                   help="create step, operators only: the prompt her describer reads each figure "
                        "with, instead of her source's own (or the platform's where it supplies "
                        "none); the file's UTF-8 text, surrounding whitespace removed, byte-exact "
                        "in her Codex (step_of.method.prompt, inside collection_id)")
    # `create annotations` (02 §2.10): claims about another collection's records
    p.add_argument("--annotates", default=None, metavar="COLLECTION", action="append",
                   help="create annotations: the collection the claims are about (id, prefix or name); "
                        "repeat for several targets (02 §2.10, amended 2026-10-20), each with its "
                        "own --from-snapshot in the same order")
    p.add_argument("--from-snapshot", default=None, dest="from_snapshot", metavar="ID", action="append",
                   help="create annotations: the target snapshot the claims are checked against "
                        "and hold from (the Codex's annotates.from_snapshot); one per --annotates")
    p.add_argument("--select", default=None, metavar="FILE", action="append",
                   help="create annotations: the rule file choosing which of the target's records the "
                        "claims are about (09 §9.3, amended 2026-11-18; TOML with id and version), "
                        "pinned in the Codex by its sha256; one per --annotates, '-' for a target "
                        "taken whole")
    p.add_argument("--container", default=None, choices=("jsonl", "parquet"),
                   help="create annotations: the record parts' container (09 §9.5, 2026-10-20); "
                        "jsonl unless said, and parquet is declared but not yet written")
    p.add_argument("--repin", action="store_true",
                   help="create annotations: the claims' own pins dropped and each pinned anew against the "
                        "targets, as an update re-checks them — for a re-created target whose records' text "
                        "moved (a new parser); what moved is said by method, and --dry-run says it first")
    p.add_argument("--claims", default=None, metavar="FILE",
                   help="create annotations: JSON Lines, one claim per line (09 §9.5, amended "
                        "2026-10-09)")
    p.add_argument("--title", default=None, help="create annotations: the Codex's title")
    p.add_argument("--summary", default=None, help="create annotations: the Codex's summary")
    p.add_argument("--annotator", default=None,
                   help="create annotations: whom the Codex credits (default: the claims' one "
                        "contributor)")
    p.add_argument("--snapshot", default=None, metavar="ID",
                   help="create annotations: this collection's first snapshot id (default: the "
                        "period that closed last, by its monthly cadence)")
    p.add_argument("--dry-run", action="store_true",
                   help="create annotations: check the claims against the target snapshot and print the "
                        "counts; write nothing")
    p.set_defaults(fn=cmd_create)

    p = verbs.add_parser("read", help="a step-sister: run her read gate (--gate), or read her source's "
                                       "figures with the describer her Codex names (03 §3.2)")
    root_arg(p); p.add_argument("name", help="the step-sister's local name")
    p.add_argument("--gate", action="store_true",
                   help="run the read gate over the read set and record its verdict; nothing is written "
                        "to her corpus")
    p.add_argument("--batch", type=int, default=16, help="figures per batch (each checked before and after)")
    p.add_argument("--limit", type=int, default=None, help="read at most this many figures in this pass")
    p.add_argument("--only", metavar="FILE", default=None,
                   help="read only the figures of these records (one uid or native id a line), whatever "
                        "her slices, before her whole pass; writes no progress and prunes nothing")
    p.set_defaults(fn=cmd_collection_read)

    p = verbs.add_parser("derive", help="a sister: her sister's corpus, with a new space, layers, "
                                         "schedule or work")
    root_arg(p); p.add_argument("codex_id")
    p.add_argument("--space-from", help="a Codex whose space and layers to copy byte for byte")
    p.add_argument("--space", help="JSON file with the space block")
    p.add_argument("--layers", help="JSON file with the layers list")
    p.add_argument("--update", help="JSON file: cadence, day, grace_days")
    p.add_argument("--work", help="JSON file: tokens, per")
    p.add_argument("--archives", nargs="*", default=None,
                   help="archive ids a sister in a new space draws on")
    p.add_argument("--encoder", default=None, metavar="URL",
                   help="this node's endpoint for her encoder: a sister in a new space embeds "
                        "her own reference there, and her file names it (default: the "
                        "[encoder] of the collection whose space she is in)")
    p.add_argument("--query-encoder", default=None, metavar="URL",
                   help="a bi-encoder's query side: its endpoint (09 §9.12)")
    _encoder_key_args(p)
    p.add_argument("--calibration-set", default=None, metavar="FILE",
                   help="a PAIR space's calibration set, when she embeds a reference of her "
                        "own in one (09 §9.12)")
    p.add_argument("--name", default=None, help="her local name (default: the plugin's, 07 §7.8)")
    p.add_argument("--accept", action="store_true", required=True,
                   help="creating a sister is an acceptance (02 §2.7)")
    p.set_defaults(fn=cmd_derive)

    p = verbs.add_parser("continue", help="a daughter: a new toolchain, the same space")
    root_arg(p); p.add_argument("codex_id")
    p.add_argument("--platform-image", required=True)
    p.add_argument("--through", "--continues-through", dest="continues_through", required=True,
                   help="the mother's LAST snapshot — the boundary, named from "
                        "the side that already exists")
    p.add_argument("--origin", help="JSON file with the new origin block")
    p.add_argument("--origin-reachable-until")
    p.add_argument("--reslice", action="store_true",
                   help="the slicing a creation would get now (wikidata: the family map of the "
                        "code's families) — every record and vector reused (A1g)")
    p.set_defaults(fn=cmd_continue)

    p = verbs.add_parser("replace", help="a corrective sister, with its reproducible defect")
    root_arg(p); p.add_argument("codex_id")
    p.add_argument("--defect", required=True,
                   help="JSON file: check, toolchain, witnesses, expected, observed, rationale")
    p.add_argument("--platform-image")
    p.add_argument("--space", help="JSON file with the space block")
    p.set_defaults(fn=cmd_replace)

    p = verbs.add_parser("list", help="collections held, with their lineage")
    root_arg(p); p.set_defaults(fn=cmd_list)

    def args_show(p):
        root_arg(p); p.add_argument("codex_id")
        # 07 §7.3 names `--json` on every show; this one prints 09 §9.3's object
        # in any case, so the flag is accepted and changes nothing (2026-10-06)
        p.add_argument("--json", action="store_true")
        p.add_argument("--card", action="store_true",
                       help="also the collection's card, whole, as the Library's page renders it "
                            "(read only: what it could not count is said)")

    p = verbs.add_parser("show", help="a Codex and the ids derived from it")
    args_show(p); p.set_defaults(fn=cmd_show)

    p = verbs.add_parser(
        "update", help="the update by cadence: the origin's next complete run fetched, read, built "
                       "into the next snapshot, embedded where it changed, and its previous run deleted "
                       "once that snapshot is published (docs/notes/collection-updates.md)")
    root_arg(p); p.add_argument("collection")
    p.add_argument("--dry-run", action="store_true",
                   help="what it would do now and what it would fetch; nothing moved or written")
    p.add_argument("--retry", action="store_true",
                   help="a step that failed three times waits for a human: try it again now")
    p.add_argument("--release-oom", choices=("cause", "diagnostic"), default=None,
                   help="lift the pass's MEMORY HOLD (a child a memory kill ended), saying the cause "
                        "determined or the diagnostic added (--text); what deploy/release-oom.sh runs")
    p.add_argument("--text", default=None, help="with --release-oom: the cause or the diagnostic, in words")
    p.add_argument("--json", action="store_true", help="the outcome as one JSON object")
    p.set_defaults(fn=cmd_collection_update)

    p = verbs.add_parser("refit", help="OFFLINE (the app's containers stopped, an operator pass): the "
                                       "collection's encoder window changed — the documents it cuts otherwise "
                                       "reset, the Codex rewritten, the new identity replaced everywhere; take a "
                                       "ZFS snapshot first")
    root_arg(p)
    p.add_argument("collection")
    p.add_argument("--reliability", default=None, metavar="FILE",
                   help="instead of --layer-param: a step-sister's default reliability index (a JSON list "
                        "of 09 §9.3 entries), written into her Codex at version 14 — her identity replaced "
                        "everywhere, no record or cut moved")
    p.add_argument("--reliability-of", dest="reliability_of", default=None, metavar="SISTER",
                   help="instead of --reliability: the index of her descriptions' AUTHOR (model and "
                        "prompt, 09 §9.3, 2026-12-12), taken from SISTER — a step-sister whose "
                        "descriptions the same author wrote — or from herself (re-keyed on the author); "
                        "another author is refused: it has no index until its own campaign")
    p.add_argument("--archive-credits-of", dest="archive_credits_of", default=None, metavar="SISTER",
                   help="instead of --layer-param: SISTER's archive entries for the archives her layers' "
                        "`archive:` rules read, as `derive` keeps them for a sister in a new space (02 §2.7, "
                        "amended 2026-12-18) — her identity replaced everywhere, no record or cut moved, and "
                        "her file states genesis_archive = \"\" (those vectors are SISTER's space's)")
    p.add_argument("--layer-param", dest="layer_param", action="append", default=None, metavar="KEY=VALUE",
                   help="the `fixed` layer's encoder window: max_tokens=N and tokenizer=sha256:…. Repeatable")
    p.add_argument("--dry-run", dest="dry_run", action="store_true",
                   help="the affected documents and parts, the collections re-keyed; writes nothing")
    p.add_argument("--processes", type=int, default=None, metavar="N",
                   help="at most N processes for the pass (default: the node profile's cores)")
    p.add_argument("--affected-max", dest="affected_max", type=int, default=None, metavar="N",
                   help="at most N documents cut otherwise (default: 1%% of the documents, at least 10); "
                        "a wider change is refused")
    p.set_defaults(fn=cmd_collection_refit)
    p = verbs.add_parser("refit-weights", help="OFFLINE: every collection whose encoder is the file --was adopts "
                                               "--weights, the same tensors byte for byte under other "
                                               "descriptive metadata — ids, snapshots, bundles and statements "
                                               "re-keyed in place, nothing embedded again; take a ZFS snapshot "
                                               "first")
    root_arg(p)
    p.add_argument("--was", required=True, metavar="OLD.gguf",
                   help="the weights file the collections' Codexes name now (its sha256 must be theirs)")
    p.add_argument("--weights", required=True, metavar="NEW.gguf",
                   help="the renamed file: proven the same tensors before anything is written")
    p.add_argument("--label", default=None, metavar="TEXT",
                   help="the encoders' label in the new Codexes (default: kept as it is)")
    p.add_argument("--dry-run", dest="dry_run", action="store_true",
                   help="the proof, the members and what each file becomes; writes nothing")
    p.set_defaults(fn=cmd_collection_refit_weights)
    p = verbs.add_parser(
        "migrate", help="add the §9.3 fields a Codex predates, each as null")
    root_arg(p); p.add_argument("name")
    p.add_argument("--apply", action="store_true",
                   help="write it; without this the change is only printed")
    p.set_defaults(fn=cmd_collection_migrate)

    p = verbs.add_parser("forget",
                         help="stop holding: remove this peer's copy and its state (07 §7.3)")
    root_arg(p); p.add_argument("collection")
    p.add_argument("--kinds", default=None,
                   help="only these members, comma-separated: `vectors`")
    p.add_argument("--yes", action="store_true",
                   help="required when stdin is not a terminal (07 §7.7)")
    p.add_argument("--dry-run", action="store_true", dest="dry_run",
                   help="name what would go; remove nothing")
    p.add_argument("--with-corpus", action="store_true", dest="with_corpus",
                   help="delete its corpus too (its origin folder): without it the corpus is kept and "
                        "named with its size (operator, 2026-12-02)")
    p.add_argument("--here", action="store_true",
                   help="in this process, for a node whose worker is not running; "
                        "otherwise queued for the worker, the one writer")
    p.set_defaults(fn=cmd_collection_forget)

    p = verbs.add_parser("unshare",
                         help="read no sister's text index any more: an empty index of its own, its "
                              "marks reset, indexed again by the worker (its lock: `node pause` it first)")
    root_arg(p); p.add_argument("collection")
    p.set_defaults(fn=cmd_collection_unshare)

    p = verbs.add_parser("rename",
                         help="the same collection under another local name: its directory, "
                              "shared folders, stored paths, pause and held file (07 §7.3)")
    root_arg(p); p.add_argument("collection"); p.add_argument("new_name", metavar="new-name")
    p.add_argument("--dry-run", action="store_true", dest="dry_run",
                   help="name what would move; move nothing")
    p.set_defaults(fn=cmd_collection_rename)

    p = verbs.add_parser("lock",
                         help="kept as it is: not searched or shared, nothing fetched or processed, "
                              "its models not loaded for it; only renamed, exported or removed "
                              "(07 §7.8 `locked`)")
    root_arg(p); p.add_argument("collection")
    p.set_defaults(fn=cmd_collection_lock)
    p = verbs.add_parser("unlock", help="served again from the worker's next round")
    root_arg(p); p.add_argument("collection")
    p.set_defaults(fn=cmd_collection_unlock)
    p = verbs.add_parser("ask-again",
                         help="ask the origin once more for what it held back — degraded units, what it "
                              "said it does not serve, what waits out a backoff; the fetch starts now")
    root_arg(p); p.add_argument("collection")
    p.set_defaults(fn=cmd_collection_ask_again)
    p = verbs.add_parser("state",
                         help="online (ready, lazy: searched) or offline (shelved, boxed: searched "
                              "by nobody, nothing fetched or processed, still seeding) — 07 §7.8 "
                              "`state`; the bytes do not move yet")
    root_arg(p); p.add_argument("collection")
    from app import collections as _collections_mod
    p.add_argument("state", choices=_collections_mod.STATES)
    p.add_argument("--apply", action="store_true",
                   help="move the bytes where the state says: ready / lazy, the vector table (the "
                        "collection paused); shelved / boxed and back, the whole folder to the archive "
                        "root (the node stopped); without it, the moves it needs are printed")
    p.set_defaults(fn=cmd_collection_state)

    p = verbs.add_parser("ack",
                         help="record the licence acknowledgement a yellow- "
                              "or red-class collection needs (09 §9.13)")
    root_arg(p); p.add_argument("collection", nargs="?", default=None)
    p.add_argument("--yes", action="store_true",
                   help="record WITHOUT printing the terms (07 §7.7). For a "
                        "script; a person should read them")
    p.add_argument("--web-sources", action="store_true", dest="web_sources",
                   help="accept the web-sources disclaimer, once for the node (04 §4.4)")
    p.add_argument("--origin-unchecked", action="store_true", dest="origin_unchecked",
                   help="record the decision to use a copy whose origin could not "
                        "be checked — no longer needed since 2026-11-01: the origin "
                        "check is shown and never waited for (03 §3.6)")
    p.set_defaults(fn=cmd_collection_ack)

    src_ = nouns.add_parser("source", help="a deposit collection's URL sources (06 §6.7)")
    sverbs_ = src_.add_subparsers(dest="verb", required=True)
    p = sverbs_.add_parser("add", help="subscribe a deposit collection to a URL")
    p.add_argument("collection"); p.add_argument("url")
    p.add_argument("--interval", type=int, default=60, help="minutes between fetches")
    p.add_argument("--here", action="store_true",
                   help="write in this process — only where no worker is running")
    p.set_defaults(fn=cmd_source_add)
    p = sverbs_.add_parser("erase", help="end a subscription and erase its deposit")
    p.add_argument("collection"); p.add_argument("url")
    p.add_argument("--yes", action="store_true")
    p.add_argument("--here", action="store_true",
                   help="write in this process — only where no worker is running")
    p.set_defaults(fn=cmd_source_erase)
    p = sverbs_.add_parser("list", help="the subscriptions, each with its last fetch")
    p.add_argument("collection"); p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_source_list)

    # ---- hold records ---------------------------------------------------
    dep = nouns.add_parser("deposit", help="a deposit collection's documents (02 §2.9)")
    dverbs = dep.add_subparsers(dest="verb", required=True)
    p = dverbs.add_parser("add", help="store a file as a deposit; an existing key is replaced whole")
    p.add_argument("collection"); p.add_argument("file")
    p.add_argument("--key", default=None, help="the deposit's key (default: the file's name)")
    p.add_argument("--here", action="store_true",
                   help="write in this process — only where no worker is running")
    p.set_defaults(fn=cmd_deposit_add)
    p = dverbs.add_parser("erase", help="remove a deposit, leaving no trace (02 §2.9)")
    p.add_argument("collection"); p.add_argument("key")
    p.add_argument("--yes", action="store_true")
    p.add_argument("--here", action="store_true",
                   help="write in this process — only where no worker is running")
    p.set_defaults(fn=cmd_deposit_erase)
    p = dverbs.add_parser("list", help="the collection's deposit keys")
    p.add_argument("collection"); p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_deposit_list)
    p = dverbs.add_parser("show", help="a deposit's text and its chunk count")
    p.add_argument("collection"); p.add_argument("key")
    p.set_defaults(fn=cmd_deposit_show)

    anns = nouns.add_parser("annotations", help="an annotations collection's claims (02 §2.10)")
    averbs = anns.add_subparsers(dest="verb", required=True)
    p = averbs.add_parser("update", help="the next snapshot of the SAME collection: the claims re-checked "
                                         "against the target's newer snapshot, or replaced by a new file")
    root_arg(p); p.add_argument("collection")
    p.add_argument("--claims", metavar="FILE", default=None,
                   help="the whole claim set from now on (JSON Lines): a claim made before keeps its uid, a new "
                        "one takes the next, one left out is tombstoned. Without it the claims held are re-checked")
    p.add_argument("--against", action="append", metavar="TARGET=SNAPSHOT", default=None,
                   help="the target snapshot the claims are checked against (default: the newest held); "
                        "once per target")
    p.add_argument("--snapshot", default=None,
                   help="this snapshot's id (default: the period after the previous one, written during it)")
    p.add_argument("--dry-run", action="store_true",
                   help="check and count what would change; write nothing")
    p.add_argument("--whole", action="store_true",
                   help="read every claimed record from the targets, even those their snapshots since the "
                        "claims' pin did not change (the default re-pins those from the claims' own pins: "
                        "the same bytes); for measuring the two")
    p.set_defaults(fn=cmd_annotations_update)
    p = averbs.add_parser("derive", help="run the method the collection's file records (method = ...) and "
                                         "update with its whole output — what the worker does by itself "
                                         "once the collection annotated holds a newer snapshot")
    root_arg(p); p.add_argument("collection")
    p.add_argument("--dry-run", action="store_true",
                   help="say whether a derivation is due and why, and for a method that shows one "
                        "(gutenberg-editions) what it would change per tier; write nothing")
    p.set_defaults(fn=cmd_annotations_derive)
    p = averbs.add_parser("claims", help="the claims the latest snapshot holds, one per line, pinned as its "
                                         "records hold them: a claims file `create annotations` reads (a "
                                         "re-created target's annotations collection is created from it)")
    root_arg(p); p.add_argument("collection")
    p.add_argument("--out", required=True, metavar="FILE", help="where the claims file is written")
    p.set_defaults(fn=cmd_annotations_claims)
    p = averbs.add_parser("index", help="build the claim index on disk of a LARGE annotations collection's "
                                        "current snapshot (more than 250,000 claims): searched in place, "
                                        "never loaded into the web's memory, with its work components. create, "
                                        "update and the worker build them themselves (the worker only where its run "
                                        "mode indexes: not in query mode); this builds what is missing now")
    root_arg(p); p.add_argument("collection")
    p.set_defaults(fn=cmd_annotations_index)

    recs = nouns.add_parser("records", help="the parsed text of documents")
    rverbs = recs.add_subparsers(dest="verb", required=True)

    def args_records_build(p):
        root_arg(p); p.add_argument("collection")
        p.add_argument("--corpus",
                       help="the origin directory to parse (default: the "
                            "collection's own, <root>/<name>/origin, 07 §7.8)")
        p.add_argument("--snapshot", dest="snapshot_id",
                       help="the cutoff to build to")
        p.add_argument("--shard-records", type=int, dest="records_per_shard",
                       help="override the Codex's slicing.shard_records (tests)")
        p.add_argument("--records-from", dest="records_from", metavar="COLLECTION",
                       help="take the record lines of this held collection's latest snapshot "
                            "instead of parsing — a daughter or re-creation that changes only "
                            "the slicing (RULE 1)")
        p.add_argument("--records-from-discarded", dest="records_from_discarded", metavar="SNAPSHOT",
                       help="take the record lines of this collection's own discarded snapshot "
                            "(`hold snapshot discard`) instead of parsing them; cut afresh (RULE 1)")

    p = rverbs.add_parser("build", help="parse, slice, shard, hash")
    args_records_build(p); p.set_defaults(fn=cmd_records_build)
    p = rverbs.add_parser("fetch", help="run the acquisition spec for slices or a profile (06 §6.2): "
                                        "the origin's files, on the node's budget")
    p.add_argument("collection")
    which = p.add_mutually_exclusive_group()
    which.add_argument("--slice", nargs="+", default=None, metavar="SLICE",
                       help="the slices to fetch, as the SHARD's paths name them (lang=it), or "
                            "`all`; what a complete fetch took is recorded in the collection's file")
    which.add_argument("--profile", default=None,
                       help="a profile the acquisition spec declares (default: the "
                            "collection file's)")
    p.add_argument("--snapshot", default=None, metavar="ID",
                   help="run the spec to this snapshot's cutoff (2026-09), by the origin's cutoff rule")
    p.add_argument("--dry-run", action="store_true", dest="dry_run",
                   help="print the plan — files, bytes, the licence state — and fetch nothing")
    p.set_defaults(fn=cmd_records_fetch)

    p = rverbs.add_parser("validation", help="write validation.json from the Codex")
    root_arg(p); p.add_argument("collection")
    p.set_defaults(fn=cmd_records_validation)

    p = rverbs.add_parser("relations", help="the relations parts of the parts already built, no record "
                                            "part touched (09 §9.14; RULE 1)")
    root_arg(p); p.add_argument("collection")
    p.add_argument("--snapshot", dest="snapshot_id",
                   help="the snapshot the edges are written for (default: the one `snapshot create` takes)")
    p.set_defaults(fn=cmd_records_relations)

    p = rverbs.add_parser("carry", help="a re-created collection's parts from its predecessor's snapshot, each "
                                        "line's origin rewritten by the plugin, every other byte taken; then "
                                        "its first snapshot (RULE 1; 02 §2.4 A1c)")
    root_arg(p); p.add_argument("collection", help="the re-created collection (the target)")
    p.add_argument("--from", dest="from_ref", required=True, metavar="COLLECTION",
                   help="the predecessor whose latest snapshot's parts are carried")
    p.add_argument("--workers", type=int, default=None,
                   help="parts in parallel (default: the node profile's processes)")
    p.add_argument("--dry-run", action="store_true", help="check and size it; write nothing")
    p.set_defaults(fn=cmd_records_carry)

    p = rverbs.add_parser("relocate", help="every record's origin written again from the manifest by the "
                                           "build's own function; the parts that change rewritten by the "
                                           "build's writer (RULE 1; refused while a snapshot lists them)")
    root_arg(p); p.add_argument("collection")
    p.add_argument("--corpus", required=True, metavar="DIR", help="the origin base the build used")
    p.add_argument("--workers", type=int, default=None, help="parts in parallel (default: the cpu quota)")
    p.add_argument("--dry-run", action="store_true", help="count what would change; write nothing")
    p.set_defaults(fn=cmd_records_relocate)

    p = rverbs.add_parser("seal", help="the certifier captures the seals' evidence into seals/<snapshot>.json "
                                       "(03 §3.7; 09 §9.15), each seal validated offline first")
    root_arg(p); p.add_argument("collection"); p.add_argument("snapshot")
    p.add_argument("--files", required=True, metavar="DIR", help="the sealed origin files (.p7m): every file under it")
    p.add_argument("--trusted-list", required=True, dest="trusted_list", metavar="FILE",
                   help="the national trusted list (ETSI TS 119 612 XML) the chains validate against; kept by its hash")
    p.add_argument("--lotl", required=True, metavar="FILE",
                   help="the EU list of trusted lists: the national list must be signed by a key its pointer names")
    p.add_argument("--lotl-signers", required=True, dest="lotl_signers", metavar="FILE",
                   help="the certificates the Official Journal announces for signing the LOTL (PEM or DER)")
    p.add_argument("--url", help="where the trusted list is published")
    p.add_argument("--format", default="cades", choices=["cades", "pades", "xades"],
                   help="the envelope: a CMS .p7m, the signature inside a PDF, or an XML signature")
    p.add_argument("--revocation", action="append", metavar="FILE",
                   help="an OCSP response or CRL (DER) obtained for the chain; repeatable")
    p.add_argument("--fetch-revocation", action="store_true", dest="fetch_revocation",
                   help="ask each certificate's OCSP responder, else its CRL point, now (on the budget)")
    p.set_defaults(fn=cmd_records_seal)

    p = rverbs.add_parser("check",
                          help="`hold check --checks roots,records"
                               "[,records-vs-origin][,origin-seal]` and nothing else")
    root_arg(p); p.add_argument("collection")
    p.add_argument("--seal", action="store_true",
                   help="adds `origin-seal`: the seals member validated offline against the trusted list held")
    p.add_argument("--origin", dest="origin_dir", metavar="DIR",
                   help="an origin base to re-fetch and re-parse from; "
                        "adds `records-vs-origin`. Without it `--sample` "
                        "affects nothing this command runs (07 §7.3)")
    p.add_argument("--origin-mib", type=int, metavar="N",
                   help="raise what `records-vs-origin` may read of the origin "
                        "for this run (default and floor: 256 MiB)")
    p.add_argument("--sample",
                   help="raise the plan's shard fraction for this run")
    p.add_argument("--seed", help="32 bytes as hex")
    p.add_argument("--snapshot", help="which snapshot (default: the latest)")
    p.add_argument("--live", metavar="DIR",
                   help="with --seal: live mode — the sealed files under DIR re-validated now (03 §3.7)")
    p.add_argument("--shards", nargs="+", metavar="SLICE/NNNNN",
                   help="run every check on these parts alone, in place of the seeded sample "
                        "(a slice as the snapshot names it, e.g. lang=en/pages=12M/00042)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_records_check)

    p = rverbs.add_parser("show", help="one record of the current snapshot with its layer and chunks, "
                                       "or a whole shard as JSON Lines")
    root_arg(p); p.add_argument("collection")
    p.add_argument("record_id", nargs="?", default=None, help="a uid, e.g. pubmed:38112034")
    p.add_argument("--shard", default=None, metavar="SLICE/N", help="the whole shard, as stored (09 §9.5)")
    p.add_argument("--raw", action="store_true", help="the record without its chunks")
    p.set_defaults(fn=cmd_records_show)

    # ---- hold config ----------------------------------------------------
    iss = nouns.add_parser("issues", help="the origin's inconsistencies the parses met (06 §6.1)")
    isverbs = iss.add_subparsers(dest="verb", required=True)
    p = isverbs.add_parser("list", help="each document's flagged origin inconsistencies, by uid, "
                                        "with the counts per code")
    root_arg(p); p.add_argument("collection")
    p.add_argument("--code", default=None, help="only this code's documents")
    p.add_argument("--limit", type=int, default=None, help="at most N documents' issues")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_issues_list)

    cfg = nouns.add_parser("config", help="the effective configuration, each value with its tier (07 §7.8)")
    cverbs = cfg.add_subparsers(dest="verb", required=True)
    p = cverbs.add_parser("show", help="each collection's effective values and the tier each comes from")
    p.add_argument("collection", nargs="?", default=None)
    p.set_defaults(fn=cmd_config_show)
    p = cverbs.add_parser("apply", help="apply the files now, as the node does at start: a runtime "
                                        "override gives way to the file's value")
    p.add_argument("collection", nargs="?", default=None)
    p.add_argument("--set", action="append", default=None, metavar="KEY=VALUE", dest="set",
                   help="write one value into the collection's file first, then apply it; "
                        "repeatable (embed=off, share=true, encoder.url=…; 07 §7.8)")
    p.set_defaults(fn=cmd_config_apply)

    # ---- hold snapshot --------------------------------------------------
    snaps = nouns.add_parser("snapshot", help="a collection's records at one cutoff")
    sverbs = snaps.add_subparsers(dest="verb", required=True)

    def args_snapshot_create(p):
        root_arg(p); p.add_argument("collection")
        p.add_argument("--snapshot", dest="snapshot_id",
                       help="the id; by default the period that closed, "
                            "from the Codex's clock")
        p.add_argument("--shards-from", dest="shards_from", default=None,
                       metavar="FROM[:SNAPSHOT]",
                       help="seed the parts from another collection's byte-identical ones "
                            "(its latest snapshot, or the one named), linked and checked; "
                            "refused unless every record-deciding field agrees. The "
                            "snapshot is then the source's period unless --snapshot names one")

    def args_collection(p):
        root_arg(p); p.add_argument("collection")

    p = sverbs.add_parser("create",
                          help="freeze the current records as this period's snapshot")
    args_snapshot_create(p); p.set_defaults(fn=cmd_snapshot_create)

    p = sverbs.add_parser("list", help="the chain this peer holds")
    args_collection(p); p.set_defaults(fn=cmd_snapshot_list)

    p = sverbs.add_parser("discard", help="move aside the latest snapshot, which nothing published "
                                          "names, with its parts; its derived indexes go (RULE 1)")
    args_collection(p); p.add_argument("snapshot_id", metavar="snapshot")
    p.add_argument("--yes", action="store_true", help="discard; without it, say what would move")
    p.add_argument("--repair", action="store_true",
                   help="after a discard made before 2026-11-16 that moved the next build's parts: "
                        "bring the latest snapshot's back, put the discarded one's aside")
    p.set_defaults(fn=cmd_snapshot_discard)

    p = sverbs.add_parser("delta", help="what changed between two held snapshots of the chain")
    args_collection(p)
    p.add_argument("from_snapshot", metavar="from"); p.add_argument("to_snapshot", metavar="to")
    p.set_defaults(fn=cmd_snapshot_delta)

    # ---- hold index -----------------------------------------------------
    idx = nouns.add_parser("index", help="the vector table's indexes")
    iverbs = idx.add_subparsers(dest="verb", required=True)
    p = iverbs.add_parser("build", help="the book_id and vector indexes of the vector table, now")
    args_collection(p)
    which = p.add_mutually_exclusive_group()
    which.add_argument("--text", action="store_true",
                       help="refused: the node's fts stage builds the text index")
    which.add_argument("--vector", action="store_true", help="the vector table's indexes")
    p.add_argument("--type", default=None, help="the vector index type (default: VECTOR_INDEX_TYPE)")
    p.add_argument("--partitions", type=int, default=None,
                   help="IVF partitions (default: from the row count)")
    p.add_argument("--dry-run", action="store_true", dest="dry_run")
    p.set_defaults(fn=cmd_index_build)
    p = iverbs.add_parser("show", help="rows, the vector index and what it has not folded in, "
                                       "the book_id index")
    args_collection(p); p.set_defaults(fn=cmd_index_show)

    # ---- hold rage-settings --------------------------------------------
    esn = nouns.add_parser("rage-settings",
                           help="RAGE's settings (texts a request, requests in flight) "
                                "recommended per card type, signed in the SHARD "
                                "(09 §9.19; never binding)")
    esverbs = esn.add_subparsers(dest="verb", required=True)
    p = esverbs.add_parser("show", help="every signer's entries, and what applies here")
    root_arg(p); p.add_argument("collection")
    p.add_argument("--card", metavar="DRIVER:VENDOR:DEVICE",
                   help="a card type instead of this node's (e.g. xe:8086:e223)")
    p.set_defaults(fn=cmd_rage_settings_show)
    p = esverbs.add_parser("record", help="sign this node's measured settings for its card")
    root_arg(p); p.add_argument("collection")
    p.add_argument("--batch", type=int, help="texts a request")
    p.add_argument("--concurrency", type=int, help="requests in flight")
    p.add_argument("--busy", help="the card's compute engine busy share, a decimal (0.82)")
    p.add_argument("--chunks-per-s", dest="chunks_per_s", help="chunks a second, a decimal")
    p.add_argument("--window-s", dest="window_s", type=int, help="the window measured, seconds")
    p.add_argument("--card", metavar="DRIVER:VENDOR:DEVICE",
                   help="the card type measured, where the node has several")
    p.set_defaults(fn=cmd_rage_settings_record)

    # ---- hold embedder --------------------------------------------------
    embd = nouns.add_parser("embedder", help="is this peer's encoder the space's?")
    everbs = embd.add_subparsers(dest="verb", required=True)

    p = everbs.add_parser("check", help="the calibration gate, per embedder (03 §3.3): one gate of "
                                         "the run for every held collection on it")
    root_arg(p)
    p.add_argument("collection", metavar="EMBEDDER",
                   help="the encoder's model as a collection file names it (`embed_model`, or "
                        "`query_model` for a query side), or a held collection: its embedders")
    p.add_argument("--accept", action="store_true",
                   help="record a passing run as this peer's statement (09 §9.12)")
    p.add_argument("--model", metavar="NAME",
                   help="gate this model name instead of the file's `embed_model`: a "
                        "candidate YAML, before the live one moves to it")
    p.add_argument("--query-model", metavar="NAME",
                   help="the same for the query side (`query_model`)")
    p.add_argument("--remeasure", action="store_true",
                   help="gate the run again even where the space already holds a passing "
                        "statement for it (by default that statement is taken, as the "
                        "worker takes it, after its sixteen texts are re-checked)")
    p.set_defaults(fn=cmd_embedder_check)

    p = everbs.add_parser("cpu-reference",
                          help="keep the calibration set as the encoder's CPU twin embeds it "
                               "(every gate compares its run with it)")
    root_arg(p); p.add_argument("collection", nargs="?")
    p.add_argument("--check", action="store_true",
                   help="read-only: per collection (every one held where none is named) and role, whether "
                        "the gate would find its CPU reference, and the command that makes a missing one")
    p.add_argument("--model", metavar="NAME", help="the CPU twin's model name (default: the encoder's "
                                                    "with -cpu, held to a CPU run of the same weights)")
    p.add_argument("--query-model", metavar="NAME", help="the query side's CPU twin (default: its "
                                                          "encoder's with -cpu, where the space has one)")
    p.add_argument("--again", action="store_true",
                   help="make a role again even where this run already kept it")
    p.add_argument("--compare", action="store_true",
                   help="read-only: the twin's answers to the sixteen fingerprint texts against the "
                        "kept reference, byte for byte (before a CPU engine swap); writes nothing")
    p.set_defaults(fn=cmd_embedder_cpu_reference)

    p = everbs.add_parser("benchmark", help="tokens per second on the calibration set")
    root_arg(p); p.add_argument("collection"); p.set_defaults(fn=cmd_embedder_benchmark)

    p = everbs.add_parser("calibrate", help="the tolerance a space can bear")
    # no --root: it runs before any collection exists (03 §3.3)
    p.add_argument("--encoder-weights", required=True,
                   help="the reference encoder's weights digest (09 §9.3)")
    p.add_argument("--engine", required=True, metavar="FILE",
                   help="the reference engine: url, [engine] (09 §9.3)")
    p.add_argument("--against", nargs="+", default=[], metavar="FILE",
                   help="another build: url, weights, [engine]")
    p.add_argument("--ctx", type=int, required=True,
                   help="the space's input window in tokens; texts are cut as the gate cuts them")
    p.add_argument("--set", dest="set_id", metavar="SHA256",
                   help="the calibration set (default: the platform's text set)")
    p.add_argument("--pairs", default=None, metavar="FILE",
                   help="a PAIR space: its calibration set, the pairs "
                        "tools/build_pair_calibration_set.py drew, embedded as pairs "
                        "(09 §9.12); not with --set")
    p.add_argument("--document-instruction", default=None, metavar="TEXT",
                   help="the space's space.document.instruction (09 §9.3, Codex version 11), "
                        "prepended to every text as the documents will be: Nemotron's "
                        "\"passage: \"; not with --pairs")
    p.add_argument("--cut", required=True, choices=("characters", "tokens"),
                   help="how the space cuts an input longer than --ctx: its recipe's `cut`. "
                        "The tolerance and the CPU reference are measured on the inputs the "
                        "gate sends; stated, never defaulted (2026-11-06: a token space "
                        "calibrated by characters failed its gate at 0.974831)")
    p.set_defaults(fn=cmd_embedder_calibrate)

    p = everbs.add_parser("run", help="the run an endpoint states now — engine, weights, driver, "
                                      "run id — as JSON, for writing a recipe")
    p.add_argument("--encoder", required=True, metavar="URL")
    p.add_argument("--api", default=None, choices=("openai", "ollama", "vega"))
    p.add_argument("--model", default=None, help="the model asked (required where the URL names none)")
    p.add_argument("--query", action="store_true", help="the query side's run")
    p.add_argument("--pair", action="store_true", help="probe in the pair form (09 §9.3)")
    p.set_defaults(fn=cmd_embedder_run)

    p = everbs.add_parser("tree-diff",
                          help="what differs between two backend trees — the per-file lists "
                               "two engine images are the digests of, read from VeGa or from "
                               "files — path by path (vega.md §12)")
    p.add_argument("before", help="an engine image digest (read from VEGA_URL) or a JSON file")
    p.add_argument("after", help="the other, the same way")
    p.add_argument("--json", action="store_true", dest="as_json",
                   help="the whole diff as JSON, entries included, instead of one line a path")
    p.set_defaults(fn=cmd_embedder_tree_diff)

    p = everbs.add_parser("rebaseline",
                          help="accept a changed backend: re-record the probe baseline "
                               "(Codex version 1 or 2 only)")
    root_arg(p); p.add_argument("collection")
    p.add_argument("--yes", action="store_true",
                   help="replace an existing baseline (plan a re-embed)")
    p.set_defaults(fn=cmd_embedder_rebaseline)

    vecs = nouns.add_parser("vectors", help="this peer's vectors, and the bundles that carry them")
    vverbs = vecs.add_subparsers(dest="verb", required=True)
    p = vverbs.add_parser("build",
                          help="embed this peer's own chunks that have no "
                               "vector yet")
    root_arg(p); p.add_argument("collection")
    p.add_argument("--snapshot",
                   help="which snapshot's shards (default: the latest held)")
    p.add_argument("--delta", metavar="ID",
                   help="embed exactly the shards holding `delta.added ∪ "
                        "delta.changed` of snapshot ID (07 §7.3)")
    p.add_argument("--shard", help="one shard, as \"<slice>/<n>\"")
    p.add_argument("--slice", nargs="*", help="whole slices, by their value")
    p.add_argument("--dry-run", action="store_true",
                   help="print what would be embedded and exit 0 without "
                        "writing a byte (07 §7.7)")
    p.set_defaults(fn=cmd_vectors_build)

    figs = nouns.add_parser("figures", help="this collection's figures in its own space "
                                             "(docs/notes/figure-embeddings.md)")
    fverbs = figs.add_subparsers(dest="verb", required=True)
    p = fverbs.add_parser("embed", help="embed the carried figures that have no vector yet "
                                        "(the space's figure load, 09 §9.3 `space.figures`)")
    root_arg(p); p.add_argument("collection")
    p.add_argument("--snapshot", help="which snapshot's records (default: the latest held)")
    p.add_argument("--shard", help="one shard, as \"<slice>/<n>\"")
    p.add_argument("--slice", nargs="*", help="whole slices, by their value")
    p.add_argument("--dry-run", action="store_true",
                   help="count what would be embedded and exit 0 without asking the encoder")
    p.set_defaults(fn=cmd_figures_embed)

    p = vverbs.add_parser("export",
                          help="a signed bundle of one shard's vectors (09 §9.7)")
    root_arg(p); p.add_argument("collection")
    p.add_argument("--shard", required=True,
                   help="which shard, as \"<slice>/<n>\" — e.g. lang=it/00007. "
                        "One shard per bundle: §9.7's header has a single "
                        "`shard` field, so a bundle spanning two cannot be "
                        "described by a conformant header")
    p.add_argument("--out", required=True,
                   help="the bundle DIRECTORY to write — §9.7 defines four "
                        "files and fixes no container")
    p.add_argument("--snapshot",
                   help="which snapshot's records (default: the latest held)")
    p.add_argument("--max-chunks", type=int, dest="max_chunks",
                   default=None,
                   help="chunks per bundle; a shard with more becomes "
                        "several, split on record boundaries. Default "
                        "15,000 (operator, 2026-09-10; 09 §9.10's worked "
                        "example is two bundles of 14,800 and 15,200)")
    p.set_defaults(fn=cmd_vectors_export)

    p = vverbs.add_parser("import",
                          help="a peer's bundle through 03 §3.5's T0–T3 ladder")
    root_arg(p); p.add_argument("collection")
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--bundle",
                     help="the bundle DIRECTORY to import (09 §9.7's four files)")
    src.add_argument("--archive", metavar="ID",
                     help="a published pre-embedded set from the platform's "
                          "registry, e.g. medcpt-pubmed. Refused unless this "
                          "collection's `credits` names it (06 §6.6)")
    p.add_argument("--corpus", metavar="DIR",
                   help="with --archive: the corpus directory. REQUIRED when "
                        "the archive keeps its vectors in the corpus itself "
                        "(adapter corpus-embedded) — there is nowhere else "
                        "to read them from")
    p.add_argument("--shards", nargs="*",
                   help="with --archive: only these shards (default: all)")
    p.add_argument("--snapshot",
                   help="which snapshot's records to check against "
                        "(default: the one the bundle names)")
    p.add_argument("--strict", action="store_true",
                   help="admit only the producer keys named by --allow. OFF by "
                        "default: an empty allow list admits nothing, and 08 "
                        "§8.1 forbids refusing a key merely for being new")
    p.add_argument("--allow", nargs="*", default=[],
                   help="producer public keys --strict admits")
    p.add_argument("--require-t3", action="store_true",
                   help="exit 3 rather than import when no encoder is "
                        "reachable. Off by default: T0, T1 and T2 are what "
                        "make a bundle usable and T3 is recorded as SKIPPED")
    p.add_argument("--seed",
                   help="hex seed for T3's sample, to repeat a check "
                        "deliberately (default: fresh randomness, printed)")
    p.add_argument("--budget", action="store_true",
                   help="subject this arrival to 08 §8.2's hourly allowance "
                        "for keys whose work this peer has not seen "
                        "reproduced. Off by default: an operator naming a "
                        "path is not material arriving from a stranger")
    p.add_argument("--retry", action="store_true",
                   help="with --archive: put the archive's rejected shards (or "
                        "those of --shards) back in line for the worker; "
                        "imports nothing now")
    p.set_defaults(fn=cmd_vectors_import)

    p = vverbs.add_parser("show", help="the coverage map: covered chunks per shard, leaders, "
                                       "producers, vitality (09 §9.10)")
    root_arg(p); p.add_argument("collection")
    p.set_defaults(fn=cmd_vectors_show)
    p = vverbs.add_parser("check",
                          help="03 §3.2's `vectors-sample` over this peer's "
                               "own vectors")
    root_arg(p); p.add_argument("collection")
    p.add_argument("--snapshot",
                   help="which snapshot's shards to sample (default: the "
                        "latest held)")
    p.add_argument("--sample",
                   help="raise the plan's shard fraction for this run, as a "
                        "decimal string. It cannot lower it (07 §7.3)")
    p.add_argument("--seed",
                   help="hex seed for the draw, to repeat a check (default: "
                        "fresh randomness, printed)")
    p.add_argument("--drop", action="store_true",
                   help="empty a row that no longer reproduces (02 §2.4) so "
                        "the coverage map stops claiming it. Off by default: "
                        "deleting vectors on a cosine is an operator's call")
    p.set_defaults(fn=cmd_vectors_check)
    p = vverbs.add_parser("validity-columns",
                          help="add the validity columns a versioned collection's "
                               "vector table was written without: rebuilt in place, "
                               "every vector kept; then `hold index build --vector`")
    root_arg(p); p.add_argument("collection")
    p.set_defaults(fn=cmd_vectors_validity_columns)
    p = vverbs.add_parser("source-hashes",
                          help="the source_hash column a vector table written before it "
                               "lacks: the record each vector was made for, from the "
                               "snapshot and the manifest, no encoder; a dry run unless "
                               "--apply (the collection paused)")
    root_arg(p); p.add_argument("collection")
    p.add_argument("--apply", action="store_true",
                   help="write the column (the collection must be paused)")
    p.set_defaults(fn=cmd_vectors_source_hashes)
    p = vverbs.add_parser("reembed",
                          help="every vector made again by the encoder that serves the "
                               "collection now: documents marked, the embed stage replaces "
                               "them; a versioned collection's shared texts once each")
    root_arg(p); p.add_argument("collection")
    p.set_defaults(fn=cmd_vectors_reembed)
    p = vverbs.add_parser("move",
                          help="the vector table moved between the data pool (hot, searched) and "
                               "the build area (LOUISE_BUILD_DIR): copied, verified, switched, the "
                               "source removed; a dry run unless --apply (the collection paused)")
    root_arg(p); p.add_argument("collection")
    p.add_argument("--to", required=True, choices=("hot", "build", "lazy"),
                   help="hot: where searches read it, beside the collection or in the Lance root "
                        "(LOUISE_LANCE_ROOT: a table beside its collection is adopted by a rename on "
                        "its own filesystem, copied across two); build: the build area; lazy: with a "
                        "Lance root, the directory beside the collection on the data pool (07 §7.8 "
                        "`state = \"lazy\"`)")
    p.add_argument("--apply", action="store_true",
                   help="move it (the collection must be paused); without it, what it would move, "
                        "the room, the time and the bytes freed")
    p.set_defaults(fn=cmd_vectors_move)

    key = nouns.add_parser("key", help="this peer's key, the trust list, a certifier's anchor")
    kverbs = key.add_subparsers(dest="verb", required=True)
    p = kverbs.add_parser("create", help="this peer's key, at NODE_KEY_PATH, once")
    p.set_defaults(fn=cmd_key_create)
    p = kverbs.add_parser("trust", help="the trust list: allow, deny, forget, lift a burn (09 §9.8)")
    root_arg(p); p.add_argument("key")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--deny", action="store_true", help="ignore this key's attestations, digests and bundles")
    g.add_argument("--remove", action="store_true", help="forget this key: neither allowed nor denied")
    g.add_argument("--restore", action="store_true", help="lift a burn by a proof of forgery (03 §3.5)")
    p.set_defaults(fn=cmd_key_trust)
    p = kverbs.add_parser("anchor", help="check a certifier's key against its anchor now (03 §3.7)")
    root_arg(p); p.add_argument("collection")
    p.set_defaults(fn=cmd_key_anchor)
    p = kverbs.add_parser("show", help="this peer's public key; the trust list with each key's state")
    root_arg(p)
    p.set_defaults(fn=cmd_key_show)

    p = nouns.add_parser("check",
                         help="run the collection's validation plan (03 §3.2) "
                              "and attest what completed")
    root_arg(p); p.add_argument("collection")
    p.add_argument("--checks",
                   help="a comma-separated subset of 03 §3.2's table; the "
                        "default is the collection's own plan")
    p.add_argument("--sample",
                   help="raise the plan's shard fraction for this run, as a "
                        "decimal string. It cannot lower it (07 §7.3)")
    p.add_argument("--seed",
                   help="32 bytes as hex; the default is fresh OS entropy, "
                        "and it is printed and published in the attestation")
    p.add_argument("--snapshot",
                   help="which snapshot to check (default: the latest held)")
    p.add_argument("--origin", dest="origin_dir", metavar="DIR",
                   help="an origin base to re-fetch and re-parse from, for "
                        "`records-vs-origin` (03 §3.2). Without it the Codex's "
                        "own network origin is asked where it names one; else "
                        "that check is inconclusive, never a pass")
    p.add_argument("--origin-else", dest="origin_else", metavar="DIR",
                   help="where the Codex names no network origin, re-parse from DIR "
                        "(the nightly check gives the kept copy): the parser and the "
                        "copy agreeing is said as such, inconclusive for the origin; a "
                        "copy that does not give its records still fails")
    p.add_argument("--origin-mib", type=int, metavar="N",
                   help="raise what `records-vs-origin` may read of the origin "
                        "for this run: 256 MiB by default, and never less "
                        "(03 §3.2)")
    p.add_argument("--against", metavar="FILE",
                   help="`image-equivalence` (03 §3.4): the reference image's re-parse of a "
                        "sample, written by tools/reparse_lines.py under the Codex's own image")
    p.add_argument("--shards", metavar="SLICE/NNNNN,…",
                   help="run every check on these shards alone, in place of its sample — how a "
                        "received claim is reproduced here (03 §3.6)")
    p.add_argument("--live", metavar="DIR",
                   help="`origin-seal` in live mode (03 §3.7): the sealed files under DIR re-validated now "
                        "against the current trusted list and fresh revocation responses")
    p.add_argument("--json", action="store_true",
                   help="09 §9.8's report object")
    p.add_argument("--keep-attested", dest="keep_attested", action="store_true",
                   help="roots, records, chunks and records-vs-origin that this peer's own PASS attestation "
                        "of this very snapshot, younger than one cadence, already covers are reported from it "
                        "and not run again — the scheduled check's first run of a snapshot (03 §3.4, "
                        "amended 2026-12-18)")
    p.add_argument("--build", action="store_true",
                   help="the BUILD's checks instead of the plan's: how the collection was made on this "
                        "node (one unit one live row; a document with no chunk states why), from its "
                        "manifest, read-only, never attested; --checks names some of them")
    p.set_defaults(fn=cmd_check)

    user = surfaces.add_parser("user", help="who may search: tokens, roles, expiry (07 §7.4; app/users.py)")
    uverbs = user.add_subparsers(dest="verb", required=True)
    p = uverbs.add_parser("add", help="a new user; its token is printed once")
    p.add_argument("name")
    p.add_argument("--role", default="user", choices=("user", "admin"))
    p.add_argument("--expires", default=None, help="never (default), 90d, 2027-03-31 or an ISO time")
    p.set_defaults(fn=cmd_user)
    p = uverbs.add_parser("list", help="name, role, state, expiry, last seen; never a token")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_user)
    p = uverbs.add_parser("role", help="change a user's role")
    p.add_argument("name")
    p.add_argument("role", choices=("user", "admin"))
    p.set_defaults(fn=cmd_user)
    p = uverbs.add_parser("expire", help="set or clear the expiry: a date, 90d, or never")
    p.add_argument("name")
    p.add_argument("expires")
    p.set_defaults(fn=cmd_user)
    p = uverbs.add_parser("voice", help="the voice the user's answers are read in: a voice profile "
                                        "(GET /ask/voices), or none for the node's")
    p.add_argument("name")
    p.add_argument("voice")
    p.set_defaults(fn=cmd_user)
    p = uverbs.add_parser("voiceprint", help="whether the user has a voiceprint (speaker recognition) and "
                                             "when it was made; --forget deletes it. Only the reader enrols")
    p.add_argument("name")
    p.add_argument("--forget", action="store_true", help="delete the voiceprint")
    p.set_defaults(fn=cmd_user)
    p = uverbs.add_parser("hides", help="what each id of the users tab's hide lists is today: held, an id a "
                                        "held collection had (a change of id lost the hide), or gone; "
                                        "--repair re-points the lost ones. Read-only without it")
    p.add_argument("--repair", action="store_true", help="re-point every id a held collection had to the id "
                                                         "it has now (users.toml, through its writer)")
    p.add_argument("--json", action="store_true")
    root_arg(p)
    p.set_defaults(fn=cmd_user)
    for verb, what in (("reissue", "a new token, printed once; the old one stops working now"),
                       ("revoke", "the token stops working; the entry and its voiceprint stay (reissue restores it)"),
                       ("remove", "the entry deleted, and its voiceprint")):
        p = uverbs.add_parser(verb, help=what)
        p.add_argument("name")
        p.set_defaults(fn=cmd_user)

    dev = surfaces.add_parser("dev", help="operator instruments; read-only unless the line says otherwise (07 §7.3)")
    dverbs = dev.add_subparsers(dest="verb", required=True)
    for verb, what in (("schedule-report", "what the worker spent its rounds on (tools/sched_report.py)"),
                       ("embedder-profile", "the concurrency an endpoint sustains (tools/profile_embed.py)"),
                       ("refs-sync", "reference tables from their origins; writes (tools/sync_refs.py)"),
                       ("wikidata-classes", "why the family map gives a class its family, and what candidate "
                                            "roots would move (tools/wikidata_classes.py)")):
        p = dverbs.add_parser(verb, help=what, add_help=False)
        p.add_argument("rest", nargs=argparse.REMAINDER, help="the instrument's own flags")
        p.set_defaults(fn=cmd_dev_tool)
    p = dverbs.add_parser("adopt-bundles", help="an existing collection's state/bundles moved under BUNDLES_ROOT "
                                                "and linked, as a new collection's is; writes (07 §7.8)")
    root_arg(p); p.add_argument("collection")
    p.set_defaults(fn=cmd_dev_adopt_bundles)
    p = dverbs.add_parser("embed-select", help="what the collection's embed selection chooses (wikipedia: "
                                                "smart); read-only unless --apply")
    root_arg(p); p.add_argument("collection")
    p.add_argument("--apply", action="store_true", help="write the marks now, under the collection's lock")
    p.add_argument("--redo", action="store_true",
                   help="with --apply: decide again from the first document although nothing the pass is keyed "
                        "on moved (the worker redoes it itself once the text index has measured what waits)")
    p.set_defaults(fn=cmd_dev_embed_select)
    p = dverbs.add_parser("embed-first", help="these documents embedded before the rest: queued in the worker's "
                                              "embed queue, held and not embedded only (writes the queue)")
    root_arg(p); p.add_argument("collection")
    p.add_argument("--native-range", metavar="LO:HI", help="native ids from LO to HI, both included, as numbers; "
                                                           "give it tight (wikidata's properties: "
                                                           "1000000000:1000099999)")
    p.add_argument("--ids", metavar="FILE", help="a file of uids or native ids, one a line")
    p.set_defaults(fn=cmd_dev_embed_first)
    p = dverbs.add_parser("fetch-first", help="these Met objects fetched before the rest by the next "
                                              "acquisition pass, through its own unit fetch (writes the list)")
    root_arg(p); p.add_argument("collection")
    p.add_argument("--ids", metavar="FILE", help="a file of objectIDs, one a line")
    p.add_argument("--clear", action="store_true", help="remove the list")
    p.set_defaults(fn=cmd_dev_fetch_first)
    p = dverbs.add_parser("wikipedia-coverage", help="the pages of a wikipedia collection's run that no row of its "
                                                     "manifest holds, per wiki, with a sample; read-only")
    p.add_argument("collection", nargs="?", help="the wikipedia collection (default: the node's one)")
    p.add_argument("--lang", help="one wiki only: en, de, …")
    p.add_argument("--samples", type=int, default=20, help="missing pages listed per wiki (default 20)")
    p.set_defaults(fn=cmd_dev_wikipedia_coverage)
    p = dverbs.add_parser("mark-embedded", help="documents whose every chunk has a vector here and whose "
                                                 "manifest row says embed_done = 0, marked (writes)")
    root_arg(p); p.add_argument("collection")
    p.add_argument("--dry-run", action="store_true", help="count them and mark nothing")
    p.set_defaults(fn=cmd_dev_mark_embedded)
    p = dverbs.add_parser("cache-evict", help="the packs built from the source downloads that have been idle "
                                               "--idle-hours (default 24), removed; built again upon need "
                                               "(operator 2026-11-14); writes")
    root_arg(p)
    p.add_argument("--idle-hours", type=float, default=None, dest="idle_hours")
    p.add_argument("--dry-run", action="store_true", help="list them and remove nothing")
    p.set_defaults(fn=cmd_dev_cache_evict)
    p = dverbs.add_parser("deprecate-duplicates", help="this peer's bundles that duplicate another of its own for a "
                                                       "part, deprecated (03 §3.6; 09 §9.8): served one more day, "
                                                       "never offered for a new fetch; writes, asks first")
    root_arg(p); p.add_argument("collection")
    p.add_argument("--yes", action="store_true", help="no question (07 §7.7: required without a terminal)")
    p.add_argument("--dry-run", action="store_true", help="list the pairs and deprecate nothing")
    p.set_defaults(fn=cmd_dev_deprecate_duplicates)
    p = dverbs.add_parser("withdraw-covered", help="this peer's bundles whose every record another bundle held "
                                                   "here covers (a predecessor's, another producer's), withdrawn "
                                                   "(03 §3.6; 09 §9.8); writes, asks first")
    root_arg(p); p.add_argument("collection")
    p.add_argument("--yes", action="store_true", help="no question (07 §7.7: required without a terminal)")
    p.add_argument("--dry-run", action="store_true", help="count them and withdraw nothing")
    p.set_defaults(fn=cmd_dev_withdraw_covered)
    p = dverbs.add_parser("migrate", help="schema changes to a state database; writes; never runs on its own")
    mverbs = p.add_subparsers(dest="what", required=True)
    p = mverbs.add_parser("schema", help="apply pending schema changes to a collection's state database")
    p.add_argument("collection", nargs="?", default=None)
    p.add_argument("--dry-run", action="store_true", dest="dry_run", help="report the changes, write nothing")
    p.add_argument("--no-backup", action="store_true", dest="no_backup", help="no .bak copy of the file first")
    p.set_defaults(fn=cmd_dev_migrate_schema)
    p = dverbs.add_parser("drop-rows", help="the rows a file lists dropped and their documents "
                                            "embedded again (02 §2.4's remedy); writes only with "
                                            "--yes (the collection's lock)")
    root_arg(p)
    p.add_argument("collection")
    p.add_argument("--ids", required=True, metavar="FILE", help="one chunk id a line")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(fn=cmd_dev_drop_rows)
    p = dverbs.add_parser("superseded-repair", help="the documents counted as an earlier version "
                                                    "still held that hold no vector, and with --apply "
                                                    "their embed_version set to 0; resumable, beside "
                                                    "a running worker; read-only without --apply")
    root_arg(p)
    p.add_argument("collection")
    p.add_argument("--done-without-vectors", action="store_true", dest="done_without_vectors",
                   help="instead: the documents marked embedded that hold no vector, marked not "
                        "embedded (embed_done 0, embed_version 0)")
    p.add_argument("--apply", action="store_true", help="write the resets (short windows, a cursor)")
    p.set_defaults(fn=cmd_dev_superseded_repair)
    p = dverbs.add_parser("wikidata-regroup", help="a wikidata collection's pack rewritten with small row "
                                                   "groups, file by file, lines unchanged (resumable)")
    root_arg(p)
    p.add_argument("collection")
    p.add_argument("--row-group", type=int, default=64)
    p.add_argument("--workers", type=int, default=0, help="processes; default the whole quota")
    p.set_defaults(fn=cmd_dev_wikidata_regroup)
    p = dverbs.add_parser("reindex", help="the documents a file lists queued for the text-index stage "
                                          "again (fts_done = 0), embedding untouched; writes only with "
                                          "--yes (the collection's lock)")
    root_arg(p)
    p.add_argument("collection")
    p.add_argument("--ids", required=True, metavar="FILE", help="one uid a line")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(fn=cmd_dev_reindex)
    p = dverbs.add_parser("index-drift", help="the documents whose manifest counts, hashes or text index "
                                              "disagree with the latest held snapshot's records; read-only, "
                                              "exit 1 when any is named")
    root_arg(p)
    p.add_argument("collection")
    p.add_argument("--shards", metavar="SLICE/NNNNN,…", help="these parts alone (default: every part)")
    p.add_argument("--cut-all", action="store_true",
                   help="cut every record, not only the parts whose manifest total is not the snapshot's")
    p.add_argument("--sample", default="0.05", metavar="F",
                   help="the fraction of parts whose text index is compared chunk by chunk with the "
                        "records (03 §3.2's seeded sample); 0 for none")
    p.add_argument("--seed", help="32 bytes as hex; the default is fresh OS entropy, printed in the report")
    p.add_argument("--snapshot", help="which snapshot (default: the latest held)")
    p.add_argument("--ids-out", metavar="FILE",
                   help="the uids `dev reindex --ids` repairs, one a line")
    p.set_defaults(fn=cmd_dev_index_drift)
    p = dverbs.add_parser("unindexable", help="a document the plugin now refuses: out of every index "
                                              "and its error written at once; writes only with --yes")
    root_arg(p); p.add_argument("collection"); p.add_argument("uid")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(fn=cmd_dev_unindexable)
    p = dverbs.add_parser("rewrite-vectors", help="the vector table copied into one with Lance's stable "
                                                  "row ids, indexed, verified and swapped in; the plan "
                                                  "without --yes (a paused collection)")
    p.add_argument("collection")
    p.add_argument("--yes", action="store_true", help="do it")
    p.add_argument("--restart", action="store_true", help="drop a copy in progress and start again")
    p.add_argument("--drop-old", action="store_true", dest="drop_old",
                   help="remove the table the swap set aside, once every process reads the new one")
    p.add_argument("--group", type=int, default=8, help="source fragments per append (default 8)")
    p.set_defaults(fn=cmd_dev_rewrite_vectors)
    p = dverbs.add_parser("eurlex-dump", help="every EUR-Lex unit the Data Dump gives, built from it "
                                              "alone into the collection's corpus (no Cellar request)")
    p.add_argument("collection")
    p.add_argument("--dump", default=None, help="the dump's folder (default EURLEX_DATADUMP_DIR)")
    p.add_argument("--languages", default=None,
                   help="comma-separated codes (default: the collection's held languages)")
    p.add_argument("--carry-from", dest="carry_from", default=None,
                   help="an earlier eurlex corpus: its units the dump did not give, linked in")
    p.set_defaults(fn=cmd_dev_eurlex_dump)
    p = dverbs.add_parser("retire-superseded", help="a unit held under two ids keeps the one it has now; "
                                                    "the others leave every index, kept and DEGRADED (one "
                                                    "unit, one document; never an error), and the rows an "
                                                    "earlier platform tombstoned as errors made degraded; "
                                                    "writes only with --yes")
    root_arg(p)
    p.add_argument("collection")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(fn=cmd_dev_retire_superseded)
    p = dverbs.add_parser("cpu-reference-legacy", help="the CPU references collections kept before the "
                                                      "node's store, held to it (read-only): exit 1 when "
                                                      "one is not in the store")
    root_arg(p)
    p.set_defaults(fn=cmd_dev_cpu_reference_legacy)
    p = dverbs.add_parser("rederive", help="every document derived again at the collection's parser "
                                           "(validity, catalogue, text index; its vectors kept): the "
                                           "A1c repair where no source snapshot is left; writes only with --yes")
    root_arg(p)
    p.add_argument("collection")
    p.add_argument("--yes", action="store_true")
    p.add_argument("--again", action="store_true", help="start over when an earlier rederive finished")
    p.add_argument("--verify", action="store_true",
                   help="only the documents whose chunks, fields or validity row differ from what the "
                        "worker would derive now (app/hold/derived_check.py; on the parse pool, resumable)")
    p.add_argument("--every", type=int, default=1, metavar="N", help="with --verify: one document in N (a sample)")
    p.add_argument("--limit", type=int, default=None, metavar="N", help="with --verify: at most N documents")
    p.add_argument("--ids", default=None, metavar="FILE",
                   help="only the documents FILE lists, a uid or a document's path a line (the EUR-Lex "
                        "units check's --list-included); their embedding too where the collection holds no "
                        "records")
    p.add_argument("--retry-errors", action="store_true",
                   help="with --ids: a listed document's error cleared too, so its unit is read again "
                        "(never a superseded row's); the restart's problem slice")
    p.add_argument("--first", action="store_true",
                   help="with --ids: every OTHER row held out of every stage until --release, so the "
                        "listed are derived first (EUR-Lex's restart: the problem slice first)")
    p.add_argument("--release", action="store_true",
                   help="the rows --first held back in every stage's selection, the scope applied again; "
                        "with --ids FILE the rows FILE lists stay held (EUR-Lex's units to re-form)")
    p.set_defaults(fn=cmd_dev_rederive)
    p = dverbs.add_parser("carry", help="a collection's manifest, text index and vector table into a new "
                                        "collection with the same records (amendment A1); writes "
                                        "only with --yes (both collections' locks)")
    root_arg(p)
    p.add_argument("source", metavar="from"); p.add_argument("target", metavar="to")
    p.add_argument("--copy", action="store_true",
                   help="copy (a reflink where the filesystem has one) instead of moving")
    p.add_argument("--keep", default=None, metavar="producer:ARCHIVE",
                   help="then keep only the vectors that archive produced; the rest are "
                        "dropped and their documents embedded again")
    p.add_argument("--rebuilt", action="store_true",
                   help="the target's records are built, not seeded: only its parser and image "
                        "differ (A1c); then `--reconcile` after its build and snapshot")
    p.add_argument("--recut", action="store_true",
                   help="into a space that differs only by cutting by tokens (A1e): then drop "
                        "the rows the character cut shortened, not an archive's, and embed "
                        "their documents again")
    p.add_argument("--resliced", action="store_true",
                   help="into a collection that differs only by its slicing, its parts cut by "
                        "content (A1g: a family map added): every vector carried; then "
                        "`hold records build <to> --records-from <from>`")
    p.add_argument("--unembedded", action="store_true",
                   help="from a collection that holds NO vector into one with the same records, "
                        "layers and cleaning, the encoder side of its space alone differing (A1h): the manifest and text index move, no vector table; "
                        "then `hold records build <to> --records-from <from>`")
    p.add_argument("--predecessor-rows", action="store_true", dest="predecessor_rows",
                   help="after a same-space carry made before provenance was kept: the "
                        "source's coverage rows copied unkeyed and its bundle tree linked "
                        "(contribute.claimed_uids reads them; never this collection's coverage)")
    p.add_argument("--share-origin", action="store_true", dest="share_origin",
                   help="the repair alone, for a carry finished before 2026-11-15: link the "
                        "target's empty origin to the source's corpus and re-root its paths")
    p.add_argument("--reconcile", action="store_true",
                   help="after `--rebuilt`, the build and the snapshot: keep the vectors of "
                        "every document whose content_hash did not move, embed the rest again; "
                        "without --yes, its counts (kept, reset, of them embedded now, ...) and "
                        "nothing moved but the side table it reads, kept for the run")
    p.add_argument("--resign", action="store_true",
                   help="after `--rebuilt`, where the source holds no records: re-sign every "
                        "document by the target's discovery and prove a sample's chunks "
                        "unchanged (A1d)")
    p.add_argument("--scan", action="store_true",
                   help="with --keep: one pass over the vector table instead of a walk by "
                        "document — for a table too large to visit document by document")
    p.add_argument("--rechunked", action="store_true",
                   help="into a successor whose space differs ONLY by its layers' chunker version (A1k, "
                        "proposed): the manifest copied with every embed and index mark emptied, then every "
                        "vector whose chunk text the new version cuts again written under its new id; the "
                        "rest is the embed stage's. Always copies")
    p.add_argument("--dry-run", action="store_true", dest="dry_run",
                   help="with --rechunked: the whole pass, per language — chunks carried, to embed, "
                        "dropped — and nothing written")
    p.add_argument("--window", type=int, default=None, metavar="N",
                   help="with --rechunked: documents (rowids) a task of the parse pool (default 500)")
    p.add_argument("--processes", type=int, default=None, metavar="N",
                   help="with --rechunked: fewer processes than the node profile allows, never more")
    p.add_argument("--yes", action="store_true", help="do it; without it, the checks and the plan")
    p.set_defaults(fn=cmd_dev_carry)
    p = dverbs.add_parser("pin-run", help="an unpublished collection whose dated-dump Codex names no run "
                                          "given the Codex naming the run its records were read in, its "
                                          "snapshot frozen again; the plan without --yes")
    root_arg(p); p.add_argument("collection")
    p.add_argument("--run", default=None, metavar="YYYYMMDD",
                   help="the run its records were read in, where nothing held says it (else checked "
                        "against what does)")
    p.add_argument("--dry-run", action="store_true", help="the plan and its refusals; nothing written "
                                                          "(also without --yes)")
    p.add_argument("--yes", action="store_true", help="do it, under the collection's write lock")
    p.set_defaults(fn=cmd_dev_pin_run)
    p = dverbs.add_parser("genesis", help="one-shot repairs of an archive's ledger; writes")
    gverbs = p.add_subparsers(dest="what", required=True)
    p = gverbs.add_parser("recheck", help="reopen final shards that still have documents the archive "
                                          "could serve")
    p.add_argument("collection")
    p.set_defaults(fn=cmd_dev_genesis_recheck)
    p = gverbs.add_parser("recount", help="the ledger's docs and chunks from chunk_verification; a dry "
                                          "run unless --yes (worker stopped)")
    p.add_argument("collection")
    p.add_argument("--yes", action="store_true", help="write the recounted rows")
    p.set_defaults(fn=cmd_dev_genesis_recount)

    share = surfaces.add_parser("share", help="bytes leaving here, and the announcement that they exist (04)")
    shverbs = share.add_subparsers(dest="verb", required=True)
    p = shverbs.add_parser("collection", aliases=["serve"],
                           help="serve what you hold — and announce it; --stop to stop")
    root_arg(p); p.add_argument("collection")
    p.add_argument("--slices", default=None)
    p.add_argument("--kinds", default=None)
    p.add_argument("--stop", action="store_true")
    p.set_defaults(fn=cmd_share)
    p = shverbs.add_parser("fetch", help="take a part: find who holds it, pull and verify, hold it (04 §4.3)")
    root_arg(p); p.add_argument("collection", help="a collection id or a lineage id")
    p.add_argument("--slice", nargs="*", default=None,
                   help="the slices to hold, as the snapshot names them (lang=la); absent: every slice")
    p.add_argument("--kinds", default=None,
                   help="comma-separated member kinds to hold; default records")
    p.add_argument("--here", action="store_true",
                   help="fetch the members in this process, for a node whose worker is not running")
    p.add_argument("--snapshot", default=None, metavar="ID",
                   help="this snapshot and its chain; default: the latest the peer holds")
    p.add_argument("--from", dest="from_", default=None, metavar="ADDRESS",
                   help="a peer given by hand, http(s)://host[:port]; asked first")
    p.add_argument("--dht", action="store_true",
                   help="probe the DHT under the collection and lineage keys when no peer is known")
    p.add_argument("--encoder", default=None, metavar="URL",
                   help="where this node reaches the Codex's encoder, into the collection's file")
    p.add_argument("--embed", default=None, choices=("off", "on-demand", "all", "p2p"),
                   help="what this node's encoder spends on it (07 §7.8), into the file: off (default; "
                        "take peers' vectors only), on-demand, all, p2p (its share of the parts, "
                        "published; needs sharing, which a public collection has)")
    _encoder_key_args(p)
    p.add_argument("--name", default=None, help="the local name; default: the plugin's")
    p.set_defaults(fn=cmd_share_fetch)
    p = shverbs.add_parser("contribute", help="the shards this peer leads: vectors build under rendezvous, "
                                              "bundled, announced (04 §4.5)")
    root_arg(p); p.add_argument("collection", nargs="?", default=None,
                                help="one collection; default: every public collection held")
    p.add_argument("--once", action="store_true", help="one pass, then exit")
    p.add_argument("--interval", default=str(int(900)), metavar="S",
                   help="seconds between passes when looping (default 900)")
    p.set_defaults(fn=cmd_share_contribute)
    p = shverbs.add_parser("attest", help="hold check, then the attestations as events — once each (04 §4.2)")
    root_arg(p); p.add_argument("collection")
    p.add_argument("--checks", help="comma-separated; default: the collection's plan")
    p.add_argument("--seed", help="32 bytes as hex; default: fresh")
    p.add_argument("--sample", help="raise the plan's shard fraction for this run")
    p.add_argument("--snapshot", help="which snapshot (default: the latest)")
    p.add_argument("--origin", dest="origin_dir", metavar="DIR",
                   help="an origin base to re-fetch and re-parse from (records-vs-origin)")
    p.add_argument("--origin-mib", type=int, metavar="N")
    p.add_argument("--republish", action="store_true",
                   help="no check: publish this key's held attestations that were never published (04 §4.2)")
    p.set_defaults(fn=cmd_share_attest)
    p = shverbs.add_parser("offer", help="the collections neighbours announce that this node does not hold, "
                                         "and who serves each (04 §4.2); `fetch` takes one")
    p.set_defaults(fn=cmd_share_offer)
    p = shverbs.add_parser("peers", help="who this peer knows; a peer given by hand")
    pverbs = p.add_subparsers(dest="peers_verb", required=True)
    q = pverbs.add_parser("add", help="a peer given by hand: into platform.toml [peers] (07 §7.8)")
    q.add_argument("address", help="http(s)://host[:port]; a bare host:port is http")
    q.add_argument("--key", default=None,
                   help="pin the address to this key: a digest from it under another key is discarded")
    q.set_defaults(fn=cmd_share_peers)
    q = pverbs.add_parser("show", help="the peer list, every peer heard from, what each holds")
    q.set_defaults(fn=cmd_share_peers)

    ask = surfaces.add_parser("ask", help="search, facets, a fact by key, a traversal; the three tools over MCP (05)")
    akverbs = ask.add_subparsers(dest="verb", required=True)
    p = akverbs.add_parser("search", help="the fused list of 05 §5.1 per space, each result as §5.3 says")
    root_arg(p); p.add_argument("query", nargs="+")
    p.add_argument("--collections", nargs="*", help="ids, prefixes or local names; default: every usable one")
    p.add_argument("--space", help="a space_id: only the collections in it")
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--rerank-depth", type=int, default=50)
    p.add_argument("--as-of", help="YYYY-MM-DD: answer from the held snapshot current at that date (05 §5.1)")
    p.add_argument("--freshness", action="store_true", help="ask the origin for the current version of the top five of each list (05 §5.3)")
    p.add_argument("--history", action="store_true", help="fetch the past versions of a cited EU act's article not held, bounded (05 §5.3 `history`)")
    p.add_argument("--translate", action="store_true")
    p.add_argument("--all-languages", action="store_true")
    p.add_argument("--kind", choices=("auto", "facts", "literature", "all"), default="auto",
                   help="facts: no literary work; literature: literary works only; all: every result; "
                        "auto: decided from the query (docs/05 §5.4, amended 2026-11-27)")
    p.add_argument("--filter", action="append", metavar="FACET=VALUE",
                   help="restrict the legs to a facet value (05 §5.2); a range facet takes FROM..TO, "
                        "either end omitted for open; FACET=!VALUE excludes")
    p.set_defaults(fn=cmd_ask_search)
    p = akverbs.add_parser("pdf", help="the chat model's answer, with every reference and its original "
                                       "source's link, as a PDF (A4 or Letter); needs CHAT_URL")
    p.add_argument("question", nargs="+")
    p.add_argument("--collections", nargs="*", default=None)
    p.add_argument("--answer-lang", dest="answer_lang", default=None, metavar="ISO",
                   help="the answer's language; default: the question's")
    p.add_argument("--paper", choices=("a4", "letter"), default="a4")
    p.add_argument("--out", default=None, metavar="FILE", help="default: the name the Ask page gives it, here")
    p.set_defaults(fn=cmd_ask_pdf)
    p = akverbs.add_parser("chat", help="the chat model with the three tools of 05 §5.4; needs CHAT_URL")
    p.add_argument("question", nargs="+")
    p.add_argument("--collections", nargs="*", help="search only these unless the question says otherwise")
    p.add_argument("--json", action="store_true", help="the answer with every tool call and its result")
    p.set_defaults(fn=cmd_ask_chat)
    p = akverbs.add_parser("facets", help="the fields a collection can be filtered on, or one field's values (05 §5.7)")
    root_arg(p); p.add_argument("collection"); p.add_argument("field", nargs="?", default=None)
    p.add_argument("--under", default=None, help="one subtree of a tree facet")
    p.set_defaults(fn=cmd_ask_facets)
    p = akverbs.add_parser("lookup", help="a fact by key, from the reference source that owns the namespace")
    p.add_argument("id", help="<namespace>:<id>")
    p.set_defaults(fn=cmd_ask_lookup)
    p = akverbs.add_parser("traverse", help="the records reached along declared relations (05 §5.5)")
    root_arg(p); p.add_argument("id", help="a record's uid or a canonical id")
    p.add_argument("--relation", default=None); p.add_argument("--depth", type=int, default=1)
    p.add_argument("--collection", default=None, help="the collection whose edges to follow")
    p.add_argument("--resolve-in", dest="resolve_in", action="append", metavar="COLLECTION",
                   help="resolve edges into another collection against this one (05 §5.5); repeatable")
    p.set_defaults(fn=cmd_ask_traverse)
    p = akverbs.add_parser("serve", help="the three tools of 05 §5.4 over MCP, on stdio")
    p.set_defaults(fn=cmd_ask_serve)
    return top


def _memory_kill_of(e: BaseException) -> tuple[int, int] | None:
    """(before, after) of the cgroup's `oom_kill` where `e`, or what it was
    raised from, is a broken process pool and the counter rose past this
    process's baseline (read at `main`'s start); None otherwise."""
    from concurrent.futures.process import BrokenProcessPool

    from app import oom_hold
    seen: set[int] = set()
    x: BaseException | None = e
    while x is not None and id(x) not in seen:
        if isinstance(x, BrokenProcessPool):
            return oom_hold.killed()
        seen.add(id(x))
        x = x.__cause__ or x.__context__
    return None


def main(argv=None) -> int:

    if hasattr(signal, "SIGUSR1"):
        # a command that cannot say where it is: SIGUSR1 prints every
        # thread's stack to stderr and goes on (a SIGTERM'd contribute spent
        # 15 minutes somewhere nobody could name, no py-spy in the image —
        # Perugia, 2026-10-19)
        try:
            import faulthandler
            # chain=False: chained, the default action for SIGUSR1 ran after
            # the dump and TERMINATED the pass (exit 138; Perugia, 2026-10-19)
            faulthandler.register(signal.SIGUSR1, all_threads=True, chain=False)
        except (ValueError, OSError, AttributeError, RuntimeError):
            pass
    # ...and SIGUSR2 every thread by name, no cap (app/stack_dump.py)
    from app import stack_dump
    stack_dump.register()
    from app import fdlimit
    fdlimit.raise_soft()                 # every command: the soft open-files limit to the hard one
    from app import oom_hold
    oom_hold.baseline()                  # the cgroup's oom_kill BEFORE any pool of the command starts
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) >= 2 and argv[0] == "share" and argv[1] not in _SHARE_VERBS:
        argv.insert(1, "collection")              # `share <collection>` (07 §7.3)
    if len(argv) >= 2 and argv[0] == "dev" and argv[1] in DEV_TOOLS:
        # an instrument's flags are its own: handed over whole, never parsed
        # here (argparse cannot pass `--all` through a positional remainder)
        return cmd_dev_tool(argparse.Namespace(verb=argv[1], rest=argv[2:]))

    a = build_parser().parse_args(argv)
    if getattr(a, "root", None) is None and hasattr(a, "root"):
        a.root = _default_root()
    root = getattr(a, "root", None)
    if root is not None and not Path(root).is_dir():
        # A missing root must not be reported as "no Codex collections
        # held": `_held()` swallows a missing directory, so a mistyped or
        # unset root printed an empty list and exited 0 — the same output
        # as a node that genuinely holds none.
        print(f"louise: {root} is not a directory; --root is "
              f"<LOUISE_ROOT>/collections (07 §7.8)", file=sys.stderr)
        return 2
    why = _locked_refusal(a)
    if why:
        print(f"louise: {why}", file=sys.stderr)
        return 2
    from app import parallel
    try:
        return _run_releasing(a)
    except parallel.MemoryKilled as e:
        # a parse-pool child killed for memory (app/oom_hold.py): the pass is
        # not run again until the cause is known — 137, which
        # deploy/supervise-pass.sh holds (operator, 2026-11-19)
        print(f"louise: {e} — exit 137", file=sys.stderr)
        return 137
    except KeyboardInterrupt as e:
        # SIGTERM (`Stopped`) or SIGINT: what was in hand finished or rolled
        # back, nothing half-written; run the same command again (07 §7.7)
        print(f"louise: stopped{': ' + str(e) if str(e) else ''} — exit 130", file=sys.stderr)
        return 130
    except CodexError as e:
        from app.hold.embedder import GateDeferred
        if isinstance(e, GateDeferred):
            # 07 §7.7 keeps 3 for what could not run — neither a pass nor a
            # failure (03 §3.1). Most commands say so themselves; one that
            # let it through must not have it read as a refusal.
            print(f"louise: deferred: {e}", file=sys.stderr)
            return 3
        print(f"louise: {e}", file=sys.stderr)
        return getattr(e, "exit_code", 2)
    except FileNotFoundError as e:
        print(f"louise: {e}", file=sys.stderr)
        return 2
    except ConnectionError as e:
        # An encoder or model ENDPOINT's answer (app/embeddings.py
        # EndpointDeferred is a ConnectionError, as is an unreachable host):
        # never the command's crash. Refused (2) where waiting cannot change
        # it — the platform states no run, or the endpoint is the wrong one —
        # deferred (3) otherwise, so `deploy/supervise-pass.sh` asks again
        # only what may heal (07 §7.7; München, 2026-11-02: a refused load
        # exited 1 and was retried every minute).
        from app.embeddings import EndpointMisconfigured, EndpointRunRefused
        from app.model_load import LoadRefused
        if isinstance(e, (EndpointRunRefused, EndpointMisconfigured, LoadRefused)):
            print(f"louise: refused: {e}", file=sys.stderr)
            return 2
        print(f"louise: deferred: {e}", file=sys.stderr)
        return 3
    except _HTTPException as e:
        # the ask surface (05) is one service under the CLI and the API, and
        # its refusals are HTTP ones — a withheld collection named is 403,
        # an unknown one 400. Found live 2026-10-07: the first certified
        # collection, still in quarantine, answered `ask search` with a
        # traceback. A refusal is exit 2 and says why (07 §7.3).
        print(f"louise: {e.detail}", file=sys.stderr)
        return 2
    except Exception as e:                              # noqa: BLE001
        # Invariant 9's refusal is the one that reaches here today, and it
        # is 07 §7.7's exit 2 — "a rule stood in the way before anything
        # was done" — not a crash. `app/licensing.py` is THE resolution
        # and raises its own error type; re-raising it as a CodexError at
        # every call site would be a second implementation of the check.
        from app.acquire.spec import LicenseAckRequiredError
        # A POOL THE MEMORY KILLER BROKE, wherever it was read: 137, held
        # (München, 2026-12-09, 18:20:32Z: the part writer killed at 2.41 GB,
        # its BrokenProcessPool fell through to exit 1 and the supervisor ran
        # the pass again). The pools that know their kill say MemoryKilled
        # above; this is the net for one that does not.
        kill = _memory_kill_of(e)
        if kill is not None:
            print(f"louise: the kernel killed a process of this command for memory (the cgroup's oom_kill "
                  f"{kill[0]} -> {kill[1]}): {type(e).__name__}: {e} — exit 137", file=sys.stderr)
            return 137
        # AN ORIGIN AWAY is a DEFERRAL (CLAUDE.md: "Deferral is not failure"),
        # exit 3 as an endpoint's is above: a transport error the engine reads
        # as the origin's episode, the backoff's Deferred, httpx's transport
        # faults (`_is_deferral`). Until 2026-11-15 it fell through to a
        # traceback and exit 1, and the supervisor read the second one as "the
        # same error twice: a defect" — Cellar's timeouts stopped the EUR-Lex
        # chain twice in an hour (München).
        if _is_deferral(e):
            print(f"louise: deferred: {e}", file=sys.stderr)
            return 3
        if not isinstance(e, LicenseAckRequiredError):
            raise
        print(f"louise: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    # `| head` is not an error, and `process_exit.run` says so. SIGPIPE is
    # NOT set back to its default for it (Python's own "Note on SIGPIPE"):
    # a pool child the kernel killed widowed the pipe the parent was feeding
    # it, and the records build died of SIGPIPE (exit 141) four seconds
    # later, before the pool could take its parts again (München,
    # 2026-10-30; tests/test_process_exit.py)
    from app import process_exit
    process_exit.run(main)
