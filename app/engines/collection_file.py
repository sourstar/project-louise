"""A collection's file — 07 §7.8's `collections/<name>.toml` — and its ONE
writer.

The writer was the Library's (`app/surfaces/web.py`), and it moved here unchanged on
2026-10-25 so that `louise hold config apply --set` and `hold records fetch
--slice` write the file through it rather than through a second one: 07 §7.6
maps the Library's embed-mode control to `hold config apply --set embed=…`,
and two writers of one file is how a key one of them did not know about
disappears (tests/test_toml_roundtrip.py). `app.surfaces.web` re-exports the old
names.

`set_values` is the one way to change a value: the collection is loaded as
the node loads it, the change is applied to its fields, the whole file is
rendered by the writer, the rendering is LOADED BACK by the node's own
loader before a byte is written — a value the node would refuse is refused
here, the file untouched — and only then replaced, atomically. Desired state
goes into the file and nowhere else (invariant 10); the caller applies it
(`effective_config.apply`, the node at its next round).

Standardised alternative, not taken: `tomlkit` edits a TOML document in
place and keeps its comments. Adopting it is a new dependency and a second
model of the file beside `Collection`; it would pay if operators come to
annotate their files by hand, since a rewrite drops comments today.
"""
from __future__ import annotations

import dataclasses
import re
import tomllib
from pathlib import Path
from typing import Any

from . import collections as collections_mod


class SetRefused(ValueError):
    """A value the file cannot take — an unknown key, a malformed value, or a
    file the node would refuse. Nothing was written (07 §7.7: exit 2)."""


# --------------------------------------------------------------------------
# the writer (moved from app/surfaces/web.py, 2026-10-25)

def _codex_id(collection) -> str | None:
    """The `collection_id` a rewrite must carry through, or None for a
    collection that predates the migration. One helper so no call site
    has to remember the `.codex and .codex.collection_id` dance."""
    cx = getattr(collection, "codex", None)
    return None if cx is None else cx.collection_id


