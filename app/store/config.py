"""Central configuration. Everything is overridable via environment variables."""
import os
from pathlib import Path

DATA_DIR = Path(os.getenv("DATA_DIR", "/data"))
CORPUS_DIR = Path(os.getenv("CORPUS_DIR", "/corpus"))  # gutenberg-epub root (one dir per book id)
# The well-known root where per-collection corpus datasets are mounted
# (deployment maps e.g. /mnt/tank/data/pubmed -> /corpora/pubmed). The
# collection-create UI offers exactly the folders present here — operators
# choose from real mounts instead of typing arbitrary container paths.
CORPUS_MOUNTS_DIR = Path(os.getenv("CORPUS_MOUNTS_DIR", "/corpora"))
# Derived per-container packs for PubMed (plugins/pubmed/pack.py): a cache
# rebuilt from the gz XML, never exchanged. Default: a hidden `.pack/`
# directory beside the containers (same volume as the archive); set this to
# keep the working set on faster storage (STATUS 5i).
PUBMED_PACK_DIR = Path(os.getenv("PUBMED_PACK_DIR")) if os.getenv("PUBMED_PACK_DIR") else None
# The fast drive for DERIVED, re-creatable, random-access data (07 §7.8;
# operator, 2026-10-20: "a cache folder on a fast drive, like nvme or ssd,
# to be used for such operations"): the packs a plugin builds from its
# origin and seeks in while it parses — pubmed's per-container pack,
# wikipedia's page-props pack, wikidata's pack and label table — go under
# it (app/store/derived.py), keyed on the origin's physical identity. Unset: each
# stays beside its origin, as before. Identity tier: this node's path.
CACHE_DIR = Path(os.getenv("LOUISE_CACHE_DIR")) if os.getenv("LOUISE_CACHE_DIR") else None
# The FILES cache (operator, 2026-11-14: "You need 2 caches, one for fast mmap
# operations (like vectors caching) and one for things like files caching (a
# decompressed corpus archive to be parsed)"; docs/notes/storage-tiering.md
# §10): the kinds app/store/derived.py names FILES — a decompressed archive a parse
# streams through — go under it; every other derived kind stays under
# LOUISE_CACHE_DIR, the fast one. Unset: the FILES kinds stay where
# LOUISE_CACHE_DIR puts them, as before. Identity tier: this node's path.
FILES_CACHE_DIR = Path(os.getenv("LOUISE_FILES_CACHE_DIR")) if os.getenv("LOUISE_FILES_CACHE_DIR") else None
# The BUILD AREA (07 §7.8; operator, 2026-11-07, docs/notes/storage-tiering.md
# §8: "B, ssd3 as the build area"): a vector table a collection is BUILDING —
# made by `hold collection new` (cases A and F), not yet the one people search
# — lives under it, `<LOUISE_BUILD_DIR>/lance/<name>`, behind the collection's
# own `lance` path (app/store/vector_place.py, the one module that resolves it), and
# moves to the data pool when it takes over (`hold vectors move`, case F's
# swap). Unset: every vector table stays beside its collection, as before.
# Identity tier: this node's path.
BUILD_DIR = Path(os.getenv("LOUISE_BUILD_DIR")) if os.getenv("LOUISE_BUILD_DIR") else None
# THE LANCE ROOT (operator, 2026-11-22: "Ssd4 is for lancedb only"; 2026-11-23:
# "A", docs/notes/storage-tiering.md §12): every SEARCHED vector table lives
# under it, `<LOUISE_LANCE_ROOT>/<name>`, behind the collection's own `lance`
# path (app/store/vector_place.py, the one module that resolves it), so the rest of a
# collection's folder (its manifest, text index, state) can live elsewhere.
# Unset: a searched table is the directory beside its collection, as before.
# Identity tier: this node's path.
LANCE_ROOT = Path(os.getenv("LOUISE_LANCE_ROOT")) if os.getenv("LOUISE_LANCE_ROOT") else None
# THE ARCHIVE ROOT (operator, 2026-11-29; docs/notes/collection-states.md): where
# a SHELVED collection's whole folder lives — its manifest, text index, state
# and vector table — `<LOUISE_ARCHIVE_ROOT>/<name>`, behind a link that takes
# its name (app/hold/shelf.py). The node's archive pool (tank1). Unset: nothing is
# shelved; an offline collection stays where it is. Identity tier: this node's path.
ARCHIVE_ROOT = Path(os.getenv("LOUISE_ARCHIVE_ROOT")) if os.getenv("LOUISE_ARCHIVE_ROOT") else None
#: the tokenizer files a token-cutting chunker names by sha256 (wikidata-text,
#: 06 §6.3): `<dir>/<hex>.json`, fetched by the platform image at build from
#: the Hub at a pinned revision and checked against the layer's sha256
TOKENIZERS_DIR = Path(os.getenv("TOKENIZERS_DIR", "/opt/louise/tokenizers"))
# Acquisition STAGING (STATUS 5i): streaming transports write here (fast
# storage) and a verified file is moved into its corpus in one sequential
# copy — an HDD pool then never sees the transport's chunk-by-chunk fsync'd
# writes. None = write in place. A file the area cannot hold lands in place.
ACQUIRE_STAGING_DIR = Path(os.getenv("ACQUIRE_STAGING_DIR")) if os.getenv("ACQUIRE_STAGING_DIR") else None
# Where exports are BUILT (operator, 2026-09-21: "export bundle should be
# done in tank only"): the Library's download, `snapshot vectors`' default
# output and a contribution's upload are written under EXPORT_DIR/<name>/,
# on bulk storage, never beside the manifest on the fast pool. It must be an
# existing directory — a mount — and an export is refused when it is not,
# rather than written into the container. None = beside the manifest.
EXPORT_DIR = Path(os.getenv("EXPORT_DIR")) if os.getenv("EXPORT_DIR") else None

DB_PATH = DATA_DIR / "manifest.db"
FTS_DIR = DATA_DIR / "fts"
LANCE_DIR = DATA_DIR / "lancedb"

# The chat model's endpoint — named for what it serves (docs/07 §7.8: CHAT_URL,
# beside TRANSLATE_URL and RERANK_URL), not for the server behind it (operator,
# 2026-09-18). OLLAMA_URL, its old name, is still read so a node whose
# environment says OLLAMA_URL keeps its chat model until it is renamed.
def _chat_url() -> str:
    return (os.getenv("CHAT_URL") or os.getenv("OLLAMA_URL")
            or "http://host.docker.internal:11434").rstrip("/")


CHAT_URL = _chat_url()
# WHICH PROTOCOL CHAT_URL SPEAKS (app/engines/llm.py): "ollama" — /api/chat, as the
# node has always run — or "openai" — /v1/chat/completions, what llama-server
# and LocalAI serve. Beside the old one, not instead of it: the chat model
# moves the day this is switched, and back the day it is switched back. Under "openai" the context size is
# the server's, fixed at launch (operator, 2026-09-19); `num_ctx` is Ollama's.
CHAT_API = os.getenv("CHAT_API", "ollama").strip().lower()
if CHAT_API not in ("ollama", "openai"):
    raise RuntimeError(f"CHAT_API must be 'ollama' or 'openai', not {CHAT_API!r}")
