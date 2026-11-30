# A collection that documents a software project (proposal, 2026-11-29)

The operator, through the "Project documentation collection" session: one collection that documents a
software project read from GitHub — tags on every function, the comments of the source, the dependency
graph — so that Louise can be asked about Louise itself. No spec covers code today. This note answers
that session's questions a–g, as architecture's proposal. *Decided 2026-11-29* (operator: "I agree with all the points"): see the end.

**In one line:** a plain text collection whose plugin is `git`. Its records are the files and the symbols
of one repository at one commit. The graph is its relations. LLM-made tags are an annotations collection,
LLM-made summaries a step-sister. No new kind and no new modality is needed.

## a. Origin and fidelity

The origin is a git repository at a commit. The bulk is that commit's tree, a shallow clone or the
forge's tarball, taken whole first.

| | pros | cons |
|---|---|---|
| **`origin_hash` = BLAKE2b-128 of the file's bytes, as everywhere; git's blob id kept in `extra.git_blob`** *(recommended)* | no new hash in 09; a verifier checks with `git cat-file` through the blob id | two hashes per file |
| `origin_hash` = git's blob id | git verifies it natively | 09 fixes BLAKE2b-128; SHA-1 repositories; an amendment for one plugin |

- `origin` locates the unit: `<repo url>@<commit>:<path>`, with `#L<a>-L<b>` for a symbol.
- A snapshot is one commit. Git keeps its history, so superseded parts are kept, as invariant 11 asks
  where the origin keeps history.
- *Recommended:* a snapshot at most once a day, of the branch's head, or of a tag the operator names.
  *Pros:* parts keyed by path, so an unchanged file carries identical bytes into the next snapshot (RULE 1).
  *Cons:* questions answer from yesterday's code until the next snapshot.
- Not in a clone, so not in the corpus: GitHub's issues, pull requests and review threads. They are
  another origin, the forge's API, and become a collection of their own only if the operator asks.

## b. Record unit, layers, encoder

| | pros | cons |
|---|---|---|
| **one record per symbol (function, class, method) and one per file (its module text, or a whole Markdown / TOML / YAML file)** *(recommended)* | a hit names a function; tags and edges attach to a uid; "describe this interface" finds the one function | several records share one file's `origin_hash` — allowed, as members of one unit (`unit = "container-member"`) |
| one record per file, its symbols as sections | one record per origin unit | annotations and edges attach to the file, not to the function |

- A symbol's `native_id` is a FUNCTION of (path, qualified name), never a counter, as a step-sister's
  is (09 §9.5). It keeps its uid across commits while its body changes, so supersession works.
