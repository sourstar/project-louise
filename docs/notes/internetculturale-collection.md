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
- **A page one record breaks** (*added 2026-12-26*): the list names two records that
  do not exist (`…CNMD0000243154`, `…TO0265_Giordano_278_A-B_3`), and every
  `ListRecords` over one answers 500, in both formats. Such a page is taken record by
  record, by `GetRecord`; what the origin says does not exist is named in
  `complete.json` (`unserved`) and counted against its list.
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
| `native_id` | 63 bits of the OAI identifier's BLAKE2b-64, a whole number, as a step-sister's: the text index and the vector table take no text id (*amended 2026-12-26*: it was the identifier's own end). Two of 1.28 million share one with odds of 1 in 11 million; whether any does is counted on the whole harvest (§9, step 5). The identifier is `extra.identifier` |
| `origin` | the OAI identifier; `GetRecord` in both formats re-fetches it |
| `origin_hash` | over the record's set (`<setSpec>`, the library it states) and the two `<metadata>` elements' bytes, `mag` then `pico`. The headers' identifier and datestamp stay out: one record of 1,200 had different datestamps in the two formats |
| title, authors, date, language, subjects | `mag`, then `pico`, by the catalogue card's rules below |
| `extra` | the card below, and both formats whole as `extra.mag` and `extra.pico` (invariant 11): shelfmark, inventory number, year and issue, image list, structure, OCR links, thesaurus, IIIF. Only XML itself is dropped: prefixes, schema addresses, comments |

- A record with one format so far is **deferred**, never an error.
- Some are `access_rights 0` ("accesso privato"): in the 25,600-record sample all
  2,600 sound recordings, 397 images, 109 books and 100 of sheet music. Their metadata is public and is kept; the hit says
  the object is not openly accessible.
- The sound archive's ids contain a private address (`192.168.10.31`). It is the
  origin's identifier and is kept as it is.
- `origin_versions = "replaces"`, `mutability = mutable`, `erasure =
  retractable`, `native_id_order = "numeric"`. No cutoff rule: the record holds no
  day of its last change.
- **A correction waits for its run to be whole.** The first harvest's pages are read
  as they land; an update's pages, and the tail that catches up what changed
  meanwhile, count once `complete.json` is there, so a new `mag` is never paired
  with an old `pico`.
- Slices by kind (below).

### The catalogue card: fixed rules only

(Operator, 2026-12-26: "Fixed rules only".) Every record, whatever its kind,
carries the same fields, filled by the written tables below from its own `mag`
and `pico` metadata. No model writes any of it and no outside source is asked.
Three rules hold for every field:

- **The origin's words are kept beside the tidied value**, in `extra`, so a
  wrong table row is seen and corrected against them.
- **What no rule reads is "not stated"**, never guessed, and is counted by the
  build: a new type word or language spelling shows as a number.
- **The tables are part of the parser**: changing one bumps its version
  (invariant 3).

Counts below: 25,600 records, 100 at every 5,000th place of the list. Neighbours
are alike, so they show what exists, not exact shares. **Every table is re-counted
on the whole harvest before the collection is created**, because the kinds are its
slices and `extra`'s keys are fixed for its life.

| field | held in | rule | stated |
|---|---|---|---|
| kind | `extra.kind` | the kinds table | 99.3 % |
| level | `extra.level` | `mag`'s `bib level`: `m` whole work, `s` issue, `a` part, `d` document, `f` archive unit, `c` collection | all but 6 |
| belongs to | `extra.part_of` | `dc:relation` "'fa parte di:' title (year: issue) {id}", split into title, year, issue, id; for an issue, its title's catalogue identifier (§6) | 7,765 of 8,129 parts |
| collection | `extra.collection` | `mag`'s `collection`; where that is a web address, `pico`'s; where both are, the names table | missing chiefly at the National Library in Florence |
| library | `extra.library`, `extra.holder`, `extra.isil` | the OAI set, one name each; and who holds the original, which may be another, as `dcterms:rightsHolder` or `mag`'s holdings write it, with its ISIL code (`IT-MI0185`) | all; the code 80.9 % |
| date | `date`, `extra.date_span` | the dates table | 80.7 %; 97.5 % with the articles' |
| language | `lang`, `extra.languages` | the languages table | 62.7 % |
| people | `creators`, `extra.people` | name, life dates and role split: `Verdi, Giuseppe <1813-1901>`, `Cave, Nick [autore]`. The role is read only from a closed list (`autore`, `interprete`, `fotografo principale`…), because brackets also hold parts of a name (`Aristidis`). `Anonimo`, `Anonymus`, `Anonymo`, `s.a.` read "anonymous" | 42.9 % |
| subjects, places | `subjects`, `extra.places` | as the library wrote them, not merged | 28.1 %, 7.9 % |

**Kinds**: the first row that fits, on `pico`'s type word, `mag`'s where `pico`
has none.

| kind | type word | level | in the sample |
|---|---|---|---|
| `sound` | `registrazione sonora …` | any | 2,600 |
| `sheet-music` | `musica manoscritta`, `musica a stampa`, `libretto per musica` | any | 729 |
| `maps` | `cartografia a stampa`, `cartografia manoscritta` | any | 796 |
| `manuscripts` | `manoscritto`, `manoscritti` | any | 1,261 |
| `images` | `materiale grafico` | any | 3,586 |
| `periodicals` | `testo a stampa` | `s` | 8,961 |
| `articles` | `testo a stampa` | `a` | 4,294, all the Braidense's |
| `books` | `testo a stampa`, `materiale a stampa`, `testo digitale` | the rest | 3,195 |
| `not-stated` | none (82 of the 178 are the Marciana's, 50 Andreotti's papers) | any | 178 |

**Where neither format has a type word, the origin's thesaurus says the kind**
(*added 2026-12-26*, building the plugin): the term `pico` files the record
under. On 34,000 harvested records that have both a type word and a term,
the two name the same kind every time.

| the thesaurus term | kind |
|---|---|
| `carte_geografiche_mappe` | `maps` |
| `spartiti_musicali`, `edizioni_musicali` | `sheet-music` |
| `audioregistrazioni` | `sound` |
| `manoscritti` | `manuscripts` |
| `beni_librari` alone, DCMI class `Text` | printed text, by its level |
| `beni_librari` alone, DCMI class `StillImage` | `images` |

It reads the Marciana's atlas plates (maps) and the Museo Galileo's old prints
(books). On a quarter of the harvest so far, `not-stated` fell from 1,825 of
26,100 records to 50 of 29,800, all Andreotti's papers, which state no type at all.

**Languages**: `ita`, `it`, `IT`, `ITA`, `italiano` read `it`; so for Latin,
French, English, German, Spanish, Portuguese, Dutch and Greek, in any case and as
code or Italian name. `lang` is the first stated, `extra.languages` all of them.
A code is read only if it is in the table, **never because it exists in ISO 639**:
the sound archive and the Naples conservatory use codes of their own. `NPI` is on 95 sound records
such as "Voce 'e notte" and is Neapolitan, where ISO's `npi` is Nepali; `pico`
copies the code, and turns `RMI`, `SRI`, `SII` and `MII` into `ita`.

| own code | read as | from |
|---|---|---|
| `NPI` | `nap` Neapolitan | titles |
| `SII` | `scn` Sicilian | titles |
| `MII` | `lmo` Lombard (Milanese) | titles |
| `GEI` | `lij` Ligurian (Genoese) | titles |
| `PII` | `pms` Piedmontese | `pico`: "piemontese" |
| `RMI`, `SRI`, `EMI`, `ABI`, `FLI`, `abs`, `mis` | `und`, the code kept | too few or mixed; `abs` is on 22 scores, mostly instrumental |

The rows read from titles are confirmed on the whole harvest, title by title for a
sample of each.

**Dates**: `extra.date_span` is the first and last year, `YYYY/YYYY` (EDTF, ISO
8601-2); `date` is the stated date, or a range's first year, and null where only
a century is known. **An issue's own year goes first** (`mag`'s `piece year`; *added
2026-12-26*): the date beside it is its periodical's whole run, `1881-1945` on an
issue of 1899. Two stated dates are the ends of a range, as `pico` writes the same
two (`start=1900; end=1959;`). Otherwise the first source that reads wins: `mag`, then `pico`, then, for an
article, the year in its "part of" line (4,294 of 4,294; articles state no date
of their own).

