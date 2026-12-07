"""A BOOK'S PARTS BY ROLE, read from its own text and its own markup (the
operator, 2026-12-07: "before even judging the model there is an intrinsic
flaw in the books' pre-parsing: 1. summaries are not detected and the summary
entries are parsed as regular periods. 2. The first page of a book is wrongly
parsed mostly missing title, author, printing company and edition date. 3. A
summary of a conference or a collection of different writings is not
detected"; then "Count marks first, then B + A": the book's own marks first,
rules where it has none; docs/notes/gutenberg-structure.md).

Each paragraph of a record's `sections` gets ONE role:

    pg_header         Project Gutenberg's own lines and the producers' credit (invariant 11 (b))
    title_page        the title page: title, author, edition, place, printer or publisher, year
    imprint           the rights notice on its back ("Proprietà letteraria riservata")
    dedication        "ALLA MIA GINA"
    toc               a table of contents: the book's headings with their pages
    argument          a chapter's summary at its head ("Il Cancelliere Caprivi e Crispi. — …")
    byline            a part's own author at its head ("di E. Melchior de Vogüé")
    signed            a part's own author at its end ("Nicola Vigna (Sezione di Aosta).")
    note              a footnote (app/plugins/gutenberg/notes.py, or the book's own mark)
    transcriber_note  the transcriber's note on the edition
    errata            the errata
    index             a back-of-book index ("Babilonia, 84.")
    caption           an illustration's caption
    catalogue         the publisher's list ("DELLO STESSO AUTORE")
    body              everything else: the prose a fact is read from

THE BOOK'S OWN MARKS FIRST. An ebookmaker EPUB says what most of these are in
its classes (`div.footnote`, `div.verso`, `table.indice`, `div.dedica`, …):
`marks`, per section the runs of the marks each paragraph was written under
(app/plugins/gutenberg/pg_epub.py `sections_marked`), gives a paragraph the
role its mark names, and a kind the book marks anywhere is not guessed by a
rule elsewhere in it. The rules do the rest, and all of it for a book with no
marks.

THE VOCABULARY is the standard one, not ours (CLAUDE.md, "do not reinvent
the wheel"): TEI P5's front and back matter — `titlePage` with `docTitle`,
`docAuthor`, `docEdition`, `docImprint`, `docDate`; `divGen type="toc"` and
`type="index"`; `argument`; `byline`; `signed`; `note place="foot"`;
`figDesc`; a collection as `group` of `text`s — and EPUB 3 Structural
Semantics (`titlepage`, `copyright-page`, `dedication`, `toc`, `index`,
`footnote`, `errata`). No model: the same text and marks give the same roles
(invariant 3) and a peer reproduces them from the origin (invariant 11).

NOTHING IS DROPPED: a role labels a paragraph, the text stays in the record.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

#: the rules' version: any change to a rule bumps it (invariant 3's spirit)
VERSION = 2
ROLES = ("pg_header", "title_page", "imprint", "dedication", "toc", "argument", "byline", "signed", "note",
         "transcriber_note", "errata", "index", "caption", "catalogue", "body")

#: THE BOOK'S MARKS: a class or `epub:type` (the element ignored) and the role it names.
#: Measured on 159 Italian books (docs/notes/gutenberg-structure.md, "Marks").
MARK_ROLES: dict[str, str] = {
    **dict.fromkeys(("footnote", "footnotes", "foot", "footnote-group", "fndef", "endnote", "endnotes",
                     "footnotesnb", "rearnote", "rearnotes"), "note"),
    **dict.fromkeys(("tnote", "tn", "transnote", "tntitle", "covernote", "trnote", "transcriber-note"),
                    "transcriber_note"),
    "errata": "errata",
    "index": "index",
    **dict.fromkeys(("indice", "toc", "contents", "toc-list", "toc-entry", "crono", "tavola"), "toc"),
    **dict.fromkeys(("titlepage", "frontespizio", "booktitle", "coverpage", "halftitlepage"), "title_page"),
    **dict.fromkeys(("verso", "copyright-page", "colophon", "imprint", "imprimatur"), "imprint"),
    **dict.fromkeys(("dedica", "dedication"), "dedication"),
    **dict.fromkeys(("opere", "ads", "catalogue", "advertisement"), "catalogue"),
    **dict.fromkeys(("caption", "figcaption", "figcenter", "figure", "image-center", "figleft", "figright"),
                    "caption"),
    **dict.fromkeys(("sig", "firma", "signature", "signed"), "signed"),
}
#: one paragraph under several marks takes the first of these
MARK_ORDER = ("note", "transcriber_note", "errata", "index", "catalogue", "dedication", "caption", "toc",
              "imprint", "signed", "title_page")
#: marks of verse: the rules never read a line of a poem as contents or a title page
VERSE_MARKS = frozenset({"poem", "stanza", "verse", "poetry", "poem-container", "exipoem", "lg"})
#: a kind the book marks anywhere is not guessed by a rule anywhere else in it
MARKED_OFF = frozenset({"toc", "index", "errata", "transcriber_note", "dedication", "catalogue"})

#: a heading or a first line that names a table of contents, in Gutenberg's main languages
_TOC_WORDS = re.compile(
    r"^\s*_?(indice|indice generale|indice del contenuto|indice delle materie|sommario|tavola|elenco|contents?|"
    r"table of contents|table des mati[èe]res|inhalt|inhaltsverzeichnis|[íi]ndice|sum[áa]rio|inhoud|"
    r"sis[äa]llys|tartalom|innehåll|indhold|index capitum|tabula|enhavo|περιεχόμενα|目錄|目录)\b_?[.:]?",
    re.I)
#: the head of a back-of-book index ("Indice dei nomi", "Indice alfabetico", "Index")
_INDEX_WORDS = re.compile(r"^\s*_?(indice\s+(dei\s+nomi|alfabetico|analitico|delle\s+cose|dei\s+luoghi|"
                          r"delle\s+persone|onomastico|generale\s+alfabetico)|index(\s+of\s+names)?\s*$|"
                          r"register|personenregister|index\s+alphab[ée]tique|table\s+(alphab[ée]tique|analytique|des\s+noms)|"
                          r"alphabetical\s+index|[íi]ndice\s+(alfab[ée]tico|onom[áa]stico))", re.I)
#: a page number ending a contents line: arabic, or roman in capitals
_PAGE = re.compile(r"(?:\b(?P<pag>pag|pagg|p|pp|s|seite|page|pág)\.?_?\s*)?(?<![\w'’])(?<!\d[.,·])(?P<n>\d{1,4}|[IVXLCDM]{1,7})"
                   r"\s*\.?\s*$")
#: dot or dash leaders before a page number or a name
_LEADER = re.compile(r"(\.\s?){3,}|…{1,}|_{3,}|-{3,}")
#: the head of a chapter summary
_ARG_WORDS = re.compile(r"^\s*_?(sommario|argomento|argomenti|summary|argument|synopsis|r[ée]sum[ée]|"
                        r"sumario|sum[áa]rio|argumentum)\b_?[.:—–-]?", re.I)
_DASHES = re.compile(r"\s*[—–]\s*|\s-\s")
#: a byline: "di …", "by …", "par …", "von …", "por …", "door …", "af …"
_BY = re.compile(r"^\s*(di|del|dell'|by|par|von|por|door|af|av|auctore|a cura di)\s+\S", re.I)
#: an initial in a name ("E. Melchior de Vogüé")
_INITIAL = re.compile(r"(?:^|\s)[A-ZÀ-Ý]\.(?:\s|$)")
#: a dedication's opening words, in capitals ("ALLA MIA GINA", "A TE, MIA BUONA GISELDA")
_DEDICA = re.compile(r"^\s*_?(A|AD|AL|ALLA|ALLE|AGLI|AI|ALL['’]|ALLO|TO|À|AUX|AU|AN|DEM|DER|A\s+MIA|IN\s+MEMORIA|"
                     r"ALLA\s+MEMORIA|ALLA\s+CARA|ALL['’]AMICO|ALLE\s+MADRI)\b")
#: what a title page and an imprint are made of
_IMPRINT = re.compile(
    r"\b(edizione|ristampa|tipografia|tip\.|stamperia|stabilimento|editore|editori|edit\.|libraio|"
    r"fratelli|figli|frat\.|& c\.|e c\.|libreria|presso|stampato|"
    r"edition|printed|publisher|published|press|& co\.?|sons|"
    r"[ée]dition|imprimerie|librairie|[ée]diteurs?|chez|"
    r"auflage|verlag|druck|buchhandlung|"
    r"edici[óo]n|imprenta|librer[íi]a|editorial|edi[çc][ãa]o|typographia|"
    r"uitgave|drukkerij|typis|apud|impressum)\b", re.I)
#: the rights notice: the imprint proper
_RIGHTS = re.compile(r"propriet[àa]\s+letteraria|diritti\s+di\s+(propriet|riproduzion|traduzion)|riservat[oi]|"
                     r"contraffatt|prescrizioni\s+(di\s+legge|vigenti)|vigenti\s+prescrizioni|"
                     r"(adempiut[oe]|adempiendo)\s+(a\s+)?(tutte\s+)?(le\s+)?(formalit|prescrizion)|"
                     r"salvaguardia\s+della\s+legge|all\s+rights\s+reserved|copyright|droits\s+de\s+"
                     r"(reproduction|traduction)|tous\s+droits|alle\s+rechte|derechos\s+reservados", re.I)
_YEAR = re.compile(r"\b1[4-9]\d\d\b")
_PG = re.compile(r"project gutenberg|gutenberg\.org|distributed\s+proofread|pgdp\.net|online\s+distributed|"
                 r"^\s*produced\s+by\b|this\s+file\s+was\s+produced|^\s*(title|author|release date|language|"
                 r"credits|produced by|character set encoding|most recently updated|translator|"
                 r"editor|original publication)\s*:", re.I | re.M)
#: the transcriber's note, named
_TN_WORDS = re.compile(r"^\s*_?(nota\s+(del|dei|di)\s+trascri|note\s+(del|dei)\s+trascri|nota\s+di\s+trascrizione|"
                       r"transcriber['’]?s?\s+note|note\s+(du|de)\s+transcripteur|anmerkung(en)?\s+zur\s+"
                       r"transkription|nota\s+del\s+transcriptor)", re.I)
_ERRATA = re.compile(r"^\s*_?(errata|corrigenda|errori\s+(e|di)\s+(correzioni|stampa)|correzioni)\b", re.I)
#: the publisher's list
_CATALOGUE = re.compile(r"^\s*_?(dello\s+stesso\s+autore|del\s+medesimo\s+autore|opere\s+(dello\s+stesso|del\s+"
                        r"medesimo|di\s+\w+)|in\s+preparazione|in\s+corso\s+di\s+stampa|by\s+the\s+same\s+author|"
                        r"du\s+m[êe]me\s+auteur|(other\s+)?books\s+by\b|vom\s+selben\s+verfasser|biblioteca\s+\w+\s*$)", re.I)
#: a list of the book's illustrations, maps or tables: a contents of its own
_LISTS = re.compile(r"^\s*_?(illustrations|list\s+of|elenco\s+delle|indice\s+delle\s+(tavole|illustrazioni|figure)|"
                    r"illustrazioni|tavole|table\s+des\s+(gravures|illustrations|figures)|abbildungen)\b", re.I)
#: one entry of a back-of-book index: "Babilonia, 84." / "Azzorre, 54, 195." / "Bacon, N. (…), 151-52, 157."
_INDEX_LINE = re.compile(r"^[^\W\d_«\"“(][^\n]{0,120}?,\s*(\d{1,3}|1[0-3]\d\d|[IVXLC]{1,6}|[ivxlc]{1,6})"
                         r"(\s*[-–,;]\s*(\d{1,4}|n\.\s*\d+|[IVXLC]{1,6}|[ivxlc]{1,6}))*(\s*e\s*seg+\.?)?\s*\.?$")
#: a paragraph of prose: this many letters, most words lowercase
PROSE_CHARS = 280
#: a title page is read in the book's first paragraphs only, before its first prose
#: (a book of verse has no prose: its poems are not taken for a title page past these)
FRONT_PARAS = 15
#: words that open a division's heading, never a person's name
_DIVISION = re.compile(r"^\s*(capitolo|capo|parte|libro|canto|atto|scena|chapter|part|book|act|scene|chapitre|"
                       r"livre|partie|kapitel|teil|buch|cap[íi]tulo|parte|hoofdstuk|caput|liber|pars|luku|fine)\b",
                       re.I)
#: an argument is looked for in a section's first paragraphs only
ARG_PARAS = 2
#: a contents is a run of this many contents lines at least (one line alone is a heading's
#: echo, "FINE DEL TOMO V", or a verse's line number)
TOC_RUN = 3
#: a back-of-book index is this many index entries in a row at least
INDEX_RUN = 5
#: a byline or a signature is this short
NAME_CHARS = 80
#: a signature makes a collection only where every signed part is a work of this size at least
#: (a letter's or a document's signature in a monograph is no author of a part)
PART_CHARS = 3000


@dataclass(frozen=True)
class Roles:
    """`paragraphs[s][p]`: the role of section s's paragraph p (paragraphs
    as the chunker splits them: blank-line separated, empty ones skipped);
    `collection`: the book is a collection of writings by several hands
    (two or more distinct bylines or signatures, or a contents naming
    authors); `marked`: the kinds the book's own marks gave."""
    paragraphs: tuple[tuple[str, ...], ...]
    collection: bool
    authors: tuple[str, ...]
    marked: tuple[str, ...] = ()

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