# VeGa, the Vector Gate (docs/notes/vega.md): where this node READS the
# receipts of an encoder its collection file declares `api = "vega"` —
# `GET <VEGA_URL>/vega/receipts`, and `/vega/runs/<run_id>` for what a run
# stands for. Identity, so tier 1 (invariant 10). Unset, no answer of a
# `vega` encoder can be vouched for: each one is a deferral and nothing is
# written or searched through it.
VEGA_URL = os.getenv("VEGA_URL", "").rstrip("/")
# The node's translation model (app/engines/translate.py; MADLAD under LocalAI, spoken
# to in the completion shape):
# every query translation and every translation on the Ask page. Unset, the
# chat model translates, slowly (operator, 2026-09-18).
TRANSLATE_URL = os.getenv("TRANSLATE_URL", "").rstrip("/")
# The model TRANSLATE_URL's server is asked for, in the request body: a runner
# that serves many models from one address (LocalAI) picks it from there
# (VeGa switch-over, 2026-10-09; as CHAT_MODEL for CHAT_URL). Unset, no model
# is named — a server whose URL names the model (`…/upstream/madlad`, 07 §7.8).
#   TRANSLATE_MODEL and CHAT_MODEL are RESOLVED ON EVERY READ (operator,
#   2026-11-15: "I want them to be editable from the page for quick testing"):
#   platform.toml's `[models] translate` / `chat` where set, the environment's
#   otherwise — module __getattr__ below (PEP 562), so every `config.CHAT_MODEL`
#   in the app follows the file without a restart. The chat model is the
#   one of the node's MODE (2026-11-25): `chat_small` in embed mode,
#   `chat_large` in chat mode (`chat_model_for`).
ENV_TRANSLATE_MODEL = os.getenv("TRANSLATE_MODEL", "")
# The GPU probe (app/engines/gpu_probe.py, the `gpu-probe` service): the System
# page's GPU panel asks it for each card's memory and every process's
# share. Unset, the panel says so and nothing else changes.
GPU_PROBE_URL = os.getenv("GPU_PROBE_URL", "").rstrip("/")
# NO DEFAULT ENCODER (operator, 2026-09-18): "A default embedder is wrong,
# remove EMBED_URL. A collection that does not specify an embedder is a non
# compliant collection." A collection names its own in its file's
# [encoder]; one that does not is refused (app/engines/collections.py). EMBED_URL,
# EMBED_MODEL, EMBED_API, EMBED_DTYPE, EMBED_CTX and platform.toml's
# [encoder_defaults.<plugin>] are gone with it. Still none at RUN time: the
# default encoder (operator, 2026-11-29: "Nemotron is the default embedder
# now") is a creation default, written into the Codex and the file by
# `hold collection new` (app/hold/default_space.py, 02 §2.4).
ENV_CHAT_MODEL = os.getenv("CHAT_MODEL", "qwen3.6-35b-a3b:latest")
_MODELS_SEEN: tuple = (None, None)     # ((path, sha256 of its bytes), ModelsConfig)


def _file_models():
    """platform.toml's `[models]`, re-read only when the file changed (its
    content, `platform_config.identity`): a translation reads TRANSLATE_MODEL several times a call.
    A file that does not load gives no override — the environment's models,
    never a failed chat."""
    global _MODELS_SEEN
    from . import platform_config
    try:
        key = platform_config.identity(platform_config.platform_path())
    except OSError:
        return None
    if _MODELS_SEEN[0] != key:
        try:
            models = platform_config.load().models
        except Exception:   # noqa: BLE001 — a broken file is said by the System page, not by chat
            models = None
        _MODELS_SEEN = (key, models)
    return _MODELS_SEEN[1]


def image_to_text_model() -> str | None:
    """`[models] image_to_text` (added 2026-11-29): the model that says in
    words what a picture shows, or None — no picture is described here, and
    no chat model stands in for it. Read on every call, no restart."""
    m = _file_models()
    return (getattr(m, "image_to_text", None) or None) if m is not None else None


def speaker_model() -> str | None:
    """`[models] speaker` (added 2026-12-09): the speaker encoder speaker
    recognition embeds with (app/ask/speaker.py), or None — speaker recognition
    is off. Read on every call, no restart."""
    m = _file_models()
    return (getattr(m, "speaker", None) or None) if m is not None else None


def chat_model_for(mode: str) -> str:
    """The chat model of one of the node's two modes (app/store/node_mode.py;
    operator, 2026-11-25: "The current chat model setting becomes 2 chat
    settings, large one and a small one"): `[models] chat_large` in chat
    mode, `chat_small` in embed mode; each unset reads `[models] chat`, the
    one setting there was, then the environment's CHAT_MODEL."""
    m = _file_models()
    chosen = None
    if m is not None:
        # custom mode (app/store/node_mode.py): `[models] chat`, the one setting
        # there was — "what we have now plus the selection of the chat model"
        own = {"query": "chat_large", "chat": "chat_large", "embed": "chat_small"}.get(mode)
        chosen = (getattr(m, own, None) if own else None) or m.chat
    return chosen or ENV_CHAT_MODEL


def _node_mode() -> str:
    try:
        from . import node_mode
        return node_mode.current()
    except Exception:   # noqa: BLE001 — a chat is never failed by a mode it cannot read
        return "custom"


def __getattr__(name: str):
    if name == "CHAT_MODEL":
        # the model of the mode the node is in, on every read: a switch
        # reaches every reader (chat, the keeper, the question card) by itself
        return chat_model_for(_node_mode())
    if name == "TRANSLATE_MODEL":
        m = _file_models()
        return (m.translate if m else None) or ENV_TRANSLATE_MODEL
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


RERANK_URL = os.getenv("RERANK_URL", "")  # optional TEI-style /rerank endpoint; empty = disabled

CHUNK_TOKENS = int(os.getenv("CHUNK_TOKENS", "1000"))
CHUNK_OVERLAP = int(os.getenv("CHUNK_OVERLAP", "120"))
# Default 1 on purpose: llama-server corrupts long sequences when one
# /v1/embeddings request carries multiple texts (verified live 2026-08-17;
# deterministic per batch shape, and its prompt cache can replay the corrupted
# result for later single-text requests). Raise only for backends verified to
# batch correctly. Parallel single-text requests are safe — use
# EMBED_CONCURRENCY for throughput instead.
EMBED_BATCH = int(os.getenv("EMBED_BATCH", "1"))
EMBED_CONCURRENCY = int(os.getenv("EMBED_CONCURRENCY", "1"))  # parallel embed requests in flight
# How many chunks of ONE document are embedded before its vectors are
# written. A document is the unit of work but NOT a bounded amount of it:
# gutenberg 4656 chunks into 5,335 pieces, which is 5.3 h at this endpoint's
# measured 3.6 s/chunk. Writing only at the end meant every restart in that
# window discarded the lot (observed live). Smaller = less work at risk per
# restart and a tighter SIGTERM; larger = fewer Lance fragments to compact.
# Documents below this size are written in one go exactly as before.
EMBED_SLICE_CHUNKS = int(os.getenv("EMBED_SLICE_CHUNKS", "64"))
# Behavioral backend gate (app/verify/backend_gate.py): before writing any
# vectors the worker verifies the endpoint still reproduces its recorded
# probe baseline — the check the weak (name-derived) model hash cannot do.
# "off" disables it; there is deliberately no per-collection toggle.
BACKEND_GATE = os.getenv("BACKEND_GATE", "on")

# Bump these to force selective reprocessing of the corresponding stage.
CHUNK_VERSION = int(os.getenv("CHUNK_VERSION", "1"))
FTS_VERSION = int(os.getenv("FTS_VERSION", "1"))
EMBED_VERSION = int(os.getenv("EMBED_VERSION", "1"))
# Bump when text-cleaning logic (pg_text.read_clean and friends) changes in a
# way that alters chunk content — part of space_id (see app/engines/spaces.py).
CLEANING_VERSION = int(os.getenv("CLEANING_VERSION", "1"))
# Bump to force re-tagging of doc_keys (app/engines/entities.py) independent of FTS_VERSION.
ENTITY_VERSION = int(os.getenv("ENTITY_VERSION", "1"))
# Bump to force re-acquisition of already-fetched files (app/acquire/).
FETCH_VERSION = int(os.getenv("FETCH_VERSION", "1"))

# Federation (P0.5): per-collection candidate budget applied ahead of the
# cross-collection RRF fuse + optional rerank, only when >1 collection
# participates (architecture-v2.md §13: "per-collection candidate budgets
# and rerank-on-demand" are the named lever against rerank cost at
# federation scale). A single participating collection is unbounded by this
# and uses the existing max(k*4,40) rerank-input cutoff, unchanged — the
# default mirrors that same floor so it reads as "the same per-query
# candidate volume, now applied per collection."
FEDERATION_CANDIDATE_BUDGET = int(os.getenv("FEDERATION_CANDIDATE_BUDGET", "40"))

