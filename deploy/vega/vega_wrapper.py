"""VeGa's wrapper: a LocalAI backend in front of a real one (docs/notes/vega.md).

LocalAI installs and launches it like any backend, as `vega-<backend>`:
`run.sh --addr 127.0.0.1:<port>`. It launches the REAL backend — LocalAI's own
install of it, the directory `vega.json` names — on a private loopback port,
as its child, and proxies gRPC to it. Two methods are intercepted:

- `LoadModel`: the ModelOptions exactly as LocalAI sent them, the weights
  hashed WHILE the backend loads them, and the run computed from what this
  process launched (app/vega/runs.py, loadopts.py: 09 §9.12), published to
  VeGa's receipts service.
- `Embedding`: refused without a valid tag (app/vega/tag.py); the tag
  stripped and the bare text — or the pair, in the form the backend reads —
  forwarded; the receipt {id, run_id, input_digest, vector_digest} delivered
  to VeGa and ACKNOWLEDGED BEFORE the vector goes back. No acknowledgement
  within RECEIPT_TIMEOUT_S fails the call UNAVAILABLE: never a vector without
  its receipt.

AND EVERY LOAD IN FORCE IS TOLD to VeGa (docs/09 §9.12, the loads, amended
2026-11-29): {model, run_id, pid, since}, the model being its NAME as LocalAI's
server gives it (MODEL_NAME_ENV), at the load and every LOAD_EVERY_S while it
is in force, so that `GET /vega/loads?model=<name>` names what answers that
model now - a batch that finds the same load before and after ran under it.

EVERY OTHER METHOD IS FORWARDED AS OPAQUE BYTES, as a bidirectional stream —
on the wire every gRPC call is one, whatever the proto calls it — so a LocalAI
release that adds methods passes through unchanged. A release that adds LOAD
OPTIONS does not: options this file's backend.proto cannot name would be
missing from the run, so such a load is refused until the wrapper is rebuilt
against that release.

WHAT THE WRAPPER KNOWS WITHOUT READING IT. It is the backend's parent: the
argument vector is the one it passed, the environment the one it gave, the
options the ones it received — no `/proc` matching, no LocalAI patch (vega.md
§3). Only the card is read, from the child's DRM clients, as app/gpu_probe does,
and the environment run.sh gave the program it started (the driver it loads).

THE ENGINE'S `image` IS THE BACKEND'S INSTALLED FILES AND THIS WRAPPER'S CODE,
hashed at every load (`engine_manifest`; the wrapper since 2026-10-31) — never the digest LocalAI's gallery wrote into
`metadata.json`, which is the registry's word for a tag, not the bytes'
(vega.md §4, operator 2026-10-08: no pinning; §10 finding 3). An upgrade is
therefore a new run. The engine's driver is the one the backend loads: the
driver library its environment points Level Zero at, or the one it carries
(`driver_libraries`; §10 finding 4). PENDING THE AMENDMENT OF 09 §9.3 (vega.md
§4): today `image` names the image the platform runs in.

THE PACKAGE (what LocalAI's backends path holds as `vega-<backend>/`):
    run.sh  vega_wrapper.py  vega.json  metadata.json  venv/
    backend_pb2.py                      generated from LocalAI's backend.proto
                                        of the release LocalAI runs
    grpc_auth.py  model_identity.py  parent_watch.py   LocalAI's, same release
    app/__init__.py  app/hold/{__init__,codex}.py
    app/vega/{__init__,tag,model,procfs,runs,loadopts,dxg,nvidia}.py
The `app/` files are Louise's, copied into the package: ONE
definition of canonical JSON, the run and the tag. None imports more than the
standard library; the venv holds grpcio and protobuf (requirements.txt).
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
import unicodedata
from array import array
from concurrent import futures
from dataclasses import dataclass, field, replace as dc_replace
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from app.hold.codex import canonical_json, digest
from app.vega import dxg, loadopts, nvidia, runs
from app.vega.model import CPU
from app.vega.procfs import WSL_GPU, ProcFS
from app.vega import tag as vtag

LOAD = "/backend.Backend/LoadModel"
#: what the llama.cpp backend answers a LoadModel for the model it already
#: holds — "a repeated request is a no-op, not a reload" (LocalAI v5.0.1's
#: backend, as docs/notes/parking-step-2.md §2 reads it): the one answer that
#: makes a repeated load THE SAME RUN (`Gate.load_model`)
ALREADY_LOADED = "Model already loaded"
EMBED = "/backend.Backend/Embedding"
TOKENIZE = "/backend.Backend/TokenizeString"
DETOKENIZE = "/backend.Backend/Detokenize"
#: HOW AN INPUT IS CUT TO ITS TAG'S WINDOW (docs/notes/char-cut-truncation.md),
#: `cuts` in vega.json. `tokenizer`: the wrapper cuts, with the backend's own
#: tokenizer (TokenizeString, Detokenize) — llama.cpp embeds whatever it is
#: given and never truncates. `context_size`: the backend cuts every input at
#: its load-time context size itself (every `louise-python` task does, a pair
#: longest-first), so the window must be that size.
TOKENIZER, CONTEXT_SIZE = "tokenizer", "context_size"
CUTS = (TOKENIZER, CONTEXT_SIZE)


def loads_an_embedder(pb: Any, raw: bytes) -> bool:
    """Whether a LoadModel is an embedding model's: LocalAI's ModelOptions
    `Embeddings` on and `Reranking` off. Only an embedder gets `tokenizer`'s
    probe at load (`PROBE_TEXT`, an Embedding call) and the cut; a generation
    model or a reranker on the same package is passed through untouched — the
    probe killed a chat model's child (approved-encoders.md), which is why a
    second `cuts: context_size` package (`vega-llama-cpp-gen`) once existed
    (operator, 2026-11-02: one vega-llama-cpp, named vega-louise-llama-cpp since 11-03). Options that do not parse are
    an embedder's, as before this check."""
    try:
        opts = pb.ModelOptions.FromString(raw)
    except Exception:                                # noqa: BLE001 — protobuf's DecodeError
        return True
    return bool(opts.Embeddings) and not bool(getattr(opts, "Reranking", False))


#: embedded once at load, never returned: its token count with and without
#: the special tokens the backend adds says how many those are
PROBE_TEXT = "VeGa counts the special tokens"
#: A LOAD WHOSE TOKEN PROBE FAILED ON A PASSING FAULT probes again, at most this
#: often, on the next input with a window (`Gate._reprobe`; 2026-12-04, live:
#: the node's Nemotron twin failed its probe at the worker's start and then
#: refused every windowed input for the load's whole life — every Nemotron
#: collection idle until the model was reloaded by hand)
REPROBE_EVERY_S = 30.0
#: How long a receipt may take to be acknowledged, reconnects included. The
#: receipts service answers in well under a millisecond on the same host; two
#: seconds is a hung or absent service, and the call then fails UNAVAILABLE —
#: a deferral to Louise, never a vector without its receipt.
RECEIPT_TIMEOUT_S = 2.0
#: The per-file list a tree digest hashes is told to the receipts service once
#: per tree, after the run (vega.md §12: a drift names its byte the day it
#: happens). Tens of thousands of entries, megabytes over a unix socket:
#: seconds, not the receipt's two.
TREE_TIMEOUT_S = 30.0
#: The weights are hashed while the backend loads them; the load waits at most
#: this long for the hash. 8 GB hash in about 5 s from a warm SSD (model-pool-over-
#: localai.md@c572c3b §8.3); half an hour is a disk that is failing.
WEIGHTS_TIMEOUT_S = 1800.0
#: A stop is OVER within this: the call in progress, then the backend. Under the
#: 15 s after which LocalAI kills a backend it stopped: its stop SIGTERMs the
#: backend's process GROUP, polls for the pid it started, and SIGKILLs the group
#: after its process library's GracefulTimeout (mudler/go-processmanager v0.2.0,
#: 15 s by default; LocalAI v5.0.1 sets none and has no setting for it). At 30 s
#: the wrapper was the pid LocalAI still saw at its kill.
GRACE_S = 12.0
#: A stop by signal first lets the backend LEAVE ON ITS OWN for this long.
#: LocalAI's stop reaches the engine as well as the wrapper, so the engine has
#: been told already when the wrapper gets to it, and a SECOND signal is
#: llama.cpp's "Received second interrupt, terminating immediately": an exit
#: inside its handler, which hung with the card still held on 3 of 14 unloads,
#: until LocalAI killed the lot 15 s later (the node, 2026-11-24: 15.06–15.12 s
#: against 0.11–0.21 s). An engine told once left within 0.21 s, 22 times of
#: 22. One that has not left by this is told then: its first signal if nobody
#: told it, the second, meant as one, if it is stuck in its cleanup.
OWN_EXIT_S = 2.0
#: AN INPUT COMPUTED IN MORE THAN ONE PASS (operator, 2026-11-12: "for future
#: trimming improvements we should gracefully log when a text is splitted"):
#: llama.cpp computes an input in passes of the load's ubatch. Every answer's
#: tokens are counted against it, by powers of two, and the count since the
#: load goes to the receipts service (`kind: passes`, app/vega/service.py)
#: from a thread of its own: the first input over the ubatch at once, then at
#: most every PASSES_EVERY_S while the count moves. Informational: never in a
#: vector's way, and an older service that does not take it is told once.
PASSES_EVERY_S = 600.0
PASS_BOUNDS = (256, 512, 1024, 2048, 4096, 8192, 16384, 32768)
PASS_BUCKETS = tuple(str(b) for b in PASS_BOUNDS) + ("more",)
#: CONTEXT ON REQUEST (docs/notes/idle-context-brief.md §1.3; operator,
#: 2026-11-10: "we can log expired stay warms for improvement"). A model
#: loaded with `ON_DEMAND_OPTION` creates its context for a request and frees
#: it once the request's keep has run out — `KEEP_FIELD`, milliseconds, in the
#: request's Metadata, which this wrapper forwards as it came. Such a backend
#: SAYS beside each Embedding answer whether the context was created for that
#: call (`CREATED_TRAILER`, P11: the microseconds its creation took, -1 when
#: the context was there) — its own word, never a clock's guess: a context
#: may have been kept for another caller's request. The wrapper counts per
#: load: the calls, those the backend spoke for (`told`) and those it
#: created its context for (`created`, with the creations' time); how long
#: the backend had been idle when a call was sent, by powers of two of a
#: millisecond (`GAP_BUCKETS`, the scale of app/rage/keep.py) — LocalAI
#: sends one text a call, so these are the gaps BETWEEN TWO TEXTS, which
#: Louise's own count (one a request) cannot see; and the calls sent while
#: it worked. Told to the receipts service like the input lengths (`kind:
#: keeps`, app/vega/service.py), the whole count each time:
#:   - BEFORE THE VECTOR GOES OUT for a load's first call, a call its context
#:     was created for, and a call that asked for a keep of 0 — the calls the
#:     calibration gate counts its fresh contexts on (invariant 12,
#:     app/engines/run_check.py `fresh_contexts`): the count it reads after its
#:     answer is then the count as of that answer. One exchange on the same
#:     socket as the receipt, beside a creation of tens of milliseconds;
#:   - otherwise from a thread of its own, at most every KEEPS_EVERY_S while
#:     the count moves.
#: Never in a vector's way: a count that cannot be told is told later, and
#: the gate that finds it behind asks again. Nothing here reads it to
#: decide — the keep is RAGE's (the brief, §1.3).
KEEP_FIELD = "keep_context_ms"
ON_DEMAND_OPTION = "context_on_demand"
CREATED_TRAILER = "llama-context-created-us"
#: THE CANARY (operator, 2026-11-11: "Add the canary; it must be possible to
#: disable it once we have the confidence that the architecture is sound").
#: Such a backend holds every context it creates to the output its load's
#: context gave for a fixed input, before any request runs on it; one that
#: does not reproduce it is discarded, the call refused (retryable), and the
#: backend says so beside the error. Counted per load (`canary_failed`) and
#: told to VeGa at once: it is the evidence the canary is there to give — a
#: run whose count stays at zero over its creations is what "sound" means.
#: Switched off by the model option `context_canary:false`, which is in the
#: run's stated options: a run says whether its contexts were checked.
CANARY_TRAILER = "llama-context-canary"
KEEPS_EVERY_S = 60.0

#: The variable LocalAI's server gives every backend its model's NAME in (staged
#: server patch 0043, pkg/model/model_name_env.go): the configuration's `name:`,
#: unique on the node, which `GET /vega/loads?model=` is keyed by. Not the
#: model's FILE (ModelOptions.Model): two models with other options share one
#: .gguf (a chat model and a describer). A server that gives none: no load told.
MODEL_NAME_ENV = "LOCALAI_MODEL_NAME"

#: How often the load in force is told again (app/vega/service.py LOAD_EVERY_S,
#: a test holds the two equal): VeGa serves a load only while told within
#: LOAD_FRESH_S, three times this, so a wrapper gone or cut off leaves none
#: standing, and a restarted service knows the load again within this.
LOAD_EVERY_S = 5.0
#: A SERVICE THAT DOES NOT TAKE THE LOAD (one before /vega/loads) is asked
#: again after this, never given up on: upgraded under a loaded model
#: (München, 2026-12-08: VeGa a6e20fe redeployed at 30072c9), it is told the
#: load within this, not at the model's next reload.
LOADS_OLD_RETRY_S = 600.0
GAP_BOUNDS = tuple(2 ** k for k in range(17))        # under 1 ms … under 65,536 ms
GAP_BUCKETS = tuple(str(b) for b in GAP_BOUNDS) + ("more",)
#: As LocalAI's own Python backends.
MAX_MESSAGE = 50 * 1024 * 1024
#: Calls in flight at once. A stream holds its thread while it lasts.
WORKERS = 16
#: What a model's YAML declares for a pair model.
PAIRS_OPTION = "pairs:true"
#: The compute runtime the run's driver names, read from the image's dpkg
#: status.
RUNTIME_PACKAGES = ("libze-intel-gpu1", "intel-opencl-icd", "libze1")
PORT_PLACEHOLDER = "${PORT}"
#: The backend's directory in a backend engine's `args`, whose bytes `image`
#: names (09 §9.3, a backend engine): the vector is relative to it.
BACKEND_PLACEHOLDER = "${BACKEND}"
CONFIG_VARIABLE = "VEGA_CONFIG"
#: LocalAI's gallery writes it into a backend's directory at install: its
#: record of the install (name, uri, the registry's digest, the time), not a
#: byte the backend runs. Left out of the tree, so a reinstall of the same
#: bytes is the same engine.
INSTALL_RECORD = "metadata.json"
#: Level Zero's override of driver discovery, a comma-separated list of driver
#: libraries; LocalAI's run.sh exports it for a backend that carries its own.
ALT_DRIVERS_VARIABLE = "ZE_ENABLE_ALT_DRIVERS"
#: The driver library a backend carries in its `lib/`, as LocalAI's run.sh
#: names it (backend/cpp/llama-cpp/run.sh, read on the node 2026-10-08).
BUNDLED_DRIVER_GLOB = "libze_intel_gpu.so.*"
_PCI = re.compile(r"[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]")


def log(message: str) -> None:
    print(f"[vega] {message}", file=sys.stderr, flush=True)


class ConfigError(ValueError):
    """vega.json is not valid; the wrapper refuses to start and says why."""


