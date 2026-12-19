"""A CLOSED pack is a dated snapshot: `pack build --until YYYY-MM-DD`
keeps the records that existed at the origin on that date and nothing
later (pack-format.md §6.1). Which date a record carries for that
decision is the plugin's:

    gutenberg   the PG release date (dcterms:issued) — a book enters the
                catalogue once and never leaves
    pubmed      DateRevised (fallback DateCompleted) — when the record
                last entered or changed in PubMed; a record revised after
                the cutoff is EXCLUDED, because the pack cannot hold the
                pre-revision text (the corpus holds the latest)
    wikipedia   none per record: a dump IS the snapshot, so the cutoff is
                the dump date, checked by the operator, recorded here
    embedded    none (a frozen published dataset)
    met         metadataDate — the INSTANT (UTC, to the millisecond) the Met
                last changed the record (2026-12-12)
    louvre      modified — the DAY the Louvre last updated the notice

THE MET AND THE LOUVRE REPLACE IN PLACE (06 §6.2 `origin_versions =
"replaces"`) AND DATE A RECORD BY ITS LAST CHANGE, so a record dated past
the cutoff is not one that did not exist yet — it may be one that existed
and changed since, whose version at the cutoff is gone. Excluding it would
make the snapshot say the object was not there; keeping it would put a
later state in it. Neither is the origin at the cutoff, so a build to a
period's cutoff REFUSES such a record (`refuses`), naming it; the fetch
hold (app/acquire/cutoff_hold.py) is what keeps one from landing between a
period's cutoff and that period's snapshot. Gutenberg's `issued` dates a
record's ENTRY, never moved by a revision: a record past the cutoff did not
exist at it, and is excluded.

Dates compare as normalised "YYYY-MM-DD" strings; a record with no date
under a plugin that has a rule is excluded and counted (`skipped`), never
silently kept — a snapshot must be reproducible from the rule alone. And
never SILENTLY excluded either (operator, 2026-10-25, "Dateless records,
choice A": "A record a dated snapshot cannot place is a defect to fix,
never a silent exclusion"): `undated` names it, and `hold records build`
records it as the platform's issue `cutoff-undated` on every build, with or
without a cutoff (app/store/issues.py), so it is logged and flagged before any
dated snapshot needs it.
"""
import re
from datetime import datetime, timedelta, timezone

_DATE = re.compile(r"^(\d{4})(?:-(\d{1,2}))?(?:-(\d{1,2}))?")
#: an until read as an instant: `YYYY-MM-DDTHH:MM:SS.ffffffZ` (`normalise_instant`)
_INSTANT = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z$")

RULES = {
    "gutenberg": "issued <= until",
    "pubmed": "revised <= until",
    "wikipedia": "dump date <= until (no per-record filter)",
    "embedded": "dataset snapshot <= until (no per-record filter)",
    "met": "metadataDate <= cutoff instant; a record changed after it refuses the build",
    "louvre": "modified before the cutoff day; a record changed on or after it refuses the build",
}

#: plugins whose record date is the record's LAST CHANGE at an origin that
#: replaces in place: past the cutoff, the record's version at the cutoff is
#: gone, so a build to the cutoff refuses it rather than exclude it (module
#: docstring)
REFUSES_PAST_CUTOFF = frozenset({"met", "louvre"})

#: plugins whose per-record date is an INSTANT, compared with the cutoff
#: instant itself; every other rule compares days
INSTANT_RULES = frozenset({"met"})


def rule_for(plugin: str) -> str:
    return RULES.get(plugin, "no per-record filter")


def normalise(value) -> str | None:
    """'2026-3-7' -> '2026-03-07'; '2026' -> '2026-01-01'; junk -> None."""
    if not value:
        return None
    m = _DATE.match(str(value).strip())
    if not m:
        return None
    y, mo, d = m.group(1), m.group(2) or "1", m.group(3) or "1"
    return f"{y}-{int(mo):02d}-{int(d):02d}"


