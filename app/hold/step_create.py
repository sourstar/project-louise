"""`hold collection create step --of <source> --name <local name>`: a
STEP-SISTER made by the node (RULE 2: the creator chooses her local name and
nothing else; 02 §2.7, 09 §9.3 version 13, docs/notes/derived-reading-amendment.md).

What the node determines:
- her SOURCE: the held collection named, its `collection_id` and its latest
  snapshot (`step_of.collection_id`, `step_of.snapshot`);
- her SPACE: the source's, byte for byte — the same encoder, chunker and
  calibration set, so her `space_id` is the source's and her calibration
  member is the source's bytes (RULE 1: copied by `complete_members`, never
  re-embedded);
- her METHOD: the describer `[models] image_to_text` names, from its LOAD IN
  FORCE as VeGa states it (`GET /vega/loads?model=<its LocalAI name>`, then
  `/vega/runs/<run_id>` verified against the id; Architecture, 2026-11-29):
  its engine block and its load's weights digest, the projector a member; its model file's sha256 as the node
  serves it (`/api/models/edit`, option B); its LABEL, the name of the
  weights file that model file loads (`parameters.model` without `.gguf`;
  operator, 2026-12-06, "Option C": a describer on Qwen4's weights, so the
  label is never a platform constant); her PROMPT, her source's own
  (its plugin's `describe_prompt`; operator, 2026-12-07: "each source
  supplies its own prompt, with an operator option"), the platform's
  (`describe/method.json`) where the source supplies none, or the operator's
  file (`--prompt-file`, the command line only), said at create; the
  platform's decoding and input (`describe/method.json`); the read set's id;
- her LICENCE: the stricter of her source's and her method's (app/engines/licensing.py).

The describer's binding settings (derived-reading-amendment.md §9) are
checked on the stated run BEFORE anything is made: `parallel:1` and the
prompt cache off in its options, its vendor's reproducibility mode in its env
(invariant 12). Seed, temperature 0 and `cache_prompt` false are sent with
every reading (app/hold/describer.py).
"""
from __future__ import annotations

import hashlib
import json
import secrets
from pathlib import Path
from typing import Any, Callable

from . import codex as cx, read_set
from .codex import Codex, CodexError

#: the platform's default method, beside the read set (Dockerfile `COPY describe`)
METHOD_DEFAULTS = read_set.SETS_DIR / "method.json"

#: the vendor's reproducibility mode a describer's env must carry (CLAUDE.md
#: invariant 12), by the device the run names
VENDOR_MODES = (("Intel", "GGML_SYCL_ENABLE_DNN", "0"),
                ("AMD", "ROCBLAS_DEFAULT_ATOMICS_MODE", "0"),
                ("Radeon", "ROCBLAS_DEFAULT_ATOMICS_MODE", "0"))


def defaults(path: Path | None = None) -> dict[str, Any]:
    d = json.loads(Path(path or METHOD_DEFAULTS).read_text(encoding="utf-8"))
    for k in ("prompt", "decoding", "input"):
        if k not in d:
            raise CodexError(f"describe/method.json names no {k!r}")
    return d