class Refusal(Exception):
    """A call the wrapper fails, with the gRPC status code's name."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class Unavailable(Exception):
    """The receipts service did not acknowledge in time."""


class ReceiptRefused(Exception):
    """The receipts service answered, and refused."""


# ---- configuration and the real backend -------------------------------------------

@dataclass(frozen=True)
class Config:
    backend: Path                         # the real backend's directory
    socket: Path                          # VeGa's intake
    cards: Mapping[str, str] = field(default_factory=dict)   # PCI address -> device name
    runtime_packages: tuple[str, ...] = RUNTIME_PACKAGES
    cuts: str = TOKENIZER
    amd_smi: Path | None = None           # WSL2: the dxg build of amd-smi (app/vega/dxg.py)
    nvidia_smi: Path | None = None        # an NVIDIA card: nvidia-smi (app/vega/nvidia.py)
    package: Path | None = None           # vega.json's directory: where DIGEST_STORE is kept


def load_config(path: Path, backends_root: Path) -> Config:
    """vega.json: `backend` (a directory name under LocalAI's backends path,
    or absolute), `receipts_socket`, `cards` ({PCI address: the device as its
    driver names it, 09 §9.3}) and optionally `runtime_packages`, `cuts`
    (`CUTS`; `tokenizer` by default) and `amd_smi` (the absolute path of the
    dxg build of amd-smi, on a host whose card is WSL's /dev/dxg; without it
    such a backend states no run)."""
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ConfigError(f"cannot read {path}: {type(e).__name__}: {e}") from None
    if not isinstance(doc, dict):
        raise ConfigError(f"{path} is a JSON object")
    unknown = set(doc) - {"backend", "receipts_socket", "cards", "runtime_packages", "cuts",
                          "amd_smi", "nvidia_smi"}
    if unknown:
        raise ConfigError(f"{path}: unknown key(s) {sorted(unknown)}")
    backend, sock = doc.get("backend"), doc.get("receipts_socket")
    if not isinstance(backend, str) or not backend:
        raise ConfigError(f"{path}: `backend` names the real backend's directory")
    if not isinstance(sock, str) or not sock.startswith("/"):
        raise ConfigError(f"{path}: `receipts_socket` is the absolute path of VeGa's socket")
    cards = doc.get("cards", {})
    if not isinstance(cards, dict) or not all(
            isinstance(k, str) and _PCI.fullmatch(k) and isinstance(v, str) and v
            for k, v in cards.items()):
        raise ConfigError(f"{path}: `cards` maps a PCI address (`lspci -D`, like "
                          f"\"0000:03:00.0\") to the device as its driver names it")
    packages = doc.get("runtime_packages", list(RUNTIME_PACKAGES))
    if not isinstance(packages, list) or not all(isinstance(p, str) and p for p in packages):
        raise ConfigError(f"{path}: `runtime_packages` is a list of package names")
    cuts = doc.get("cuts", TOKENIZER)
    if cuts not in CUTS:
        raise ConfigError(f"{path}: `cuts` is one of {', '.join(CUTS)}")
    amd_smi = doc.get("amd_smi")
    if amd_smi is not None and not (isinstance(amd_smi, str) and amd_smi.startswith("/")):
        raise ConfigError(f"{path}: `amd_smi` is the absolute path of the dxg build of "
                          f"amd-smi (/opt/rocm-wsl/bin/amd-smi)")
    nvidia_smi = doc.get("nvidia_smi")
    if nvidia_smi is not None and not (isinstance(nvidia_smi, str) and nvidia_smi.startswith("/")):
        raise ConfigError(f"{path}: `nvidia_smi` is the absolute path of nvidia-smi "
                          f"(/usr/bin/nvidia-smi; /usr/lib/wsl/lib/nvidia-smi under WSL2)")
    if amd_smi and nvidia_smi:
        raise ConfigError(f"{path}: `amd_smi` and `nvidia_smi` name two vendors' readers; a "
                          f"package wraps one backend on one card")
    directory = Path(backend) if backend.startswith("/") else Path(backends_root) / backend
    return Config(backend=directory, socket=Path(sock), cards=dict(cards),
                  runtime_packages=tuple(packages), cuts=cuts,
                  amd_smi=Path(amd_smi) if amd_smi else None,
                  nvidia_smi=Path(nvidia_smi) if nvidia_smi else None,
                  package=Path(path).resolve().parent)


@dataclass(frozen=True)
class RealBackend:
    """The real backend's directory and what its install record says. The
    record names the engine (`name`) and, when it declares one, its `build`
    (`version`); `uri` and `registry_digest` are logged at each load and are
    NEVER identity: the engine's image is the tree on disk (`tree_digest`)."""
    directory: Path
    run_sh: Path
    name: str
    version: str | None = None
    uri: str | None = None
    registry_digest: str | None = None


def _text(meta: Mapping[str, Any], key: str) -> str | None:
    value = meta.get(key)
    return value if isinstance(value, str) and value else None


def real_backend(directory: Path) -> RealBackend:
    """The real backend: its directory, its run.sh, and what LocalAI's gallery
    wrote at its install (`metadata.json`: name, version, uri, digest —
    core/gallery/backend_types.go). A backend without that record — installed
    by hand — is named by its directory; its identity is its bytes either way."""
    directory = Path(directory).resolve()
    run_sh = directory / "run.sh"
    if not run_sh.is_file():
        raise loadopts.Unstatable(f"{directory} holds no run.sh: not a LocalAI backend")
    record = directory / INSTALL_RECORD
    if not record.exists():
        return RealBackend(directory, run_sh, directory.name)
    try:
        meta = json.loads(record.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise loadopts.Unstatable(f"{record} cannot be read ({type(e).__name__}): the "
                                  f"engine's name and build are unknown")
    if not isinstance(meta, dict):
        raise loadopts.Unstatable(f"{record} is not an object")
    return RealBackend(directory, run_sh, _text(meta, "name") or directory.name,
                       _text(meta, "version"), _text(meta, "uri"), _text(meta, "digest"))


# ---- the backend's bytes: the tree, its driver ---------------------------------------

#: the digests kept beside the wrapper's package (`FileDigests(store=…)`)
DIGEST_STORE = "file-digests.json"
DIGEST_STORE_VERSION = 1
#: while files are hashed, what is hashed is kept at least this often — a
#: load LocalAI gives up on leaves its work to the next one
SAVE_EVERY_S = 10.0
_HEX64 = re.compile(r"[0-9a-f]{64}")


class FileDigests:
    """The sha256 of files, read again only when a file is not the one read
    before. Keyed on the PHYSICAL path (`os.path.realpath`), never a name, and
    held to the file's identity: (st_dev, st_ino, st_size, st_mtime_ns,
    st_ctime_ns). An upgrade that replaces a file gives it a new inode; a
    write in place moves its ctime, which no tool sets back (`tar` restores
    mtimes, so mtime alone is not enough). A file that changes while it is
    read is refused, never named.

    KEPT ACROSS LOADS (`store`, the package's DIGEST_STORE; operator,
    2026-10-21: "VeGa rechecks at every model reload. The fix is keeping the
    cache between reloads"). LocalAI starts a new wrapper process for every
    load, so a cache in memory alone read the whole backend tree and the
    weights again each time: 8.3 GB of louise-python from tank, ~75 s of
    every MedCPT, DAR and MADLAD load, against the worker's 65 s bound
    (München, 2026-10-21). The store holds the same entries under the same
    rule: an entry stands only for a file whose identity is the one
    recorded. What it costs to lose — a store unreadable, written by
    another version, or gone with a rebuild — is the reads, never a wrong
    digest. Several wrappers share one package: each save merges what the
    others kept. Whoever can write the store can write the wrapper itself:
    it is no new trust."""

    def __init__(self, store: Path | str | None = None) -> None:
        self._known: dict[str, tuple[tuple[int, ...], int, str]] = {}
        self._lock = threading.Lock()
        self._save_lock = threading.Lock()
        self.reads: list[str] = []                    # physical paths read, in order
        self.store = Path(store) if store else None
        self._dirty = False
        self._saved_at = time.monotonic()
        if self.store is not None:
            self._known.update(self._load(self.store))

    @staticmethod
    def _load(store: Path) -> dict[str, tuple[tuple[int, ...], int, str]]:
        """The entries a store holds; {} for one that cannot be read."""
        try:
            doc = json.loads(store.read_text(encoding="utf-8"))
            files = doc.get("files") if doc.get("version") == DIGEST_STORE_VERSION else None
        except (OSError, ValueError, AttributeError):
            return {}
        out: dict[str, tuple[tuple[int, ...], int, str]] = {}
        for path, v in (files.items() if isinstance(files, dict) else ()):
            if (isinstance(v, list) and len(v) == 7 and all(type(x) is int for x in v[:6])
                    and isinstance(v[6], str) and _HEX64.fullmatch(v[6])):
                out[path] = (tuple(v[:5]), v[5], v[6])
        return out

    def save(self) -> None:
        """Keep what was hashed, merged with what other wrappers kept."""
        if self.store is None:
            return
        with self._save_lock:
            with self._lock:
                if not self._dirty:
                    return
                mine = dict(self._known)
                self._dirty, self._saved_at = False, time.monotonic()
            merged = {**self._load(self.store), **mine}
            doc = {"version": DIGEST_STORE_VERSION,
                   "files": {p: [*ident, size, sha] for p, (ident, size, sha) in sorted(merged.items())}}
            tmp = self.store.with_name(f".{self.store.name}.{os.getpid()}.tmp")
            try:
                tmp.write_text(json.dumps(doc, separators=(",", ":")), encoding="utf-8")
                os.replace(tmp, self.store)
            except OSError as e:                       # the next load reads again, no more
                log(f"the file digests are not kept in {self.store}: {e}")
                try:
                    tmp.unlink()
                except OSError:
                    pass

    @staticmethod
    def _identity(st: os.stat_result) -> tuple[int, ...]:
        return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)

    def read(self, path: Path | str) -> tuple[int, str]:
        """(size, sha256 hex) of the regular file at `path`."""
        physical = os.path.realpath(path)
        before = os.stat(physical)
        if not stat.S_ISREG(before.st_mode):
            raise loadopts.Unstatable(f"{physical} is not a regular file")
        ident = self._identity(before)
        with self._lock:
            known = self._known.get(physical)
        if known is not None and known[0] == ident:
            return known[1], known[2]
        h = hashlib.sha256()
        with open(physical, "rb") as f:
            for block in iter(lambda: f.read(runs.MIB), b""):
                h.update(block)
        if self._identity(os.stat(physical)) != ident:
            raise loadopts.Unstatable(f"{physical} changed while it was hashed")
        with self._lock:
            self._known[physical] = (ident, before.st_size, h.hexdigest())
            self.reads.append(physical)
            self._dirty = True
            due = self.store is not None and time.monotonic() - self._saved_at >= SAVE_EVERY_S
        if due:
            self.save()
        return before.st_size, h.hexdigest()

    def sha256(self, path: Path | str) -> str:
        """`sha256:<hex>` of the file at `path`: runs.weights_digest's
        per-file digest, read through the kept ones."""
        return "sha256:" + self.read(path)[1]


def tree_manifest(root: Path, files: FileDigests | None = None) -> dict[str, dict[str, Any]]:
    """The per-file list a backend engine's `image` is the digest of — what
    `tree_digest` hashes, kept so that a digest that moved can be diffed file
    by file (vega.md §12: the wrapper tells it to the receipts service beside
    each run it states; `hold embedder tree-diff` reads two of them back):

        { <path>: <entry>, ... }

    over every entry below `root` (`root` itself excluded), walked without
    following symbolic links, except the top-level `metadata.json`
    (INSTALL_RECORD). <path> is relative to `root`, `/`-separated, UTF-8; a
    name that is not UTF-8 is refused. <entry> is:
    - a regular file: {"type": "file", "size": <bytes>, "sha256": "<64
      lowercase hex of its contents>"} — no execute bit (09 §9.3, amended
      2026-10-13: on an NFSv4-ACL dataset ZFS synthesises the bit, and across
      a reboot it reported 700 of the same 5,734 files as executable, every
      byte unchanged; a bit that cannot change an answer — a backend whose
      program lost it fails to start, loudly — moved the engine's identity);
    - a symbolic link: {"type": "link", "target": "<readlink's string>"},
      never followed;
    - a directory: {"type": "dir"}, an empty one included;
    anything else (a socket, a FIFO, a device) is refused. Owners, times and
    modes are not in it. Unchanged files are not read again
    (`files`, a FileDigests)."""
    files = files if files is not None else FileDigests()
    root = Path(root)
    manifest: dict[str, dict[str, Any]] = {}

    def walk(directory: str, prefix: str) -> None:
        with os.scandir(directory) as it:
            entries = sorted(it, key=lambda e: e.name)
        for e in entries:
            if not prefix and e.name == INSTALL_RECORD:
                continue
            rel = prefix + e.name
            try:
                rel.encode("utf-8")
            except UnicodeEncodeError:
                raise loadopts.Unstatable(f"{e.path!r}: a name that is not UTF-8 has no "
                                          f"canonical form") from None
            st = e.stat(follow_symlinks=False)
            if stat.S_ISLNK(st.st_mode):
                manifest[rel] = {"type": "link", "target": os.readlink(e.path)}
            elif stat.S_ISDIR(st.st_mode):
                manifest[rel] = {"type": "dir"}
                walk(e.path, rel + "/")
            elif stat.S_ISREG(st.st_mode):
                size, sha = files.read(e.path)
                manifest[rel] = {"type": "file", "size": size, "sha256": sha}
            else:
                raise loadopts.Unstatable(f"{e.path} is neither a file, a directory nor a "
                                          f"symbolic link: the backend's tree has no digest")

    walk(str(root), "")
    return manifest


def manifest_digest(manifest: Mapping[str, Any], root: Path | str = "") -> str:
    """`tree_digest` of a manifest already walked."""
    try:
        return digest(canonical_json(dict(manifest)))
    except UnicodeEncodeError:
        raise loadopts.Unstatable(f"{root}: a link target that is not UTF-8 has no "
                                  f"canonical form") from None


def tree_digest(root: Path, files: FileDigests | None = None) -> str:
    """The digest of a backend's installed directory: a backend engine's
    `image`, 09 §9.3's tree digest byte for byte (vega.md §4, §9).

        H( canonical JSON (09 §9.1) of <the tree_manifest> )

    H is sha256, written `sha256:<hex>`, as the weights digest of a directory
    is (app/vega/runs.py) — the form 09 §9.3's validator reads for an image."""
    return manifest_digest(tree_manifest(root, files), root)


#: THE WRAPPER IS PART OF THE ENGINE (operator, 2026-10-31, choice A). This
#: wrapper decides what the backend is given — the cut to a window, the pair's
#: form — so a change to it can change a vector, and the run named only the
#: backend's tree: #110 changed the wrapper and every run kept its identity,
#: and its validation (München). A backend engine's `image` is now the digest
#: of the backend's tree AND of this package's code, under WRAPPER_PREFIX —
#: a relative path never begins with `/`, so the two cannot collide — and of
#: the one setting of vega.json that changes what is embedded, `cuts`.
WRAPPER_PREFIX = "/vega/"
#: WHAT OF THE PACKAGE IS THE WRAPPER: its code alone, by an allow-list — the
#: Python files (below the package, outside WRAPPER_SKIPPED_DIRS) and the
#: top-level run.sh LocalAI starts. Not by an exclusion list: the package also
#: holds what the host puts there (vega.json's socket and cards, the install
#: record, the kept digests and their temporary file, the receipts socket's
#: `run/`, Intel's kernel cache `neo-cache/` where a model's env names no
#: other), and each of those, hashed, would move the run under load
#: (München, 2026-10-31, before #116's rollout).
WRAPPER_ENTRY = "run.sh"
WRAPPER_SKIPPED_DIRS = ("venv", "__pycache__")


def wrapper_manifest(package: Path, cuts: str,
                     files: FileDigests | None = None) -> dict[str, dict[str, Any]]:
    """The wrapper's half of a backend engine's tree: its code (the package's
    `*.py` files, outside WRAPPER_SKIPPED_DIRS, and the top-level
    WRAPPER_ENTRY) as `tree_manifest` writes a file, its paths under
    WRAPPER_PREFIX; and `cuts`, the one setting of vega.json that changes
    what is embedded, as a `setting` entry."""
    files = files if files is not None else FileDigests()
    package = Path(package)
    out: dict[str, dict[str, Any]] = {}

    def walk(directory: Path, prefix: str) -> None:
        with os.scandir(directory) as it:
            entries = sorted(it, key=lambda e: e.name)
        for e in entries:
            rel = prefix + e.name
            # the name first: nothing else is stat'ed (the kept digests' temporary
            # file comes and goes while a load hashes)
            if e.is_dir(follow_symlinks=False):
                if e.name not in WRAPPER_SKIPPED_DIRS:
                    walk(Path(e.path), rel + "/")
            elif (e.name.endswith(".py") or rel == WRAPPER_ENTRY) \
                    and e.is_file(follow_symlinks=False):
                size, sha = files.read(e.path)
                out[WRAPPER_PREFIX + rel] = {"type": "file", "size": size, "sha256": sha}

    walk(package, "")
    out[WRAPPER_PREFIX + "vega.json#cuts"] = {"type": "setting", "value": cuts}
    return out


def engine_manifest(backend: Path, package: Path | None, cuts: str,
                    files: FileDigests | None = None) -> dict[str, dict[str, Any]]:
    """The per-file list a backend engine's `image` is the digest of: the
    backend's `tree_manifest` and, with a package, the `wrapper_manifest`."""
    manifest = tree_manifest(backend, files)
    if package is not None:
        manifest.update(wrapper_manifest(package, cuts, files))
    return manifest


def short_build(tree: str) -> str:
    """The build an engine names when its install record declares no
    version: the tree digest's first 12 hex digits, no prefix (09 §9.3, a
    backend engine)."""
    return tree.removeprefix("sha256:")[:12]


def environment_of(pids: Iterable[int], proc_root: Path = Path("/proc")
                   ) -> list[dict[str, str]]:
    """The environment each process started with (`/proc/<pid>/environ`),
    run.sh's exports included for the program it `exec`s or starts; the
    processes whose environment cannot be read are left out."""
    out: list[dict[str, str]] = []
    for pid in pids:
        try:
            raw = (Path(proc_root) / str(pid) / "environ").read_bytes()
        except OSError:
            continue
        env: dict[str, str] = {}
        for item in raw.split(b"\0"):
            key, sep, value = item.partition(b"=")
            if sep:
                env[key.decode("utf-8", "surrogateescape")] = value.decode("utf-8",
                                                                           "surrogateescape")
        out.append(env)
    return out


