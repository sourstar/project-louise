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
