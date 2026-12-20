"""RAGE's bench: one collection's row for a window of the card record
(docs/notes/gpu-saturation-plan.md, the testbench; operator, 2026-11-01:
"This is a testbench for all the collections and models to come").

The BEFORE and AFTER rows of every lever were read by hand from three
places — the card's busy share, the worker log's chunks, the gaps. They are
all in the per-second card record now (app/rage/card_record.py: busy,
gates, backlogs, queries, and the documents and chunks done), so a row is
one call:

    louise dev schedule-report --bench wikipedia --since 22:32 --until 22:47

and it says the same things the hand-made rows said: the card's busy share
on its compute engine, chunks and documents a second, the card time lost
and the gaps (a minute's seconds with work waiting and the card short of
busy), the seconds this collection held the encoder gates and whether
another held them too — a row is only a collection's when it ran ALONE.
When it did, the row is also the measurement a RAGE setting is recorded
with (`hold rage-settings record`, 09 §9.19), and the command is printed.

TWO WINDOWS ARE COMPARED BY WHAT THEY CARRIED (2026-12-20). Chunks a second
follows how the window's documents were cut: one tree, one pair, one
evening read 6.4 to 24.6 of them by ten minutes (docs/notes/measuring.md
§14). The row therefore says the CHARACTERS sent as well — a second, a
chunk, and per request-second held, which is the encoder's speed as this
collection met it and the figure that survives a shared card — wherever
the record has them (a second written before 2026-12-20 has none; the row
says how many of its chunks it knows the characters of, and gives a rate
only when it knows them all). A figure is a chunk whose work is its image,
not its text: a window that embedded figures reads low in characters, and
the row cannot tell them apart yet.

THE SPEED IS IN TOKENS A SECOND (the same day; the operator: "C", then "it
is really advisable, highly advisable to have this measure as a global
throughput, because in the end that's what matters"). A chunk is not a
unit: its size is its collection's chunker's. The unit every encoder
server reports is the tokens it evaluated (`usage.prompt_tokens`), and the
record has them wherever the server states them (app/rage/card_record.py).
A row gives tokens a second, tokens a text and tokens per request-second;
`whole` is the same for the WHOLE NODE, every collection on every encoder
at once; and `levels` answers the question that figure is for — "if I have
one collection embedding or 10 collections embedding ... if it stays
somehow stable, or I have drops when I add more collection, or vice versa"
— by sorting the window's minutes by how many collections were embedding
in them. Each level gives its spread (the tenth, the median and the
ninetieth of its minutes), because a difference smaller than a level's own
swing is not one (docs/notes/measuring.md §14). TWO THINGS A TOKEN COUNT
DOES NOT REMOVE, and the lines say them: a token of one encoder is not the
work of a token of another, so the whole node's figure names its models;
and long texts run fewer tokens a second than short ones on the same card
(a request is padded to its longest text, and attention grows faster than
length), so tokens a text stands beside the rate.

THE STANDARD THIS DOES NOT USE for the whole node's figure: LocalAI 5.3.0
exposes `localai_tokens_total` (OpenTelemetry, by user, model and kind),
and `rate()` of it in a Prometheus is tokens a second with no code here.
The node runs no Prometheus (card_record.py says what adopting one takes),
and that counter knows no collection; the record does, at one line a second.

Read-only: it reads the record and nothing else.
"""
from __future__ import annotations

import statistics
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

from . import card_record

#: another collection holding the gates less than this share of the
#: collection's own seconds still leaves the row "alone" (a stray request)
ALONE_BELOW = 0.02
#: a window shorter than this is not a measurement to record a setting by
RECORD_MIN_S = 600
#: `levels`: a minute counts only if the record has this share of its
#: seconds, and work was waiting for this share of them — a minute the
#: collections ran dry in says how much they had, not what the card gives
MINUTE_WHOLE = 0.9
MINUTE_FED = 0.9
#: a level with fewer minutes than this gives no spread
SPREAD_MIN = 5
#: the record's name for requests no collection's stream sent (a gate's
#: check, a sample proof): the card's work, and no collection embedding
OUTSIDE = "-"
#: `shown`, the System page's figures: the whole node over the last NOW_S,
#: the last LEVELS_S by level, read again at most every SHOWN_TTL_S — one
#: pass over at most two of the record's day files (1 s for a day of five
#: collections, 47 MB, measured 2026-12-20)
NOW_S = 600
LEVELS_S = 24 * 3600
SHOWN_TTL_S = 300
_shown_memo: dict = {"at": 0.0, "dir": None, "got": None}
_shown_lock = threading.Lock()


