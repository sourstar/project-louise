"""A BOOK'S PARTS BY ROLE, read from its own text (the operator, 2026-12-07:
"before even judging the model there is an intrinsic flaw in the books'
pre-parsing: 1. summaries are not detected and the summary entries are
parsed as regular periods. 2. The first page of a book is wrongly parsed
mostly missing title, author, printing company and edition date. 3. A
summary of a conference or a collection of different writings is not
detected").

Each paragraph of a record's `sections` gets ONE role:

    pg_header    Project Gutenberg's own header and licence lines (invariant 11 (b))
    title_page   the book's title page and imprint: title, author, edition,
                 place, printer or publisher, year
    toc          a table of contents ("Indice", "Sommario", "Contents"…): the
                 book's own headings, page numbers, or titles with their authors
    argument     a chapter's summary at its head: topics joined by dashes
                 ("Il Cancelliere Caprivi e Crispi. — … — La Francia…")
    byline       a part's own author at its head ("di E. Melchior de Vogüé"):
                 the mark of a COLLECTION of writings by several hands
    body         everything else: the prose a fact is read from

THE VOCABULARY is the standard one, not ours (CLAUDE.md, "do not reinvent
the wheel"): TEI P5's front matter — `titlePage` with `docTitle`,
`docAuthor`, `docEdition`, `docImprint`, `docDate`; `divGen type="toc"`;
`argument`, "a formal list or prose description of the topics addressed by
a subdivision"; `byline`; a collection as `group` of `text`s — and EPUB 3
Structural Semantics (`titlepage`, `toc`, `colophon`, `imprint`). Gutenberg's
EPUBs rarely mark these (ebookmaker writes no `epub:type` on a book's own
title page), so they are DETECTED: deterministic rules over the text alone,
no model, so the same text gives the same roles (invariant 3) and a peer
reproduces them from the origin (invariant 11).

NOTHING IS DROPPED: a role labels a paragraph, the text stays in the record.
Today the roles are computed where the text is READ (the gutenberg-data
pilot reads only `body`); storing them in the record is a format change
(09 §9.5 `sections`) for the operator and Architecture to decide
(docs/notes/gutenberg-structure.md).
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass

#: the rules' version: any change to a rule bumps it (invariant 3's spirit)
VERSION = 1
ROLES = ("pg_header", "title_page", "toc", "argument", "byline", "body")

#: a heading or a first line that names a table of contents, in Gutenberg's main languages
_TOC_WORDS = re.compile(
    r"^\s*(indice|indice generale|sommario|tavola|elenco|contents?|table of contents|index|"
    r"table des mati[èe]res|table|inhalt|inhaltsverzeichnis|[íi]ndice|sum[áa]rio|inhoud|"
    r"sis[äa]llys|tartalom|innehåll|indhold|index capitum|tabula|enhavo|περιεχόμενα|目錄|目录)\b[.:]?",
    re.I)
#: a line ending in a page number ("Pag. 93", "p. 12", "…… 145", "XII")
_PAGE = re.compile(r"(?:\b(?P<pag>pag|pagg|p|pp|s|seite|page|pág)\.?\s*)?\b(?P<n>\d{1,4}|[ivxlcdm]{1,7})\s*\.?\s*$",
                   re.I)
#: dot or dash leaders before a page number or a name
_LEADER = re.compile(r"(\.\s?){3,}|…{1,}|_{3,}|-{3,}")
#: the head of a chapter summary
_ARG_WORDS = re.compile(r"^\s*(sommario|argomento|argomenti|summary|argument|synopsis|r[ée]sum[ée]|"
                        r"inhalt|sumario|sum[áa]rio|argumentum)\b[.:—–-]?", re.I)
_DASHES = re.compile(r"\s[—–]\s|\.\s?[—–]\s?|\s-\s")
#: a byline: "di …", "by …", "par …", "von …", "por …", "door …", "af …", or a name alone
_BY = re.compile(r"^\s*(di|del|dell'|by|par|von|por|de|door|af|av|auctore|a cura di)\s+\S", re.I)
#: what a title page and an imprint are made of
_IMPRINT = re.compile(
    r"\b(edizione|ristampa|tipografia|tip\.|stamperia|stabilimento|editore|editori|edit\.|libraio|"
    r"fratelli|figli|frat\.|& c\.|e c\.|libreria|presso|stampato|"
    r"edition|printed|publisher|published|press|& co\.?|sons|"
    r"[ée]dition|imprimerie|librairie|[ée]diteurs?|chez|"
    r"auflage|verlag|druck|buchhandlung|"
    r"edici[óo]n|imprenta|librer[íi]a|editorial|edi[çc][ãa]o|typographia|"
    r"uitgave|drukkerij|typis|apud|impressum)\b", re.I)
_YEAR = re.compile(r"\b1[4-9]\d\d\b")
_PG = re.compile(r"project gutenberg|gutenberg\.org|^\s*(title|author|release date|language|"
                 r"credits|produced by|character set encoding|most recently updated|translator|"
                 r"editor|original publication)\s*:", re.I | re.M)
#: a paragraph of prose: this many letters, most words lowercase
PROSE_CHARS = 280
#: a title page is read in the book's first paragraphs only, before its first prose
#: (a book of verse has no prose: its poems are not taken for a title page past these)
FRONT_PARAS = 15
#: words that open a division's heading, never a person's name
_DIVISION = re.compile(r"^\s*(capitolo|capo|parte|libro|canto|atto|scena|chapter|part|book|act|scene|chapitre|"
                       r"livre|partie|kapitel|teil|buch|cap[íi]tulo|parte|hoofdstuk|caput|liber|pars|luku)\b",
                       re.I)
#: an argument is looked for in a section's first paragraphs only
ARG_PARAS = 2


@dataclass(frozen=True)
class Roles:
    """`paragraphs[s][p]`: the role of section s's paragraph p (paragraphs
    as the chunker splits them: blank-line separated, empty ones skipped);
    `collection`: the book is a collection of writings by several hands
    (two or more distinct bylines, or a contents naming authors)."""
    paragraphs: tuple[tuple[str, ...], ...]
    collection: bool
    authors: tuple[str, ...]

    def counts(self) -> dict[str, int]:
        out = dict.fromkeys(ROLES, 0)
        for sec in self.paragraphs:
            for r in sec:
                out[r] += 1
        return out


def paragraphs(body: str) -> list[str]:
    """A section's paragraphs exactly as the book chunker splits them."""
    return [p.strip() for p in body.split("\n\n") if p.strip()]


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).casefold()
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^\w]+", " ", s).strip()


