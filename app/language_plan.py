"""The language half of a search's plan (docs/05 §5.2, *expand*): which
languages the query goes out in, and which the documents must be written in.

The rule (operator, 2026-09-18) holds for every collection a search
touches: a search covers the main languages its collections hold — every
language on request — unless the query itself limits it to documents in
some of them.

- **Translated once per search.** The query is translated once into the
  languages it goes out in, and each language group is searched with its
  own variant. It used to be once PER COLLECTION,
  into the six largest groups, never English: an Italian query ran
  untranslated against gutenberg's English index and all of PubMed, and
  came back with "Libro della caccia" and "Balena's method" (live,
  2026-09-18). "cjk" and "other" are MIXED indexes, so they get one
  variant per language they hold (`fts.group_languages`) and a record
  ranks by its best (§5.2: a variant is a query, not a leg).
- **The main languages by default, all of them on request** (operator,
  2026-09-18; amended 2026-10-10). A search goes out in each collection's
  MAIN languages — its one-language index groups, largest first, until
  they hold `[ask] translate_share` of its documents (`main_of`), plus
  CJK's three — and "other" is searched as typed. The other one-language
  groups are not searched by the text leg at all, unless the query is
  written in their language (as typed, below): the vector leg covers them.
  Measured offline (docs/notes/one-language-per-work.md, "Do we need query
  translation?"): translating into gutenberg's en, fr, fi, de alone beat
  all nineteen — this rule, re-scored: descriptive MRR 0.231 → 0.245,
  R@50 0.605 → 0.630 (+74/−33), titles R@10 0.769 → 0.821, R@50 0.897 →
  0.949 — and an index searched as typed in
  place of a translation always lost. Every language held, "other"'s
  forty-odd too, only when asked: the Ask page's "all languages",
  `all_languages` on the API, `lang:all` in the question. A restriction
  (`lang:hu`) translates into what it names, main or not.
- **By the faster model.** The translation model (TRANSLATE_URL,
  app/translate.py: MADLAD-400 on the GPU) whenever the node has one; the
  chat model otherwise, or when it fails. Measured on the node for the 19
  main languages: 0.76–1.75 s against 56–192 s with the GPU busy, and the
  chat model made the white whale a white shark.
- **Unless the query says otherwise.** `lang:de` (or `lang:de,fr`) in the
  query restricts it with no model call. Otherwise
  `llm.language_restriction` looks for an instruction such as "solo testi
  in tedesco". A restriction is a FILTER (§5.2: a filter restricts,
  nothing boosts): both legs and the catalog see only records in those
  languages, and the page names it.
"""
from __future__ import annotations

import contextvars
import re
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field

from . import cancel, config, fts, llm, query_language
from . import translate as mt

#: `lang:de` / `lang:de,fr` — the form that cannot be misread
_EXPLICIT = re.compile(r"(?<!\S)lang:([a-z]{2,3}(?:,[a-z]{2,3})*)(?!\S)", re.I)

_cache: dict[tuple, "LanguagePlan"] = {}
_cache_lock = threading.Lock()
_CACHE_MAX = 256

#: the mixed text index groups: many languages each, never a main language
MIXED = ("cjk", "other")

#: THE READER'S "QUICK" TEXT SEARCH (operator, 2026-11-09): the text leg
#: searches only the query's own language and these, and the query is
#: translated into these alone. A reader's choice on the Ask page (RULE 2),
#: beside Quality / Speed; "Quality" (the default) is the main languages as
#: before (05 §5.2). München's probe the same day: wikipedia's ten language
#: indexes cost 13.2 s a variant searched one after the other.
QUICK_LANGS = ("en",)
_quick: contextvars.ContextVar[bool] = contextvars.ContextVar("louise_quick_text_search", default=False)


@contextmanager
def quick(on: bool):
    """The plans made inside are Quick (`QUICK_LANGS`) when `on`."""
    token = _quick.set(bool(on))
    try:
        yield
    finally:
        _quick.reset(token)