def _sentence(p: str) -> bool:
    """Running words: a lowercase word after the first and a verb's room —
    more than eight words, most lowercase (a contents line is a title)."""
    words = re.findall(r"[^\W\d_]+", p)
    return len(words) > 12 and sum(1 for w in words if w[:1].islower()) / len(words) >= 0.7


def _page_end(line: str) -> bool:
    """The line ends in a page number: a year ("FIRENZE 1897") is none unless
    a page word says so."""
    m = _PAGE.search(line)
    return bool(m) and (bool(m.group("pag")) or not _YEAR.fullmatch(m.group("n")))


def _toc_line(line: str) -> bool:
    """One line of a contents: a title then its page number (or leaders, or
    a table's cells ending in one), and not a sentence."""
    if len(line) > 200 or _sentence(line.split("|")[0]) or _DIVISION.match(line) and not _page_end(line):
        return False
    if _LEADER.search(line) and re.search(r"\w", _LEADER.split(line)[-1]):     # a page or a name after them
        return True
    if _page_end(line):
        stripped = _PAGE.sub("", line).strip(" .…-–—|»")
        return bool(re.search(r"[^\W\d_]{2}", stripped))
    return False


def _toc_share(p: str) -> float:
    lines = _lines(p)
    # a contents paragraph that reflowed into one line: split it after its page numbers
    if len(lines) == 1 and len(p) > 160 and not _sentence(p):
        lines = [x for x in re.split(r"(?<=\d)\s+(?=[^\d\s])", p) if x.strip()]
    if not lines:
        return 0.0
    return sum(_toc_line(ln) for ln in lines) / len(lines)


