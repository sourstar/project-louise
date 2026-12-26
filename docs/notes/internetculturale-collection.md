# The `internetculturale` collection — the design (2026-12-26)

**DESIGN ONLY** (operator, 2026-12-26: "Harvest both formats, licensing CC
BY-NC-SA 3.0 IT for non commercial purposes and ai training forbidden", then
"Just design it for now"; the same day: "Drop the ai training . Decision 2 A").
Nothing is built and nothing is harvested.

*Measured* below means counted that day, from a cloud container and not from
the node, over 1,200 records: 100 at each of 12 offsets, in both formats. The
sample is clustered by library, so its shares are not the catalogue's.

## 1. What it is

The catalogue of Internet Culturale (ICCU, Italian Ministry of Culture): one
record per digitised object of the Italian libraries — manuscripts, books,
newspaper issues, scores, maps, photographs, sound. It is searched on its
description, and a hit opens the object at the source. Scans, audio and OCR are
not in this design (§8).

## 2. The origin, and why this form (invariant 11)

`https://www.internetculturale.it/metaoaicat/OAIHandler`: OAI-PMH 2.0, public.
No page read on the portal mentions it; the record ids on CulturaItalia name it.

| fact | value | basis |
|---|---|---|
| records | 1,278,645 in each format | `completeListSize` |
| sets | 144 | `ListSets` |
| page | 100 records | measured |
| formats | `mag`, `pico` | `ListMetadataFormats` |
| resumption token | `from!until!set!offset!prefix`: an OFFSET into a list | read; offsets to 1,200,000 answered |
| `from=` | works: 62,356 records since 2026-01-01, 884,901 since 2025-01-01 | measured |
| `GetRecord` | works in both formats, about 1 s | one record |
| deletions | `deletedRecord=no`: never announced | `Identify` |
| faults | connection resets now and then; a retry answered each time it was tried | measured |

**The form: `mag` AND `pico`, both whole.** Neither contains the other:

| only in `mag` | only in `pico` |
|---|---|
| every image: name, order, file, md5, size, dimensions | the IIIF manifest (614 of 1,200) |
| OCR file links (182 of 1,200) | PICO thesaurus subjects, DCMI type |
| structure (`stru`), scanning details | the viewer and preview links |
| a periodical's year and issue as fields; the record's own dates | the ISO 639-2 language code |

Titles, creators, subjects, descriptions, publishers and dates are the same
values in both; `pico` appends a periodical's year and issue to the title.

**Rejected:** CulturaItalia's OAI endpoint. It is an aggregator's copy, its
`mag` answered 500, and its ICCU set's newest datestamp on the page read is
2020-12-17.

**Bulk first** (06 §6.2): no dump was found. `ListRecords` is the origin's bulk
form, so `GetRecord` serves only freshness and checks. ICCU's own open-data page
did not answer (connection reset): read it from the node before building.

## 3. The licence

**What the origin says** (its "Termini d'uso", `/it/15/termini-d-uso`):

- metadata: **CC0 1.0** — all this collection would hold;
- digital objects, web resolution: Creative Commons attribution,
  non-commercial, share-alike (the page links BY-NC-SA 3.0 IT); commercial use
  by agreement with the owner.

**What the operator decided:** CC BY-NC-SA 3.0 IT, non-commercial. (A ban on AI
training was asked for and dropped the same day; the origin states none.)

| where | what |
|---|---|
| `license.class` | **yellow**: stricter than CC0 needs, which 06 §6.1 allows; one acknowledgement before any use |
| `LICENSE-TERMS` | the origin's terms, taken from the page as the Louvre's are (`app/plugins/louvre/terms.py`), and the text of BY-NC-SA 3.0 IT. No word of ours in it (invariant 9) |
| `credits`, the corpus entry's `license` (09 §9.3) | CC BY-NC-SA 3.0 IT, the field that already exists: no format change |
| `corpus_attribution` | Internet Culturale and the holding library, as the terms ask; each record names its library |

This is stricter than the origin for the metadata: the terms carried beside it
still say CC0, and anyone may harvest the same records from ICCU under that. It
is the origin's own licence for the scans and OCR (§8), so adding them later
changes nothing here.