#: (fts_dir, groups, share) -> (computed at, meta mtimes, main languages)
_main_cache: dict[tuple, tuple[float, tuple, tuple[str, ...]]] = {}
#: a GROWING index (the worker committing) is recounted at most this often;
#: an index that has not changed is never recounted
_MAIN_TTL_S = 300.0

#: COUNTED OFF THE QUESTION'S PATH (München, 2026-12-10: "Chi era Giulio
#: Cesare?" waited 15 s for its language reading behind these counts — a fresh
#: process counted every collection's groups one after the other in 22.25 s,
#: wikidata 7.12 s and wikipedia 6.53 s of it). A stale count is served at once
#: and counted again here, on a thread of its own, once no question has run in
#: this process for RECOUNT_QUIET_S (`dispatch.quiet_s`) — at most
#: RECOUNT_WAIT_S after it was asked for, whatever runs then. The standard:
#: HTTP's stale-while-revalidate (RFC 5861), a cache's stale entry served while
#: it is fetched again in the background.
RECOUNT_QUIET_S = 2.0
RECOUNT_WAIT_S = 600.0
#: collections counted at once where a question must count (nothing cached:
#: a collection new to this process). tantivy's cardinality leaves the GIL
#: (measured 2026-12-10: four at once 0.08 s against 0.29 s one after the
#: other, a Python loop beside it not slowed)
COUNT_THREADS = 8
#: the reading's answer is waited for at most this long: above the chat
#: model's own load bound (120 s in its file) and the reading's timeout
#: (`llm.RESTRICT_TIMEOUT_S`); past it the search goes on unchecked
READING_WAIT_S = 300.0
#: how long the reading waits for the plan's own cache before it is asked
#: anyway: a cached plan answers in milliseconds, a count takes seconds
SKIP_WAIT_S = 0.05
#: key -> (collection, share) of the counts to make again, in the order asked
_recount: dict[tuple, tuple[object, float]] = {}
_recount_lock = threading.Lock()
_recount_cv = threading.Condition(_recount_lock)
_recounter: threading.Thread | None = None


