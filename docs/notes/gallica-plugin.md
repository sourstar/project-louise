# Gallica — the TEI set (TGB), what it holds and what a plugin must decide

**Status: RESEARCHED 2026-12-26, nothing built.** Operator, 2026-12-26:
"start from the TEI set". §6 holds the open question (the scans).

## 1. The origin form

The TGB ("Très grande bibliothèque", BnF – OBVIL): Gallica's OCR of printed
monographs, converted from ALTO to TEI. BnF's page:
<https://api.bnf.fr/documents-de-gallica-produits-au-format-tei-par-obvil>;
the files: <https://transfert.bnf.fr/link/57372db1-8e1b-4761-bbbc-4f0e30c2e5eb>
(a GoAnywhere file browser: no plain URL per file; a fetch opens a session
and asks for the file by its row; one session per folder, since tabs that
share a session clash).

The same books are offered in several groupings. Two were listed:

| folder | files | size |
|---|---|---|
| `alphabet` (by author) | `a.tar` … `z.tar`, a `.json` beside each | ~40 GB |
| `dewey` (by class) | `0.tar` … `9.tar`, a `.json` beside each | ~24 GB |
| `siecles` (by century) | not listed: the server failed | ? |

`TGB_metadata.csv` (dated 2018-04-23): 129,900 rows. 127,726 have a title and
an ark, 125,524 a date, 105,192 an author; 2,174 have neither title nor ark.
The archives are dated 2023-11/12. Whether a grouping is complete (the 24,708
books with no author in `alphabet`, the size gap to `dewey`) is NOT checked: it
is counted against the CSV before one is chosen.

Bigger, not taken: BnF Datalab's ~290,000 French monographs as plain OCR text,
on request (datalab@bnf.fr), <https://api.bnf.fr/fr/node/222>.

## 2. What a file holds — counted on `u.tar` and `x.tar`, 166 books

Two small letters, not a drawn sample: every projection here is rough.

- 38,756 pages (233 a book), 10.6 M words (64,000 a book). Over 129,900 books:
  ~30 M pages, ~8 billion words.
- **29 of 166 files are not well-formed XML** (17 %, mismatched tags in the
  ones looked at). A strict parser would lose them: the parser must recover,
  and count what it recovered.
- Header: title, authors with role, dates and BnF authority key, translators,
  series and volume, publisher, date, ark, catalogue id. All of it is entity
  information and is kept (invariant 11).
- Body: `div`/`head`, `p`, `hi`, and one `pb` per page with the address of
  that page's scan (`…/ark:/12148/<ark>/f<N>.image`). 7 of 166 have no `pb`.
- `xml:lang` is `fr` on all 166. BnF says "mostly French", so whether that
  attribute can be trusted is not established.
- OCR is uncorrected. Title pages are often garbage; running prose looked
  good in the books read. Headings are inferred and unreliable (a title page
  becomes several `div`s). Not measured: the error rate.

## 3. The scans

**Not in the set: text only, no image and no figure element.** Each page is
linked to its scan, and BnF serves scans one page at a time (IIIF v3,
`openapi.bnf.fr/iiif/image/v3/ark:/12148/<ark>/f<N>/full/max/0/default.jpg`).
It answered this session with no key. Four pages at `max` (which BnF caps at
half size): 11–241 KB, 110 KB on average.

BnF's limits per address: 100 images and 15 MB a minute, 1,500 px a side.
All ~30 M pages: **~210 days without a pause, ~3.3 TB, at half size**. No bulk
of scans was found.

## 4. Licence

BnF's files are under the "Conditions d'utilisation des contenus de Gallica":
as search results report them, non-commercial reuse free with the source named,
commercial reuse under a paid licence. gallica.bnf.fr answers 403 to this
session, so the text has NOT been read. The plugin needs it byte-exact
(`TERMS.txt`) and an acknowledgement before the first byte (invariant 9).

## 5. Before a plugin is written

1. The terms, saved from a browser by the operator.
2. A grouping chosen by counting it against the CSV; duplicates and the 2,174
   rows with no ark explained.
3. A drawn sample across centuries: OCR quality, share of books not worth
   embedding, tokens, and from them the embedding time.
4. §6 decided: a record's fields are fixed for the collection's life.

## 6. The question: the scans

| choice | pros | cons |
|---|---|---|
| **A. Text, each page linked to its scan** (recommended) | starts from one ~40 GB download; the reader reaches the original page | no picture searchable; the scan needs BnF online |
| B. A, and the scans of a chosen subset held | figures searchable and offline for that subset | a selection rule to write; a new figure path; days to weeks of fetching |
| C. Every scan held | the whole original | ~210 days and ~3.3 TB at half size |