# Global reference-lookup store (HGNC, ClinVar-mini, ...) — one file shared
# across all collections, since these are standalone lookup layers, not
# corpus-specific (architecture-v2.md §4, §9). REFS_SRC_DIR is unset by
# default: sync is a no-op until an operator points it at TSV fixtures/dumps,
# so no new required volume mount.
#: an explicit refs.db (REFS_DB_PATH, or a test's own); None = beside
#: DATA_DIR, resolved by `refs_db_path()` at CALL time. A path derived here
#: froze the import-time DATA_DIR: a test that moved DATA_DIR still created
#: the real /data/refs.db (2026-10-08)
_refs_db_env = os.getenv("REFS_DB_PATH")
REFS_DB_PATH: Path | None = Path(_refs_db_env) if _refs_db_env else None


def refs_db_path() -> Path:
    return REFS_DB_PATH if REFS_DB_PATH is not None else DATA_DIR / "refs.db"


_refs_src_dir = os.getenv("REFS_SRC_DIR")
REFS_SRC_DIR = Path(_refs_src_dir) if _refs_src_dir else None

# Node signing key for vector bundles (app/bundles/). PATH ONLY — CLAUDE.md
# invariant 8 and architecture-v2.md §14 both say the node key's *location* is
# Tier-1 config and the key material itself never appears in an env value, a
# config value, a log, or an error message. There is deliberately no NODE_KEY
# env var and no node_key TOML field; if you find yourself adding one, don't.
# Unset = this node cannot export bundles (import needs only public keys).
_node_key_path = os.getenv("NODE_KEY_PATH")
NODE_KEY_PATH = Path(_node_key_path) if _node_key_path else None
# The PUBLIC half, for a process that recognises this node's signatures and
# makes none — the web (app/store/identity.py; operator, 2026-09-29). Trusted, so
# kept beside the private key, read-only; never in state/ or CONFIG_DIR.
_node_public_key_path = os.getenv("NODE_PUBLIC_KEY_PATH")
NODE_PUBLIC_KEY_PATH = Path(_node_public_key_path) if _node_public_key_path else None

# Single admin token gating librarian (/admin) routes (architecture-v2.md
# §14: "authenticated /admin API, strictly separate from the OpenAI-
# compatible query endpoint"). Tier 1 identity. Unset = admin routes refuse
# everything — fail closed, never a default-open backdoor.
#
# Two ways to supply it, and ADMIN_TOKEN_FILE (a PATH) wins: invariant 8
# wants secrets referenced by filesystem path, never carried as a value that
# `docker inspect`, a compose dump or a transcript can expose — the token
# leaked that way once on the reference deployment. ADMIN_TOKEN (the value
# itself) stays supported for existing deployments. The material is read
# once here and never logged; a set-but-unreadable file is a startup error
# naming the path, not a silently disabled admin.
def _resolve_admin_token(env) -> str:
    path = env.get("ADMIN_TOKEN_FILE")
    if path:
        try:
            return Path(path).read_text(encoding="utf-8").strip()
        except OSError as e:
            raise RuntimeError(
                f"ADMIN_TOKEN_FILE is set but unreadable: {path} "
                f"({type(e).__name__})") from None
    return env.get("ADMIN_TOKEN", "")


ADMIN_TOKEN = _resolve_admin_token(os.environ)


# The token LocalAGI's routes require (07 §7.4) — its own, never the admin
# token's power: an agent that can write its memory cannot pause the node.
# A PATH only (invariant 8): unlike ADMIN_TOKEN there is no deployment that
# predates it, so no value-in-the-environment form is accepted. Unset, the
# routes answer 401.
def _resolve_deposit_token(env) -> str:
    path = env.get("DEPOSIT_TOKEN_FILE")
    if not path:
        return ""
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except OSError as e:
        raise RuntimeError(f"DEPOSIT_TOKEN_FILE is set but unreadable: {path} "
                           f"({type(e).__name__})") from None


DEPOSIT_TOKEN = _resolve_deposit_token(os.environ)

# The SSH key a deposit collection's `.git` sources are cloned with (06
# §6.7): a PATH (invariant 8), handed to ssh as `-i`, never read here.
GIT_PRIVATE_KEY_FILE = os.environ.get("GIT_PRIVATE_KEY_FILE") or None