@dataclass(frozen=True)
class Row:
    collection: str
    since: float
    until: float
    seconds: int                      # seconds recorded in the window
    card_seconds: int                 # of those, with the card's figure
    busy: float | None                # mean busy share of the compute engine
    docs: int
    chunks: int
    waiting_s: int                    # seconds this collection had work waiting
    held_s: float                     # request-seconds it held the encoder gates
    query_s: int                      # seconds a person's query held the claim
    lost_per_min: float               # card time unused with work waiting, s/min
    gaps_per_min: float               # seconds idle with work waiting, s/min
    others: dict[str, float] = field(default_factory=dict)  # other collections' held s
    chars: int = 0                    # characters of the chunks below
    chars_chunks: int = 0             # the chunks whose characters the record has
    tokens: int = 0                   # tokens its answers stated
    token_texts: int = 0              # the texts of those answers
    token_s: float = 0.0              # the request-seconds of those answers
    untold_texts: int = 0             # texts whose answer stated no tokens
    models: tuple[str, ...] = ()      # the encoder models that answered it

    @property
    def chunks_per_s(self) -> float:
        return self.chunks / self.seconds if self.seconds else 0.0

    @property
    def tokens_known(self) -> bool:
        """Every answer of the window stated its tokens: only then are the
        tokens the window's, and a rate over it given."""
        return self.token_texts > 0 and self.untold_texts == 0

    @property
    def tokens_per_s(self) -> float | None:
        return self.tokens / self.seconds if self.tokens_known and self.seconds else None

    @property
    def tokens_per_text(self) -> float | None:
        """Mean tokens of a text, over the answers that stated them."""
        return self.tokens / self.token_texts if self.token_texts else None

    @property
    def tokens_per_held_s(self) -> float | None:
        """Tokens per second of the requests that stated them: the
        encoder's speed as this collection's requests met it."""
        return self.tokens / self.token_s if self.token_s > 0 else None

    @property
    def chars_per_chunk(self) -> float | None:
        """Mean characters of a chunk, over the chunks the record knows."""
        return self.chars / self.chars_chunks if self.chars_chunks else None

    @property
    def chars_known(self) -> bool:
        """Every chunk of the window has its characters: only then is a
        rate of characters the window's."""
        return bool(self.chunks) and self.chars_chunks == self.chunks

    @property
    def chars_per_s(self) -> float | None:
        return self.chars / self.seconds if self.chars_known and self.seconds else None

    @property
    def chars_per_held_s(self) -> float | None:
        """Characters per request-second this collection held the gates:
        the encoder's speed as its requests met it, whoever else was on
        the card."""
        return self.chars / self.held_s if self.chars_known and self.held_s > 0 else None

    @property
    def docs_per_s(self) -> float:
        return self.docs / self.seconds if self.seconds else 0.0

    @property
    def alone(self) -> bool:
        return sum(self.others.values()) <= ALONE_BELOW * max(self.held_s, 1.0)

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out.update(chunks_per_s=round(self.chunks_per_s, 3), docs_per_s=round(self.docs_per_s, 3),
                   alone=self.alone,
                   chars_per_chunk=_rounded(self.chars_per_chunk), chars_per_s=_rounded(self.chars_per_s),
                   chars_per_held_s=_rounded(self.chars_per_held_s),
                   models=list(self.models), tokens_known=self.tokens_known,
                   tokens_per_s=_rounded(self.tokens_per_s), tokens_per_text=_rounded(self.tokens_per_text),
                   tokens_per_held_s=_rounded(self.tokens_per_held_s))
        return out


def _rounded(x: float | None) -> float | None:
    return None if x is None else round(x, 1)