def _toc_like(p: str) -> bool:
    return not is_prose(p) and _toc_share(p) >= 0.6


def _caps(w: str) -> bool:
    w = w.strip("_«»\"“”'’(")
    return bool(w) and w[:1].isupper()


def is_argument(p: str) -> bool:
    """A chapter's summary: named so ("Sommario: …"), or three or more short
    topics joined by dashes, most of them opening with a capital."""
    if _ARG_WORDS.match(p) and len(p) < 3000 and len(_ARG_WORDS.sub("", p).strip(" _.:")) > 3:
        return True
    parts = [x.strip(" _.") for x in _DASHES.split(p.strip("_ ")) if x and x.strip(" _.")]
    if len(parts) < 3 or len(p) >= 3000 or any(len(x) > 200 for x in parts):
        return False
    return sum(_caps(x) for x in parts) * 3 >= len(parts) * 2


def _italic_head(p: str) -> bool:
    """A section's head written wholly in italics, of a summary's length: the
    book's own subtitle-summary ("_Ricerche sulla Religione imposta…_")."""
    q = p.strip()
    return (q.startswith("_") and q.rstrip(".").endswith("_") and q.count("_") == 2 and 60 <= len(q) <= 1500
            and "\n" not in q)


def _name(rest: str, loose: bool = False) -> str | None:
    rest = rest.strip(" .,;:_")
    words = rest.split()
    if not 2 <= len(words) <= 6 or re.search(r"\d", rest):
        return None
    small = ("de", "di", "da", "del", "della", "van", "von", "la", "le", "d'", "y", "e")
    if not all(w[:1].isupper() or w.lower() in small for w in words):
        return None
    if not (words[0][:1].isupper() and words[-1][:1].isupper()):
        return None
    return rest if loose or _INITIAL.search(" " + rest + " ") else None