def _lines(p: str) -> list[str]:
    return [ln.strip() for ln in p.split("\n") if ln.strip()]


def is_prose(p: str) -> bool:
    """A paragraph of running text: long enough, mostly lowercase words,
    with a sentence end."""
    if len(p) < PROSE_CHARS:
        return False
    words = re.findall(r"[^\W\d_]+", p)
    if len(words) < 30:
        return False
    lower = sum(1 for w in words if w[:1].islower())
    return lower / len(words) >= 0.6 and bool(re.search(r"[.!?;:]", p))


def _page_end(line: str) -> bool:
    """The line ends in a page number: a year ("FIRENZE 1897") is none unless
    a page word says so."""
    m = _PAGE.search(line)
    return bool(m) and (bool(m.group("pag")) or not _YEAR.fullmatch(m.group("n")))


def _toc_line(line: str, headings: set[str]) -> bool:
    """One line of a contents: it ends in a page number, has leaders, or
    names one of the book's own headings."""
    if _page_end(line) and (len(line) < 160) and not is_prose(line):
        stripped = _PAGE.sub("", line).strip(" .…-–—")
        if stripped:
            return True
    if _LEADER.search(line) and len(line) < 200:
        return True
    n = _norm(line)
    return bool(n) and len(n) >= 4 and any(n == h or (len(h) >= 8 and (n.startswith(h) or h.startswith(n)))
                                           for h in headings)


def _toc_share(p: str, headings: set[str]) -> float:
    lines = _lines(p)
    # a contents paragraph that reflowed into one line: split it at its leaders and page numbers
    if len(lines) == 1 and len(p) > 160:
        lines = [x for x in re.split(r"(?<=\d)\s+(?=[^\d\s])|\s*[|/]\s*", p) if x.strip()]
    if not lines:
        return 0.0
    return sum(_toc_line(ln, headings) for ln in lines) / len(lines)


def is_argument(p: str) -> bool:
    """A chapter's summary: named so ("Sommario: …"), or three or more short
    topics joined by dashes."""
    if _ARG_WORDS.match(p) and len(p) < 3000:
        return True
    parts = [x for x in _DASHES.split(p) if x and x.strip(" .")]
    return len(parts) >= 3 and all(len(x.strip()) <= 160 for x in parts) and len(p) < 3000


def byline_name(p: str) -> str | None:
    """The author a byline names ("di E. Melchior de Vogüé" -> "E. Melchior de
    Vogüé"), or None: a short paragraph of one line, a "by" word or a name of
    two to five capitalised words."""
    if "\n" in p.strip() or len(p) > 80 or _IMPRINT.search(p) or _YEAR.search(p) or _DIVISION.match(p) \
            or re.fullmatch(r"[\sIVXLCDM.]+", p):
        return None
    m = _BY.match(p)
    rest = p[m.end() - 1:].strip() if m else p.strip()
    rest = rest.strip(" .,;:")
    words = rest.split()
    if not 2 <= len(words) <= 6:
        return None
    caps = sum(1 for w in words if w[:1].isupper() or w.lower() in ("de", "di", "da", "del", "van", "von", "la", "le"))
    if caps < len(words) or not m and not all(w[:1].isupper() for w in (words[0], words[-1])):
        return None
    return rest