- **Layers, by extension, fixed at creation.**
  - *Code:* Python's own `ast` (stdlib, exact, no new dependency) for `.py`, which is 1,554 of the
    repository's files. *Standard alternative, written down:* tree-sitter, when a second language
    matters (the shell scripts, the templates' JS).
  - *Prose:* the existing chunker for Markdown (221 files, docs/ among them).
  - Comments and docstrings stay in the text they belong to, so they are fetched with their code.
- **Encoder: ONE.** One collection is one space, so a code encoder and a prose encoder would be two
  collections.
  - *Recommended:* the node's Qwen3-Embedding-4B, already on the card and trained on code retrieval.
    The questions are prose about code.
  - It is chosen by a judged query set of 30–50 questions about Louise, against Nemotron, before creation.
    *Superseded 2026-11-29:* the operator chose Nemotron (below).

## c. Tags per function

Agreed with the session.
- **Tags the source states are record fields:** decorators, the module path, `__all__`, type hints,
  docstring sections, the CLAUDE.md invariant a comment names. They go in `extra`.
- **LLM-made tags are claims: an annotations collection** with a `model` method, shown "by <model>".
  - *Why not a step-sister:* a tag is a short label ABOUT an existing record, joined by key at ask time,
    with no space of its own — exactly what annotations are (02 §2.10).
  - A step-sister is for model-made TEXT that is searched in its own space, as a picture's description is.
  - *Pros:* the code collection stays verifiable from git alone. *Cons:* a second collection to create
    and to cascade on each snapshot.

## d. The dependency graph

The graph is relations (09 §9.14), one edge line per statement the source makes, and **the peer indexes
edges in both directions** (05 §5.5). "Who calls X" is therefore X's inbound edges, with no new
mechanism.
- `code:imports`: from a file record to the module or symbol imported. This is exact.
- `code:calls`: from a symbol to the name AS WRITTEN at the call site. It is resolved to a uid only
  where the file's own imports make that deterministic, and is otherwise left as an unresolved
  canonical id (`py:<dotted.name>`), which §9.14 allows.
  - *Pros:* the edge is the source's own statement, not an inference.
  - *Cons:* a dynamic call (`getattr`, a callback) has no edge.
- `code:member-of`: a method's edge to its class, and a class's to its file.
- No standard vocabulary is named yet. CodeOntology exists; check it before naming, else the
  plugin's own `code:` prefix.
- *Pros:* deterministic from the corpus, so a record field it is not; it travels and verifies as any
  relation does. *Cons:* the plugin's own static analysis to write and test.

## e. Summaries

| | pros | cons |
|---|---|---|
| **ask-time: the chat model over the retrieved hits** *(recommended first)* | what Ask does today; always the current code; nothing to build | a "how does X work" question needs good hits — the graph's neighbours added to the context |
| pre-built: a step-sister, one summary per module | searchable as its own list; fast answers | a large-model pass per snapshot; its read gate (03 §3.2); stale between snapshots |

*Recommended:* ask-time first. A step-sister is added only if the judged questions show ask-time
answers are poor.

## f. Licence and sharing

The class is read from the repository's own LICENSE at the commit, kept byte-exact as `LICENSE-TERMS`.
- **Any OSI licence is YELLOW, not green.** Green is public domain and CC0 (04 §4.4); MIT, BSD,
  Apache and the GPLs all carry conditions. Louise's own repository is AGPL-3.0: yellow, so one
  acknowledgement before it is used.
- **No LICENSE file is RED:** all rights are reserved, the text never travels, and a reader shows
  the origin.
- **A PRIVATE repository is `never-share`** whatever its licence. Sharing it with peers would publish
  it, so it is held and asked, never shared — as a deposit is (02 §2.9).

## g. Plugin or modality

| | pros | cons |
|---|---|---|
| **a new plugin `git` in the existing kinds, modality `text`** *(recommended)* | no new axis; code IS text for the encoder and the reranker; every check, share and lock works as it does | an encoder trained mostly on prose may rank code worse — measured in b, not assumed |
| a new modality `code` (collection-classes.md §2.1) | an encoder or reranker never trained on code could be refused | an axis for one plugin, before any measurement shows text encoders fail on it |

## Open, for the operator

1. Which repository first: Louise's own (private, `never-share`) or a public one.
2. The snapshot cadence: a day, or each tag.
3. Whether the forge's issues and pull requests become their own collection later.

## Decided, and amended (2026-11-29)

The operator agreed with every point and chose: Louise's own repository first, never-share; a daily
snapshot taken only when `main` moved; the forge's issues and pull requests a collection of their own
LATER. The spec amendment is 06 §6.8, 09 §9.5 ("A git collection's record"), §9.14, §9.17
(`git-commits`), 02 §2.3, 07 §7.3/§7.8. Two points differ from a. above, on review:

| | pros | cons |
|---|---|---|
| **`origin` = `<path>#<qualname>`, resolved in the snapshot's `origin_run`** *(amended)* | the 2026-11-17 "origin's own key" form: an unchanged file writes byte-identical lines, so a commit re-issues only the parts whose files changed (RULE 1) | a verifier needs the run, which the snapshot states, and `ast` to find the symbol |
| `<url>@<commit>:<path>#La-Lb` *(proposed)* | self-contained | the commit is in EVERY line, so every part is re-issued at every snapshot; an edit above a symbol moves its lines |

- Line numbers are kept, in `extra.lines`: they move only when the file's bytes do, so they cost no
  part that the shared `origin_hash` would not already re-issue.
- `extra` holds every key on every record (09 §9.5's rule), null where it does not apply.
- Each line of a Python file is in exactly ONE record (module, class, function, method), so nothing is
  embedded twice and nothing is left out.

## Stage b: what building it changed (2026-11-29)

- **One `fixed` layer, not two.** 06 §6.3 has no Markdown chunker, and a record is already one symbol
  or one file, Markdown cut at its headings; two layers would have differed in nothing.
- **`extra.imports` and `extra.calls`** (09 §9.5): `relations()` reads the record line alone, and a
  call's `to` needs the file's imports and the tree's modules, so each pair (as written, `to`) is
  stated in the record. A module's `to` changes when the tree gains or loses the target: the record
  states the tree at its run, as `extra.lines` does.
- **Origin coverage: exempt**, as wikidata's label table is (tests/origin_coverage.py): parse reads the
  tree's mark and its other Python files to resolve an edge's `to`; the record's text is its one file's.
- **The parse pool**: the tree's index parses every `.py` once, in `parallel.each_part`; a file's
  records are computed once for all of them, never once per record.
- **Privacy**: never-share by default (Louise first). A public repository's collection waits for a
  declaration telling the two apart.
- **Open for stage d**: the terms are landed by `app.acquire.git.land_terms` and named by the recipe
  (`license.terms_path`); `create` does not yet fetch them itself.

## The operator's rule applied: the form and the commits (2026-11-29)

Checked against "we get all the source provides" (operator, the same day), the tarball fell short: it
is `git archive`'s rendition (no `export-ignore` files, `export-subst`/eol/filter attributes applied, no
submodules), and the commits — their messages, authors, dates, parents, signatures — were kept nowhere.
The operator chose "1A" (git's own objects over the smart HTTP protocol, dulwich) and "2A" (every commit
of the followed ref's history a record). Built that way: 06 §6.8, 09 §9.5, §9.14 `code:parent`, §9.17.

- A symbolic link is a record with its target as text; a submodule a record of the commit it pins
  (its contents are another repository, another origin); every entry carries git's `mode`.
- A commit's `headers` keep every header as stored, `gpgsig` and `mergetag` included.
- TAGS and LFS (operator, the same day: "Both recommend options"): every tag is fetched with the
  followed ref and is a record, the commits it reaches too; a Git LFS pointer is read as its object,
  fetched through the LFS Batch API and checked by sha256; an object the LFS server lacks is said in the
  record (`extra.lfs.held` false, the pointer as text), never guessed.

## The encoder: Nemotron (operator, 2026-11-29)

The operator, verbatim: "The embedder to use is nemotron". It replaces the rule above (Qwen3-Embedding-4B
unless the judged set showed Nemotron better with p < 0.05): the git collection's space is Nemotron's,
with its recipe as the legal collections run it (Normattiva's), its document prefix included. The judged
set (tools/measure/code_encoder_ab.py) no longer decides; it stays as a measurement of the space.

## A git origin's run, and the creation (2026-11-29)

**Fixed before creation** (a defect, "fix it after" is never an option): `app/hold/origin_run.py` knew
only Wikimedia's dated runs, so a `git-commits` Codex had no current run and its snapshots would have
named no `origin_run` — records naming `<path>#<qualname>` in no run, unverifiable (the wikidata
parser-3 defect again). Now a git run is a commit: the Codex's `files` names the first, each snapshot
its own, and the run held now is the newest landed run DESCENDING from the last snapshot's (git's
ancestry); one that does not (a force-push) is refused until the operator decides.

**Creation** (the operator: "Yes, create it after the scrub"), from the node's app container, with
`GITHUB_TOKEN_FILE` set to the token's path:

1. `python -c "from app.acquire import git; print(git.remote_head('https://github.com/sourstar/project-louise', 'main'))"` — the first commit.
2. `python -c "from pathlib import Path; from app.acquire import git; git.land_terms('https://github.com/sourstar/project-louise', '<commit>', Path('<root>/terms/project-louise-LICENSE'))"`, then `sha256sum` of it.
3. Copy `docs/notes/louise-git-recipe.toml.txt` to the recipe path, its `<FIRST_COMMIT>`, `<TERMS_SHA256>` and `terms_path` filled.
4. `louise hold collection new git --recipe <recipe> --name louise-code --encoder <Nemotron's URL> --api vega --embed-model vega-nemotron-3-embed-1b` — the default space (no `[space]` in the recipe).
5. `louise hold collection ack louise-code` (the operator's acknowledgement, given 2026-11-29).
6. `louise hold records fetch louise-code`, then `louise hold records build louise-code`; the parse stage measured with `docker top` (the parse pool, never one process).

## Derived work: what the parser computes stays in the records (operator, 2026-11-30)

Under the rule "any derived work is either an annotation or a step-sister" (CLAUDE.md, #1071/#1072),
two fields of the git records are computed by the parser, not stated as such by git: a commit's
`changes` (its tree against its first parent's) and the `to` of `extra.imports`/`extra.calls` (resolved
against the tree at the run). Asked, the operator chose "A": they stay in the records — a deterministic
reading of the source, the same bytes from the same source, as parsing is; not a derived work. Tags or
summaries made by a model remain annotations or a step-sister.