PORT = int(os.getenv("PORT", "8742"))
WORKER_IDLE_SLEEP = float(os.getenv("WORKER_IDLE_SLEEP", "5"))
# Per-collection time budget per worker round (seconds). Cheap stages (a
# pubmed rdf parse is ~0.1s) process many documents per round; an expensive
# stage (a 60s embed) still runs exactly once — fairness bounded by time,
# not by document count.
WORKER_ROUND_BUDGET_S = float(os.getenv("WORKER_ROUND_BUDGET_S", "10"))
# How long one parallel-embed call keeps REFILLING its worker window before
# draining and returning to the round loop. Long enough that the window is
# full almost all the time (a document is minutes), short enough that stop
# / state changes are honored within a reasonable delay.
EMBED_STREAM_S = float(os.getenv("EMBED_STREAM_S", "120"))
# The parallel embed stage reads what the next EMBED_BATCH_DOCS candidates
# already hold in ONE read, and commits the ones it embeds in ONE Lance
# commit (at that many, or after EMBED_COMMIT_S). Measured per pubmed
# document (2026-09-15): the read 503 ms, the commit 37 ms, the encoder
# 32 ms; a commit of 64 or 256 documents cost 9-34 ms in all, and each
# one-document commit left a fragment that every later read scans.
EMBED_BATCH_DOCS = int(os.getenv("EMBED_BATCH_DOCS", "128"))
#: the widest candidate read of an embed stream crossing documents cut to
#: nothing (docs/notes/settle-empty-ahead.md): a read three quarters empty
#: doubles the next, up to this; any other read is a group again
EMBED_SETTLE_READ_MAX = int(os.getenv("EMBED_SETTLE_READ_MAX", "4096"))
EMBED_COMMIT_S = float(os.getenv("EMBED_COMMIT_S", "10"))
# Ask each origin what it has new (a fetch started): at worker startup, then
# every N minutes while running (0 = only at startup / manual rescan).
DISCOVER_INTERVAL_MIN = int(os.getenv("DISCOVER_INTERVAL_MIN", "360"))
# THE CYCLE OF A MADE COLLECTION — the fetch from its source and the whole
# corpus walk — is the collection's own `[fetch] refresh` (weekly | monthly |
# off), its plugin's template's where its file states none: weekly for the
# legal plugins, monthly for the rest (operator, 2026-12-22: "Run these scans
# monthly, not every 6 hours"; "Weekly for legal, monthly for the rest. The
# update frequency from source can be set by each peer, or not be set at all
# relying on the p2p seeding"; app/acquire/fetch_settings.py `refresh_of`).
# EUR-Lex's no-change walk of 933,268 units took 827 s inside the worker and
# its embed stream fell from 7-30 to 1-5 chunks/s while it ran, every 6 h.
# This override is for a test or a bench only: unset, each collection's own;
# N > 0, every collection's cycle is N minutes; 0, every discovery walks.
_scan_override = os.getenv("SCAN_INTERVAL_MIN", "").strip()
SCAN_INTERVAL_MIN: int | None = int(_scan_override) if _scan_override else None
# Per-collection pipeline threads: each collection's rdf/fts stages run on
# their own thread (one per collection — never two writers on one tantivy
# index), while the main loop keeps embed (GPU-serial across collections by
# doctrine), genesis, bundles and control. 0 = legacy single-thread rounds.
WORKER_PIPELINE_THREADS = int(os.getenv("WORKER_PIPELINE_THREADS", "1"))
# Fair share across collections (app/engines/sched.py, docs/notes/scheduling.md §10): the
# encoder rotation is deficit round-robin over the collections that actually
# have work, instead of a fixed budget per collection in list order. 0 =
# the previous behaviour, kept as an escape hatch while this is young.
SCHED_FAIR_SHARE = int(os.getenv("SCHED_FAIR_SHARE", "1"))
# The base quantum — the fair share itself. A flow's slot is never smaller
# than its own minimum efficient unit, which is MEASURED, not set here.
SCHED_QUANTUM_S = float(os.getenv("SCHED_QUANTUM_S", str(WORKER_ROUND_BUDGET_S)))
# ...and never larger than this, however expensive that collection's units
# turn out to be. An oversized unit is a unit to fix (it shows up as an
# overrun), not a reason to hand one collection the resource for minutes.
SCHED_FLOOR_CAP_S = float(os.getenv("SCHED_FLOOR_CAP_S", "60"))
# How long a batch should LAST (app/node/sizing.py). The counts below are the
# starting point; once a collection's real cost per document is measured,
# the batch is sized to hit this instead — the same setting then buys the
# same thing on a 400-word abstract and a 300-page book. A unit's duration
# is also the granularity at which a resource can be handed back, so this
# is what bounds B2/B3 in docs/notes/scheduling.md §10.
BATCH_TARGET_S = float(os.getenv("BATCH_TARGET_S", "3"))
# What bounds a unit when the batch's FIXED cost already exceeds the target
# (app/node/sizing.py): shrinking cannot buy the target back, so the batch grows to
# amortise the fixed cost instead — up to here, which is what SIGTERM and a
# slot hand-back then wait for. Measured on the node 2026-09-22: a fixed cost
# of 2.7 s (rdf) and 4.5 s (fts) against a 3 s target.
BATCH_CEILING_S = float(os.getenv("BATCH_CEILING_S", "12"))
# The re-index probe is a WINDOW over rowids, not a batch: its cost depends
# on how many rows the window happens to hold. Measured live at 498 ms
# (pubmed) for a fixed 200k window; the width is now adjusted to hit this.
REINDEX_PROBE_TARGET_S = float(os.getenv("REINDEX_PROBE_TARGET_S", "0.1"))
# The embed backfill walks the same kind of windows (worker_embed._cursor_page),
# and one CALL stops after this much walking even if the sweep is not
# finished — the next call carries on from the cursor. Measured live
# before it existed: 105-153 s per call on pubmed, for nothing found.
BACKFILL_WALK_BUDGET_S = float(os.getenv("BACKFILL_WALK_BUDGET_S", "1.0"))
# How long an embed stream trusts its last read of the node's mode before it
# reads node.sqlite again (worker._embedding_stands_down). The stream asks
# before every document it submits; each read opened node.sqlite and ran its
# schema (6 statements): wikidata's stream spent 4 of 10 py-spy samples there
# (München, 2026-12-24 04:41Z). A pause or acquire-only set meanwhile is seen
# within this long, and the main loop's own flags at once.
STANDS_DOWN_READ_S = float(os.getenv("STANDS_DOWN_READ_S", "1.0"))
#: the worker's PUBLISHER (app/node/worker.py `_publisher`; 07 §7.8 "all p2p"):
#: how often it looks for finished led parts to bundle and announce, and
#: how long one pass may run before it yields (resumable: the next pass
#: re-derives what is open and unclaimed)
PUBLISH_BEAT_S = float(os.getenv("PUBLISH_BEAT_S", "300"))
PUBLISH_BUDGET_S = float(os.getenv("PUBLISH_BUDGET_S", "600"))
#: the worker's UPDATE KEEPER (app/node/worker.py `_update_keeper`; app/hold/update.py;
#: operator 2026-11-17, "Monthly full dumps at night"): it runs a collection's
#: update by cadence only AT NIGHT — while the node profile in force is one
#: of UPDATE_PROFILES (platform.toml `[schedule]`, node_profile.py), or, on
#: a node that declares no profile, inside UPDATE_HOURS (local time, the
#: `[bandwidth] schedule` window grammar) — and each step only where the
#: node's mode and profile run what it does (`node_state.runs`). How often
#: it looks; how soon it asks again after a pass that waits (the origin's
#: run, the node's embedding; at most hourly for the origin); how long a
#: stopped pass may take to end its unit.
UPDATE_KEEPER = os.getenv("UPDATE_KEEPER", "1") not in ("0", "false", "off")
UPDATE_PROFILES = tuple(p.strip() for p in os.getenv("UPDATE_PROFILES", "night").split(",") if p.strip())
UPDATE_HOURS = os.getenv("UPDATE_HOURS", "00:00-06:00")
UPDATE_BEAT_S = float(os.getenv("UPDATE_BEAT_S", "300"))
UPDATE_RECHECK_S = float(os.getenv("UPDATE_RECHECK_S", "3600"))
UPDATE_STOP_GRACE_S = float(os.getenv("UPDATE_STOP_GRACE_S", "300"))
# how long the update keeper waits for room for its child in the worker's
# budget (parallel.reserve) before it asks again after UPDATE_RECHECK_S
UPDATE_ROOM_WAIT_S = float(os.getenv("UPDATE_ROOM_WAIT_S", "600"))
#: parts whose figures containers a records build writes at once (app/pack/build.py
#: `figure_writers`; München, 2026-12-24, the Louvre's update: one at a time, latency-bound)
FIGURE_WRITERS = int(os.getenv("FIGURE_WRITERS", "2"))
#: what the fast cache keeps free above the plates' floor before a figures spool is
#: kept there (app/pack/plate_cache.py `spool_dir`): two writers' parts, ~16 GB each on the Met
FIGURE_SPOOL_RESERVE_GIB = float(os.getenv("FIGURE_SPOOL_RESERVE_GIB", "40"))
#: how often the text-load selection is read again (app/engines/text_load.py):
#: the longest a switch between the text-only and the figures load waits
TEXT_LOAD_LOOK_S = float(os.getenv("TEXT_LOAD_LOOK_S", "30"))

# ---- the figures keeper (app/node/worker_figures.py; docs/notes/figures-embed-stage.md)
# THE WORKER EMBEDS A COLLECTION'S IMAGES as it embeds its text (operator,
# 2026-12-24), one collection at a time, in a process of its own (`hold
# figures embed`). How often it looks for a snapshot whose images no whole pass
# embedded; how soon it asks again after a pass deferred (the encoder busy or
# unreachable) or refused by a rule (a run not validated, a licence); how long
# a stopped pass may take to end its request; what a pass is admitted at in
# the worker's memory budget before one was measured, and how long it waits
# for that room. Every one configurable (operator, 2026-12-23: "make any hard
# coded timing configurable").
FIGURES_KEEPER = os.getenv("FIGURES_KEEPER", "1") not in ("0", "false", "off")
FIGURES_BEAT_S = float(os.getenv("FIGURES_BEAT_S", "600"))
FIGURES_DEFER_S = float(os.getenv("FIGURES_DEFER_S", "300"))
FIGURES_RULE_RECHECK_S = float(os.getenv("FIGURES_RULE_RECHECK_S", "3600"))
FIGURES_STOP_GRACE_S = float(os.getenv("FIGURES_STOP_GRACE_S", "120"))
FIGURES_CHILD_GUESS_BYTES = int(float(os.getenv("FIGURES_CHILD_GUESS_GIB", "2")) * 2 ** 30)
FIGURES_ROOM_WAIT_S = float(os.getenv("FIGURES_ROOM_WAIT_S", "60"))