def _toml_scalar(v) -> str:
    """A layer param as TOML. Ints and floats bare, bools lowercase,
    everything else quoted — the set `Chunker.params` actually holds. A
    backslash is escaped before the quote (2026-10-25): unescaped, a value
    holding one wrote a file TOML reads otherwise, or not at all."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    return '"%s"' % str(v).replace("\\", "\\\\").replace('"', '\\"')


#: 07 §7.8 spells the middle mode `on-demand`; the stored value is `lazy`
#: (app/engines/collections.py's `_EMBED_MODE_ALIASES`). A Codex file is written in
#: the DOCUMENT's word — CLAUDE.md: the documents fix the vocabulary.
_MODE_ON_DISK = {"lazy": "on-demand"}


def _write_codex_toml(path: Path, **kw) -> None:
    """`_codex_toml_text`, written in one rename."""
    _replace(path, _codex_toml_text(path, **kw))


def _replace(path: Path, text: str) -> None:
    tmp = path.with_suffix(".toml.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


#: the `codex` line, an indent before it allowed (TOML allows it; the second independent read
#: of 5a93b7c7, 3: ` codex =` was refused after the refit's first write)
_CODEX_LINE_RE = re.compile(r'^[ \t]*codex[ \t]*=.*$', re.MULTILINE)
#: ...its parts: what comes before the value, the value (a one-line string), a
#: trailing comment, and the line's own `\r` (CRLF stays CRLF) — only the value
#: is rewritten (the third read of 141b1d2e, 6)
_CODEX_VALUE_RE = re.compile(r'^([ \t]*codex[ \t]*=[ \t]*)("[^"\r\n]*"|\'[^\'\r\n]*\')([ \t]*(?:#[^\r\n]*)?)(\r?)$',
                             re.MULTILINE)


#: the `genesis_archive` line, as `_CODEX_VALUE_RE` reads the codex line
_GENESIS_LINE_RE = re.compile(r'^[ \t]*genesis_archive[ \t]*=.*$', re.MULTILINE)


def state_genesis(path: Path, archive: str) -> str:
    """The file's `genesis_archive` stated as `archive` (`""`: none), the one
    edit beside `recodex` that a refit makes (02 §2.7, amended 2026-12-18:
    a sister given back the archive credit her layers read imports none of
    its vectors, which are her sister's space's). As `recodex`: only that
    line, before the first table — written in place of the one there, or
    added after the `codex` line — every other byte kept; read back, it
    must differ in `genesis_archive` alone, or nothing is written. Atomic,
    repeatable. What was done, in words."""
    text = path.read_bytes().decode("utf-8")
    head_end = re.search(r'^\[', text, re.MULTILINE)
    head, tail = (text[:head_end.start()], text[head_end.start():]) if head_end else (text, "")
    before = tomllib.loads(text)
    if before.get("genesis_archive") == archive:
        return f"genesis_archive {archive!r} already"
    found = _GENESIS_LINE_RE.findall(head)
    eol = "\r\n" if "\r\n" in text else "\n"
    line = f"genesis_archive = {_toml_scalar(archive)}"
    if len(found) == 1:
        out = _GENESIS_LINE_RE.sub(lambda m: line + ("\r" if m.group(0).endswith("\r") else ""), head,
                                   count=1) + tail
    elif not found and len(_CODEX_LINE_RE.findall(head)) == 1:
        m = _CODEX_LINE_RE.search(head)
        end = head.index("\n", m.end()) + 1 if "\n" in head[m.end():] else len(head)
        out = head[:end] + ("" if head[:end].endswith("\n") else eol) + line + eol + head[end:] + tail
    else:
        raise SetRefused(f"{path}: its genesis_archive or codex is not on one line of its own before its "
                         f"first table; nothing was written")
    after = tomllib.loads(out)
    if after.get("genesis_archive") != archive or \
            {k: v for k, v in after.items() if k != "genesis_archive"} != \
            {k: v for k, v in before.items() if k != "genesis_archive"}:
        raise SetRefused(f"{path}: stating its genesis_archive would change more than that; nothing was "
                         f"written")
    tmp = path.with_suffix(".toml.tmp")
    tmp.write_bytes(out.encode("utf-8"))
    tmp.replace(path)
    return f"genesis_archive {before.get('genesis_archive')!r} → {archive!r}"


def recodex(path: Path, collection_id: str) -> str:
    """THE ONE EDIT OF A FILE'S `codex` (amendment A1l in place, 2026-11-27;
    app/hold/refit.py): the collection keeps its name and its file while its
    Codex changes where it lies (RULE 1; 07 §7.8 otherwise: "A file's `codex`
    is never edited"). Only the VALUE of the `codex` line before the first
    table is rewritten — its indent, a trailing comment and the file's line
    endings kept, every other byte too, so nothing the operator set moves (the
    writer's full rendering would drop comments, as the module says); the
    result is read back and must differ in `codex` alone, or nothing is
    written. Atomic. What was done, in words."""
    text = path.read_bytes().decode("utf-8")           # as it is: CRLF read as CRLF
    head_end = re.search(r'^\[', text, re.MULTILINE)
    head, tail = (text[:head_end.start()], text[head_end.start():]) if head_end else (text, "")
    if len(_CODEX_LINE_RE.findall(head)) != 1:
        raise SetRefused(f"{path}: its codex is not named once on a line of its own before its first "
                         f"table; nothing was written")
    before = tomllib.loads(text)
    if before.get("codex") == collection_id:
        return f"codex {collection_id[:23]}… already"
    if len(_CODEX_VALUE_RE.findall(head)) != 1:
        raise SetRefused(f"{path}: its codex line is not `codex = \"…\"` (a one-line string, a comment after "
                         f"it allowed); nothing was written")
    out = _CODEX_VALUE_RE.sub(lambda m: f'{m.group(1)}"{collection_id}"{m.group(3)}{m.group(4)}', head,
                              count=1) + tail
    after = tomllib.loads(out)
    if after.get("codex") != collection_id or \
            {k: v for k, v in after.items() if k != "codex"} != {k: v for k, v in before.items() if k != "codex"}:
        raise SetRefused(f"{path}: rewriting its codex line would change more than its codex; nothing "
                         f"was written")
    tmp = path.with_suffix(".toml.tmp")
    tmp.write_bytes(out.encode("utf-8"))               # the bytes as built: no newline translation
    tmp.replace(path)
    return f"codex {str(before.get('codex'))[:23]}… → {collection_id[:23]}…"


def _codex_toml_text(path: Path, *, codex: str, profile: str | None,
                     acquire_enabled: bool | None, corpus_dir: Path,
                     genesis_archive: str | None, encoder,
                     embed_mode: str | None, snapshot: str | None,
                     extras: tuple[str, ...], title: str | None = None,
                     slices=None, kinds=None, share: bool = False,
                     reranker=None, source: str = "origin",
                     share_slices=None, share_kinds=None, embed_slices=None,
                     embed_select=None, method=None, locked: bool = False,
                     hidden: bool = False, state: str | None = None, fetch=None,
                     embed_text: bool | None = None, embed_figures: bool | None = None) -> str:
    """07 §7.8's file: `codex`, `title`, `slices`, `kinds`, `embed`,
    `share`, `[encoder]` naming where this node reaches the encoder, and
    `[reranker]` where it reaches the collection's reranker (05 §5.6).

    What is NOT written is the point. `plugin`, the chunker `[[layers]]`
    and the `[paths]` tree are the CODEX's answers — all three are inside
    `collection_id` or derived from `<LOUISE_ROOT>/collections/<name>/` —
    and a file that repeated them could disagree with them; so are the
    space's `dtype`, `ctx` and `dim`, which `[encoder]` no longer states,
    and its `query.instruction` — which a file that stated it would have
    refused on the next load (collections.parse_recipe).
    07 §7.8: "A file's `codex` is never edited: a name holds one collection
    for its life, and another collection is another name." So this function
    carries the id through every rewrite and never invents one.

    The keys a Codex file carried before §7.8 spelled the file out —
    `profile`, `acquire_enabled`, `genesis_archive`, `snapshot`,
    `corpus_dir`, `extras` — are written only where loading the file back
    without them would give a different value (`collections.codex_defaults`
    is the one derivation both sides use), so a rewrite never changes what
    a collection does. `acquire_enabled=None` is the derivation itself: a
    change of `slices` or `kinds` then changes whether the node fetches, as
    an edit of the file by hand does.

    A deposit collection's `[[sources]]` (06 §6.7) are carried from the file
    as it stands, last, as `app/hold/sources.py` keeps them (2026-10-25: the
    writer dropped them).

    `license_ack` is absent for the same reason as `plugin`: a Codex
    collection's acknowledgement is `state/ack.json` (09 §9.13), read by
    `collections._codex_ack`, not a line in this file.
    """
    name = path.stem
    cx = collections_mod.codex_at(name)
    kinds = tuple(kinds or collections_mod.DEFAULT_KINDS)
    if slices is None and profile and \
            profile == collections_mod.codex_defaults(cx, name, None, kinds)["everything"]:
        slices = "all"
    derived = collections_mod.codex_defaults(cx, name, slices, kinds, source or "origin")
    # A SISTER'S STATED acquire_enabled is kept even where it equals the
    # Codex's default: for her the default also depends on what else is held
    # (collections._one_acquirer), so EUR-Lex5.next's `true` beside
    # EUR-Lex5's `false` must survive any rewrite, or nobody fetches their
    # folder (2026-11-27)
    keep_acquire = acquire_enabled is not None and bool(getattr(cx, "derived_from", None))
    if acquire_enabled is None:
        acquire_enabled = derived["acquire_enabled"]
    lines = [f'codex = "{codex}"']
    if source and source != "origin":
        # 07 §7.8 `source` (2026-10-07): a fetched collection reads the
        # shards it holds; a rewrite that dropped this would turn it back
        # into a collection scanning an origin it does not have
        lines.append(f'source = "{source}"')
    if title:
        lines.append(f"title = {_toml_scalar(title)}")
    if slices == "all":
        lines.append('slices = "all"')
    elif slices is not None:
        lines.append("slices = [%s]" % ", ".join(_toml_scalar(s) for s in slices))
    elif profile:
        # a profile no list of slices spells (gutenberg's `starter`, a
        # capped selection): kept, not translated. `records fetch --slice`
        # translates one it can when it records what it fetched
        lines.append(f"profile = {_toml_scalar(profile)}")
    lines.append("kinds = [%s]" % ", ".join(_toml_scalar(k) for k in kinds))
    if embed_mode:
        lines.append(f'embed = "{_MODE_ON_DISK.get(embed_mode, embed_mode)}"')
    # 07 §7.8 `embed_slices` (2026-10-31): what the encoder spends on, out of
    # what is held; carried through every rewrite
    if embed_slices is not None:
        lines.append("embed_slices = [%s]" % ", ".join(_toml_scalar(s) for s in embed_slices))
    # 07 §7.8 `embed_select` (2026-11-02): which documents held are embedded;
    # absent = the plugin's default, carried through every rewrite
    if embed_select is not None:
        lines.append(f"embed_select = {_toml_scalar(embed_select)}")
    # 07 §7.8 `embed_text`, `embed_figures` (2026-12-24): the grow profile's
    # two boxes; absent = checked, carried through every rewrite
    if embed_text is not None:
        lines.append(f"embed_text = {'true' if embed_text else 'false'}")
    if embed_figures is not None:
        lines.append(f"embed_figures = {'true' if embed_figures else 'false'}")
    lines.append(f"share = {'true' if share else 'false'}")
    # 07 §7.8 `locked` (2026-11-27): written only when true (absent = false),
    # carried through every rewrite — a rewrite that dropped it would serve,
    # fetch for and load the models of a collection kept as it is
    if locked:
        lines.append("locked = true")
    # 07 §7.8 `hidden` (2026-11-28): written only when true, carried through
    # every rewrite — a rewrite that dropped it would show it to every reader
    if hidden:
        lines.append("hidden = true")
    # 07 §7.8 `state` (2026-11-29): written only when the file names one,
    # carried through every rewrite — a rewrite that dropped it would bring an
    # offline collection back online, searched and processed
    if state is not None:
        lines.append(f"state = {_toml_scalar(state)}")
    # 07 §7.8 `share_slices` / `share_kinds` (2026-10-07): what serving is
    # narrowed to, carried through every rewrite like `source`
    if share_slices is not None:
        lines.append("share_slices = [%s]" % ", ".join(_toml_scalar(s) for s in share_slices))
    if share_kinds is not None:
        lines.append("share_kinds = [%s]" % ", ".join(_toml_scalar(k) for k in share_kinds))
    # 07 §7.8 `method` (2026-11-12): an annotations collection's, carried
    # through every rewrite; the worker re-runs it (app/hold/annotation_methods.py)
    if method is not None:
        lines.append(f"method = {_toml_scalar(method)}")
    kept = []
    if keep_acquire or bool(acquire_enabled) != derived["acquire_enabled"]:
        kept.append(f"acquire_enabled = {'true' if acquire_enabled else 'false'}")
    if (genesis_archive or None) != derived["genesis_archive"]:
        kept.append(f"genesis_archive = {_toml_scalar(genesis_archive or '')}")
    if snapshot and snapshot != derived["snapshot"]:
        kept.append(f"snapshot = {_toml_scalar(snapshot)}")
    if Path(corpus_dir) != derived["corpus_dir"]:
        kept.append(f"corpus_dir = {_toml_scalar(Path(corpus_dir).as_posix())}")
    if extras:
        kept.append("extras = [%s]" % ", ".join(_toml_scalar(e) for e in extras))
    if kept:
        lines += ["", "# Not keys of 07 §7.8's file: each is kept because the Codex and",
                  "# <LOUISE_ROOT>/collections/<name>/ do not give the same answer.",
                  *kept]
    if encoder is not None:
        # `[encoder]`, not `[embed]`: on a Codex file the bare `embed` key
        # above is the MODE (07 §7.8), so the recipe cannot share its name.
        lines += ["", "[encoder]", f"url = {_toml_scalar(encoder.url)}"]
        if encoder.query_url:
            lines.append(f"query_url = {_toml_scalar(encoder.query_url)}")
        # No query instruction: it is the Codex's (`space.query.instruction`),
        # and a file that states one is refused (collections.parse_recipe).
        if encoder.api != "openai":
            lines.append(f"api = {_toml_scalar(encoder.api)}")
        # both, always (07 §7.8, amended 2026-10-08): the file names the
        # model of each side, and one model doing both is named twice
        lines += [f"embed_model = {_toml_scalar(encoder.model)}",
                  f"query_model = {_toml_scalar(_query_model_of(encoder))}"]
        # The engine's settings, carried through every rewrite: a key the
        # file named stays named — even at its default, since naming it is
        # what keeps a recommendation out of it (09 §9.19) — and a value
        # off its default is written. `batch` and `exactness` were dropped
        # by every rewrite until 2026-11-01 (a share toggle in the Library
        # sent wikidata back from 16 texts a request to EMBED_BATCH).
        stated = getattr(encoder, "stated", frozenset())
        if "batch" in stated or getattr(encoder, "batch", 0):
            lines.append(f"batch = {int(getattr(encoder, 'batch', 0) or 0)}")
        if "concurrency" in stated or getattr(encoder, "concurrency", 1) > 1:
            lines.append(f"concurrency = {encoder.concurrency}")
        # the default is "exact" since 2026-11-02 (#244, collections._exactness):
        # "near" is the off-default value a rewrite must keep
        if "exactness" in stated or getattr(encoder, "exactness", "exact") != "exact":
            lines.append(f"exactness = {_toml_scalar(encoder.exactness)}")
        if getattr(encoder, "device", None):
            lines.append(f"device = {_toml_scalar(encoder.device)}")
    lines += _reranker_lines(reranker)
    lines += _fetch_lines(fetch)
    lines += _sources_lines(path)
    lines.append("")
    return "\n".join(lines)


def _reranker_lines(reranker) -> list[str]:
    """A collection's `[reranker]` (05 §5.6), carried through every rewrite
    like `[encoder]`: node-local and query-time, never the Codex's. The
    writers used to drop it. On 2026-09-15 pubmed's file was rewritten when
    its embedding was switched back on, came out without the table, and its
    searches went unreranked with nothing saying so. The round-trip guard
    passed throughout: its fixtures declared no reranker, so None == None.
    Its `window` (amended 2026-10-21) was dropped the same way until
    2026-10-25: written where it is not the default."""
    if reranker is None:
        return []
    lines = ["", "[reranker]", f"url = {_toml_scalar(reranker.url)}",
             f"api = {_toml_scalar(reranker.api)}"]
    if reranker.model:
        lines.append(f"rerank_model = {_toml_scalar(reranker.model)}")
    window = getattr(reranker, "window", collections_mod.RerankRecipe.window)
    if window != collections_mod.RerankRecipe.window:
        lines.append(f"window = {int(window)}")
    return lines


def _fetch_lines(fetch) -> list[str]:
    """The collection's `[fetch]` (07 §7.8, the operator, 2026-11-30;
    app/acquire/fetch_settings.py) as it states it, carried through every
    rewrite: a rewrite that dropped it would lift the operator's own bounds
    — its connections, its retry delay, its requests a day — at the next
    Library toggle (staging 8a62d0c, tests/test_toml_roundtrip.py)."""
    stated = fetch.stated() if fetch is not None else {}
    if not stated:
        return []
    return ["", "[fetch]"] + [f"{k} = {_toml_scalar(v)}" for k, v in stated.items()]


def _sources_lines(path: Path) -> list[str]:
    """The file's `[[sources]]` (a deposit collection's subscriptions, 06
    §6.7) as it states them now, every key of each table kept."""
    try:
        with open(path, "rb") as f:
            subs = tomllib.load(f).get("sources") or []
    except (OSError, ValueError):
        return []
    lines: list[str] = []
    for s in subs:
        if isinstance(s, dict):
            lines += ["", "[[sources]]"] + [f"{k} = {_toml_scalar(v)}" for k, v in s.items()]
    return lines


def _query_model_of(encoder) -> str:
    """The query side's model as the file states it: the recipe's own (every
    recipe read from a file has one), else — a recipe built by hand — the
    query URL's model, else the document model when the encoder is
    symmetric. Never the document model for a separate query endpoint."""
    if encoder.query_model:
        return encoder.query_model
    if encoder.query_url:
        return collections_mod.model_named_by(encoder.query_url) or ""
    return encoder.model


def _write_collection_toml(path: Path, *, codex: str | None,
                            plugin: str, profile: str | None,
                            acquire_enabled: bool, corpus_dir: Path,
                            manifest: Path, fts: Path, lancedb: Path,
                            license_ack: str | None = None,
                            genesis_archive: str | None = None,
                            embed=None, embed_mode: str | None = None,
                            snapshot: str | None = None,
                            extras: tuple[str, ...] = (),
                            peer_source: str | None = None,
                            layers=None, title: str | None = None,
                            slices=None, kinds=None, share: bool = False,
                            reranker=None, source: str = "origin",
                            share_slices=None, share_kinds=None, embed_slices=None,
                            embed_select=None, method=None, locked: bool = False,
                            hidden: bool = False, state: str | None = None, fetch=None,
                            embed_text: bool | None = None, embed_figures: bool | None = None) -> None:
    """Rewrite a collection's Tier-2 file. `codex` has NO DEFAULT on
    purpose: a call site that forgets it must fail loudly here, because
    the failure it would otherwise cause is silent and unrepairable.

    Observed live 2026-09-11 on the only peer in existence. gutenberg had
    been migrated to a Codex; the operator changed its embed mode in the
    Library; this writer — which had never heard of a Codex — re-emitted
    the file in the legacy shape. That dropped nothing visible and did two
    invisible things: it un-migrated the collection back to the legacy
    load path, and it materialised the plugin's implicit layer as an
    explicit `[[layers]] chunker = "fixed"` with no `params`, which
    `chunk_fixed` refuses. 10,212 documents errored at the embed stage and
    left every selection. Both halves stayed internally consistent, so
    nothing detected it (invariant 1's failure mode); only the chunker's
    refusal to guess a window made it visible at all.
    """
    if codex:
        _write_codex_toml(
            path, codex=codex, profile=profile,
            acquire_enabled=acquire_enabled, corpus_dir=corpus_dir,
            genesis_archive=genesis_archive, encoder=embed,
            embed_mode=embed_mode, snapshot=snapshot, extras=extras,
            title=title, slices=slices, kinds=kinds, share=share,
            reranker=reranker, source=source,
            share_slices=share_slices, share_kinds=share_kinds, embed_slices=embed_slices,
            embed_select=embed_select, method=method, locked=locked, hidden=hidden,
            state=state, fetch=fetch, embed_text=embed_text, embed_figures=embed_figures)
        return
    lines = [f'plugin = "{plugin}"']
    if peer_source:
        # peer plane: fetch from this magnet/.torrent instead of the origin
        # (engine.effective_spec). Carried on every rewrite like the rest.
        # Several (one per language of a pre-embedded corpus, STATUS 5h)
        # are written as a TOML array, in fetch order.
        from ..acquire.engine import peer_sources as _peer_sources
        sources = _peer_sources(type("_P", (), {"peer_source": peer_source})())
        if len(sources) > 1:
            lines.append("peer_source = [")
            lines.extend(f'  "{s}",' for s in sources)
            lines.append("]")
        else:
            lines.append(f'peer_source = "{sources[0] if sources else peer_source}"')
    if embed_mode:
        lines.append(f'embed_mode = "{embed_mode}"')
    if snapshot:
        # carried like the [embed] block and embed_mode: dropping a pinned
        # snapshot on a rewrite would silently move the collection back to
        # "whatever the origin calls latest"
        lines.append(f'snapshot = "{snapshot}"')
    if profile:
        lines.append(f'profile = "{profile}"')
    if acquire_enabled:
        lines.append("acquire_enabled = true")
    if license_ack:
        lines.append(f'license_ack = "{license_ack}"')
    if genesis_archive:
        lines.append(f'genesis_archive = "{genesis_archive}"')
    if extras:
        # opted-in EXTRA formats (spec.extras) — local-only downloads,
        # never p2p. Carried on every rewrite like embed_mode: dropping it
        # would silently stop the extras at the next profile touch.
        quoted = ", ".join(f'"{e}"' for e in extras)
        lines.append(f"extras = [{quoted}]")
    lines.append(f'corpus_dir = "{corpus_dir.as_posix()}"')
    if embed is not None:
        # any rewrite must carry the [embed] block forward — dropping it
        # would silently flip the collection back to the env recipe, which
        # the space pin would then refuse at the next boot
        lines += ["", "[embed]", f'url = "{embed.url}"',
                  f'api = "{embed.api}"', f'model = "{embed.model}"',
                  f'dtype = "{embed.dtype}"', f"ctx = {embed.ctx}"]
        if embed.dim is not None:
            lines.append(f"dim = {embed.dim}")
        if embed.query_url:
            lines.append(f'query_url = "{embed.query_url}"')
        if getattr(embed, "concurrency", 1) > 1:
            # not space identity, but VERY MUCH desired state: dropping it
            # on a rewrite silently serialized a CPU collection's embeds
            lines.append(f"concurrency = {embed.concurrency}")
        if getattr(embed, "device", None):
            lines.append(f'device = "{embed.device}"')
    if layers:
        # CHUNKER LAYERS (amendment 41). These are part of space_id
        # (invariant 1 as amended), so dropping them on a rewrite does not
        # merely lose a setting — it silently redefines the collection's
        # SPACE, and the next boot either refuses or, worse, accepts a
        # collection whose stored vectors belong to a different function.
        # `version` is deliberately not written: parse_layers derives it
        # from the chunker, so writing it back would let a stale number
        # outlive a chunker bump.
        for layer in layers:
            lines += ["", "[[layers]]", f'chunker = "{layer.chunker}"',
                      f'rule = "{layer.rule}"']
            # `params` ARE the chunker's window and are inside space_id
            # exactly as the chunker id is (09 §9.3). Omitting them was the
            # same bug as omitting the layer, one level down: `fixed`
            # refuses a params-less layer outright, and a chunker that
            # defaulted instead would have cut a whole collection by a
            # window its own id does not describe.
            if layer.params:
                lines.append("params = { %s }" % ", ".join(
                    f"{k} = {_toml_scalar(v)}"
                    for k, v in sorted(layer.params.items())))
    lines += _reranker_lines(reranker)
    lines += [
        "",
        "[paths]",
        f'manifest = "{manifest.as_posix()}"',
        f'fts = "{fts.as_posix()}"',
        f'lancedb = "{lancedb.as_posix()}"',
        "",
    ]
    tmp = path.with_suffix(".toml.tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    tmp.replace(path)


# --------------------------------------------------------------------------
# one collection, as loaded, back into its file

def _raw(path: Path) -> dict[str, Any]:
    with open(path, "rb") as f:
        return tomllib.load(f)


def _file_embed(raw: dict[str, Any]) -> str | None:
    """The mode the file STATES, canonical — not the one the node runs
    (`p2p` with sharing off runs as `all`; the file still says `p2p`)."""
    value = raw.get("embed", raw.get("embed_mode"))
    if value is None:
        return None
    return collections_mod._EMBED_MODE_ALIASES.get(str(value), str(value))


def stated_embed(name: str) -> str | None:
    """The embed mode collection `name`'s file STATES, in the file's word
    (`off`, `on-demand`, `all`, `p2p`) — what `--set embed=…` writes, read
    back — or None where it states none (the default; an annotations
    collection). `node checkpoint save` records it (app/node/working_state.py).
    SetRefused when there is no file or it does not parse."""
    path = collections_mod.config_toml_path(name)
    if not path.is_file():
        raise SetRefused(f"{name}: no such collection on this node (its file would be {path})")
    try:
        mode = _file_embed(_raw(path))
    except (OSError, ValueError) as e:
        raise SetRefused(f"{name}: its file does not load: {e}") from None
    return None if mode is None else _MODE_ON_DISK.get(mode, mode)


def _fields(c, raw: dict[str, Any]) -> dict[str, Any]:
    """The writer's arguments for a loaded collection: everything it holds,
    unchanged. One list, so no call site forgets a field.

    `acquire_enabled` is the file's own where it states one or is in the
    shape before 07 §7.8 (whose default is off); otherwise it is left to the
    derivation, so that it follows `slices` and `kinds` as a hand edit does."""
    annotations = collections_mod.is_annotations(c)
    new_shape = any(k in raw for k in collections_mod._SPEC_FILE_ONLY_KEYS)
    return dict(
        codex=_codex_id(c), profile=c.profile,
        acquire_enabled=(c.acquire_enabled if "acquire_enabled" in raw or not new_shape else None),
        corpus_dir=c.corpus_dir, genesis_archive=c.genesis_archive,
        encoder=None if annotations else c.embed,
        embed_mode=None if annotations else _file_embed(raw),
        snapshot=c.snapshot, extras=c.extras, title=c.title, slices=c.slices,
        kinds=c.kinds, share=c.share, reranker=c.reranker, source=c.source,
        share_slices=c.share_slices, share_kinds=c.share_kinds,
        embed_slices=getattr(c, "embed_slices", None),
        embed_select=getattr(c, "embed_select", None),
        method=getattr(c, "method", None),
        embed_text=getattr(c, "embed_text", None),
        embed_figures=getattr(c, "embed_figures", None),
        locked=bool(getattr(c, "locked", False)),
        hidden=bool(getattr(c, "hidden", False)),
        state=getattr(c, "state", None),
        fetch=getattr(c, "fetch", None))


def rewrite(collection, **changes) -> Path:
    """The collection's file written again from its loaded fields, with
    `changes` — the writer's argument names — in place of theirs."""
    path = collections_mod.config_toml_path(collection.name)
    _write_codex_toml(path, **{**_fields(collection, _raw(path)), **changes})
    return path


def load(name: str):
    """`(collection, raw, path)` for a held name, as the node loads it — a
    collection the node refuses for want of an encoder still loads here,
    since naming one is a thing this file is edited for."""
    path = collections_mod.config_toml_path(name)
    if not path.is_file():
        raise SetRefused(f"{name}: no such collection on this node (its file would be {path})")
    try:
        return collections_mod._load_one(path), _raw(path), path
    except (ValueError, OSError) as e:
        raise SetRefused(f"{name}: its file does not load, so no value of it is set "
                         f"until it is repaired by hand: {e}") from None


# --------------------------------------------------------------------------
# one value at a time: `hold config apply --set`, the Library's controls

#: 07 §7.8's editable desired state, as `hold config show` names it: the
#: file's keys, and `[encoder]` / `[reranker]` by their dotted names.
SETTABLE: dict[str, str] = {
    "embed": "off | on-demand | all | p2p",
    "share": "true | false",
    "locked": "true | false: kept as it is — not searched, shared, fetched or processed, its "
              "models not loaded for it; only renamed, exported or removed (07 §7.8)",
    "hidden": "true | false: shown to admins only — run as any other, and to a reader who is not an "
              "admin as if it did not exist: not listed, searched or read, its claims not attached (07 §7.8)",
    "state": "ready | lazy: online, searched; shelved | boxed: offline — searched by nobody, nothing "
             "fetched or processed for it, its models not loaded, still seeding (07 §7.8; "
             "docs/notes/collection-states.md)",
    "title": "this peer's own name for it; empty removes it",
    "slices": '"all", or slice names, comma-separated',
    "kinds": "member kinds, comma-separated (02 §2.6)",
    "share_slices": 'slice names, comma-separated; "all" serves every slice held',
    "embed_slices": 'slice names, comma-separated; "all" embeds every slice held',
    "embed_select": 'all | smart (wikipedia: English, plus the longest other language where '
                    'English is missing or shorter); "default" for the plugin\'s own',
    "share_kinds": 'member kinds, comma-separated; "all" serves every kind held',
    "embed_text": 'true | false: while the embed mode embeds, whether this node embeds its text '
                  '(the grow profile\'s Text box; operator, 2026-12-24); "default": true (07 §7.8)',
    "embed_figures": 'true | false: while the embed mode embeds, whether this node embeds its images '
                     '(the grow profile\'s Images box); "default": true (07 §7.8)',
    "method": "annotations: the method the node re-runs when the collection annotated holds a newer "
              "snapshot (wikipedia-versions); empty: none, the claims are given by hand",
    "encoder.url": "the encoder's server (07 §7.8)",
    "encoder.query_url": "the query side's server; empty when symmetric",
    "encoder.api": "openai | ollama | vega",
    "encoder.embed_model": "the model documents are embedded with",
    "encoder.query_model": "the model questions are embedded with",
    "reranker.url": "the reranker's endpoint; empty removes [reranker]",
    "reranker.api": "jina | tei",
    "reranker.rerank_model": "the reranker's model",
    "reranker.window": "the longest candidate read, in tokens; 0 uncut",
    "acquire_enabled": "true | false: whether the node fetches from the origin; default: as the "
                       "collection's kind does",
}
#: what a KEPT file — locked, or offline — still takes (operator, 2026-11-27:
#: "It can only be renamed, exported or removed"): its lock, its state, and
#: the name pages show
LOCKED_SETTABLE = frozenset({"locked", "state", "title"})
#: what an OFFLINE file takes besides (operator, 2026-12-17: "Boxed
#: collections can be seeded or not, it shall be selectable in the archive
#: tab"): whether it seeds — offline still seeds as `share` says (07 §7.8, Q3)
OFFLINE_SETTABLE = LOCKED_SETTABLE | {"share"}
#: `hold config show` prints the mode as `embed_mode`
ALIASES = {"embed_mode": "embed"}
_ENCODER_APIS = ("openai", "ollama", "vega")


def accepted() -> str:
    return ", ".join(SETTABLE)


def parse_assignments(items) -> dict[str, str]:
    """`KEY=VALUE` strings to `{key: value}`, keys canonical. An unknown key,
    a missing `=` or a key given twice is refused, naming the keys."""
    out: dict[str, str] = {}
    for item in items or ():
        key, sep, value = str(item).partition("=")
        key = ALIASES.get(key.strip(), key.strip())
        if not sep:
            raise SetRefused(f"--set {item!r}: KEY=VALUE; the keys are {accepted()}")
        if key not in SETTABLE:
            raise SetRefused(f"--set {key!r} is not a value of a collection's file; "
                             f"the keys are {accepted()} (07 §7.8)")
        if key in out:
            raise SetRefused(f"--set {key} is given twice")
        out[key] = value.strip()
    return out


def _bool(key: str, text: str) -> bool:
    low = text.lower()
    if low not in ("true", "false"):
        raise SetRefused(f"{key} is true or false, got {text!r}")
    return low == "true"


def _names(text: str, key: str) -> list[str]:
    """A list value of `--set`: names separated by commas (`a,b`), or the
    TOML array the file itself writes (`["a", "b"]`, read by tomllib — a
    slice name never holds a comma, but a list pasted from the file did, and
    was split inside its brackets: München, 2026-11-18)."""
    t = text.strip()
    if t.startswith("["):
        try:
            got = tomllib.loads(f"v = {t}")["v"]
        except tomllib.TOMLDecodeError as e:
            raise ValueError(f"{key} = {t}: not a TOML list ({e})") from None
        if not isinstance(got, list) or not all(isinstance(v, str) for v in got):
            raise ValueError(f"{key} is a list of names, got {t}")
        return [v.strip() for v in got if v.strip()]
    return [v.strip() for v in t.split(",") if v.strip()]


def _parse(key: str, text: str, where: str) -> Any:
    """A `--set` value to the field it sets, checked as the loader checks it."""
    try:
        if key == "embed":
            mode = collections_mod._embed_mode(text, where)
            if mode is None:
                raise ValueError("embed needs a value")
            return mode
        if key in ("share", "locked", "hidden"):
            return _bool(key, text)
        if key == "state":
            if text not in collections_mod.STATES:
                raise ValueError(f"state is one of {', '.join(collections_mod.STATES)} "
                                 f"(07 §7.8), got {text!r}")
            return text
        if key == "title":
            return text or None
        if key == "slices":
            return "all" if text == "all" else collections_mod._parse_slices(_names(text, key), where)
        if key == "kinds":
            return collections_mod._parse_kinds(_names(text, key), where)
        if key == "method":
            return collections_mod._parse_method(text or None, where)
        if key == "embed_select":
            if text in ("", "default"):
                return None
            if text not in collections_mod.EMBED_SELECT:
                raise ValueError(f"embed_select is one of {', '.join(collections_mod.EMBED_SELECT)} "
                                 f"or default, got {text!r}")
            return text
        if key in ("embed_text", "embed_figures"):
            return None if text in ("", "default") else _bool(key, text)
        if key in ("share_slices", "embed_slices"):
            if text in ("", "all"):
                return None
            got = collections_mod._parse_slices(_names(text, key), where, key)
            return got if isinstance(got, tuple) else None
        if key == "share_kinds":
            if text in ("", "all"):
                return None
            bad = [k for k in _names(text, key) if k not in collections_mod.SHARE_KINDS]
            if bad:
                raise ValueError(f"share_kinds names {bad}; the member kinds served are "
                                 f"{', '.join(collections_mod.SHARE_KINDS)} (02 §2.6)")
            return tuple(_names(text, key))
        if key == "encoder.api":
            if text not in _ENCODER_APIS:
                raise ValueError(f"encoder.api is one of {', '.join(_ENCODER_APIS)}, got {text!r}")
            return text
        if key == "reranker.api":
            if text.lower() not in collections_mod.RERANK_APIS:
                raise ValueError(f"reranker.api is one of {', '.join(collections_mod.RERANK_APIS)}, "
                                 f"got {text!r}")
            return text.lower()
        if key == "reranker.window":
            if not text.isdigit():
                raise ValueError(f"reranker.window is a number of tokens (0: uncut), got {text!r}")
            return int(text)
        if key == "acquire_enabled":
            # DO NOT FETCH, as a documented key (2026-11-25: it was written
            # into EUR-Lex5.next's file by hand, `--set` refused it and 07
            # §7.8 did not list it). "default": the line removed, the
            # collection fetches as its kind does (`derived`)
            return None if text in ("", "default") else _bool(key, text)
        return text.rstrip("/") if key.endswith("url") else text
    except ValueError as e:
        raise SetRefused(str(e)) from None


def _encoder(c, sets: dict[str, Any]):
    """The `[encoder]` with the dotted values set: the file's, or a new one
    built from the space when the file names none. Whether the models agree
    with the URL is the loader's to say, below."""
    if not sets:
        return c.embed
    have = c.embed
    if have is None:
        space = c.codex.space
        have = collections_mod.EmbedRecipe(url="", api="openai", model="", dtype=space.dtype,
                                           ctx=space.ctx, dim=space.dim)
    fields = {"url": "url", "query_url": "query_url", "api": "api",
              "embed_model": "model", "query_model": "query_model"}
    return dataclasses.replace(have, **{fields[k]: (v or None) if k == "query_url" else v
                                        for k, v in sets.items()})


def _reranker(c, sets: dict[str, Any]):
    if not sets:
        return c.reranker
    if sets.get("url") == "":
        if len(sets) > 1:
            raise SetRefused("reranker.url is empty, which removes [reranker]: set nothing else of it")
        return None
    have = c.reranker or collections_mod.RerankRecipe(url="", api="jina")
    fields = {"url": "url", "api": "api", "rerank_model": "model", "window": "window"}
    return dataclasses.replace(have, **{fields[k]: v for k, v in sets.items()})


def set_values(name: str, values: dict[str, str], *, dry_run: bool = False) -> dict[str, Any]:
    """`hold config apply --set KEY=VALUE …` (07 §7.8 "Pickup"): the values
    written into `collections/<name>.toml`, together, in one rename — or
    nothing written and `SetRefused`. Returns what the file says now.
    `dry_run`: every refusal asked, nothing written — what a confirmation
    shows before the write (the Archive tab, app/hold/archive.py)."""
    c, raw, path = load(name)
    where = str(path)
    parsed = {k: _parse(k, v, where) for k, v in values.items()}
    after = dataclasses.replace(c, locked=parsed.get("locked", c.locked),
                                state=parsed.get("state", getattr(c, "state", None)))
    was, will = collections_mod.kept(c), collections_mod.kept(after)
    takes = OFFLINE_SETTABLE if (collections_mod.is_offline_collection(c) and not c.locked
                                 and collections_mod.is_offline_collection(after)) else LOCKED_SETTABLE
    if was and set(values) - takes and will:
        # KEPT AS IT IS (07 §7.8 `locked`, `state`): its file changes only by
        # its lock box, its state and its shown name (the Library's rename…)
        # until it is served again — the same call may serve it and set more
        from ..hold import collection_lock
        raise SetRefused(collection_lock.refusal(c.name, "changed")
                         or f"{c.name} is locked")
    if was != will:
        # THE LOCK'S OWN REFUSALS, whoever keeps or serves it again: the lock
        # box, `hold collection lock|unlock|state` and `--set locked=…|state=…`
        # alike. Going offline changes for a served sister what a lock does
        from ..hold import collection_lock
        why = (collection_lock.why_not_lock(c.name, act=collection_lock.act_of(after)) if will
               else collection_lock.why_not_unlock(c.name, after=after))
        if why:
            raise SetRefused(why)
    if parsed.get("share") is True or parsed.get("embed") == "p2p":
        # BELOW HALF PRECISION IS NOT SHAREABLE (operator, 2026-12-06): its
        # file is never told to share it, by the box, the p2p mode or --set
        from ..share import precision
        refused = precision.refusal(getattr(c, "codex", None))
        if refused is not None:
            raise SetRefused(f"{c.name} is {refused}")
    if dry_run:
        return {"collection": c.name, "dry_run": True, **parsed}
    return _apply(c, raw, path, parsed)


def _apply(c, raw: dict[str, Any], path: Path, parsed: dict[str, Any], *,
           follow_acquisition: bool = False) -> dict[str, Any]:
    annotations = collections_mod.is_annotations(c)
    kw = _fields(c, raw)
    if follow_acquisition and "acquire_enabled" not in raw:
        kw["acquire_enabled"] = None
    also: dict[str, Any] = {}
    for key, value in parsed.items():
        if annotations and (key == "embed" or key.startswith(("encoder.", "reranker."))):
            raise SetRefused(f"{c.name} is an annotations collection: it has no space and nothing "
                             f"is embedded or ranked for it, so it has no {key} (02 §2.10)")
        if key == "method" and not annotations:
            raise SetRefused(f"{c.name}'s records come from its origin: method is an annotations "
                             f"collection's key (07 §7.8)")
        if key == "method" and value:
            # its output becomes the whole claim set: never on claims it did
            # not make (annotation_methods.not_fitting; München, 2026-11-13)
            from ..hold import annotation_methods
            why = annotation_methods.not_fitting(collections_mod.louise_root() / "collections", c.name,
                                                 annotation_methods.get(value))
            if why is not None:
                raise SetRefused(why)
            # a method's `inputs` are declarations the cascade follows
            # (docs/notes/collection-updates.md §4): one that closes a loop
            # is refused HERE, where it is declared, the loop named
            from ..hold import cascade
            loop = cascade.cycle_through(collections_mod.louise_root() / "collections", c.name, method=value)
            if loop:
                raise SetRefused(cascade.refusal(c.name, loop))
        if key == "share" and value and c.codex.privacy == "never-share":
            raise SetRefused(f"{c.name} is never-share: it is shared with nobody (04 §4.4)")
    plain = {"title": "title", "slices": "slices", "kinds": "kinds",
             "share_slices": "share_slices", "share_kinds": "share_kinds",
             "embed_slices": "embed_slices", "embed_select": "embed_select", "method": "method"}
    for key, field in plain.items():
        if key in parsed:
            kw[field] = parsed[key]
    if "share" in parsed:
        kw["share"] = parsed["share"]
    if "locked" in parsed:
        kw["locked"] = parsed["locked"]
    if "hidden" in parsed:
        kw["hidden"] = parsed["hidden"]
    if "state" in parsed:
        kw["state"] = parsed["state"]
    if "acquire_enabled" in parsed:
        kw["acquire_enabled"] = parsed["acquire_enabled"]      # None: the derivation
    for key in ("embed_text", "embed_figures"):
        if key in parsed:
            if annotations:
                raise SetRefused(f"{c.name} is an annotations collection: it has no space and nothing "
                                 f"is embedded for it, so it has no {key} (02 §2.10)")
            kw[key] = parsed[key]                              # None: checked
    if "embed" in parsed:
        kw["embed_mode"] = parsed["embed"]
    if not annotations:
        kw["encoder"] = _encoder(c, {k.split(".", 1)[1]: v for k, v in parsed.items()
                                     if k.startswith("encoder.")})
        kw["reranker"] = _reranker(c, {k.split(".", 1)[1]: v for k, v in parsed.items()
                                       if k.startswith("reranker.")})
        # THE MEETING POINT of the two axes (07 §7.8, 2026-10-19): `p2p`
        # publishes what it embeds, so it needs sharing. Asking for p2p turns
        # sharing on; turning sharing off under p2p takes the mode to `all`
        # (all local) — what the Library asks before it sends. Asking for both
        # at once is a contradiction, refused.
        if kw["embed_mode"] == "p2p" and not kw["share"]:
            if "embed" in parsed and "share" in parsed:
                raise SetRefused("embed = p2p publishes what it embeds, and share = false shares "
                                 "nothing: set embed=all, or share=true (07 §7.8)")
            if "embed" in parsed:
                kw["share"] = also["share"] = True
            elif "share" in parsed:
                kw["embed_mode"] = also["embed"] = "all"
    text = _codex_toml_text(path, **kw)
    # LOADED BACK before a byte is written: what the node would refuse is
    # refused here, and the file stays as it was
    try:
        back = collections_mod._codex_collection(path, tomllib.loads(text), raw.get("name") or c.name)
    except (ValueError, OSError) as e:
        raise SetRefused(f"{c.name}: the file would not load with this value, so nothing was "
                         f"written: {e}") from None
    _read_back(back, kw, parsed)
    _replace(path, text)
    written = tomllib.loads(text)
    return {"collection": c.name, "file": str(path),
            "set": {k: _shown(k, v) for k, v in parsed.items()},
            "also": also,
            "embed": None if annotations else _file_embed(written),
            "share": bool(written.get("share", False)),
            "hidden": bool(written.get("hidden", False)),
            "state": written.get("state"),
            "acquire_enabled": _effective_acquire(back), "profile": back.profile}


def _effective_acquire(back) -> bool:
    """The value the worker uses (invariant 10: shown from the same
    resolution): the file's, through the one-acquirer rule over what is held
    (collections._one_acquirer)."""
    try:
        held = [x for x in [*collections_mod.load_all(skip_unreadable=True)[0], *collections_mod.load_locked()]
                if x.name != back.name] + [back]
        return next(x for x in collections_mod._one_acquirer(held) if x.name == back.name).acquire_enabled
    except Exception:   # noqa: BLE001 — another file's fault: this one's own value
        return back.acquire_enabled


def _shown(key: str, v: Any) -> Any:
    """A value as the file spells it: lists for tuples, `on-demand` for the
    stored `lazy` (07 §7.8's word)."""
    if isinstance(v, tuple):
        return list(v)
    return _MODE_ON_DISK.get(v, v) if key == "embed" else v


def _read_back(back, kw: dict[str, Any], parsed: dict[str, Any]) -> None:
    """Every value set reads back as set: a rendering that changed one (an
    escape, a character TOML takes otherwise) is a refusal, never a file
    that says something else."""
    got = {"title": back.title, "slices": back.slices, "kinds": back.kinds,
           "share_slices": back.share_slices, "share_kinds": back.share_kinds,
           "embed_slices": back.embed_slices, "embed_select": back.embed_select,
           "share": back.share, "method": back.method, "locked": back.locked,
           "hidden": back.hidden, "state": back.state, "embed_text": back.embed_text,
           "embed_figures": back.embed_figures}
    if parsed.get("acquire_enabled") is not None:
        got["acquire_enabled"] = back.acquire_enabled
    enc, rr = back.embed, back.reranker
    if enc is not None:
        got.update({"encoder.url": enc.url, "encoder.query_url": enc.query_url or "",
                    "encoder.api": enc.api, "encoder.embed_model": enc.model,
                    "encoder.query_model": enc.query_model})
    if rr is not None:
        got.update({"reranker.url": rr.url, "reranker.api": rr.api,
                    "reranker.rerank_model": rr.model, "reranker.window": rr.window})
    for key, want in parsed.items():
        if key == "embed" or key not in got:
            continue
        if key == "encoder.query_url":
            want = want or ""
        if got[key] != want:
            raise SetRefused(f"{key} = {want!r} would read back as {got[key]!r}; nothing was written")


# --------------------------------------------------------------------------
# what `records fetch --slice` fetched, recorded (07 §7.3)

def selection_after_fetch(c, raw: dict[str, Any], spec, slices) -> Any:
    """The file's `slices` once these are recorded: joined with what it says
    — `"all"` wins — and, where it still names a `profile`, with the slices
    that profile spells. Refused (before anything is fetched) when that
    profile is one no list of slices spells: recording would drop it."""
    from ..acquire import spec as acquire_spec
    if slices == "all":
        return "all"
    had = c.slices
    if had is None and raw.get("profile"):
        had = acquire_spec.slices_for_profile(spec, raw["profile"])
        if had is None:
            raise SetRefused(
                f"{c.name}: its file names profile {raw['profile']!r}, which no list of slices "
                f"spells; recording {', '.join(slices)} would drop it. Fetch it with --profile, "
                f"or name what the profile holds with --slice")
    if had == "all":
        return "all"
    out = list(had or ())
    out += [s for s in slices if s not in out]
    return tuple(out)


def record_fetched(name: str, selection) -> dict[str, Any]:
    """The selection written as the file's `slices`: the node's acquisition
    continues it every cycle (07 §7.3) — `acquire_enabled` follows it unless
    the file states one."""
    c, raw, path = load(name)
    return _apply(c, raw, path, {"slices": selection}, follow_acquisition=True)