def row(collection: str, since: float, until: float, *, out_dir: Path | None = None,
        card: str | None = None) -> Row:
    """The window's row for `collection`, from the record."""
    rows = list(card_record.read(since, until, out_dir))
    w = card_record.summarize(rows, minute=False, card=card)
    if not w:
        return Row(collection, since, until, 0, 0, None, 0, 0, 0, 0.0, 0, 0.0, 0.0, {})
    w = w[0]
    per_min = 60.0 / w.seconds if w.seconds else 0.0
    return Row(collection=collection, since=since, until=until, seconds=w.seconds,
               card_seconds=w.card_seconds, busy=w.busy,
               docs=w.docs.get(collection, 0), chunks=w.chunks.get(collection, 0),
               waiting_s=w.backlog.get(collection, 0),
               held_s=round(w.served.get(collection, 0.0), 1), query_s=w.query,
               lost_per_min=round(w.lost * per_min, 1), gaps_per_min=round(w.gaps * per_min, 1),
               others={p: round(s, 1) for p, s in w.served.items() if p != collection and s > 0},
               chars=w.chars.get(collection, 0), chars_chunks=w.chars_chunks.get(collection, 0),
               tokens=w.tokens.get(collection, 0), token_texts=w.token_texts.get(collection, 0),
               token_s=round(w.token_seconds.get(collection, 0.0), 1),
               untold_texts=w.untold.get(collection, 0),
               models=tuple(sorted(w.models.get(collection, ()))))


def text(r: Row) -> str:
    """The row as the scheduling log writes it."""
    if not r.seconds:
        return f"{r.collection}: nothing recorded in the window"
    busy = "—" if r.busy is None else f"{r.busy:.1%}"
    who = "alone" if r.alone else "NOT alone: " + ", ".join(
        f"{p} held {s:.0f} s" for p, s in sorted(r.others.items(), key=lambda x: -x[1]))
    return (f"{r.collection}: {busy} busy (compute engine) at {r.chunks_per_s:.1f} chunks/s "
            f"({r.docs_per_s:.2f} docs/s); lost {r.lost_per_min:.1f} s/min, gaps "
            f"{r.gaps_per_min:.1f} s/min; work waiting {r.waiting_s} of {r.seconds} s, held "
            f"{r.held_s:.0f} request-s, queries {r.query_s} s; {who}; "
            f"{r.chunks:,} chunks, {r.docs:,} documents in {r.seconds} s" + _carried(r)
            + _stated(r.tokens, r.token_texts, r.token_s, r.untold_texts, r.seconds, asked=bool(r.chunks)))


def _carried(r: Row) -> str:
    """What the window's chunks carried, as far as the record has it."""
    if not r.chunks:
        return ""
    if not r.chars_chunks:
        return "; characters not recorded (a record written before they were counted)"
    size = f"{r.chars_per_chunk:,.0f} chars a chunk"
    if not r.chars_known:
        return (f"; characters recorded for {r.chars_chunks:,} of {r.chunks:,} chunks ({size}): "
                f"no rate of characters for the whole window")
    held = "" if r.chars_per_held_s is None else f", {r.chars_per_held_s:,.0f} chars per request-second"
    return f"; {r.chars_per_s:,.0f} chars/s, {size}{held}"


def _stated(tokens: int, texts: int, held_s: float, untold: int, seconds: int, *,
            asked: bool) -> str:
    """The tokens of a window, as far as its answers stated them: a rate
    over the window only where every answer did."""
    if not texts:
        if untold:
            return ("; tokens not stated (the encoder's server states none: LocalAI gives "
                    "`usage` from 5.3.0, or with its #13671 carried)")
        return "; tokens not recorded (a record written before they were counted)" if asked else ""
    size = f"{tokens / texts:,.0f} tokens a text"
    held = f", {tokens / held_s:,.0f} tokens per request-second" if held_s > 0 else ""
    if untold:
        return (f"; tokens stated for {texts:,} of {texts + untold:,} texts ({size}{held}): "
                f"no rate of tokens for the whole window")
    return f"; {tokens / seconds:,.0f} tokens/s, {size}{held}" if seconds else f"; {size}{held}"


# ------------------------------------------------------------------ the whole node

