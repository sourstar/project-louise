# The fields a collection must carry, and the ones its kind should

*Architecture, 2026-12-12. A proposal: nothing below is built. The operator,
verbatim: "Design note: 1. Identify mandatory fields for any kind of
collection or annotation, for any kind of step-sister (like reliability index
and author tag), and for any kind of annotation, so to make the base template
compliant. 2. On top of point 1, identity recommended fields per
collection/annitation type (i.e. legal collections have search requirements
that book collections do not have, and vice versa). These fields are not
mandatory per se, but highly recommend to make the collection suitable. Come
back to me with a report before implementing anything."*

It extends [`collection-template.md`](collection-template.md) (the layers)
and [`compliance-check.md`](compliance-check.md) (the checks). The inventory
behind it was read from `app/plugins/*/source.py` and the ask path on
2026-12-12.

## 0. The finding

- **The format already requires every KEY.** A Codex has about forty
  required keys (09 §9.3) and a record line has 13 to 15 (09 §9.5); a missing
  key is refused at build.
- **It does not require the VALUES.** `lang "und"`, `title ""`,
  `creators []`, `date null`, `subjects []` and `keys []` all build. Nothing
  tells the origin's silence from the parser's omission. A collection can be
  valid by the format and nearly unsearchable.
- **So "compliant" needs four things the template lacks** (§1.2–§1.5, §2):
  - a FIELD MAP per plugin;
  - every key namespace registered;
  - what the licence requires shown on every hit;
  - the machine-made rule's two fields (author, R) on every derived record.
- **Three defects were found while writing** (§4). They are fixed before the
  rest proceeds.

## 1. Mandatory for every collection

### 1.1 What the format already requires (enforced)

| Group | Fields | Enforced by |
|---|---|---|
| Identity | Codex `kind`, `version`, `plugin`, `parser`, `cleaning_version`, `protocol_version`, `record_line` | Codex validation (`app/hold/codex.py`) |
| For people | `descriptive.title` (one line), `descriptive.summary` (not empty) | validation |
| Whom it is owed to | `credits`, never empty, derived at creation | validation |
| Terms | `license.class`, `terms_sha256` (yellow and red), acknowledgement before use | validation + invariant 9 tests |
| Travel | `privacy`, `erasure`, `publication`, `embedding`, `succession`, `content` | validation |
| Origin | `origin.spec`, `form` (with "THE ORIGIN FORM, and why" beside the plugin), `unit`, `clock`, `cutoff_rule`, `jurisdiction` (legal) | validation + tests/test_invariant_11_origin_form.py |
| Shape | `layers`, `slicing`, `space`, `work`, `modality`, `facets` (may be `[]`), `validation`, `update` | validation |
| Record | `uid`, `native_id`, `lang`, `title`, `creators`, `date`, `subjects`, `keys`, `sections`, `extra`, `origin`, `content_hash`, `origin_hash`; `figures` at line 2, `origin_gaps` at line 3 | the line writer (`app/pack/records.py`); `origin_hash` refused at build |
| Legal record | `extra.in_force` (09 §9.5) | review |

### 1.2 The field map: a value where the origin states one

The rule is invariant 11 ("we cannot hold less than the origin gave us"),
made testable. **Every §9.5 top-level field is filled from the origin field
the map names, or the map says the origin states none.**

- The map is a declaration in the plugin's source module, beside "THE ORIGIN
  FORM, and why". For the Met it would read:
  - `title` ← `title`; `creators` ← `constituents[].name`; `date` ←
    `objectBeginDate`; `subjects` ← `tags[].term`;
  - `lang`: none (the API states no language);
  - `keys`: none today;
  - `extra`: `EXTRA_KEYS`.
- **A test** (one per registered plugin, on its real fixtures):
  - a field mapped to an origin field is filled on at least one fixture
    record;
  - a field mapped to none is empty on every record;
  - every record's `extra` keys are in the declared set. NeuRIS already
    refuses a key outside its set; the others drop empty values, which stays
    allowed.