_ARTICLE = re.compile(r"^(il|lo|la|i|gli|le|l['’]|un|uno|una|the|a|an|der|die|das|ein|eine|el|los|las|les|"
                      r"un|une|de|del|della|di|da|dei|degli|delle|sul|sulla|nel|nella|lettera|letter|capitolo|"
                      r"appendice|nota|note|parte|libro|canto)\b", re.I)


_NOT_NAME = re.compile(r"\b(chap|cap|art|sect|sez|vol|tom|tomo|lib|fig|tav|pl|no|n)\.|\b[IVXLC]+\.?$|:", re.I)
_HONORIFIC = re.compile(r"\b(dott|dr|prof|avv|ing|mrs|mr|miss|rev|sig|sac|can|cav|comm|on|pres|jr|sr|mme|mlle|"
                        r"herr|frau|don|donna|padre)\b\.?", re.I)


def _person(cell: str) -> str | None:
    """A person's name in a contents' cell ("Mader Fritz", "E. Melchior de
    Vogüé"): two to four capitalised words, never a title's article."""
    cell = cell.strip(" .,;:_-")
    if _ARTICLE.match(cell) or len(cell.split()) > 5 or _DIVISION.match(cell) or _NOT_NAME.search(cell):
        return None
    if not (_INITIAL.search(" " + cell + " ") or _HONORIFIC.search(cell)):
        return None                     # a title's words are capitalised too: a name shows an initial or a title
    return _name(re.sub(r",?\s*(jr|sr)\.?$", "", cell, flags=re.I), loose=True)