@dataclass
class LanguagePlan:
    #: the query without its language instruction — what every leg ranks by
    core: str
    #: ISO codes the documents must be written in; () = every language
    only: tuple[str, ...] = ()
    #: code -> `core` in that language
    translations: dict[str, str] = field(default_factory=dict)
    #: off (not asked for) · ok · unavailable (the model could not be asked:
    #: every language searched with the query as typed)
    status: str = "off"
    #: who translated: "translation model" · "chat model" · "" (nobody)
    by: str = ""
    #: went out in every language held, not only the main ones (on request)
    every: bool = False
    #: the reader's scope, one of SCOPES: main, extended or all
    scope: str = "main"
    #: the language the query is written in, as the chat model read it with
    #: the restriction (`llm.Reading.lang`); None when nobody said — one hit
    #: per work shows a work in it (app/ask/works.py)
    query_lang: str | None = None
    #: who named `query_lang`: "reading" (the chat model) · "guess" (no model,
    #: app/query_language.py, when the reading is unavailable or names none)
    #: · "" (nobody)
    query_lang_by: str = ""
    #: the main languages translated into (05 §5.2, amended 2026-10-10),
    #: largest first, the union over the search's collections; () when the
    #: search is not narrowed to them (translation off, a restriction, every
    #: language asked for)
    main: tuple[str, ...] = ()
    #: str(collection.fts_dir) -> that collection's main languages; a
    #: collection absent here has its every index searched, as before
    main_by: dict[str, tuple[str, ...]] = field(default_factory=dict)
    #: the reader's Quick text search: only the query's language and
    #: QUICK_LANGS (a restriction the query names still wins)
    quick: bool = False
    #: WHERE THE PLAN'S TIME WENT (München, 2026-12-12: "languages" 2.6 s at
    #: four languages, 3.3 s at ten, one number for two model calls in a row):
    #: the wait for the chat model's reading, and the translation, in ms
    reading_ms: float = 0.0
    translate_ms: float = 0.0

    def quick_langs(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(c for c in (self.query_lang, *QUICK_LANGS) if c))

    def main_for(self, collection) -> tuple[str, ...] | None:
        """The one-language groups the text leg searches in `collection`
        besides the query's own; None = every one of them."""
        return self.main_by.get(str(collection.fts_dir))

    def searches(self, group: str) -> bool:
        """Whether the text index group `group` may hold a wanted record."""
        if self.quick and not self.only:
            return any(fts.group_for(c) == group for c in self.quick_langs())
        return not self.only or any(fts.group_for(c) == group for c in self.only)

    def lang_filter(self, group: str) -> list[str] | None:
        """The languages to keep inside a MIXED group; None where the group
        is one language, and so already the filter."""
        if group not in ("cjk", "other"):
            return None
        if self.quick and not self.only:
            return [c for c in self.quick_langs() if fts.group_for(c) == group]
        if not self.only:
            return None
        return [c for c in self.only if fts.group_for(c) == group]

    def variants(self, group: str, held: list[str] | None = None,
                 main: tuple[str, ...] | None = None) -> list[str]:
        """The query texts to run against `group`, one per language —
        `held` being the languages that group's index holds. A mixed group
        with a language no translation reached is also searched as typed.

        `main` (`main_for`): a one-language group that is neither main nor
        the query's own language gets NO variant — the text leg does not
        search it (05 §5.2, amended 2026-10-10: searched as typed it brought
        another stemmer's noise into the leg's top positions, and its
        translation the same). The mixed groups are searched as before.

        THE QUERY'S OWN LANGUAGE IS SEARCHED AS TYPED (amended 2026-10-10,
        05 §5.2): its group gets the reader's words, never a translation
        into the language they are already in — MADLAD rewrote 292 of 472
        measured queries into their own language ("Dumas novel about the
        diamond necklace scandal…" → "The Diamond Necklace Scandal at the
        Court of Louis XVI…"). A mixed group gets it the same way, its
        language having no translation."""
        if self.query_lang and group == self.query_lang and group not in MIXED:
            return [self.core]
        if main is not None and group not in MIXED and group not in main:
            return []
        if group in ("cjk", "other"):
            pool = (self.only or (self.quick_langs() if self.quick else ()) or held
                    or (sorted(config.CJK_LANGS) if group == "cjk" else []))
            langs = [c for c in pool if fts.group_for(c) == group]
        else:
            langs = [group]
        out: list[str] = []
        for c in langs:
            t = self.translations.get(c)
            if t and t not in out:
                out.append(t)
        if group in ("cjk", "other") and any(c not in self.translations for c in langs):
            if self.core not in out:
                out.append(self.core)
        return out or [self.core]

    def summary(self) -> dict:
        return {"core": self.core, "only": list(self.only), "status": self.status,
                "by": self.by, "every": self.every, "scope": self.scope}


def reset() -> None:
    with _cache_lock:
        _cache.clear()
        _main_cache.clear()
    with _recount_cv:
        _recount.clear()
        _recount_cv.notify_all()
    llm.reset_readings()


def main_of(counts: dict[str, int], share: float) -> tuple[str, ...]:
    """05 §5.2 (amended 2026-10-10): a collection's MAIN languages — walking
    its text index groups largest first (ties by name), the one-language
    groups of the shortest walk that holds `share` of its documents. A mixed
    group counts in the walk (its documents are the collection's) and is
    never named: it is searched as before. With no count at all, every
    one-language group — nothing is narrowed on a guess."""
    total = sum(max(0, n) for n in counts.values())
    if total <= 0:
        return tuple(sorted(g for g in counts if g not in MIXED)) + (
            tuple(sorted(config.CJK_LANGS)) if "cjk" in counts else ())
    out: list[str] = []
    acc = 0
    for g, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        if n <= 0 or acc / total >= share - 1e-12:
            break
        acc += n
        if g not in MIXED:
            out.append(g)
        elif g == "cjk":
            # CJK'S THREE ONLY WHERE THEY ARE MAIN (operator, 2026-12-12: "the
            # translation shall be limited to the main languages"): the cjk
            # group inside the walk names them, as a one-language group
            # names itself; outside it, they are not translated into
            out.extend(sorted(config.CJK_LANGS))
    return tuple(out)