| written | span |
|---|---|
| `1906`, `1906-01-19`, `19/01/1906`, `18681216` | that year |
| `1877-1923` | `1877/1923` |
| `1877-`, `1877-?` | `1877/..` |
| `sec. XVI`, `16. sec.`, `1501-1600` | `1501/1600` |
| `prima metà 18. sec.` · `seconda metà 18. sec.` | `1701/1750` · `1751/1800` |
| `inizio` · `metà` · `fine 18. sec.` | `1701/1733` · `1734/1767` · `1768/1800`: its thirds (below) |
| `fine 18. sec.-inizio 19. sec.` | `1768/1833`: from the first part's start to the second's end |
| `metà XIX secolo dal 1840 al 1860` | `1840/1860`: stated years win over the words |
| `post 1415`, `1853 sgg.` | `1415/..`, `1853/..` |
| `19..` | `1900/1999` |
| `__/10/1828` · `23/__/1740` · `29/08/17XX` | October 1828 · 1740 · `1700/1799` |
| `191951-5-1` | 1 May 1951: the century written twice, on ~1,000 photographs |
| `s.d.`, `11899-1910`, `seconda metà 06. sec.` | not read; the words kept |

**Early, mid and late are the thirds of the range they qualify** (operator,
2026-12-26), a century, a decade or any other: of n years, `inizio` is the first
n/3 rounded, `fine` the last n/3 rounded, `metà` what lies between (a century 33,
34, 33; a decade 3, 4, 3). `prima metà` and `seconda metà` are halves, as written.
It is a convention, not the origin's statement, so a hit shows the origin's words
and the span serves filters and sorting.