def byline_name(p: str) -> str | None:
    """The author a byline names ("di E. Melchior de Vogüé" -> "E. Melchior de
    Vogüé"), or None: one short line, a "by" word or a name with an initial —
    never a title ("Il Talmud", "La Conversione.") nor an addressee ("A
    SALVATORE FARINA.")."""
    if "\n" in p.strip() or len(p) > NAME_CHARS or _IMPRINT.search(p) or _YEAR.search(p) or _DIVISION.match(p) \
            or re.fullmatch(r"[\sIVXLCDM.]+", p) or _DEDICA.match(p):
        return None
    m = _BY.match(p)
    if m:
        return _name(p[m.end() - 1:], loose=True)
    return _name(p)


def signed_name(p: str) -> str | None:
    """The author a closing signature names ("Dott. Piero Giacosa\\n(Sezione di
    Torino)." -> "Piero Giacosa"), or None."""
    lines = _lines(p)
    if not lines or len(lines) > 3 or len(p) > 2 * NAME_CHARS:
        return None
    first = re.sub(r"^(dott|dr|prof|avv|ing|sac|can|cav|comm|on|sen|conte|march)\.?\s+", "", lines[0].strip("_ "),
                   flags=re.I)
    first = re.sub(r"\s*\(.*$|\s+della\s+sezione.*$|,.*$", "", first)
    return _name(first, loose=True)


def _expand(runs, n: int) -> list[frozenset[str]] | None:
    """A section's marks per paragraph, from its runs `[[tokens, count], …]`;
    None where they do not count the section's paragraphs (marks from
    another reading of the book are never forced onto this one)."""
    out: list[frozenset[str]] = []
    for toks, k in runs or []:
        names = frozenset(re.split(r"[.:]", t, maxsplit=1)[-1].lower() for t in toks)
        out += [names] * int(k)
    return out if len(out) == n else None


def mark_role(names: frozenset[str]) -> str | None:
    """The role a paragraph's marks name (MARK_ROLES, MARK_ORDER), or None."""
    got = {MARK_ROLES[x] for x in names if x in MARK_ROLES}
    return next((r for r in MARK_ORDER if r in got), None)


def _spans(text: str) -> list[tuple[int, int]]:
    """Each paragraph's (start, end) in the section's text, as `paragraphs` cuts it."""
    out, pos = [], 0
    for raw in text.split("\n\n"):
        if raw.strip():
            lead = len(raw) - len(raw.lstrip())
            out.append((pos + lead, pos + lead + len(raw.strip())))
        pos += len(raw) + 2
    return out


def _notes(texts: list[str]) -> list[set[int]]:
    """Per section, the paragraphs that are a footnote a marker calls
    (app/plugins/gutenberg/notes.py: the same match the reader shows)."""
    from app.plugins.gutenberg import notes
    found = notes.find(texts)
    out: list[set[int]] = [set() for _ in texts]
    for i in found.taken:
        nt = found.notes[i]
        for j, (a, b) in enumerate(_spans(texts[nt.piece])):
            if a < nt.end and nt.start < b:
                out[nt.piece].add(j)
    return out


