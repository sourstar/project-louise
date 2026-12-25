"""Collection = (plugin, corpus snapshot, pipeline versions, embedding space).

Each collection gets its own manifest.db / fts/ / lancedb/ paths. Config lives
in `${CONFIG_DIR:-.}/collections/*.toml` (architecture-v2.md §3, §14 Tier 2).
With no collections/ directory present, a single default Gutenberg collection
is synthesized whose paths equal today's top-level DATA_DIR/CORPUS_DIR layout
exactly — an existing deployment upgrades with zero data movement and no new
required config or volume mount.
"""
import math
import os
import threading
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from ..store import config, vector_place
from ..plugins import (
    deposit, embedded, eurlex, git, gutenberg, legi, louvre, met, neuris, normattiva, pubmed, step, wikidata,
    wikipedia, wikisource)
from ..plugins.base import CorpusSource

# `genome` and `packed` were boxed on 2026-09-14 and removed on 2026-11-01
# (operator: retired code survives only in git; attic/ at c572c3b).
PLUGIN_REGISTRY: dict[str, CorpusSource] = {
    "deposit": deposit.SOURCE,
    "embedded": embedded.SOURCE,
    # the EU's law, every language a slice (app/plugins/eurlex; operator 2026-11-08)
    "eurlex": eurlex.SOURCE,
    # a software project: one repository at a commit (docs/06 §6.8)
    "git": git.SOURCE,
    "gutenberg": gutenberg.SOURCE,
    "legi": legi.SOURCE,
    # the Louvre's notices; its pictures origin-only (docs/notes/louvre.md, 04 §4.4)
    "louvre": louvre.SOURCE,
    # The Met's Open Access: metadata and images (docs/notes/image-collections.md)
    "met": met.SOURCE,
    "neuris": neuris.SOURCE,
    "normattiva": normattiva.SOURCE,
    "pubmed": pubmed.SOURCE,
    # a step-sister: her method's output over another collection's records
    # (02 §2.7 as amended; Codex version 13, app/plugins/step)
    "step": step.SOURCE,
    "wikidata": wikidata.SOURCE,
    "wikipedia": wikipedia.SOURCE,
    # Wikisource's works, every language a slice (docs/notes/wikisource-design.md)
    "wikisource": wikisource.SOURCE,
}


def model_named_by(url: str) -> str | None:
    """The model a URL names, where the URL is the model container's —
    `http://<node>:<port>/upstream/<model>` (07 §7.8: "an `[encoder]` URL
    names a model and never a device"); None for any other URL."""
    _, sep, tail = url.partition("/upstream/")
    model = tail.split("/", 1)[0] if sep else ""
    return model or None


@dataclass(frozen=True)
class EmbedRecipe:
    """A collection's embedding recipe — architecture-v2.md §14 amendment 9.

    Declared per collection in the TOML's [embed] block; a collection
    without one uses the node's Tier-1 env recipe (fallback, not override).
    Immutability is NOT this dataclass's job: the pinned space_id and boot
    validation decide whether the vectors on disk agree with the declared
    recipe (invariant 1)."""
    url: str
    api: str                     # openai | ollama
    model: str                   # the file's `embed_model`: the DOCUMENT side's model
    dtype: str                   # f32 | f16
    ctx: int
    dim: int | None = None       # declared width; checked against the table
    query_url: str | None = None  # bi-encoder pairs (MedCPT); None = symmetric
    # The file's `query_model` (07 §7.8, amended 2026-10-08): the model a
    # QUESTION is embedded with — sent as the body's `model` on the query
    # side (`embeddings._side`), never the document model. None only on a
    # recipe built by hand; one read from a file always names it.
    query_model: str | None = None
    # The file's `figures_model` (07 §7.8, amended 2026-12-13;
    # docs/notes/figure-embeddings.md D8): the model that embeds the
    # collection's FIGURES — the encoder's text file with the space's
    # projector beside it (`space.figures`), on the same `url`. Optional:
    # absent, it is the encoder's name with FIGURES_SUFFIX
    # (`embeddings.figures_side`, RULE 2: determined, as the CPU twin's
    # `-cpu`). Only a space that declares `figures` ever sends it.
    figures_model: str | None = None
    # The file's `figures_concurrency`: figure requests in flight at once on
    # the figure load (operator, 2026-12-17, "A": three, the card busy a third
    # of the time with one). Absent, `embeddings.FIGURES_LANES`. Not part of
    # the space: the gate measures it as it measures `concurrency` (lanes).
    figures_concurrency: int | None = None
    # The Codex's `space.query.instruction` (02 §2.4, 09 §9.3), prepended to
    # QUERIES only, never to documents: one model whose query side expects a
    # lead-in ("query: " for DAR-legal-it, "Instruct: …\nQuery: " for
    # Qwen3-Embedding) — worth +4.2 MRR@100 on unchanged weights
    # (gazzetta-plugin.md §7.1b). It IS part of the space: "the query side is
    # part of the function". So it is never a node's to state — only
    # `_codex_encoder` fills it, from the Codex, and a collection file that
    # names one is refused. A node-local prefix (25b30f3) sat outside
    # `space_id` while calibration and the gate prefixed with the Codex's:
    # the gate would have passed one function and search run another.
    query_instruction: str | None = None
    # The Codex's `space.document.instruction` (09 §9.3, Codex version 11),
    # prepended to every DOCUMENT input by embeddings._sent — the chunks, the
    # calibration set, the gate's texts, a probe — as the query instruction is
    # to a query. From the Codex only, like the query's: a node cannot state it.
    document_instruction: str | None = None
    # HOW AN INPUT LONGER THAN `ctx` IS CUT, which is part of the function a
    # space's vectors are of (docs/notes/char-cut-truncation.md, 2026-10-18).
    # `characters`: the platform cuts to ~ctx x 4 characters, as every live
    # Codex's calibration reference was made; `tokens`: the input goes to a
    # VeGa encoder whole and is cut there to exactly `ctx` tokens, as 09 §9.3
    # says. Only `_codex_encoder` sets it, from the Codex's space, and a space
    # that does not declare one is `characters` — changing the cut under a
    # Codex changes its function, and its references no longer reproduce
    # (rollout of 2026-10-18: gutenberg's re-check failed on the first try).
    cut: str = "characters"
    # A DERIVED SPACE'S CUT (02 §2.7, 09 §9.3 `derivation`, kind "truncate"):
    # every answer of this encoder is cut to its first `keep` dimensions
    # BEFORE it is unit-normalised (`embeddings._embed_batch`) — documents,
    # questions, the gate's and the checks' texts alike, so a 2,048-wide
    # Matryoshka encoder is this 1,024 space's function and nothing else can
    # write or search it at another width. None for every other space. From
    # the Codex only, like the instructions: `_codex_encoder` fills it.
    keep: int | None = None
    # Documents embedded concurrently by the worker (thread pool of whole
    # documents, each a single-text request). NOT part of the space identity
    # — it changes no vector, like EMBED_BATCH. >1 belongs to CPU encoders
    # (TEI/MedCPT); GPU llama-server stays serial — its multi-sequence
    # handling is the defect the batch gate exists for.
    concurrency: int = 1
    # Chunks a request carries (2026-10-31, München's production profile:
    # wikipedia's embedding was bound by one chunk a request, the card ~10 %
    # busy). 0: the node's EMBED_BATCH. Per collection because whether a
    # batch answers as one text at a time does is the ENGINE's property: the
    # gate measures it at this batching before a batched answer is written
    # (`hold.runs`, `run_check.contributing`). Not part of the space, like
    # `concurrency`.
    batch: int = 0
    # Which of `batch` and `concurrency` — RAGE's settings, how the RAG Engine
    # drives this encoder (docs/notes/rage.md) — the collection FILE names.
    # Those are the operator's and stay; a key it leaves unset may take the
    # setting recommended for this node's card type in the collection's SHARD
    # (app/hold/rage_settings.py, 09 §9.19; operator 2026-11-01: "A
    # recommended, non binding, setting shall be part of a collection").
    # Provenance, not a setting: two recipes that send the same are equal.
    stated: frozenset[str] = field(default=frozenset(), compare=False)
    # HOW EXACT A RUN OF THIS ENCODER MUST BE (docs/notes/near-exact-runs.md).
    # "exact", THE DEFAULT again since 2026-11-02 (the operator: "check how
    # much slower is the bit exact mode, if it is below 5%, bit exactness mode
    # is the new default"; measured: every live llama.cpp encoder within
    # +0.5 % of its speed mode at production's shape, and the speed mode not
    # even near-exact for two of them; "bit exactness is at best a 5% to pay,
    # it is worth the price"): bytes or nothing, batches by bytes.
    # "near" is a collection's explicit opt-in (choice B, 2026-11-01): a run
    # is admitted when it reproduces itself within NEAR_VARIATION across fresh
    # loads, orders and batches, and reaches the stored CPU reference at
    # CPU_NEAR_LINE. Never in the space: the vectors are the same function
    # within tolerance.
    exactness: str = "exact"
    # Which processor this endpoint spends: "gpu" | "cpu". DESCRIPTIVE
    # ONLY — it never enters the space id, because the same model on a
    # different device computes the same function (that is precisely what
    # the live cross-backend calibration measured). It exists so the UI can
    # tell an operator whether flipping embed mode spends the scarce GPU or
    # spare CPU. Absent, it is inferred from `concurrency`, which in this
    # codebase IS the split: GPU stays serial, CPU parallelizes.
    device: str | None = None

    @property
    def spends(self) -> str:
        if self.device in ("gpu", "cpu"):
            return self.device
        return "cpu" if self.concurrency > 1 else "gpu"


#: why a collection that names no encoder is not served
NO_ENCODER = (
    "non-compliant: its file names no [encoder]. A collection names its own "
    "embedder and there is no default one — no EMBED_URL, no per-plugin "
    "default (operator, 2026-09-18). Add [encoder] url = \"…\" to the file "
    "(07 §7.8)")


class NoEncoder(ValueError):
    """A collection with no encoder of its own: non-compliant, never served."""


class ModelKeys(ValueError):
    """A collection file whose `[encoder]` or `[reranker]` does not name its
    models as 07 §7.8 (amended 2026-10-08) says — the old `model` key, a
    missing `embed_model`/`query_model`/`rerank_model`, or a key that is
    not the model its model-container URL names. Refused for THAT
    collection (`load_all` lists it in `refusals()`), never fatal."""


#: how to fix a file still in the old shape
MIGRATE_HINT = ("tools/migrate_model_keys.py rewrites a file in place")


def _figures_concurrency(raw: dict, where: str) -> int | None:
    value = raw.get("figures_concurrency")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{where}: `figures_concurrency` is the number of figure requests in "
                         f"flight at once, a whole number from 1, got {value!r}")
    return value


def _named_model(raw: dict, key: str, where: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value:
        raise ModelKeys(f"{where}: `{key}` is required and names a model (07 §7.8, "
                        f"amended 2026-10-08), got {value!r}; {MIGRATE_HINT}")
    return value


def _agrees(url: str, key: str, value: str, url_key: str, where: str) -> None:
    """A model-container URL names its model (`…/upstream/<model>`): the
    file's key must be that model, or the file says two things."""
    named = model_named_by(url)
    if named is not None and named != value:
        raise ModelKeys(f"{where}: `{key}` = {value!r} and {url_key} {url} names "
                        f"{named!r}. On the model container the URL says which model; "
                        f"the key must agree with it (07 §7.8, amended 2026-10-08)")


def _exactness(raw: dict, where: str) -> str:
    value = str(raw.get("exactness", "exact"))
    if value not in ("exact", "near"):
        raise ValueError(f"{where}: `exactness` is \"exact\" or \"near\" "
                         f"(docs/notes/near-exact-runs.md), got {value!r}")
    return value


def _batch(raw: dict, where: str) -> int:
    value = raw.get("batch", 0)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"{where}: `batch` is the chunks a request carries, a whole "
                         f"number (0 or absent: the node's EMBED_BATCH), got {value!r}")
    return value