`mag` goes first for a reason: `pico` gives some 1971 issues the date `VI` or
`VII`, which `mag` has as 1971.

**What the links give**: an article opens from its issue, an issue from its title,
a song from its record, so a search shows a title once with its issues beneath.

**Slices are the kinds** (nine, replacing "by holding library"): one slice key
`kind`, a rule over the record as LEGI's (`app/pack/slicing.py`), so no format
change. A reader ticks kinds in the grow dialog and what each embeds. Library
and collection are search filters. Cons: the harvest is whole either way, as the
origin selects by library only; and a kind is fixed when a record is first
published, so a later correction to its type moves nothing.

Standards used: the origin's own type words and MAG levels, ISO 639, ISIL, EDTF.
Not used: one subject vocabulary (Nuovo Soggettario, Dewey). 2,989 different
subjects are on 28 % of the records, and merging them is a judgement per term. If
wanted later, subject tags are an annotations collection with a measured
reliability, and nothing here is rebuilt.

## 6. What is embedded

One short text per record: title, authors, subjects, description, publisher,
date, library. Image lists and scan data are held, never embedded.

**Newspaper issues repeat**: 395 of the 1,200 are single issues, whose text
differs only by date. **Every issue is held; one text per title is embedded**
(operator, 2026-12-26: "Decision 2 A").

- The title is the issue's catalogue number, in one spelling (`card.periodical_id`):
  the SBN one, else the first that is no web address. Many issues also state
  a number of their own scan, often first. An issue without one stands alone.
- The hit is the title, with its issues listed by date; an issue is reached by
  title and date, through its fields, not by its own vector.
- Keyword search follows the same rule, so one title does not fill a page.
- Cons accepted: an issue whose own description differs is found by its title's
  text alone.

**Built 2026-12-26.** One issue of each title CARRIES its text; the others are held
back from the encoder, the word index and the catalogue index.

- An issue's text is its periodical's: its number and date are fields
  (`extra.part_of`, `date`), no line of the text.
- Which issue carries it, and each issue's date and number, stand on the manifest's
  row (`documents.work`, `app/store/one_text.py`): local state, in no record.
- The parse holds every issue back; once nothing is left to parse, a pass gives each title's
  text to its lowest id, and a carrier keeps it when issues are added (`app/engines/one_text_pass.py`).
- The hit lists 12 issues by date, from the year the question names; the reader's
  page lists them all, a year at a time (`app/ask/periodicals.py`; 05 §5.3 `issues`). A
  filter that admits an issue finds its title.

Counted on 168,500 harvested records (part of the harvest):

| | |
|---|---|
| issues | 18,118, all with a number |
| titles | 1,323; 449 have one issue, the largest 600 |
| texts to embed | 151,705 instead of 168,500 |
| titles whose issues have more than one text | 34 (1,160 issues): spelling, or a change of subtitle; in one (`TO00184817`) the paper changed its name |
| issues with no date | 2 |

On a made manifest of 1.2 million issues: the pass 14 s, once after each whole scan; a hit's issues at
most 18 ms (a title of 20,000 issues).

The encoder is the default, Nemotron (invariant 7). Token counts are measured on the harvest, not guessed here.

### The text, by kind