@dataclass(frozen=True)
class Whole:
    """The whole node's row for a window: every collection, every encoder."""
    since: float
    until: float
    seconds: int
    card_seconds: int
    busy: float | None                # mean busy share of the compute engine
    tokens: int                       # tokens the window's answers stated
    texts: int                        # the texts of those answers
    token_s: float                    # the request-seconds of those answers
    untold: int                       # texts whose answer stated none
    query_s: int                      # seconds a person's query held the claim
    waiting_s: int                    # seconds with work waiting and no query
    collections: dict[str, int] = field(default_factory=dict)   # collection -> its tokens
    models: dict[str, int] = field(default_factory=dict)        # encoder model -> its tokens

    @property
    def tokens_known(self) -> bool:
        return self.texts > 0 and self.untold == 0

    @property
    def tokens_per_s(self) -> float | None:
        return self.tokens / self.seconds if self.tokens_known and self.seconds else None

    @property
    def tokens_per_text(self) -> float | None:
        return self.tokens / self.texts if self.texts else None

    @property
    def tokens_per_busy_s(self) -> float | None:
        """Tokens per second the card computed: what it gives while it
        works. Against tokens a second it tells a card kept waiting (this
        holds, that falls) from a card that works and yields less (both
        fall). Only where the card's figure covers the window."""
        if not self.tokens_known or not self.busy or self.card_seconds < MINUTE_WHOLE * self.seconds:
            return None
        return self.tokens / (self.busy * self.seconds)

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out.update(tokens_known=self.tokens_known, tokens_per_s=_rounded(self.tokens_per_s),
                   tokens_per_text=_rounded(self.tokens_per_text),
                   tokens_per_busy_s=_rounded(self.tokens_per_busy_s))
        return out


def whole_of(windows: Iterable["card_record.Window"], since: float, until: float) -> Whole:
    """The whole node's row over the windows given, summed (one window, or
    the minutes of a stretch)."""
    seconds = card_seconds = tokens = texts = untold = query = waiting = 0
    busy_sum = token_s = 0.0
    collections: dict[str, int] = {}
    models: dict[str, int] = {}
    for w in windows:
        seconds += w.seconds
        card_seconds += w.card_seconds
        busy_sum += w.busy_sum
        query += w.query
        waiting += w.waiting
        tokens += sum(w.tokens.values())
        texts += sum(w.token_texts.values())
        token_s += sum(w.token_seconds.values())
        untold += sum(w.untold.values())
        for n, t in w.tokens.items():
            if t:
                collections[n] = collections.get(n, 0) + t
        for m, t in w.model_tokens.items():
            if t:
                models[m] = models.get(m, 0) + t
    return Whole(since=since, until=until, seconds=seconds, card_seconds=card_seconds,
                 busy=busy_sum / card_seconds if card_seconds else None, tokens=tokens,
                 texts=texts, token_s=round(token_s, 1), untold=untold, query_s=query,
                 waiting_s=waiting, collections=collections, models=models)


def minutes(since: float, until: float, *, out_dir: Path | None = None,
            card: str | None = None) -> list["card_record.Window"]:
    """The window's minutes, from the record, in one pass over it."""
    return card_record.summarize(card_record.read(since, until, out_dir), minute=True, card=card)


def whole(since: float, until: float, *, out_dir: Path | None = None,
          card: str | None = None) -> Whole:
    """The window's row for the whole node, from the record."""
    return whole_of(card_record.summarize(card_record.read(since, until, out_dir),
                                          minute=False, card=card), since, until)


def _shares(parts: dict[str, int], total: int, most: int = 4) -> str:
    ranked = sorted(parts.items(), key=lambda x: (-x[1], x[0]))
    said = [f"{'no collection' if name == OUTSIDE else name} {n / total:.0%}"
            for name, n in ranked[:most]]
    if len(ranked) > most:
        said.append(f"{len(ranked) - most} more {sum(n for _, n in ranked[most:]) / total:.0%}")
    return ", ".join(said)


def text_whole(x: Whole) -> str:
    if not x.seconds:
        return "the whole node: nothing recorded in the window"
    busy = "—" if x.busy is None else f"{x.busy:.1%}"
    head = f"the whole node: {busy} busy (compute engine)"
    told = _stated(x.tokens, x.texts, x.token_s, x.untold, x.seconds, asked=True)
    if not x.tokens_known:
        return head + told + f"; in {x.seconds} s"
    per_busy = "" if x.tokens_per_busy_s is None else \
        f", {x.tokens_per_busy_s:,.0f} tokens per second the card computed"
    return (f"{head} at {x.tokens_per_s:,.0f} tokens/s{per_busy}; {x.tokens_per_text:,.0f} tokens a "
            f"text; {x.tokens:,} tokens in {x.seconds} s, queries {x.query_s} s; "
            f"encoders: {_shares(x.models, x.tokens)}; collections: {_shares(x.collections, x.tokens)}")


