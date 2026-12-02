# gutenberg-data: what already exists, for English and Italian

*2026-12-02. The operator: "are we reinventing the wheel? Is there anything
already available in this respect?", then "Check deeper what's available for
English and Italian". This note is the survey for each step of the pilot
(tools/measure/gutenberg_data_pilot.py), and what to adopt. Verified by web
search on 2026-12-02. Where a fact could not be verified, the line says so.*

## The verdict in one table

| Pilot step | What we built | What exists | Verdict |
|---|---|---|---|
| Mentions → Wikidata items | hybrid candidates (by name, dense) + an LLM pick; candidates reordered by period | EN: ReFinED, BLINK, GENRE, ReLiK. Multilingual incl. IT: **mGENRE**. Historical IT: **DELICATE**, with the **ENEIDE** and **MHERCL-ITA** benchmarks | Our shape is the standard one. DELICATE's temporal plausibility plus type consistency is our period reorder plus constraints: name it. **Measure our linker on ENEIDE / MHERCL-ITA** instead of only against our own runs |
| Statements → Wikidata properties | A: the model writes the property and Wikidata's constraints check it; B: a relation phrase → property search → pick | EN: REBEL, ReLiK. IT: **mREBEL** (RED^FM). LLM pipelines: **EDC** (extract, define, canonicalize); a TextGraphs 2024 two-step pipeline **filtering by Wikidata's relation constraints**; Wikontic (2025) | A is the constraint-filter pipeline; B is EDC's canonicalize step: name them. **Run mREBEL once on our 20 chunks** as an outside reference |
| Hedging and negation (flag 5a) | word lists in the sentence | EN: NegEx / **ConText** (medspaCy), CoNLL-2010 hedges. IT: **Fact-Ita Bank** (FBK): factuality plus a negation layer (cue, scope, focus); EVALITA 2016 **FactA**; an Italian NegEx (Udine 2022) | **Adopt ConText's algorithm** (decided A), its Italian triggers built and measured on Fact-Ita Bank's negation layer |
| "Does the sentence say this?" (5d) | a second LLM call per flagged statement | **NLI entailment**: mDeBERTa-v3 on XNLI + multilingual-NLI-26lang (Italian included; Italian macro F1 > 0.8 in one fact-checking study) | An option: a small encoder in place of, or ahead of, the LLM's second reading |
| Pronouns (2) | the previous chunk's items given with the passage | EN: **Maverick** (Sapienza, ACL 2024, research release). IT: no model found; CorefUD's 19 languages, Italian not confirmed | Keep ours; nothing Italian to adopt |
| Dates (WHEN, periods.py) | a regex for years, decades and centuries | **HeidelTime**: rule-based, TIMEX3-normalising, Italian resources (first at EVALITA 2014 EVENTI), Java + TreeTagger, last release ~2015–16 | An option: it reads "nel medesimo anno" and "il secolo XVI" properly. Its cost is a Java dependency |

## Each, in a few lines

**Entity linking.**
- **mGENRE** (De Cao et al., TACL 2022) generates entity names in 100+ languages, each a Wikidata id, trained on Wikipedia links, titles, redirects and Wikidata labels. A historical-text fine-tune (impresso) is on Hugging Face under AGPL v3+.
- **mReFinED** (Amazon, EMNLP Findings 2023) links to Wikidata in 9 languages; Italian is not among them.
- For historical Italian, **DELICATE** (2025) is LLM-free: a BERT encoder plus Wikidata context, choosing by temporal plausibility and entity-type consistency, and better than billion-parameter models on historical Italian.
- **ENEIDE** (LREC 2026; CC BY-NC-SA 4.0) has 2,111 documents and 8,000+ entities linked to Wikidata, NIL included, from Leopardi's Zibaldone and Aldo Moro Digitale.
- **MHERCL-ITA** is a gold test set from music periodicals, 1853–1943.

These are the yardsticks for our Italian linking.