def parse_recipe(raw: Any, *, where: str) -> EmbedRecipe | None:
    """An [embed]-shaped TOML table -> EmbedRecipe. None for absent/not-a-
    table, so callers can say "declared or not".

    Shared by the per-collection [embed] block and platform.toml's per-plugin
    defaults: one parser means one set of field names, defaults and error
    messages, whichever file the operator is editing."""
    if not isinstance(raw, dict):
        return None
    for key in ("query_prefix", "query_instruction", "instruction",
                "document_prefix", "document_instruction", "passage_prefix"):
        if key in raw:
            # 25b30f3 read `query_prefix` here, and the operator was told to
            # write one into a collection file. Refused rather than ignored:
            # ignored, it would look set while search ran without it.
            raise ValueError(
                f"{where}: `{key}` is not a node's to state. An instruction "
                f"is the space's — `space.query.instruction` or "
                f"`space.document.instruction` in the Codex (02 §2.4, 09 §9.3), "
                f"inside `space_id` — and `hold collection create` is where it "
                f"is set")
    if "model" in raw:
        # No alias (operator, 2026-10-08): one `model` named the document
        # side and the query side guessed — the guess is what sent the
        # article encoder's name to a query endpoint (`embeddings._side`).
        raise ModelKeys(
            f"{where}: `model` is not a key of [encoder] since 2026-10-08 (07 §7.8): "
            f"name `embed_model` (documents) and `query_model` (questions) — both "
            f"the same model when one does both; {MIGRATE_HINT}")
    if not raw.get("url"):
        raise ValueError(f"{where}: the block requires url (missing 'url')")
    url = str(raw["url"]).rstrip("/")
    query_url = str(raw["query_url"]).rstrip("/") if raw.get("query_url") else None
    embed_model = _named_model(raw, "embed_model", where)
    query_model = _named_model(raw, "query_model", where)
    _agrees(url, "embed_model", embed_model, "url", where)
    _agrees(query_url or url, "query_model", query_model,
            "query_url" if query_url else "url", where)
    figures_model = raw.get("figures_model")
    if figures_model is not None:
        if not isinstance(figures_model, str) or not figures_model:
            raise ModelKeys(f"{where}: `figures_model` names the model that embeds the "
                            f"collection's figures (07 §7.8, amended 2026-12-13), got "
                            f"{figures_model!r}")
        if model_named_by(url) is not None:
            raise ModelKeys(f"{where}: `figures_model` = {figures_model!r} and url {url} names "
                            f"one model; the figure model is picked from the request's body, "
                            f"on an endpoint that serves several (VeGa, 07 §7.8)")
    return EmbedRecipe(
        url=url,
        api=str(raw.get("api", "openai")),
        model=embed_model,
        dtype=str(raw.get("dtype", "f16")),
        ctx=int(raw.get("ctx", 512)),
        dim=int(raw["dim"]) if raw.get("dim") is not None else None,
        query_url=query_url,
        query_model=query_model,
        figures_model=figures_model,
        figures_concurrency=_figures_concurrency(raw, where),
        concurrency=max(1, int(raw.get("concurrency", 1))),
        batch=_batch(raw, where),
        stated=frozenset(k for k in ("batch", "concurrency") if k in raw),
        exactness=_exactness(raw, where),
        device=(str(raw["device"]).lower()
                if raw.get("device") in ("gpu", "cpu", "GPU", "CPU")
                else None),
    )


@dataclass(frozen=True)
class RerankRecipe:
    """Where this node reaches a reranker for a collection (05 §5.6): a
    query-time choice of the asking peer, node-local, never named by a
    Codex. `url` is the full endpoint. `api` is its wire format:
    "tei" — {"query", "texts"} -> [{"index", "score"}], RERANK_URL's
    format — or "jina" — {"query", "documents"} -> {"results": [{"index",
    "relevance_score"}]}, what llama.cpp's /v1/rerank serves."""
    url: str
    api: str = "tei"
    # the file's `rerank_model` (07 §7.8, amended 2026-10-08), sent as the
    # body's `model`; None only for RERANK_URL, which names no model
    model: str | None = None
    # the longest candidate it reads, in ITS tokens (05 §5.6, amended
    # 2026-10-21): a longer one is cut before it is sent, so the model's
    # context is the window and not the longest chunk a corpus holds.
    # Measured on live searches: gutenberg p99 1,170 tokens (max 3,335),
    # wikipedia p99 584 — 2,048 reads 99 % of candidates whole. 0: uncut.
    window: int = 2048
    # 05 §5.6 (amended 2026-10-31, operator's B): this reranker's score as
    # a probability of relevance, fitted on judged candidates of THIS
    # collection; what lets its list be merged with other collections' on
    # relevance instead of rank. None: merged by rank.
    calibration: "Calibration | None" = None


@dataclass(frozen=True)
class Calibration:
    """PLATT SCALING (Platt 1999): P(relevant | score) = 1 / (1 + e^-(a·score + b)),
    fitted on a collection's own judged candidates by
    tools/measure/fusion_calibration.py (docs/notes/federated-merge.md).
    It names the reranker it was fitted for: under another model it is
    not used, and the search says so (`merge_withheld`). Isotonic regression
    (Zadrozny & Elkan 2002) is the non-parametric alternative, kept for
    when the judged set is large enough to beat two parameters."""
    a: float
    b: float
    rerank_model: str
    judged: int = 0          # candidates it was fitted on
    set: str = ""            # the judged set's name

    def probability(self, score: float) -> float:
        z = self.a * float(score) + self.b
        # the two branches keep exp() from overflowing at either end
        if z >= 0:
            return 1.0 / (1.0 + math.exp(-z))
        e = math.exp(z)
        return e / (1.0 + e)


def parse_calibration(raw: Any, *, where: str) -> Calibration | None:
    """`[reranker] calibration = {a, b, rerank_model, judged?, set?}` ->
    Calibration; None when the table names none."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError(f"{where}: [reranker] calibration is a table {{a, b, rerank_model}}")
    try:
        a, b = float(raw["a"]), float(raw["b"])
    except (KeyError, TypeError, ValueError):
        raise ValueError(f"{where}: [reranker] calibration needs numbers a and b") from None
    if not (math.isfinite(a) and math.isfinite(b)) or a <= 0:
        # a ≤ 0 would rank a higher score as LESS relevant: not a calibration
        raise ValueError(f"{where}: [reranker] calibration needs a finite a > 0 and a finite b, "
                         f"got a={raw['a']!r}, b={raw['b']!r}")
    model = raw.get("rerank_model")
    if not isinstance(model, str) or not model:
        raise ValueError(f"{where}: [reranker] calibration names the rerank_model it was fitted for")
    judged = raw.get("judged", 0)
    if not isinstance(judged, int) or isinstance(judged, bool) or judged < 0:
        raise ValueError(f"{where}: [reranker] calibration judged is a count, got {judged!r}")
    return Calibration(a=a, b=b, rerank_model=model, judged=judged, set=str(raw.get("set", "")))


RERANK_APIS = ("tei", "jina")


def parse_reranker(raw: Any, *, where: str) -> RerankRecipe | None:
    """A collection file's `[reranker]` table -> RerankRecipe; None when
    the file declares none."""
    if raw is None:
        return None
    if not isinstance(raw, dict) or not raw.get("url"):
        raise ValueError(f"{where}: [reranker] needs a url")
    api = str(raw.get("api", "tei")).lower()
    if api not in RERANK_APIS:
        raise ValueError(f"{where}: [reranker] api must be one of "
                         f"{', '.join(RERANK_APIS)}, got {api!r}")
    if "model" in raw:
        raise ModelKeys(f"{where}: [reranker] `model` is now `rerank_model` (07 §7.8, "
                        f"amended 2026-10-08); {MIGRATE_HINT}")
    model = _named_model(raw, "rerank_model", f"{where} [reranker]")
    _agrees(str(raw["url"]), "rerank_model", model, "url", f"{where} [reranker]")
    window = raw.get("window", RerankRecipe.window)
    if not isinstance(window, int) or isinstance(window, bool) or window < 0:
        raise ValueError(f"{where}: [reranker] window is a number of tokens (0: uncut), got {window!r}")
    return RerankRecipe(url=str(raw["url"]), api=api, model=model, window=window,
                        calibration=parse_calibration(raw.get("calibration"), where=where))


def reranker_for(collection) -> RerankRecipe | None:
    """THE way to resolve a collection's reranker: its own `[reranker]`,
    then the node's RERANK_URL (TEI format), else none — and a list with
    no reranker keeps its fused order (05 §5.6)."""
    own = getattr(collection, "reranker", None) if collection is not None else None
    if own is not None:
        return own
    return RerankRecipe(url=config.RERANK_URL) if config.RERANK_URL else None


def reranker_used(collection, *, speed: bool | None = None) -> RerankRecipe | None:
    """The reranker THIS request ranks `collection` with: its own
    (`reranker_for`), or under the reader's SPEED the stand-in platform.toml
    `[ask] speed_rerank` names for that model (added 2026-12-13; by default
    it names none, operator 2026-12-13, B: Speed reranks as Quality does).
    `speed` None reads the request's Quality/Speed
    choice (`reading.quality_on`, the one flag every Ask path sets).

    The stand-in is asked on the SAME server and API, in its own window (the
    class default, 2,048 of its tokens: bge's context of 2,560 holds it with
    the query; the collection's window is counted in its own model's
    tokens). Its calibration stays and names the model it was fitted for, so
    a list reranked by the stand-in is merged by rank and the search says why
    (`retrieval._relevance_merge_withheld`). Speed never adds a reranker
    where a collection has none, and a model the table does not name keeps
    its own."""
    own = reranker_for(collection)
    if own is None or not own.model:
        return own
    if speed is None:
        from ..ask.reading import quality_on
        speed = not quality_on()
    if not speed:
        return own
    from ..store import platform_config
    stand_in = platform_config.seen().ask.speed_stand_in(own.model)
    if not stand_in or stand_in == own.model:
        return own
    url = own.url
    if model_named_by(url) == own.model:    # a model container's URL names its model
        url = url.replace(f"/upstream/{own.model}", f"/upstream/{stand_in}", 1)
    return RerankRecipe(url=url, api=own.api, model=stand_in, calibration=own.calibration)


def recipe_for(collection) -> EmbedRecipe:
    """THE way to resolve a collection's embedding recipe: its own file's
    `[encoder]` (a Codex file's carries the Codex's space — `dtype`, `ctx`
    and `dim` — already, `_codex_encoder`), and nothing else.

    There used to be two fallbacks behind it: the node's per-plugin
    `[encoder_defaults]`, then EMBED_URL. "A default embedder is wrong …
    A collection that does not specify an embedder is a non compliant
    collection" (operator, 2026-09-18): `load_all` refuses such a file,
    and anything else that reaches here without an encoder is told so."""
    if collection is None:
        # the single-collection call sites that predate federation name no
        # collection and mean the default one — never "no encoder"
        collection = default_collection()
    embed = getattr(collection, "embed", None)
    if embed is None:
        raise NoEncoder(f"{getattr(collection, 'name', 'this collection')}: {NO_ENCODER}")
    # what the file leaves unset of `batch` and `concurrency`, the setting
    # recommended in the collection's SHARD for this node's card type, when
    # one is (09 §9.19). Here, so the worker sends and the gate measures the
    # same (`run_check.contributing`).
    from . import text_load
    # ONE LOAD FOR TEXT AND FIGURES (docs/notes/one-nemotron-load.md): the
    # load that serves this encoder's text now, for every reader
    return text_load.apply(file_recipe_for(collection))


def file_recipe_for(collection) -> EmbedRecipe:
    """The recipe as the collection's FILE states it — `recipe_for` before the
    text load is chosen (app/engines/text_load.py). For what writes or shows
    the file's own models (a step-sister's held file, the effective config's
    FILES tier, a legacy space's components), never for a request: the load a
    request names is `recipe_for`'s."""
    if collection is None:
        collection = default_collection()
    embed = getattr(collection, "embed", None)
    if embed is None:
        raise NoEncoder(f"{getattr(collection, 'name', 'this collection')}: {NO_ENCODER}")
    from ..rage import settings
    return settings.applied(collection, embed)