def driver_libraries(directory: Path, pids: list[int], given: Mapping[str, str],
                     proc_root: Path = Path("/proc")) -> list[Path]:
    """The compute driver libraries the backend loads, as it was started:
    1. ALT_DRIVERS_VARIABLE in the environment of the backend's processes,
       read from /proc (`given`, the environment the wrapper passed, when none
       can be read) — what run.sh exported, or what the model's `env:` set;
    2. otherwise the driver its own `lib/` carries (BUNDLED_DRIVER_GLOB);
    3. otherwise none, and the run's driver is read as before (dpkg).
    Each named path must be absolute; two processes naming different ones,
    or a `lib/` carrying two different drivers, state no run."""
    observed = environment_of(pids, proc_root)
    values = {e[ALT_DRIVERS_VARIABLE] for e in observed if e.get(ALT_DRIVERS_VARIABLE)}
    if not observed and given.get(ALT_DRIVERS_VARIABLE):
        values = {given[ALT_DRIVERS_VARIABLE]}
    if len(values) > 1:
        raise loadopts.Unstatable(f"the backend's processes name different drivers in "
                                  f"{ALT_DRIVERS_VARIABLE}: {sorted(values)}")
    if values:
        (value,) = values
        paths = [p.strip() for p in value.split(",") if p.strip()]
        relative = [p for p in paths if not p.startswith("/")]
        if relative:
            raise loadopts.Unstatable(f"{ALT_DRIVERS_VARIABLE} names a driver by a relative "
                                      f"path ({relative[0]!r}): which file loads is unknown")
        return [Path(p) for p in paths]
    carried = {os.path.realpath(p) for p in sorted((Path(directory) / "lib")
                                                   .glob(BUNDLED_DRIVER_GLOB))}
    if len(carried) > 1:
        raise loadopts.Unstatable(f"{directory}/lib carries several drivers "
                                  f"({sorted(Path(p).name for p in carried)})")
    return [Path(p) for p in carried]


def driver_lines(libraries: Iterable[Path], files: FileDigests) -> list[str]:
    """`<file name> sha256:<hex>` of each driver library, the file a symbolic
    link names: its name carries its version (libze_intel_gpu.so.1.15.39122),
    its bytes are what loads."""
    lines = []
    for lib in libraries:
        physical = Path(os.path.realpath(lib))
        try:
            _size, sha = files.read(physical)
        except OSError as e:
            raise loadopts.Unstatable(f"the driver {lib} cannot be read: {e}") from None
        lines.append(f"{physical.name} sha256:{sha}")
    return lines


def runtime_lines(packages: Iterable[str], status: Path = Path("/var/lib/dpkg/status")) -> list[str]:
    """`name version` of each installed package, as `dpkg-query -W` prints it,
    read from dpkg's status file: no package manager runs."""
    wanted = list(packages)
    try:
        text = Path(status).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    found: dict[str, str] = {}
    for paragraph in text.split("\n\n"):
        fields: dict[str, str] = {}
        for line in paragraph.splitlines():
            if line[:1] in (" ", "\t"):
                continue
            key, sep, value = line.partition(":")
            if sep:
                fields[key.strip()] = value.strip()
        name = fields.get("Package")
        if name in wanted and "installed" in fields.get("Status", "").split():
            found[name] = fields.get("Version", "")
    return [f"{p} {found[p]}" for p in wanted if p in found]


def family(pid: int, proc_root: Path = Path("/proc")) -> list[int]:
    """The process and its descendants: a backend whose run.sh does not
    `exec` holds the card from a child."""
    out: list[int] = []
    todo = [pid]
    while todo:
        p = todo.pop()
        if p in out:
            continue
        out.append(p)
        try:
            tasks = list((Path(proc_root) / str(p) / "task").iterdir())
        except OSError:
            continue
        for t in tasks:
            try:
                todo.extend(int(k) for k in (t / "children").read_text().split() if k.isdigit())
            except OSError:
                continue
    return out


def device_of(pids: list[int], cards: Mapping[str, str], procfs: ProcFS,
              dxg_device: Callable[[list[int]], tuple[str, str | None]] | None = None,
              nvidia_device: Callable[[list[int]], tuple[str, str | None]] | None = None
              ) -> tuple[str, str | None]:
    """(the device as its driver names it, its PCI address) of the card the
    processes hold memory on; (cpu, None) when they hold none. Read, never
    declared: a backend that fell back to the CPU states a CPU run.

    A backend on WSL's `/dev/dxg` has no DRM clients to read; with
    `dxg_device` (vega.json's `amd_smi`: `device_on_dxg` over what amd-smi
    read around the load) the driver is asked instead.

    A backend holding an NVIDIA card (`/dev/nvidia<N>`, a CUDA context) has
    no DRM clients either: `nvidia_device` (vega.json's `nvidia_smi`:
    `device_on_nvidia`) reads it, and without it no run is stated — before
    2026-10-21 such a backend read as holding nothing, a CPU run."""
    minors = getattr(procfs, "nvidia_minors", None)    # a reader of /proc without them holds none
    if minors is not None and any(minors(p) for p in pids):
        if nvidia_device is None:
            raise loadopts.Unstatable("the backend holds an NVIDIA card (/dev/nvidia*), and "
                                      "vega.json names no `nvidia_smi` to read which card and "
                                      "what the load put on it")
        return nvidia_device(pids)
    on: dict[str | None, int] = {}
    for i, pid in enumerate(pids):
        held = procfs.card_mib_by_device(pid)
        if held is None:
            if i == 0:
                if dxg_device is not None and procfs.holds(pid, WSL_GPU):
                    return dxg_device(pids)
                raise loadopts.Unstatable("which card the backend is on cannot be read: its "
                                          "DRM clients are not visible in /proc")
            continue                                  # a descendant gone since it was listed
        for pdev, mib in held.items():
            if mib > 0:
                on[pdev] = on.get(pdev, 0) + mib
    if not on:
        return CPU, None
    if len(on) > 1:
        raise loadopts.Unstatable(f"the backend holds memory on several cards "
                                  f"({sorted(map(str, on))}); a run is on one device")
    (pdev,) = on
    if pdev is None:
        if len(cards) == 1:
            pci, name = next(iter(cards.items()))
            return name, pci
        raise loadopts.Unstatable("the card's driver names no address (drm-pdev) and "
                                  "vega.json names several cards")
    if pdev not in cards:
        raise loadopts.Unstatable(f"the backend holds memory on the card at {pdev}, which "
                                  f"vega.json's `cards` names no device for")
    return cards[pdev], pdev


#: Variables that show a HIP/ROCm (or CUDA) runtime no device at all.
HIDE_DEVICES = ("HIP_VISIBLE_DEVICES", "ROCR_VISIBLE_DEVICES", "CUDA_VISIBLE_DEVICES")
#: A card load moves at least this share of the weights onto the card. Not
#: all of them: llama.cpp keeps the token-embedding table in host memory, and
#: in a small multilingual model that table is most of the file — granite
#: 107M (250k vocabulary x 384) moved 78 MiB for its 211 MiB (37 %), bge-m3
#: 971 for 1,104, a CPU twin 3 (RX 9060 XT, 2026-10-18)...
ON_CARD_SHARE = 0.25
#: ...and a CPU load moves at most this much VRAM (MiB, or 5 % of the weights).
OFF_CARD_MIB = 64


def placement_holds(declared: str | None, device: str) -> None:
    """The device read must be the one the options put the work on. A card
    run whose card failed or went missing falls back to the CPU by itself —
    llama.cpp with no HIP/CUDA/SYCL device, torch with none — and would be
    stated as a NEW CPU run of the same model, an engine nobody measured
    (CLAUDE.md invariant 12; Perugia, 2026-10-21: after its card hung, the
    restarted backend ran on the CPU and the worker began gating that run).
    A CPU twin says so in its options; options that leave it split (None)
    are read, not checked."""
    if declared == "card" and device == CPU:
        raise loadopts.Unstatable(
            "the options put the work on a card and the backend holds none: the card is "
            "missing or has failed, and a CPU fallback is never stated as this model's run "
            "(a CPU twin says so in its options)")
    if declared == CPU and device != CPU:
        raise loadopts.Unstatable(f"the options put the work on the CPU and the backend "
                                  f"computes on {device}")


#: torch's names for a card, as a louise-python task's `device:` option gives them
TORCH_CARDS = ("cuda", "xpu")


def declared_placement(canon: loadopts.Canon) -> str | None:
    """Where the load's own options put the work: "card", "cpu", or None
    when they leave it split. A HIP runtime shown no device runs nothing on
    a card; `gpu_layers: 0` alone is NOT a CPU run — llama.cpp still sends
    large batched matmuls to the card unless `no_op_offload` is set. A torch
    task (louise-python: a `task:` option) names its device itself and keeps
    `gpu_layers: 0`: `device:cpu` is the CPU, `device:cuda`/`device:xpu` (an
    index allowed) a card."""
    if any(canon.env.get(k) == "-1" for k in HIDE_DEVICES):
        return CPU
    layers = canon.options.get("NGPULayers")
    options = canon.options.get("Options") or []
    no_op_offload = any(isinstance(o, str) and o.replace(" ", "") in
                        ("no_op_offload", "no_op_offload:true") for o in options)
    if isinstance(layers, int) and layers > 0:
        return "card"
    if no_op_offload:
        return CPU
    devices = _option_values(canon, "device") if _option_values(canon, "task") else []
    if len(devices) == 1:
        kind = devices[0].partition(":")[0]
        return CPU if kind == CPU else "card" if kind in TORCH_CARDS else None
    return None


def device_on_dxg(pids: list[int], cards: Mapping[str, str], clients: Mapping[int, str], *,
                  vram_delta_mib: Mapping[str, int], weights_mib: float,
                  declared: str | None) -> tuple[str, str | None]:
    """The device of a backend on `/dev/dxg`, where two readings must agree
    with the load's options before a run is stated:
    - the driver lists one of its processes as a client of a card
      (`dxg.clients`) — necessary, not enough: it lists every process with a
      GPU context, one running wholly on the CPU too (measured 2026-10-18);
    - what the load did to that card's used VRAM (`dxg.used_vram_mib`, read
      just before and just after it): at least ON_CARD_SHARE of the weights
      for a card run, at most OFF_CARD_MIB (or 5 %) for a CPU run.
    The options say which one was asked for (`declared_placement`). Anything
    else — a split load, a HIP runtime that found no card while asked for
    one, another model evicted or loaded during this one — states no run."""
    on = {clients[p] for p in pids if p in clients}
    if not on:
        raise loadopts.Unstatable("the backend holds /dev/dxg, but the driver lists none of "
                                  "its processes as a client of a card")
    if len(on) > 1 or "several" in on:
        raise loadopts.Unstatable(f"the driver lists the backend on several cards "
                                  f"({sorted(on)}); a run is on one device")
    (pdev,) = on
    if pdev not in cards:
        raise loadopts.Unstatable(f"the driver lists the backend on the card at {pdev}, which "
                                  f"vega.json's `cards` names no device for")
    if pdev not in vram_delta_mib:
        raise loadopts.Unstatable(f"the card at {pdev}'s used VRAM was not read around the load")
    moved = vram_delta_mib[pdev]
    if declared == "card" and moved >= ON_CARD_SHARE * weights_mib:
        return cards[pdev], pdev
    if declared == CPU and abs(moved) <= max(OFF_CARD_MIB, 0.05 * weights_mib):
        return CPU, None
    raise loadopts.Unstatable(
        f"on /dev/dxg the load and the driver disagree: the options put the work on "
        f"{declared or 'both the card and the CPU (gpu_layers 0 without no_op_offload)'}, "
        f"and the card's used VRAM moved {moved} MiB for {weights_mib:.0f} MiB of weights")


def device_on_nvidia(candidates: Iterable[str], cards: Mapping[str, str], *,
                     vram_delta_mib: Mapping[str, int], weights_mib: float,
                     declared: str | None) -> tuple[str, str | None]:
    """The device of a backend on an NVIDIA card, where what the load did to
    each card's used memory (`nvidia.used_vram_mib`, read just before and just
    after it) must agree with the load's options:
    - `candidates`: the cards the backend holds a CUDA context on (native: the
      minors of its `/dev/nvidia<N>`, `nvidia.minors`; WSL2: the one card
      `cards` names). CUDA opens a context on every device it is shown, so a
      context is necessary, not enough;
    - a card run moved at least ON_CARD_SHARE of the weights onto exactly one
      of them; a CPU run moved at most OFF_CARD_MIB (or 5 %) on every one —
      and a context alone costs a few hundred MiB, so a CPU run shows CUDA no
      device (`CUDA_VISIBLE_DEVICES=-1`) and then holds none at all.
    A split load, a context on a card `cards` does not name, or a load another
    model's moved the numbers of, states no run."""
    held = sorted(set(candidates))
    if not held:
        raise loadopts.Unstatable("the backend holds an NVIDIA card, and which one cannot be read")
    unknown = [p for p in held if p not in vram_delta_mib]
    if unknown:
        raise loadopts.Unstatable(f"the used memory of the NVIDIA card(s) {unknown} was not read "
                                  f"around the load")
    floor = ON_CARD_SHARE * weights_mib
    on = [p for p in held if vram_delta_mib[p] >= floor]
    if declared == "card" and len(on) == 1:
        (pci,) = on
        if pci not in cards:
            raise loadopts.Unstatable(f"the backend computes on the NVIDIA card at {pci}, which "
                                      f"vega.json's `cards` names no device for")
        return cards[pci], pci
    if declared == CPU and all(abs(vram_delta_mib[p]) <= max(OFF_CARD_MIB, 0.05 * weights_mib)
                               for p in held):
        return CPU, None
    moved = ", ".join(f"{p} {vram_delta_mib[p]} MiB" for p in held)
    raise loadopts.Unstatable(
        f"on NVIDIA the load and the driver disagree: the options put the work on "
        f"{declared or 'both the card and the CPU (gpu_layers 0 without no_op_offload)'}"
        + (" (a CPU run shows CUDA no device: CUDA_VISIBLE_DEVICES=-1)" if declared == CPU else "")
        + f", and the used memory moved {moved} for {weights_mib:.0f} MiB of weights")


#: the CUDA user-space libraries a run on an NVIDIA card is made of: the
#: driver's (libcuda, the host's, injected by the NVIDIA Container Toolkit:
#: its file name carries the driver version) and the toolkit's the backend
#: LOADED (cuBLAS is bitwise reproducible only within one toolkit version,
#: approved-encoders.md). Read from what the processes MAPPED, so a library
#: on the path but never loaded is not stated, and one outside the backend's
#: tree is.
CUDA_LIBRARIES = re.compile(r"/lib(?:cuda|cudart|cublas|cublasLt|cudnn[A-Za-z_]*|nvrtc|nvJitLink)"
                            r"\.so(?:\.[0-9]+)*$")


def cuda_libraries(pids: Iterable[int], procfs: ProcFS) -> list[Path]:
    """The CUDA libraries the backend's processes have mapped, each once."""
    found = {p for pid in pids for p in procfs.mapped(pid) if CUDA_LIBRARIES.search(p)}
    return [Path(p) for p in sorted(found)]


#: the ROCm user-space libraries a run on an AMD card is made of, as CUDA's are
#: (CUDA_LIBRARIES): HIP and the HSA runtime, the WSL bridge (librocdxg) or the
#: kernel thunk (libhsakmt), the code-object compiler, and the BLAS the GEMMs go
#: through (rocBLAS, hipBLAS, hipBLASLt). Read from what the processes MAPPED: a
#: backend carries its own ROCm in its `lib/` (the 10.4 nightly engine beside the
#: image's dpkg 7.2.1), and dpkg's versions then name another runtime than the one
#: that ran (Perugia, 2026-12-19: 38dd8c273a85's gate statement named 7.2.1).
#: Shared objects only: rocBLAS and hipBLASLt load their kernel files at the first
#: product, after the load is stated, and the .so files' bytes name that build.
ROCM_LIBRARIES = re.compile(r"/lib(?:amdhip64|hsa-runtime64|rocdxg|hsakmt|amd_comgr|rocblas|hipblas"
                            r"|hipblaslt)\.so(?:\.[0-9]+)*$")


def rocm_libraries(pids: Iterable[int], procfs: ProcFS) -> list[Path]:
    """The ROCm libraries the backend's processes have mapped, each once."""
    found = {p for pid in pids for p in procfs.mapped(pid) if ROCM_LIBRARIES.search(p)}
    return [Path(p) for p in sorted(found)]


def weights_mib(path: str, files: Mapping[str, str] | None = None) -> float:
    """The size of what a load reads: a file, or a directory model's files,
    and the second files it names (a LoRA)."""
    p = Path(path)
    if p.is_dir():
        size = sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
    else:
        size = p.stat().st_size
    return (size + sum(Path(f).stat().st_size for f in (files or {}).values())) / 2**20


def declares_pairs(options: Any) -> bool:
    """Whether a load's `Options` declare a pair model (`PAIRS_OPTION`)."""
    return isinstance(options, list) and any(
        isinstance(o, str) and o.replace(" ", "") == PAIRS_OPTION for o in options)