# ---- model work by priority (app/rage/dispatch.py; docs/notes/scheduling.md §12)
# How long a reading of the node's interactive claim is reused in-process.
GATE_POLL_S = float(os.getenv("GATE_POLL_S", "0.1"))
# The claim's lifetime, refreshed at half of it while an interactive call
# runs; it only matters if the web process dies holding one.
INTERACTIVE_CLAIM_TTL_S = float(os.getenv("INTERACTIVE_CLAIM_TTL_S", "5"))
# The GPU governor (app/engines/gpu_governor.py): the card's frequency directory as
# mounted in its container, how often it reads the claim, how often it says
# it is alive, and when the System tab stops believing it.
GOVERNOR_FREQ_DIR = os.getenv("GOVERNOR_FREQ_DIR", "/gpufreq")
GOVERNOR_POLL_S = float(os.getenv("GOVERNOR_POLL_S", "0.25"))
GOVERNOR_HEARTBEAT_S = float(os.getenv("GOVERNOR_HEARTBEAT_S", "5"))
GOVERNOR_STALE_S = float(os.getenv("GOVERNOR_STALE_S", "30"))
# ...and the card's hwmon, bound writable for the profile's power limit
# (app/engines/gpu_level.py): the card's `device/hwmon/` (hwmonN inside, N changing
# across boots) or a hwmonN itself. Absent, the read-only one under
# GOVERNOR_DRM_DIR is used and the level falls back to `max_freq`.
GOVERNOR_HWMON_DIR = os.getenv("GOVERNOR_HWMON_DIR", "/gpuhwmon")
# ...and the card's history it keeps (fan, temperatures, power, clock): one
# sample every 10 s, a week of them (3.6 MB, flat once pruning starts;
# measured 2026-09-19), found under this /sys/class/drm.
GOVERNOR_DRM_DIR = os.getenv("GOVERNOR_DRM_DIR", "/sys/class/drm")
GOVERNOR_SAMPLE_S = float(os.getenv("GOVERNOR_SAMPLE_S", "10"))
GOVERNOR_HISTORY_DAYS = float(os.getenv("GOVERNOR_HISTORY_DAYS", "7"))
# Interactive endpoints are unbounded unless named here, `url=n,url=n`:
# bounding one is what makes the ladder order it (chat before translation
# on one CHAT_URL), and nothing measured yet says any of them contend.
GATE_CAPACITY = os.getenv("GATE_CAPACITY", "")
# The operator's rule: a plugin keeps at most this many batches (documents)
# submitted to its encoder's gate, and prepares one more meanwhile, so a
# returned batch is replaced at once.
EMBED_PLUGIN_SLOTS = int(os.getenv("EMBED_PLUGIN_SLOTS", "2"))
# 1: one embed producer thread per collection feeds the gates (§12).
# 0: the main loop's encoder rotation, as before — the rollback.
WORKER_EMBED_PRODUCERS = int(os.getenv("WORKER_EMBED_PRODUCERS", "1"))
# The feeders outrank indexing and parsing (operator, 2026-09-19): pipeline,
# acquisition and discovery threads lower themselves by this much; the
# producers and the main loop stay at 0; the parse pool and the index
# maintainer are at 10.
BACKGROUND_NICE = int(os.getenv("BACKGROUND_NICE", "5"))
# The phase controller's low watermark (worker_embed._archive_yields): when fewer
# than this many documents are waiting for a vector AND fts has work ready,
# fts takes the collection's thread ahead of an archive pass. Feeding the
# encoder is never wasted — genesis imports vectors only for fts_done
# documents, so fts is the archive's upstream too. 0 disables the rule.
PHASE_EMBED_LOW = int(os.getenv("PHASE_EMBED_LOW", "500"))
MAX_RETRIES = int(os.getenv("MAX_RETRIES", "3"))

# How many documents one fts round commits through a single tantivy writer.
# A writer costs a 64 MB allocation, a commit and a merge wait REGARDLESS of
# how much was written, so paying that once per document is the dominant cost
# on a corpus of small documents. Two caps, because collections differ by
# orders of magnitude: pubmed abstracts are 1-2 chunks and hit the document
# cap, while one genome contig is ~6,700 chunks and hits the chunk cap after
# three. The chunk cap is the memory guard — a batch holds its chunks in
# memory until the commit.
FTS_BATCH_DOCS = int(os.getenv("FTS_BATCH_DOCS", "200"))
FTS_BATCH_CHUNKS = int(os.getenv("FTS_BATCH_CHUNKS", "20000"))
# The text-index stage's LOOK-AHEAD (app/node/lookahead.py): on a pipeline thread
# with a parse pool, the next batches are parsed while this one's index
# commit, marks and tags are written, and as each rdf commit makes their rows
# pending. 0 restores parse-then-write, one after the other, without a
# redeploy.
FTS_OVERLAP = int(os.getenv("FTS_OVERLAP", "1"))

# How many documents one rdf round handles inside a single transaction.
# Profiled on pubmed (33M rows): 95% of a warm rdf step was SQLite — the
# UPDATE on the wide documents table plus the catalog_fts FTS5 delete/insert,
# committed per document. Parsing was 0.8 ms. One transaction per batch
# writes each dirty page to the WAL once per batch instead of once per
# document, and FTS5 buffers its index writes within a transaction. (That
# FTS5 catalog is gone since 2026-09-19; the batch now commits its entries
# to the catalog index, app/store/catalog.py, once per batch.)
RDF_BATCH_DOCS = int(os.getenv("RDF_BATCH_DOCS", "200"))

# Local (corpus-resident) genesis archives read a whole parquet shard —
# ~437 MB, ~10 s — to import the documents in it that became embed-eligible
# since the last read. While rdf/fts still have work on the same thread, a
# shard is read only once it holds at least GENESIS_MIN_CANDIDATES such
# documents, or once its oldest one has waited GENESIS_MAX_WAIT_SEC — so the
# read is amortised over a batch instead of paid per fts commit, and no
# document waits longer than the cap for its free vectors. Once rdf/fts are
# exhausted every candidate is taken immediately.
GENESIS_MIN_CANDIDATES = int(os.getenv("GENESIS_MIN_CANDIDATES", "1000"))
GENESIS_MAX_WAIT_SEC = int(os.getenv("GENESIS_MAX_WAIT_SEC", "600"))
# Amendment 38 — remote archives are fetched like a corpus. Shards on disk
# that are not yet FINAL (fetched, or applied but still revisited as their
# documents clear fts) are bounded by this many bytes; one MedCPT shard is
# ~3.0 GB, so the default keeps a handful — the active shard and the next.
GENESIS_CACHE_BYTES = int(os.getenv("GENESIS_CACHE_BYTES", str(24 * 1024 ** 3)))
# a revisit pass that imports nothing doubles that shard's wait, up to this
GENESIS_PASS_BACKOFF_MAX_SEC = int(os.getenv("GENESIS_PASS_BACKOFF_MAX_SEC", "21600"))
# a remote shard's apply pass runs on the collection's own thread, beside its
# rdf/fts: it is cut after this many seconds (committing what it has) and
# resumes after an equal share for indexing — 1M documents per shard would
# otherwise hold indexing for hours (observed: ~150 docs/s on pubmed)
GENESIS_PASS_BUDGET_S = int(os.getenv("GENESIS_PASS_BUDGET_S", "300"))
LLM_TIMEOUT = float(os.getenv("LLM_TIMEOUT", "300"))
# How long Ollama keeps the chat model loaded after each call. Its default
# is 5 minutes, and searches come less often than that: nearly every
# gutenberg search reloaded qwen3:8b (6.4 GB) before translating its query,
# ~19 s of a 24 s search (2026-09-15; the warm call is 1–6 s).
LLM_KEEP_ALIVE = os.getenv("LLM_KEEP_ALIVE", "30m")
# (TRANSLATE_MAX_LANGS is gone: a search goes out in EVERY language its
# text indexes hold — app/ask/language_plan.py, operator 2026-09-18.)