# What the worker may SPEND on a collection's local encoder (never what
# retrieval uses — amendment 6). `embed_mode` in the collection TOML is the
# Tier-2 desired state; the Library's override is Tier 3 and lasts until the
# worker next applies the TOML (restart, or a TOML edit) — invariant 10.
EMBED_MODES = ("off", "lazy", "all", "p2p")
DEFAULT_EMBED_MODE = "lazy"
#: the modes under which this node's encoder embeds at all, and the two
#: under which it backfills: `all` every part itself ("all local"), `p2p`
#: the parts rendezvous gives it, publishing as it goes ("all p2p"; 04 §4.5,
#: 07 §7.8, operator 2026-10-19). The Library shows the display names; the
#: file and the API carry these tokens, as `lazy` for on-demand.
EMBEDDING_MODES = ("lazy", "all", "p2p")
#: 07 §7.8 `embed_select` (2026-11-02): which documents held the encoder
#: spends on — every one, or the smart choice (app/engines/embed_select.py)
EMBED_SELECT = ("all", "smart")
BACKFILL_MODES = ("all", "p2p")
EMBED_MODE_LABELS = {"off": "off", "lazy": "on-demand", "all": "all local", "p2p": "all p2p"}


@dataclass(frozen=True)
class Collection:
    name: str
    plugin: str
    profile: str | None
    embed_mode_default: str | None      # TOML `embed_mode`; None = DEFAULT_EMBED_MODE
    corpus_dir: Path
    manifest_path: Path
    fts_dir: Path
    lance_dir: Path
    # app/acquire/ — both default off/unset so an existing hand-populated
    # deployment (no collections/*.toml, or a TOML predating P0.4) sees zero
    # behavior change and no surprise outbound network access on restart.
    acquire_enabled: bool = False
    # whether the FILE states acquire_enabled (else the Codex's default, and,
    # for a sister reading her held sister's origin, off: `_one_acquirer`)
    acquire_stated: bool = field(default=False, compare=False)
    # the held collection that acquires the origin folder this one reads,
    # where that is why this one does not (`_one_acquirer`); None otherwise
    acquire_by: str | None = field(default=None, compare=False)
    license_ack: str | None = None   # "<iso8601>/<sha256-of-terms-text>", Tier-2 only (invariant 10)
    # the file's [fetch] table: its connections, retry delay and requests a
    # day (app/acquire/fetch_settings.py; the operator, 2026-11-30); None: the spec's
    fetch: Any = None
    embed: EmbedRecipe | None = None  # [embed] block; None = env fallback
    # [reranker] block (05 §5.6); None = RERANK_URL, else no reranking
    reranker: RerankRecipe | None = None
    # Declarative reuse of published embeddings (§8 genesis): the worker
    # drains this archive automatically before spending GPU on backfill.
    genesis_archive: str | None = None
    # Opted-in EXTRA formats from the acquisition source (spec.extras) —
    # a LOCAL convenience (gutenberg: epubs beside the text), never part
    # of the p2p exchange. TOML: extras = ["epub"].
    extras: tuple[str, ...] = ()
    # PEER PLANE: a magnet URI or .torrent path. Set, acquisition fetches
    # this collection's corpus from a peer's torrent instead of the origin
    # — same plugin, profiles, license gate; the torrent's piece hashes
    # stand in for origin checksums (engine.effective_spec). TOML:
    # peer_source = "magnet:?xt=...&x.pe=host:port".
    peer_source: str | None = None
    # WHERE THE DOCUMENTS ARE READ FROM (07 §7.8 `source`, amended
    # 2026-10-07): "origin" — the plugin's corpus, as always; "shard" — the
    # record shards this peer holds and did not build (`share fetch`), read
    # by app/plugins/shard.py through the same discover/fetch/parse.
    source: str = "origin"
    # WHICH dated snapshot of the origin this collection holds, for sources
    # that publish them (Wikipedia dumps, a PubMed baseline year).
    #
    # None means "whatever the origin calls latest", which is what every
    # collection did before this existed and is deliberately still the
    # default — but it is NOT reproducible: the same URL serves different
    # bytes over time, so a corpus fetched under it cannot be torrented,
    # cached, adopted, or compared with a peer's, and the collection cannot
    # answer the one question a freshness feature has to ask, which is "how
    # old am I?". Pinning a date fixes all of that at the cost of an
    # explicit decision to move.
    snapshot: str | None = None
    # Chunker LAYERS (amendment 41): None = the one implicit layer, the
    # plugin's chunker — every collection that predates layers. TOML:
    # [[layers]] chunker = "verbatim" rule = "archive:<id>" ... last "default".
    layers: tuple | None = None
    # THE CODEX, when this collection is run from one (07 §7.8's `codex`
    # key). None for every legacy TOML, which is every collection that
    # predates step 8 — so nothing that does not name a Codex changes.
    # Where it is set it is the IDENTITY: `space_id`, layers, plugin and
    # licence all come from it, and `spaces.validate_boot` pins the vector
    # table against `codex.space_id` rather than the legacy preimage.
    codex: Any = None
    # 07 §7.8's collection file. Set from a Codex TOML; a legacy file
    # leaves the defaults, which are what a legacy collection always was.
    title: str | None = None            # this peer's own listing; never published
    slices: Any = None                  # "all" | () | None when the file does not say
    kinds: tuple[str, ...] = ("records", "vectors")   # 07 §7.7's default
    share: bool = False
    # `share <collection> --slices … --kinds …` (07 §7.8 `share_slices`,
    # `share_kinds`; 04 §4.3): what serving is narrowed to; None = all held
    share_slices: tuple[str, ...] | None = None
    share_kinds: tuple[str, ...] | None = None
    # 07 §7.8 `embed_slices` (operator, 2026-10-31: wikidata "hold all 14 and
    # embed 9"): the slices the node's encoder spends on, out of those held;
    # None = every slice held. A document outside them is marked "not
    # embedded here" by app/engines/slice_scope.py and never offered to the encoder
    embed_slices: tuple[str, ...] | None = None
    # 07 §7.8 `embed_select` (operator, 2026-11-02, wikipedia): WHICH of the
    # documents held the encoder spends on — "all", or "smart" (English, plus
    # for each Wikidata item the longest article in another language when
    # the English one is missing or shorter; app/engines/embed_select.py). None = the
    # plugin's default (`embed_select.policy`)
    embed_select: str | None = None
    # 07 §7.8 `embed_text` and `embed_figures`, the grow profile's two boxes
    # (operator, 2026-12-24: "Embedding mode rules any kind of embedding.
    # Embedding of text and images must be different check boxes in the grow
    # profile page"): while the embed mode embeds, whether this node embeds
    # the collection's text, and its figures. None = the file does not say:
    # embedded, as before the keys existed (`text_embed_of`, `figures_embed_of`)
    embed_text: bool | None = None
    embed_figures: bool | None = None
    # 07 §7.8 `method` (2026-11-12): an ANNOTATIONS collection's method, which
    # the worker re-runs when the collection it annotates holds a newer
    # snapshot (app/hold/annotation_methods.py); None = claims given by hand
    method: str | None = None
    # 07 §7.8 `locked` (operator, 2026-11-27): KEPT AS IT IS — not searched,
    # not shared, nothing fetched or processed for it, its models not loaded
    # for it; it can only be renamed, exported or removed. `load_all` and
    # `load_annotations` refuse it (`LOCKED_SAYS`); `load_locked` lists it
    # (docs/notes/collection-lock.md)
    locked: bool = False
    # 07 §7.8 `hidden` (operator, 2026-11-28): SHOWN TO ADMINS ONLY — run as
    # any other (fetched, embedded, shared as its `share` says), and to every
    # viewer who is not an admin as if it did not exist: not listed, searched,
    # read, nor its claims attached (`hidden_from`; docs/notes/collection-hide.md)
    hidden: bool = False
    # 07 §7.8 `state` (operator, 2026-11-29; docs/notes/collection-states.md):
    # ONLINE — `ready` (its vector table on the fastest disk) or `lazy` (on a
    # slower, bigger one, its indexes too) — or OFFLINE — `shelved` (a whole
    # copy on the archive root) or `boxed` (the same, its derived indexes
    # pruned): searched by nobody, nothing fetched or processed for it, its
    # models not loaded, kept as it is — and still SEEDING what it published
    # (operator's Q3). None: the file names no state; online, where it is
    state: str | None = None
    #: why `embed_mode_default` is not what the file says: `embed = "p2p"`
    #: with `share = false` runs as `all` — p2p publishes what it embeds, and
    #: a node that does not share can publish nothing (07 §7.8, 2026-10-19)
    embed_mode_note: str | None = None
    #: set on a PART of a split vector store only (app/store/vector_parts.py
    #: `view`): the value of the table key whose table `lance_dir` holds.
    #: Never read from a file.
    vector_part: str | None = None

    def plugin_instance(self) -> CorpusSource:
        inner = PLUGIN_REGISTRY[self.plugin]
        # AT THE CODEX'S PARSER (2026-11-08, pubmed parser 9): a plugin that
        # still carries the version this collection's Codex names parses at
        # it, so a deploy of a new parser never parses a live collection
        # differently from its own records (invariant 3); it is re-created
        # onto the new one (02 §2.4 A1c). One that carries none: as before.
        pinned = getattr(getattr(self.codex, "parser", None), "version", None)
        if pinned is not None:
            inner = plugin_at(inner, int(pinned)) or inner
        if self.source == "shard":
            from ..plugins.shard import ShardSource
            from ..hold import integrity
            shard_tree = Path(self.corpus_dir)
            skip = integrity.violations(shard_tree.parent.parent, shard_tree.parent.name, self.codex)
            return ShardSource(inner, self.corpus_dir, frozenset(skip))
        return inner


def plugin_at(plugin, version: int):
    """`plugin` parsing at parser `version`: itself at its own
    PARSER_VERSION, the earlier version it still carries
    (`at_parser_version`), or None where it carries none. Whatever answers
    parses AT `version` by its own PARSER_VERSION, or it is None: a plugin's
    map that names its current version by number ("13: self") kept answering
    for 13 after a bump, and the image claimed a parser it no longer carried
    (invariant 3; `equivalence.equivalent_by_versions`, 2026-12-07)."""
    if plugin is None:
        return None
    if int(getattr(plugin, "PARSER_VERSION", -1)) == int(version):
        return plugin
    older = getattr(plugin, "at_parser_version", None)
    found = older(int(version)) if callable(older) else None
    if found is None or int(getattr(found, "PARSER_VERSION", -1)) != int(version):
        return None
    return found


def _control_fallback() -> Collection:
    """Where `db.connect()` writes when the node holds NO collection — never
    listed, never run, never served. Not a collection: the legacy
    single-collection default it was, gutenberg over CORPUS_DIR/DATA_DIR,
    left with the pre-Codex shape on 2026-10-08 (operator)."""
    return Collection(
        name="control",
        plugin="gutenberg",
        profile=None,
        embed_mode_default=None,
        corpus_dir=config.CORPUS_DIR,
        manifest_path=config.DATA_DIR / "manifest.db",
        fts_dir=config.DATA_DIR / "fts",
        lance_dir=config.DATA_DIR / "lancedb",
        acquire_enabled=False,
        license_ack=None,
    )


def _config_dir() -> Path:
    return Path(os.getenv("CONFIG_DIR", "."))


def louise_root() -> Path:
    """`<LOUISE_ROOT>` — the one directory of 07 §7.8, whose
    `collections/<name>/` holds a Codex collection's SHARD, state, index
    and vector table. Defaults to `DATA_DIR` so a node that never sets it
    behaves exactly as before."""
    import os
    value = os.getenv("LOUISE_ROOT")
    return Path(value) if value else config.DATA_DIR


#: THE CODEX READ ONCE PER FILE, NOT ONCE PER LOAD (München, 2026-11-16: after
#: #720, the worker's next GIL holders were the stats publisher, 34 %, and the
#: share fetch, 14 %, both in `_load_one` → `codex.loads`, re-reading and
#: re-serialising every collection's codex.json on every `load_all`). A Codex
#: is immutable (a frozen dataclass of tuples) and `loads` is a pure function
#: of the file's bytes, so its answer is kept per file and given again while
#: the file is the same one: keyed on what its inode says — device, inode,
#: size, mtime and ctime in ns — the file's physical identity whatever path
#: spells it, so a file rewritten or replaced (a new inode, a new mtime) is
#: read again at once (CLAUDE.md: caches key on physical identity, never on a
#: name). A file that does not read raises again on every call: nothing is
#: kept for it. Measured on the test Codex (3.6 KB): `loads` 488 µs, the
#: kept answer 1.8 µs (a stat). THE STANDARD: a build tool's stat-based
#: up-to-date check (make's mtime, git's index stat data); functools.lru_cache
#: is not used because its key would be the path as spelled.
CODEX_CACHE_FILES = 256
_codex_kept: dict[tuple[int, ...], Any] = {}
_codex_lock = threading.Lock()