#: THE READER'S LANGUAGE SCOPE (operator, 2026-12-12): "main only, extended
#: main (exclude only the very rare languages), and all languages" — the
#: main languages walked to `[ask] translate_share` of a collection's
#: documents, to `[ask] extended_share`, or every language it holds. Every
#: one translates only into languages the selected collections hold.
SCOPES = ("main", "extended", "all")


def scope_of(value) -> str:
    """`all_languages` as every caller sends it — a bool (True: all), or one
    of SCOPES — as one of SCOPES."""
    if value is True:
        return "all"
    if isinstance(value, str) and value in SCOPES:
        return value
    return "main"


def extended_share() -> float:
    """`[ask] extended_share` (07 §7.8): the share of a collection's
    documents its EXTENDED main languages hold — every language but the
    very rare ones."""
    from . import platform_config
    default = platform_config.AskConfig().extended_share
    try:
        got = float(getattr(platform_config.load().ask, "extended_share", default))
    except Exception:   # noqa: BLE001
        got = default
    return max(got, translate_share())      # the extended scope holds the main one


def translate_share() -> float:
    """`[ask] translate_share` (07 §7.8), re-read like every Tier-2 key; a
    broken platform.toml leaves the default rather than failing a search."""
    from . import platform_config
    default = platform_config.AskConfig().translate_share
    try:
        return float(getattr(platform_config.load().ask, "translate_share", default))
    except Exception:   # noqa: BLE001
        return default


def _key_and_stamp(collection, share: float) -> tuple[tuple, tuple[str, ...], tuple]:
    """(cache key, the groups, their meta.json mtimes). The mtimes decide only
    WHEN to count again — a stale count is an estimate a little old, which a
    search may use (CLAUDE.md, "a file's change is judged by its content")."""
    groups = tuple(fts.existing_groups(collection))
    mtimes = []
    for g in groups:
        try:
            mtimes.append((fts.base_of(collection) / g / "meta.json").stat().st_mtime_ns)
        except OSError:
            mtimes.append(0)
    return (str(collection.fts_dir), groups, share), groups, tuple(mtimes)


def _count(collection, share: float) -> tuple[str, ...]:
    """Count `collection`'s groups now and keep the main languages."""
    key, groups, stamp = _key_and_stamp(collection, share)
    now = time.monotonic()
    try:
        counts = fts.group_documents(collection)
    except Exception:   # noqa: BLE001 — no count narrows nothing
        counts = {}
    main = main_of({g: counts.get(g, 0) for g in groups}, share)
    with _cache_lock:
        if len(_main_cache) >= _CACHE_MAX:
            _main_cache.clear()
        _main_cache[key] = (now, stamp, main)
    return main


def _cached(collection, share: float) -> tuple[str, ...] | None:
    """The kept count, or None where this process never counted it. A count
    whose index changed is served as it is and counted again OFF THE
    QUESTION'S PATH (`_recount_later`) once `_MAIN_TTL_S` has passed."""
    key, _groups, stamp = _key_and_stamp(collection, share)
    with _cache_lock:
        hit = _main_cache.get(key)
    if hit is None:
        return None
    if hit[1] != stamp and time.monotonic() - hit[0] >= _MAIN_TTL_S:
        _recount_later(key, collection, share)
    return hit[2]


def main_languages(collection, share: float | None = None) -> tuple[str, ...]:
    """`main_of` for one collection, counted from its own indexes
    (`fts.group_documents`: the distinct documents of each) — never a scan
    of the manifest. Cached on the indexes' path and meta.json mtimes; a
    search never counts an index the worker is writing (`_cached`): only a
    collection this process has never counted is counted here (`warm` counts
    them all at the web's start)."""
    share = translate_share() if share is None else share
    main = _cached(collection, share)
    return _count(collection, share) if main is None else main