**Relation extraction.**
- **mREBEL** (Babelscape; RED^FM, ACL 2023): human-filtered data in 7 languages including Italian, 32 relation types; a silver set with 18 languages and 400 types. Licence CC BY-NC-SA 4.0: a reference to compare against, never kept.
- A 2024 study of Italian TEI editions found REBEL to be the only Wikidata-property RE model available for Italian, and compared ChatGPT with it.
- **ReLiK** (Findings ACL 2024) does linking and relations jointly and fast; its published models look English-only (not confirmed).
- **EDC** is the LLM framework that EMERGE (2025) uses as its baseline. The TextGraphs 2024 pipeline links LLM triples to Wikidata and keeps only those that pass Wikidata's relation constraints, which is our A.

**Negation and factuality.**
- ConText takes NegEx's trigger lists and gives a trigger a scope: the rest of the sentence, cut at a termination trigger; pseudo-triggers never count. medspaCy keeps the rules in an editable JSON file. Both were built on clinical text.
- For Italian, FBK's **Fact-Ita Bank** (169 news stories) carries certainty, time and polarity per event (EVALITA 2016 FactA), plus a negation layer of cue, scope and focus (Altuna, Minard, Speranza). No trained Italian model was found.

**Entailment.** The mDeBERTa-v3 NLI model (XNLI plus multilingual-NLI-26lang, 100+ languages) has been used to score factual consistency, including in Italian. NLI models are reported weak at contradictions. MiniCheck and AlignScore (English) were not checked.

**Coreference.** Maverick is the English state of the art on an academic budget. No Italian coreference model was found.

**Dates.** HeidelTime normalises dates in 13 languages, Italian included (EVALITA 2014 EVENTI, first place). Tint (FBK) is said to wrap it for Italian (not verified).

## What adopting would take

- ConText: the algorithm in Python, about 100 lines, no dependency; triggers for it and en. Fact-Ita Bank's negation layer gives the Italian triggers their measurement.
- Benchmarks: ENEIDE and MHERCL-ITA held as evaluation data (non-commercial), and the linker run on them. That measures our Italian linking for the first time against a standard.
- mREBEL: one run on the same 20 chunks, under RAGE (invariant 7: the app imports no torch), its triples compared with ours.
- NLI for 5d: a small encoder served like the other models, scoring entailment; the LLM's second reading kept for what it leaves unsure.
- HeidelTime: a Java service, or Tint, called over HTTP in place of `periods.years_in`.

## Sources

- RED^FM / mREBEL: https://aclanthology.org/2023.acl-long.237 · https://huggingface.co/Babelscape/mrebel-base
- ReLiK: https://aclanthology.org/2024.findings-acl.839
- mGENRE: https://aclanthology.org/2022.tacl-1.16.pdf · https://huggingface.co/impresso-project/nel-mgenre-multilingual
- mReFinED: https://aclanthology.org/2023.findings-emnlp.1007/ · https://github.com/mrpeerat/mReFinED
- DELICATE: https://arxiv.org/html/2511.10404 · ENEIDE: https://aclanthology.org/2026.lrec-1.566/
- Italian TEI and REBEL: https://www.frontiersin.org/journals/computer-science/articles/10.3389/fcomp.2024.1472512/full
- EMERGE / EDC: https://arxiv.org/html/2507.03617v1 · two-step pipeline with constraints: https://aclanthology.org/2024.textgraphs-1.5.pdf
- ConText: https://pmc.ncbi.nlm.nih.gov/articles/PMC2757457 · medspaCy's ConText in use: https://arxiv.org/pdf/2209.00470 · Italian NegEx: https://air.uniud.it/bitstream/11390/1229606/1/IRCDL22___negation_ade.pdf
- FactA: https://aclanthology.org/2016.evalita-1.7/ · Fact-Ita Bank: https://nlplab.fbk.eu/tools-and-resources/lexical-resources-and-corpora/fact-ita-bank
- NLI for factual consistency: https://arxiv.org/pdf/2510.22395 · https://arxiv.org/pdf/2502.15419
- Maverick: https://aclanthology.org/2024.acl-long.722/
- HeidelTime: https://github.com/HeidelTime/heideltime · https://dl.acm.org/doi/pdf/10.1145/2540989