def _file_ident(p: Path) -> tuple[int, ...]:
    st = p.stat()
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def read_codex(p: Path):
    """`codex.loads(p.read_bytes())`, kept while the file is the same one."""
    from ..hold import codex as cx
    ident = _file_ident(p)
    with _codex_lock:
        kept = _codex_kept.get(ident)
    if kept is not None:
        return kept
    codex = cx.loads(p.read_bytes())
    with _codex_lock:
        if len(_codex_kept) >= CODEX_CACHE_FILES:
            _codex_kept.pop(next(iter(_codex_kept)))      # the oldest kept
        _codex_kept[ident] = codex
    return codex


def _codex_collection(path: Path, raw: dict[str, Any], name: str, *,
                      node_root: Path | None = None) -> Collection:
    """A collection the worker runs FROM ITS CODEX (07 §7.8).

    `node_root` is the `<LOUISE_ROOT>` it is loaded AT: its Codex, its state,
    its index and its vector table are read there. None reads the
    environment's (`louise_root()`), which is the surfaces' and the daemon's
    entry to do and to pass down (docs/notes/architecture-layout.md §5.4):
    a tool pointed at a copy of the node loads the copy's Codex, never the
    node's own under the same name.

    The bridge between the `hold` tree and the running node, and the one
    piece that stood between "migrated" and "in use": step 8 produced
    complete, verified Codex collections under
    `<LOUISE_ROOT>/collections/<name>/` that nothing in the worker could
    see, because `Collection` was built entirely from a legacy TOML's
    `[paths]` block.

    A TOML that names `codex` gets §7.8's tree instead — `state/`,
    `index/`, `lance/` beside the SHARD — and its plugin, layers and
    corpus come from the Codex rather than from the file, because the
    Codex is the identity and a file that could disagree with it would be
    a second answer to the same question.

    THE HASH IS CHECKED, not trusted. §7.8: a collection whose
    `shard/codex.json` has an inner hash other than its file's `codex` "is
    not served, not shared and not searched". That is a per-collection
    refusal, so it is raised here and the caller keeps its other
    collections.
    """
    from ..hold import codex as cx

    want = str(raw["codex"])
    want = want if want.startswith("sha256:") else "sha256:" + want
    d = (louise_root() if node_root is None else Path(node_root)) / "collections" / name
    p = d / "shard" / "codex.json"
    if not p.is_file():
        raise ValueError(
            f"{path}: names codex {want[:23]}… and there is no {p}. A "
            f"collection's Codex is the first line of its SHARD (07 §7.8); "
            f"without it there is nothing to run")
    codex = read_codex(p)
    if codex.collection_id != want:
        raise ValueError(
            f"{path}: names codex {want[:23]}… and {p} is "
            f"{codex.collection_id[:23]}…. A name holds one collection for "
            f"its life (07 §7.8); this one is not served, shared or searched "
            f"until they agree")

    if cx.is_annotations(codex):
        return _annotations_collection(path, raw, name, codex, d)

    # 07 §7.8's file is `codex`, `title`, `slices`, `kinds`, `embed`,
    # `share` and `[encoder]`. Everything else a Codex file used to say is
    # an answer the Codex or the tree already gives — the archive is in
    # `credits`, the dump in `origin.spec`, the space in `space`, the origin
    # beside the SHARD — so those keys are still READ (the files on disk
    # predate the shape) but derived when absent (`codex_defaults`).
    #
    # A file in the OLD shape keeps the old defaults for what it leaves
    # out: a file that never said `slices`, `kinds`, `share` or `title` is
    # read exactly as it was before this existed, so no deployed collection
    # starts fetching, importing or moving on upgrade.
    where = str(path)
    _warn_deprecated(path, raw)
    if raw.get("method") is not None:
        raise ValueError(f"{where}: method is an annotations collection's key (07 §7.8): this "
                         f"collection's records come from its origin, not from a method")
    new_shape = any(k in raw for k in _SPEC_FILE_ONLY_KEYS)
    kinds = _parse_kinds(raw.get("kinds"), where)
    title = raw.get("title")
    if title is not None and not isinstance(title, str):
        raise ValueError(f"{where}: title is a string (07 §7.8), got {title!r}")
    share = raw.get("share", False)
    if not isinstance(share, bool):
        raise ValueError(f"{where}: share is true or false (07 §7.8), got {share!r}")
    locked = _parse_locked(raw, where)
    hidden = _parse_hidden(raw, where)
    state = _parse_state(raw, where)
    share_slices = _parse_share_list(raw.get("share_slices"), "share_slices", where)
    share_kinds = _parse_share_list(raw.get("share_kinds"), "share_kinds", where)
    embed_slices = _parse_share_list(raw.get("embed_slices"), "embed_slices", where)
    embed_select = raw.get("embed_select")
    embed_text = raw.get("embed_text")
    if embed_text is not None and not isinstance(embed_text, bool):
        raise ValueError(f"{where}: embed_text is true or false (07 §7.8), got {embed_text!r}")
    embed_figures = raw.get("embed_figures")
    if embed_figures is not None and not isinstance(embed_figures, bool):
        raise ValueError(f"{where}: embed_figures is true or false (07 §7.8), got {embed_figures!r}")
    if embed_figures is not None and getattr(getattr(codex, "space", None), "figures", None) is None:
        raise ValueError(f"{where}: embed_figures is set, and its space has no figures side "
                         f"(09 §9.3 `space.figures`): it has no images to embed")
    if embed_select is not None and embed_select not in EMBED_SELECT:
        raise ValueError(f"{where}: embed_select is one of {', '.join(EMBED_SELECT)} (07 §7.8), "
                         f"got {embed_select!r}")
    if embed_select == "smart":
        from .embed_select import SMART_PLUGINS
        if codex.plugin not in SMART_PLUGINS:
            raise ValueError(f"{where}: embed_select = \"smart\" groups Wikipedia's articles by "
                             f"their Wikidata item; {codex.plugin} has no such grouping")
    if share_kinds is not None:
        bad = [k for k in share_kinds if k not in SHARE_KINDS]
        if bad:
            raise ValueError(f"{where}: share_kinds names {bad}; the member kinds are "
                             f"{', '.join(SHARE_KINDS)} (02 §2.6)")
    slices = None
    if "slices" in raw:
        if "profile" in raw:
            raise ValueError(
                f"{where}: slices and profile are both given. `slices` is 07 "
                f"§7.8's key and `profile` the older spelling it replaces; "
                f"keep one")
        slices = _parse_slices(raw["slices"], where)
    source = str(raw.get("source") or "origin")
    if source not in ("origin", "shard"):
        raise ValueError(f"{where}: source is \"origin\" or \"shard\" (07 §7.8), got {raw.get('source')!r}")
    defaults = codex_defaults(codex, name, slices, kinds, source)
    if slices is None and raw.get("profile") and raw["profile"] == defaults["everything"]:
        # the profile that selects every slice IS `slices = "all"`
        slices = "all"
        defaults = codex_defaults(codex, name, slices, kinds, source)
    profile = raw["profile"] if raw.get("profile") else defaults["profile"]

    if "acquire_enabled" in raw:
        acquire = bool(raw["acquire_enabled"])
    else:
        acquire = defaults["acquire_enabled"] if new_shape else False
    if acquire and source == "shard":
        raise ValueError(
            f"{where}: acquire_enabled = true with source = \"shard\": the SHARD IS this "
            f"collection's corpus, and acquiring from the origin would write the "
            f"origin's files into it. A fetched collection is held, not acquired "
            f"(07 §7.8)")

    credited = _credited_archives(codex)
    if "genesis_archive" in raw:
        genesis = raw["genesis_archive"] or None
        if genesis and genesis not in credited:
            raise ValueError(
                f"{where}: genesis_archive = {genesis!r} and the Codex credits "
                f"{', '.join(credited) or 'no archive'}. An archive's vectors "
                f"are admitted only when `credits` names it (03 §3.5), so "
                f"this collection would import what it must refuse")
    else:
        genesis = defaults["genesis_archive"] if new_shape else None

    snapshot = defaults["snapshot"]
    if raw.get("snapshot"):
        snapshot = _stated_snapshot(str(raw["snapshot"]), snapshot, codex, where)

    if source == "shard":
        # the documents are the record shards held: the SHARD is the corpus
        # (app/plugins/shard.py), and the scan cursor keys on it
        corpus = d / "shard"
    elif raw.get("corpus_dir"):
        corpus = Path(raw["corpus_dir"])
    else:
        corpus = defaults["corpus_dir"] if new_shape else config.CORPUS_DIR

    embed_mode, embed_note = effective_embed_mode(
        _embed_mode(raw.get("embed", raw.get("embed_mode")), path), share, where)
    if embed_mode == "p2p":
        # BELOW HALF PRECISION IS NOT SHAREABLE (operator, 2026-12-06): p2p
        # publishes what it embeds, so a space that is never shared embeds
        # every part here — never parts left to peers that cannot take them
        from ..share import precision
        refused = precision.refusal(codex)
        if refused is not None:
            embed_mode, embed_note = "all", (f"{where}: embed = \"p2p\" and the collection is {refused} "
                                             f"So the node embeds as all local.")
    # THE VECTOR TABLE'S PATH (app/store/vector_place.py): beside the collection, or
    # a link into the build area — one that does not reach its table (the
    # area not mounted) refuses THIS collection, never a warning: searched,
    # it would answer with no dense leg and say nothing (invariant 1's rule)
    lance = vector_place.table_dir(d.parent, name)
    unreachable = vector_place.unreachable(lance)
    if unreachable:
        raise VectorsUnreachable(f"{where}: {unreachable}; the collection is not served, shared or "
                                 f"searched until it is")
    from ..format import layers as layers_mod
    return Collection(
        name=name,
        # FROM THE CODEX, not the file: plugin and layers are inside
        # `collection_id`, so a TOML that set them could name a collection
        # and then chunk it differently — invariant 1's failure mode, and
        # undetectable, because both peers computed the id honestly.
        plugin=codex.plugin,
        profile=profile,
        embed_mode_default=embed_mode,
        embed_mode_note=embed_note,
        corpus_dir=corpus,
        manifest_path=d / "state" / "manifest.sqlite",
        fts_dir=d / "index",
        lance_dir=lance,
        acquire_enabled=acquire,
        acquire_stated="acquire_enabled" in raw,
        fetch=_fetch_settings(raw.get("fetch"), where),
        license_ack=_codex_ack(codex, d / "state"),
        embed=_codex_encoder(raw.get("embed_recipe") or raw.get("encoder"),
                             codex, where),
        reranker=parse_reranker(raw.get("reranker"), where=where),
        genesis_archive=genesis,
        extras=tuple(raw.get("extras") or ()),
        snapshot=snapshot,
        layers=layers_mod.layers_for(codex),
        codex=codex,
        title=title,
        slices=slices,
        kinds=kinds,
        share=share,
        share_slices=share_slices,
        share_kinds=share_kinds,
        embed_slices=embed_slices,
        embed_select=embed_select,
        embed_text=embed_text,
        embed_figures=embed_figures,
        source=source,
        locked=locked,
        hidden=hidden,
        state=state,
    )


def _fetch_settings(raw: Any, where: str):
    from ..acquire import fetch_settings
    return fetch_settings.parse(raw, where)


def _annotations_collection(path: Path, raw: dict[str, Any], name: str, codex,
                            d: Path) -> Collection:
    """An ANNOTATIONS collection (02 §2.10) as the node holds it: a SHARD and
    a collection file like any other, and NOTHING for the worker to run —
    no origin to acquire, no text to index, no space to embed into, so no
    `[encoder]`. `load_all` (what the worker ingests and a search ranks)
    leaves it out; `load_annotations` lists it, and sharing, `hold
    collection show` and the facts a search attaches read it from there."""
    where = str(path)
    for key in ("encoder", "embed_recipe", "reranker"):
        if raw.get(key):
            raise ValueError(f"{where}: [{key}] in an annotations collection's file: it has no "
                             f"space and nothing is embedded or ranked for it (02 §2.10)")
    title = raw.get("title")
    if title is not None and not isinstance(title, str):
        raise ValueError(f"{where}: title is a string (07 §7.8), got {title!r}")
    share = raw.get("share", False)
    if not isinstance(share, bool):
        raise ValueError(f"{where}: share is true or false (07 §7.8), got {share!r}")
    share_slices = _parse_share_list(raw.get("share_slices"), "share_slices", where)
    share_kinds = _parse_share_list(raw.get("share_kinds"), "share_kinds", where)
    kinds = _parse_kinds(raw.get("kinds", ["records", "relations"]), where)
    slices = _parse_slices(raw["slices"], where) if "slices" in raw else "all"
    method = _parse_method(raw.get("method"), where)
    locked = _parse_locked(raw, where)
    hidden = _parse_hidden(raw, where)
    state = _parse_state(raw, where)
    return Collection(
        name=name, plugin=codex.plugin, profile=None, embed_mode_default="off",
        corpus_dir=d / "shard", manifest_path=d / "state" / "manifest.sqlite",
        fts_dir=d / "index", lance_dir=vector_place.table_dir(d.parent, name), acquire_enabled=False,
        license_ack=_codex_ack(codex, d / "state"), embed=None, codex=codex,
        title=title, slices=slices, kinds=kinds, share=share,
        share_slices=share_slices, share_kinds=share_kinds,
        source="shard", method=method, locked=locked, hidden=hidden, state=state)


