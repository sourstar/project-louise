# Wikipedia's archive layer: move outdated articles to the dump layer

**The decision** (operator, 2026-12-13). Choice A, "smart embedding",
then: "Reembed wikipedia articles tables, reembed outdated articles, reuse
the vectors belongings to the unchanged parts". Tables are written in the
third form: one line per row, each cell with its column name
(kin-search.md, STATUS 2026-12-13).

**The defect it fixes** (STATUS 2026-12-13). 6,614,232 English layer-1
articles hold only the Upstash archive's June 2024 paragraphs. In a sample
of 500:
- 67 % lose an infobox and 16 % a table;
- every one lacks its categories, references, coordinates, images,
  revision and date;
- the held text is a median 0.515 of the dump's wikitext.

## The rule: an outdated archive article moves to layer 2

**Corrected (operator, 2026-12-13):** "it was already in the plan to replace
the old dump articles that have a different chunker. We designed the newer
chunker to minimize the re embedding of the articles". A first version of
this note kept the archive's paragraphs inside a refreshed layer-1 article:
two cuts in one document, a record with two origins, and none of `cdc`'s
benefit afterwards. It is withdrawn. Decision A as recorded (STATUS
2026-12-13) stands as written:

1. An archive-covered article is read from the dump, as every layer-2 page
   is: dump id (from 10^12, ids.py), `cdc` per section, every extra kept,
   and its tables in the third form. Its archive record is superseded.
2. No archive vector carries over. The carry (06 §6.3, `embeddings.py`
   `chunk_text_hash`) keeps a vector only for byte-identical chunk text,
   and an archive chunk's text is Upstash's input, `"<title>\n<paragraph>"`
   (archive.py `embed_input`). A `cdc` chunk of the dump never starts with
   the title, so none matches; and a vector of the titled text is not the
   vector of the untitled one. A moved article is embedded whole, once.
3. From then on a monthly delta re-embeds only the chunks an edit touches,
   which is what `cdc` was built for (architecture-v2.md amendment 29:
   1 chunk of 71 against 80 of 80).

Which articles stay in layer 1: only those unchanged since June 2024
with no table and no infobox. Run 1 bounds them: 6.5 % unrevised, 67 %
with an infobox.

## Meanwhile: the archive answers until the twin is embedded

The operator, 2026-12-13: "Keep the old embeddings as long as the updated articles are not re-embedded with cdc
chunker. The articles remain searchable until then; the updated version is returned."

- The archive record is degraded `by` its dump twin, its vectors kept (`tools/wikipedia_supersede.py`).
- A hit on it answers as the twin (`app/ask/superseded.py`).
- It is removed once the twin is embedded (`--retire`).