## 4. Acquisition: the OAI-PMH harvest (built 2026-12-26)

`app/acquire/oai_pmh.py`, its ledger `app/acquire/oai_ledger.py`, the spec in
`app/acquire/specs.py`, tests in `tests/acquire/test_oai_pmh.py`. OAI-PMH is the
standard; nothing is invented.

**Not a transport of its own.** The first design had `Transport.OAI_PMH`. The
Codex's `transport` is a closed list (09 §9.17), so that would have changed the
wire format. It is an `Inventory` and a `UnitFetcher` over HTTPS, as NeuRIS, the
Met and the Louvre are, and no format changes. arXiv can use the same class once
its token is known to state an offset; following tokens one at a time is not built.

- **The unit is a page** (invariant 2), the origin's bytes, zstd-compressed, by
  temporary file and rename: `oai/<run>/<prefix>/<offset>.xml.zst`. What is on
  disk is the resume state. zstd level 9, by pyarrow.
- **A page is landed only if** it is whole and well-formed, carries no `<error>`,
  starts at the offset asked, goes on with the token expected, and has 100 records
  or is the last. A drop, a 5xx or an answer cut short is retried by `backoff.py`,
  then deferred with no error written; a 403 or 429 cools the origin down.
- **Three pages at once**, by offset: this server's token states it (`token_form`).
- **A run is complete only when the records held are as many as the origin lists
  now, in each format** (`oai/<run>/complete.json`, written last). The list is
  ordered by datestamp, so a record ICCU edits meanwhile moves to its end and
  another falls between two pages. Before the count, what changed since the run
  began is asked for. If the counts still differ, the whole identifier list is
  walked and each missing record is asked for by `GetRecord`. If they differ even
  then, the run stays open and says so.
- **Updates**: weekly, `from=` a day before the last pass, both formats. Nothing had
  changed between 1 and 26 December 2026.
- **Deletions** are not announced (`deletedRecord=no`). An update that ends with more
  held than listed is complete; a walk looks for them every 30 days, and a record is
  marked gone only when `GetRecord` says `idDoesNotExist`. Its file stays.
- **Budget, identity, licence**: every byte through `acquire_bytes`; the User-Agent
  from the one client; nothing asked before the acknowledgement.

**Before the collection exists** (its Codex fixes the fields for its life, §5, so
they are decided on the whole harvest):

    python3 -m tools.harvest_origin internetculturale DIR            # prints the terms to acknowledge
    python3 -m tools.harvest_origin internetculturale DIR --ack SHA  # harvests; run again to go on

`DIR/corpus` is then the collection's corpus: its first pass adopts the pages.

**Cost, estimated:** 25,574 page requests; ~26 GB of XML, ~1.3 GB on disk with
~0.4 GB of ledger (from 12 pages of each format).

**Measured 2026-12-26** from a cloud container, 3 connections: 60 pages drawn over
the whole archive in 31 s, 0.52 s a page, which would be ~4 h for all of them (the
24 pages of the first probe: 1.75 s a page, ~12 h). The first 1,000 records, the
oldest, are slower: 19 of their 20 pages took ~100 s. That pass was stopped and the
next one resumed it. The node's own speed is still to be measured.

**The pace** (the first full harvest, the same day and container): asked as fast as
three connections go, the origin answered 75 to 120 pages and then reset new
connections for one to three minutes, three times over. The spec now asks one
request every 1.5 s; that landed ~32 pages a minute, still with a reset about once
a minute, so ~13 h for the whole archive.

## 5. The record

| field | from |
|---|---|
| `native_id` | the OAI identifier after `oai:www.internetculturale.it/metaoaicat:` |
| `origin` | the OAI identifier; `GetRecord` in both formats re-fetches it |
| `origin_hash` | over the two `<metadata>` elements' bytes, `mag` then `pico`. The headers stay out: one record of 1,200 had different datestamps in the two formats |
| title, authors, date, language, subjects | `mag`; the language code from `pico` |
| `extra` | everything else in either format, nothing dropped (invariant 11): library, shelfmark, inventory number, year and issue, image list, structure, OCR links, thesaurus, IIIF, sets, access |

