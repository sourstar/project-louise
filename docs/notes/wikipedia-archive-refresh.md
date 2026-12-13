# Wikipedia's archive layer: refresh it, keep what has not changed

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

## The rule, per layer-1 article

1. Read the article's current revision from the collection's dump.
   Everything it gives goes into the record, as a dump record holds it:
   - the infobox, categories, references and the rest, in `extra`;
   - the revision, and the date.
2. Each archive paragraph that the current prose still says is KEPT, with
   its text and its vector. "Says" is a deterministic, versioned test:
   - the paragraph's text, NFKC-normalised with whitespace collapsed and
     case kept, is found in the revision's prose as the dump parser
     cleans it;
   - `strict` in tools/measure/wikipedia_reuse.py.
3. Everything else in the revision is new and is embedded:
   - new or changed paragraphs;
   - the tables, in the third form.
4. The record keeps the revision's order. Layer 1 still cuts `verbatim`,
   one section per chunk, so the parser emits:
   - kept rows as they were (the vector's own input);
   - new paragraphs and tables as sections short enough for the space's
     1,024 tokens. A long one is split between paragraphs, or between a
     table's rows.

## What this changes in the specification, to be written before code

- **09 §9.5 `origin`.** A layer-1 record has two origins: the archive's
  rows for what it kept, and the dump's revision for the rest. Each is
  re-fetched by a verifier, and step 2's test is reproduced. This is a
  wire-format amendment.
- **The Wikipedia parser's version, and a cleaning version for the table
  form.** Under invariant 3 a changed byte is a new version, never
  silent.
- **Layer 2 (pages read from the dump) also takes the table form.** A
  section with a table re-cuts from the table's start; the unchanged
  chunks keep their vectors by text hash (06 §6.3, `embeddings.py`).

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

How to read it:
- The loose comparison gains only 3.8 points over the strict one. The
  archive's different cleaning is therefore not what makes most paragraphs
  look changed; two years of edits are.
- About half of the current text keeps its vector. The other half,
  tables included, is embedded.
- Only 6.5 % of these articles are unchanged since June 2024.

Scaled to the whole layer (6,614,232 articles; 99 % found and not a
redirect), from the sums over the 495 articles:

| per article, mean | chars | whole layer |
|---|---|---|
| current prose | 3,138 | 20.5 G chars |
| kept with its vector | 1,634 | 10.7 G chars |
| to embed | 1,505 | 9.9 G chars |

The means are about three times the medians: the long articles carry
most of the text.

Pending: the deployed bge-m3 throughput, which turns 9.9 G chars into
days.