_OFF = ("false", "0", "no", "off", "disabled")
_KEEP_MS = re.compile(r"\s*\+?\d+")


def declares_on_demand(options: Any) -> bool:
    """Whether a load's `Options` switch `ON_DEMAND_OPTION` on, read as the
    backend reads them (grpc-server.cpp, P11) and as Louise does
    (app/engines/model_load.py `_options_on_demand`): the name alone, with a value
    that is not one of the backend's words for off, or the raw flag
    `--context-on-demand`; the last entry decides."""
    on = False
    for o in options if isinstance(options, list) else ():
        if not isinstance(o, str):
            continue
        name, _, value = o.strip().partition(":")
        if name.lstrip("-").replace("-", "_") == ON_DEMAND_OPTION:
            on = value.strip().lower() not in _OFF
    return on


CANARY_OPTION = "context_canary"


def declared_canary(options: Any) -> bool | None:
    """Whether a load's `Options` SAY its contexts are held to the canary:
    True or False as `context_canary[:value]` reads (the backend's words for
    off), or the raw flags `--context-canary` / `--no-context-canary`; None
    when they do not say. The last entry decides."""
    said = None
    for o in options if isinstance(options, list) else ():
        if not isinstance(o, str):
            continue
        name, _, value = o.strip().partition(":")
        name = name.lstrip("-").replace("-", "_")
        if name == CANARY_OPTION:
            said = value.strip().lower() not in _OFF
        elif name == "no_" + CANARY_OPTION:
            said = False
    return said


def canary_unstated(canon: "loadopts.Canon") -> str | None:
    """What a load that creates its context per request must still say, None
    when it says it. A RUN STATES WHETHER ITS CONTEXTS WERE CHECKED (operator,
    2026-11-11: "it must be possible to disable it once we have the
    confidence that the architecture is sound"): the backend's default is ON,
    and a default is in nobody's statement — so the option is required in the
    model's YAML either way, `context_canary:true` or `context_canary:false`,
    and it is then in the run's options (09 §9.3): a run with the canary and
    one without are two runs, each gated."""
    options = canon.options.get("Options")
    if declares_on_demand(options) and declared_canary(options) is None:
        return (f"the load declares {ON_DEMAND_OPTION} and does not say whether its contexts are "
                f"held to the canary: the model's YAML must set option {CANARY_OPTION}:true (or "
                f"{CANARY_OPTION}:false, to switch the check off) — a run states whether its "
                f"contexts were checked (docs/notes/idle-context-brief.md §10)")
    return None


def parse_keep_ms(value: Any) -> int | None:
    """A keep as the backend reads one (`parse_keep_context_ms`): a whole,
    non-negative number of milliseconds that fits 32 bits, else None — "not
    said": the context stays loaded after the request."""
    if not isinstance(value, str) or not _KEEP_MS.fullmatch(value):
        return None
    ms = int(value)
    return ms if ms <= 2 ** 31 - 1 else None


def request_keep_ms(req: Any) -> int | None:
    """The keep a request carries in its Metadata, None when it carries none
    (or the proto has no such map)."""
    try:
        return parse_keep_ms(req.Metadata.get(KEEP_FIELD))
    except AttributeError:
        return None


def created_us(trailing: Any) -> int | None:
    """What the backend said beside an answer (`CREATED_TRAILER`): the
    microseconds it took to create the context for that call, -1 when the
    context was there; None when it said nothing — a backend without the
    feature, or a load without the option."""
    for key, value in trailing or ():
        if key == CREATED_TRAILER:
            if isinstance(value, bytes):
                value = value.decode("ascii", "replace")
            return int(value) if re.fullmatch(r"-1|\d+", str(value)) else None
    return None


def canary_refused(error: BaseException) -> bool:
    """Whether a call failed because the context created for it did not
    reproduce the backend's canary (`CANARY_TRAILER` beside the error)."""
    try:
        trailing = error.trailing_metadata()          # a grpc.RpcError
    except Exception:                                 # noqa: BLE001 — anything else has none
        return False
    for key, value in trailing or ():
        if key == CANARY_TRAILER:
            if isinstance(value, bytes):
                value = value.decode("ascii", "replace")
            return str(value) == "failed"
    return False


# ---- the load options and the run ---------------------------------------------------

def canon_from_protojson(text: str) -> loadopts.Canon:
    """ModelOptions as protojson with proto field names, unset fields omitted
    — the form P1 lists them in (deploy/localai/patches) — as 09 §9.3's
    options: app/vega/loadopts.py's canonicalisation, byte for byte."""
    return loadopts.canonical(loadopts.parse(text))


def load_options(pb: Any, raw: bytes) -> loadopts.Canon:
    """The options of a LoadModel request exactly as received. Fields this
    backend.proto does not know are refused, never dropped: an option missing
    from the run is a declaration where 02 §2.4 asks for what ran."""
    from google.protobuf import json_format
    try:
        msg = pb.ModelOptions.FromString(raw)
    except Exception as e:                              # noqa: BLE001 — protobuf's DecodeError
        raise loadopts.Unstatable(f"the load call is not a ModelOptions: {e}") from None
    known = pb.ModelOptions()
    known.CopyFrom(msg)
    known.DiscardUnknownFields()
    if known.SerializeToString(deterministic=True) != msg.SerializeToString(deterministic=True):
        raise loadopts.Unstatable(
            "LocalAI sent load options this wrapper's backend.proto cannot name (a newer "
            "LocalAI?); they would be missing from the run. Rebuild the wrapper against "
            "the backend.proto of the LocalAI release it runs under")
    return canon_from_protojson(json_format.MessageToJson(msg, preserving_proto_field_name=True))


#: CLAUDE.md invariant 12 (ENCODER DETERMINISM): each GPU stack's own
#: bitwise-reproducibility control, by the token LocalAI names its backends
#: with (docs/notes/approved-encoders.md, "Bitwise reproducibility, by vendor").
#: It must be in the MODEL's `env` — so the run states it — whenever the run is
#: on a card. CUDA needs none: cuBLAS defaults to CUBLAS_ATOMICS_NOT_ALLOWED,
#: and llama.cpp runs one stream. Vulkan and llama.cpp's CPU offer no mode.
DETERMINISM: dict[str, dict[str, str]] = {
    # rocBLAS reduces with atomics unless told not to (the F16 models' gemm_ex
    # path; measured on the RX 9060 XT, 2026-10-18)
    "rocm": {"ROCBLAS_DEFAULT_ATOMICS_MODE": "0"},
    "hip": {"ROCBLAS_DEFAULT_ATOMICS_MODE": "0"},
    # oneDNN picks kernels by heuristic and is not reproducible run to run;
    # llama.cpp's own SYCL kernels are (llama-intel-arc-b70 KNOWN-ISSUES).
    # GGML_SYCL_ENABLE_DNN gates oneDNN's MATMULS only: flash attention's
    # first choice is oneDNN's fused SDPA, gated by its own
    # GGML_SYCL_FA_ONEDNN (default 1) — llama.cpp c0fd786, the node's base,
    # fattn.cpp `ggml_sycl_get_best_fattn_kernel`. With FA on, every input of
    # 32+ tokens went through it: flips across loads, a NaN and a vector
    # 0.0865 off (gutenberg's qwen3-4b, 2026-10-31). Inert with FA off.
    "sycl": {"GGML_SYCL_ENABLE_DNN": "0", "GGML_SYCL_FA_ONEDNN": "0"},
}


def determinism_env(backend_name: str) -> dict[str, str]:
    """The environment invariant 12 requires of a card run on this backend."""
    tokens = set(re.split(r"[-_]", backend_name.lower()))
    out: dict[str, str] = {}
    for token, env in DETERMINISM.items():
        if token in tokens:
            out.update(env)
    return out


#: Invariant 12 FAIL-CLOSED (operator, 2026-10-20: "a backend that does not
#: produce bit exact results upon reprocessing the same data cannot be used
#: under any circumstances"; "VeGa wrapper MUST ensure determinism for ANY
#: backend"; AMENDED 2026-11-08 to embedders only: "determinism is mandatory
#: for embedders only; as long as the quality is not degraded, determinism can
#: be dropped for any other model", `determinism_lacks`). Every family this wrapper can launch has a CONTRACT — what makes
#: its runs give back their own bytes — and a run that does not hold it is
#: never stated, on any device; a family with no contract is refused.
#: Measured on the node the same night (louise-rerank-bge, 20 documents, three
#: fresh loads, two orders): at parallel:4 the order moved 16 of 20 scores; at
#: parallel:1 with GGML_SYCL_ENABLE_DNN=0 every score came back bit-identical.
#:   llama.cpp     one sequence at a time (`parallel:1`: sequences batched
#:                 together change each other's sums), and on a card its
#:                 vendor's mode (DETERMINISM; CUDA's cuBLAS needs none).
#:                 Vulkan offers no mode; a card run naming no vendor is unknown.
#:   louise-python torch's deterministic algorithms, which its torch tasks
#:                 switch on from the model's env; its OpenVINO tasks
#:                 (medcpt-article, medcpt-rerank) offer no mode.
TORCH_DETERMINISM = {"LOUISE_TORCH_DETERMINISTIC": "1"}
#: torch on CUDA: deterministic algorithms raise at the first cuBLAS call
#: unless cuBLAS's workspace is fixed per stream, before CUDA starts — so the
#: model's env states it (PyTorch's reproducibility notes; approved-encoders.md)
CUDA_TORCH_DETERMINISM = {"CUBLAS_WORKSPACE_CONFIG": ":4096:8"}
TORCH_TASKS = frozenset({"dar-legal-it", "madlad", "jina-v3"})
NO_MODE = frozenset({"vulkan"})
#: A task with no mode MEASURED instead (invariant 12: "measure, do not
#: assume"): the model's env names the backend tree it was measured bit-exact
#: on (tools/vega_repro_check.py: fresh loads, shuffled orders, every vector
#: byte-identical), and holds only on that tree — a new tree is measured
#: again. MedCPT on OpenVINO: 16/16 PubMed pairs bit-identical, rerank scores
#: identical (backend-consolidation.md); refused outright on 2026-10-21, which
#: stopped pubmed although measured.
MEASURED_ENV = "LOUISE_BITEXACT_MEASURED"
MEASURED_TASKS = frozenset({"medcpt-article", "medcpt-rerank"})
#: A vendor mode RELAXED, one setting, once MEASURED near-exact and faster
#: (invariant 12 as amended 2026-11-01, the operator's choice B: "until a
#: setting without it is measured, one at a time, faster and within the
#: bound"; near-exact-runs.md §3; the operator, 2026-11-02: "both modes need
#: to be tested. A model shall be able to produce bit exact results if
#: needed"). The model's env names the backend it was measured on and the one
#: setting it relaxes, "<backend name> <KEY>": the backend name ties it to the
#: tree the measurement ran on, as MEASURED_ENV does, so a new tree is measured
#: again. The declaration is in the stated run (another run than the exact
#: one, which stays available under its own model), and the gate's multi-load
#: verdict holds it to 0.99999 and the CPU reference: only a collection that
#: opted into `exactness = "near"` admits it.
NEAR_EXACT_ENV = "LOUISE_NEAR_EXACT_MEASURED"


def near_exact_relaxed(canon: loadopts.Canon, backend_name: str, mode: Mapping[str, str]) -> str | None:
    """The one setting of `mode` the model declares measured near-exact on
    `backend_name`, or None. A declaration for another backend, or naming no
    setting of this mode, or more than one, is refused: it relaxes nothing it
    was not measured for."""
    said = canon.env.get(NEAR_EXACT_ENV)
    if said is None:
        return None
    parts = str(said).split()
    if len(parts) != 2:
        raise loadopts.Unstatable(
            f"{NEAR_EXACT_ENV} must read \"<backend name> <SETTING>\": one setting, measured "
            f"(CLAUDE.md invariant 12: relaxed one at a time), not {said!r}")
    backend, key = parts
    if backend != backend_name:
        raise loadopts.Unstatable(
            f"{NEAR_EXACT_ENV} names {backend}, and this run is on {backend_name}: a relaxed "
            f"setting is measured on the tree it runs on (CLAUDE.md invariant 12); measure it again")
    if key not in mode:
        raise loadopts.Unstatable(
            f"{NEAR_EXACT_ENV} relaxes {key}, which is not a setting of {backend_name}'s "
            f"deterministic mode ({', '.join(sorted(mode)) or 'none'})")
    return key


def _option_values(canon: loadopts.Canon, key: str) -> list[str]:
    return [str(o).partition(":")[2].strip() for o in canon.options.get("Options") or ()
            if str(o).partition(":")[0].strip() == key]


def is_embedder(canon: loadopts.Canon) -> bool:
    """The load is an EMBEDDING model's: LocalAI's `Embeddings` on and
    `Reranking` off (`loads_an_embedder`'s rule, read from the stated options)."""
    return bool(canon.options.get("Embeddings")) and not canon.options.get("Reranking")


def determinism_lacks(backend_name: str, canon: loadopts.Canon, device: str,
                      vendor: str | None = None) -> list[str]:
    """What a run on `backend_name` lacks of its family's determinism
    contract — `[]` when it holds it. A family with no contract, or a run its
    family cannot make reproducible, raises: it is never stated. `vendor`
    "cuda": the card was READ as an NVIDIA one (`device_on_nvidia`), whatever
    the backend's name says.

    EMBEDDERS ONLY (operator, 2026-11-08: "determinism is mandatory for
    embedders only; as long as the quality is not degraded, determinism can be
    dropped for any other model"; it replaces 2026-10-20's "for ANY backend").
    A vector is stored, shared and compared across peers, so its run must give
    back its own bytes (invariant 12). A chat answer, a reranker's scores, a
    translation or speech are computed per request and stored nowhere. For
    those the node's settings are a policy, measured for QUALITY: every
    setting a node model departs from the vendor's mode with is a named,
    measured exception in tests/vega/test_engine_settings.py. Their run is
    still stated (what ran is named), just never refused for its mode."""
    if not is_embedder(canon):
        return []
    tokens = set(re.split(r"[-_]", backend_name.lower()))
    cuda = vendor == "cuda" or any(t.startswith("cuda") for t in tokens)
    if "llama" in tokens:
        lacks = [] if _option_values(canon, "parallel") == ["1"] else \
            ["option parallel:1 (one sequence at a time)"]
        if device != CPU:
            if tokens & NO_MODE:
                raise loadopts.Unstatable(
                    f"{backend_name} offers no deterministic mode on a card (CLAUDE.md invariant "
                    f"12): its runs cannot be shown to give back their own bytes")
            mode = determinism_env(backend_name)
            if not mode and not cuda:
                raise loadopts.Unstatable(
                    f"{backend_name} names no vendor whose deterministic mode the wrapper knows "
                    f"(CLAUDE.md invariant 12): a card run on it is refused")
            relaxed = near_exact_relaxed(canon, backend_name, mode)
            lacks += [f"env {k}={v}" for k, v in sorted(mode.items())
                      if canon.env.get(k) != v and k != relaxed]
        elif NEAR_EXACT_ENV in canon.env:
            raise loadopts.Unstatable(
                f"{NEAR_EXACT_ENV} relaxes a card's deterministic mode, and this run is on the "
                f"CPU, which has none to relax")
        return lacks
    if "python" in tokens:
        tasks = _option_values(canon, "task")
        task = tasks[0] if len(tasks) == 1 else None
        if task in MEASURED_TASKS:
            if canon.env.get(MEASURED_ENV) == backend_name:
                return []
            raise loadopts.Unstatable(
                f"{backend_name} task {task!r} has no deterministic mode (CLAUDE.md invariant 12; "
                f"OpenVINO offers none) and is not measured bit-exact on this tree: measure it "
                f"(tools/vega_repro_check.py), then set {MEASURED_ENV}={backend_name} in the model's env")
        if task not in TORCH_TASKS:
            raise loadopts.Unstatable(
                f"{backend_name} task {task!r} has no deterministic mode the wrapper knows (CLAUDE.md "
                f"invariant 12; OpenVINO offers none): it is refused")
        need = {**TORCH_DETERMINISM, **(CUDA_TORCH_DETERMINISM if cuda and device != CPU else {})}
        return [f"env {k}={v}" for k, v in sorted(need.items()) if canon.env.get(k) != v]
    raise loadopts.Unstatable(
        f"no determinism contract for the backend {backend_name} (CLAUDE.md invariant 12): a "
        f"backend whose runs are not shown to give back their own bytes is refused")