def _title_page_line(p: str) -> bool:
    lines = _lines(p)
    return bool(lines) and all(len(ln) <= 120 for ln in lines) and not is_prose(p)


def roles(sections: Sequence[Sequence[str]]) -> Roles:
    """Every paragraph's role (module docstring). `sections`: the record's
    `[heading, text]` pairs."""
    secs = [(str(h or ""), paragraphs(str(t or ""))) for h, t in sections]
    headings = {n for h, _ in secs for part in h.split("›") if len(n := _norm(part)) >= 4}
    out: list[list[str]] = [["body"] * len(ps) for _, ps in secs]
    seen_prose = False
    # 1. Gutenberg's own lines, anywhere
    for s, (_, ps) in enumerate(secs):
        for i, p in enumerate(ps):
            if _PG.search(p) and not is_prose(p):
                out[s][i] = "pg_header"
    # 2. arguments and bylines at a section's head (a named summary even where it
    #    starts with a contents word: "Sommario: la politica coloniale.")
    names: list[str] = []
    for s, (h, ps) in enumerate(secs):
        if _TOC_WORDS.match(h.split("›")[-1].strip()):
            continue
        head = 0
        for i, p in enumerate(ps[:ARG_PARAS + 1]):
            if out[s][i] != "body" or _toc_share(p, headings) >= 0.6:
                continue
            name = byline_name(p) if i == 0 and s > 0 and _norm(p) not in headings else None
            if name:
                out[s][i] = "byline"
                names.append(name)
                continue
            if head < ARG_PARAS and is_argument(p):
                out[s][i] = "argument"
            head += 1
    # 3. tables of contents: a section headed so, or a run of contents lines
    for s, (h, ps) in enumerate(secs):
        own = {x for x in headings if x != _norm(h.split("›")[-1])}
        headed = bool(_TOC_WORDS.match(h.split("›")[-1].strip()))
        run = False
        for i, p in enumerate(ps):
            if out[s][i] != "body":
                continue
            share = _toc_share(p, own)
            starts = bool(_TOC_WORDS.match(p)) and len(_lines(p)[0]) < 40
            if (headed and not is_prose(p)) or starts or share >= 0.6 or (run and share >= 0.4):
                out[s][i] = "toc"
                run = True
            else:
                run = False
    # 4. the title page: short paragraphs of the book's first ones, before the first prose
    k = 0
    for s, (_, ps) in enumerate(secs):
        for i, p in enumerate(ps):
            if is_prose(p) or k >= FRONT_PARAS:
                seen_prose = True
                break
            k += 1
            if out[s][i] == "body" and _title_page_line(p):
                out[s][i] = "title_page"
        if seen_prose:
            break
    distinct = tuple(dict.fromkeys(names))
    toc_names = _toc_authors(secs, out)
    authors = distinct if len(distinct) >= 2 else tuple(dict.fromkeys((*distinct, *toc_names)))
    return Roles(tuple(tuple(x) for x in out), collection=len(authors) >= 2, authors=authors)


def _toc_authors(secs, out) -> tuple[str, ...]:
    """Names a contents gives after its titles ("Il Regno d'Etruria …
    E. Melchior de Vogüé"): the mark of a collection where the parts carry
    no byline of their own."""
    got: list[str] = []
    for s, (_, ps) in enumerate(secs):
        for i, p in enumerate(ps):
            if out[s][i] != "toc":
                continue
            for ln in _lines(p):
                parts = _LEADER.split(ln)
                tail = parts[-1].strip(" .…") if len(parts) > 1 else ""
                tail = _PAGE.sub("", tail).strip(" .…") if tail else ""
                if tail and byline_name(tail):
                    got.append(byline_name(tail))   # type: ignore[arg-type]
    return tuple(dict.fromkeys(got))


def chunk_roles(sections: Sequence[Sequence[str]], cut: Callable[[str, str], list[str]],
                r: Roles | None = None) -> list[str]:
    """Each chunk's role, in the record's chunk order. `cut(heading, text)`:
    the chunk texts the collection's chunker makes of ONE section — the book
    chunker restarts at every section, so the record's chunks are the
    sections' chunks one after the other (the caller checks it). A chunk
    takes the role most of its characters have; a tie goes to body."""
    r = r or roles(sections)
    out: list[str] = []
    for s, (h, t) in enumerate(sections):
        ps = paragraphs(str(t or ""))
        for text in cut(str(h or ""), str(t or "")):
            weight: dict[str, int] = {}
            for j, p in enumerate(ps):
                if p in text or text in p:
                    weight[r.paragraphs[s][j]] = weight.get(r.paragraphs[s][j], 0) + min(len(p), len(text))
            out.append(max(weight, key=lambda k: (weight[k], k == "body")) if weight else "body")
    return out