def mains_of(collections, share: float) -> list[tuple[str, ...]]:
    """`main_languages` of each collection, in their order. The ones never
    counted are counted several at once (COUNT_THREADS), so a question that
    must count pays the slowest collection, not their sum; the kept ones are
    read here (a pool for them cost 10.6 ms against 2.4 ms for fifteen
    collections, measured 2026-12-11)."""
    cols = list(collections)
    out = [_cached(c, share) for c in cols]
    missing = [i for i, m in enumerate(out) if m is None]
    if len(missing) == 1:
        out[missing[0]] = _count(cols[missing[0]], share)
    elif missing:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(COUNT_THREADS, len(missing)),
                                thread_name_prefix="main-languages") as pool:
            for i, m in zip(missing, pool.map(lambda i: _count(cols[i], share), missing)):
                out[i] = m
    return out  # type: ignore[return-value]


def _recount_later(key: tuple, collection, share: float) -> None:
    """`collection`'s count, made again on the recounter's thread."""
    global _recounter
    with _recount_cv:
        _recount.setdefault(key, (collection, share))
        if _recounter is None or not _recounter.is_alive():
            _recounter = threading.Thread(target=_recount_forever, name="main-languages-recount",
                                          daemon=True)
            _recounter.start()
        _recount_cv.notify_all()


def _quiet_s() -> float:
    try:
        from app.rage import dispatch
        return dispatch.quiet_s()
    except Exception:   # noqa: BLE001 — unread: nothing is known to run
        return float("inf")


def _recount_forever(poll_s: float = 0.25) -> None:
    """THE RECOUNTER: each count asked for, made once no question has run in
    this process for RECOUNT_QUIET_S, or RECOUNT_WAIT_S after it was asked —
    one collection at a time, looking again before each. Never raises."""
    asked = time.monotonic()
    while True:
        with _recount_cv:
            while not _recount:
                _recount_cv.wait(60.0)
                asked = time.monotonic()
            key = next(iter(_recount))
            collection, share = _recount[key]
        if _quiet_s() < RECOUNT_QUIET_S and time.monotonic() - asked < RECOUNT_WAIT_S:
            time.sleep(poll_s)
            continue
        try:
            _count(collection, share)
        except Exception:   # noqa: BLE001, S110 — asked again by the next stale read
            pass
        with _recount_cv:
            _recount.pop(key, None)
            _recount_cv.notify_all()


def drain(timeout_s: float = 30.0) -> bool:
    """Wait until no recount is pending (True), or `timeout_s` (False)."""
    end = time.monotonic() + timeout_s
    with _recount_cv:
        while _recount:
            left = end - time.monotonic()
            if left <= 0:
                return False
            _recount_cv.wait(left)
    return True


def warm(collections=None) -> tuple[int, float]:
    """EVERY COLLECTION'S MAIN LANGUAGES COUNTED AT THE WEB'S START
    (app/warmup.py), so a first question counts none of them: (collections
    counted, seconds). Never raises."""
    t0 = time.monotonic()
    try:
        if collections is None:
            from app import collections as collections_mod
            collections = [c for c in collections_mod.load_all() if not collections_mod.is_annotations(c)]
        cols = list(collections)
        mains_of(cols, translate_share())
    except Exception:   # noqa: BLE001 — a question counts what is missing
        return 0, time.monotonic() - t0
    return len(cols), time.monotonic() - t0


def held_languages(groups) -> set[str]:
    """The languages a set of text index groups is known to hold by their
    names alone: every one-language group, and CJK's three."""
    out: set[str] = set()
    for g in groups:
        if g == "cjk":
            out |= config.CJK_LANGS
        elif g != "other":
            out.add(g)
    return out


def _present(collection, groups) -> set[str]:
    """The languages `collection` holds: a one-language group its own, a
    mixed group what its index says, and `*<group>` (any language of it)
    where its index cannot say."""
    out: set[str] = set()
    for g in groups:
        if g not in MIXED:
            out.add(g)
            continue
        langs = set(fts.group_languages(g, collection))
        # an index that cannot say what it holds: any language of its group
        out |= langs or {f"*{g}"}
    return out


