"""`hold collection create step --of <source> --name <local name>`: a
STEP-SISTER made by the node (RULE 2: the creator chooses her local name and
nothing else; 02 §2.7, 09 §9.3 version 13, docs/notes/derived-reading-amendment.md
as amended by docs/notes/step-sister-authors-amendment.md, the operator,
2026-12-06).

What the node determines:
- her SOURCE: the held collection named, its `collection_id` and its latest
  snapshot (`step_of.collection_id`, `step_of.snapshot`), and her MODE,
  `"describe"` (`step_of.mode`);
- her SPACE: the source's, byte for byte — the same encoder, chunker and
  calibration set, so her `space_id` is the source's and her calibration
  member is the source's bytes (RULE 1: copied by `complete_members`, never
  re-embedded);
- her LICENCE: the stricter of her source's class and her own licence's, the
  ODbL 1.0 (app/licensing.py; step-sister-authors-amendment.md §6).

NO DESCRIBER IS CHOSEN OR WRITTEN AT CREATE: "This kind of step sister is only
tied to the model that embeds the description, not to the model that makes
it, since the description can also be human made" (the operator, 2026-12-06).
Who described a figure is each record's own `extra.method`
(app/plugins/step/source.py), written by the read pass.

What the read pass asks the node, kept here beside her creation: the
describer's LOAD IN FORCE as VeGa states it (`load_in_force`: `GET
/vega/loads?model=<its LocalAI name>`, then `/vega/runs/<run_id>` verified
against the id; Architecture, 2026-11-29) — its weights digest, the projector
a member, is a description's `extra.method.model`; its LABEL, the name of the
weights file its model file loads (`describer_label`; operator, 2026-12-06,
"Option C": never a platform constant) — a description's `extra.method.id`;
and the platform's default settings (`defaults`, `describe/method.json`: the
prompt, greedy decoding with a seed, the input's resize), unchecked defaults
(step-sister-authors-amendment.md §3).
"""
from __future__ import annotations

import json
import secrets
from pathlib import Path
from typing import Any

from . import codex as cx, read_set
from .codex import Codex, CodexError

#: the platform describer's default settings, beside the reference figures
#: (Dockerfile `COPY describe`)
METHOD_DEFAULTS = read_set.SETS_DIR / "method.json"


def defaults(path: Path | None = None) -> dict[str, Any]:
    """The platform describer's settings, `describe/method.json`: `prompt`,
    `decoding` `{seed, max_tokens}` (greedy) and `input` `{max_side, format}`.
    DEFAULTS, unchecked (step-sister-authors-amendment.md §3): they make the
    describer's own re-reads stable, and the prompt's sha256 is a model-made
    description's `extra.method.prompt`."""
    d = json.loads(Path(path or METHOD_DEFAULTS).read_text(encoding="utf-8"))
    for k in ("prompt", "decoding", "input"):
        if k not in d:
            raise CodexError(f"describe/method.json names no {k!r}")
    return d


def label_of(weights: str | None, model: str) -> str:
    """The describer's label for people (a description's `extra.method.id`,
    its hit's "described by …"): the name of the weights file its model file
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
    (`/api/models/edit/<model>`)."""
    from . import model_pass
    try:
        mf = model_pass.model_file(server, model, get=get)
    except Exception as e:                               # said, nothing made
        raise CodexError(f"the describer {model}'s model file could not be read: "
                         f"{type(e).__name__}: {e}") from e
    return label_of(mf.weights, model)


def codex_dict(source: Codex, snapshot: str, *, nonce: str | None = None) -> dict[str, Any]:
    """Her Codex, from her source's: the same space and layers (so the same
    `space_id`), her own plugin, origin, record line, checks and `step_of`
    `{collection_id, snapshot, mode}` — no describer (09 §9.3, 2026-12-06)."""
    from app.licensing import (
        STEP_TERMS_CLASS,
        combined_terms_sha256,
        step_terms_sha256,
        stricter,
    )
    from app.plugins.step import source as step_source
    d = json.loads(source.canonical())
    d.pop("collection_id", None)
    d.pop("space_id", None)
    d.update(version=cx.STEP_VERSION, plugin=cx.STEP_PLUGIN, record_line=1)
    d["origin"] = dict(d["origin"], spec={"source_id": cx.STEP_PLUGIN,
                                          "nonce": nonce or secrets.token_hex(16)},
                       unit="figure", cutoff_rule="record-date",
                       form="the read pass's reading files: each author's description of a figure "
                            "of her source, with its two tags (app/plugins/step/source.py)",
                       jurisdiction=None)
    d["parser"] = {"id": cx.STEP_PLUGIN, "version": step_source.StepSource.PARSER_VERSION}
    # her title names no author: each description names its own (05 §5.3)
    d["descriptive"] = dict(d["descriptive"], title=f"{d['descriptive'].get('title') or source.plugin}"
                                                    f" — described")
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
    d["step_of"] = {"collection_id": source.collection_id, "snapshot": snapshot, "mode": "describe"}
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
        from app import httpc, model_load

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
        from app import httpc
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


def build(root: Path, source_name: str, *, nonce: str | None = None) -> Codex:
    """Her Codex, every field determined by the node (module docstring):
    nothing is written here, and no describer is asked."""
    from . import collection as col, seed
    source = col.read(root, source_name)
    if source.space is None:
        raise CodexError(f"{source_name} has no space: a step-sister lands in her source's space")
    ids = seed.snapshot_ids(root, col.name_of(root, source.collection_id))
    if not ids:
        raise CodexError(f"{source_name} holds no snapshot yet: her descriptions are of a published "
                         f"snapshot of it (step_of.snapshot), so build {source_name}'s first")
    codex = cx.from_dict(codex_dict(source, ids[-1], nonce=nonce))
    cx.validate(codex)
    return codex
