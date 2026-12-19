"""A cited ARTICLE, pinned by key (05 §5.2 facts-by-key; invariant 4: a
pinned block, never a ranked hit). Operator, 2026-10-13: "art. 12 della
legge sull'emigrazione testo unico 13 novembre 1919, n. 2205" found the act
and ranked other acts' articles above its own; the article was never read.

ONE ENGINE, A GRAMMAR PER LEGAL REFERENCE SOURCE (docs/notes/legal-chunking-
retrieval.md R1, operator's default A, 2026-11-08). Every registered
reference source that answers `article_citations(query, refs, facts)`
(app/plugins/base.py `LegalReferenceSource`; absent = no citations) says,
in its own grammar, which articles the query cites — `ArticleCitation`:
the Work's canonical ids and the article — and how its collections' chunk
labels name an article (`article_of_label`): Normattiva ("art. 2043 c.c.",
"art. 5 della legge 241/1990"), LEGI ("article L121-1 du code de la
consommation"), NeuRIS ("§ 823 Abs. 1 BGB"), EUR-Lex ("Article 5 of
Regulation (EU) 2016/679"). Then, for every citation, in every held
collection that declares validity:
1. the Work, by its key in the collection's own key table
   (`validity_works`): the first of the citation's `keys` held — a
   primary-key lookup each — else every one of its `also` held;
2. the version: the one in force on the query's date (`as_of`), else the
   one shown (the last text);
3. the article: that version's chunk whose label names it — within the
   citation's `annexes` where it names some (a code held after its
   decree's own articles) — read from the index stores as the reader reads
   it (app/ask/reader.py);
4. a REPEALED article — one its source's `article_repealed` says is
   (Normattiva's "ARTICOLO ABROGATO …"; absent = never) — also the last
   version in which it still had its text, with that version's dates: what
   the reader who cites a repealed article is almost always asking for.

ONE LANGUAGE (R1 follow-up b, 2026-11-12). A Work held in several languages
(EUR-Lex: one Work per act per language, all under the act's `celex:` key)
is pinned ONCE: the languages are tried in the query's language (the
language plan's `query_lang`), then the source's `language_preference`,
then name order, and the first whose Work yields the article is pinned —
never once per language held. A key whose Works
are all in one language (Normattiva, LEGI, NeuRIS) is pinned as before.

The note a fact's label ends with is the source's words (`article_notes`,
app/plugins/base.py `ArticleNotes`: "testo vigente", "texte en vigueur",
"geltende Fassung", "text in force"); the fact's field KEYS (`testo`,
`in vigore dal`, `fino al`, `versione`, `chunk`, `modificato da`) are the
API answer's (UI, the Open WebUI pipe, MCP) and do not change.

A citation's key that a collection does not hold pins nothing there: the
four key spaces (`urn:`, `legi:`, `eli:de:`/`jurabk:`, `celex:`) never meet.

Bounded: MAX_ARTICLES articles a query. A collection that cannot be read is
skipped, never fatal: the search answers without the pin."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from app.plugins.base import ArticleCitation, ArticleNotes
# Normattiva's grammar, moved to its reference source unchanged; the names
# stay importable here
from app.refs.normattiva import FORMS, label_token, token  # noqa: F401
from app.engines.validity import annex_key

#: articles pinned per query, whatever the query cites
MAX_ARTICLES = 4
#: characters of one article's text in the answer's context: the chat runs a
#: 16,384-token context and the ranked passages take 24,000 characters
#: (retrieval.ANSWER_SOURCE_CHARS); a code's article runs past 10,000 (p99 of
#: the codes' articles, 2,943 tokens, review §3.5). Cut, and the cut said.
MAX_CHARS = 4_000
_DEFAULT_NOTES = ArticleNotes()


@dataclass(frozen=True)
class Cited:
    """A citation and the source that cited it: its label reader, its
    repealed-article detector, its note's words, its language preference."""
    citation: ArticleCitation
    read: Callable[[str | None], str | None]
    source: Any = None

    @property
    def article(self) -> str:
        return self.citation.article

    def repealed(self, text: str) -> bool:
        return repealed(self.source, text)

    @property
    def notes(self) -> ArticleNotes:
        return getattr(self.source, "article_notes", None) or _DEFAULT_NOTES

    @property
    def languages(self) -> tuple[str, ...]:
        return tuple(getattr(self.source, "language_preference", None) or ())