@dataclass
class Level:
    """The minutes of a window in which `collections` collections were
    embedding at once."""
    collections: int
    minutes: int = 0
    seconds: int = 0
    tokens: int = 0
    texts: int = 0
    busy_sum: float = 0.0
    busy_minutes: int = 0
    rates: list[float] = field(default_factory=list)      # tokens/s of each minute
    names: dict[str, int] = field(default_factory=dict)   # collection -> minutes it was among them
    models: dict[str, int] = field(default_factory=dict)  # encoder model -> tokens

    @property
    def tokens_per_s(self) -> float:
        return self.tokens / self.seconds if self.seconds else 0.0

    @property
    def tokens_per_text(self) -> float | None:
        return self.tokens / self.texts if self.texts else None

    @property
    def busy(self) -> float | None:
        return self.busy_sum / self.busy_minutes if self.busy_minutes else None

    @property
    def spread(self) -> tuple[float, float, float] | None:
        """(tenth, median, ninetieth) of the minutes' tokens a second —
        `statistics.quantiles`, the inclusive method (the minutes are the
        whole level, not a sample of a larger one)."""
        if len(self.rates) < SPREAD_MIN:
            return None
        tenths = statistics.quantiles(self.rates, n=10, method="inclusive")
        return tenths[0], statistics.median(self.rates), tenths[8]

    def to_dict(self) -> dict[str, Any]:
        spread = self.spread
        return {"collections": self.collections, "minutes": self.minutes, "seconds": self.seconds,
                "tokens": self.tokens, "tokens_per_s": round(self.tokens_per_s, 1),
                "tokens_per_text": _rounded(self.tokens_per_text),
                "busy": None if self.busy is None else round(self.busy, 3),
                "p10": None if spread is None else round(spread[0], 1),
                "median": None if spread is None else round(spread[1], 1),
                "p90": None if spread is None else round(spread[2], 1),
                "names": dict(self.names), "models": dict(self.models)}


def _embedding(w: "card_record.Window") -> list[str]:
    """The collections an answer of their embeddings came in for, in `w`."""
    return sorted(n for n in set(w.token_texts) | set(w.untold)
                  if n != OUTSIDE and (w.token_texts.get(n, 0) or w.untold.get(n, 0)))


def levels(since: float, until: float, *, out_dir: Path | None = None,
           card: str | None = None) -> tuple[list[Level], dict[str, int]]:
    """`levels_of` the window's minutes, from the record."""
    return levels_of(minutes(since, until, out_dir=out_dir, card=card))


def levels_of(windows: Iterable["card_record.Window"]) -> tuple[list[Level], dict[str, int]]:
    """The minutes given sorted by how many collections were embedding
    in them, and the minutes left out, by reason. A collection was
    embedding in a minute an answer of its embeddings came in; the minute's
    tokens are all the card's, those no collection's stream asked for
    (`OUTSIDE`) among them. LEFT OUT,
    so that a level says what the card gives to that many collections and
    nothing else: a minute the record is short of (the worker stopped), one
    a person's query held the card in (the corpus stood aside), one some
    answer stated no tokens in (its tokens are not all of its tokens), and
    one the collections ran dry in (no work waiting for part of it)."""
    out: dict[int, Level] = {}
    left = {"short": 0, "query": 0, "untold": 0, "dry": 0, "idle": 0}
    for w in windows:
        among = _embedding(w)
        if not among:
            left["idle"] += 1
        elif w.seconds < MINUTE_WHOLE * 60:
            left["short"] += 1
        elif w.query:
            left["query"] += 1
        elif any(w.untold.values()):
            left["untold"] += 1
        elif w.waiting < MINUTE_FED * w.seconds:
            left["dry"] += 1
        else:
            lv = out.setdefault(len(among), Level(collections=len(among)))
            tokens = sum(w.tokens.values())
            lv.minutes += 1
            lv.seconds += w.seconds
            lv.tokens += tokens
            lv.texts += sum(w.token_texts.values())
            lv.rates.append(tokens / w.seconds)
            if w.busy is not None:
                lv.busy_sum += w.busy
                lv.busy_minutes += 1
            for n in among:
                lv.names[n] = lv.names.get(n, 0) + 1
            for m, t in w.model_tokens.items():
                if t:
                    lv.models[m] = lv.models.get(m, 0) + t
    return [out[k] for k in sorted(out)], left