def _held(lang: str, present: set[str]) -> bool:
    """Whether `present` (`_present`) holds `lang`."""
    return lang in present or f"*{fts.group_for(lang)}" in present


def held_everywhere(collection) -> set[str]:
    """Every language the collection's text indexes hold, the mixed groups'
    included — what a search asked for "all languages" goes out in."""
    out: set[str] = set()
    for g in fts.existing_groups(collection):
        out |= set(fts.group_languages(g, collection))
    return out


def _guess_pool(collections, held: set[str]) -> set[str]:
    """The languages a query-language guess may name: every language the
    collections' text indexes hold, the mixed groups' included. An index
    that cannot say leaves the ones known by name."""
    pool = set(held)
    for c in collections:
        try:
            pool |= held_languages(fts.existing_groups(c)) | held_everywhere(c)
        except Exception:   # noqa: BLE001 — a guess is never worth a failed search
            pass
    return pool


def _query_lang(reading, text: str, collections, held: set[str]) -> tuple[str | None, str]:
    """05 §5.2 (amended 2026-10-10): the language the query is written in —
    the reading's when it names one, else the deterministic guess (the
    reading needs the chat model, which the node's runner evicts: without
    it the work was shown in the query's language for 0.59 of found
    queries, 0.79 with the guess, 0.83 with the reading;
    docs/notes/one-language-per-work.md)."""
    lang = getattr(reading, "lang", None)
    if lang:
        return lang, "reading"
    lang = query_language.guess(text, _guess_pool(collections, held))
    return lang, ("guess" if lang else "")


def _translations(core: str, targets: list[str]) -> tuple[dict[str, str], str]:
    """`core` in each target language: the translation model, every one it
    knows in one batch; the chat model if that fails or is not there."""
    if mt.available():
        known = mt.languages()
        ask = [t for t in targets if t in known]
        got = mt.translate([(core, t) for t in ask]) if ask else []
        if got:
            return {t: v for t, v in zip(ask, got) if v}, "translation model"
    got = llm.translate_query(core, targets)
    return got, ("chat model" if got else "")


def explicit(query: str) -> tuple[list[str], str] | None:
    m = _EXPLICIT.search(query)
    if m is None:
        return None
    codes = sorted({c.lower() for c in m.group(1).split(",")})
    return codes, llm.strip_instruction(query, m.start(), m.end())


class _ReadingAhead:
    """`llm.language_restriction(core)` asked on a thread of its own, in the
    caller's context (every ContextVar, as asyncio.to_thread carries it, and
    `cancel.carry`'s token, viewer and trace), while the plan works out the
    languages. A plan its own cache answers needs no reading: the thread waits
    up to SKIP_WAIT_S for that answer (`go`) — a cached plan gives it in
    milliseconds — and asks anyway once that has passed. `result` waits for
    the answer at most READING_WAIT_S, then None (unchecked), and not at all
    once the reader has gone (`cancel.checkpoint` every 0.5 s)."""

    def __init__(self, core: str) -> None:
        self._core = core
        self._reading: llm.Reading | None = None
        self._wanted = True
        self._decided = threading.Event()
        self._done = threading.Event()
        ctx = contextvars.copy_context()
        threading.Thread(target=ctx.run, args=(cancel.carry(self._ask),), name="language-reading",
                         daemon=True).start()

    def _ask(self) -> None:
        try:
            self._decided.wait(SKIP_WAIT_S)
            if self._wanted:
                self._reading = llm.language_restriction(self._core)
        except BaseException:   # noqa: BLE001 — a reading that failed is no reading
            self._reading = None
        finally:
            self._done.set()

    def go(self, wanted: bool = True) -> None:
        """Ask now (`wanted`), or not at all: the plan was cached."""
        self._wanted = wanted
        self._decided.set()

    def result(self) -> llm.Reading | None:
        self.go()
        end = time.monotonic() + READING_WAIT_S
        while not self._done.wait(min(0.5, max(0.0, end - time.monotonic()))):
            cancel.checkpoint()         # a reader who has gone stops the wait
            if time.monotonic() >= end:
                return None
        return self._reading