def _parse_locked(raw: dict[str, Any], where) -> bool:
    """07 §7.8 `locked` (2026-11-27): true or false, absent = false."""
    locked = raw.get("locked", False)
    if not isinstance(locked, bool):
        raise ValueError(f"{where}: locked is true or false (07 §7.8), got {locked!r}")
    return locked


#: 07 §7.8 `state` (operator, 2026-11-29): the two online states, then the two offline
STATES = ("ready", "lazy", "shelved", "boxed")
OFFLINE_STATES = ("shelved", "boxed")


def _parse_state(raw: dict[str, Any], where) -> str | None:
    """07 §7.8 `state` (2026-11-29): one of STATES, or absent."""
    state = raw.get("state")
    if state is not None and state not in STATES:
        raise ValueError(f"{where}: state is one of {', '.join(STATES)} (07 §7.8), got {state!r}")
    return state


def is_offline_collection(collection) -> bool:
    """Is `collection` OFFLINE (07 §7.8 `state` shelved or boxed)?"""
    return getattr(collection, "state", None) in OFFLINE_STATES


def coming_back(name: str) -> bool:
    """COMING BACK ONLINE (operator, 2026-12-07, "C"): its file says an online
    state while its folder is still on the archive root, or a move of it is
    begun, or its vector table is still owed its place — the worker's mover
    brings it back (app/hold/shelf_mover.py). Three stats."""
    from ..hold import shelf_mover
    return shelf_mover.coming_back(louise_root() / "collections", name)


def kept(collection) -> bool:
    """KEPT AS IT IS: locked (07 §7.8 `locked`), offline (`state`), or coming
    back online (`coming_back`). The one policy refusal of `load_all` and
    `load_annotations` — not searched, nothing fetched or processed for it,
    its models not loaded — and an offline collection still seeds
    (`share.seeder.with_annotations`)."""
    name = getattr(collection, "name", None)
    return (bool(getattr(collection, "locked", False)) or is_offline_collection(collection)
            or (name is not None and coming_back(name)))


def _parse_hidden(raw: dict[str, Any], where) -> bool:
    """07 §7.8 `hidden` (2026-11-28): true or false, absent = false."""
    hidden = raw.get("hidden", False)
    if not isinstance(hidden, bool):
        raise ValueError(f"{where}: hidden is true or false (07 §7.8), got {hidden!r}")
    return hidden


def hidden_from(viewer, collection) -> bool:
    """Is `collection` hidden from `viewer` (07 §7.8 `hidden`, operator
    2026-11-28: "hides the collection to the non admin users")? Hidden to
    every viewer who is not an admin (`auth.admin`): a user, the depositor,
    a guest, and NOBODY (None) — a reader route that lost its viewer shows
    less, never more. The node's own processes (`viewing.OPERATOR`) see it."""
    from ..ask import viewing
    if viewing.sees_all(viewer):
        return False
    if getattr(collection, "hidden", False):
        return True
    # THE USERS TAB (operator, 2026-11-28): what this reader's own account (or
    # the guests' entry) hides, by collection id — a rename keeps it
    from ..ask import users
    cid = getattr(getattr(collection, "codex", None), "collection_id", None)
    return bool(cid) and cid in users.hidden_ids(viewer)


def hidden_here(collection) -> bool:
    """`hidden_from` the viewer of the request being answered (app/ask/viewing.py)."""
    from ..ask import viewing
    return hidden_from(viewing.current(), collection)


def seen(collections) -> list:
    """`collections` without those hidden from the viewer being answered."""
    return [c for c in collections if not hidden_here(c)]


#: path -> ((mtime_ns, size), name if its file says hidden = true else None, (name, codex id))
_HIDDEN_FILES: dict[Path, tuple] = {}


def _hidden_in_files() -> set[str]:
    """Every collection whose FILE says `hidden = true`, read from the files
    themselves as `load_locked` pre-reads `locked` — so a file the loader
    refuses (no encoder, vectors not reachable, an annotations collection
    mid-refit) is hidden as well; the routes that read the collections on
    disk still find those. A file that does not read is taken as hidden:
    what cannot be judged is shown less, never more. Each file is read again
    only when it changed (its size and mtime)."""
    cfg_dir = collections_dir()
    if not cfg_dir.is_dir():
        return set()
    out: set[str] = set()
    for p in sorted(cfg_dir.glob("*.toml")):
        try:
            st = p.stat()
            key = (st.st_mtime_ns, st.st_size)
            got = _HIDDEN_FILES.get(p)
            if got is None or got[0] != key:
                with open(p, "rb") as f:
                    raw = tomllib.load(f)
                name = raw.get("name") if isinstance(raw.get("name"), str) else p.stem
                codex = raw.get("codex") if isinstance(raw.get("codex"), str) else None
                got = (key, name if raw.get("hidden") is True else None, (name, codex))
                _HIDDEN_FILES[p] = got
        except Exception:   # noqa: BLE001 — unreadable: hidden (fail-closed)
            got = ((0, 0), p.stem, (p.stem, None))
        if got[1]:
            out.add(got[1])
    return out


def _named_ids() -> list[tuple[str, str]]:
    """(local name, collection id) of every collection file that names a Codex
    (`_hidden_in_files` reads them; its cache is shared)."""
    _hidden_in_files()
    return [got[2] for got in _HIDDEN_FILES.values() if len(got) > 2 and got[2][1]]


def _user_hidden_names() -> set[str]:
    """The names the viewer's own account (or the guests' entry) hides."""
    from ..ask import users, viewing
    ids = users.hidden_ids(viewing.current())
    return {n for n, cid in _named_ids() if cid in ids} if ids else set()


def hidden_names_here() -> set[str]:
    """The local names a reader route must not show to the viewer being
    answered: every collection whose file says `hidden` — served,
    annotations, locked or refused by the loader."""
    from ..ask import viewing
    if viewing.sees_all(viewing.current()):
        return set()
    return _hidden_in_files() | _user_hidden_names()


def closed_names_here(held=None) -> set[str]:
    """What an OPEN reader route that reads the collections on disk
    (`hold.collection.resolve`, `list_named`: the graph walk, facets, figures)
    must not show the viewer being answered: to anyone but an admin and the
    operator, the hidden ones (07 §7.8) and a deposit collection (07 §7.4:
    never an open route's; searched with the deposit or the admin token).
    `held`: the `(name, codex)` listing being filtered, where the caller has it."""
    from ..ask import viewing
    if viewing.sees_all(viewing.current()):
        return set()
    if held is None:
        from ..hold import collection as col
        try:
            held = col.list_named(louise_root() / "collections")
        except Exception:   # noqa: BLE001 — no listing: the hidden ones alone
            held = []
    deposit = {n for n, c in held if getattr(c, "plugin", None) == "deposit"}
    # by the users tab too, matched on the ids the listing itself holds
    from ..ask import users
    ids = users.hidden_ids(viewing.current())
    mine = {n for n, c in held if getattr(c, "collection_id", None) in ids} if ids else set()
    return _hidden_in_files() | _user_hidden_names() | deposit | mine


def resolve_seen(root: Path, ref: str):
    """`hold.collection.resolve` (07 §7.7's four forms) for an open reader
    route, over the collections the viewer being answered may see
    (`closed_names_here`) — so one they may not see is never resolved, never
    named in an ambiguity, and refused with the very words a name nothing
    holds is refused with."""
    from ..hold import collection as col
    held = col.list_named(root)
    shut = closed_names_here(held)
    return col.resolve_in(root, [(n, c) for n, c in held if n not in shut], ref)


def listed_seen(root: Path) -> list:
    """`hold.collection.list_named`, without what the viewer being answered
    may not see (`closed_names_here`)."""
    from ..hold import collection as col
    held = col.list_named(root)
    shut = closed_names_here(held)
    return [(n, c) for n, c in held if n not in shut]


def locked_says(name: str) -> str:
    """Why a KEPT collection is not served — locked, or offline — in plain
    words with the way back (RULE 2): what `refusals()`, the Library and
    `hold collection show` say."""
    state = state_in_file(name)
    if state not in OFFLINE_STATES and coming_back(name):
        return (f"{name} is coming back online ({state or 'ready'}): the worker moves its folder back from "
                f"the archive root to the data pool, then serves it; nobody searches it until then. The "
                f"Archive tab shows how far it is")
    if state in OFFLINE_STATES:
        seeds = ("It is locked as well, so it is not shared either." if has_lock(name)
                 else "It still seeds, as its file's share says.")
        return (f"{name} is offline ({state}): nobody searches it, nothing is fetched or processed "
                f"for it, and its models are not loaded for it. {seeds} "
                f"It can be renamed, exported or removed; run `louise hold collection state {name} ready` "
                f"(or lazy) to bring it online")
    return (f"{name} is locked: kept as it is. It is not searched or shared, nothing is fetched "
            f"or processed for it, and its models are not loaded for it. It can be renamed, "
            f"exported or removed; untick its lock box in the Library, or run "
            f"`louise hold collection unlock {name}`, to serve it again")


def _parse_method(value, where: str) -> str | None:
    """07 §7.8 `method` (2026-11-12): one of the methods this node runs
    (app/hold/annotation_methods.py), or absent."""
    if value is None:
        return None
    from ..hold import annotation_methods
    if not isinstance(value, str) or value not in annotation_methods.METHODS:
        raise ValueError(f"{where}: method is one of {', '.join(sorted(annotation_methods.METHODS))} "
                         f"(07 §7.8), got {value!r}")
    return value


def is_annotations(collection) -> bool:
    """An annotations collection (02 §2.10): held, checked and shared like any
    collection, and never ingested, embedded or ranked."""
    from ..hold import codex as cx
    return cx.is_annotations(getattr(collection, "codex", None))


def load_annotations() -> list:
    out: list[Collection] = []
    _list_annotations(out, [], [])
    return out


def annotations_and_refusals() -> tuple[list, list]:
    """(the annotations collections served, those left out with why — a
    `Refusal` each), from the one listing (`load_annotations`, which records
    what it left out): a reader says what it did not serve."""
    served = load_annotations()
    return served, annotation_refusals()


def refused_annotations() -> list:
    """The annotations collections held here and left out mid-refit — held
    all the same (`share.offer.held_ids`)."""
    out: list = []
    left: list = []
    held: list = []
    _list_annotations(out, left, held)
    return held


def _list_annotations(out: list, left: list, held: list) -> None:
    """The annotations collections this node holds: the files in
    `collections/` whose Codex annotates another collection. One that
    cannot load is left out here and named by `load_all`'s caller the way
    any unreadable file is — this listing never raises, because it runs
    beside every search and every seeding beat."""
    cfg_dir = collections_dir()
    if not cfg_dir.is_dir():
        _annotation_refusals[:] = []
        return
    from ..hold import refit
    for p in sorted(cfg_dir.glob("*.toml")):
        try:
            c = _load_one(p)
        except Exception:                               # noqa: BLE001
            continue
        if not is_annotations(c):
            continue
        if kept(c):
            # LOCKED (07 §7.8 `locked`) or OFFLINE (`state`): not read at a
            # question, no method re-run — held all the same
            # (`share.offer.held_ids`); an offline one still seeds
            left.append(Refusal(c.name, p, locked_says(c.name), kept=True))
            held.append(c)
            continue
        # NOT SERVED MID-REFIT (invariant 1; the fourth read of caa9fd8f, 4):
        # its target's identity is being replaced — the seeder, the cascade
        # and a question leave it out, through the one function the boot
        # check reads (app/hold/refit.py `boot_refusal`, app/engines/spaces.py)
        try:
            why = refit.boot_refusal(Path(c.manifest_path).parent)
        except Exception as e:                          # noqa: BLE001 — fail closed
            why = f"whether it is served cannot be judged ({type(e).__name__}: {e})"
        if why:
            left.append(Refusal(c.name, p, why))
            held.append(c)
            continue
        out.append(c)
    _annotation_refusals[:] = left


