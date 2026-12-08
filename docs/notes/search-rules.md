# The search rule: how a question aggregates and weights across collections

*Design note. Operator, 2026-12-07: "there is another entity to define, an
entity that rules how a query aggregates and weights the entries. Now we are
setting a default aggregation, but a peer can use their own search rules.
This is the 'lost' entity I had theorized but I couldn't find anymore." The
operator also asked to check what already exists for writing the steps of
a cross-collection search as a script. NOTHING IS BUILT until the operator
chooses (§6).*

## 1. The entity, and why it was lost

Today how a question becomes an ordered page is decided in four places:

- 05 §5.2's plan: resolve → expand → plan → execute → fuse → rerank;
- §5.6's merge: calibrated relevance where every list has a calibration,
  RRF otherwise;
- invariant 4's approved defaults: the catalogue's first record takes
  position 1, and Quality's word replacement;
- since today, the reliability fold (reliability-index.md §7).

Each of these is code. Two peers can't say which rule ranked an answer, and
a peer cannot keep its own.

Invariant 4 already names the entity without giving it a home. "A point of
view (a political lens, say) is the reader's choice only, never a default,
and the page says it is applied." A lens, a default aggregation and a
peer's own rule are all the same kind of thing: a SEARCH RULE.

**A search rule** says, for one question:

- which collections, slices and languages are asked, and with which legs;
- how each collection's lists are fused, and how the collections' lists
  are merged;
- which weights reorder the result, each from a named source;
- how the page is presented: facts pinned, one hit per work, the fold.

It holds no data and moves no record. It is applied at ask time only,
where the collections meet (CLAUDE.md, "Collections meet at ASK time only").

## 2. What already exists (searched 2026-12-07)

| prior art | what it is | pros | cons |
|---|---|---|---|
| Elasticsearch **retrievers** | a JSON TREE of retrievers: `standard`, `knn`, `rrf` (RRF over child retrievers), `linear` (weighted, normalised sum), `text_similarity_reranker` (a cross-encoder over a child) — fully composable | declarative JSON; a tree is exactly fuse-then-rerank; filters propagate to children | tied to Elasticsearch's query DSL; one cluster, not peers |
| OpenSearch **search pipelines** | named, stored pipelines of request and response processors; `normalization-processor` (min_max, l2, z_score; arithmetic, geometric or harmonic mean with weights), `score-ranker-processor` (`rrf`, rank_constant 60) | a rule stored by NAME and applied per request: the closest to "a peer's own rule" | one cluster; its score normalisation is per result set (unstable), which invariant 4 (5) forbids for us |
| Vespa **rank profiles** | profiles with phases (first, second, global); ranking expressions incl. `reciprocal_rank_fusion(...)`, `normalize_linear(...)`; a profile `inherits` another | INHERITANCE is "a peer's rule = the default with changes"; a mature expression language | a whole expression language to implement; a formula can hide a weight from invariant 4's checks |
| **PyTerrier** (Macdonald & Tonellotto, 2020) | the academic standard for DECLARATIVE IR pipelines: a small operator algebra with relational semantics — `>>` then, `+` linear combination, `*` scale, `\|` union, `&` intersection, `%` rank cut-off, `**` feature union; `RRFusion(A, B)` | a tiny algebra that names every step of a search; proven in research | Python objects, no portable serialisation; running a peer's Python is unsafe |
| **Haystack** pipelines | a YAML DAG of components; `DocumentJoiner` join modes concatenate, merge, reciprocal_rank_fusion, distribution_based_rank_fusion, with weights | serialisable to YAML | the components are code classes; same safety problem |
| **ranx** (Bassani) | a fusion library: one `fuse(runs, method=…)` over ~25 named, published methods (rrf, combsum, combmnz, …) and `optimize_fusion`, which tunes a method on a judged query set | NAMED methods with fixed definitions; its tuner is invariant 4 (3)'s "measured on the judged query set" (our tools/measure/fusion_calibration.py) | a library, not a rule format |
| **SRU / CQL** (Library of Congress; OASIS standard 2013) | the libraries' standard for FEDERATED search: one query language over many catalogues, with context sets | a real standard for asking many collections | it says WHAT to find, not how the answers aggregate or weigh |

**The finding.** Nothing ready-made is a portable, signed, safe rule for
aggregating ranked lists across collections held by different peers.

- The SHAPE exists: the retriever tree of Elasticsearch and the named
  pipeline of OpenSearch.
- The fusion VOCABULARY exists: ranx's named methods, which carry their
  published definitions.
- Rule INHERITANCE exists: Vespa's `inherits`.
- None of them is meant to travel between peers who do not trust each
  other's code.

## 3. The proposal (option A of §6)

A search rule is a small JSON document: a tree of named operators from a
CLOSED vocabulary, with no code in it.

- Its shape is the retriever tree.
- Its fusion operators carry ranx's method names, and the method
  definitions are fixed in 05.
- It may `extend` another rule, as a Vespa profile inherits, overriding
  only what it names.