def state_run(*, backend: RealBackend, canon: loadopts.Canon, environ: Mapping[str, str],
              device: str, pci: str | None, weights: str, tree: str, runtime: list[str],
              sys_root: Path = Path("/sys"), proc_root: Path = Path("/proc"),
              card_driver_line: str | None = None, vendor: str | None = None
              ) -> tuple[str, dict[str, Any]]:
    """(run_id, run) of 09 §9.12, from what this wrapper launched: `tree` the
    backend's tree digest read at this load, `runtime` the driver lines
    (`driver_lines`, or dpkg's `runtime_lines` for a backend carrying none).
    The build is the install record's declared `version`, else the tree's
    short form (`short_build`) — never the uri's tag, which moves.

    A run that does not hold its backend's determinism contract is refused,
    on any device (invariant 12, fail-closed: `determinism_lacks`): an answer
    the same engine would not reproduce from the same input is not stated."""
    lacks = determinism_lacks(backend.name, canon, device, vendor)
    if lacks:
        raise loadopts.Unstatable(
            f"the run does not hold its backend's determinism contract (CLAUDE.md invariant "
            f"12): the model's YAML must set {', '.join(lacks)}")
    unstated = canary_unstated(canon)
    if unstated:
        raise loadopts.Unstatable(unstated)
    missing = sorted(k for k, v in canon.env.items() if environ.get(k) != v)
    if missing:
        raise loadopts.Unstatable(f"the backend does not carry the environment it was loaded "
                                  f"with: {', '.join(missing)}")
    driver = runs.driver_string(CPU if device == CPU else "card", pci=pci, sys_root=sys_root,
                                proc_root=proc_root, runtime_lines=runtime,
                                card_driver_line=card_driver_line)
    engine = {"name": f"localai/{backend.name}",
              "build": backend.version or short_build(tree), "variant": None,
              "image": tree,
              "args": [f"{BACKEND_PLACEHOLDER}/{backend.run_sh.name}", "--addr",
                       f"127.0.0.1:{PORT_PLACEHOLDER}"],
              "env": dict(canon.env), "device": device, "options": canon.options}
    run = runs.run_object(driver=driver, engine=engine, weights=weights)
    return runs.run_id(run), run


# ---- the receipts service's client ---------------------------------------------------

class ReceiptClient:
    """One connection to VeGa's intake, kept open, requests one at a time.
    Each connection is told the current run before its first receipt, so a
    receipts service that restarted learns it again."""

    def __init__(self, path: Path, timeout_s: float = RECEIPT_TIMEOUT_S) -> None:
        self.path, self.timeout_s = Path(path), timeout_s
        self._sock: socket.socket | None = None
        self._reader: Any = None
        self._told: str | None = None
        self._trees_told: set[str] = set()
        #: whether the service takes a batch's receipts in one line (it does
        #: until it names its kinds without `receipts`)
        self._batch_lines = True
        self._lock = threading.Lock()

    def close(self) -> None:
        for thing in (self._reader, self._sock):
            try:
                if thing is not None:
                    thing.close()
            except OSError:
                pass
        self._sock = self._reader = self._told = None

    def _exchange(self, msg: Mapping[str, Any], deadline: float) -> dict[str, Any]:
        return self._exchange_line(canonical_json(dict(msg)) + b"\n", deadline)

    def _exchange_line(self, out: bytes, deadline: float) -> dict[str, Any]:
        if self._sock is None:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(max(0.001, deadline - time.monotonic()))
            try:
                s.connect(str(self.path))
            except OSError:
                s.close()
                raise
            self._sock, self._reader = s, s.makefile("rb")
        self._sock.settimeout(max(0.001, deadline - time.monotonic()))
        self._sock.sendall(out)
        line = self._reader.readline(1 << 16)
        if not line.endswith(b"\n"):
            raise OSError("the receipts service closed the connection")
        reply = json.loads(line)
        if not isinstance(reply, dict) or not isinstance(reply.get("ok"), bool):
            raise ValueError("the receipts service's answer is not one")
        return reply

    def _send(self, msg: Mapping[str, Any], run_id: str, run: Mapping[str, Any]) -> None:
        deadline = time.monotonic() + self.timeout_s
        last: BaseException | None = None
        while time.monotonic() < deadline:
            try:
                if self._told != run_id:
                    reply = self._exchange({"kind": "run", "run_id": run_id, "run": run},
                                           deadline)
                    if not reply["ok"]:
                        raise ReceiptRefused(f"the run was refused: {reply.get('error')}")
                    self._told = run_id
                if msg.get("kind") == "run":
                    return
                reply = self._exchange(msg, deadline)
                if reply["ok"]:
                    return
                if reply.get("code") == "unknown-run":
                    self._told = None                 # it forgot: tell it again
                    continue
                raise ReceiptRefused(str(reply.get("error")))
            except (OSError, ValueError) as e:        # socket timeouts are OSErrors
                last = e
                self.close()
                time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
        why = f"{type(last).__name__}: {last}" if last else "no time left"
        raise Unavailable(f"no acknowledgement within {self.timeout_s:g} s ({why})")

    def publish(self, run_id: str, run: Mapping[str, Any]) -> None:
        with self._lock:
            self._send({"kind": "run"}, run_id, run)

    def deliver(self, receipt: Mapping[str, str], run_id: str, run: Mapping[str, Any]) -> None:
        with self._lock:
            self._send({"kind": "receipt", **receipt}, run_id, run)

    def deliver_many(self, receipts: list[Mapping[str, str]], run_id: str,
                     run: Mapping[str, Any]) -> None:
        """A VEGA/2 batch's receipts in ONE line, held all or none
        (docs/notes/vega-batch.md). A service from before the `receipts`
        line — it names its kinds without it — gets them one line each, and
        is not asked again until this client is made anew."""
        with self._lock:
            if self._batch_lines:
                line = {"kind": "receipts", "run_id": run_id,
                        "receipts": [{k: r[k] for k in ("id", "input_digest", "vector_digest")}
                                     for r in receipts]}
                try:
                    self._send(line, run_id, run)
                    return
                except ReceiptRefused as e:
                    if "kind is run, receipt" not in str(e) or "receipts" in str(e):
                        raise
                    self._batch_lines = False
            for r in receipts:
                self._send({"kind": "receipt", **r}, run_id, run)

    def publish_passes(self, msg: Mapping[str, Any], run_id: str, run: Mapping[str, Any]) -> None:
        """A load's input count (`PassCount.message`): the run told first where
        the service does not know it, as for a receipt."""
        with self._lock:
            self._send(msg, run_id, run)

    def publish_load(self, msg: Mapping[str, Any], run_id: str, run: Mapping[str, Any]) -> None:
        """The load in force (`Gate._loads_tell`), its run told first where the
        service does not know it, as for a receipt."""
        with self._lock:
            self._send(msg, run_id, run)

    def publish_keeps(self, msg: Mapping[str, Any], run_id: str, run: Mapping[str, Any]) -> None:
        """A load's count of calls against its keep (`KeepCount.message`), as
        `publish_passes`."""
        with self._lock:
            self._send(msg, run_id, run)

    def publish_tree(self, image: str, manifest: Mapping[str, Any],
                     timeout_s: float = TREE_TIMEOUT_S) -> None:
        """The per-file list `image` is the digest of (`tree_manifest`), told
        once per tree and process; the service keeps it under that digest and
        verifies it is the list the digest names. A service that does not know
        the message (an older one) refuses it: said once in the log, never
        retried — the run stands on its own, the list is what makes a drift
        diffable."""
        # THE LOCK IS TAKEN PER ATTEMPT, never across the retries and their
        # sleeps (2026-10-21): it is the receipts' lock too, and an older
        # service that drops the ~5 MB message held it for the whole bound —
        # every answer's receipt waited behind a list that is only
        # informational. The message is serialized once, not per attempt.
        with self._lock:
            if image in self._trees_told:
                return
        out = canonical_json({"kind": "tree", "image": image, "tree": dict(manifest)}) + b"\n"
        deadline = time.monotonic() + timeout_s
        last: BaseException | None = None
        while time.monotonic() < deadline:
            try:
                with self._lock:
                    reply = self._exchange_line(out, deadline)
                if not reply["ok"]:
                    raise ReceiptRefused(str(reply.get("error")))
                with self._lock:
                    self._trees_told.add(image)
                return
            except (OSError, ValueError) as e:
                last = e
                with self._lock:
                    self.close()
                time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
        why = f"{type(last).__name__}: {last}" if last else "no time left"
        raise Unavailable(f"the tree was not acknowledged within {timeout_s:g} s ({why})")


# ---- the child: the real backend --------------------------------------------------------

def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Child:
    """The real backend, started as LocalAI starts one: its run.sh, from its
    own directory, with `--addr` on loopback, in this process's environment —
    the one LocalAI gave the wrapper, the model's `env:` included."""

    def __init__(self, run_sh: Path, *, environ: Mapping[str, str] | None = None) -> None:
        self.port = free_port()
        self.argv = [str(run_sh), "--addr", f"127.0.0.1:{self.port}"]
        self.proc = subprocess.Popen(self.argv, cwd=str(Path(run_sh).parent),
                                     env=None if environ is None else dict(environ))

    @property
    def pid(self) -> int:
        return self.proc.pid

    def alive(self) -> bool:
        return self.proc.poll() is None

    def stop(self, grace: float = GRACE_S, own_exit_s: float = 0.0) -> None:
        """`own_exit_s`: how long a backend that was told already is left to
        go by itself before it is signalled (`OWN_EXIT_S`)."""
        if self.proc.poll() is not None:
            return
        own = min(max(0.0, own_exit_s), grace)
        if own > 0:
            try:
                self.proc.wait(timeout=own)
                return
            except subprocess.TimeoutExpired:
                pass
        self.proc.terminate()
        try:
            self.proc.wait(timeout=max(0.0, grace - own))
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()


# ---- the two intercepted methods -------------------------------------------------------

@dataclass(frozen=True)
class Loaded:
    run_id: str
    run: dict[str, Any]
    pairs: bool
    pid: int
    #: the load's ContextSize: where a `context_size` backend cuts
    context_size: int = 0
    #: the special tokens a `tokenizer` backend adds to an input, counted at
    #: load (`PROBE_TEXT`); None when it could not be, and then no input is
    #: cut by this wrapper
    specials: int | None = None
    #: the backend embeds `EmbeddingTokens` as the text they are the tokens of,
    #: checked at load (`Gate._probe`): a cut is then sent as its tokens
    token_ids: bool = False
    #: the model's NAME as LocalAI's server gave it (MODEL_NAME_ENV) and when
    #: the load was stated, ms since the epoch: the load VeGa is told
    #: (`Gate._loads_tell`)
    model: str = ""
    since_ms: int = 0
    #: the load carries a projector (`${WEIGHTS:MMProj}` among its second
    #: files, so in its weights digest): it embeds the `image` form
    #: (docs/notes/figure-embeddings.md D4)
    images: bool = False


#: the second file a load embeds images with (09 §9.3 `space.figures`)
PROJECTOR = loadopts.second_file_placeholder("MMProj")


class PassCount:
    """One load's input lengths against its ubatch (`PASSES_EVERY_S`)."""

    def __init__(self, run_id: str, run: Mapping[str, Any], ubatch: int) -> None:
        self.run_id, self.run, self.ubatch = run_id, run, ubatch
        self.inputs = self.over = self.longest = 0
        self.buckets = dict.fromkeys(PASS_BUCKETS, 0)
        self.sent: dict[str, Any] | None = None
        self._lock = threading.Lock()

    def note(self, tokens: int) -> bool:
        """Counts one answer; True for the load's FIRST input over its ubatch."""
        key = next((str(b) for b in PASS_BOUNDS if tokens <= b), "more")
        with self._lock:
            self.inputs += 1
            self.buckets[key] += 1
            self.longest = max(self.longest, tokens)
            if tokens <= self.ubatch:
                return False
            self.over += 1
            return self.over == 1

    def message(self) -> dict[str, Any]:
        with self._lock:
            return {"kind": "passes", "run_id": self.run_id, "ubatch": self.ubatch,
                    "inputs": self.inputs, "over": self.over, "longest": self.longest,
                    "buckets": dict(self.buckets)}


