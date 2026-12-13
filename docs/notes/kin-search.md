# Kin collections searched as one entity: a coarse estimate

*Operator, 2026-12-13: "the general idea is that sister and step-sister
should be considered as one entity; currently the search finds results in
each one. For instance, the description of a painting may lead to a painting
through The Met described, but the result should aggregate both … Same for
wikipedia and wikidata: wikidata provides a structure to guide the search
through the wikipedia articles." Then: "I also wonder if the search through a
graph provided by a wikidata like step-sister should be another search leg,
and if a 'data' collection should be a new type (graph collection?)". On the
test: "Use only wikipedia/wikidata and The Met and the described step-sister
… Keep the testing very simple; we need some coarse estimation before
proceeding further." Nothing in `app/` changes until the numbers below
exist and the operator decides.*

## 1. What the search does today

| pair | how the two collections meet | what is lost |
|---|---|---|
| The Met + The Met described | Two lists, each reranked alone, merged across collections (calibrated, else RRF; 05 §5.6). The hits naming one Met record then fold into the best-ranked one (`app/ask/pictures.py` `collapse`, `found_by`). | A painting found moderately by both lists gets the place of its better one, not credit for both. No reranker reads the record and its description together. |
| Wikipedia + Wikidata | Never. They are two lists, merged, and nothing joins an article to its item. Wikipedia's records hold the join in their own corpus (`extra.wikidata`, page_props; wikipedia-qids.md). | The item's statements (who, where, what kind) never help find the article. A relational question ("a painter born in Florence who trained under Verrocchio") rests on the article's words alone. |

The spec says so explicitly:
- 05 §5.1: "the sister of §2.7 is a different list, never merged";
- 02 §2.7 and 05 §5.3: a step-sister "is searched and ranked as her own
  list".

Making kin one entity amends those three places.

**What stays as it is:**
- Invariant 4: the kin's legs answer one question, the relevance of the
  entity, so they fuse by RRF.
- The fundamental rule: they meet at ask time only. Each field is shown from
  its own collection and labelled, and nothing is written into another
  collection.

## 2. The estimate (`tools/measure/kin_coarse.py`)

**Known-item queries, about 20 per pair, by hand** (`kin_queries.tsv`):