def repealed(source, text: str) -> bool:
    """The source's own `article_repealed(text)`; absent = never."""
    ask = getattr(source, "article_repealed", None)
    return bool(ask(text)) if ask is not None else False


def citations(query: str, facts: Iterable = (), refs=None) -> list[Cited]:
    """What every legal reference source says the query cites, in registry
    order. A source whose grammar fails cites nothing; the others still do."""
    from app import refs as refs_mod
    facts = list(facts)
    out: list[Cited] = []
    for source in refs_mod.REFS_REGISTRY.values():
        ask = getattr(source, "article_citations", None)
        read = getattr(source, "article_of_label", None)
        if ask is None or read is None:
            continue
        try:
            got = ask(query, refs, facts)
        except Exception:                    # noqa: BLE001 — never fatal to the search
            continue
        out += [Cited(c, read, source) for c in got if c.article]
    return out


def _held(con, key: str) -> bool:
    return con.execute("SELECT 1 FROM validity_works WHERE key=? LIMIT 1", (key,)).fetchone() is not None


def _keys(con, c: ArticleCitation) -> list[str]:
    """The Work's keys this collection holds for one citation: the first of
    `keys` held, else every one of `also` held."""
    first = next((k for k in c.keys if _held(con, k)), None)
    if first is not None:
        return [first]
    return [k for k in c.also if _held(con, k)]


def _versions(con, work: str) -> list[dict]:
    rows = con.execute("SELECT uid, native_id, valid_from, valid_to, has_text, shown, start_basis "
                       "FROM validity WHERE work=? ORDER BY valid_from", (work,)).fetchall()
    return [dict(r) for r in rows]


def _chosen(versions: list[dict], as_of: int | None) -> dict | None:
    if as_of is None:
        return next((v for v in versions if v["shown"]), versions[-1] if versions else None)
    live = [v for v in versions if v["valid_from"] <= as_of
            and (v["valid_to"] is None or as_of < v["valid_to"])]
    return live[-1] if live else None


#: an annex article's label: "<annex>-art. N" (the last segment; whitespace
#: around the hyphen as held: "Allegato 4 … abrogazioni -art. 1")
_ANNEX = re.compile(r"^(?P<annex>.*?\S)\s*-\s*art(?:icolo|\.)", re.I)


def _norm(text: str) -> str:
    return " ".join(text.split())


def in_annex(label: str | None, annexes: tuple[str, ...]) -> bool:
    """Whether a chunk label is in one of the annexes (no annexes: any is):
    its last segment's name before "-art. N", whitespace normalised, EQUALS
    one of them, case as held (every prefix is a full held annex name,
    2026-11-12: stricter than a start). A decree's own "Art. 1." has no annex."""
    if not annexes:
        return True
    name = _annex_of(label)
    return name is not None and name in {annex_key(a) for a in annexes}


def _annex_of(label: str | None) -> str | None:
    """A chunk label's annex (`validity.annex_key`: whitespace normalised,
    case as held — the same spelling the amendments index stores), None
    for an article of the act's own."""
    m = _ANNEX.match(str(label or "").rsplit(" › ", 1)[-1])
    return annex_key(m["annex"]) if m else None


def _holders(chunks: Iterable[dict], read: Callable[[str | None], str | None], tok: str) -> set:
    """The candidates in a held version whose labels carry article `tok`:
    each annex's name, None for an article of the act's own — read from the
    version itself, never a constant (architecture session, 2026-11-12)."""
    return {_annex_of(ch.get("chapter")) for ch in chunks if read(ch.get("chapter")) == tok}


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.casefold())