#: the annotations collections the last `load_annotations` left out, and why
_annotation_refusals: list = []


def annotation_refusals() -> list:
    return list(_annotation_refusals)


#: 07 §7.8 spells the middle mode `on-demand`; the code has always called
#: it `lazy`, and `EMBED_MODES` is stored in the runtime-override table and
#: read by the worker and the UI. The documents fix the vocabulary
#: (CLAUDE.md), so a Codex TOML is written in THEIR word and canonicalised
#: here rather than the rename being done under a running node mid-
#: migration. Retiring `lazy` belongs with the other old names, step 12.
_EMBED_MODE_ALIASES = {"on-demand": "lazy", "all local": "all", "all-local": "all",
                       "all p2p": "p2p", "all-p2p": "p2p"}


def _embed_mode(value, path: Path) -> str | None:
    if value is None:
        return None
    mode = _EMBED_MODE_ALIASES.get(str(value), str(value))
    if mode not in EMBED_MODES:
        raise ValueError(
            f"{path}: embed must be one of off | on-demand | all | p2p "
            f"(07 §7.8), got {value!r}")
    return mode


def effective_embed_mode(mode: str | None, share: bool, where: str) -> tuple[str | None, str | None]:
    """`(the mode the node runs, why it is not the file's)`: `p2p` with
    sharing off runs as `all` — the Library asks before writing either
    pair, so this is for a file edited by hand (07 §7.8, 2026-10-19)."""
    if mode == "p2p" and not share:
        return "all", (f"{where}: embed = \"p2p\" with share = false — p2p embedding publishes what it "
                       f"embeds and sharing is off, so the node embeds as all local until one of the "
                       f"two changes")
    return mode, None


def text_embed_of(collection, *, text_mode: str | None = None) -> tuple[bool, str]:
    """`(whether this node embeds the collection's TEXT now, why, in words)` —
    THE resolution of the grow profile's Text box (07 §7.8 `embed_text`), read
    by the embed stage, the card and the grow profile (invariant 10).

    The operator, 2026-12-24: "Embedding mode rules any kind of embedding.
    Embedding of text and images must be different check boxes in the grow
    profile page." The embed mode first: off embeds nothing (`db.model_work_off`,
    2026-12-18). While it embeds, the box: unchecked (`embed_text = false`),
    no document is offered to the encoder, none marked — checked again, the
    stage goes on where it stood. Not stated: checked. `text_mode` is the mode
    in force where the caller has read it (the manifest's scope); the file's
    word otherwise."""
    mode = text_mode if text_mode is not None else (collection.embed_mode_default or DEFAULT_EMBED_MODE)
    if mode == "off":
        return False, 'its embed mode is off: nothing of it is embedded'
    if getattr(collection, "embed_text", None) is False:
        return False, "its text is not embedded (the grow profile's Text box: embed_text = false)"
    return True, "its text is embedded"


def figures_embed_of(collection, *, text_mode: str | None = None) -> tuple[bool, str]:
    """`(whether this node embeds the collection's FIGURES now, why, in words)`
    — THE resolution of the grow profile's Images box (07 §7.8
    `embed_figures`), read by the worker's figures keeper, `hold figures
    embed`, the card and the grow profile (invariant 10). The embed mode
    rules it as it rules the text (operator, 2026-12-24, `text_embed_of`):
    off embeds no image; while it embeds, the box decides. Not stated:
    checked. A space with no figures side has none to embed."""
    space = getattr(getattr(collection, "codex", None), "space", None)
    if getattr(space, "figures", None) is None:
        return False, "its space has no figures side"
    mode = text_mode if text_mode is not None else (collection.embed_mode_default or DEFAULT_EMBED_MODE)
    if mode == "off":
        return False, 'its embed mode is off: nothing of it is embedded'
    if getattr(collection, "embed_figures", None) is False:
        return False, "its images are not embedded (the grow profile's Images box: embed_figures = false)"
    return True, "its images are embedded"


def desired_embed_mode(collection, *, mode: str | None = None,
                       choice: str | None = None) -> tuple[str, str | None]:
    """`(the embed mode the node runs this collection at, what embed mode's
    choice did to it)` — THE resolution of the desired embed mode, the one the worker
    applies (`db.apply_desired_embed_mode`) and every page and command shows
    (invariant 10).

    The file's word, else the default — but for EMBED MODE'S EMBEDDING CHOICE
    (operator, 2026-11-25: "In embed mode you can also choose local/p2p
    embedding"; `[modes] embed_embedding`, platform_config.EMBEDDINGS): while
    the node is in embed mode and the choice is local or p2p, a collection
    that embeds its backlog (its file says all or p2p) embeds it the node's
    way. A collection whose file says off or on-demand is left its own word —
    the choice says WHO embeds a backlog, never WHETHER one is embedded — and
    p2p on a collection that is not shared stays all local, as it does in its
    own file (`effective_embed_mode`): p2p publishes what it embeds.

    The second is words wherever the choice is in force and changes the mode
    or cannot (a collection that is not shared). `mode` and `choice` are the
    node's mode of use and its choice where the caller has them; read where
    not (`node_mode.current`, platform.toml)."""
    own = collection.embed_mode_default or DEFAULT_EMBED_MODE
    if own not in BACKFILL_MODES:
        return own, None
    from ..store import node_mode, platform_config
    if mode is None:
        mode = node_mode.current()
    if mode != node_mode.EMBED:
        return own, None
    if choice is None:
        try:
            choice = platform_config.seen().modes.embed_embedding
        except Exception:   # noqa: BLE001 — a file that does not load: each collection's own
            return own, None
    if choice not in ("local", "p2p"):
        return own, None
    said = f"embed mode's embedding choice is {dict(platform_config.EMBEDDING_LABELS)[choice]} " \
           f'([modes] embed_embedding = "{choice}")'
    from ..share import precision as precision_mod
    if choice == "p2p" and not precision_mod.shares(collection):
        return "all", (f"{said}, but this collection is not shared and p2p publishes what it embeds: "
                       f"it embeds all local until sharing is turned on")
    wanted = "all" if choice == "local" else "p2p"
    if wanted == own:
        return own, None
    return wanted, (f"{said}: while the node is in embed mode this collection embeds its backlog that "
                    f"way; its file says {EMBED_MODE_LABELS.get(own, own)}, in force again in any "
                    f"other mode")


#: 02 §2.6: "The kinds are closed, and `--kinds` (07 §7.3) takes their names."
MEMBER_KINDS = ("records", "vectors", "buckets", "index", "relations", "figures",
                "bundle", "centres", "calibration", "terms", "seals", "origin")
#: 07 §7.7: "the default is records and vectors".
DEFAULT_KINDS = ("records", "vectors")
#: Keys a Codex file carried before 07 §7.8 spelled the file out. Each is
#: still read; `collection_file._write_codex_toml` writes one back only where the Codex
#: and the tree do not give the same answer.
#: `acquire_enabled` left this list on 2026-11-26: it has been a documented,
#: settable key of 07 §7.8 since 2026-11-25 ("do not fetch"), and the file
#: that stated it was still told it "is not a key of 07 §7.8's collection
#: file" at every load (München)
DEPRECATED_CODEX_KEYS = ("profile", "genesis_archive",
                         "snapshot", "corpus_dir", "extras")
#: The keys only 07 §7.8's shape has: a file with any of them is read by
#: that shape's rules.
_SPEC_FILE_ONLY_KEYS = ("slices", "kinds", "share", "title")
#: the member kinds `share --kinds` may narrow to (02 §2.6; 09 §9.16)
SHARE_KINDS = ("records", "relations", "figures", "vectors", "bundle", "index")


def _parse_share_list(value, key: str, where) -> tuple[str, ...] | None:
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise ValueError(f"{where}: {key} is a list of names (07 §7.8), got {value!r}")
    return tuple(value)
_WARNED: set[tuple[str, str]] = set()


def origin_dir(name: str) -> Path:
    """`<LOUISE_ROOT>/collections/<name>/origin/` — the origin files a
    collection's records are parsed from: what acquisition fetched (06
    §6.2's corpus directory), kept after the records are written so they
    can be re-fetched and checked (invariant 11). Beside `shard/`, `state/`,
    `index/` and `lance/`, so one root holds everything about a collection
    (operator, 2026-09-15). The bytes may live anywhere: on the reference
    node this path is a mount of the dataset that holds them."""
    return louise_root() / "collections" / name / "origin"


def codex_at(name: str):
    """The Codex a held name's SHARD carries."""
    from ..hold import codex as cx
    return cx.loads((louise_root() / "collections" / name / "shard"
                     / "codex.json").read_bytes())


def _credited_archives(codex) -> list[str]:
    return [c.archive for c in codex.credits if c.kind == "archive" and c.archive]


def sister_refusal(collection, held=None) -> str | None:
    """Why growing `collection` is refused, or None: a case-J sister that
    does not acquire because an ancestor held here acquires the origin
    folder they both read (`_one_acquirer`, the one rule). Growing her (the
    Library's grow, `hold records fetch`) would make her a second fetch into
    that folder (gutenberg-nemo, 2026-11-27). A sister who took over
    (Normattiva, once normattiva-nemo), one whose sister is gone (legi_F),
    whose sister does not acquire, or reading her own folder grows as any
    collection does. `held`: the loaded collections (default `load_all()`)."""
    if not getattr(getattr(collection, "codex", None), "derived_from", None):
        return None
    try:
        # as the worker reads them: another file's fault is not hers
        held = list(held) if held is not None else [*load_all(skip_unreadable=True)[0], *load_locked()]
    except Exception as e:  # noqa: BLE001 — unsure who acquires: no second writer
        return (f"{collection.name}: whether the collection she derives from acquires their corpus "
                f"could not be read ({type(e).__name__}: {e}); nothing changed")
    # judged AS GROWN: a grow states `acquire_enabled = true` (web grow_run,
    # `hold records fetch`), so she is judged on with nothing stated — a
    # sister whose default is off (`slices = []`) is refused too while an
    # ancestor acquires her folder (re-read of d927e4ad)
    import dataclasses
    grown = dataclasses.replace(collection, acquire_enabled=True, acquire_stated=False, acquire_by=None) \
        if dataclasses.is_dataclass(collection) else collection
    mine = [c for c in held if c.name != collection.name] + [grown]
    me = next(c for c in _one_acquirer(mine) if c.name == collection.name)
    if not getattr(me, "acquire_by", None):
        return None
    by = me.acquire_by
    return (f"{collection.name} is {by}'s sister (02 §2.7): she holds {by}'s records and reads its "
            f"origin, and {by} takes them from the origin; grow {by}, not her")