LEFT_OUT = {"short": "the record is short of", "query": "a person's query held the card in",
            "untold": "an answer stated no tokens in", "dry": "the collections ran dry in"}


def text_levels(found: list[Level], left: dict[str, int]) -> list[str]:
    """The levels as lines: one a level, then what was left out."""
    lines = []
    if not found:
        lines.append("by collections embedding at once: no minute of the window is one the levels "
                     "count (work waiting all through it, no query, every answer stating its tokens)")
    else:
        lines.append("by collections embedding at once (minutes with work waiting all through, no "
                     "query, every answer stating its tokens):")
    for lv in found:
        spread = lv.spread
        swing = (f" (a tenth of its minutes under {spread[0]:,.0f}, half under {spread[1]:,.0f}, "
                 f"a tenth over {spread[2]:,.0f})") if spread else " (too few minutes for a spread)"
        busy = "" if lv.busy is None else f", card {lv.busy:.0%} busy"
        size = "" if lv.tokens_per_text is None else f", {lv.tokens_per_text:,.0f} tokens a text"
        who = ", ".join(f"{n} {m} min" for n, m in sorted(lv.names.items(), key=lambda x: (-x[1], x[0]))[:6])
        models = "" if len(lv.models) < 2 else f"; encoders: {_shares(lv.models, max(lv.tokens, 1))}"
        lines.append(f"  {lv.collections:>2}: {lv.minutes:,} min at {lv.tokens_per_s:,.0f} tokens/s{swing}"
                     f"{busy}{size}; {who}{models}")
    out = [f"{n} min {LEFT_OUT[k]}" for k, n in left.items() if n and k in LEFT_OUT]
    if out:
        lines.append("  left out: " + "; ".join(out))
    return lines


def shown(now: float | None = None, *, out_dir: Path | None = None) -> dict | None:
    """What the System page shows of the node's throughput: `now`, the
    whole node over the record's last NOW_S; `embedding`, the collections
    an answer came in for in them; `levels` and `left`, the last LEVELS_S
    by how many collections were embedding. None where the record holds
    nothing. Read at most every SHOWN_TTL_S, and never a page's failure."""
    now = time.time() if now is None else now
    try:
        where = out_dir or card_record.directory()
    except Exception:   # noqa: BLE001 — telemetry never fails a page
        return None
    with _shown_lock:
        if _shown_memo["dir"] == where and 0 <= now - _shown_memo["at"] < SHOWN_TTL_S:
            return _shown_memo["got"]
    got = None
    try:
        every = minutes(now - LEVELS_S, now, out_dir=where)
        if every:
            since = int(now) - int(now) % 60 - NOW_S
            last = [w for w in every if w.start >= since]
            found, left = levels_of(every)
            got = {"now": whole_of(last, since, now),
                   "embedding": len({n for w in last for n in _embedding(w)}),
                   "levels": found,
                   "left": [(n, LEFT_OUT[k]) for k, n in left.items() if n and k in LEFT_OUT],
                   "now_minutes": NOW_S // 60, "levels_hours": LEVELS_S // 3600}
    except Exception:   # noqa: BLE001 — telemetry never fails a page
        got = None
    with _shown_lock:
        _shown_memo.update(at=now, dir=where, got=got)
    return got


def record_command(r: Row, *, batch: int, concurrency: int) -> str | None:
    """`hold rage-settings record` for this row, or None and why not."""
    if not r.alone or r.seconds < RECORD_MIN_S or r.busy is None or not r.chunks:
        return None
    return (f"louise hold rage-settings record {r.collection} --batch {batch} "
            f"--concurrency {concurrency} --busy {r.busy:.3f} "
            f"--chunks-per-s {r.chunks_per_s:.1f} --window-s {r.seconds}")


def why_not_recorded(r: Row) -> str:
    if r.busy is None:
        return "the card's figure is missing (the GPU probe did not answer)"
    if not r.alone:
        return "another collection held the card in the window"
    if r.seconds < RECORD_MIN_S:
        return f"the window is {r.seconds} s; a setting is recorded from {RECORD_MIN_S} s"
    return "no chunk was embedded in the window"
