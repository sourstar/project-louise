"""THE FILE THAT HOLDS A COLLECTION ON THIS NODE (07 §7.8): `collections/<name>.toml`,
written when a collection is created or taken from a peer — its encoder's
endpoint and model names, what the node spends on it, whether it shares it —
and the checks of the words that file may say. Moved out of the command
module (docs/notes/architecture-layout.md §7, stage 5): a fetch from a peer
and a job of the worker write the same file and imported the command tree
upward to do it."""
from __future__ import annotations

import json
import sys
import tomllib
from pathlib import Path
from app.hold import codex as cx, collection as col
from app.hold.codex import CodexError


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
    from app.engines import collections as collections_mod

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
#: runtime's `lazy`; app/engines/collections.py canonicalises on read)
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
        from app.engines import collections as collections_mod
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
        from app.engines import collections as collections_mod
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
        from app.engines import collection_file, collections as collections_mod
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


def _held_file(root, name: str) -> Path:
    """Where `name`'s collection file is (07 §7.8): `<root>/<name>.toml`, or
    the node's CONFIG_DIR for a collection in the node's own root. ONE rule,
    written once (`deposit.held_file`): this module came down from the
    command tree, where reading the node's root was its business, and below
    the node layer no module starts reading it (architecture-layout.md §5.4,
    tests/test_loader_root.py)."""
    from app.hold import deposit
    return deposit.held_file(Path(root), name)