def codex_defaults(codex, name: str, slices, kinds, source: str = "origin") -> dict[str, Any]:
    """What a Codex file's older keys come to when the file does not state
    them — each an answer the Codex or the tree already gives.

    ONE derivation for the loader and the writer, so a rewrite drops a key
    exactly when loading the file back without it gives the same value.

    - `profile`: the acquisition spec's spelling of `slices = "all"` — the
      profile that selects everything. Profiles are local (09 §9.17); the
      file names the selection. A LIST of slices the origin delivers whole
      (`spec.slice_profiles`) is spelt by their profiles, combined: what
      `records fetch --slice` recorded, so the monthly cycle continues it
      (07 §7.3, amended 2026-10-25). A list it does not deliver whole — a
      `share fetch` selection of parts — derives none, as before.
    - `acquire_enabled`: the node fetches what the file holds — every
      slice, or the slices the origin delivers whole, records among the
      kinds — from an origin the plugin can fetch.
      Never when `source = "shard"`: the SHARD is the corpus, and a fetched
      collection acquiring from the origin would write the origin's files
      into it — the second peer's worker started an rsync of the whole
      Gutenberg mirror for three fetched books (2026-10-07).
    - `genesis_archive`: the archive `credits` names (03 §3.5 admits no
      other), when this peer holds vectors.
    - `snapshot`: for a dated-dump origin, the run the collection holds
      NOW (app/hold/origin_run.py `current_run`: the Codex's first run, the
      newest snapshot's `origin_run`, an update's moved run — the latest;
      02 §2.7, amended 2026-11-17); for any other, the dump the Codex pins
      in `origin.spec.files`, as before.
    - `corpus_dir`: `origin_dir(name)`; the SHARD for `source = "shard"`.
    """
    from ..acquire import spec as acquire_spec
    from ..acquire.specs import ACQUIRE_REGISTRY
    spec = ACQUIRE_REGISTRY.get(codex.plugin)
    everything = acquire_spec.everything_profile(spec) if spec is not None else None
    credited = _credited_archives(codex)
    if slices == "all":
        profile = everything
    elif slices and spec is not None and source != "shard":
        # a fetched copy's list is parts taken from peers, never an origin fetch
        profile = acquire_spec.profile_for_slices(spec, slices)
    else:
        profile = None
    return {
        "everything": everything,
        "profile": profile,
        "acquire_enabled": bool(profile and "records" in kinds and source != "shard"),
        "genesis_archive": credited[0] if credited and "vectors" in kinds else None,
        "snapshot": _current_run(codex, name, spec),
        "corpus_dir": origin_dir(name).parent / "shard" if source == "shard" else origin_dir(name),
    }


def _current_run(codex, name: str, spec) -> str | None:
    """`codex_defaults`' `snapshot`: the one answer (app/hold/origin_run.py)."""
    from ..acquire import spec as acquire_spec
    from ..hold import origin_run
    if spec is None:
        return None
    if origin_run.is_git(codex):        # a git origin's run: a commit (09 §9.17 `git-commits`)
        return origin_run.current_run(louise_root() / "collections", name, codex, spec=spec)
    if origin_run.is_dated(codex, spec):
        return origin_run.current_run(louise_root() / "collections", name, codex, spec=spec)
    return acquire_spec.pinned_snapshot(spec, codex.origin.spec)


def _parse_slices(value: Any, where: str, key: str = "slices"):
    """`slices` (or, for `--set`, `share_slices` / `embed_slices`, named by
    `key` in the refusal): "all" or a list of slice names of 09 §9.3."""
    if value == "all":
        return "all"
    if isinstance(value, list) and all(isinstance(v, str) and v for v in value):
        # a list is PART of the collection, held by `share fetch --slice`
        # (07 §7.3, migration step 9d); each value a slice name of 09 §9.3
        from ..hold import shard as shard_mod
        out: list[str] = []
        for v in value:
            try:
                shard_mod.check_slice(v)
            except Exception as e:   # noqa: BLE001 — the loader's errors are ValueErrors
                raise ValueError(f"{where}: {key} = {value!r}: {e}") from None
            if v not in out:
                out.append(v)
        return tuple(out)
    raise ValueError(f'{where}: {key} is "all" or a list of slice values '
                     f"(07 §7.8), got {value!r}")


def _parse_kinds(value: Any, where: str) -> tuple[str, ...]:
    if value is None:
        return DEFAULT_KINDS
    if not isinstance(value, list) or not value:
        raise ValueError(f"{where}: kinds is a list of member kinds (07 §7.8), "
                         f"got {value!r}")
    unknown = [k for k in value if k not in MEMBER_KINDS]
    if unknown:
        raise ValueError(f"{where}: kinds {unknown!r} — 02 §2.6's kinds are "
                         f"closed: {', '.join(MEMBER_KINDS)}")
    return tuple(value)


def _codex_encoder(raw: Any, codex, where: str) -> EmbedRecipe | None:
    """`[encoder]` on a Codex file: WHERE this node reaches the Codex's
    encoder (07 §7.8), never what the space is. `dtype`, `ctx` and `dim`
    are the space's (02 §2.4): a file that still states one must state the
    Codex's, or it is a second answer and the collection is refused."""
    if not isinstance(raw, dict) or codex.space is None:
        # no space (an annotations Codex, 02 §2.10): nothing to reach
        return None
    space = codex.space
    for key, have in (("dtype", space.dtype), ("ctx", space.ctx), ("dim", space.dim)):
        if key in raw and str(raw[key]) != str(have):
            raise ValueError(
                f"{where}: [encoder] {key} = {raw[key]!r} and the Codex's space "
                f"says {have!r}. The space is the Codex's (02 §2.4); this "
                f"table names only where this node reaches it (07 §7.8)")
    # `embed_model` and `query_model` are the FILE's (07 §7.8, amended
    # 2026-10-08): the Codex's `space.encoder.label` used to stand in for a
    # missing `model`, and it named the document side only
    recipe = parse_recipe({**raw, "dtype": space.dtype, "ctx": space.ctx, "dim": space.dim},
                          where=f"{where} [encoder]")
    # The query side of the space, from the Codex and only from it: the same
    # instruction calibration and the gate prefix with (hold/calibration.py,
    # hold/embedder.py), so search runs the function the gate passed.
    # and the cut, the space's when it declares one (no live Codex does)
    return replace(recipe, query_instruction=space.query.instruction or None,
                   document_instruction=getattr(space, "document_instruction", None) or None,
                   cut=getattr(space, "cut", None) or "characters",
                   keep=derived_keep(codex))


def derived_keep(codex) -> int | None:
    """The width a DERIVED space cuts its encoder's answers to, or None
    (`codex.truncated_to`)."""
    from app.hold import codex as cx
    return cx.truncated_to(codex)


def _stated_snapshot(stated: str, current: str | None, codex, where: str) -> str | None:
    """The file's `snapshot`, checked against the Codex. A DATED-DUMP origin
    (02 §2.7, *amended 2026-11-17*: the collection follows its origin's
    runs and keeps its identity) accepts the Codex's first run or any later
    one, and the run the collection holds stays the one answer of
    `origin_run.current_run` — a stated run is a statement, never a second
    answer, and one that is not the current run is said once. A run before
    the Codex's first is another collection's, and refused. Any other
    origin's pin is checked as before: equal to the Codex's, or the stated
    one where the Codex pins none."""
    from ..hold import origin_run
    if origin_run.is_dated(codex):
        first = origin_run.codex_run(codex)
        if first and (not origin_run.RUN_RE.match(stated) or stated < first):
            raise ValueError(
                f"{where}: snapshot = {stated!r} and the Codex's first run is {first!r} "
                f"(09 §9.17: a dated-dump origin's `files` name the FIRST run; later runs "
                f"are named by each snapshot, §9.4 `origin_run`). A run before it is not "
                f"this collection's (07 §7.8)")
        if first:
            if stated != current and (where, "snapshot-run") not in _WARNED:
                import sys
                _WARNED.add((where, "snapshot-run"))
                print(f"[warn:config] {where}: snapshot = {stated!r}, and the collection holds run "
                      f"{current!r} (its newest snapshot or its update, 09 §9.4 `origin_run`): the "
                      f"run is not read from the file", file=sys.stderr, flush=True)
            return current
    if current and stated != current:
        raise ValueError(
            f"{where}: snapshot = {stated!r} and the Codex pins "
            f"{current!r} (09 §9.17: a dated-dump origin's `files` are "
            f"the dump pinned). A name holds one collection for its life "
            f"(07 §7.8)")
    return stated


def _warn_deprecated(path: Path, raw: dict) -> None:
    import sys
    for key in DEPRECATED_CODEX_KEYS:
        if key == "genesis_archive" and raw.get(key) == "":
            # the one statement the Codex cannot make: a credited archive
            # whose vectors are not this space's (02 §2.7, amended 2026-12-18)
            continue
        if key in raw and (str(path), key) not in _WARNED:
            _WARNED.add((str(path), key))
            print(f"[warn:config] {path}: `{key}` is not a key of 07 §7.8's "
                  f"collection file — still read; a rewrite keeps it only "
                  f"where the Codex and the tree do not give the same answer",
                  file=sys.stderr, flush=True)


def _codex_ack(codex, state_dir: Path) -> str | None:
    """The acknowledgement `hold collection ack` recorded (09 §9.13),
    in the shape `licensing.state_for` compares — read, never decided
    here; `app/engines/licensing.py` is THE resolution."""
    if codex.license.cls == "green":
        return None
    import json
    p = state_dir / "ack.json"
    if not p.is_file():
        return None
    try:
        ack = json.loads(p.read_text(encoding="utf-8"))
        return f"{ack['time']}/{ack['terms_sha256'].replace('sha256:', '')}"
    except (OSError, ValueError, KeyError):
        return None


NOT_CONVERTED = ("not converted: the file declares no `codex`, and a node serves only Codex "
                 "collections (07 §7.8; the pre-Codex shape left on 2026-10-08). It is served "
                 "once migrated and its file names its collection_id")


class NotConverted(ValueError):
    """A collection file that names no Codex: refused, never fatal."""


class VectorsUnreachable(ValueError):
    """A collection whose vector table is a link into the build area that
    reaches nothing (app/store/vector_place.py): the area not mounted, or its
    folder gone. Refused for THAT collection (`refusals()`), never fatal."""


def _load_one(path: Path, *, node_root: Path | None = None) -> Collection:
    """One collection from its file. `node_root`: the `<LOUISE_ROOT>` its
    folder is under (`_codex_collection`); None reads the environment's."""
    with open(path, "rb") as f:
        raw: dict[str, Any] = tomllib.load(f)
    name = raw.get("name") or path.stem
    if not raw.get("codex"):
        raise NotConverted(NOT_CONVERTED)
    return _codex_collection(path, raw, name, node_root=node_root)


def config_toml_path(name: str) -> Path:
    """Where a collection's Tier-2 definition file lives (whether or not it
    exists yet). The file existing IS the collection existing — creation and
    removal act on this path, never on a database row."""
    return _config_dir() / "collections" / f"{name}.toml"


def recipe_path(plugin: str) -> Path:
    """Where this node keeps its recipe for a plugin (06 §6.6; 07 §7.8,
    amended 2026-10-25): `$CONFIG_DIR/recipes/<plugin>.toml`, desired state
    an operator writes once. The Library's *new collection* names a plugin
    and a local name, and the node creates it from this file (RULE 2): the
    space, the work budget and the description are the creator's choices,
    made on the command line or in this file, never in a dialog."""
    return _config_dir() / "recipes" / f"{plugin}.toml"


def collections_dir() -> Path:
    """`$CONFIG_DIR/collections` — the TOML files.

    NOT `louise_root()/"collections"`, which is a DIFFERENT directory
    holding each Codex collection's `shard/state/index/lance` tree. Both
    are called "collections" and on this deployment they are `/config/
    collections` and `/data/collections`. Retiring a file means moving it
    out of THIS one.
    """
    return _config_dir() / "collections"


@dataclass(frozen=True)
class Refusal:
    """A collection whose file is present and which is NOT served.

    A refusal is never silent and never fatal: the node keeps its other
    collections, and this record is what the log line and the System page
    name so the operator can see WHY something they can see on disk is
    not in the Library.
    """
    name: str
    path: Path
    reason: str
    # KEPT ON PURPOSE — locked, or offline (07 §7.8: a state, not a fault):
    # the operator's act, said like any refusal and never a fault (`faults`)
    kept: bool = False


_REFUSALS: tuple[Refusal, ...] = ()


def refusals() -> tuple[Refusal, ...]:
    """What the last `load_all()` refused to serve. Recomputed by every
    `load_all()`, so it is as fresh as the listing beside it."""
    return _REFUSALS


def faults() -> tuple[Refusal, ...]:
    """The refusals of the last `load_all()` that are FAULTS: every one but
    a collection kept on purpose (locked or offline, `Refusal.kept`). What a
    deploy's staging asserts empty (deploy/16f, step 3): a shelved or boxed
    collection is the operator's act, not a reason to refuse a deploy
    (Normattiva-DAR boxed, 2026-12-03, stopped 4989962c's staging)."""
    return tuple(r for r in _REFUSALS if not r.kept)