- A record with one format so far is **deferred**, never an error.
- 100 of the 1,200 are `access_rights 0` ("accesso privato"), all from one
  sound-archive repository. Their metadata is public and is kept; the hit says
  the object is not openly accessible.
- That repository's ids contain a private address (`192.168.10.31`). It is the
  origin's identifier and is kept as it is.
- `origin_versions = "replaces"`, `mutability = mutable`, `erasure =
  retractable`, `native_id_order = "bytes"`.
- Slices by holding library (the OAI set), so a node may hold some of them.

## 6. What is embedded

One short text per record: title, authors, subjects, description, publisher,
date, library. Image lists and scan data are held, never embedded.

**Newspaper issues repeat**: 395 of the 1,200 are single issues, whose text
differs only by date. **Every issue is held; one text per title is embedded**
(operator, 2026-12-26: "Decision 2 A").

- The title is the issue's catalogue identifier (`dc:identifier` in `mag`):
  the sample's 395 issues are 16 titles, each with one identifier shared by its
  issues. Re-counted on the harvest; an issue without one stands alone.
- The hit is the title, with its issues listed by date; an issue is reached by
  title and date, through its fields, not by its own vector.
- Keyword search follows the same rule, so one title does not fill a page.
- Cons accepted: a mechanism to build ("one vector for many records"), and an
  issue whose own description differs is found by its title's text alone.
  How many differ is counted too.

The encoder is the default, Nemotron (invariant 7). Token counts are measured on the harvest, not guessed here.

## 7. Decisions

| | decided (operator, 2026-12-26) |
|---|---|
| formats | `mag` and `pico`, both |
| licence | CC BY-NC-SA 3.0 IT, non-commercial; no AI-training condition |
| newspaper issues | every issue held, one text embedded per title: the catalogue description only |
| newspaper contents | a second stage: OCR, as a step-sister (§8) |
| scanned text pages | never embedded as images (§8) |

None is open.

## 8. The second stage: the scans' text, as a step-sister

Not built here. Decided by the operator, 2026-12-26, choosing the catalogue
first and OCR second: "A. Scanned texts are not embedded as images, tell
architecture to write a rule. A future OCR processing is a step sister; it will
separate text and images."

- **A scanned page of text is never embedded as an image.** This collection
  therefore embeds no page scan; it holds only the links to them.
- **The OCR is a step-sister** (02 §2.7): a collection of its own, made from
  these objects' pages, naming its method. This collection never receives its
  text.
- **It separates each page's text from its pictures**: the text is embedded as
  text, and the illustrations cut from the page are pictures in their own right.
- **Each newspaper issue is embedded on its own there**, from its own text. The
  one-text-per-title rule of §6 is for catalogue descriptions, which cannot tell
  one issue from the next; the articles can.

What was measured: `mag`'s relative links open under
`https://tdi.iccu.sbn.it/TecaDigitaleSystem/`. 4 images of 4 matched their md5;
of 3 OCR files (one-page PDFs) 2 matched and one, Braidense's, did not. 182 of
the 1,200 records link the library's own OCR. Whether the step-sister starts
from that OCR or reads the pages again is open until its quality is measured.

Before any of it: the general rules, asked of Architecture; ICCU's permission
for a bulk fetch (that host's robots.txt answered 503); the coverage, counted on
the harvest; and her licence, since the scans are BY-NC-SA and share-alike
binds what is made from them. The links are kept in `extra`, so no second
harvest is needed.

## 9. Build order

1. From the node: ICCU's open-data page, and the harvest's speed on 50 pages.
2. **Done 2026-12-26**: the harvester and the terms (§4).
3. `app/plugins/internetculturale/`: `source.py`, `oai.py`, `pairing.py`
   (`terms.py` and `TERMS.txt` are in). Fixtures are real records: a manuscript, a
   newspaper issue with OCR, a sound recording with private access, an IIIF
   object, the record with two datestamps, the one with no title. A coverage
   test: every field of both formats reaches the record.
4. The harvest on the node, under `deploy/supervise-pass.sh`.
5. Counts on the whole harvest (issues and what they share, OCR, IIIF, tokens),
   then one vector per periodical title (§6), then `hold collection new`.
