# Gutenberg: a book's parts by role (2026-12-07)

*The operator: "before even judging the model there is an intrinsic flaw in the books' pre-parsing: 1. summaries
are not detected and the summary entries are parsed as regular periods. 2. The first page of a book is wrongly
parsed mostly missing title, author, printing company and edition date. 3. A summary of a conference or a
collection of different writings is not detected."*

## What München found (the blind sheet, cf5d0c45)

- The pilot read each book's first two chunks (`--max-chunks 2 --runs-of 2` starts at chunk 0), which were title
  pages, colophons and contents. That choice of chunks was the blind test's defect; the precisions measured
  (49 % and 62 %) are of front matter.
- Contents were read as prose, e.g. "Tangeri | Pag. 1" gave `<place> P304 page(s) 1`.
- A title page was split into facts, e.g. "Edmondo De Amicis author of Quarta Edizione".
- A collection of lectures by several authors was read as one author's book.

## Built (parser untouched, no format change)

`app/plugins/gutenberg/structure.py` (version 1) gives every paragraph of a record's sections one role, by
deterministic rules over the text alone:

| role | what it is |
|---|---|
| `pg_header` | Gutenberg's own header and licence lines |
| `title_page` | the book's title page and imprint |
| `toc` | a table of contents |
| `argument` | a chapter's summary at its head |
| `byline` | a part's own author; two or more distinct ones make the book a **collection**, with its authors |
| `body` | everything else |

- **The vocabulary is TEI P5's** (`titlePage`, `docImprint`, `divGen type="toc"`, `argument`, `byline`, `group`)
  and EPUB 3 Structural Semantics'. Gutenberg's EPUBs seldom mark these, so they are detected.
- **No model:** the same text gives the same roles.
- **Nothing is dropped:** a role labels text that stays in the record.
- **The pilot reads body chunks only.** `--all-roles` restores the old reading. A book's JSON states its
  `structure` (roles counted, collection, authors), and each chunk its `role`.
- **`--max-chunks` draws its runs by seed anywhere in the body**, never from the book's start.
- **The census** (`tools/measure/gutenberg_structure_census.py`) shows, per book, every paragraph not called body
  and where the body starts, for a hand check before the test is rerun.

## Version 2: the book's own marks, then the rules (2026-12-07)

*München's hand census found version 1 right on 0 of 30 books. The operator: "2nd option" (store each paragraph's
mark in the record), then, relayed by München: "Count marks first, then B + A" — the EPUB's marks read at read
time (B2), A's rules for books with none; B1 (the record, parser 13) to Architecture with B2's numbers.*

**The marks.** ebookmaker's EPUBs say what a paragraph is in its classes: `div.footnote`, `div.verso`,
`table.indice`, `div.dedica`, `table.errata`, `div.index`, `div.tnote`, `div.opere`, `p.caption`, `p.sig`.
Counted on 159 Italian books (the 30 census books and 129 random ones): 154 carry classes; 5 have no heading
markup, so parser 12 reads them by its regex path and they get no marks.

**Built** (`app/plugins/gutenberg/structure.py`, version 2):
- **New roles** (TEI P5 and EPUB 3 names): `imprint` (the rights notice), `dedication`, `signed` (a part's
  author at its end), `note`, `transcriber_note`, `errata`, `index`, `caption`, `catalogue` (the publisher's
  list).