def names_annex(held: str | None, cited: str) -> bool:
    """Whether a held annex name is the one a query names: its words begin
    with the cited words, case folded — "allegato B" is "Allegato B",
    "ALLEGATO B" and "Allegato B - Regolamento", never "Allegato BB"; the
    query's spelling is the reader's, the held name the origin's."""
    want = _words(cited)
    return bool(held) and bool(want) and _words(held)[:len(want)] == want


def _read_article(collection, native_id: int, want: Cited | str) -> tuple[dict | None, set, tuple[str, ...]]:
    """ONE pass over the version's chunks: its first chunk whose label
    names the article — within the citation's annexes where it names some —
    the candidates that hold that number (`_holders`), and the annexes the
    article was looked for in: the citation's, or the held annexes the
    query's `annex` names (`names_annex`; none held: the cited words
    themselves, which no label and no statement carries). `want` a bare
    token reads labels by Normattiva's grammar."""
    from app.ask import reader
    if isinstance(want, str):
        read, tok, annexes, cited = label_token, want, (), ""
    else:
        read, tok, annexes, cited = want.read, want.article, want.citation.annexes, want.citation.annex
    doc = reader.document(collection, int(native_id))
    chunks = (doc or {}).get("chunks") or []
    if cited and not annexes:
        held = sorted({a for a in (_annex_of(ch.get("chapter")) for ch in chunks) if names_annex(a, cited)})
        # the annex named EXACTLY where the version holds it ("regolamento":
        # "Regolamento", not also "Regolamento 2°"); else every one it begins
        exact = [a for a in held if _words(a) == _words(cited)]
        annexes = tuple(exact or held) or (cited,)
    found = next((ch for ch in chunks if read(ch.get("chapter")) == tok and in_annex(ch.get("chapter"), annexes)),
                 None)
    return found, _holders(chunks, read, tok), tuple(annexes)


def _article(collection, native_id: int, want: Cited | str) -> dict | None:
    return _read_article(collection, native_id, want)[0]


def _by_language(found: list[tuple], query_lang: str | None,
                 prefer: tuple[str, ...]) -> list[list[tuple]]:
    """One key's Works (`found`: (work, versions, version, title, lang)) in
    the order their languages are tried: the query's, then `prefer`, then
    name order — a group per language; the pin stops at the first group that
    yields a fact (R1 follow-up b, review 2026-11-12: the query's language
    may hold the Work and not read its article, French "Article premier").
    The Works with no language come first, as one group that never stops
    the search (no language was chosen). Returns [(group, stops)]."""
    langs = sorted({(f[4] or "").lower() for f in found} - {""})
    if len(langs) <= 1:
        return [(found, False)]
    q = (query_lang or "").lower()
    order = list(dict.fromkeys(([q] if q in langs else []) + [x for x in prefer if x in langs] + langs))
    bare = [f for f in found if not f[4]]
    return ([(bare, False)] if bare else []) + [
        ([f for f in found if (f[4] or "").lower() == x], True) for x in order]


def _day(n) -> str | None:
    from app.engines import validity
    return validity.day_text(n) if n else None


#: amending statements pinned with an article (piece 3): the latest ones
MAX_CHANGES = 12