class _TranslationAhead:
    """THE TRANSLATION BESIDE THE READING (München, 2026-12-12, 4397cf0, node
    paused, medians of 3: the reading 2.3-2.8 s, then the translation 1.6 s at
    four languages and 2.2 s at ten, one after the other). The query as typed
    is translated on a thread of its own while the chat model reads it, into
    the languages the plan would ask unless the reading restricts them; the
    plan keeps what the reading leaves standing (no restriction, the same
    core) and asks only what is missing. The guess of the query's own
    language (no model) leaves it out; a reading that names another asks
    that one after. Only with the translation model, and only while it is
    wholly on the card (`translate.on_card`): the chat model's translation
    would wait behind its own reading, and a paged MADLAD beside the reading
    tripled it (2.3 -> 6.3 s; on the card, languages 2.0 s = the reading)."""

    def __init__(self, core: str, targets: list[str]) -> None:
        self.core = core
        self.targets = list(targets)
        self._got: tuple[dict[str, str], str] = ({}, "")
        self._done = threading.Event()
        ctx = contextvars.copy_context()
        threading.Thread(target=ctx.run, args=(cancel.carry(self._ask),), name="translation-ahead",
                         daemon=True).start()

    def _ask(self) -> None:
        try:
            self._got = _translations(self.core, self.targets)
        except BaseException:   # noqa: BLE001 — a translation that failed is asked again
            self._got = ({}, "")
        finally:
            self._done.set()

    def result(self) -> tuple[dict[str, str], str]:
        """What it translated; ({}, "") if it failed or did not end within
        READING_WAIT_S (the plan then asks as before)."""
        end = time.monotonic() + READING_WAIT_S
        while not self._done.wait(min(0.5, max(0.0, end - time.monotonic()))):
            cancel.checkpoint()
            if time.monotonic() >= end:
                return {}, ""
        return self._got


def _translated(core: str, ask: list[str],
                ahead: _TranslationAhead | None) -> tuple[dict[str, str], str]:
    """`core` in each of `ask`: what the translation ahead holds of it (when
    it translated this very core), the rest asked now."""
    if ahead is None or ahead.core != core:
        return _translations(core, ask) if ask else ({}, "")
    got, by = ahead.result()
    if by:
        kept = {t: got[t] for t in ask if t in got}
        missing = [t for t in ask if t not in ahead.targets]
    else:                                        # it failed: everything is asked now
        kept, missing = {}, list(ask)
    if missing:
        more, more_by = _translations(core, missing)
        kept.update(more)
        by = by or more_by
    return kept, (by if kept else "")