def load_locked() -> list:
    """The collections held here and KEPT — LOCKED (07 §7.8 `locked`) or
    OFFLINE (`state`) — annotations collections included: what `load_all`
    and `load_annotations` leave out for it. For the few readers that must still see them — the Library's
    card with its three actions (rename, export, remove) and its lock box,
    and "does this node hold X?" (`share.offer.held_ids`). A file that does
    not load is left out here: `load_all` names it. Never raises."""
    cfg_dir = collections_dir()
    if not cfg_dir.is_dir():
        return []
    out: list = []
    for p in sorted(cfg_dir.glob("*.toml")):
        try:
            with open(p, "rb") as f:
                if not _kept_in(tomllib.load(f), p.stem):
                    continue                    # the file read once, cheaply, for the many served
            c = _load_one(p)
        except Exception:                               # noqa: BLE001
            continue
        if kept(c):
            out.append(c)
    return out


def load_offline() -> list:
    """The collections held here and OFFLINE (07 §7.8 `state`), annotations
    collections included: what still SEEDS while nobody searches it
    (operator, 2026-11-29, Q3; `share.seeder.with_annotations`)."""
    return [c for c in load_locked() if is_offline_collection(c)]


def load_coming_back() -> list:
    """The collections held here whose file says online while the worker's
    mover still brings them back (`coming_back`): the Archive tab's, until
    they are served again."""
    return [c for c in load_locked() if not is_offline_collection(c) and coming_back(c.name)]


def locked_by_name(name: str) -> Collection | None:
    """Collection `name` when it is held and KEPT (locked or offline), else
    None — for the three acts a kept collection allows (rename, export,
    remove), its lock box and its state."""
    if not is_locked(name):
        return None
    try:
        c = _load_one(config_toml_path(name))
    except Exception:                                   # noqa: BLE001 — load_all names it
        return None
    return c if kept(c) else None


def _kept_in(raw: dict, name: str | None = None) -> bool:
    return raw.get("locked") is True or raw.get("state") in OFFLINE_STATES or (
        name is not None and coming_back(name))


def _file_of(name: str) -> dict | None:
    try:
        with open(config_toml_path(name), "rb") as f:
            return tomllib.load(f)
    except (OSError, ValueError):
        return None


def is_locked(name: str) -> bool:
    """Is collection `name` KEPT AS IT IS — its file says `locked = true`, or
    an offline `state`? Read from the file alone (a command's guard, before
    it acts); False where there is no file or it does not parse — the command
    then says that itself. The lock's own flag alone is `has_lock`."""
    raw = _file_of(name)
    return raw is not None and _kept_in(raw, name)


def has_lock(name: str) -> bool:
    """Does collection `name`'s file say `locked = true` (the lock box)?"""
    raw = _file_of(name)
    return raw is not None and raw.get("locked") is True


def state_in_file(name: str) -> str | None:
    """Collection `name`'s 07 §7.8 `state` as its file says it, or None."""
    raw = _file_of(name)
    state = raw.get("state") if raw is not None else None
    return state if state in STATES else None


def load_all(*, skip_unreadable: bool = False):
    """The collections this node has: exactly the Codex collections whose
    files are in `collections/`, possibly none — and none when the
    directory is absent. (Until 2026-10-08 an absent directory meant one
    synthesized legacy gutenberg; the pre-Codex shape is gone.) A file that
    names no Codex is refused, said in `refusals()`, never served.

    `skip_unreadable` is THE WORKER'S round loop and nothing else: it
    returns `(served, [(name, reason)…])` instead of raising, so one bad
    TOML refuses its own collection rather than every collection's round
    (invariant 1's rule, applied to the other way a collection can be
    unrunnable). Every other caller wants the raise — see below.
    """
    cfg_dir = collections_dir()
    global _REFUSALS
    if not cfg_dir.is_dir():
        _REFUSALS = ()                  # as fresh as the listing: nothing there, nothing refused
        return ([], []) if skip_unreadable else []
    served: list[Collection] = []
    refused: list[Refusal] = []
    unreadable: list[tuple[str, str]] = []
    locked: list[Collection] = []
    for p in sorted(cfg_dir.glob("*.toml")):
        name = p.stem
        # A MALFORMED file still raises, and that is deliberate. "A typo
        # must not silently become the default"
        # (tests/test_config_tiers_embed_mode.py) — an operator who wrote
        # `embed_mode = "always"` must be told, not quietly served a node
        # missing a collection. Refusal below is a POLICY decision the
        # operator asked for; a parse error is their mistake, and the two
        # must not be reported the same way.
        try:
            c = _load_one(p)
        except (NotConverted, ModelKeys, VectorsUnreachable) as e:
            # a POLICY refusal, like NO_ENCODER below: a file whose
            # [encoder]/[reranker] does not name its models as 07 §7.8 says
            # (2026-10-08) is not served, and the node keeps its others
            refused.append(Refusal(name, p, str(e)))
            continue
        except Exception as e:                          # noqa: BLE001
            if not skip_unreadable:
                raise
            unreadable.append((name, f"{type(e).__name__}: {e}"))
            continue
        if is_annotations(c):
            # 02 §2.10: held, and nothing for the worker or a ranked list —
            # `load_annotations` is where it is listed
            continue
        if kept(c):
            # LOCKED (07 §7.8 `locked`, operator 2026-11-27) or OFFLINE
            # (`state`, operator 2026-11-29): a POLICY
            # refusal like NO_ENCODER — every reader of this listing (the
            # worker, a search, sharing, the model keeper) leaves it out by
            # the one rule; `load_locked` is the listing of what is held so
            # (docs/notes/collection-lock.md)
            refused.append(Refusal(name, p, locked_says(name), kept=True))
            locked.append(c)
            continue
        if c.embed is None:
            # NON-COMPLIANT, and said so where the operator looks (the
            # System page's refusals, `hold collection show`), never a
            # default quietly standing in for the encoder it did not name
            refused.append(Refusal(name, p, NO_ENCODER))
            continue
        served.append(c)
    # A LOCKED ANCESTOR STILL HOLDS HER FOLDER: kept as it is, its origin
    # folder too, so a sister reading it does not take over its fetch
    # (docs/notes/collection-lock.md §4); she fetches again once it is unlocked
    served = [c for c in _one_acquirer(served + locked) if not kept(c)]
    _REFUSALS = tuple(refused)
    return (served, unreadable) if skip_unreadable else served


def _one_acquirer(held: list) -> list:
    """ONE ACQUIRER A FOLDER (gutenberg-nemo, 2026-11-27; the independent
    reads of b28b0feb, 48e1496c and 82d3e9cd; München's check of the node's
    sisters the same day). A case-J sister (`derived_from`, 02 §2.7) whose
    file states no `acquire_enabled` defaults OFF while an ancestor of hers
    held here — her sister, or her sister's sister — reads the same physical
    origin directory AND acquires it: that ancestor fetches the folder, and a
    second fetch there would run under another manifest's claim
    (acquire/claim.py's lock is beside each manifest). An ancestor that does
    not acquire (a stated `false`, `slices = []`) leaves her her own default,
    so a folder is never left to nobody; a chain leaves exactly one. A file
    that STATES the key is the operator's word, and it wins (EUR-Lex5.next's
    `true` beside EUR-Lex5's `false`); a sister whose ancestors are not held
    (legi_F) or whose origin is her own folder acquires by the Codex's
    default. Keyed on the folder's physical identity, never on a name
    (CLAUDE.md). Idempotent: a collection already turned off here
    (`acquire_by`) is judged on its default again."""
    import dataclasses

    def cid(c):
        return getattr(getattr(c, "codex", None), "collection_id", None)

    def parent(c):
        return by_id.get(getattr(getattr(c, "codex", None), "derived_from", None) or None)

    by_id = {cid(c): c for c in held if cid(c)}
    memo: dict[int, tuple[bool, str | None]] = {}

    def effective(c) -> tuple[bool, str | None]:
        key = id(c)
        if key in memo:
            return memo[key]
        base = bool(getattr(c, "acquire_enabled", False) or getattr(c, "acquire_by", None))
        memo[key] = (base, None)                         # provisional: a cycle reads the default
        result = (base, None)
        if base and not getattr(c, "acquire_stated", False):
            seen, a = {key}, parent(c)
            while a is not None and id(a) not in seen:
                seen.add(id(a))
                if _same_folder(a.corpus_dir, c.corpus_dir) and effective(a)[0] and _holds_folder(a):
                    result = (False, a.name)
                    break
                a = parent(a)
        memo[key] = result
        return result

    out = []
    for c in held:
        on, by = effective(c)
        if (on, by) != (bool(getattr(c, "acquire_enabled", False)), getattr(c, "acquire_by", None)):
            c = dataclasses.replace(c, acquire_enabled=on, acquire_by=by)
        out.append(c)
    return out


def _holds_folder(a) -> bool:
    """Does ancestor `a` still hold her origin folder for her sisters? A
    LOCKED one does (docs/notes/collection-lock.md §4: kept as it is, her
    folder too). One OFFLINE or COMING BACK by its state does not (operator,
    2026-12-25, "A": the hand-over at shelving): nothing is fetched for it,
    so a sister stating no `acquire_enabled` fetches the folder meanwhile —
    rsync against the tree already there, a listing, not a download — and
    gives it back the round it is served again."""
    if getattr(a, "locked", False):
        return True
    name = getattr(a, "name", None)
    return not (is_offline_collection(a) or (name is not None and coming_back(name)))


def _same_folder(a, b) -> bool:
    try:
        return Path(a).resolve() == Path(b).resolve()
    except (OSError, TypeError, RuntimeError):
        return False


def is_private(collection) -> bool:
    """A deposit collection (02 §2.9): never returned by an open route —
    never-share is not only about peers, and a guest on the LAN is not the
    depositor. Searched only with the deposit token or the admin token
    (07 §7.4)."""
    return getattr(getattr(collection, "codex", None), "plugin", None) == "deposit"


def load_public() -> list:
    """Every collection an open route may name, list or search — for the
    viewer being answered: a hidden one only for an admin (`seen`)."""
    return seen(c for c in load_all() if not is_private(c))


def default_collection() -> Collection:
    """The first collection load_all() returns — used wherever no explicit
    collection is given (single-collection call sites predating P0.5's
    federation). NOT the node's control any more: its state, query log,
    node-wide events and the worker's samples are in state/node.sqlite
    (`db.control`; operator, 2026-11-28, choice A).
    With zero collections the control manifest falls back to
    DATA_DIR/manifest.db (`_control_fallback`) so the node keeps running;
    it is NOT listed anywhere and no pipeline runs on it."""
    collections = load_all()
    if collections:
        return collections[0]
    if any(r.reason == locked_says(r.name) for r in _REFUSALS):
        # NOTHING SERVED AND A COLLECTION LOCKED (07 §7.8 `locked`) is a node
        # the operator keeps as it is, whatever else it refuses beside: its
        # control rows go where a node holding none writes them
        # (`_control_fallback`), NEVER into a locked collection — the routes
        # scoped to the default collection (the books listing, a discover, a
        # reset) would act on it — and the node, the Library and the lock box
        # that undoes it stay up (the lock's second read: a raise here took
        # them down)
        return _control_fallback()
    if _REFUSALS:
        # The fallback's paths are DATA_DIR/manifest.db, DATA_DIR/fts and
        # DATA_DIR/lancedb — where the LEGACY gutenberg tree was (deleted
        # 2026-09-18, docs/notes/legacy-to-delete.md). A node whose every
        # file is refused, and none for a lock, is misconfigured, and saying
        # so is the only safe answer: its control rows would go to a tree
        # nothing serves while what is wrong goes unsaid.
        raise ValueError(
            "every collection file was refused, so this node has nothing to "
            "run and no collection to hold its control state: "
            + "; ".join(f"{r.name} ({r.reason})" for r in _REFUSALS))
    return _control_fallback()


def by_name(name: str) -> Collection | None:
    """A collection is available for query federation simply by existing in
    load_all() — there's no separate "enabled" flag (unlike acquire_enabled,
    which guards a real side effect: outbound network, disk, license gates).
    Querying an already-ingested collection has no equivalent hazard, so an
    operator opts a collection out of federation the same way they opt it
    out of existing at all today: by not shipping its collections/*.toml.

    ANOTHER collection's fault is not this one's. A lookup by name used to
    raise when any other file could not load — so on 2026-09-21 `hold check
    pubmed` died on gutenberg's missing SHARD before it checked anything.
    The named collection's own fault still raises, with its own reason: a
    typo in THIS file must not read as "no such collection"."""
    served, unreadable = load_all(skip_unreadable=True)
    for c in served:
        if c.name == name:
            return c
    for other, why in unreadable:
        if other == name:
            raise ValueError(why)
    return None