class KeepCount:
    """One load's Embedding calls against its context's keep (`KEEPS_EVERY_S`).

    A CALL is one Embedding request of LocalAI's, whatever the wrapper sent
    the backend to answer it; it is counted when its answer is back — `busy`
    when it was sent while another was being answered, else under its gap:
    the milliseconds since the last answer (the load is the first). `created`
    is the backend's word for the answer that went out, never inferred."""

    def __init__(self, run_id: str, run: Mapping[str, Any], on_demand: bool,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.run_id, self.run, self.on_demand = run_id, run, on_demand
        self._clock = clock
        self.calls = self.keyed = self.busy = self.failed = self.canary_failed = 0
        self.told = self.created = self.created_us = 0
        self.gaps = dict.fromkeys(GAP_BUCKETS, 0)
        self.in_flight = 0
        self.answered_at = clock()
        self.sent: dict[str, Any] | None = None
        self._lock = threading.Lock()

    def send(self) -> str | None:
        """A call leaves for the backend: its gap's bucket, None when the
        backend was working — to give back to `answered` or `failed_call`."""
        now = self._clock()
        with self._lock:
            self.in_flight += 1
            if self.in_flight > 1:
                return None
            gap_ms = int(max(0.0, now - self.answered_at) * 1000.0 + 0.5)
            return next((str(b) for b in GAP_BOUNDS if gap_ms < b), "more")

    def answered(self, bucket: str | None, keep_ms: int | None, created: int | None) -> bool:
        """The call's answer is back, with the keep its request carried and
        what the backend said of its context (`created_us`). True when the
        count is to be told BEFORE the vector goes out: the load's first
        call, a call its context was created for, a call that asked for a
        keep of 0."""
        with self._lock:
            self.in_flight = max(0, self.in_flight - 1)
            self.answered_at = self._clock()
            self.calls += 1
            self.keyed += 1 if keep_ms is not None else 0
            if bucket is None:
                self.busy += 1
            else:
                self.gaps[bucket] += 1
            if created is not None:
                self.told += 1
                if created >= 0:
                    self.created += 1
                    self.created_us += created
            return self.calls == 1 or keep_ms == 0 or (created is not None and created >= 0)

    def failed_call(self, canary: bool = False) -> int:
        """The call came back as an error, or its answer could not be read;
        `canary`: because its new context did not reproduce the canary and
        was discarded (`canary_refused`). The canary failures since the load."""
        with self._lock:
            self.in_flight = max(0, self.in_flight - 1)
            self.failed += 1
            self.canary_failed += 1 if canary else 0
            self.answered_at = self._clock()
            return self.canary_failed

    def message(self) -> dict[str, Any]:
        with self._lock:
            return {"kind": "keeps", "run_id": self.run_id, "on_demand": self.on_demand,
                    "calls": self.calls, "keyed": self.keyed, "busy": self.busy,
                    "failed": self.failed, "canary_failed": self.canary_failed,
                    "told": self.told, "created": self.created,
                    "created_ms": (self.created_us + 500) // 1000, "gaps": dict(self.gaps)}


def load_ubatch(canon: loadopts.Canon, raw_nbatch: int) -> int:
    """The tokens llama.cpp computes in one pass: the load's `ubatch` option,
    else its batch (LocalAI's NBatch); 0 when neither is stated."""
    for v in _option_values(canon, "ubatch") or _option_values(canon, "n_ubatch"):
        try:
            return max(0, int(v))
        except ValueError:
            continue
    return max(0, int(raw_nbatch or 0))


class Gate:
    """LoadModel and Embedding, on raw request bytes; `forward` sends bytes
    to the real backend and returns its answer's bytes."""

    def __init__(self, cfg: Config, backend: RealBackend, child: Child, receipts: ReceiptClient,
                 pb: Any, *, environ: Mapping[str, str] | None = None,
                 hash_weights: Callable[[Path], str] | None = None,
                 procfs: ProcFS | None = None, proc_root: Path = Path("/proc"),
                 sys_root: Path = Path("/sys"), dpkg_status: Path = Path("/var/lib/dpkg/status"),
                 files: FileDigests | None = None, amd_smi: dxg.AmdSmi | None = None,
                 nvidia_smi: nvidia.NvidiaSmi | None = None,
                 load_every_s: float = LOAD_EVERY_S) -> None:
        self.cfg, self.backend, self.child, self.receipts, self.pb = cfg, backend, child, receipts, pb
        self.environ = os.environ if environ is None else environ
        self.files = files if files is not None else FileDigests(
            store=cfg.package / DIGEST_STORE if cfg.package else None)
        # the weights read through the same kept digests: the digest is the
        # same bytes either way (runs.weights_digest's own per-file one)
        self.hash_weights = hash_weights or (
            lambda p: runs.weights_digest(p, file_digest=self.files.sha256))
        self.procfs = procfs or ProcFS(proc_root)
        self.proc_root, self.sys_root, self.dpkg_status = proc_root, sys_root, dpkg_status
        self.amd_smi = amd_smi if amd_smi is not None else (
            dxg.runner(cfg.amd_smi) if cfg.amd_smi else None)
        self.nvidia_smi = nvidia_smi if nvidia_smi is not None else (
            nvidia.runner(cfg.nvidia_smi) if cfg.nvidia_smi else None)
        self.loaded: Loaded | None = None
        self._load_lock = threading.Lock()
        #: whether the load's token probe failed on a passing fault (not
        #: UNIMPLEMENTED, not an answer that cannot be counted): probed again
        #: (`_reprobe`), and the load it was retried for, with what replaced it
        self._probe_transient = False
        self._reprobe_lock = threading.Lock()
        self._reprobed_at = -1e9
        self._reprobed: tuple[Loaded, Loaded] | None = None
        #: the canonical options of the load in force (`load_model`), None before one
        self._load_canon: "loadopts.Canon | None" = None
        # the input lengths against the ubatch (`PASSES_EVERY_S`)
        self.passes: PassCount | None = None
        self._passes_wake = threading.Event()
        self._passes_thread: threading.Thread | None = None
        self._passes_off = False
        # the calls against the context's keep (`KEEPS_EVERY_S`)
        self.keeps: KeepCount | None = None
        self._keeps_lock = threading.Lock()           # one count told at a time, in order
        self._keeps_thread: threading.Thread | None = None
        self._keeps_off = False
        # the load in force, told to VeGa (`LOAD_EVERY_S`)
        self.load_every_s = load_every_s
        self._loads_wake = threading.Event()
        self._loads_thread: threading.Thread | None = None
        self._loads_off = False
        #: monotonic time before which a service that refused the kind is not
        #: asked again (`LOADS_OLD_RETRY_S`); 0: it takes them, as far as known
        self._loads_old_until = 0.0
        self.loads_old_retry_s = LOADS_OLD_RETRY_S
        self._loads_unreached = False
        self._loads_unnamed = False

    def _refuse_load(self, why: BaseException) -> bytes:
        log(f"{self.backend.name}: no run can be stated: {why}")
        return self.pb.Result(success=False,
                              message=f"VeGa: no run can be stated: {why}").SerializeToString()

    def load_model(self, raw: bytes, forward: Callable[[bytes], bytes],
                   call: Callable[[str, bytes], bytes] | None = None) -> bytes:
        with self._load_lock:
            try:
                canon = load_options(self.pb, raw)
            except loadopts.Unstatable as e:
                self.loaded = None
                return self._refuse_load(e)
            # THE LOAD IN FORCE, ASKED AGAIN (parking step 2, docs/notes/
            # parking-step-2.md §3.3; 2026-11-25): LocalAI brings a parked
            # model's weights back with a repeated LoadModel, which the
            # backend answers "already loaded" — the same process, the same
            # weights, engine and options: THE SAME RUN (invariant 12: no gate
            # per return). Stated again it would drop the run while it hashed
            # the weights and the tree, refuse every vector meanwhile ("no run
            # is stated"), restart the pass and keep counts and probe the
            # tokenizer again. So the same options to the same live child are
            # forwarded and nothing here moves. Any other options take the
            # whole path below: another load, another statement.
            #
            # THE BACKEND SAYS WHICH IT WAS: only an answer of ALREADY_LOADED
            # is a return. A backend that loads again at a repeated LoadModel
            # (it succeeds with any other answer) has read its files again —
            # an upgrade on disk is then another run, as at any load — and is
            # stated.
            # A REPEAT THAT IS REFUSED CHANGES NOTHING (the Tensor session,
            # 2026-11-25): the weights that cannot come back now are gRPC's
            # RESOURCE_EXHAUSTED — `forward` raises it, it goes to LocalAI as
            # it is — and the model is still the same run: the same process,
            # the same weights, still parked; the next LoadModel or the next
            # Embedding brings them back. So the run stays stated, as it does
            # for a refusal the backend words in its answer.
            held, held_canon = self.loaded, self._load_canon
            early: bytes | None = None
            if (held is not None and self._load_canon == canon
                    and self.child.pid == held.pid and self.child.alive()):
                early = forward(raw)                 # a status that is not OK is the caller's, the run kept
                said = self.pb.Result.FromString(early)
                if not said.success or ALREADY_LOADED in said.message:
                    log(f"{self.backend.name}: the load in force asked again (the same options, the "
                        f"same process {held.pid}; the backend: {said.message!r}): run "
                        f"{held.run_id[:23]}… stands")
                    return early
            self.loaded = None                       # a new load has no run until it is stated
            self._load_canon = None
            hashed: dict[str, Any] = {}

            def hashing(key: str, compute: Callable[[], str]) -> threading.Thread:
                def run() -> None:
                    try:
                        hashed[key] = compute()
                    except Exception as e:           # noqa: BLE001 — said to LocalAI
                        hashed[f"{key} error"] = e
                    self.files.save()                # kept even if this load is given up
                t = threading.Thread(target=run, name=f"vega-{key}", daemon=True)
                t.start()
                return t

            def tree() -> str:
                # the list is kept beside the digest: told to the receipts
                # service once the run is, so a digest that moved can be diffed.
                # The backend's tree and this wrapper's code (`engine_manifest`)
                manifest = engine_manifest(self.backend.directory, self.cfg.package,
                                           self.cfg.cuts, self.files)
                hashed["manifest"] = manifest
                return manifest_digest(manifest, self.backend.directory)

            # both while the backend loads: the weights it reads, the tree it runs
            hashers = {
                # the weights file and every second file the load names
                # (a LoRA: 09 §9.3, amended 2026-10-31)
                "weights": hashing("weights", lambda: runs.load_weights_digest(
                    self.hash_weights(Path(canon.weights_path)), canon.files, canon.shaping,
                    file_digest=self.files.sha256)),
                "tree": hashing("tree", tree),
            }
            # on WSL's /dev/dxg, what the load does to each card's used VRAM is
            # half of how its device is read (`device_on_dxg`)
            vram_before: dict[str, int] | None = None
            if self.amd_smi is not None:
                try:
                    vram_before = dxg.used_vram_mib(self.amd_smi)
                except dxg.DxgUnreadable as e:
                    vram_before = None
                    log(f"{self.backend.name}: VRAM before the load not read: {e}")
            # an NVIDIA card's device is read the same way (`device_on_nvidia`)
            nv_before: dict[str, int] | None = None
            if self.nvidia_smi is not None:
                try:
                    nv_before = nvidia.used_vram_mib(self.nvidia_smi)
                except nvidia.NvidiaUnreadable as e:
                    log(f"{self.backend.name}: NVIDIA memory before the load not read: {e}")
            # (a repeated load the backend did NOT call a return was forwarded above)
            answer = early if early is not None else forward(raw)
            result = self.pb.Result.FromString(answer)
            if not result.success:
                return answer                        # the backend's own refusal, as it said it
            if early is None and ALREADY_LOADED in result.message:
                # OTHER OPTIONS, AND THE BACKEND DID NOT LOAD (the independent
                # reading of the park engine, 2026-11-25: its "already loaded"
                # compares the model's NAME only): what computes is the load
                # in force, under ITS options. A run stated here would name
                # options that are not the ones computing — the artefact
                # invariant 12 exists against. So nothing is stated for them:
                # the run in force stands for the process that still serves
                # it, and LocalAI is told the load failed, so that it stops
                # this backend and loads afresh.
                self.loaded, self._load_canon = held, held_canon
                return self._refuse_load(loadopts.Unstatable(
                    "the backend holds this model under other options and did not load again "
                    f"(it answered {result.message!r}): stop it to load these"))
            deadline = time.monotonic() + WEIGHTS_TIMEOUT_S
            for t in hashers.values():
                t.join(max(0.0, deadline - time.monotonic()))
            try:
                for key, t in hashers.items():
                    if t.is_alive():
                        raise loadopts.Unstatable(f"the {key} digest was not computed within "
                                                  f"{WEIGHTS_TIMEOUT_S:g} s")
                    if f"{key} error" in hashed:
                        raise loadopts.Unstatable(f"the {key} digest cannot be computed: "
                                                  f"{hashed[f'{key} error']}")
                pids = family(self.child.pid, self.proc_root)
                amd_smi = self.amd_smi

                def on_dxg(family_pids: list[int]) -> tuple[str, str | None]:
                    assert amd_smi is not None
                    if vram_before is None:
                        raise loadopts.Unstatable("the card's used VRAM before the load was "
                                                  "not read")
                    after = dxg.used_vram_mib(amd_smi)
                    return device_on_dxg(
                        family_pids, self.cfg.cards, dxg.clients(amd_smi, self.proc_root),
                        vram_delta_mib={k: after[k] - vram_before[k]
                                        for k in after if k in vram_before},
                        weights_mib=weights_mib(canon.weights_path, canon.files),
                        declared=declared_placement(canon))

                smi = self.nvidia_smi
                read_nvidia: list[bool] = []

                def on_nvidia(family_pids: list[int]) -> tuple[str, str | None]:
                    assert smi is not None
                    if nv_before is None:
                        raise loadopts.Unstatable("the NVIDIA card's used memory before the load "
                                                  "was not read")
                    after = nvidia.used_vram_mib(smi)
                    held = {m for p in family_pids for m in self.procfs.nvidia_minors(p)}
                    if held:                         # native: the minors the backend opened
                        by_minor = nvidia.minors(self.proc_root)
                        lost = sorted(m for m in held if m not in by_minor)
                        if lost:
                            raise loadopts.Unstatable(
                                f"the backend holds /dev/nvidia{lost[0]}, which the driver's "
                                f"/proc/driver/nvidia/gpus lists no card for")
                        candidates = [by_minor[m] for m in held]
                    elif len(self.cfg.cards) == 1:   # WSL2: no process is matched to a card
                        candidates = list(self.cfg.cards)
                    else:
                        raise loadopts.Unstatable("under WSL2 an NVIDIA backend cannot be matched "
                                                  "to a card: vega.json's `cards` must name one")
                    mig = sorted(set(candidates) & nvidia.mig_enabled(smi))
                    if mig:
                        raise loadopts.Unstatable(
                            f"the NVIDIA card at {mig[0]} runs in MIG mode: a slice would be "
                            f"stated as the whole card (docs/notes/nvidia-support.md)")
                    read_nvidia.append(True)
                    return device_on_nvidia(
                        candidates, self.cfg.cards,
                        vram_delta_mib={k: after[k] - nv_before[k] for k in after if k in nv_before},
                        weights_mib=weights_mib(canon.weights_path, canon.files),
                        declared=declared_placement(canon))

                wsl_reader = (on_dxg if amd_smi is not None else
                              on_nvidia if smi is not None else None)
                device, pci = device_of(pids, self.cfg.cards, self.procfs, wsl_reader,
                                        None if smi is None else on_nvidia)
                placement_holds(declared_placement(canon), device)
                vendor = "cuda" if read_nvidia and device != CPU else None
                on_wsl = self.procfs.holds(self.child.pid, WSL_GPU)
                card_driver_line = (dxg.driver_line(amd_smi, pci)
                                    if amd_smi is not None and pci and device != CPU and on_wsl
                                    else nvidia.driver_line(smi, pci)
                                    if smi is not None and pci and vendor and on_wsl else None)
                runtime: list[str] = []
                if vendor == "cuda":
                    # the CUDA libraries the backend LOADED, hashed: cuBLAS
                    # reproduces only within one toolkit version
                    libraries = cuda_libraries(pids, self.procfs)
                    if not libraries:
                        raise loadopts.Unstatable("the backend runs on an NVIDIA card and maps no "
                                                  "CUDA library (libcuda, libcublas…): what ran "
                                                  "cannot be named")
                    runtime = driver_lines(libraries, self.files)
                elif device != CPU and (rocm := rocm_libraries(pids, self.procfs)):
                    # an AMD card: the ROCm the backend LOADED, never dpkg's (ROCM_LIBRARIES)
                    runtime = driver_lines(rocm, self.files)
                elif device != CPU:
                    libraries = driver_libraries(self.backend.directory, pids, self.environ,
                                                 self.proc_root)
                    runtime = (driver_lines(libraries, self.files) if libraries else
                               runtime_lines(self.cfg.runtime_packages, self.dpkg_status))
                run_id, run = state_run(
                    backend=self.backend, canon=canon, environ=self.environ, device=device,
                    pci=pci, weights=hashed["weights"], tree=hashed["tree"], runtime=runtime,
                    sys_root=self.sys_root, proc_root=self.proc_root,
                    card_driver_line=card_driver_line, vendor=vendor)
                if not self.child.alive():
                    raise loadopts.Unstatable("the backend exited while its run was computed")
            except (loadopts.Unstatable, runs.DriverUnknown, dxg.DxgUnreadable,
                    nvidia.NvidiaUnreadable, OSError) as e:
                return self._refuse_load(e)
            try:
                opts = self.pb.ModelOptions.FromString(raw)
                context_size, nbatch = int(opts.ContextSize), int(getattr(opts, "NBatch", 0) or 0)
            except Exception:                        # noqa: BLE001 — protobuf's DecodeError
                context_size, nbatch = 0, 0
            embedder = loads_an_embedder(self.pb, raw)
            if self.cfg.cuts == TOKENIZER and not embedder:
                log(f"{self.backend.name}: {Path(canon.weights_path).name} is loaded for "
                    f"generation or reranking: no tokenizer probe, no input cut here")
            on_demand = declares_on_demand(canon.options.get("Options"))
            specials, token_ids = (self._probe(call, on_demand=on_demand)
                                   if self.cfg.cuts == TOKENIZER and embedder else (None, False))
            self.loaded = Loaded(run_id, run, declares_pairs(canon.options.get("Options")),
                                 self.child.pid, context_size, specials, token_ids,
                                 self.environ.get(MODEL_NAME_ENV, ""), int(time.time() * 1000),
                                 PROJECTOR in canon.files)
            self._load_canon = canon                 # what a repeated LoadModel is compared with
            ubatch = load_ubatch(canon, nbatch) if embedder else 0
            self.passes = PassCount(run_id, run, ubatch) if ubatch else None
            if self.passes is not None:
                self._passes_start()
            # after the probes: the load is this count's first answer
            self.keeps = KeepCount(run_id, run, on_demand) if embedder else None
            if self.keeps is not None:
                self._keeps_start()
            log(f"{self.backend.name}: {Path(canon.weights_path).name} loaded on {device}, "
                f"run {run_id[:23]}…, files {hashed['tree'][:19]}… (installed from "
                f"{self.backend.uri or 'nowhere recorded'}, the registry's digest "
                f"{(self.backend.registry_digest or 'none')[:19]}…: informational)")
            try:
                self.receipts.publish(run_id, run)
            except (Unavailable, ReceiptRefused) as e:
                # told again before the first receipt of every connection; the
                # tree rides behind the run, so it waits for the next load too
                log(f"{self.backend.name}: the run is not published yet: {e}")
            else:
                # THE LOAD IN FORCE, TOLD BEFORE THE LOAD ANSWERS: a caller that
                # loaded the model (a request that woke it) finds it told at once
                self._loads_tell()
                # IN THE BACKGROUND, after the answer (2026-10-21): the list is
                # informational — the run stands on its own — and a load that
                # waited for it waited 30 s whenever the service dropped it
                threading.Thread(target=self._tell_tree, args=(hashed["tree"], hashed["manifest"]),
                                 name="vega-tree-publish", daemon=True).start()
            self._loads_start()                      # then every LOAD_EVERY_S
            return answer

    # ---- the load in force (`LOAD_EVERY_S`) ------------------------------------------

    def _loads_start(self) -> None:
        if self._loads_off:
            return
        if self._loads_thread is None:
            self._loads_thread = threading.Thread(target=self._loads_loop, name="vega-loads",
                                                  daemon=True)
            self._loads_thread.start()
        self._loads_wake.set()

    def _loads_tell(self) -> None:
        """The load in force told, whole, every time: VeGa serves it only while
        told within LOAD_FRESH_S. No load stated (none yet, or a new one being
        stated) tells nothing, and the last one VeGa had goes stale."""
        state = self.loaded
        if state is None:
            return
        if not state.model:
            if not self._loads_unnamed:              # said once: the server is one before 0043
                log(f"{self.backend.name}: LocalAI gave this backend no model name "
                    f"({MODEL_NAME_ENV}): no load in force is told, and VeGa names none")
                self._loads_unnamed = True
            return
        if self._loads_old_until and time.monotonic() < self._loads_old_until:
            return                                   # an older service: asked again later
        msg = {"kind": "load", "model": state.model, "run_id": state.run_id, "pid": state.pid,
               "since": state.since_ms}
        try:
            self.receipts.publish_load(msg, state.run_id, state.run)
        except ReceiptRefused as e:
            if "kind is run, receipt" in str(e):  # a service before the loads
                if not self._loads_old_until:        # said once, not at every ask
                    log(f"{self.backend.name}: the receipts service does not take the load in force "
                        f"(an older one): asked again every {self.loads_old_retry_s:.0f} s ({e})")
                self._loads_old_until = time.monotonic() + self.loads_old_retry_s
                return
            log(f"{self.backend.name}: the load in force was refused: {e}")
        except Unavailable as e:
            if not self._loads_unreached:            # said once an outage, not every tick
                log(f"{self.backend.name}: the load in force could not be told: {e}; VeGa "
                    f"serves none for {state.model} until it is")
                self._loads_unreached = True
        else:
            self._loads_unreached = False
            if self._loads_old_until:
                log(f"{self.backend.name}: the receipts service takes the load in force now: told")
                self._loads_old_until = 0.0

    def stop_telling(self) -> None:
        """No load told after this (the wrapper is stopping): VeGa lets it go
        stale, as for a wrapper gone."""
        self._loads_off = True
        self._loads_wake.set()
        if self._loads_thread is not None:
            # bounded, inside the stop's grace: a tell in progress is cut by the client's close
            self._loads_thread.join(0.5)

    def _loads_loop(self) -> None:
        while not self._loads_off:
            self._loads_tell()
            self._loads_wake.wait(self.load_every_s)
            self._loads_wake.clear()
            if self._loads_off:
                return

    # ---- the input lengths, against the ubatch (`PASSES_EVERY_S`) ----------------

    def _passes_start(self) -> None:
        if self._passes_thread is None and not self._passes_off:
            self._passes_thread = threading.Thread(target=self._passes_loop, name="vega-passes",
                                                   daemon=True)
            self._passes_thread.start()

    def _passes_note(self, tokens: int) -> None:
        count = self.passes
        if count is None or tokens <= 0:
            return
        if count.note(tokens):
            log(f"{self.backend.name}: an input of {tokens} tokens is over the load's ubatch of "
                f"{count.ubatch}: llama.cpp computes it in {-(-tokens // count.ubatch)} passes "
                f"(counted for VeGa, GET /vega/passes)")
            self._passes_wake.set()

    def _passes_flush(self) -> bool:
        """Tells the service the count where it moved; False once a service
        that does not take counts said so (told once, never asked again)."""
        count = self.passes
        if count is None:
            return True
        msg = count.message()
        if msg == count.sent:
            return True
        try:
            self.receipts.publish_passes(msg, count.run_id, count.run)
        except ReceiptRefused as e:
            if "kind is run, receipt" in str(e):  # "… or tree": a service before counts
                log(f"{self.backend.name}: the receipts service does not take input counts "
                    f"(an older one): not sent again ({e})")
                return False
            log(f"{self.backend.name}: the input count was refused: {e}")
        except Unavailable:
            pass                                     # the next tick tells it, whole
        else:
            count.sent = msg
        return True

    def _passes_loop(self) -> None:
        while not self._passes_off:
            self._passes_wake.wait(PASSES_EVERY_S)
            self._passes_wake.clear()
            if not self._passes_flush():
                self._passes_off = True

    # ---- the calls against the context's keep (`KEEPS_EVERY_S`) -------------------

    def _keeps_start(self) -> None:
        if self._keeps_thread is None and not self._keeps_off:
            self._keeps_thread = threading.Thread(target=self._keeps_loop, name="vega-keeps",
                                                  daemon=True)
            self._keeps_thread.start()

    def _keeps_flush(self) -> bool:
        """As `_passes_flush`: the count told where it moved; False once a
        service that does not take it said so. One at a time: the whole count
        is read and told under one lock, so a later count never arrives
        before an earlier one."""
        with self._keeps_lock:
            count = self.keeps
            if count is None:
                return True
            msg = count.message()
            if msg == count.sent:
                return True
            try:
                self.receipts.publish_keeps(msg, count.run_id, count.run)
            except ReceiptRefused as e:
                if "kind is run, receipt" in str(e):  # a service before this count
                    log(f"{self.backend.name}: the receipts service does not take the count "
                        f"of calls against the context's keep (an older one): not sent again "
                        f"({e})")
                    self._keeps_off = True
                    return False
                log(f"{self.backend.name}: the count of calls against the keep was refused: {e}")
            except Unavailable:
                pass                                 # the next tick tells it, whole
            else:
                count.sent = msg
            return True

    def _keeps_loop(self) -> None:
        while not self._keeps_off:
            time.sleep(KEEPS_EVERY_S)
            self._keeps_flush()

    def _tell_tree(self, image: str, manifest: Mapping[str, Any]) -> None:
        try:
            self.receipts.publish_tree(image, manifest)
        except (Unavailable, ReceiptRefused) as e:
            # the run stands without it; the next load tells it again
            log(f"{self.backend.name}: the tree's file list is not kept by VeGa: {e}")

    # ---- the cut to a tag's window (docs/notes/char-cut-truncation.md) ------------

    def _probe_request(self, on_demand: bool, **fields: Any) -> Any:
        """A probe's request. To an on-demand load it SAYS its keep, 0: a
        request that carries none leaves the context loaded (the backend's
        rule), and a model loaded and not yet asked would then hold its
        context from its load to its first request."""
        q = self.pb.PredictOptions(**fields)
        if on_demand:
            try:
                q.Metadata[KEEP_FIELD] = "0"
            except AttributeError:                   # a proto before the map
                log(f"{self.backend.name}: this LocalAI's requests carry no metadata; the "
                    f"load's probes leave its context loaded")
        return q

    def _probe(self, call: Callable[[str, bytes], bytes] | None, *,
               on_demand: bool = False) -> tuple[int | None, bool]:
        """`(the special tokens the backend adds to every input, whether it
        embeds token ids)`, from `PROBE_TEXT`. The specials are its tokens as
        embedded less its tokens as tokenized; None (said) when the backend
        cannot tell — and then no input is cut here.

        TOKEN IDS: `PROBE_TEXT`'s tokens are sent as `EmbeddingTokens` WITH NO
        TEXT, and must come back as the text's own vector, bit for bit, from as
        many tokens. Stock LocalAI v4.11.0's llama.cpp backend ignores the field
        (docs/notes/localai-bugs.md B14) and so refuses the empty text: a backend
        that drops the ids can never pass for one that embeds them."""
        self._probe_transient = False
        if call is None:
            return None, False
        try:
            probe = self.pb.PredictOptions(Prompt=PROBE_TEXT)
            bare = list(self.pb.TokenizationResponse.FromString(
                call(TOKENIZE, probe.SerializeToString())).tokens)
            embedded = self.pb.EmbeddingResult.FromString(call(EMBED, self._probe_request(
                on_demand, Embeddings=PROBE_TEXT).SerializeToString()))
        except Exception as e:                       # noqa: BLE001 — UNIMPLEMENTED, a dead child
            # UNIMPLEMENTED is the backend's nature; anything else (a busy or
            # starting child, a dropped call) may pass: probed again (`_reprobe`)
            self._probe_transient = _status_name(e) != "UNIMPLEMENTED"
            log(f"{self.backend.name}: its tokens cannot be counted ({type(e).__name__}: "
                f"{e}); an input with a window is refused"
                + (f" until a probe again, at most every {REPROBE_EVERY_S:.0f} s, counts them"
                   if self._probe_transient else ""))
            return None, False
        if not bare or embedded.prompt_tokens < len(bare):
            log(f"{self.backend.name}: it reports {embedded.prompt_tokens} embedded token(s) "
                f"for {len(bare)} tokenized; an input with a window is refused")
            return None, False
        specials = embedded.prompt_tokens - len(bare)
        try:
            by_ids = self.pb.EmbeddingResult.FromString(call(EMBED, self._probe_request(
                on_demand, EmbeddingTokens=bare).SerializeToString()))
        except Exception as e:                       # noqa: BLE001 — the empty text refused
            log(f"{self.backend.name}: it does not embed token ids ({type(e).__name__}: {e}); "
                f"an over-long input is cut as text")
            return specials, False
        same = (by_ids.prompt_tokens == embedded.prompt_tokens and len(embedded.embeddings) > 0
                and array("f", by_ids.embeddings).tobytes()
                == array("f", embedded.embeddings).tobytes())
        log(f"{self.backend.name}: it embeds token ids; an over-long input is sent as its "
            f"first tokens" if same else
            f"{self.backend.name}: its vector of a text's token ids is not the text's "
            f"({by_ids.prompt_tokens} token(s) for {embedded.prompt_tokens}); an over-long "
            f"input is cut as text")
        return specials, same

    def _reprobe(self, state: Loaded, call: Callable[[str, bytes], bytes]) -> Loaded:
        """`state` with its tokens counted, where the load's probe failed on a
        passing fault and a probe now counts them (`REPROBE_EVERY_S`); `state`
        as it is otherwise. The probe is the load's own (`_probe`): the same
        text, the same two calls, so a load probed late is the load probed at
        once. The load in force is replaced by it, for every later input."""
        with self._reprobe_lock:
            if self.loaded is not state:
                done = self._reprobed
                return done[1] if done is not None and done[0] is state else state
            now = time.monotonic()
            if now - self._reprobed_at < REPROBE_EVERY_S:
                return state
            self._reprobed_at = now
            canon = self._load_canon
            on_demand = declares_on_demand(canon.options.get("Options")) if canon is not None else False
            specials, token_ids = self._probe(call, on_demand=on_demand)
            if specials is None:
                return state
            counted = dc_replace(state, specials=specials, token_ids=token_ids)
            self.loaded, self._reprobed = counted, (state, counted)
            log(f"{self.backend.name}: its tokens are counted now, at a later probe "
                f"({specials} special token(s)): inputs with a window are cut again")
            return counted

    def _same_load(self, state: Loaded) -> bool:
        """Whether `state` is still the load in force: itself, or the load it
        was before a later probe counted its tokens (`_reprobe`)."""
        loaded, done = self.loaded, self._reprobed
        return loaded is state or (done is not None and done[0] is state and loaded is done[1])

    def _tokens(self, call, req, text: str) -> list[int]:
        q = self.pb.PredictOptions()
        q.CopyFrom(req)                              # the model's identity, as asked
        q.Embeddings, q.Prompt = "", text
        return list(self.pb.TokenizationResponse.FromString(
            call(TOKENIZE, q.SerializeToString())).tokens)

    def _cut(self, state: Loaded, call, req, form: str, content, window: int, *,
             bounded: bool = True) -> tuple[str | list[int] | None, int | None]:
        """`(what to forward, the tokens it must be embedded as)` for an input
        whose tag names `window`: a text, or — from a backend that embeds token
        ids — the first tokens themselves. None for a pair or a backend that
        cuts itself: the content goes as it is, and the count is not known.
        `(the text, None)` for a text `token_bound` keeps under the window:
        whole, its count not asked."""
        if self.cfg.cuts == CONTEXT_SIZE:
            if state.context_size and window != state.context_size:
                raise Refusal("FAILED_PRECONDITION",
                              f"VeGa: {self.backend.name} cuts every input at its context_size "
                              f"of {state.context_size} tokens and this one is to be cut at "
                              f"{window}: the model's context_size is the space's ctx")
            return None, None
        if form == vtag.PAIR:
            raise Refusal("FAILED_PRECONDITION",
                          f"VeGa: {self.backend.name} cannot cut a pair at a window; a pair "
                          f"model is served by a backend that cuts it itself")
        if state.specials is None and call is not None and self._probe_transient:
            state = self._reprobe(state, call)
        if state.specials is None or call is None:
            raise Refusal("FAILED_PRECONDITION",
                          f"VeGa: {self.backend.name}'s tokens could not be counted at load, "
                          f"so no input is cut to a window here")
        # llama.cpp refuses an input that FILLS its context (`n_tokens >= n_ctx`,
        # "request (8192 tokens) exceeds the available context size (8192
        # tokens)", the node 2026-10-18): a full window needs a larger context
        if state.context_size and window >= state.context_size:
            raise Refusal("FAILED_PRECONDITION",
                          f"VeGa: a window of {window} tokens needs a context_size above it — "
                          f"llama.cpp embeds at most context_size − 1 tokens, and this model's "
                          f"is {state.context_size}")
        # A TEXT ITS BYTES KEEP UNDER THE WINDOW is sent whole without being
        # counted (2026-10-30): the TokenizeString round trip was 10.7 % of
        # bge-m3's embedding() for wikipedia's chunks (median 364 characters),
        # ~4.5 ms of ~42 (München, py-spy). The text sent is the same, and so
        # are its bytes; only the exact count check gives way to the window's
        # (`embedding`). `bounded=False` is the by-the-book cut, always counted.
        if bounded and token_bound(content) + state.specials <= window:
            return content, None
        tokens = self._tokens(call, req, content)
        if len(tokens) + state.specials <= window:
            return content, len(tokens) + state.specials
        keep = window - state.specials
        if keep < 1:
            raise Refusal("INVALID_ARGUMENT", f"{vtag.INPUT_MARK} has a window of {window} "
                                              f"tokens, not more than the model's special ones")
        want = tokens[:keep]
        # 0. THE TOKENS THEMSELVES, where the backend embeds token ids: 09 §9.3's
        # cut as the book makes it — tokenize, keep the first, embed those — with
        # no text to find. The two ways below are for a backend that takes text
        # only, and some inputs have no text with exactly those tokens (3 of 512
        # on llama.cpp at 1,024, the AMD peer, 2026-10-18)
        if state.token_ids:
            return want, keep + state.specials
        # 1. A PREFIX OF THE INPUT ITSELF: the longest whose tokens are at most
        # `keep`, then a few shorter, each checked to be exactly the first
        # `keep`. SentencePiece keeps its pieces NORMALISED (full-width
        # punctuation, whitespace), so pieces read back are not the input's
        # text — on bge-m3 and the calibration set, 18 of 189 cuts at 1,024
        # failed that way, all of them CJK (2026-10-18)
        lo, hi = 0, len(content)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if len(self._tokens(call, req, content[:mid])) <= keep:
                lo = mid
            else:
                hi = mid - 1
        for end in range(lo, max(0, lo - 8), -1):
            if self._tokens(call, req, content[:end]) == want:
                return content[:end], keep + state.specials
        # 2. THE PIECES READ BACK: where no prefix has exactly those tokens — a
        # word segmented otherwise once cut (11 of 189 at 1,024, all Latin);
        # the two together cut all 622 of that day's over-long inputs exactly
        try:
            text = self.pb.DetokenizeResponse.FromString(call(DETOKENIZE, self.pb.DetokenizeRequest(
                tokens=want).SerializeToString())).content
        except Exception:                            # noqa: BLE001 — DecodeError, UTF-8
            # the cut falls inside a character spelled as byte tokens: its
            # pieces are not text, and no text has exactly those tokens
            raise Refusal("INVALID_ARGUMENT", f"{vtag.INPUT_MARK} cannot be cut at {window} "
                                              f"tokens exactly: the cut falls inside a "
                                              f"character") from None
        # THE TEXT WHOSE TOKENS ARE THE FIRST `keep` — the vector is a function
        # of the tokens alone, so any such text gives the by-the-book vector.
        # The pieces joined, without the leading space a word-start piece reads
        # back with when the input itself does not begin with one, else as read.
        seen: list[str] = []
        for c in ((text[1:] if text[:1] == " " and content[:1] != " " else text), text,
                  text.lstrip()):
            if c and c not in seen:
                seen.append(c)
                if self._tokens(call, req, c) == want:
                    return c, keep + state.specials
        raise Refusal("INVALID_ARGUMENT", f"{vtag.INPUT_MARK} cannot be cut at {window} tokens "
                                          f"exactly: no text reads back as its first {keep}")

    @staticmethod
    def _shape(req, content: str, cut) -> None:
        """A text's request as its cut says: the first tokens and no text, the
        text cut, or the text whole (`cut` None)."""
        if isinstance(cut, list):                    # the first tokens, and no text beside them
            req.Embeddings = ""
            req.EmbeddingTokens.extend(cut)
        else:
            req.Embeddings = content if cut is None else cut

    def embedding(self, raw: bytes, forward: Callable[[bytes], bytes],
                  call: Callable[[str, bytes], bytes] | None = None) -> bytes:
        state = self.loaded
        if state is None:
            raise Refusal("FAILED_PRECONDITION", "VeGa: no run is stated for this backend (not "
                                                 "loaded, or its load could not be stated); no "
                                                 "vector goes out without one")
        try:
            req = self.pb.PredictOptions.FromString(raw)
        except Exception:                            # noqa: BLE001 — protobuf's DecodeError
            raise Refusal("INVALID_ARGUMENT", "VeGa: the request is not a PredictOptions") from None
        if len(req.EmbeddingTokens):
            raise Refusal("INVALID_ARGUMENT", "VeGa: token ids carry no tag; send the tagged text")
        if any(len(getattr(req, f, ())) for f in ("Images", "Videos", "Audios")):
            raise Refusal("INVALID_ARGUMENT", "VeGa: media beside the tag are named by no digest; "
                                              "an image travels inside its tag (the image form)")
        if vtag.is_batch(req.Embeddings):
            return self._batch(state, req, forward, call)
        answer, result, receipt, tell_now = self._one(state, req, forward, call)
        try:
            self.receipts.deliver(receipt, state.run_id, state.run)
        except Unavailable as e:
            raise Refusal("UNAVAILABLE", f"VeGa unavailable: the receipt was not "
                                         f"acknowledged: {e}") from None
        except ReceiptRefused as e:
            raise Refusal("INTERNAL", f"VeGa: the receipts service refused the receipt: "
                                      f"{e}") from None
        if self.passes is not None and self.passes.run_id == state.run_id:
            self._passes_note(int(result.prompt_tokens))
        if tell_now and not self._keeps_off:
            self._keeps_flush()                      # a gate counts on it: before the vector
        return answer                                # only now: the receipt is held

    def _batch(self, state: Loaded, req: Any, forward: Callable[[bytes], bytes],
               call: Callable[[str, bytes], bytes] | None) -> bytes:
        """A VEGA/2 batch (docs/notes/vega-batch.md): each item embedded by
        `_one` IN ORDER, one backend call each — the decode is still one text
        at a time, so the bytes are VEGA/1's — then every item's receipt in ONE
        intake line, acknowledged before the answer: the items' vectors
        concatenated, as one final vector LocalAI passes through as it is.
        One item refused refuses the batch, as LocalAI's loop does."""
        try:
            items = vtag.parse_batch(req.Embeddings)
        except vtag.TagError as e:
            raise Refusal("INVALID_ARGUMENT", f"VeGa: {e}") from None
        base = req.SerializeToString()
        vectors: list[float] = []
        receipts: list[dict[str, str]] = []
        tokens: list[int] = []
        tell = False
        width: int | None = None
        for tid, form, content, window in items:
            one = self.pb.PredictOptions.FromString(base)
            one.Embeddings = vtag.tag(form, content, id=tid, window=window)[1]
            _answer, result, receipt, tell_now = self._one(state, one, forward, call)
            got = list(result.embeddings)
            if width is None:
                width = len(got)
            elif len(got) != width:
                raise Refusal("INTERNAL", f"VeGa: the backend answered vectors of {width} and "
                                          f"{len(got)} components in one batch; the answer "
                                          f"could not be split")
            vectors.extend(got)
            receipts.append(receipt)
            tokens.append(int(result.prompt_tokens))
            tell = tell or tell_now
        if not self._same_load(state) or self.child.pid != state.pid or not self.child.alive():
            raise Refusal("UNAVAILABLE", "VeGa unavailable: the backend was reloaded while it "
                                         "answered; ask again")
        try:
            self.receipts.deliver_many(receipts, state.run_id, state.run)
        except Unavailable as e:
            raise Refusal("UNAVAILABLE", f"VeGa unavailable: the receipts were not "
                                         f"acknowledged: {e}") from None
        except ReceiptRefused as e:
            raise Refusal("INTERNAL", f"VeGa: the receipts service refused the receipts: "
                                      f"{e}") from None
        if self.passes is not None and self.passes.run_id == state.run_id:
            for n in tokens:
                self._passes_note(n)
        if tell and not self._keeps_off:
            self._keeps_flush()
        # ONE FINAL VECTOR of every item's components: LocalAI passes a final
        # layout through as it is (its pooling is for a per-token one only)
        out = self.pb.EmbeddingResult(embeddings=vectors, tokens=1, dim=len(vectors),
                                      prompt_tokens=sum(tokens),
                                      layout=self.pb.EMBEDDING_LAYOUT_FINAL)
        return out.SerializeToString()

    def _one(self, state: Loaded, req: Any, forward: Callable[[bytes], bytes],
             call: Callable[[str, bytes], bytes] | None) -> tuple[bytes, Any, dict[str, str], bool]:
        """One tagged input embedded and checked: `(the backend's answer, its
        result, the receipt to deliver, whether the keeps count is told now)`.
        Nothing is delivered here: the caller delivers the receipt (one, or a
        batch's together) before any vector goes out."""
        try:
            tid, form, content, window = vtag.parse_window(req.Embeddings)
        except vtag.TagError as e:
            raise Refusal("INVALID_ARGUMENT", f"VeGa: {e}") from None
        cut, expect = (self._cut(state, call, req, form, content, window)
                       if window is not None else (None, None))
        if form == vtag.PAIR:
            if not state.pairs:
                raise Refusal("INVALID_ARGUMENT",
                              f"VeGa: a text pair, to {self.backend.name} loaded without "
                              f"{PAIRS_OPTION}; a pair is never flattened into one string")
            req.Embeddings = vtag.backend_pair(*content)
        elif form == vtag.IMAGE:
            # THE IMAGE FORM: its bytes were checked against their SHA-256 by
            # the parse; the engine puts the image after the text
            if not state.images:
                raise Refusal("INVALID_ARGUMENT",
                              f"VeGa: an image, to {self.backend.name} loaded without a projector "
                              f"(MMProj); an image is embedded only by a load whose weights "
                              f"digest names one")
            if vtag.PAIR_MARK in content.text:
                raise Refusal("INVALID_ARGUMENT", f"VeGa: a text carries the pair marker "
                                                  f"{vtag.PAIR_MARK!r}, which only VeGa writes")
            req.Embeddings = content.text
            req.Images.append(base64.b64encode(content.png).decode("ascii"))
        elif vtag.PAIR_MARK in content:
            raise Refusal("INVALID_ARGUMENT", f"VeGa: a text carries the pair marker "
                                              f"{vtag.PAIR_MARK!r}, which only VeGa writes")
        asked = req.SerializeToString()              # before the cut: the redo starts here
        if form == vtag.TEXT:
            self._shape(req, content, cut)
        # the call, counted against the load's keep (`KeepCount`)
        count = self.keeps if self.keeps is not None and self.keeps.run_id == state.run_id else None
        gap = count.send() if count is not None else None
        try:
            answer = forward(req.SerializeToString())
            result = self.pb.EmbeddingResult.FromString(answer)
            # sent whole uncounted (`token_bound`), yet over the window: the bound
            # was beaten, so the input is cut by the book and asked again
            if (window is not None and form != vtag.PAIR and expect is None and cut is not None
                    and result.prompt_tokens > window):
                log(f"{self.backend.name}: an input of {len(content)} character(s) bound under "
                    f"its window of {window} was embedded as {result.prompt_tokens} tokens; "
                    f"cut by its tokens and asked again")
                req = self.pb.PredictOptions.FromString(asked)
                cut, expect = self._cut(state, call, req, form, content, window, bounded=False)
                self._shape(req, content, cut)
                answer = forward(req.SerializeToString())
                result = self.pb.EmbeddingResult.FromString(answer)
        except BaseException as e:
            if count is not None:
                discarded = canary_refused(e)
                n = count.failed_call(canary=discarded)
                if discarded:
                    log(f"{self.backend.name}: A CONTEXT DID NOT REPRODUCE ITS CANARY and was "
                        f"discarded ({n} since the load); the call is refused and can be asked "
                        f"again (counted for VeGa, GET /vega/keeps)")
                    if not self._keeps_off:
                        self._keeps_flush()          # at once: this is what the count is for
            raise
        # what the backend said beside the answer that goes out (`forward`
        # keeps the last answer's trailing metadata)
        tell_now = count is not None and count.answered(
            gap, request_keep_ms(req), created_us(getattr(forward, "trailing", None)))
        if result.layout == self.pb.EMBEDDING_LAYOUT_PER_TOKEN:
            raise Refusal("FAILED_PRECONDITION",
                          "VeGa: the backend answered per-token vectors, which LocalAI would "
                          "pool itself — a vector no receipt can name; pool in the backend")
        # THE CUT, CHECKED ON THE ANSWER: the tokens the backend says it embedded
        if expect is not None and result.prompt_tokens != expect:
            raise Refusal("INTERNAL", f"VeGa: the backend embedded {result.prompt_tokens} "
                                      f"token(s) of an input cut to {expect}")
        if window is not None and result.prompt_tokens > window:
            raise Refusal("INTERNAL", f"VeGa: the backend embedded {result.prompt_tokens} "
                                      f"tokens of an input whose window is {window}")
        if not self._same_load(state) or self.child.pid != state.pid or not self.child.alive():
            raise Refusal("UNAVAILABLE", "VeGa unavailable: the backend was reloaded while it "
                                         "answered; ask again")
        receipt = {"id": tid, "run_id": state.run_id,
                   "input_digest": vtag.input_digest(form, content, window),
                   "vector_digest": vtag.vector_digest(list(result.embeddings))}
        return answer, result, receipt, bool(tell_now)


def token_bound(text: str) -> int:
    """At most how many tokens a tokenizer makes of `text`, before its
    special tokens: the UTF-8 bytes of the text in the longest of its
    normalised forms, plus one for SentencePiece's dummy prefix. Each token
    covers at least one byte of the text as its tokenizer normalises it:
    byte-level BPE, SentencePiece with or without byte fallback, WordPiece.
    A text whose bound is under its window is not tokenized to be counted
    (`Gate._cut`). And if a tokenizer ever beats the bound, the answer says
    so (`prompt_tokens` over the window) and the input is cut by the book
    and asked again (`Gate.embedding`), so a wrong bound costs a request,
    never a vector."""
    if text.isascii():
        return len(text) + 1
    return max(len(unicodedata.normalize(f, text).encode())
               for f in ("NFC", "NFD", "NFKC", "NFKD")) + 1


# ---- gRPC: the two methods, and everything else as bytes --------------------------------

#: Above this, grpcio's `time_remaining()` means "no deadline": it reports
#: 9.2e18 s for a call that set none, and passed on as a timeout that overflows
#: into a deadline already past. LocalAI v4.11.0 sets none on LoadModel or
#: Embedding, so every load failed DEADLINE_EXCEEDED at once (the node,
#: 2026-10-08, docs/notes/vega.md §10).
NO_DEADLINE_S = 100 * 365 * 24 * 3600.0


def remaining(context: Any) -> float | None:
    """The caller's deadline as a timeout for the forwarded call; None = none."""
    t = context.time_remaining()
    return None if t is None or t > NO_DEADLINE_S else t


def _status_name(e: BaseException) -> str:
    """A gRPC error's status name ("UNIMPLEMENTED"); "" for anything else."""
    code = getattr(e, "code", None)
    try:
        got = code() if callable(code) else code
    except Exception:                                # noqa: BLE001 — a status, never a fault
        return ""
    return str(getattr(got, "name", got or ""))


def _forwardable(metadata: Iterable[tuple[str, Any]] | None) -> list[tuple[str, Any]]:
    return [(k, v) for k, v in (metadata or ())
            if not (k.startswith(":") or k.startswith("grpc-") or k == "user-agent")]


class Proxy:
    def __init__(self, gate: Gate, channel: Any, grpc_mod: Any) -> None:
        self.gate, self.channel, self.grpc = gate, channel, grpc_mod

    def _abort_from(self, e: Any, context: Any) -> None:
        context.set_trailing_metadata(tuple(_forwardable(e.trailing_metadata())))
        context.abort(e.code(), e.details() or "")

    def _unary(self, method: str, intercept: Callable[..., bytes]):
        call = self.channel.unary_unary(method)       # no serializers: bytes both ways
        grpc, channel = self.grpc, self.channel

        def behaviour(raw: bytes, context: Any) -> bytes:
            def forward(request: bytes) -> bytes:
                response, c = call.with_call(request, metadata=_forwardable(
                    context.invocation_metadata()), timeout=remaining(context))
                # kept for the gate too: what the backend said beside its answer
                forward.trailing = tuple(_forwardable(c.trailing_metadata()))
                context.set_trailing_metadata(forward.trailing)
                return response
            forward.trailing = ()

            def other(name: str, request: bytes) -> bytes:
                """Another of the backend's methods, inside this call: its
                metadata (the backend's auth) and its deadline."""
                return channel.unary_unary(name)(request, metadata=_forwardable(
                    context.invocation_metadata()), timeout=remaining(context))
            try:
                return intercept(raw, forward, other)
            except grpc.RpcError as e:
                self._abort_from(e, context)
            except Refusal as e:
                context.abort(getattr(grpc.StatusCode, e.code), str(e))
            except Exception as e:                    # noqa: BLE001 — said to LocalAI
                log(f"{method}: {type(e).__name__}: {e}")
                context.abort(grpc.StatusCode.INTERNAL, f"VeGa: {type(e).__name__}: {e}")

        return grpc.unary_unary_rpc_method_handler(behaviour)

    def _stream(self, method: str):
        call = self.channel.stream_stream(method)
        grpc = self.grpc

        def behaviour(requests: Any, context: Any):
            upstream = call(requests, metadata=_forwardable(context.invocation_metadata()),
                            timeout=remaining(context))
            context.add_callback(upstream.cancel)
            try:
                head = _forwardable(upstream.initial_metadata())
                if head:
                    context.send_initial_metadata(tuple(head))
                for response in upstream:
                    yield response
                context.set_trailing_metadata(tuple(_forwardable(upstream.trailing_metadata())))
            except grpc.RpcError as e:
                self._abort_from(e, context)

        return grpc.stream_stream_rpc_method_handler(behaviour)

    def handler(self) -> Any:
        proxy, grpc = self, self.grpc
        intercepted = {LOAD: proxy._unary(LOAD, proxy.gate.load_model),
                       EMBED: proxy._unary(EMBED, proxy.gate.embedding)}

        class Handler(grpc.GenericRpcHandler):
            def service(self, details: Any) -> Any:
                return intercepted.get(details.method) or proxy._stream(details.method)

        return Handler()


@dataclass
class Running:
    server: Any
    child: Child
    channel: Any
    gate: Gate
    port: int

    def stop(self, grace: float = GRACE_S, own_exit_s: float = 0.0) -> None:
        """The whole stop within `grace`: what the call in progress took of it
        is not given again to the backend."""
        end = time.monotonic() + grace
        self.server.stop(grace).wait()
        self.gate.stop_telling()                     # before the client closes: no load told after it
        self.channel.close()
        self.gate.receipts.close()
        self.child.stop(max(0.0, end - time.monotonic()), own_exit_s)


def serve(cfg: Config, address: str, *, pb: Any, interceptors: Iterable[Any] = (),
          environ: Mapping[str, str] | None = None,
          receipt_timeout_s: float = RECEIPT_TIMEOUT_S, **gate_kw: Any) -> Running:
    """Start the real backend and the proxy in front of it."""
    import grpc
    backend = real_backend(cfg.backend)
    child = Child(backend.run_sh, environ=environ)
    sizes = [("grpc.max_send_message_length", MAX_MESSAGE),
             ("grpc.max_receive_message_length", MAX_MESSAGE)]
    # The child takes seconds to listen; the channel must not back off for
    # minutes meanwhile (gRPC's default goes to 120 s between attempts).
    channel = grpc.insecure_channel(
        f"127.0.0.1:{child.port}",
        options=sizes + [("grpc.initial_reconnect_backoff_ms", 100),
                         ("grpc.min_reconnect_backoff_ms", 100),
                         ("grpc.max_reconnect_backoff_ms", 1000)])
    gate = Gate(cfg, backend, child, ReceiptClient(cfg.socket, receipt_timeout_s), pb,
                environ=environ, **gate_kw)
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=WORKERS), options=sizes,
                         interceptors=list(interceptors))
    server.add_generic_rpc_handlers((Proxy(gate, channel, grpc).handler(),))
    port = server.add_insecure_port(address)
    server.start()
    log(f"{backend.name} behind VeGa: listening on port {port}, the backend on "
        f"127.0.0.1:{child.port} (pid {child.pid})")
    return Running(server, child, channel, gate, port)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(allow_abbrev=False)
    p.add_argument("--addr", required=True, help="where LocalAI reaches it: host:port")
    addr = p.parse_args(sys.argv[1:] if argv is None else argv).addr
    # vega.json sits in the package, and the package in LocalAI's backends
    # path beside the real backend: a relative `backend` is read from there
    cfg_path = Path(os.environ.get(CONFIG_VARIABLE)
                    or Path(__file__).resolve().parent / "vega.json").resolve()
    try:
        cfg = load_config(cfg_path, backends_root=cfg_path.parent.parent)
        real_backend(cfg.backend)                    # refuse now, not at the first load
    except (ConfigError, loadopts.Unstatable) as e:
        log(f"refusing to start: {e}")
        return 2
    import backend_pb2
    from grpc_auth import TokenAuthInterceptor      # LocalAI's, the release's own
    from parent_watch import start_parent_death_watcher

    # LocalAI's backstop: a wrapper whose LocalAI died ends itself, and its
    # child — which watches the wrapper the same way — after it. NOT LocalAI's
    # model-identity interceptor: it reads decoded requests, and this proxy
    # passes bytes; the real backend enforces it on the same bytes.
    start_parent_death_watcher()
    token = os.environ.get("LOCALAI_GRPC_AUTH_TOKEN", "")
    try:
        running = serve(cfg, addr, pb=backend_pb2,
                        interceptors=[TokenAuthInterceptor(token)] if token else [])
    except (loadopts.Unstatable, OSError) as e:
        log(f"refusing to start: {e}")
        return 2
    stop = threading.Event()
    code = [0]

    def child_died() -> None:
        running.child.proc.wait()
        if not stop.is_set():
            log(f"the backend exited with {running.child.proc.returncode}; stopping")
            code[0] = 1
            stop.set()

    threading.Thread(target=child_died, name="vega-child", daemon=True).start()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    stop.wait()
    # a signal that stopped this process reached the backend too (`OWN_EXIT_S`)
    running.stop(GRACE_S, OWN_EXIT_S)
    return code[0]


if __name__ == "__main__":
    sys.exit(main())