def _changes(con, work: str, tok: str, annexes: tuple[str, ...] = (), holders: set | None = None) -> list[dict]:
    """What changed the article and its act (app/engines/validity.py `amendments_of`:
    the amending actions each version states, piece 3, operator 2026-11-08)
    — by any canonical id of the Work, the latest MAX_CHANGES, facts as the
    origin states them: the amending act, the day it applies from, the kind.

    Within the citation's `annexes` where it names some (2026-11-12): "art.
    12 c.c." is the code's art. 12, never the preleggi's or the decree's.
    A statement on an article that names NO annex (a bare `#1`, an AKN
    `~art_N`) is held to `holders`, the candidates in the held version whose
    labels carry that article number (`_holders`: an annex name, or None
    for the decree's own): one candidate, the cited annex -> listed; several,
    the cited among them -> listed and marked "the source does not say which
    article N" (it is shown on every candidate's fact; invariant 11: lost
    nowhere, claimed nowhere); the cited not among them -> not listed.

    Cited WITHOUT annexes (a structured code, the decree itself): the bare
    token's statements, as before — an annex's labelled statement never
    reaches the decree's fact — and where several candidates hold the
    number (the c.c.'s decree has its own art. 1 and the code's), the same
    mark: the decree's fact claims a bare `#1` no more than the code's
    does. A structured code holds one candidate: unmarked, unchanged.
    `holders` None (not read): no row is held to it."""
    from app.engines import validity
    keys = [r[0] for r in con.execute("SELECT key FROM validity_works WHERE work=?", (work,))]
    rows = validity.amendments_of(con, keys, tok, annexes=annexes)
    cited = {annex_key(a) for a in annexes}
    kept, ambiguous = [], set()
    for r in rows:
        if r.get("unlabelled") and holders is not None:
            if cited and not (holders & cited):
                continue
            if len(holders) > 1:
                ambiguous.add(id(r))
        kept.append(r)
    rows = kept
    return [{"atto": (r["stating_title"] or r["amending"]).split(" — ")[0] if r["amending_is_stating"]
             else r["amending"], "dal": r["day"], "tipo": r["kind"],
             "su": (f"art. {r['article']}" + (f" ({AMBIGUOUS})" if id(r) in ambiguous else ""))
             if r["article"] else "l'atto"} for r in rows[-MAX_CHANGES:]]


#: a statement on an article number several candidates of the version hold
AMBIGUOUS = "la fonte non indica di quale testo"
#: a provisional start's basis, as the pinned fact says it
PROVISIONAL = {"publication": "data di pubblicazione: la fonte non indica l'entrata in vigore",
               "signing": "data di firma: la fonte non indica l'entrata in vigore",
               "version-date": "data della versione: la fonte non indica l'entrata in vigore"}


def _fact(collection, key: str, act_label: str, c: ArticleCitation, version: dict, chunk: dict,
          note: str, changes: list[dict] | None = None) -> dict:
    fields: dict[str, Any] = {"testo": _capped(str(chunk.get("text") or "")),
                              "in vigore dal": _day(version["valid_from"]),
                              "fino al": _day(version["valid_to"]) or "oggi",
                              "versione": version["uid"], "chunk": chunk.get("chunk_id")}
    if version.get("start_basis"):
        # the origin stated no start (NeuRIS's test phase): the day shown is
        # the act's publication or its signing, said so (validity.describe)
        fields["inizio provvisorio"] = PROVISIONAL.get(version["start_basis"], version["start_basis"])
    if changes:
        fields["modificato da"] = changes
    # an annex the query named is part of the article's id: the decree's own
    # art. 3 and its allegato B's art. 3 are two facts
    where = "".join(_words(c.annex)) + "~" if c.annex else ""
    return {"entity_id": f"{key}~{where}art{c.article.replace('-', '')}", "kind": "articolo",
            "source_id": collection.name,
            "label": f"{act_label} — {c.label} ({note})",
            "fields": fields, "via": None}


def _capped(text: str) -> str:
    if len(text) <= MAX_CHARS:
        return text
    return (text[:MAX_CHARS].rstrip() + f"\n[… testo troncato a {MAX_CHARS} di {len(text)} "
            f"caratteri: il testo intero è nel documento]")


def _today() -> int:
    import datetime as _dt

    from app.engines import validity
    return validity.day_int(_dt.datetime.now(_dt.timezone.utc).date())