| pair | where the targets come from | query kinds |
|---|---|---|
| met | Met records that have a description, drawn by seed | half `content` (what the picture shows), half `catalogue` (subject, artist, period) |
| wiki | English articles over 8 kB whose item this node holds, drawn by seed | half `descriptive` (the lead, paraphrased), half `relational` (two of the item's statements) |

`draw` gives the query writer the material. The queries are written by
Claude, a model that is neither of the node's: no node model writes the
queries it is tested on.

Content queries come from the description, so they favour the description
side. That is the case kin search is meant for, and it is said here so the
number is not read as general.

**The arms**, each ranking ENTITIES: the Met record's uid, or the QID.

| arm | what it is |
|---|---|
| A | today: the product's merged order, one hit per entity. For wiki this is generous to today, which never folds an article with its item. |
| B | the six legs (text, vector, catalogue of each collection) fused by RRF over entities, with no reranker |
| R | the two collections' reranked lists fused by RRF over entities |
| Ba, Ra | (met) B and R with each list's vote weighted by its collection's ACCURACY (§2a) |
| C | (wiki) R plus a coarse GRAPH leg. The seeds are Wikidata's first 5 entities. An entity scores the seeds it links to, or is linked from, by an item-valued statement. It stands in for Personalized PageRank (Haveliwala 2002; HippoRAG, Gutiérrez et al. 2024), with no graph index built. |

**Metrics:** R@1, R@10 and MRR@10, and won–lost–tied against A. At about 20
queries per pair this is an estimate, not a test: no significance is
claimed.

**What it cannot show:**
- A reranker reading a record and its description together. That needs a
  new rerank call, and it is the next step if B or R pays.
- The legs below each collection's own list cut (`--k`).

## 2a. Accuracy in the ranking

The operator, 2026-12-13: "Because of the error rate of the machine made
description or 'data' collections filling in, it has been added a reliability
(or in this case it would be better to call it 'accuracy') factor, that shall
be considered in the final ranking of the results".

**What is amended.** This amends "R orders nothing" (05 §5.3;
reliability-index.md §7). R becomes a WEIGHT, so it must meet invariant 4's
five conditions:

| condition | how accuracy meets it |
|---|---|
| (1) a named, attributed source | the step-sister's Codex `reliability` entry for her author: counts from a profiling campaign, never a number set by hand |
| (2) every moved result says so | in the product, `moved_by: {accuracy: <R>, by: <author>}` on each hit it moved, and by how much (not in this estimate) |
| (3) measured and approved | this estimate first, then the judged set, then the operator's word |
| (4) reorders, never removes | a weight scales a list's votes, and an entity with weight 0 is still listed (tested) |
| (5) the same versions give the same order | R is a pure function of the Codex's counts |

**The form.**
- It is WEIGHTED RRF (the named variant that Elasticsearch's and OpenSearch's
  RRF retrievers offer): a list's vote is R / (60 + rank).
- R is the step-sister's measured value. For The Met described that is
  3533/4369 = 0.809, the pooled entry (reliability-index.md §8).
- What the source states, and what a person wrote, are 1.0 by rule. The Met,
  Wikipedia and Wikidata therefore weigh 1.0, and the wiki pair has no
  accuracy arm.
- A collection whose author has no campaign is "not measured": it gets no
  weighted arm and never a borrowed number.

**What it does not do.**
- It does not rank a record by its OWN reading's quality. The index is per
  author and stratum, not per record.
- R measures how faithfully a description reports its figure, not whether
  the description is relevant to a query.

The estimate shows whether down-weighting the descriptions costs the
`content` queries more than it saves the `catalogue` ones.

**The comparison** (the operator, 2026-12-13: "a ranking comparison
considering a 1.0 accuracy for all and the actual accuracy index"). `score`
prints a second table. Each fused arm appears twice on the same captured
lists: every collection at 1.0 (B, R) beside the actual accuracy (Ba, Ra).
For each it gives:
- MRR@10, R@1 and R@10 under both accuracies;
- won–lost–tied of actual against 1.0;
- how many queries' top 10 changed;
- how far, and in which direction, the target moved.

Only a pair with a collection measured below 1.0 has a row, so in this
estimate only met has one. Wiki's collections are all 1.0 by rule, so its
two orders are identical.

## 3. How it is run (München, on the node)

```
python -m tools.measure.kin_coarse draw met  OUT/met-draw.jsonl  --collections <met>,<met described>
python -m tools.measure.kin_coarse draw wiki OUT/wiki-draw.jsonl --collections <wikipedia>,<wikidata>
#   → the draws come back; the queries are written into tools/measure/kin_queries.tsv
python -m tools.measure.kin_coarse capture tools/measure/kin_queries.tsv OUT/kin.jsonl \
       --met <met>,<met described> --wiki <wikipedia>,<wikidata> --pilot 3
#   → the pilot read (measuring.md §12), then the same line without --pilot
python -m tools.measure.kin_coarse score OUT/kin.jsonl
#   a capture made before the accuracy was recorded (c3a9a50) takes it from the Codex's entry:
python -m tools.measure.kin_coarse score OUT/kin.jsonl --accuracy met=1 --accuracy met-described=3533/4369
```

All of it is read-only, as any search is. The reranker and encoders are
named from the deploy (measuring.md §6).

The capture refuses, with exit 3, a search that withheld a leg or a
configured reranker (§13). Since the run below, it also refuses a pair one
of whose collections was not searched at all.

## 4. Results (run 1, 2026-12-13, München)

**Measured on the node:**
- deployed commit 894f582;
- the reranker louise-rerank-nemotron-1b, and the encoders
  vega-nemotron-3-embed-1b and vega-bge-m3, all f16 on
  louise-sycl-f16-llama-cpp-2e4a80fb0fc3-stack-7c301a7ba437;
- node mode acquire-only (query mode); no measurement window on the card
  meanwhile;
- the capture on c3a9a50, through the product's `federated_search`, 8–19 s
  a query.

**met: not measured.**
- met-described is in QUARANTINE on the node (its vectors-sample check
  passed 0), so it was not searched, and every met row holds The Met's list
  alone.
- The Met's own list was not reranked either (`rerank_model` null).
- The capture then exited 0. That hole is now closed: a missing collection
  is refused.
- München stopped after the 6-row pilot. A = B = R there by construction,
  so no number is reported.
- The accuracy arms (Ba, Ra) wait with it.
- What it needs: met-described out of quarantine, then the met capture run
  again.
- **The alternative** (the operator, 2026-12-13: "You can use the louvre as
  alternative"): the `louvre` pair, the Louvre and louvre-described.
  - louvre-described has the same describer as met-described, and its index
    is re-keyed on that describer (reliability-index.md §9).
  - It is drawn, written and captured like met.
  - **It is no alternative yet** (München, 2026-12-13): louvre-described
    holds NO readings on the node (0 documents in her manifest), and she is
    in quarantine as well. Nothing can be drawn until the Louvre describer
    has read objects (the Image / Louvre session's run). Her index is the
    Met campaign's, carried by author, not a measurement on Louvre objects.
- Owed on the node, recorded by München: the met capture once
  met-described leaves quarantine, and the louvre draw and capture once
  louvre-described holds readings and is searchable.

**wiki, 17 known-item queries** (reciprocal rank at 10; won–lost–tied
against A):

| kind | arm | R@1 | R@10 | MRR@10 | vs A |
|---|---|---:|---:|---:|---|
| all (17) | A, merged + one hit per entity | **0.53** | 0.88 | **0.667** | |
| | B, legs RRF over entities | 0.35 | **0.94** | 0.543 | 3–8–6 |
| | R, reranked lists RRF over entities | 0.47 | **0.94** | 0.608 | 2–4–11 |
| | C, R + coarse graph leg | 0.12 | 0.88 | 0.303 | 2–12–3 |
| descriptive (7) | A | 0.71 | 0.86 | 0.786 | |
| | R | 0.71 | 1.00 | 0.790 | 1–1–5 |
| | C | 0.14 | 1.00 | 0.398 | 1–5–1 |
| relational (10) | A | 0.40 | 0.90 | 0.583 | |
| | B | 0.20 | 0.90 | 0.398 | 1–6–3 |
| | R | 0.30 | 0.90 | 0.480 | 1–3–6 |
| | C | 0.10 | 0.80 | 0.236 | 1–7–2 |

**Reading (coarse: 17 queries, no significance claimed):**

1. **One hit per entity, at its best-placed record (A), is the best arm.**
   - Product state: today's product does NOT do it for Wikipedia and
     Wikidata. A is today's merged order with the article and its item
     folded into one, as `pictures.collapse` already does for The Met.
   - Cost: cheap, and it changes no rank but the folded ones.
2. **Summing votes over the entity (B, R) costs the first place.**
   - The gain: it gains one query in the top 10 (0.88 → 0.94).
   - The cost: it moves the right entity down from 1 more often than up
     (R: 2–4).
   - Why: an entity both collections half-match outvotes the one a single
     list places first. On this set the item's list mostly echoes the
     article's, so its votes add noise, not evidence.
3. **The coarse graph leg hurts badly (C: 2–12–3).**
   - Seeding on Wikidata's first five entities and voting for their
     neighbours floods the top with places, countries and categories that
     the query's entities link to.
   - What it says: an unweighted 1-hop vote is not a graph leg, so it says
     nothing about Personalized PageRank. It does say that a graph signal
     fused as a VOTE is dangerous.
   - The relational queries, where a graph should help, lost the most.

## 4b. Results: met (run 2, 2026-12-13, München)

**Setup:**
- met-described left quarantine at 11:51Z.
- Capture on e002e7d, node 894f582, 20 queries; file sha256 2c014c0692b5b60a….
- Neither collection has a reranker, so R fuses the two fused lists.
- Accuracy recorded by the capture: The Met 1.0, met-described 3533/4369 =
  0.809.

| kind | arm | R@1 | R@10 | MRR@10 | vs A |
|---|---|---:|---:|---:|---|
| all (20) | A, merged + one hit per entity | 0.35 | **1.00** | 0.613 | |
| | B, legs RRF | 0.50 | 0.85 | 0.586 | 4–9–7 |
| | **R, lists RRF over entities** | **0.70** | **1.00** | **0.809** | **8–1–11** |
| | Ba, B at actual accuracy | 0.45 | 0.50 | 0.475 | 3–10–7 |
| | Ra, R at actual accuracy | 0.50 | 0.50 | 0.500 | 3–10–7 |
| catalogue (9) | A | 0.67 | 1.00 | 0.796 | |
| | R | 0.89 | 1.00 | 0.917 | 2–1–6 |
| | Ra | 0.89 | 0.89 | 0.889 | 2–1–6 |
| content (11) | A | 0.09 | 1.00 | 0.464 | |
| | R | 0.55 | 1.00 | 0.721 | 6–0–5 |
| | Ra | 0.18 | 0.18 | 0.182 | 1–9–1 |

**Accuracy 1.0 for all against the actual accuracy, on the same lists**
(actual vs 1.0):

| kind | twin | MRR@10 | R@10 | won–lost–tied | top 10 changed | target moved down |
|---|---|---|---|---|---|---|
| all | R → Ra | 0.809 → 0.500 | 1.00 → 0.50 | 0–10–10 | 20/20 | 10 queries, 14.6 places on average |
| all | B → Ba | 0.586 → 0.475 | 0.85 → 0.50 | 1–8–11 | 13/20 | 11 queries, 22.5 places |
| content | R → Ra | 0.721 → 0.182 | 1.00 → 0.18 | 0–9–2 | 11/11 | 9 queries, 14.7 places |
| catalogue | R → Ra | 0.917 → 0.889 | 1.00 → 0.89 | 0–1–8 | 9/9 | 1 query, 14 places |

**Reading:**

1. **On the Met, summing the twins' votes pays (R: 8–1–11, MRR 0.613 →
   0.809).**
   - The content queries gain most: R@1 goes from 0.09 to 0.55.
   - Unlike Wikipedia and Wikidata, the two collections are COMPLEMENTARY:
     the record matches what the catalogue says, the description matches
     what the picture shows. An object both half-match is usually the
     right one.
   - On wiki the item's list mostly echoed the article's, so its votes were
     noise.
2. **Accuracy as an RRF weight is far too strong.**
   - A weight of 0.809 cost 14.6 places on average and halved R@10.
   - The cause is arithmetic, not data. RRF's scores are nearly flat:
     0.809 / (60 + 1) = 0.01326, below 1 / (60 + 15) = 0.01333. So a
     description's FIRST place counts for less than The Met's own
     FIFTEENTH.
   - A 19 % doubt becomes a 14-place penalty. That is no faithful reading
     of "81 % of its claims are right", and invariant 4 (2) asks that a
     weight's move be shown and proportionate.

## 4c. How accuracy could enter the ranking (the operator's choice)

What it is: how a machine-made collection's measured accuracy moves its
results.

| | form | pros | cons |
|---|---|---|---|
| a | **no move**: shown beside the hit, as today ("machine reading, 81 %") | measured, nothing to calibrate; R fusion keeps its 0.809 | an inaccurate collection's hits are not held back |
| b | **weighted RRF** (measured here) | simple | 0.81 costs about 14 places; MRR 0.809 → 0.500, R@10 1.00 → 0.50 |
| c | **a bounded move**: accuracy only orders entities whose fused scores tie within a band, or moves a hit at most N places, shown in `moved_by` | proportionate and visible (invariant 4 (2)) | N or the band is a constant to measure and approve; little effect at 81 % |
| d | **on a probability**: where a collection's reranker is calibrated (05 §5.6), its relevance P × accuracy, merged on that | the product has a meaning ("relevant AND described right"); it scales as accuracy should | needs a reranker and a calibration for The Met and met-described, neither of which exists; measured only after |

**Recommendation: a now, d later.**
- Now: keep R (the twins' votes summed) and show accuracy beside every
  machine-made hit.
- Later: once The Met and its describer have a calibrated reranker, measure
  d. Until it is measured and approved, accuracy moves no rank
  (invariant 4 (3)).
- If the operator says nothing: a.

**Decided (operator, 2026-12-13): "Show accuracy beside the hit, measure the
probability version later"**, so a now and d later.
- Built: `described.accuracy` (05 §5.3), from her Codex's index, using the
  entry the source record takes (`app/hold/reliability.py` `accuracy`). The
  page reads "accuracy 80.9 % (79.6–82.1 %, 221 units)" beside "described
  by …", or "accuracy not measured". It orders nothing.
- Not built: the twins' summed vote (arm R). It stays a measured finding,
  with no product change asked.
- Owed: d, once The Met and met-described have a calibrated reranker.

## 4a. What the numbers say about the two questions

- **Kin as one entity: yes, and HOW depends on whether the twins are
  complementary.**
  - Met, where a record and its description say different things: summing
    their votes (R) pays, MRR 0.613 → 0.809.
  - Wiki, where an article and its item say the same things: folding (A) is
    best, and summing costs first places.
  - A rule that serves both still has to be found and measured. A first
    candidate is to sum votes only from lists that are not mostly the same
    entities (their overlap), but nothing here measures it.
- **A graph leg: not as a vote.** The next step, if any, is the graph as a
  FILTER the reader asks for, or as facts shown beside the hit. A real
  Personalized-PageRank leg would need its own measured design, and this run
  gives no reason to expect it to win on known-item questions.
- **A "graph collection" type:** nothing here argues for a new kind (§5).

## 5. The two questions, as first framed (before run 1)

- **A graph leg?** If C beats R on relational queries, the real leg is
  Personalized PageRank. It is seeded from the names list and runs over an
  index-only graph, bounded and timed per query (the per-round-cost rule).
  If C does not beat R, structure helps only as facts shown beside the hit.
- **A "graph collection" type?** My lean is no new kind. "Graph" would be a
  CAPABILITY of any collection whose records state typed links:
  - Wikidata's statements;
  - Normattiva's `eli:amends`;
  - PubMed's citations;
  - gutenberg-data's claims.

  The capability gets an INDEX-ONLY graph, rebuilt from the records as
  names are (05 §5.1), kept as derived data under `LOUISE_CACHE_DIR`
  (invariant 6). Pros: no new Codex or SHARD bytes, and every graph-shaped
  collection gains the leg. Cons: Wikidata's statements make a large derived
  index on the fast drive.

  THE STANDARD ALTERNATIVE: an embedded graph database (Kùzu, DuckDB-PGQ),
  or SPARQL over the truthy RDF. That is a new dependency, worth it once
  questions need more than two hops.

## 6. Wikidata beside Wikipedia: the right use, and the queries that show it (2026-12-13)

The operator asked:
1. Is this the right way to use a step-sister like Wikidata?
2. Do some queries show what a data sister adds (the timeline of a
   government, a person, a city)?

**1. Partly.** In the spec, Wikidata is not a step-sister. A step-sister is
made from her source's corpus (02 §2.7). Wikidata has its own origin, and it
meets Wikipedia by key: the QID in Wikipedia's own page_props. Treating the
two as one entity at search time is right. What runs 1 and 2 measured is the
weak use: Wikidata as a second TEXT list about the same entity. Its text
mostly echoes the article, so summing its votes adds noise:

| arm | MRR@10 |
|---|---:|
| A, fold | 0.667 |
| B, entity RRF | 0.543 |
| R, reranked lists RRF | 0.608 |
| C, a one-hop graph vote | 0.303 |

Its strength is structure: typed, dated statements. Two uses fit the
spec as it stands:
- **Facts by key**, pinned beside the article's hit. Invariant 4 already
  rules that a key lookup never ranks.
- **A structured leg** for questions that a similarity list cannot answer:
  sets, orders and dates. It is presented as its own list, because 05
  §5.1 keeps lists that answer different questions apart. It is not a
  vote in the RRF.

**2. Yes.** The queries that show it are questions whose answer is put
together from dated statements across many entities:
- **A government or an office:** P39 position held, with its P580/P582
  qualifiers; P1365/P1366 replaces / replaced by; the office's own P1308
  officeholder. For example, "the governors of Delaware 1945–1975, in
  order". Boggs (Q887153) was governor from 1953 to 1960 and then senator.
- **A person:** P569/P570; P69, P108 and P26, each with start and end
  dates; P39; P166 with P585.
- **A city:** P6 head of government with dates; P1082 population with P585,
  a series; P131 located in, with dates (administrative changes); P571.
- **Filtered sets:** "governors of Delaware who later sat in the Senate".

What the held record gives today: the text keeps a history section with up
to 10 dated statements per property, the most recent first (textify.py
`HISTORY_PER_PROPERTY`). The record itself keeps them all (invariant 11).

What is missing is a **reverse link**. "Every holder of office X" is a walk
INTO X (who has P39 = X), and only an index of incoming links answers it.
That is §5's graph capability, held as an index only under
LOUISE_CACHE_DIR.

**The coarse test** (`tools/measure/kin_timeline.py`, `kin_timeline.json`; built 2026-12-13, running on the node):
- **Queries:** about 10 timelines: 3 offices, 4 people and 3 cities.
- **Gold:** Wikipedia's own list articles and lead sections. The gold is
  NOT taken from Wikidata, which would make the test circular.
- **Arm A:** today's search. Measure the share of the gold's (name, years)
  rows that reach the top-k passages an answer is built from.
- **Arm G:** a statement walk from the entity the query names (P39 with
  its qualifiers, P1308, P1365/P1366), then each holder's article.
- **Measured:** row recall, and order correctness (Kendall τ).

**The Boggs/Boogs typo (2026-12-13, München).** Q887153's en/tr/ast labels
read "J. Caleb Boogs". The operator fixed it on Wikidata (rev 2581991990);
the held record keeps it until the next dump.
- **Setup:** two name queries. Capture e002e7d, deployed 894f582, file
  /root/measure/kin/e002e7d/out/boogs.jsonl. "Boogs" stands in for the
  fixed label.
- **Result:** the target is first in every arm (A, B, R, C) for both
  spellings. Wikidata's text leg ranks it first either way: its aliases and
  its enwiki sitelink carry "Boggs".
- **The only difference:** "Boggs" also hits Wikipedia's catalogue leg at
  rank 1.
- **Cost of the typo:** none measurable.
- **A side finding:** neither list's vector leg ranked the target in its
  top 50 for a bare name. Names are found by the text and catalogue legs,
  not by the encoders.

**The gold step found a Wikipedia defect (2026-12-13, München, 9c365d3).**
- **What it found:** all 10 list articles are held as archive-layer rows:
  wikivec's prose, 0 tables, 0–5 of each list's holders' years. The
  Biden and Merkel articles hold 3/3 of their years.
- **Why:** discovery skips the dump page of every article the archive
  covers.
- **What it means for the test:** arm A runs on a Wikipedia whose list
  tables are not held. The gold runs with `--lists-unchecked`: rows the
  held list cannot confirm are kept, `checked: false`, their reason
  recorded. They were hand-written from the live list articles; the holders'
  QIDs still resolve from the held articles.
- **The finding and the choice it needs:** STATUS 2026-12-13.

### 6a. Timeline results, run 1 (2026-12-13, München, 0e72efa/b8e1af2)

Setup: app 584a5f6, k 20, reranker louise-rerank-nemotron-1b f16. 73 gold
rows over 10 timelines; jsonl at `/root/measure/kin/0e72efa/out/timeline.jsonl`.
"Dated" means the holder's name and start year appear in one passage.

| | A, all passages | A, Wikipedia's 10 | A, Wikidata's 10 | G, walk | A∪G |
|---|---:|---:|---:|---:|---:|
| office (43) | 0.97 | 0.60 | 0.97 | 0.60 | 0.97 |
| city (24) | 0.90 | 0.77 | 0.80 | 1.00 | 1.00 |
| person (6) | 1.00 | 0.50 | 1.00 | 1.00 | 1.00 |
| all (73) | 0.96 | 0.63 | 0.93 | 0.80 | 0.99 |

- **The data sister already pays, as text.** Today's search finds
  timelines mostly in Wikidata's own passages (0.93), whose text renders
  dated statements (the history section). Wikipedia's passages give 0.63,
  without the list tables it does not hold (STATUS 2026-12-13). Contrast
  §4: for a known-item question, Wikidata's text votes hurt.
- **The walk is complete where it starts from the right item:** 1.00 on 8
  of 10 timelines, with 5 rows outside the gold. It got 0 on Delaware's
  governors and Germany's chancellors, where Wikipedia's article maps to
  another item than the holders' P39 name:
  - Q887210, the list article, against Q20801656 "Governor of Delaware";
  - Q56022 against Q4970706 "Federal Chancellor of Germany".
  Run 2 widens the anchor by outgoing statements only:
  - the list's P360 qualifiers;
  - a seed-held position whose P279/P361/P460/P31 names the anchor.
- **Not measured:** whether an answer rebuilds the ordered timeline from
  20 passages. The walk returns it as a table; the passages need the model
  to assemble it.

### 6b. Timeline results, run 2 (2026-12-13, München, fb18f09)

Arm A is unchanged. The walk now widens the anchor (§6a).

| | A, all | A, Wikipedia's | A, Wikidata's | G, walk | A∪G | G's extra rows |
|---|---:|---:|---:|---:|---:|---:|
| office (43) | 0.97 | 0.60 | 0.97 | 1.00 | 1.00 | 4 |
| city (24) | 0.90 | 0.77 | 0.80 | 1.00 | 1.00 | 2 |
| person (6) | 1.00 | 0.50 | 1.00 | 1.00 | 1.00 | 0 |
| all (73) | 0.96 | 0.63 | 0.93 | **1.00** | 1.00 | 6 |

- **The walk now reaches every gold row, with its start year.** Delaware
  via Q20801656, the list's P360; Germany via Q4970706, a seed-held
  position whose P279 names Q56022.
- **It returns more than the window:** Delaware's 77 rows are every
  governor. 6 rows in the windows are outside the gold (acting holders,
  second terms).
- **The walk depends on today's hits** for the seeds in two of ten
  queries. A product leg would need entity linking from the question to
  the office.
- **Times:** 13–44 s per query, search and walk. They overlapped another
  pass, so the walk's own cost is not measured.

**The reading.** For timelines, the data sister pays twice:
- as text, inside today's search (0.93 of 0.96);
- as structure, where a walk of its dated statements gives the complete,
  ordered table (1.00).

Wikipedia's passages alone give 0.63. They lack the tables
(STATUS 2026-12-13).

Still unmeasured is the answer itself: whether the model rebuilds the
ordered timeline from 20 passages as well as from the walk's table. That
is the step to run if a structured leg is to be designed.