- **A build check, `fields`** (`hold check --build`):
  - it gives each field's fill rate per part;
  - it fails when a mapped field is empty on every record of a part (a parser
    regression);
  - it says the rate otherwise.
- **Cost:** no Codex key, no wire change, nothing re-created.
- **Standard, not reinvented:** the map is a metadata crosswalk. §9.5's
  top-level fields are Dublin Core's core elements (title, creator, date,
  subject, language, identifier). Each kind's recommended set in §3 is its
  domain standard's minimum. Writing the map as a crosswalk to Dublin Core
  terms would pay once a peer outside Louise reads our records.

### 1.3 Keys: every namespace registered, every list sorted

05 §5.2 already says it: "a plugin writes only registered ids into a record's
`keys` … a namespace is registered before any record uses it". Today:

- **Registered** (`app/refs/*.py`): `eli`, `celex`, `legi`, `jorf`, `nor`,
  `jurabk`, `urn`, `akn`, `wikidata`.
- **Written but registered nowhere:**
  - `mesh:` (PubMed);
  - `wikipedia:` (embedded);
  - `py:`, `git-commit:`, `git-tag:` (git). Their forms are fixed by 09 §9.5;
    only a registration is missing.
- **Proposal:**
  - one registry of namespaces, each with its owner and its form;
  - a test that refuses a fixture key whose namespace is not registered, or a
    `keys` list that is not sorted by bytes.
  - Registering changes no byte of any record.

### 1.4 What the licence requires, on every hit

**Where a licence makes attribution a condition, the fields it names are
shown on every hit and every picture.**