# The PARSE POOL (app/engines/parallel.py): fetch/parse/chunk per document is pure
# Python and every collection's pipeline thread shares ONE interpreter
# lock — measured on the reference node as one thread at 87 % and eleven
# idle cores. Batches are cut into sub-batches for this many low-priority
# child processes; 1 = in-process, serial (tests, small nodes).
def available_cpus(cgroup: str = "/sys/fs/cgroup") -> int:
    """The CPUs this process may actually use: its affinity, and the cgroup
    CPU QUOTA where one is set — `cpu.max` (v2) or `cpu.cfs_quota_us` /
    `cpu.cfs_period_us` (v1), rounded up. `os.cpu_count()` sees the HOST: a
    container capped at 4 of 12 cores read 12 and ran 11 parse children in 4
    cores' time, the batches overran the pool's timeout and were re-done
    serially (wikipedia-v8's records build, München's profile 2026-10-24).
    The standard container answer: what the JVM, Go (automaxprocs) and .NET
    read; Python's own `os.process_cpu_count()` (3.13) has affinity only."""
    try:
        n = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        n = os.cpu_count() or 1
    quota = None
    try:
        with open(f"{cgroup}/cpu.max", encoding="ascii") as f:
            q, period = f.read().split()[:2]
        if q != "max":
            quota = int(q) / int(period)
    except (OSError, ValueError):
        try:
            with open(f"{cgroup}/cpu/cpu.cfs_quota_us", encoding="ascii") as f:
                q = int(f.read().strip())
            with open(f"{cgroup}/cpu/cpu.cfs_period_us", encoding="ascii") as f:
                period = int(f.read().strip())
            if q > 0 and period > 0:
                quota = q / period
        except (OSError, ValueError):
            pass
    if quota is not None:
        n = min(n, max(1, -(-int(quota * 1000) // 1000)))
    return max(1, n)


PARSE_PROCESSES = int(os.getenv("PARSE_PROCESSES", str(max(1, available_cpus() - 1))))


def build_parse_processes() -> int:
    """The records build's pool: the WHOLE quota, unless PARSE_PROCESSES is
    set. Its parent only feeds and writes, while the worker's runs the round
    loop and the API, which is why the worker keeps quota − 1. Measured on
    wikipedia-v8's en/2M, first 250,000 records (München, 2026-10-25, every
    part byte-identical): on a 4-cpu quota, 4 children took 543.8 s wall
    against 629.5 s for 3 (1.16×), at 0.00730 against 0.00710 cpu-s a
    record (+3 %), 336 % mean utilisation, and no fallback."""
    return int(os.environ["PARSE_PROCESSES"]) if os.getenv("PARSE_PROCESSES") else max(1, available_cpus())


#: whether `hold records build` widens the pool to `build_parse_processes()`
#: (the test suite turns it off: it pins PARSE_PROCESSES to 1)
BUILD_WHOLE_QUOTA = True
# a child is replaced after this many sub-batches: its plugin caches (row
# groups, streams) grow with what it has parsed — measured +4 GB across
# eleven children in fifteen minutes — and a fresh child starts small
PARSE_TASKS_PER_CHILD = int(os.getenv("PARSE_TASKS_PER_CHILD", "500"))
# How long a batch may wait for the pool before the caller computes it
# in-process instead. The pool is an OPTIMISATION: a pipeline thread that
# blocks on it forever stops a collection dead and cannot honour SIGTERM —
# observed live 2026-08-28, pubmed's thread parked in the executor with no
# children left alive. Generous (a child may be building a container pack),
# but finite.
PARSE_TIMEOUT_S = float(os.getenv("PARSE_TIMEOUT_S", "120"))
# Consecutive pool failures after which this process stops using children
# for PARSE_RETRY_S, computing in-process meanwhile (a heavy document is
# deferred, never parsed in the main process). Then the pool is tried again
# on probation: one more failure and it is off for twice as long, up to
# PARSE_RETRY_MAX_S; an answered batch clears it (app/engines/parallel.py). Until
# 2026-11-21 it was off until the next restart, and EUR-Lex5's text index
# crawled on one core (0.7 -> 73 ms/doc, P2 of the review).
PARSE_MAX_FAILURES = int(os.getenv("PARSE_MAX_FAILURES", "3"))
PARSE_RETRY_S = float(os.getenv("PARSE_RETRY_S", "300"))
PARSE_RETRY_MAX_S = float(os.getenv("PARSE_RETRY_MAX_S", "3600"))
# An idle parse pool is RELEASED after this many seconds with no caller
# inside it (app/parallel.release_idle): its children hold the plugin caches
# they grew while parsing — measured 10.8 GiB in 12 children, resident 26-42
# min after the quiet profile stopped parsing and while the node was paused,
# and they would have stayed until 22:30 (München, 2026-10-28). The next
# parse starts a fresh pool. 0 keeps the pool for the process's life. loky's
# reusable executor does the same with its `timeout` (300 s by default).
PARSE_IDLE_RELEASE_S = float(os.getenv("PARSE_IDLE_RELEASE_S", "600"))
# THE READ CACHE's budget, in bytes, PER PROCESS (app/engines/backend.py `READ_CACHE`):
# ONE budget for every reader's decoded units — wikipedia's archive row
# groups, wikidata's pack lines, pubmed's and page-props' pack groups, the
# records' frames. They kept five budgets (256 + 256 + 64 + 64 + 64 = 704
# MiB a process), and a parse child serves several collections: eleven
# children at ~1.05 GB RssAnon each and the worker OOM-killed at its 24 GiB
# cap (München, 2026-11-07). 256 MiB is the largest budget one reader had,
# so a child working for one collection keeps the working set it had; the
# unit just read is always kept, whatever the budget. Read at import, so a
# spawned child takes it from the environment it inherits.
READ_CACHE_BYTES = int(os.getenv("READ_CACHE_BYTES", str(256 << 20)))
# THE FRAMES DECODED AT ONCE, in their decoded bytes, PER PROCESS
# (app/engines/backend.py `DECODE_GATE`): a records frame is decoded whole to read
# one record of it, ~173 MB for 1,000 wikidata records and twice that while
# its lines are split; 37 decoded at once killed the worker (2026-12-07,
# 00:26:42Z). One decode is always admitted, so a frame larger than this is
# decoded alone. 512 MiB: three such frames, against the worker's 24 GiB.
READ_DECODE_BYTES = int(os.getenv("READ_DECODE_BYTES", str(512 << 20)))
# THE VECTOR STORE'S CACHES, in bytes, BY ROLE (app/engines/embeddings.py
# `lance_session`): Lance's own Session — its index cache (scalar and vector
# index pages) and its metadata cache (manifests, file footers, deletion
# files). Each connection made its own at Lance's defaults, 6 GiB and 1 GiB —
# a collection, and each part of a split one (wikipedia's languages,
# wikidata's families) — and the metadata cache keeps a manifest PER VERSION
# opened, so it grew with every commit (measured 2026-11-08: through the
# embed stage's own write path, 380 → 1,665 MB RSS over 1,500 batches on
# three 100k-row tables; the worker OOM-killed at its 24 GiB cap every 3–6
# min, docs/notes/STATUS.md). A process that only READS grows too, by the
# versions it opens: 544 MiB after 1,200 versions written by another.
# - THE WORKER (`embeddings.use_worker_caches`, at its start): ONE Session
#   for the process, 1 GiB + 1 GiB — the metadata budget one table had, now
#   the whole process's; the index budget holds the book_id indexes the
#   stages read (pubmed's 40 M rows, estimated ~0.6 GB). Below the working
#   set it re-reads manifests and footers: +10 % a batch at 512 MiB on a
#   fixture of thousands of uncompacted fragments.
# - ANY OTHER PROCESS (a command's search): a Session per connection, as
#   before, at the library's index cache (6 GiB: wikipedia's 57 ms search
#   was measured on it) and a metadata cache of 256 MiB (a search 191.4 ms
#   against 190.5 ms unbounded at 32 MiB, interleaved, on a fixture of 1,200
#   versions).
# LANCE_INDEX_CACHE_BYTES / LANCE_METADATA_CACHE_BYTES, when set, replace
# the role's figure (the worker's and the web's for the process, the others'
# per connection). Read at import.
LANCE_INDEX_CACHE_BYTES = int(os.environ["LANCE_INDEX_CACHE_BYTES"]) \
    if os.getenv("LANCE_INDEX_CACHE_BYTES") else None
LANCE_METADATA_CACHE_BYTES = int(os.environ["LANCE_METADATA_CACHE_BYTES"]) \
    if os.getenv("LANCE_METADATA_CACHE_BYTES") else None
WORKER_LANCE_CACHE_BYTES = (1 << 30, 1 << 30)              # (index, metadata), the process's
# - THE WEB (`embeddings.use_web_caches`, at its start; operator, 2026-11-22:
#   the web's budget "should be less than 1GB", "ZFS cache is there for a
#   reason"): ONE Session for the process too, 128 MiB + 64 MiB. Measured
#   (München, the live image, 8 collections x 3 queries warm, MALLOC_ARENA_MAX
#   =2): 983 MiB anon with a Session per connection, 559 MiB with one, the
#   same speed.
WEB_LANCE_CACHE_BYTES = (128 << 20, 64 << 20)              # (index, metadata), the web process's
SEARCH_LANCE_CACHE_BYTES = (6 << 30, 256 << 20)            # (index, metadata), per connection

# The local VECTOR INDEX (app/store/vector_index.py; pack-format.md §5, appendix
# A). Without one every semantic query is a flat scan of the Lance table —
# measured 13 s on 15.8M rows. An IVF index is built once a collection's
# table holds at least this many rows, and refreshed (new rows folded in)
# by the worker off the GPU loop when enough unindexed rows accumulate.
VECTOR_INDEX_MIN_ROWS = int(os.getenv("VECTOR_INDEX_MIN_ROWS", "100000"))
# ivf_flat (a second copy of the vectors, best recall) | ivf_pq (compact
# codes + re-ranking; the right choice on the biggest tables)
VECTOR_INDEX_TYPE = os.getenv("VECTOR_INDEX_TYPE", "ivf_pq")
VECTOR_INDEX_NPROBES = int(os.getenv("VECTOR_INDEX_NPROBES", "30"))
VECTOR_INDEX_REFINE = int(os.getenv("VECTOR_INDEX_REFINE", "30"))
VECTOR_INDEX_REFRESH_ROWS = int(os.getenv("VECTOR_INDEX_REFRESH_ROWS", "50000"))
# ...and at least this fraction of the table: a refresh compacts and
# re-indexes, which cost 41 minutes on the 16.8M-row wikivec table (HDD)
# for 115k new rows — it must not run every 50k rows there
VECTOR_INDEX_REFRESH_FRACTION = float(os.getenv("VECTOR_INDEX_REFRESH_FRACTION", "0.02"))
# ...but never more than this many: an unindexed row is flat-scanned by EVERY
# query. The 2 % was set for the whole-table refresh (41 min, above); since
# 2026-10-23 a refresh is a delta that costs with its new rows alone (93 s
# for 591,591 on normattiva), so the fraction only delays it. Measured
# 2026-11-08 (München, vec_latency.py, 36 runs): wikipedia at 147.7M rows had
# 1,436,267 unindexed of a 2.95M threshold, search 1,095 ms unfiltered and
# 1,488 ms lang=en against 57 / 202 ms indexed, ~0.72 ms per 1k unindexed
# rows. At 500k: at most ~0.4 s, a ~80 s delta every few hours of embedding.
VECTOR_INDEX_REFRESH_MAX_ROWS = int(os.getenv("VECTOR_INDEX_REFRESH_MAX_ROWS", "500000"))
VECTOR_INDEX_REFRESH_S = int(os.getenv("VECTOR_INDEX_REFRESH_S", "1800"))
# A refresh writes a DELTA index over the new rows (app/store/vector_index.py
# `refresh`), and the deltas merge by size tiers (app/store/index_segments.py); this
# many segments (the base and its deltas) at most. Measured 2026-10-23: a
# query costs the same up to 5, +50 % at 9, +70 % at 13. 8 since 2026-12-01:
# held to 4, the tiers' merges are forced small and frequent (871.5M rows
# rewritten for 34.5M added, simulated), at 8 they fold 149.5M, 7 segments at
# most; the old rule merged every delta past 4, each merge rewriting every row
# since the base (wikidata: ~9 GB a merge, München).
VECTOR_INDEX_MAX_INDICES = int(os.getenv("VECTOR_INDEX_MAX_INDICES", "8"))
# The base is trained again once the rows its deltas hold reach this many
# times its own, less one (2: the table doubled since): every delta row sits
# in centroids trained on the base's rows (wikidata, 2026-12-01: 34.7M rows in
# the 512 partitions of a ~100k-row base, 2.9 s a query). 0 or 1: never.
VECTOR_INDEX_RETRAIN_GROWTH = float(os.getenv("VECTOR_INDEX_RETRAIN_GROWTH", "2"))
# IVF's k-means trains on `sample_rate` vectors a partition, as float32 (Lance:
# 256): 4096 partitions of 2048 dims are 8.6 GB at the default, in the worker
# (24 GB cap). The sample is held under this many bytes, never under 39 a
# partition (k-means' floor, FAISS's warning).
VECTOR_INDEX_TRAIN_BYTES = int(os.getenv("VECTOR_INDEX_TRAIN_BYTES", str(4 * 2**30)))
# The Lance calls that keep the index files they read open for the life of
# the process (`optimize_indices`, `compact_files`) run in a single-use child
# process, so the worker holds no merged-away, pruned index (app/store/lance_child.py;
# 2026-11-12: 4.5 GiB of deleted files pinned after six hours). 0 runs them
# in-process: the same commits, and the leak.
LANCE_CHILD = os.getenv("LANCE_CHILD", "1") not in ("0", "false", "no", "off")
# THE WEB GIVES BACK ITS FREED HEAP WHEN IDLE (app/engines/idle_trim.py): its timeout
# is desired state, platform.toml's `[web] idle_trim_s` (invariant 10), read
# by `idle_trim.timeout_s`, never an environment value.
#: a gate measures on its own load of the model, `<model>--gate`, and never
#: holds the shared one (operator, 2026-11-12: "gating a collection cannot
#: monopolize the GPU"; app/engines/gate_twin.py). Off only to measure without it.
GATE_TWIN = os.getenv("GATE_TWIN", "1") not in ("0", "false", "no", "off")
# How long Lance keeps SUPERSEDED versions of a vector table. This is not a
# tuning knob, it is a disk-usage decision, and the default was costing more
# than everything else on the pool: `optimize()` with no argument prunes
# versions older than SEVEN DAYS, and every archive flush (delete+add on 500
# book ids) makes a version. Measured 2026-08-28 on this node: wikivec held
# 522,650 versions = 177 GB of _versions beside 291 GB of live data, with
# 116 GB free on the pool.
#
# A derived vector store is rebuildable and nothing time-travels it, so the
# window only has to outlive a reader that is mid-query. Hours, not days.
VECTOR_INDEX_KEEP_VERSIONS_H = float(os.getenv("VECTOR_INDEX_KEEP_VERSIONS_H", "2"))
# Below this much free space, a vector-index refresh is SKIPPED rather than
# attempted. `optimize()` compacts before it prunes — it writes the new
# fragments first and deletes the old ones after — so on a nearly-full pool
# it makes things worse before (if ever) making them better. Measured on the
# reference node at 92% full: a wikivec compaction took free space from
# 116 GB down to 93 GB without releasing anything. Maintenance must never be
# the thing that fills the disk.
#: A small safety margin for the operation itself — NOT a judgement about
#: pool health. It used to be 150 GiB and it was the WHOLE test, which
#: deadlocked: below the floor nothing ran, so nothing was freed, so free
#: space never climbed back over it. A large absolute floor is that same
#: deadlock for every table at once, and a large floor applied to a SMALL
#: table is it in miniature — compacting a 100 MiB table needs about
#: 25 MiB, and refusing to do it because the pool is under 150 GiB free
#: forbids exactly the cheap reclamation that would help. What scales is
#: below.
VECTOR_INDEX_MIN_FREE_GB = float(os.getenv("VECTOR_INDEX_MIN_FREE_GB", "2"))

#: Below this much free space on the filesystem under a collection's vectors,
#: nothing writes vectors — embedding, archive and bundle imports defer and
#: say why (app/store/disk_guard.py; operator, 2026-10-18). The floor is the larger
#: of the two: an absolute one, and a share of the filesystem, because a ZFS
#: pool slows long before it is full. Maintenance is not gated by it: pruning
#: and compaction are what give space back (VECTOR_INDEX_MIN_FREE_GB above).
VECTORS_MIN_FREE_GB = float(os.getenv("VECTORS_MIN_FREE_GB", "32"))
VECTORS_MIN_FREE_FRACTION = float(os.getenv("VECTORS_MIN_FREE_FRACTION", "0.05"))

#: Free space a compaction of a table needs, as a fraction of that table.
#: Measured once: compacting a 291 GiB table took free space down by 23 GiB
#: before it released anything, about 8 %. 0.25 is that with margin.
VECTOR_INDEX_COMPACT_HEADROOM = float(os.getenv("VECTOR_INDEX_COMPACT_HEADROOM", "0.25"))

#: How often a collection drops its superseded Lance versions. Pruning is
#: cheap and frees space without needing headroom (vector_index.prune), so
#: this is a plain interval and NOT gated on free space or on the index
#: having work to do — the pair of those two conditions is what let one
#: table reach 13,657 versions and 267 GiB over 40 GiB of live data.
VECTOR_INDEX_PRUNE_S = int(os.getenv("VECTOR_INDEX_PRUNE_S", "3600"))
#: Small fragments that make a COMPACTION worth its cost. A stream of small
#: writes leaves about one per commit (wikipedia's archive import: ~1/s,
#: 2026-09-17), and every read and write pays for them — but compacting
#: that 155 GiB table cost 40–51 minutes of ~10 cores, so it must not run
#: for a handful. Separate from the version cleanup since the same day:
#: `Table.optimize()` welds the two together, `pylance` reaches them apart.
#: An IDLE table is compacted below this too (operator, 2026-11-14;
#: vector_index.idle_compact_due): no writer waits for it then.
VECTOR_INDEX_COMPACT_FRAGMENTS = int(os.getenv("VECTOR_INDEX_COMPACT_FRAGMENTS", "4000"))
#: Small fragments that make a LIGHT compaction due: the small fragments
#: alone merged (no deletions materialized, so no large fragment is
#: rewritten) and the book_id index's new rows indexed. Every delete-then-
#: insert and every held-chunks read scans each small fragment the book_id
#: index does not cover: wikipedia at 2,368 of them, 2.4–3.4 s per
#: 128-document read and a third of its pipeline thread in genesis's delete
#: (München, 2026-10-30). Measured on a bench: 2,000 small fragments, a
#: 128-id delete 0.36–0.66 s; merged (1.3 s for 100k rows), 0.011–0.022 s.
VECTOR_INDEX_LIGHT_COMPACT_FRAGMENTS = int(os.getenv("VECTOR_INDEX_LIGHT_COMPACT_FRAGMENTS", "256"))
#: How often the index maintainer asks each table for its small fragments,
#: apart from the index's own pass (VECTOR_INDEX_REFRESH_S, 30 minutes). Run
#: only inside that pass, the light compaction left wikipedia's table to drift
#: from 206 small fragments to 2,101 in half an hour — ~65 a minute from
#: genesis and embed commits — and held_chunks of 128 documents from 0.43 s
#: to 2.45 s, almost linearly (München, 2026-10-30, #107's AFTER). Asked every
#: minute, the 256 threshold is crossed every ~4 minutes and merged in 4–6 s.
VECTOR_INDEX_LIGHT_CHECK_S = float(os.getenv("VECTOR_INDEX_LIGHT_CHECK_S", "60"))
#: Rows a compaction aims to put in each fragment it writes (lance's own
#: default). Bounding the output is what keeps one pass from rewriting the
#: table into a shape the next pass has to undo.
VECTOR_INDEX_FRAGMENT_ROWS = int(os.getenv("VECTOR_INDEX_FRAGMENT_ROWS", "1048576"))
#: The catalog index's backfill (app/store/catalog.py), on the index maintainer's
#: turn: rowids per WINDOW (one bounded range of the documents b-tree, one
#: commit) and seconds per turn. Measured 2026-09-18 on the node: ~66,000
#: catalog rows/s into tantivy, so a 60 s turn covers ~4M documents and
#: pubmed's 40M take about ten turns.
CATALOG_BACKFILL_WINDOW = int(os.getenv("CATALOG_BACKFILL_WINDOW", "200000"))
CATALOG_BACKFILL_BUDGET_S = float(os.getenv("CATALOG_BACKFILL_BUDGET_S", "60"))

# ISO-639 code -> tantivy snowball stemmer language. Everything else uses the
# generic lowercase analyzer (still perfectly searchable, just unstemmed).
STEMMER_LANGS = {
    "en": "english", "fr": "french", "de": "german", "fi": "finnish",
    "nl": "dutch", "it": "italian", "es": "spanish", "pt": "portuguese",
    "sv": "swedish", "da": "danish", "hu": "hungarian", "el": "greek",
    "ru": "russian", "no": "norwegian", "ro": "romanian", "tr": "turkish",
    "ar": "arabic", "ta": "tamil",
}
# Languages stemmed by PyStemmer in our own code (app/format/stemming.py) instead
# of by tantivy's built-in filter.
#
# Greek must be here: tantivy compiles rust-stemmers 1.2.0 — the last
# release of a crate dormant since November 2019 — whose Greek algorithm
# PANICS on ordinary words. Verified with tantivy's API and none of our
# code in the path:
#     "παγαινετε"  -> PanicException: end byte index 18 is out of bounds
#                     of `παγαινετ`      (snowball_env.rs:249)
#     "πηγαινετε"  -> ok, stems to `πηγαινετ`
# The suffix removal shrinks the buffer to 16 bytes and a byte index
# computed against the original 18 is then reused. PyStemmer (libstemmer,
# released 2024-10-10) stems the same word without complaint and agrees
# with rust-stemmers everywhere rust-stemmers works.
#
# Adding a language here changes that group's index SCHEMA (it gains a
# body_stem field), so its index must be deleted and its documents
# re-indexed. That is why this is a short list rather than "all of them":
# migrating pubmed's 20M documents would cost weeks of CPU to fix a bug
# they do not have. The mechanism is general — the choice of who uses it
# is a cost decision, one language at a time.
PYSTEM_LANGS = {"el"}
# Languages whose scripts have no spaces: index as character bigrams.
CJK_LANGS = {"zh", "ja", "ko"}

def ensure_dirs():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    FTS_DIR.mkdir(parents=True, exist_ok=True)
    LANCE_DIR.mkdir(parents=True, exist_ok=True)


# THE PROCESSES' OWN LOG FILES (2026-11-21, O1 of the EUR-Lex review): the
# worker kept no log file, and Docker's log dies with its container — every
# deploy and the 01:56Z kernel panic erased the evidence of 2026-11-19/20.
# The worker's (written by its guard, its children's lines included) and the
# web's lines go to `<log_dir()>/worker.log` and `web.log` as well as to the
# container's log, rotated at LOG_FILE_BYTES with LOG_FILE_BACKUPS kept:
# at most (backups + 1) x bytes each, 384 MiB by default (app/store/log_file.py).
# LOG_FILE_BYTES=0 turns them off. Identity tier: this node's paths.
LOG_FILE_BYTES = int(os.getenv("LOG_FILE_BYTES", str(64 << 20)))
LOG_FILE_BACKUPS = int(os.getenv("LOG_FILE_BACKUPS", "5"))


def log_dir() -> Path:
    """`$LOG_DIR`, else `<DATA_DIR>/logs`: on the node's own data, a local
    filesystem (invariant 6). Read at CALL time, as `louise_root`."""
    value = os.getenv("LOG_DIR")
    return Path(value) if value else DATA_DIR / "logs"


def louise_root() -> Path:
    """`<LOUISE_ROOT>` — the ONE directory of 07 §7.8, whose
    `collections/<name>/` holds each Codex collection's SHARD, state, index
    and vector table.

    Here rather than in app/engines/collections.py because app/surfaces/louise.py needs the
    same answer and importing that module would pull the whole plugin
    registry onto the path of every CLI invocation. Read at CALL time: a
    module-level constant freezes the environment at import, which is the
    defect this replaces — `app/surfaces/louise.py` treated $LOUISE_ROOT as the
    collections directory ITSELF while app/engines/collections.py treated it as the
    PARENT, so the CLI listed a different directory from the one the worker
    serves, in every configuration.
    """
    value = os.getenv("LOUISE_ROOT")
    return Path(value) if value else DATA_DIR