- **Marks first** (`MARK_ROLES`). Where the book marks a kind (contents, index, errata, transcriber's note,
  dedication, publisher's list), no rule guesses that kind anywhere else in it.
  - Weak marks (title page, verso, figure, signature) yield to a text rule. A verso's rights notice is
    `imprint` and its printer is `title_page`.
  - A contents that a book classes `index` is `toc`.
  - Verse marks keep a poem's lines out of every rule. A poem's line number is no page.
- **Notes** are the paragraphs `notes.find` puts at a marker: the same match the reader shows.
- **Rules fixed** (v1's over-calls):
  - Contents: a page number in roman numerals counts in capitals only ("di", "mi" are no pages); a contents
    line is a title, never a sentence; a contents needs a run of 3 lines ("FINE DEL TOMO V" alone is none).
  - Arguments: two thirds of the dash-joined parts must open with a capital (Garibaldi writes in dashes).
    "SOMMARIO" alone, then its summary, is an argument. An italic head is one unless the section goes on in
    italics (an italic preface).
  - Bylines need a "di/by" word or an initial: a title ("La Conversione.") or an addressee ("A SALVATORE
    FARINA.") is none.
  - The front:
    - it ends at a section named as a division or an opening ("PARTE PRIMA", "PREFAZIONE"), so a play's
      verse is not a title page;
    - a rights notice is `imprint` anywhere before the first prose;
    - a dedication is an addressee in capitals.
  - Named heads (errata, transcriber's note, index, "DELLO STESSO AUTORE") take their list up to the next
    head. An index's entries are 5 "Name, 84." lines in a row, a year being no page.
  - A collection: two or more distinct bylines, or signatures each closing a part of 3,000 characters (a
    letter quoted in a monograph is no part), or a contents naming people (an initial or a title).
- **B2, the marks at read time** (`structure.marks_at_read`). The parser's own walk is run over the book's EPUB
  in the corpus, beside the record. Its marks are used only where it gives the record's sections back byte for
  byte; otherwise the rules alone apply. The pilot (`chunk_roles`) and the census take the record's
  `extra.marks` where parser 13 wrote them, else these. The cost is one EPUB parse per book read (about 0.13 s).
- **B1, parser 13** (`pg_epub.sections_marked`, `extra.marks`, `GutenbergSourceV12`): **decided by the
  operator, 2026-12-07: "B1"**. Architecture's review was asked but could not be delivered (that session
  needs a trusted device). Its text is parser 12's byte for byte
  on 159 books, so every chunk and vector carries. `extra.marks` is 1.1 % of the text raw, 0.3 % compressed.

**Measured against München's hand check** (`tools/measure/gutenberg_structure_expected.json`: 115 findings on
roles, 4 on collections, 30 books; `gutenberg_structure_census --epubs … --expect`):

| | findings that hold | collections right |
|---|---|---|
| version 1 | 3 of 115 (4 quotes not found) | 1 of 4 |
| version 2 | 119 of 119 | 4 of 4 |

- 4 findings were unmatched only because the check compared punctuation (’ against ', a note marker). It now
  compares words, which brings the total to 119.
- München, the same day, settled two:
  - 48332's «Giungi roba al pignato Satanasso» is a sonnet the book quotes inside note 269 (`div.footnote`):
    `note`. The hand check had faulted only its call as `toc`.
  - 71151 is no collection.
- The rules were tuned on these 30 books, so they were checked on 129 random Italian books they had not seen,
  by eye:
  - Three rounds of 50–70 drawn non-body paragraphs found four faults, each fixed: a contents a book classes
    `index`, table cells taken for authors, tables of figures read as contents (a contents' pages go
    forward), and a "Table alphabétique" read as contents.
  - In the last draw of 50: 46 right, 2 wrong (a song book's table read as index; a "Table alphabétique"
    as contents, since fixed), and 2 "* * * * *" in the front called title page.
  - 2 collections are found there, both real ("By JOHN BUNYAN", "BY REV. C. H. POPE").
- Speed: the census of 129 books, each parsed and given its roles, takes 16 s.

## Open

| question | options | pros | cons |
|---|---|---|---|
| where the marks live (**decided: B1**, the operator, 2026-12-07) | B2, read time (built; the fallback for a parser 12 record) | no format change, no records rebuild | one EPUB parse per book read; only where the record's text is the walk's; search and display do not see the roles |
| | B1, the record (parser 13, built, not deployed) | one answer for search, display and extraction; a verifier reproduces it from the origin | a 09 §9.5 change (`extra.marks`); gutenberg re-created on parser 13 (`louise dev carry --rebuilt`: text identical, vectors carry) |
| what the title page gives | facts of the BOOK record (title, author, edition, place, publisher, date) read by their own prompt, as an annotation | the edition's details (invariant 11: entity information) | a new step |
| what a collection gives | each part an item, `P527 has part`, with its own author | the parts become separate works | the same |

## Footnotes (proposal, 2026-12-07)

*The operator, relayed by München: "use the footnotes to add information to the text (inline insert maybe?)".*

**What they are today.** The parser has no footnote handling (pg_epub.py, pg_text.py; parser 12):
- **EPUB:** the marker is an anchor, `<a class="fnanchor" href="#Footnote_1_1">[1]</a>`, which stays in the text as
  `[1]` (or `^{1}` when inside `<sup>`). The note is a `<div class="footnote">` opening with its own label `[1]`,
  kept as a paragraph where the book put it: after the paragraph, at the chapter's end, or in a `FOOTNOTES`
  section of its own.
- **Plain text:** `[1]` in the line, the note as `[Footnote 1: …]` or `[1] …` after the paragraph or at the
  chapter's end.
- So nothing is lost (invariant 11), but the note is detached from its marker. A chunk may hold markers whose
  notes are in another chunk, and a chunk of notes reads as prose with no context.

**Where a note goes.** After the SENTENCE holding its marker, as `[note 1: …]`, never inside the sentence (it
would split it for the model and the chunker). A note called twice is inserted at its first call. A marker with
no note, or a note with no marker, is left where it is.

**The precedent goes the other way.** EUR-Lex and Normattiva take footnotes OUT of the embedded text into
`extra.notes` (app/plugins/eurlex/formex.py): a legal note is apparatus (an OJ citation). A book's note is often
content: a date, who a name is, a translation. Many are the editor's, not the author's.

| option | what | pros | cons |
|---|---|---|---|
| status quo | markers and notes stay where they are | nothing to build | the note's facts are read without what they are about, or missed; a notes chunk is read as prose |
| **(a) read time** | `structure.py` v2: role `note` (TEI `<note place="foot">`), a marker → note map. The pilot gives each passage its notes inlined after their sentence, and does not read a notes paragraph on its own. A fact whose evidence is a note says so (`from: note`) | no parser change, no records rebuild, no re-embed; in the pilot today; the extractor can tell the author's words from the editor's | search and display do not see the notes in place; every stage that wants them calls the detector |
| (b) parser 13, inline in the record | the note moved after its sentence in `sections` | one text for search, chunks and display; embeddings carry the note's context | records rebuilt; every book with notes re-chunked and re-embedded (unchanged chunks carried, RULE 1); the record no longer follows the origin's order (reproducible by parser 13, so invariant 11 holds); a long scholarly apparatus can swamp the chunk; the opposite of EUR-Lex's rule |
| (c) parser 13, `extra.notes` | notes out of the text, keyed by marker, as EUR-Lex | one rule across collections; the body chunk is the author's words only | a records rebuild and re-embed as (b); the notes are not embedded at all unless a layer is added; `extra`'s keys are fixed for a collection's life, so it must be decided once |

**Invariant 3.** (a) changes no chunking or cleaning: no version bump, the space unchanged. (b) and (c) change the
record's text: PARSER_VERSION 13, the records rebuilt, the chunks of books with notes changed and re-embedded.

**Decided (the operator, 2026-12-07, relayed by München): "A. but insert the note were the link is and not at
the end of the sentence. Edit the reader's page to do the same at read time."** Built:
`app/plugins/gutenberg/notes.py` (version 1). Each marker, in document order, takes the first untaken note with
its label after it (numbering restarts per chapter), and the note is put AT THE MARKER in Gutenberg's own
plain-text form, `[Footnote 1: …]`. The notes a marker took leave their place. The pilot reads chunks so: a
chunk's `text_hash` stays the chunk's, and `read_hash` names the passage read, which the items' spans are in. A
chunk left empty is role `note` and is not read. The reader's page (`reader.footnotes`, `/read` and its
`/screen`) shows the same, with the note styled, and translates exactly what it shows. The census counts notes
per book: notes inlined, notes left, markers left. Weak: a bracketed number in prose takes the next note with
its label; a note of several paragraphs moves its first one only; anchors' `href` would match exactly, but
parser 12 drops it (parser 13 if the census shows the label match fails often).

**Measured against the books' own links (2026-12-07, version 2).** The 30 census books' EPUBs, fetched
from gutenberg.org, link every marker to its note (`href`): that is the truth, by the book itself
(`tools/measure/gutenberg_notes_truth.py`, through parser 12's own text). Version 1 (1001e9a1, not deployed)
knew only `[1] …` notes and put 576 of 4,755 linked notes, 455 of them at the wrong marker. Version 2 adds the
forms these books use (`1. …` and `(1) …` notes, a table's label in a cell of its own, `(1)` markers) and
headings as pieces (a title calls a note: "GOETHE E DIDEROT[15]"):

| | links | right | wrong | missed |
|---|---|---|---|---|
| version 1 | 4,755 | 576 | 455 | 3,724 |
| version 2 | 4,755 | 4,617 (97.1 %) | 27 (0.6 %) | 111 |

Of the 27 "wrong", the 10 in 48332 are the same note with "1º" written two ways. 44 of the 111 missed are
56943's back-of-book index, whose links the truth reads as notes. Three books carry no links (6887, 7817,
46736), so 203 notes put there cannot be checked; read by eye, they are right. The extraction reads no
heading, so a note a heading calls stays where the book put it; the reader shows it in the heading.

*The proposal as it was:* **Recommendation: (a) now**, with the census counting the notes (books with notes, markers resolved, notes per
book). Then (b) or (c) for Architecture with those numbers: (b) if most notes are content, (c) if most are
apparatus. Said nothing: (a) is built and measured, nothing else moves.

Rules known to be weak, to be watched in the census:
- a play's scenes opening on two speaker names could read as bylines;
- a contents with no page numbers, leaders or matching headings is not seen;
- verse in the book's first 15 paragraphs reads as title page.

## A chapter's period (the operator, 2026-12-07, "A")

The years a chapter's heading and its summary (role `argument`) state are its period, one span. It sets the
pilot's narrative clock at the chapter's first chunk (tools/measure/pilot_clock.py `chapter_period`, `Clock`).
The dates its passages state move the clock on from there, as before. It orders candidates and removes none,
and is never a fact's own date. Each item shows it as its period's source ("the chapter's heading «…», from
chunk n"). Only a section holding body is a chapter.

Changed with it: only body chunks move the clock (`CLOCK_ROLES`). Before, a title page's printing year
("MILANO 1884") or a contents line's dates set the clock for the body that followed. Tests:
tests/test_pilot_chapter_period.py.