def normalise_instant(value) -> str | None:
    """'2026-11-06T04:53:14.23Z' -> '2026-11-06T04:53:14.230000Z', in UTC,
    six fraction digits, so that two instants compare as text; an offset is
    converted; no zone or junk -> None (an instant without its zone places
    nothing)."""
    if not value:
        return None
    text = str(value).strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        when = datetime.fromisoformat(text)
    except ValueError:
        return None
    if when.tzinfo is None:
        return None
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def until_for(plugin: str, cutoff: datetime) -> str | None:
    """The `until` a build to the cutoff instant `cutoff` compares each
    record's key with (06 §6.2 record-date: a record belongs when its date is
    at or before the cutoff) — None where the plugin has no per-record rule.

    An instant rule takes the cutoff itself, in UTC. A day rule takes the
    LAST WHOLE DAY before it, in the origin's clock (the zone `cutoff`
    carries): the cutoff is 00:00 on its day, so a record dated that day was
    made after it."""
    if plugin not in KEY_OF:
        return None
    if cutoff.tzinfo is None:
        raise ValueError("a cutoff instant carries its zone (09 §9.4: origin.clock)")
    if plugin in INSTANT_RULES:
        return cutoff.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return (cutoff.date() - timedelta(days=1)).isoformat()


def refuses(plugin: str) -> bool:
    """A record past the cutoff refuses the build (module docstring)."""
    return plugin in REFUSES_PAST_CUTOFF


def record_key(plugin: str, record: dict) -> str | None:
    """The record's cutoff date, from the pack record (not the document).

    NEITHER PLUGIN'S CUTOFF IS §9.5's `date` any more, and that is the
    point: `date` is the WORK's publication date (operator, 2026-09-12),
    while a cutoff asks "when did this record enter or change in the
    origin" — a different question with a different answer.

      gutenberg   `extra.issued`  — PG's release date for its own digital
                  edition. It used to be read from `date`, where it did
                  not belong: `date` is the year of the physical edition
                  PG transcribed (parser 8), often a century earlier, and
                  null where PG does not say — reading it here would cut
                  on the wrong event.
      pubmed      `extra.revised` — DateRevised/DateCompleted, falling
                  back to the publication date. The fallback used to be
                  `extra.date`, which parser 5 removed as a duplicate of
                  the top-level field; it points at that field now, so
                  the behaviour is unchanged.
    """
    if plugin == "gutenberg":
        return normalise((record.get("extra") or {}).get("issued"))
    if plugin == "pubmed":
        extra = record.get("extra") or {}
        return normalise(extra.get("revised") or record.get("date"))
    if plugin == "met":
        return normalise_instant((record.get("extra") or {}).get("metadataDate"))
    if plugin == "louvre":
        return normalise((record.get("extra") or {}).get("modified"))
    return None


#: every `extra` key `record_key` reads, for any plugin: what a record
#: slimmed for the build's own thread keeps of `extra` (pack.build._slim)
RECORD_EXTRA_KEYS = ("issued", "revised", "metadataDate", "modified")


#: what each per-record rule reads, in words, for the issue's detail
KEY_OF = {
    "gutenberg": "extra.issued (PG's release date, dcterms:issued in pg<N>.rdf)",
    "pubmed": "extra.revised (DateRevised, else DateCompleted) nor a publication date",
    "met": "extra.metadataDate (the instant the Met last changed the record, with its zone)",
    "louvre": "extra.modified (the day the Louvre last updated the notice)",
}


def undated(plugin: str, record: dict) -> str | None:
    """None when the record carries the date its plugin's cutoff rule reads,
    or there is no per-record rule; else the issue's detail."""
    if plugin not in KEY_OF:
        return None
    if record_key(plugin, record) is not None:
        return None
    return f"no {KEY_OF[plugin]}; rule `{rule_for(plugin)}`"


def excluded(plugin: str, record: dict, until: str | None) -> str | None:
    """None to keep the record; else the reason it is outside the snapshot."""
    if not until:
        return None
    if plugin not in KEY_OF:
        return None
    key = record_key(plugin, record)
    if key is None:
        return f"no cutoff date ({rule_for(plugin)})"
    if plugin in INSTANT_RULES and not _INSTANT.match(until):
        key = key[:10]          # `--until YYYY-MM-DD` on an instant rule: by its UTC day
    if key > until:
        return f"after cutoff: {key} > {until}"
    return None


def check_until(until: str | None) -> str | None:
    """`YYYY-MM-DD` (a day, inclusive), or an instant as `until_for` writes it."""
    if until is None:
        return None
    if _INSTANT.match(str(until)):
        return str(until)
    norm = normalise(until)
    if norm is None or not re.match(r"^\d{4}-\d{2}-\d{2}$", str(until)):
        raise ValueError(f"--until must be YYYY-MM-DD, got {until!r}")
    return norm