- Invariant 4 is its VALIDATOR. A rule that blends types, fuses a
  collection's legs other than by RRF, or carries a weight without a named
  source, a shown `moved_by` and a bound is refused when it is loaded, not
  at ask time.

```json
{"kind": "louise-search-rule", "version": 1, "name": "default", "extends": null,
 "ask":    {"collections": "held", "legs": ["text", "dense", "catalog"], "depth": 100},
 "fuse":   {"within": "rrf", "across": "calibrated-else-rrf", "k": 60},
 "rerank": {"depth": 50},
 "weights": [
   {"id": "catalog-first", "source": "approved-default", "moves": "position 1 only"}],
 "present": {"one_per_work": true, "facts": "pinned", "fold": "source-over-machine",
             "reliability": "shown"}}
```

A peer's own rule names only what it changes:

```json
{"kind": "louise-search-rule", "version": 1, "name": "law-first", "extends": "default",
 "ask": {"collections": {"kind": "legal"}},
 "weights": [{"id": "in-force", "source": "annotations:<collection_id>", "max_move": 5}]}
```

- **The default rule** is the platform's. It is measured on the judged
  query set and approved by the operator (invariant 4 (3)), and ships with
  the image.
- **A peer's own rules** are desired state: files in its config directory
  (invariant 10, tier 2), chosen per question in the command line or the
  API. The Ask page shows a rule's NAME and nothing else (RULE 2).
- **A rule may be shared** as a signed file, the way RAGE settings travel
  (09 §9.19): one file per signer, never binding.
- **Every answer names its rule** by digest, so the same question, data,
  annotations AND rule give the same order (invariant 4 (5)). The page says
  which rule applied whenever it is not the default.

## 4. What the vocabulary needs

The vocabulary needs exactly the steps 05 already defines, as operators.
Nothing new is needed to start:

- `ask`: the collections, by name, family, kind or slice; legs; depth.
- `fuse.within`: rrf only, by invariant 4.
- `fuse.across`: calibrated-else-rrf, or rrf.
- `rerank`: on or off, and its depth.
- `weights[]`: each with a named source (an annotations collection, a
  calibration, an approved default) and a bound.
- `filters`: only the reader's own (keys, date, language), since a filter
  removes.
- `present`: facts, one hit per work, the fold, reliability shown.

A new operator is a spec amendment, like a new claim type. That is the
price of a closed vocabulary, paid once per operator, and it keeps every
rule checkable.

## 5. What it costs

- **A loader and validator**: JSON schema plus invariant 4's checks, with
  tests that refuse each violation.
- **app/ask's existing steps**, read from the rule instead of from
  constants: the defaults become the default rule's values.
  - The first cut is byte-identical: the default rule reproduces today's
    order, and the judged set's numbers must not move.
- **The rule digest** in every answer and in the query log.
- **Sharing** (signed files) is a later step. It is not needed for a peer's
  own rules.

## 6. The choice

What it is: the format in which a search rule is written.

| | pros | cons |
|---|---|---|
| A. JSON tree of a closed vocabulary (retriever-tree shape, ranx method names, Vespa-style `extends`), validated by invariant 4 | safe, with no code from a peer; digest-able, signable, diffable; invariant 4 checked once at load | every new kind of step is a spec amendment |
| B. An expression language (Vespa-like ranking expressions) | any formula a peer can write | we build and maintain a parser and evaluator; a formula can hide a weight from invariant 4's checks |
| C. Scripts (PyTerrier or Haystack-style Python) | the most power; existing libraries | running a peer's code is unsafe; results are not reproducible across peers |
| D. Status quo: defaults in code, options as request parameters | nothing to build | the entity stays lost; no rule can be named, kept, shared or cited by an answer |

**Recommendation: A.** If the operator says nothing, this note stays a
note and nothing is built.

## Sources

- Elasticsearch retrievers: https://www.elastic.co/docs/reference/elasticsearch/rest-apis/retrievers
- OpenSearch normalization processor: https://docs.opensearch.org/latest/search-plugins/search-pipelines/normalization-processor/
  and RRF: https://docs.opensearch.org/latest/vector-search/ai-search/hybrid-search/rrf/
- Vespa phased ranking: https://docs.vespa.ai/en/phased-ranking.html
- PyTerrier, "Declarative Experimentation in Information Retrieval using
  PyTerrier": https://arxiv.org/abs/2007.14271; operators:
  https://github.com/terrier-org/pyterrier/blob/72745861bf28fc22106d9306be83c7ee1792834b/docs/operators.rst
- Haystack DocumentJoiner: https://docs.haystack.deepset.ai/docs/documentjoiner
- ranx fusion: https://amenra.github.io/ranx/fusion
- SRU/CQL: https://www.loc.gov/standards/sru/cql/ and
  https://docs.oasis-open.org/search-ws/searchRetrieve/v1.0/os/part5-cql/searchRetrieve-v1.0-os-part5-cql.html