This replaces "C" (cutting archive pages the archive's way), which would have given up cdc for them.

## What this changes in the specification

- **No wire-format change.** Each record has one origin, the dump.
- **A cleaning version for the table form** (invariant 3). Layer 2's
  pages with a table re-embed their table chunks; the unchanged chunks
  keep their vectors by text hash.

## What is measured first

`tools/measure/wikipedia_reuse.py`, on a seeded sample of English layer-1
articles against the collection's dump. It reports:
- the share of archive rows kept (strict, and loose as a bound);
- the share of articles kept whole, and of those with nothing kept;
- the characters to embed against the prose;
- the share revised before June 2024.

Together with the encoder's measured throughput, this gives the run's
length.

### Run 1 (2026-12-13, München, at 9ee2d64)

500 English layer-1 articles drawn with seed `tables-1`, read against the
20261101 dump. 495 were found, 2 were not found and 3 are now redirects.
It took 173 s on 8 threads, with no errors.

| measure | value |
|---|---|
| archive rows kept, strict | 61.8 % (of 3,347) |
| archive rows kept, loose (bound) | 65.6 % |
| articles kept whole, strict | 18.6 % |
| articles with nothing kept | 14.5 % |
| characters to embed, share of the current prose | 47.9 % |
| median characters to embed, per article | 452 (prose median 1,586) |
| not revised since June 2024 | 6.5 % |
| with a table | 16.4 % |

How to read it, after the correction above: the row counts measure how
much of the archive's prose is still current, not what is reused. Under
the move nothing carries; the cost is the whole current prose of the moved
articles.

Scaled to the whole layer (6,614,232 articles; 99 % found and not a
redirect), from the sums over the 495 articles:

| per article, mean | chars | whole layer |
|---|---|---|
| current prose | 3,138 | 20.5 G chars |

The mean is about twice the median: the long articles carry most of the
text. The move embeds ~20.5 G characters of English once. The withdrawn
plan would have embedded 9.9 G, and kept two cuts and two origins per
article for good.

Pending: the deployed bge-m3 throughput (München's
/root/measure/kin/0e72efa/bgetp.py, suspended with the testing), which
turns 20.5 G characters into days. The other 10 languages are not
sampled.

## Built: wikipedia parser 7 (2026-12-13)

Operator: "Update wikipedia parser and proceed".
- **Tables, third form** (`wikitext.py` `_render_rows`, `_table_text`,
  `_untable`):
  - Header rows name the columns; two stacked header rows give
    "Term / Took office".
  - `colspan` and `rowspan` are expanded on a grid; a span is capped at 50.
  - A full-width header row inside the body ("1970s") is a line of its own.
  - A nested table is rendered inside its cell, its rows joined " / ".
  - HTML `<table>` is rendered the same way.
  - A cell's citation stays in `references`.
  - A page with no table keeps parser 6's bytes, so its chunks carry by
    text hash (test: `test_parser_7_changes_only_pages_with_a_table`).
- **The move** (`source.py` `_superseded`): an archive article whose page
  the language's dump run lists is not discovered from the archive, and
  the dump pass reads it as every other page. Layer 1 keeps only the
  archive articles the run no longer holds. The run's own multistream
  index answers through its lookup table (`stream_index`, derived data,
  built once per run).
- **Parser 6 is kept** (`WikipediaSourceV6`: `tables=False`, archive
  first) for the held collection, whose Codex names 6. Deploying 7
  changes nothing held.
- Tests: `tests/test_wikipedia_parser7.py`. The parser-6 layer tests are
  pinned to `_V6`; the identity proof compares parser 6's bytes.

**What applies it:** re-creating `wikipedia` at parser 7 (RULE 1: nothing
official was published from it). Every layer-2 chunk of a page without a
table carries its vector by text hash. The superseded archive articles'
vectors are dropped, which is a deletion and needs the operator's yes
with its size.

## Amendment: the move asks the dump pass's article rule (2026-12-14)

Step 5 on the node: 21,878,243 archive articles superseded, the scan added
21,877,657 twins. **586 degraded rows had no twin** (en 456, ru 36, de 24,
pt 22, zh 19, fa 11, it 7, ja 7, es 4), all moved since the archive into
`Wikipedia:` or `Portal:` (München's queries). `_superseded` asked only
"does the run's index list this page id"; the dump pass also skips every
page outside the article namespace. Those pages were superseded by a twin
no scan reads. München stopped step 6 before anything was promoted.

- **One article rule** (`source.py` `is_article`): the dump pass and the
  move ask the same function, with the run's own namespaces
  (`namespace_prefixes`, its siteinfo header) or `_SKIP_TITLE` without one.
- **The index pack judges it once** (`stream_index` PACK_VERSION 2, column
  `article`, from the title the index line carries). An index with no dump
  beside it judges nothing, and nothing is superseded from it. Cost: the
  pack's build reads titles, 6.08 s → 6.74 s per 3 M index lines (+11 %),
  once per run and language.
- **Revive** (`tools/wikipedia_supersede.py`): before superseding, a
  degraded archive article whose twin the collection does not hold comes
  back (`db.revive`: in scope, marks reset, its `degraded` row gone) when
  the rule now keeps it in layer 1; one whose twin is merely not scanned
  yet stays degraded ("awaiting"). An applied pass that changed anything
  clears a staged records build (`staging/.build`), since a resumed build
  never re-plans.
- Tests: `tests/test_wikipedia_superseded_articles.py` (11; 6 fail on the
  old `_superseded`).
- **One walk, read in parallel** (same day). On live 1100897 the dry run
  took 17.9 min, all of it reading: the revive walk 11.0, the supersede walk
  6.9, each over the whole manifest in one thread. Now each window is read
  once (`judged` asks both questions of it), by `readers()` threads (the node
  profile's cores, at most 8), each on its own read-only connection; the
  windows are applied in rowid order, one transaction each. `--retire`'s
  walk reads the same way. On a synthetic 800 k-row manifest here (4 cores,
  cold cache): 1.15–1.39 s → 0.54 s. **On the node** (deploy 15560f8,
  München, 2026-12-14): the dry run took **3.5 min with 8 readers against
  17.9 min** in one thread (5.1×), peak memory 0.47 GB; it reported revived
  0, superseded 0, kept 105,462 (= 104,876 + the 586 the apply revived). `kept` now counts the revived in a dry run too,
  so a dry run says what `--apply` will.