def roles(sections: Sequence[Sequence[str]], marks: Sequence | None = None) -> Roles:
    """Every paragraph's role (module docstring). `sections`: the record's
    `[heading, text]` pairs; `marks`: per section, the runs of the marks its
    paragraphs were written under (pg_epub.sections_marked), or None."""
    secs = [(str(h or ""), paragraphs(str(t or ""))) for h, t in sections]
    out: list[list[str]] = [["body"] * len(ps) for _, ps in secs]
    ms: list[list[frozenset[str]]] = []
    for s, (_, ps) in enumerate(secs):
        got = _expand(marks[s], len(ps)) if marks is not None and s < len(marks) else None
        ms.append(got or [frozenset()] * len(ps))
    verse = [[bool(m & VERSE_MARKS) for m in sec] for sec in ms]
    weak = [[False] * len(ps) for _, ps in secs]       # a mark the text rules may overrule
    # 0. the book's own marks
    marked: set[str] = set()
    for s, sec in enumerate(ms):
        for i, m in enumerate(sec):
            r = mark_role(m)
            h = secs[s][0].split("›")[-1].strip()
            if r == "index" and (_TOC_WORDS.match(h) or _LISTS.match(h)) and not _INDEX_WORDS.match(h):
                r = "toc"                       # a contents some books class "index"
            if r:
                out[s][i] = r
                marked.add(r)
                weak[s][i] = r in ("title_page", "imprint", "toc", "caption", "signed")
    off = marked & MARKED_OFF

    def free(s: int, i: int) -> bool:
        return out[s][i] == "body" and not verse[s][i]

    def last(h: str) -> str:
        return h.split("›")[-1].strip()
    # 1. Gutenberg's own lines, anywhere; a credit's continuation with it
    for s, (_, ps) in enumerate(secs):
        for i, p in enumerate(ps):
            if (out[s][i] == "body" or weak[s][i]) and _PG.search(p) and not is_prose(p):
                out[s][i] = "pg_header"
    # 2. footnotes: the paragraphs a marker calls
    for s, js in enumerate(_notes([str(t or "") for _, t in sections])):
        for i in js:
            if i < len(out[s]) and (out[s][i] == "body" or weak[s][i]):
                out[s][i] = "note"
    # 3. named back matter: a transcriber's note, errata, an index, a publisher's list
    for s, (h, ps) in enumerate(secs):
        named = [("transcriber_note", _TN_WORDS), ("errata", _ERRATA), ("index", _INDEX_WORDS),
                 ("catalogue", _CATALOGUE)]
        whole = next((k for k, rx in named if rx.match(last(h)) or rx.match(h)), None)
        if whole:
            for i, p in enumerate(ps):
                if free(s, i) and (whole == "transcriber_note" or not is_prose(p)):
                    out[s][i] = whole
            continue
        for i, p in enumerate(ps):
            k = next((k for k, rx in named if rx.match(p) and len(_lines(p)[0]) < 80), None)
            if not k or not free(s, i):
                continue
            out[s][i] = k
            if k in ("errata", "catalogue", "index"):           # the list after its head, to its end
                for j in range(i + 1, len(ps)):
                    if not free(s, j) or is_prose(ps[j]) or any(rx.match(ps[j]) for _, rx in named):
                        break                       # the next head starts its own list
                    out[s][j] = k
    if "index" not in off:                                  # an index's entries with no head of their own
        for s, (_, ps) in enumerate(secs):
            flags = [free(s, i) and "|" not in p and all(_INDEX_LINE.match(ln) for ln in _lines(p))
                     for i, p in enumerate(ps)]          # a table's row is no index entry
            for i, j in _runs(flags, INDEX_RUN):
                for k in range(i, j):
                    out[s][k] = "index"
    # 4. arguments and bylines at a section's head
    names: list[str] = []
    for s, (h, ps) in enumerate(secs):
        if _TOC_WORDS.match(last(h)):
            continue
        head = 0
        for i, p in enumerate(ps[:ARG_PARAS + 1]):
            if not (out[s][i] == "body" or weak[s][i]) or verse[s][i] or _toc_like(p):
                continue
            name = byline_name(p) if i == 0 and s > 0 else None
            if name:
                out[s][i] = "byline"
                names.append(name)
                continue
            italic = i == 0 and _italic_head(p) and not (len(ps) > 1 and ps[1].lstrip().startswith("_"))
            if head < ARG_PARAS and (is_argument(p) or italic):
                out[s][i] = "argument"
                if _ARG_WORDS.fullmatch(p.strip(" _.:")) and i + 1 < len(ps):
                    out[s][i + 1] = "argument"           # "SOMMARIO" alone, then the summary
            elif _ARG_WORDS.fullmatch(p.strip(" _.:")) and i + 1 < len(ps) and not is_prose(p):
                out[s][i] = out[s][i + 1] = "argument"
            head += 1
    for s, (h, ps) in enumerate(secs):
        for i, p in enumerate(ps[:-1]):
            if (out[s][i] == "body" or weak[s][i]) and _ARG_WORDS.fullmatch(p.strip(" _.:")) \
                    and (out[s][i + 1] == "body" or weak[s][i + 1]) and not _toc_like(ps[i + 1]) \
                    and not _TOC_WORDS.match(last(h)) and not (i + 2 < len(ps) and _toc_like(ps[i + 2])):
                out[s][i] = out[s][i + 1] = "argument"
    # 5. tables of contents: a section headed so, or a run of contents lines
    if "toc" not in off:
        for s, (h, ps) in enumerate(secs):
            headed = bool(_TOC_WORDS.match(last(h))) and not _INDEX_WORDS.match(last(h))
            flags = []
            for i, p in enumerate(ps):
                first = _lines(p)[0] if p else ""
                starts = bool(_TOC_WORDS.fullmatch(first.strip(" _.:"))) and not _INDEX_WORDS.match(first)
                flags.append(free(s, i) and ((headed and not is_prose(p)) or starts or _toc_like(p)))
                if free(s, i) and (starts or (headed and not is_prose(p))):
                    out[s][i] = "toc"
            for i, j in _runs(flags, TOC_RUN):
                if headed or _ascending(ps[i:j]):
                    for k in range(i, j):
                        out[s][k] = "toc"
            for i, p in enumerate(ps):                      # one paragraph holding a whole contents
                if free(s, i) and len(_lines(p)) >= TOC_RUN and _toc_like(p) and (headed or _ascending([p])):
                    out[s][i] = "toc"
    # 6. the front: title page, its imprint, a dedication — the book's first
    #    paragraphs, before its first prose
    k = 0
    stop = False
    for s, (h, ps) in enumerate(secs):
        if s and (_DIVISION.match(last(h)) or _OPENING.match(last(h)) or re.fullmatch(r"[IVXLC]+\.?", last(h).strip("_ "))):
            break
        for i, p in enumerate(ps):
            if is_prose(p) and not _RIGHTS.search(p) and out[s][i] not in ("title_page", "imprint"):
                stop = True
                break
            k += 1
            if not (out[s][i] in ("body", "title_page", "imprint")) or verse[s][i]:
                continue
            if _RIGHTS.search(p) and len(p) < 1200:
                out[s][i] = "imprint"
            elif k > FRONT_PARAS and out[s][i] == "body":
                continue
            elif out[s][i] == "body" and "dedication" not in off and _dedication(p):
                out[s][i] = "dedication"
                for j in range(i + 1, len(ps)):              # its lines that follow, in capitals
                    if out[s][j] == "body" and _upper(ps[j]) and len(ps[j]) < 200:
                        out[s][j] = "dedication"
                    else:
                        break
            elif out[s][i] == "body" and _title_page_line(p):
                out[s][i] = "title_page"
            elif out[s][i] == "imprint" and not _RIGHTS.search(p):
                out[s][i] = "title_page"                      # the verso's printer: the title page's imprint
        if stop:
            break
    # 7. closing signatures: a part's author at its end
    signs: list[tuple[str, int]] = []                   # (name, the body's characters it closes)
    since = 0
    for s, (_, ps) in enumerate(secs):
        since += sum(len(p) for i, p in enumerate(ps) if out[s][i] == "body")
        tail = [i for i, p in enumerate(ps) if re.search(r"\w", p)][-1:]
        for i in tail:
            if out[s][i] in ("body", "signed") and not verse[s][i]:
                n = signed_name(ps[i]) if (out[s][i] == "signed" or "(" in ps[i] or _TITLE.match(ps[i])) else None
                if n:
                    out[s][i] = "signed"
                    signs.append((n, since))
                    since = 0
    distinct = tuple(dict.fromkeys(names))
    signers = tuple(dict.fromkeys(n for n, _ in signs)) if all(c >= PART_CHARS for _, c in signs) else ()
    toc_names = _toc_authors(secs, out)
    authors = next((a for a in (distinct, signers, toc_names) if len(a) >= 2),
                   tuple(dict.fromkeys((*distinct, *signers, *toc_names))))
    return Roles(tuple(tuple(x) for x in out), collection=len(authors) >= 2, authors=authors,
                 marked=tuple(sorted(marked)))