def _ended(version: dict, as_of: int | None, *, today: Callable[[], int] = _today) -> bool:
    """Whether the version shown (no date asked) is no longer in force: its
    validity ends on or before today (`valid_to` is exclusive). Its text is
    then the LAST text in force, never "the text in force" (2026-11-13: a
    LEGI article whose last version is ABROGE, an act Normattiva closes,
    were labelled in force with a past "fino al"). Source-independent: the
    dates are validity's, from each plugin's own statement (LEGI's ETAT and
    DATE_FIN, Normattiva's vigenza, NeuRIS's and EUR-Lex's expressions)."""
    end = version.get("valid_to")
    return as_of is None and end is not None and int(end) <= today()


def _ended_note(con, work: str, version: dict, notes: ArticleNotes) -> str:
    """An ended version's words: the text an amendment held here replaced,
    the amended text not held (`validity.changed_at`; 2026-11-21, V3) — or
    the last text in force (a repeal, an expiry)."""
    from app.engines import validity
    try:
        day = validity.changed_at(con, work, version)
    except Exception:   # noqa: BLE001 — the plainer words, never a failed pin
        day = None
    changed = getattr(notes, "changed", None) or _DEFAULT_NOTES.changed
    return changed.format(day=_day(day)) if day is not None else notes.last


def _work_facts(collection, con, key: str, want: Cited, group: list[tuple],
                as_of: int | None) -> list[dict]:
    """The article's facts from each of `group`'s Works: the chosen
    version's, and for a repealed (or absent) article the last text it had."""
    c, notes, out = want.citation, want.notes, []
    for work, versions, v, title, _lang in group:
        act_label = (title or key).split(" — ")[0]
        ch, holders, annexes = _read_article(collection, v["native_id"], want)
        changes = _changes(con, work, c.article, annexes, holders)
        if ch is not None:
            note = (_ended_note(con, work, v, notes) if _ended(v, as_of) else notes.in_force) \
                if as_of is None else notes.as_of.format(day=_day(as_of))
            out.append(_fact(collection, key, act_label, c, v, ch, note, changes))
        if ch is None or want.repealed(str(ch.get("text") or "")):
            for older in reversed([x for x in versions if x["valid_from"] < v["valid_from"]]):
                och = _article(collection, older["native_id"], want)
                if och is not None and not want.repealed(str(och.get("text") or "")):
                    out.append(_fact(collection, key, act_label, c, older, och, notes.last, changes))
                    break
    return out


def pin(query: str, collections: Iterable, facts: Iterable = (), *,
        as_of: int | None = None, store=None, query_lang: str | None = None) -> list[dict]:
    """The cited articles' texts as pinned facts (PinnedFact's fields, as
    dicts: the answer's `facts` list holds them so). `store`: the refs store
    the grammars that need reference data read (a code's title, a German
    abbreviation); None = only those that need none cite. `query_lang`: the
    language a Work held in several is pinned in (the plan's)."""
    from app.store import db
    from app.engines import validity
    cited = citations(query, facts, store)
    if not cited:
        return []
    out: list[dict] = []
    for collection in collections:
        if validity.declared(collection) is None:
            continue
        try:
            con = db.connect(collection)
        except Exception:                    # noqa: BLE001 — the search answers without it
            continue
        try:
            for want in cited:
                c = want.citation
                for key in _keys(con, c):
                    works = [r[0] for r in con.execute(
                        "SELECT work FROM validity_works WHERE key=?", (key,))]
                    found: list[tuple] = []
                    for work in works:
                        versions = _versions(con, work)
                        v = _chosen(versions, as_of)
                        if v is None:
                            continue
                        row = con.execute("SELECT title, lang FROM documents WHERE uid=?",
                                          (v["uid"],)).fetchone()
                        found.append((work, versions, v, row[0] if row else None,
                                      row[1] if row else None))
                    for group, stops in _by_language(found, query_lang, want.languages):
                        before = len(out)
                        out += _work_facts(collection, con, key, want, group, as_of)
                        if len(out) >= MAX_ARTICLES:
                            return out[:MAX_ARTICLES]
                        if stops and len(out) > before:
                            break
        except Exception:                    # noqa: BLE001 — never fatal to the search
            continue
        finally:
            con.close()
    return out[:MAX_ARTICLES]
