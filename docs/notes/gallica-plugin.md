# Gallica — the TEI set (TGB), what it holds and what a plugin must decide

**Status: the parser built 2026-12-26 (§2.2); not registered, no collection.** Operator, 2026-12-26:
"start from the TEI set"; the scans: "go with text only, each page linked to
its scan" (§6, A). The licence (§4): the operator chose B, "You confirm this is
academic, non-profit research", so the work goes on under the free research
use. Open: the terms page as a file, for `TERMS.txt`.

## 1. The origin form

The TGB ("Très grande bibliothèque", BnF – OBVIL): Gallica's OCR of printed
monographs, converted from ALTO to TEI. BnF's page:
<https://api.bnf.fr/documents-de-gallica-produits-au-format-tei-par-obvil>;
the files: <https://transfert.bnf.fr/link/57372db1-8e1b-4761-bbbc-4f0e30c2e5eb>
(a GoAnywhere file browser: no plain URL per file; a fetch opens a session
and asks for the file by its row; one session per folder, since tabs that
share a session clash).

The same books are offered in three groupings:

| folder | files | size |
|---|---|---|
| `alphabet` (by author) | `a.tar` … `z.tar`, a `.json` beside each | ~40 GB |
| `dewey` (by class) | `0.tar` … `9.tar`, a `.json` beside each | ~24 GB |
| **`siecles`** (by century; the one to take) | `16`, `17`, `19`, `unknown` as `.tar`, `18` as three `.zip`, a `.json` beside each | **~16 GB** |

`TGB_metadata.csv` (dated 2018-04-23): 129,900 rows. 127,726 have a title and
an ark, 125,524 a date, 105,192 an author; 2,174 have neither title nor ark.
The archives are dated 2023-11/12.

Counted from the `.json` indexes against the CSV (the archives themselves not
opened; `dewey`'s indexes not fetched):

| | entries | distinct books | CSV rows missing |
|---|---|---|---|
| `alphabet` | 112,449 | 105,253 | 24,708, every one without an author |
| `siecles` | 126,270 | 126,270 | 3,699, every one without a date, 2,174 of them without an ark |

`siecles` holds each book once and nearly all of them: it is the one to take.
547 books are in `alphabet` only.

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

### 2.1 Drawn sample, 2026-12-26 — replaces the projections above

From `siecles`: 250 books of 9,012 of the 1700s; 300 of the 28,090 in
`18_3.zip`, whose decades match all 116,513 books of the 1800s within a point;
all of `16` and `19`; 100 of the 678 undated. Tokens counted with
Nemotron-3-Embed-1B-BF16's tokenizer over the whole body, before any cleaning.

| | books | tokens a book (± standard error) | total |
|---|---|---|---|
| 1600s | 22 | 56,631 (all counted) | 1 M |
| 1700s | 9,012 | 85,135 ± 13,272 | 0.77 G |
| 1800s | 116,513 | 80,819 ± 8,227 | 9.42 G |
| 1900s | 45 | 162,908 (all counted) | 7 M |
| undated | 678 | 50,645 ± 13,461 | 34 M |
| **all** | **126,270** | | **~10.2 G** |

- **Embedding: ~8 card-days** at gutenberg-nemo's measured 15,070 tokens/s
  (nemotron-embed.md), give or take ~20 %. Chunk overlap and headers not in it.
- **Not well-formed: 9 % (52 of 550), and nothing is lost**: lxml's
  `recover=True` keeps every word and every `pb` of all 717 books measured.
- About 5 % of books hold under 500 words. ~1.5 % have no `pb`, so no page link.
- **OCR is good in running text.** Words found in fewer than 3 of the sampled
  books (rough: rare names and foreign words count too): median 1.8 % in the
  1800s, 3.9 % in the 1700s; over 20 % in 4 books of 524. Seven random passages
  of the 1800s read: all legible, a few slips each. No error rate against a
  corrected text yet.
- BnF states an OCR rate per book in its IIIF manifest ("Taux OCR"); it is not
  in the TEI. Median 99.93 % over 29 books drawn, four under 95 %, lowest 61 %.

### 2.2 The parser — `app/plugins/gallica/tei.py`

Bytes in, one `Book` out: the header's facts, the sections, and each page's
scan number, printed number and place in the text, so a result can open the
scan of its own page. Checked on 467 books drawn from the 1600s, 1800s, 1900s
and undated, 41 of them not well-formed: every character of every body kept,
in order, and every page break kept. 3 MB of TEI a second on one core. Which
page's words an offset cuts is checked on the test's books
(tests/test_gallica_tei.py).

The header's elements were listed over 1,945 books. Kept: title, authors and
contributors with role and BnF authority number, publisher, the year and the
date as catalogued, the series with its volume, the ark, the catalogue id, the
page numbers. Dropped: markup, and the set's own publisher line ("TGB"). A
header element not on the list is said as an issue. The Dewey class is not in
the TEI: it is in `TGB_metadata.csv` and is to be read from there.

Left for the source: the record's keys, the native id (the file's number,
an integer; the ark is not), acquisition from the GoAnywhere share, the terms.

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

Read 2026-12-26 from the operator's copy of BnF's "Conditions d'utilisation"
(pasted text, not the page's bytes: `TERMS.txt` still needs the saved page).

- Non-commercial reuse: free, the source named ("Source gallica.bnf.fr / BnF").
  Commercial reuse: a paid licence.
- Metadata: the Etalab open licence.
- **AI: using Gallica's documents and data, "OCR notamment", in a project
  whose object is processing by AI ("notamment la fouille de données") or
  generative AI is free only "à des fins de recherche scientifique académique,
  à but non lucratif". It is "payante pour les autres utilisations", under an
  authorisation and a licence.** Contact: prestations.numeriques@bnf.fr.
- BnF's IIIF manifests state `NoC-NC/1.0` (rightsstatements.org: no copyright,
  non-commercial use only) for every book asked, about 30.
- Partner libraries' and third parties' documents have terms of their own.

Louise embeds the text and gives it to a language model, so the clause reads on
it, private use included. **Decided by the operator, 2026-12-26: B, the use is
academic, non-profit research.** The collection stays within that: attribution
on every result, and a peer that takes it is held to the same condition. Whether it binds for public-domain works, or yields
to the text-and-data-mining exceptions of EU and French law, is a lawyer's
question and is not decided here. A third party's copy of the same OCR (Hugging
Face, `PleIAs/French-PD-Books`) does not settle it.

## 5. Before a plugin is written

1. The terms page's own bytes (§4): twice sent as a shortcut that holds only
   the address.
2. `siecles` checked against its own indexes once fetched whole.
3. What is done with the ~5 % of near-empty books: held, embedded or not.

## 6. The scans — DECIDED: A (operator, 2026-12-26)

| choice | pros | cons |
|---|---|---|
| **A. Text, each page linked to its scan** (chosen) | starts from one ~16 GB download; the reader reaches the original page | no picture searchable; the scan needs BnF online |
| B. A, and the scans of a chosen subset held | figures searchable and offline for that subset | a selection rule to write; a new figure path; days to weeks of fetching |
| C. Every scan held | the whole original | ~210 days and ~3.3 TB at half size |