- The plugin declares them (the Louvre: `extra.modified`, the picture's credit
  and the notice's permalink). The hit and the picture view show them.
- Today only the Codex `credits` reach a hit (`app/ask/credits.py`). The Louvre
  case is D2 (§4).

### 1.5 Record line 3 for every new collection made from a source

- **Line 3** carries `origin_gaps`, so a part the origin did not give is said
  rather than silent. It costs nothing where the origin gives whole records
  (`[]`).
- **Template layer 3** already routes gaps through `app/rage/degraded.py`.
  Making line 3 the creation default writes that down. Held collections keep
  their line.
- My call, as Architecture.

## 2. Mandatory for machine-made content

These are the CLAUDE.md rule of 2026-12-12 and 02 §2.10. The author is named
on the content, and its R is measured by a campaign, never set by hand.

| Kind | Its author | Its R | State |
|---|---|---|---|
| Step-sister | Codex `step_of.method`: the weights, the label, every prompt (edbe17f2) | Codex `reliability` (version 14) | author enforced at create; R written by `refit`, optional today |
| Step-sister, per record | `extra.method` (step-sister-authors-amendment.md §2) | the same index, keyed on the tag | drafted, **not built** (#141) |
| Annotations claim | `claim.method`; its key is `claim_author` (a model's weights and prompts; a matcher's id and version) | Codex `reliability` | author enforced (tests/test_reliability_rule.py); R at version 14 **refused until built** |
| Source or person's claim | `wikidata`, `human` | 1.0 by rule | built |
| Node-made, outside any collection | book summaries (`app/ask/summarize.py`); historical markers' 0.8/0.9 | none | **non-compliant**: the audit in reliability-index.md §10, build order there |

Two more mandatory fields follow from R:

- **A stratum names fields the source record fills.** A campaign split by
  department needs `department` filled (§1.2's map). An entry naming a field
  the map says is empty is refused.
- **`confidence` is the maker's own figure.** It stays in the claim's bytes,
  is not R, and no page shows it (09 §9.5, amended today).

**Q1 below:** when R becomes mandatory for a derived work.

## 3. Recommended, by kind

"Recommended" means:

- the `fields` check says **advice**, never fail;
- a new collection's design note lists, under "Template departures", each
  recommended field it does not take, and why.

Every field below comes from the collection's own corpus or is absent (the
fundamental rule). Nothing is looked up elsewhere.

### 3.1 Law, statutes (Normattiva, legi, NeuRIS, EUR-Lex)

The reader asks for "the law in force on a date", "article N of act X", and
"what amended this".

| Recommended | Why | Held |
|---|---|---|
| `profile.validity` (versions per Work, its start field, its Work field) | the date filter; one version per act per date | all four |
| `extra.in_force` | the "in force" filter and the label (09 §9.5 requires it) | all four |
| the act's own ids in `keys` (ELI by-id, URN, AKN, CELEX, LEGI/JORF, jurabk), owned by a reference source with act and version tables | a citation pins facts by key (05 §5.2) | all four |
| relations `eli:amends`, `eli:repeals`, `eli:cites` between Works, plus closures | traversal on request, and the end of a validity | all four |
| facets: date range, document type, `in_force`; for the EU, sector, resource type and EuroVoc subjects | filters a lawyer uses | all four (EuroVoc for the EU only) |
| the chunk is the article; the title is "act — article" | retrieval at article grain | all four |
| `creators`: the issuing body, where the origin names it | "acts of the Ministry of X" | empty in Normattiva, legi and NeuRIS; to check whether their origins state it |
| the scope stated on the card (`descriptive.summary`) | legal-collection-template.md lesson 12 | review |

Standard: ELI (already used) and FRBR's Work and Expression.

### 3.2 Case law (none held)

- **Recommended:**
  - the ECLI in `keys` (a namespace `ecli` to register);
  - the court in `creators`;
  - the decision date in `date`;
  - the case number in `extra`;
  - the acts cited, as `eli:cites`;
  - facets: court, date, and type of decision where the origin states it.
- **Nearest template:** legal-collection-template.md.

### 3.3 Books (Gutenberg, Wikisource)

The reader asks for "books by X", "in Latin", "the first edition", and "the
same work in English".

| Recommended | Why | Held |
|---|---|---|
| `creators`, with each creator's identifiers and dates in `extra` | the catalogue leg reads `creators`; works need them | Gutenberg (`creators_detail`); Wikisource from its header |
| `date` = this edition's date; a first-publication statement only where the corpus states one (MARC 520, a header) | `first_published`, the historical reading | Gutenberg (`publication_year_fields`) |
| subjects under a named authority (LCSH); the classification (LCC) as a tree facet of its own | filters by topic and by shelf | Gutenberg mixes LCSH and LCC in `subjects`: LCC tree **missing** |
| the book's own id in `keys` (`gutenberg:N`, a namespace to register); ISBN, LCCN or OCLC where the MARC states them | identifier lookup; joins with annotations | Gutenberg `keys []` (the id is used in relations only); Wikisource `wikidata:Q` |
| editions linked (`bf:otherEdition`); same-work and translation-of as annotations | the works step | Gutenberg |
| `lang` per record; an older stage as a `language-stage` claim | language choice, historical reading | both |
| plates at record line 2 or 3 | pictures | `gutenberg-plates` |

Standard: BIBFRAME (already used for `bf:otherEdition`), MARC, and LCSH/LCC.

### 3.4 Encyclopedias (Wikipedia)

| Recommended | Why | Held |
|---|---|---|
| the article's Wikidata item in `keys` | identifier lookup; joins to Wikidata and to annotations | **missing**: the dump states it, kept in `extra.wikidata` only |
| categories as `subjects`, a flat facet | topic filter | dump layer yes; archive layer `[]` |
| `lang` and its slices | language choice | yes |

### 3.5 Knowledge bases (Wikidata)

- **Recommended:**
  - labels and aliases for name lookup (held);
  - "instance of" as a facet. The value is nested in `extra`, and a facet over
    a nested value is not in 05 §5.7 today: an amendment if wanted.
- **Not recommended but required:** a `keys` list sorted by bytes. Its
  absence is D1.

### 3.6 Scientific articles (PubMed)

| Recommended | Why | Held |
|---|---|---|
| the article's own ids in `keys`: `pmid:`, `doi:`, `pmc:` (05 §5.2's own example is `pmid:`) | identifier lookup, citation pins | **missing**: in `extra` only; `keys` holds MeSH ids |
| MeSH as a tree facet under its authority | the topic filter | yes |
| publication type and journal as flat facets | "reviews in journal X" | in `extra`, not declared as facets |
| creators with ORCID and affiliation in `extra` | author disambiguation | yes |
| `pubmed:cites` relations | traversal | yes |

Standard: MEDLINE/JATS and MeSH.

### 3.7 Museum objects (the Met, the Louvre)

The reader asks for "works by X", "from the 16th century", "in department Y",
and "show me the picture".

| Recommended | Why | Held |
|---|---|---|
| figures at record line 3; `not-admitted` gaps; renditions and read slices | pictures; withheld ones said | both |
| `date` and a range facet over the object's begin AND end year | "1500–1550" admits an object dated 1520–1530 | Met reads the begin year only |
| facets: classification, department, culture, medium, location | the visitor's filters | Met: classification, culture, department, public domain; Louvre: collection, location, owner |
| the creator's role and identifiers (ULAN, Wikidata) where the origin states them | disambiguation | Met states them, kept in `extra` |
| the object's own ids in `keys`: the museum's ark or inventory number, the Wikidata item the origin states | identifier lookup; joins | **missing** in both (`keys []`) |
| credit line and rights shown on the hit | the licence (mandatory where it is a condition, §1.4) | Louvre: D2 |
| the fields a step-sister's strata name, filled | R per department or classification | yes |

Standard: LIDO and CDWA Lite (object type, title, creator, earliest and
latest date, materials, current location, ID number), with Getty
ULAN and AAT.

### 3.8 Source code (git)

- Its fields are fixed by 09 §9.5 and 06 §6.8.
- Recommended: nothing more.
- Required: its three namespaces registered (§1.3).

### 3.9 Deposit collections

- A person's files. They are 1.0 by rule (written by a person).
- The title comes from the file; nothing more is recommended.

### 3.10 Step-sisters (descriptions of another collection's figures)

- `extra.source.slice`, so her parts and her strata follow her source's
  slices.
- An attribution check (`check`) where the source record states a maker and a
  date: it compares the text's maker and date with the record's.
- Strata chosen among the source's declared facets.

### 3.11 Annotations, by claim type

| Claim | Mandatory (09 §9.5, held) | Recommended |
|---|---|---|
| `same-work`, `translation-of` | both languages; `evidence` | `evidence` names what matched (titles, ids), so a reviewer can redo it |
| `mention` | offsets, surface, entity id | R strata by language and by entity type |
| `relation` | property id, evidence chunk | the span within the chunk (start, end), so the reader sees the sentence: **not in the claim today** (an amendment) |
| `community` | at least two members, the summary | the summary is machine text: the method is one chain, scored end to end (09 §9.3); R strata by level |
| `language-stage` | the stage's id | a campaign for `historical-markers` (its 0.8/0.9 are hand-set) |

## 4. Defects found while writing

Each is fixed before the next step, once the report is approved.

- **D1. Wikidata writes `keys` unsorted.**
  - 09 §9.5 says "sorted by bytes". The plugin writes its own id first, then
    its P31/P279 targets in statement order (`app/plugins/wikidata/source.py`
    527–534), and the line writer does not sort (`app/pack/records.py`).
  - Every other plugin with several keys sorts them.
  - No reader depends on the order: the keys filter does not read `keys` (D3),
    and validity reads legal keys only.
  - **Chosen: B, rewrite now** (operator, 2026-12-12, "B"; option A, amend
    09 §9.5 for Wikidata's parser 3, was the recommendation and is not
    taken). Built on branch `wikidata-keys-sorted`:
    - Wikidata parser 4 writes `keys` sorted by bytes; parser 3 is kept, so
      the live collection parses and updates as before until re-created.
    - `keys` is outside `content_hash` (09 §9.5: title and sections only), so
      no chunk, vector, `records_root` or claim pin moves. The re-creation is
      `hold records carry` (taught to sort `keys` in the line's bytes, as it
      rewrites `origin`), `dev carry --rebuilt` for the vectors, and the
      annotations collections that target Wikidata created again against the
      new collection_id. Runbook: [wikidata-keys-sorted.md](wikidata-keys-sorted.md).
    - A writer guard stops a build at the image's parser on any line whose
      `keys` are not sorted, for every plugin; a kept older parser is exempt.
- **D2. The Louvre's licence attribution is shown nowhere.**
  - The terms require "Musée du Louvre" and each notice's date of last update
    (`extra.modified`). Each picture also requires its credit and the notice's
    permalink (docs/notes/louvre.md §2).
  - No hit or picture view reads them.
  - The Louvre is still being fetched and is served by no page, so nothing has
    been shown in breach.
  - **Fix:** §1.4, before the Louvre is served.
- **D3. A record's own `keys` never reach the `keys` filter.**
  - The filter table (`doc_keys`) holds only the ids that a document's TEXT
    mentions (`app/engines/entities.py`; its docstring says `CanonicalDoc.keys` is
    unused).
  - So filtering on an act's CELEX admits the documents that cite it, and the
    act itself only when its own title happens to resolve to it.
  - 05 §5.2 calls it "a filter on `keys`".
  - **Fix:** the fts stage writes the record's `keys` into `doc_keys` beside
    the mentions. The table is local derived state, so no record changes.

## 5. Decisions

**Q1. When R becomes mandatory for a derived work.** R is the measured error
rate of the work's author (model and prompts). The campaign needs the work's
outputs, so a new author always exists for a while without one.

| | Pros | Cons |
|---|---|---|
| **A. Before it is shown to readers or shared**: admins see "not measured" while the campaign runs | no reader ever reads unmeasured machine text; matches "derived by some profiling and not just guessed" | a new describer is useful only after its campaign |
| B. As today: shown with "not measured" | nothing waits | readers read unmeasured text, labelled |
| C. At creation | the strictest | impossible for a new author; possible only when the index is carried (the Louvre from the Met) |

Recommended: **A**. If the operator says nothing, A is built.

**Q2. How held collections take the recommended ids** (the Met's Wikidata
items, PubMed's PMID and DOI, Wikipedia's QID, Gutenberg's number). Every one
of them is already held in `extra`; only the lookup by identifier is missing.

| | Pros | Cons |
|---|---|---|
| **A. At index time**: the plugin names which of the record's own fields hold ids, and the fts stage writes them into `doc_keys` with D3's fix | no record changes, nothing re-created (RULE 1); live after one re-index | the ids are in the filter, not in the record's `keys`; two places to read |
| B. In the record's `keys`: a parser bump and a re-creation each | one place, as 09 §9.5 means | rebuilds four collections' records (Wikipedia and PubMed are among the largest) for ids already held |
| C. New collections only | no work now | held collections stay without identifier lookup |

Recommended: **A** now for the held collections, and B (ids in `keys`) from
the start for every new collection. If the operator says nothing, A is built.

## 6. Build order, once approved

1. D1, D2, D3 (the defects first).
2. The namespace registry and its test (§1.3).
3. The field map in every plugin, its test, and the `fields` check (§1.2,
   §3's advice).
4. The attribution declaration and its display (§1.4).
5. Q1's gate on showing a derived work.
6. Q2's index-time ids.
7. Record line 3 as the creation default (§1.5).
8. The reliability build already queued (reliability-index.md §10): annotations
   at version 14, R on the page, the campaigns, the summaries' author.