def label_of(weights: str | None, model: str) -> str:
    """The describer's label for people (`step_of.method.model.label`, her
    title's "described by …"): the name of the weights file its model file
    loads, without `.gguf`. Read from the model file as served, never typed:
    a label from a platform file named the 3.6-35B whatever model read."""
    name = (weights or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    if name.lower().endswith(".gguf"):
        name = name[:-5]
    if not name:
        raise CodexError(f"the describer {model}'s model file names no weights (`parameters.model`): "
                         f"her label is the name of the weights file it loads")
    return name


def describer_label(server: str, model: str, *, get=None) -> str:
    """`label_of` the describer's model file as the node serves it
    (`/api/models/edit/<model>`, the file `served_digest` pins)."""
    from . import model_pass
    try:
        mf = model_pass.model_file(server, model, get=get)
    except Exception as e:                               # said, nothing made
        raise CodexError(f"the describer {model}'s model file could not be read: "
                         f"{type(e).__name__}: {e}") from e
    return label_of(mf.weights, model)


def _options(engine: dict[str, Any]) -> list[str]:
    opts = (engine.get("options") or {}).get("Options") or []
    return [str(o) for o in opts]


def slots_of(engine: dict[str, Any]) -> int:
    """The server's slots, from `parallel:<n>` in its load options (1 when
    unstated, llama.cpp's default)."""
    for o in _options(engine):
        if o.startswith("parallel:"):
            return int(o.split(":", 1)[1])
    return 1


def binding_settings_missing(engine: dict[str, Any]) -> list[str]:
    """What the stated run lacks of the describer's binding settings (§9), in
    plain words; [] when it has them all."""
    missing = []
    opts = _options(engine)
    if slots_of(engine) != 1:
        missing.append(f"one slot (`parallel:1` in the model's options; it runs {slots_of(engine)}, "
                       f"and batch invariance is not measured)")
    if "cache_ram:0" not in opts:
        missing.append("the prompt cache off (`cache_ram:0` in the model's options)")
    device = str(engine.get("device") or "")
    env = engine.get("env") or {}
    for vendor, var, value in VENDOR_MODES:
        if vendor.lower() in device.lower() and str(env.get(var)) != value:
            missing.append(f"{var}={value} in the model's env ({device}; invariant 12)")
    return missing


def method(run: Any, *, config: str, label: str, set_id: str,
           precision: str, settings: dict[str, Any],
           check_fields: dict[str, Any] | None = None) -> dict[str, Any]:
    """`step_of.method` (09 §9.3) from the describer's stated run and the
    platform's defaults; with the platform's correction prompt and the
    source's record fields, its attribution check (`check`, operator,
    2026-12-06, "B")."""
    prompt = settings["prompt"]
    dec = settings["decoding"]
    inp = settings["input"]
    out = {"kind": "model", "mode": "describe",
            "model": {"weights": run.weights, "precision": precision,
                      "label": label},
            "engine": run.engine,
            "prompt": {"sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(), "text": prompt},
            "decoding": {"temperature": 0, "seed": int(dec["seed"]),
                         "max_tokens": int(dec["max_tokens"]), "top_k": 1},
            "input": {"max_side": int(inp["max_side"]), "format": inp["format"],
                      "resizer": inp.get("resizer") or _resizer()},
            "set": set_id, "config": config}
    chk = settings.get("check")
    if chk:
        from . import attribution
        text = chk["prompt"]
        out["check"] = {"version": attribution.VERSION,
                        "fields": dict(check_fields or attribution.DEFAULT_FIELDS),
                        "prompt": {"sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                                   "text": text}}
    return out


def attribution_fields(plugin_name: str | None) -> dict[str, Any] | None:
    """The record paths the source's plugin states for its makers and date
    (`attribution_fields`), else None (the check's defaults: §9.5's own
    `creators` and `date`)."""
    from app.engines.collections import PLUGIN_REGISTRY
    plugin = PLUGIN_REGISTRY.get(plugin_name) if plugin_name else None
    f = getattr(plugin, "attribution_fields", None)
    return dict(f) if isinstance(f, dict) else None


def describe_prompt(plugin_name: str | None) -> str | None:
    """The prompt the source's plugin supplies for describing its figures
    (`describe_prompt`; operator, 2026-12-07: "each source supplies its own
    prompt"), else None: an art museum's objects and a legal act's diagrams
    are not described by one prompt."""
    from app.engines.collections import PLUGIN_REGISTRY
    plugin = PLUGIN_REGISTRY.get(plugin_name) if plugin_name else None
    p = getattr(plugin, "describe_prompt", None)
    return p if isinstance(p, str) and p.strip() else None


def prompt_file(path: str | Path) -> str:
    """The operator's prompt (`create step --prompt-file`): the file's UTF-8
    text, its surrounding whitespace removed (a file ends with a newline the
    prompt does not mean), byte-exact from there on in her Codex."""
    try:
        text = Path(path).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as e:
        raise CodexError(f"--prompt-file {path} could not be read as UTF-8 text: "
                         f"{type(e).__name__}: {e}") from e
    if not text:
        raise CodexError(f"--prompt-file {path} is empty: her method needs a prompt")
    return text


def choose_prompt(plugin_name: str | None, platform: str, *,
                  operator: str | None = None) -> tuple[str, str]:
    """Her method's prompt and, in plain words, whose it is: the operator's
    file where given, else her source's own, else the platform's."""
    if operator is not None:
        return operator, "the operator's file (--prompt-file)"
    own = describe_prompt(plugin_name)
    if own is not None:
        return own, f"{plugin_name}'s own"
    return platform, (f"the platform's default: {plugin_name or 'her source'} recommends none of its "
                      f"own (its plugin's describe_prompt would)")


def _resizer() -> str:
    from .describer import resizer_name
    return resizer_name()


def codex_dict(source: Codex, snapshot: str, method_: dict[str, Any], *, label: str,
               nonce: str | None = None, privacy: str | None = None) -> dict[str, Any]:
    """Her Codex, from her source's: the same space and layers (so the same
    `space_id`), her own plugin, origin, record line, checks and `step_of`.
    Her privacy is her source's, or `privacy` where given — but RAGE decides
    it for a source whose pictures are origin-only (`origin_only.
    derived_privacy`: "never-share", a looser one asked refused)."""
    from app.rage import origin_only
    from app.engines.licensing import STEP_TERMS_CLASS, combined_terms_sha256, step_terms_sha256, stricter
    from app.plugins.step import source as step_source
    d = json.loads(source.canonical())
    d.pop("collection_id", None)
    d.pop("space_id", None)
    d.update(version=cx.STEP_VERSION, plugin=cx.STEP_PLUGIN, record_line=1)
    if isinstance(d.get("space"), dict):
        # HER SPACE IS HER SOURCE'S TEXT SPACE (2026-12-17: `create step --of
        # met` refused, "space: unknown field(s) figures", the Met re-created
        # at Codex 16 with a figures side). She holds readings, text: she
        # makes no figure vector, and a step-sister's Codex has no figures
        # side. Her space_id is the source's without it — one of the
        # source's `admitted_spaces` (A1m: the same document vectors byte
        # for byte), so her vectors and her source's text vectors are one space
        d["space"].pop("figures", None)
    d["origin"] = dict(d["origin"], spec={"source_id": cx.STEP_PLUGIN,
                                          "nonce": nonce or secrets.token_hex(16)},
                       unit="figure", cutoff_rule="record-date",
                       form="the read run's reading files: her method's text over each figure of "
                            "her source (app/plugins/step/source.py)",
                       jurisdiction=None)
    d["parser"] = {"id": cx.STEP_PLUGIN, "version": step_source.StepSource.PARSER_VERSION}
    d["descriptive"] = dict(d["descriptive"], title=f"{d['descriptive'].get('title') or source.plugin}"
                                                    f" — described by {label}")
    if isinstance(d.get("slicing"), dict):
        d["slicing"] = {k: v for k, v in d["slicing"].items() if k in ("container",)} | {
            "container": "jsonl"}
    v = d["validation"]
    d["validation"] = dict(v, checks=[c for c in v["checks"] if c in cx.STEP_CHECKS],
                           required=[c for c in v["required"] if c in cx.STEP_CHECKS])
    # her class is the stricter of her source's and her own licence's, ODbL
    # 1.0 (operator, 2026-12-06; yellow: share-alike), both texts in her
    # SHARD and one acknowledgement over both (09 §9.13). A green source (the
    # Met) gives a yellow step-sister: holding her asks the ODbL's ack.
    src_lic = d["license"]
    terms = [{"of": "source", "sha256": src_lic.get("terms_sha256")},
             {"of": "own", "sha256": step_terms_sha256()}]
    d["license"] = {"class": stricter(src_lic["class"], STEP_TERMS_CLASS),
                    "terms_sha256": (lambda h: f"sha256:{h}" if h else None)(
                        combined_terms_sha256(terms[0]["sha256"], terms[1]["sha256"])),
                    "terms": terms}
    d["step_of"] = {"collection_id": source.collection_id, "snapshot": snapshot, "method": method_}
    must = origin_only.derived_privacy(source, privacy)
    if must is not None or privacy is not None:
        d["privacy"] = must or privacy
    return d


# --------------------------------------------------------------------------
# what the node is asked

def warm(server: str, model: str, *, post=None) -> None:
    """Have the model server load `model`: one text-only request for one
    token, its answer discarded (nothing of it is a reading). The load goes
    through Louise's room first (`describer.warm_through_room`; München,
    2026-11-30 22:04Z): a load deferred there — it would page beside work or
    past the host's floor — raises CodexError saying why, and nothing is
    sent. Otherwise never raises: the load check that follows says what is
    wrong. An injected `post` (a test's endpoint) has no runner to ask."""
    if post is None:
        from app.engines import httpc, model_load

        from .describer import warm_through_room
        post = httpc.post
        try:
            warm_through_room(server, model, post)
        except model_load.LoadDeferred as e:
            raise CodexError(f"the describer {model} is not loaded now: {e}") from e
        except Exception:                                # noqa: BLE001 — the request below loads it, as before
            pass
    try:
        post(f"{server.rstrip('/')}/v1/chat/completions", timeout=600.0,
             json={"model": model, "max_tokens": 1, "temperature": 0, "stream": False,
                   "messages": [{"role": "user", "content": "ok"}]})
    except Exception:                                    # noqa: BLE001 — said by the check after
        pass


def load_in_force(server: str, model: str, vega_url: str, *, get=None, post=None,
                  warm_up: bool = True):
    """The run of the describer's LOAD IN FORCE, verified against its id
    (Architecture, 2026-11-29: Tensor's `GET /vega/loads?model=<LocalAI model
    NAME>`, never the weights file — the chat 35B and the describer share one
    .gguf, so a file key could name the other's load — whose answer names the
    load's `run_id`; `/vega/runs/<run_id>` then says what it
    stands for, hashed to the id). VeGa answers 404 only for a model NOT
    LOADED (Tensor, #1048): a loaded one, idle, busy or parked, tells its load
    every 5 s, and a cold load is told before LoadModel answers. A 404 is
    therefore a describer LocalAI stopped (the watchdog, a swap) or a node
    without the route (patch 0043): it wakes the describer once (`warm`, whose
    answer comes after the load is told) and asks again; a second 404 is refused in plain words, and no step-sister record
    is written until VeGa answers."""
    from . import runs as runs_mod
    if get is None:
        from app.engines import httpc
        get = httpc.get
    base = vega_url.rstrip("/")

    def ask():
        try:
            return get(f"{base}/vega/loads", params={"model": model}, timeout=30.0)
        except Exception as e:                           # noqa: BLE001 — VeGa away: said so
            raise CodexError(f"VeGa could not be asked which load serves {model}: "
                             f"{type(e).__name__}: {e}") from e
    r = ask()
    if r.status_code == 404 and warm_up:
        warm(server, model, post=post)
        r = ask()
    if r.status_code == 404:
        raise CodexError(f"VeGa names no load of {model}, even after asking the model server to "
                         f"load it: either the describer cannot load, or this node's VeGa has no "
                         f"/vega/loads yet (Tensor's #1048 and LocalAI patch 0043). No description "
                         f"is written until it names one")
    if r.status_code != 200:
        raise CodexError(f"VeGa answered HTTP {r.status_code} for the load of {model}")
    body = r.json()
    rid = body.get("run_id") if isinstance(body, dict) else None
    if not isinstance(rid, str) or not rid.startswith("sha256:"):
        raise CodexError(f"VeGa's /vega/loads names no run_id for {model}: {str(body)[:200]}")
    return runs_mod.describe(server, rid, get=get, at=f"{base}/vega/runs/{rid}")


def build(root: Path, source_name: str, *, server: str, model: str, vega_url: str,
          get=None, nonce: str | None = None, settings_path: Path | None = None,
          prompt: str | None = None, say: Callable[[str], None] | None = None) -> Codex:
    """Her Codex, every field determined by the node (module docstring) but
    the prompt an operator's file gives (`prompt`): nothing is written here.
    Refused before anything is made where the describer's stated run lacks a
    binding setting. `say` is told whose prompt her method carries."""
    from . import collection as col, seed
    from .describer import served_digest
    if get is None:
        from app.engines import httpc
        get = httpc.get
    source = col.read(root, source_name)
    if source.space is None:
        raise CodexError(f"{source_name} has no space: a step-sister lands in her source's space")
    ids = seed.snapshot_ids(root, col.name_of(root, source.collection_id))
    if not ids:
        raise CodexError(f"{source_name} holds no snapshot yet: her method reads a published "
                         f"snapshot of it (step_of.snapshot), so build {source_name}'s first")
    run = load_in_force(server, model, vega_url, get=get)
    missing = binding_settings_missing(run.engine)
    if missing:
        raise CodexError(f"the describer {model} runs without " + "; ".join(missing)
                         + ". Its model file supplies them (derived-reading-amendment.md §9)")
    settings = dict(defaults(settings_path))
    plugin = getattr(source, "plugin", None)
    settings["prompt"], whose = choose_prompt(plugin, settings["prompt"], operator=prompt)
    label = describer_label(server, model, get=get)
    m = method(run, config=served_digest(server, model, get=get)(), label=label,
               set_id=read_set.set_id(), precision=settings["precision"], settings=settings,
               check_fields=attribution_fields(plugin))
    codex = cx.from_dict(codex_dict(source, ids[-1], m, label=label, nonce=nonce))
    cx.validate(codex)
    if say is not None:
        say(f"prompt: {whose} (sha256 {m['prompt']['sha256'][:16]}…)")
    return codex