#: a section that opens the book's own text: the front has ended
_OPENING = re.compile(r"^\s*_?(prefazione|introduzione|proemio|avvertenza|al(l['’]|\s+)lettore|ai\s+lettori|premessa|"
                      r"prologo|preface|introduction|foreword|avant-propos|avertissement|pr[ée]face|vorwort|"
                      r"einleitung|pr[óo]logo|introducci[óo]n)\b", re.I)
_TITLE = re.compile(r"^\s*_?(dott|dr|prof|avv|ing|sac|can|cav|comm|on|sen)\.\s", re.I)


def _runs(flags: list[bool], n: int) -> list[tuple[int, int]]:
    """[i, j) of every run of at least n true flags."""
    out, i = [], 0
    while i < len(flags):
        if flags[i]:
            j = i
            while j < len(flags) and flags[j]:
                j += 1
            if j - i >= n:
                out.append((i, j))
            i = j
        else:
            i += 1
    return out


def _ascending(paras: Sequence[str]) -> bool:
    """A contents' pages go forward: most steps between its arabic page
    numbers do not go back (a table of figures — "Life Annuities | 20,000,000",
    "Clarette | 6 | 0" — has no such order)."""
    pages = []
    for p in paras:
        for ln in _lines(p):
            m = _PAGE.search(ln)
            if m and m.group("n").isdigit():
                pages.append(int(m.group("n")))
    steps = list(zip(pages, pages[1:]))
    return len(pages) < 2 or sum(b >= a for a, b in steps) >= 0.8 * len(steps)


