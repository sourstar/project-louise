"""ONE CHAT MODEL ON THE CARD AT A TIME (operator, 2026-12-14, verbatim: "Not
more than one chat model is loaded a a time, make it permanent").

It widens 2026-11-29's "1 plus 2" — one LARGE chat model at a time, the small
ones loading beside it — to EVERY chat model: the modes' chat models (`[models]
chat_large`, `chat_small`, `chat`), the describer (`[models] image_to_text`),
the summaries' models and every candidate staged for a benchmark. Asking one
unloads the other first, whoever asks: Louise, LocalAI's own page, a script.

HOW, NOT OURS: LocalAI's own `concurrency_groups` — a model of a group is never
loaded beside another of the same group (docs/notes/localai-upstream-memory.md:
"concurrency_groups solved our 'two large chat models at once' case"). Every
chat model file names the one group, `GROUP`. STANDARD ALTERNATIVES, written
down: LocalAI's `--single-active-backend` and `--max-active-backends 1` hold
one model of ANY kind — the encoders, the reranker, MADLAD and the voices
would unload the chat model at every question — so they are not this rule.

THE GROUP KEEPS ITS NAME OF 2026-11-29, `louise-large-chat`, though it now holds
the small models too: the node's installed files, the model pass's resource
(`group:louise-large-chat`, app/hold/model_pass.py) and the describer's served
file — whose bytes are met-described's and louvre-described's method
(app/hold/describer.py `served_digest`) — all carry it. A rename would change
the three for a word, and re-read every figure.

WHAT IS A CHAT MODEL (`is_chat`): a model file named `louise-chat-*`,
`louise-describe-*` or `louise-sum-*`, or one whose `known_usecases` names
chat. Nothing else is in the group: the translator (MADLAD, `completion`), the
rerankers, the encoders, the voices — each would unload the chat model at
every question. NOR THE OCR MODELS (operator, 2026-12-21, verbatim: "these are
ocr, not chat"): a file named `louise-ocr-*` is not a chat model, whatever
uses it declares (they declare chat: it is how LocalAI serves a vision model).
NOR THE TRANSLATION MODELS (the same day, asked whether translation is chat:
"Nope"): `louise-translate-*`, `hy-mt2-*`, `index-translate-*`.

THE ROOM COUNTS IT (2026-12-21, München's 13:23Z: the 35B's room counted
the 9B as staying, and the follow-ups were dropped): a chat model's load is
given the memory of the idle chat models it evicts (app/engines/model_evict.py
`group_mates`).

ENFORCED: test (tests/test_large_chat_group.py: every staged chat model file,
models/ and gallery/, names the group, and nothing else does) and at the
worker's start (`say_outside`: the SERVED file of each chat model platform.toml
names, read as LocalAI serves it, and a line for any that names no group — a
file installed by hand, from LocalAI's page, was never staged)."""
from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

GROUP = "louise-large-chat"
PREFIXES = ("louise-chat-", "louise-describe-", "louise-sum-")
NOT_CHAT = ("louise-ocr-", "louise-translate-", "hy-mt2-", "index-translate-")


def is_chat(name: str, usecases: Iterable[str] | None = None) -> bool:
    """A chat model, by its name or by the uses its file declares; never an
    OCR or a translation model, by its name."""
    if name.startswith(NOT_CHAT):
        return False
    return name.startswith(PREFIXES) or "chat" in {str(u) for u in (usecases or ())}


def named() -> list[str]:
    """The chat models platform.toml names, each once, in a stable order:
    the three modes' chat models and the describer."""
    from ..store import config, node_mode
    out: list[str] = []
    for model in [config.chat_model_for(m) for m in node_mode.MODES] + [config.image_to_text_model() or ""]:
        if model and model not in out:
            out.append(model)
    return out


def outside(server: str, models: Iterable[str], *,
            get: Callable[..., Any] | None = None) -> dict[str, str]:
    """{model: why} for each model whose file, as `server` serves it, does not
    name `GROUP`: it can load beside another chat model. A file that cannot be
    read is said too — it cannot be shown to be in the group."""
    from ..hold import model_pass
    out: dict[str, str] = {}
    for model in models:
        try:
            groups = model_pass.model_file(server, model, get=get).groups
        except Exception as e:   # noqa: BLE001 — said, never raised: a check, not a gate
            out[model] = f"its file could not be read ({type(e).__name__}: {e})"
            continue
        if GROUP not in groups:
            out[model] = (f"its file names {', '.join(groups)}" if groups else "its file names no concurrency group")
    return out


def say_outside(log: Callable[[str], None], *, server: str | None = None,
                models: Iterable[str] | None = None,
                get: Callable[..., Any] | None = None) -> dict[str, str]:
    """The worker's start: one line per chat model platform.toml names whose
    served file is not in `GROUP`, saying what that allows and what fixes it;
    one line when all are. Never raises."""
    try:
        from ..store import config
        server = server if server is not None else config.CHAT_URL.removesuffix("/v1")
        models = list(models) if models is not None else named()
        if not server or not models:
            return {}
        found = outside(server, models, get=get)
    except Exception as e:   # noqa: BLE001 — a check, never a boot blocker
        log(f"one chat model at a time: not checked ({type(e).__name__}: {e})")
        return {}
    for model, why in found.items():
        log(f"one chat model at a time: {model} is not in concurrency group {GROUP} ({why}): it can be "
            f"loaded beside another chat model — install its staged file (deploy/vega/stage/models/)")
    if not found:
        log(f"one chat model at a time: {', '.join(models)} all in concurrency group {GROUP}")
    return found