(*Added 2026-12-26*, operator: "Figure out how to properly parse this
heterogeneous material".) Measured on 1,234,100 records and on 29,701 drawn from
every library and read by the parser before and after.

**What a field holds follows the kind of thing more than the library.** How alike
two records' elements are (Jaccard, 1 = the same):

| two records drawn from | descriptive fields (`mag bib`) | all of `mag` |
|---|---|---|
| anywhere | 0.61 | 0.58 |
| one library | 0.79 | 0.84 |
| one kind | **0.83** | 0.78 |
| one library and one kind | 0.93 | 0.93 |

The library shows in the scanning data, which is not read for the text. And the
libraries LABEL what differs: `'titolo uniforme:' …`, `[consistenza] …`. So the rules
are one table by label and a few rows by kind (`describe.py`), not 136 parsers.

| rule | why | records |
|---|---|---|
| other titles enter the text (`extra.other_titles`) | a poster is found by its original title, a newspaper by its former name | 13.6 % |
| an article's year, a periodical's run of years enter it | a date line on 83.6 % of texts, 47.2 % before | 208,600 articles |
| holdings, numbering, sheet sizes, printers' marks stay out | they describe the shelf, not the thing | ~337,000 |
| `[S.l. : s.n.]` stays out | "no place, no publisher" | ~258,000 |
| Dewey numbers, bare place codes (`IT`, `4108`) stay out | no words | |
| a record with no title gets one in square brackets (ISBD's sign for a supplied title) | Pisa's letters: `[Cardella Giuseppe ; Ferrucci Michele, 12/06/1854]` | 3,838 |
| `extra.rights`: what the record says of its own rights | `CC BY`, `Copyright: …`, `Solo uso personale` | ~40,000 |
| `"fa parte di:"`, `'fa parte di: '` read as `'fa parte di:'` | other spellings of one label | |
| `__/10/1828`, `29/08/17XX`, `191976-2-3` read | a part unknown; the century written twice | ~3,700 |

**Pictures described in the same words are one text** (the mechanism of the
newspaper titles, keyed on the text itself): the cinema museum in Turin has 40,540
photographs and 4,782 descriptions, up to 512 alike. One hit, the others beneath
it. No information is lost: the texts are identical. Con: a picture waits for the
parse to end before it is embedded, as an issue does.

**What cannot be repaired.** Florence's National Library sends, in both formats,
every character beyond ASCII as two U+FFFD (Ravà comes as `Rav` and two marks).
In titles about two thirds are the marks around an article, which are told apart
and dropped. The rest are letters, lost on ~36,000 records: they are not guessed,
each shows as one mark and the record is counted (`letters-lost`). A search for the
accented word misses them.

### One collection, not one a source

(*Evaluated 2026-12-26*, at the operator's request.)

| | one collection, sliced by kind (**kept**) | one a library | one a kind |
|---|---|---|---|
| collections | 1 | 136, of which 79 under 1,000 records and 41 under 100 | 9 |
| parsing | one set of rules | the same rules: 72 libraries have more than one type of thing | the same rules |
| a search | one ranking | 136 lists to merge, each to be calibrated (05 §5.6) | 9 lists |
| what it cuts | nothing | 8 shared projects (57,000 records: Puglia's newspapers are four libraries'), 15 of 1,307 newspaper titles | few links |
| what it gains | | a library's own licence line and update on its own | a chunker or encoder of its own |

- **For a split:** every "part of" link that resolves stays inside its library, so
  a split by library would break none.
- **Against:** the origin, the harvest, the licence of the catalogue, the encoder and
  the chunker are one, and choosing what to hold or embed is what slices are for
  (02 §2.3: an independent part is a slice, never a separate collection).
- **The library stays a filter**, as the collection and the kind.
- **When a source would earn its own collection:** when it is another ORIGIN, a
  library's own catalogue with more than ICCU has (Florence's, with its letters
  whole), or when a kind needs another encoder. Neither is so today.

## 7. Decisions

| | decided (operator, 2026-12-26) |
|---|---|
| formats | `mag` and `pico`, both |
| licence | CC BY-NC-SA 3.0 IT, non-commercial; no AI-training condition |
| newspaper issues | every issue held, one text embedded per title: the catalogue description only |
| newspaper contents | a second stage: OCR, as a step-sister (§8) |
| the catalogue | fixed rules only; no model, no outside source (§5) |
| slices | by kind, nine (§5); proposed to the operator, who did not object |
| one collection or several | one (§6); evaluated at the operator's request, 2026-12-26 |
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
3. **Done 2026-12-26**: the plugin, `app/plugins/internetculturale/`: `oai.py` (a
   page's records), `pairing.py` (their two formats), `card.py` and `dates.py` (the
   card's rules), `source.py`. Run over the harvest so far, 119,200 records: every one of the
   29,800 parsed became a record; 13 dates, 36 language words and 50 kinds were not read;
   the first scan took 39 s, a record 2.5 ms to read and parse on one core.
  Fixtures are real records: a manuscript, a
   newspaper issue with OCR, a sound recording with private access, an IIIF
   object, a song in Neapolitan, an article, a record of each kind, one with no title. A coverage
   test: every field of both formats reaches the record.
4. The harvest on the node, under `deploy/supervise-pass.sh`.
   **Done 2026-12-26**: the text by kind, `describe.py` (§6).
5. Counts on the whole harvest (the card's tables re-counted, §5; no two records with one native id; issues and what they share, OCR, IIIF, tokens),
   then `hold collection new`. One text per periodical title is **done 2026-12-26** (§6).