def _upper(p: str) -> bool:
    letters = [c for c in p if c.isalpha()]
    return len(letters) >= 3 and sum(c.isupper() for c in letters) / len(letters) >= 0.8


def _dedication(p: str) -> bool:
    """"ALLA MIA GINA", "A TE, MIA BUONA GISELDA, …": an addressee in capitals."""
    return bool(_DEDICA.match(p)) and _upper(p) and len(p) < 600 and not _IMPRINT.search(p)


def _title_page_line(p: str) -> bool:
    lines = _lines(p)
    return bool(lines) and all(len(ln) <= 120 for ln in lines) and not is_prose(p)


def _toc_authors(secs, out) -> tuple[str, ...]:
    """Names a contents gives beside its titles ("Il Regno d'Etruria …
    E. Melchior de Vogüé", "Mader Fritz | Escursioni … | 181"): the mark
    of a collection where the parts carry no byline of their own."""
    got: list[str] = []
    for s, (_, ps) in enumerate(secs):
        for i, p in enumerate(ps):
            if out[s][i] != "toc":
                continue
            for ln in _lines(p):
                cells = [c.strip(" .…»") for c in ln.split("|")]
                if len(cells) >= 3 and (n := _person(cells[0])):
                    got.append(n)
                    continue
                parts = _LEADER.split(ln)
                tail = parts[-1].strip(" .…") if len(parts) > 1 else ""
                tail = _PAGE.sub("", tail).strip(" .…") if tail else ""
                if tail and (n := _person(tail)):
                    got.append(n)
    return tuple(dict.fromkeys(got))


def marks_at_read(book_dir: Path, native_id: str | int, sections: Sequence[Sequence[str]]) -> list | None:
    """THE BOOK'S MARKS AT READ TIME (the operator, 2026-12-07: "then B + A"):
    the parser's own walk over the book's EPUB in the corpus
    (pg_epub.sections_marked), beside the record and never in it. Given only
    where the walk gives the record's own sections back byte for byte — a
    record made from another file or by another parser takes no marks, and
    its roles come from the rules alone. None for a book with no EPUB."""
    from app.plugins.gutenberg import pg_epub
    from app.plugins.gutenberg.source import pick_form
    form, path, _ = pick_form(Path(book_dir), int(native_id))
    if path is None or path.suffix.lower() != ".epub":
        return None
    try:
        secs, _, marks = pg_epub.sections_marked(path)
    except Exception:                   # a broken file: the rules alone, as for a book with no marks
        return None
    if marks is None or [tuple(map(str, x)) for x in secs] != [tuple(map(str, x)) for x in sections]:
        return None
    return marks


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
