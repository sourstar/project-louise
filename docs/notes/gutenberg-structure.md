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

## Open

| question | options | pros | cons |
|---|---|---|---|
| where the roles live | (a) computed when read, as now | no records rebuild, no re-embedding; changes with the rules' version | every stage that wants them calls the detector |
| | (b) stored in the record (parser 13, 09 §9.5 `sections` amended) | one answer for search, summaries and display; a verifier reproduces them from the origin | a format change; gutenberg's records rebuilt |
| what the title page gives | facts of the BOOK record (title, author, edition, place, publisher, date: Wikidata P1476, P50, P393, P291, P123, P577) read by their own prompt, as an annotation | the edition's details, which the catalogue often lacks (invariant 11: entity information) | a new step, measured on the census first |
| what a collection gives | each part an item, `P527 has part`, with its own `P50 author` from its byline or the contents | the lectures become separate works, each with its author | the same |

Recommendation: (a) until the census shows the rules hold. Then (b), with the title page and collection steps.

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