def plan(query: str, collections, translate: bool, every: bool | str = False) -> LanguagePlan:
    """ONE plan per search, shared by every collection in it. Cached per
    (query, languages), so the Ask page's second search — the answer's —
    costs no model call and cannot restrict differently from the first.
    `every` (or `lang:all` in the query) goes out in every language held,
    not only the main ones (`main_languages`)."""
    if not translate:
        lang, by = _query_lang(None, query, collections, set())
        return LanguagePlan(core=query, query_lang=lang, query_lang_by=by, quick=_quick.get())
    found = explicit(query)
    scope = scope_of(every)
    if found is not None and found[0] == ["all"]:
        scope, query_core, found = "all", found[1], None
    else:
        query_core = query
    every = scope == "all"
    # THE READING IS ASKED FIRST: it needs the query alone, and its model call
    # (and the chat model's load) runs while the languages below are worked out
    # (München, 2026-12-10 18:14Z: it went out 15 s late, behind the counts)
    reading = _ReadingAhead(query_core) if found is None else None
    held: set[str] = set()
    main_by: dict[str, tuple[str, ...]] = {}
    #: the languages each collection's text indexes hold by name (Quick's
    #: translation goes only where an index holds its language)
    holds: dict[str, set[str]] = {}
    share = None if every else (extended_share() if scope == "extended" else translate_share())
    #: every language the selected collections hold: nothing is translated
    #: into a language none of them holds (operator, 2026-12-12)
    present: set[str] = set()
    collections = list(collections)
    mains = [()] * len(collections) if every else mains_of(collections, share)
    for c, m in zip(collections, mains):
        groups = fts.existing_groups(c)
        holds.setdefault(str(c.fts_dir), set()).update(held_languages(groups))
        present |= _present(c, groups)
        if every:
            held |= held_languages(groups) | held_everywhere(c)
            continue
        # 05 §5.2 (amended 2026-10-10): its main languages, and CJK's three
        path = str(c.fts_dir)
        main_by[path] = tuple(dict.fromkeys(main_by.get(path, ()) + m))
        held |= set(m)
    quick_on = _quick.get() and not every
    key = (query, scope, quick_on, tuple(sorted(held)), tuple(sorted(main_by.items())))
    with _cache_lock:
        hit = _cache.get(key)
    if reading is not None:
        reading.go(hit is None)            # a cached plan asks nothing
    if hit is not None:
        return hit

    status = "ok"
    ahead = None
    # only with MADLAD wholly on the card: paged, it slowed the reading beside
    # it 2.3 -> 6.3 s, where one after the other cost 3.9 (München, 2026-12-12)
    if found is None and reading is not None and not quick_on and mt.available() and mt.on_card():
        guessed, _ = _query_lang(None, query_core, collections, held)
        early = [t for t in sorted(held) if _held(t, present) and t != guessed]
        if early:
            ahead = _TranslationAhead(query_core, early)
    t_reading = time.monotonic()
    if found is None:
        found = reading.result() if reading is not None else llm.language_restriction(query_core)
        cancel.checkpoint()                # the reader may have gone meanwhile
        if found is None:
            # the chat model did not say whether the query limits its
            # languages: every language is searched. NOT "not translated" —
            # the translations below may well come (operator, 2026-11-28:
            # "languages: query not translated" beside "fan-out: 8 main
            # languages, by the translation model")
            status, found = "unchecked", ([], query_core)
    only, core = found
    query_lang, query_lang_by = _query_lang(found, core or query_core, collections, held)
    if only:
        # a restriction names its languages, main or not, and alone narrows
        main_by = {}
    if quick_on and not only:
        # QUICK: the query's language (searched as typed) and QUICK_LANGS,
        # in every collection, and translated into those alone
        # in every collection, and translated into those alone. A QUICK_LANGS
        # language no selected collection holds is not translated into
        # (operator, 2026-12-12: an Italian question to Normattiva, Italian
        # alone, waited 1-2 s for its English translation; "the useless
        # translations shall be avoided")
        def quick_of(have: set[str]) -> tuple[str, ...]:
            return tuple(dict.fromkeys(l for l in (query_lang, *QUICK_LANGS)
                                       if l and (l == query_lang or l in have)))
        langs = quick_of(set().union(*holds.values()) if holds else set())
        held = set(langs)
        main_by = {path: quick_of(holds.get(path, set())) for path in main_by}
    main = tuple(dict.fromkeys(lang for m in main_by.values() for lang in m))
    targets = [t for t in (sorted(only) if only else sorted(held)) if _held(t, present)]
    # the query's own language is searched as typed, never translated into
    # (05 §5.2, amended 2026-10-10; `LanguagePlan.variants`)
    ask = [t for t in targets if t != query_lang]
    t_translate = time.monotonic()
    reading_ms = round((t_translate - t_reading) * 1000, 1)
    translations, by = _translated(core, ask, ahead) if ask else ({}, "")
    translate_ms = round((time.monotonic() - t_translate) * 1000, 1)
    if ask and not translations:
        status = "unavailable"                 # not translated: the query as typed alone
    result = LanguagePlan(core=core or query_core, only=tuple(only),
                          translations=translations, status=status, by=by, every=every, scope=scope,
                          query_lang=query_lang, query_lang_by=query_lang_by,
                          main=main, main_by=main_by, quick=bool(quick_on and not only),
                          reading_ms=reading_ms, translate_ms=translate_ms)
    if status == "ok":
        with _cache_lock:
            if len(_cache) >= _CACHE_MAX:
                _cache.clear()
            _cache[key] = result
    return result
