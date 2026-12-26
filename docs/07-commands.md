# 7. Commands

*(vocabulary amended 2026-10-08: SHARD, parts)*

The command line, the API and these documents use one vocabulary. Every
noun below is a word from §1's table or introduced in §2–§6; every verb
is one of a short closed set that means the same thing wherever it
appears. If a command's name does not tell you what you get, the name is
wrong.

## 7.1 Three surfaces

```
louise hold   …     your own copy: complete, current, checked
louise share  …     with other peers
louise ask    …     search
```

Everything under `share` is something under `hold` plus a transport, one
to one. A peer that never connects to anyone has the whole of `hold`
and `ask`.

One more word is not a surface:

```
louise node   …     the daemon: the rounds over every held collection, the web interface, sharing
```

`node` runs the three surfaces on a schedule; it adds no operation of its
own. `hold` is not a service (§7.4), so the thing that runs it
continuously has its own name.

## 7.2 Four verbs, and what each produces

| verb | produces |
|---|---|
| `create` | a description — a Codex, a snapshot. No corpus is read and nothing is embedded from it; `hold collection create` does embed the calibration set, 512 texts spanning the encoder's whole input range, which needs a reachable encoder and takes about a minute (06 §6.6) |
| `build` | an artefact derived from its inputs — records from origin files, vectors from records, an index from either |
| `fetch` | bytes arriving here, from the origin or from peers |
| `share` | bytes leaving here, and the announcement that they exist |

The remaining verbs are small and literal: `check` runs the validation
plan or one check; `show` displays state (the only word for it);
`list`; `import` and `export` move signed vector bundles as files;
`derive`, `continue`, `replace` create the three kinds of related
collection (§2.7); `certify` signs a snapshot as a certifier; `ack`
records the acknowledgement of a licence (§4.4); `forget` stops holding;
`apply` makes the configuration files the running state (§7.8); `trust`
and `anchor` manage keys; `benchmark` and `calibrate` measure an
encoder; `search`, `facets`, `lookup` and `traverse` are the four things `ask`
does — the three tools of §5.4 plus the listing of 05 §5.7 — and
`chat` and `serve` expose them to a model and over MCP; `contribute`
and `attest` are `share`'s two wrappers of `hold vectors build` and
`hold check`; `peers` is the one noun `share` has that `hold` has not;
`start`, `stop`, `pause` and `resume` belong to `node` alone, and so do
`freeze` and `unfreeze` (*added 2026-11-07*: not a flag of `pause`, whose
every form stops processing — a frozen collection is processed, and only
its updates stop, §7.3); `add` and
`erase` put a deposit, or a URL source, into a deposit collection and
take it out leaving no trace (02 §2.9, 06 §6.7). A new verb
that does not fit one of these rows is probably a flag on an existing
one.

## 7.3 The tree

```
louise hold
  collection  new <plugin> --recipe FILE --name N --encoder URL [--cpu-model T] [--api A] [--embed-model M] [--no-gate]
                                                                       A NEW COLLECTION, ONE WORKFLOW (operator, 2026-11-06): case A of docs/notes/new-collection.md,
                                                                       its steps declared in app/hold/workflow.py, every input from the recipe: resolve (the recipe's
                                                                       ctx, cut, instruction, set, weights, engine; the CPU twin must state a CPU run of the weights);
                                                                       check (an existing collection of that name held to the recipe by space_id, engine and set,
                                                                       before anything is measured); calibrate against the twin (the CPU lane kept in the node's
                                                                       store); tolerance (the recipe's must be the measured one); make; cpu-reference, INHERITED where the
                                                                       node's store holds the space's key, else made once for the node (operator, 2026-11-22; the CPU
                                                                       twin is the encoder's model with -cpu unless --cpu-model names it);
                                                                       gate. Exit 0 only on a pass; embedding stays off. --no-gate (any form; operator, 2026-12-16: a CPU twin
                                                                       qualified at night beside embedding, a new engine's card gate with the node acquire-only) stops
                                                                       after cpu-reference, exit 0; `new` again with the same flags gates. Kept: <collection>/state/calibration.json and
                                                                       the run's progress, <LOUISE_ROOT>/state/new/<name>.json (run again: a done step is checked, not
                                                                       redone). A space.query.encoder is case B, refused until phase 3; the other cases: the note
              new <plugin> --recipe FILE --name N --re-create [--cpu-model T] [--sample N] [--encoder URL] [--api A] [--embed-model M] [--dry-run]
                                                                       case F, A RE-CREATION (RULE 1; added 2026-11-07, normattiva): the collection held under --name is the
                                                                       predecessor; the recipe must make its space_id and its records (another engine, refused otherwise,
                                                                       before anything is measured); its endpoint, model and platform image are the predecessor's unless
                                                                       given (a flag that differs is refused). A's steps under <name>.next (paused until the swap), then
                                                                       carry — the parts seeded, --sample chunks (default 200) re-encoded by the new run and held to the
                                                                       stored vectors at the space's tolerance (exit 1 below it, nothing copied), the manifest, text index,
                                                                       vector table and bundles copied (the source left whole) and proven by digest; both write locks, so
                                                                       `node pause <name>` first (exit 3 while held) — and, after the gate, swap: while the predecessor is
                                                                       held it prints its exact `forget` and the size it removes and frees and exits 4, deleting nothing;
                                                                       run again after the operator's forget: <name>.next takes the name and the predecessor's file
                                                                       (its codex, and embed "off", excepted)
                                                                       --dry-run (either form; added 2026-11-07, the pilot rule: a dry run before every whole run):
                                                                       resolve and check, refusing as the run refuses (the same exit and sentence), then prints what
                                                                       the run would do and the steps in order, and stops before calibrate. With --re-create: the fields
                                                                       that differ (the engine alone expected), the space_id kept, the documents, vector rows and
                                                                       bytes to carry counted from the predecessor with the time the count took, the room (short: exit
                                                                       2, the carry's refusal), the sample and its seed. It writes nothing and takes no lock
              new <plugin> --name N --space-from C [--recipe FILE] [--cpu-model T] [--encoder URL] [--api A] [--embed-model M] [--dry-run]
                                                                       case E, a SECOND COLLECTION IN A HELD SPACE (added 2026-11-08, the legal collections): the space,
                                                                       its layers, calibration set and CPU reference are the held collection C's; the recipe gives the
                                                                       rest (origin, work), and a field of the space it states must equal C's
              new <plugin> --name N --sister-of S --space-from C [--cpu-model T] [--encoder URL] [--api A] [--embed-model M] [--dry-run]
              new <plugin> --name N --sister-of S --layer-param KEY=VALUE [--layer-param …] [--cpu-model T] [--dry-run]
                (a sister in S's space with a layer param changed: a new space, S's encoder, run and reference;
                 only a param S's chunker states, to another value; the chunker measurements, 2026-11-14)
              new <plugin> --name N --sister-of S --encoder-from C [--cpu-model T] [--dry-run]
                (a sister who changes only her ENCODER SIDE: S's layers, cleaning and records in a new space with
                 C's encoder side whole — encoder and engine, dim, dtype, ctx, cut, pooling, instructions, query
                 side, calibration set, reference and tolerance, carried, nothing embedded; her endpoint and model
                 C's file's; her manifest and text index S's, her manifest copied and her text index S's OWN, read where it lies (`state/text-index.json` names `S/index`; never copied nor hard-linked; it moves nothing, so no node stop: routed; the static share, 2026-11-27), one index identity, so she reads S's
                 (docs/notes/sister-shared-index.md); her slices S's. gutenberg-nemo, 2026-11-27). S's archive
                 entries for the archives her layers' `archive:` rules read are hers too, for the coverage they
                 give those rules, and her file says `genesis_archive = ""` (02 §2.7, amended 2026-12-18)
              new <plugin> --name N --sister-of S --truncate D [--dry-run]
                (a TRUNCATED SISTER, 02 §2.7, added 2026-12-03, normattiva-nemo-1024: S's space at D dimensions,
                 `derivation` {from: S's space_id, kind: truncate, params: {keep: D}} (09 §9.3); her calibration
                 member S's, cut by the same function; every answer of her encoder cut to D before it is
                 normalised; the CPU reference read cut. Refused beside any other change to the space or layers.
                 Case J: carry — her text index COPIED, never read from S's by path, so shelving S takes nothing
                 she reads — then her vectors cut from S's (book_id windows on threads, re-normalised, each window
                 marked in the same transaction, resumable), nothing embedded; then her CPU reference and gate.
                 `node pause S` first)
                                                                       case J, a SISTER INTO A HELD SPACE (added 2026-11-08, normattiva-nemo): `derive` of her sister S
                                                                       into C's space and layers; carry — her parts seeded from S's snapshot, S's manifest and text index
                                                                       copied with nothing of S's vectors said held (A1i); where S cuts by other layers, RELAYERED: the
                                                                       manifest without its index marks, no text index, her parts built from S's record lines (`records
                                                                       build --records-from`, 02 §2.7 amended 2026-11-08) — then her CPU reference and gate; embedding off.
                                                                       Both write locks: `node pause S` first (exit 3 while held)
                                                                       Every case keeps the new collection PAUSED from before her file exists until her gate has run
                                                                       (added 2026-11-08: legi's gate lost her writer to the worker), then resumes her, unless the operator
                                                                       had paused her; a worker already holding her writer is waited for, at most 600 s
              refit <collection> --layer-param KEY=VALUE [--layer-param …] | --reliability FILE | --reliability-of SISTER | --archive-credits-of SISTER [--processes N] [--affected-max N] [--dry-run]
                (--archive-credits-of, added 2026-12-18, the operator's choice A for wikipedia-nemo: "Give
                 wikipedia-nemo the archive credit back"): SISTER's archive entries for the archives her own
                 layers' `archive:` rules read, as `derive` keeps them for a sister in a new space (02 §2.7) —
                 the same offline pass, no document reset and no part cut again (a credit is in no record byte),
                 her identity replaced everywhere as below, her space_id unchanged. Refused where her layers are
                 not SISTER's (chunker, rule, input) and where her credits name those archives already; where
                 she holds a vector row (read from the table) or an entry of her own text index for a document
                 the entry moves to another layer; and where any part of her latest snapshot she holds, re-cut
                 by the new Codex (03 §3.2's chunks check, whole, in the pass's processes, the dry run too),
                 fails its `chunks` or `chunks_root` — her stored cut must already be the one the entry
                 decides, as a sister seeded from SISTER's snapshot holds it. A text
                 index she reads is no refusal when the new Codex gives her its writer's identity (that is what
                 the refit is for). Her file then states `genesis_archive = ""`: the archive's vectors are her
                 sister's space's, and her node imports none of them
                (--reliability-of, added 2026-12-12, the operator: "Use the same reliability index of the Met described";
                 keyed on the AUTHOR the same day, 09 §9.3): the entries of her descriptions' author (model and prompt)
                 that SISTER holds, byte for byte, re-keyed on the author where SISTER still keys them on her whole
                 method (2026-12-08's key); SISTER may be the collection itself (her own index re-keyed, every
                 stratum kept); from another sister only the pooled entries pass. Refused where SISTER holds no
                 index or another author wrote her descriptions (it names the tags that differ); the dry run names
                 the author and each entry's R, sample and date
                (--reliability, added 2026-12-08, the operator: "Build the reliability writer yourself"): a step-sister's
                 default reliability index, a JSON list of 09 §9.3 entries, written into her Codex at version 14 —
                 the same offline pass, no document reset and no part cut again (the index is in no record byte),
                 her identity replaced everywhere as below; the dry run prints each entry's R and interval
                 (2026-12-08, München's dry run of met-described): state/ack.json is KEPT byte for byte while it
                 acknowledges the terms the Codex pins — an acknowledgement is of a text (09 §9.13) — refused
                 otherwise (`hold collection ack`); a refit never changes the licence
                (amendment A1l, OFFLINE, 2026-11-27; the operator: "you fucking stop the node, delete the vectors
                 and the indexing of the only book that is affected by the change, change the chunker offline,
                 rewrite the codex and regenerate the collection's identity, then replace it's identity
                 everywhere. You restart the node and it's done"): the `fixed` layer's encoder window
                 (max_tokens=N with tokenizer=sha256:…) set or changed. OFFLINE: it takes the worker's node-wide
                 lock (held by the worker from boot; a worker restarted meanwhile waits, exit 3) and every affected
                 collection's, sorted — exit 2 while the worker runs (never 3: supervise-pass would retry it into an
                 unattended start). A collection with a refit begun and not finished (state/refit.json, or an
                 annotations collection's state/refit-target.json, written with the refit's first write) is refused
                 at boot, alone (invariant 1) — by the worker and by the web, which leaves it out of every search,
                 and an annotations collection by every reader of one (`load_annotations`: the seeder, the cascade,
                 a question) — until the refit is run again to its end. `node stop` alone is not the way (the
                 restart policy brings the worker back): `midclt call app.stop louise-rag`, then the refit as an
                 operator pass with the worker's mounts and key (deploy/supervise-pass.sh), then `app.start`.
                 Not routed (the worker cannot run it). EVERYTHING THAT CAN REFUSE IS DECIDED BEFORE THE FIRST
                 WRITE (exit 2): no node key (it signs), an official publication, a shared text index, every
                 file naming an old id — the collection's and each annotations collection's — known (re-keyed,
                 signed again or set aside: bundles and refused bundles set aside, exported again under the new
                 id), RAGE settings it cannot sign, an update under way, parts built since the latest snapshot
                 ("publish or discard them first"), an annotations collection on an older snapshot or with claims
                 on a chunk of a document cut otherwise, a platform.toml its writer cannot rewrite; a held
                 index writer exits 3. A tokenizer that cannot be loaded refuses before anything; each document is
                 judged by its OLD cut and its NEW (the old layers' tokenizers loaded too, refused by name): uncut
                 at the old layers while it holds vector rows or index entries it refuses; holding nothing, it is
                 unchanged and named when the new layers cannot cut it either, a change when they can; cut at
                 the old and not at the new it refuses (never counted a change: the count and the first error
                 said). The reset clears one error only, the encoder's refusal of an input as the embed stages
                 write it (`embed: [InputRefused: ]embed server HTTP 400|413|422|500`, the 500 a llama-server,
                 LocalAI or VeGa window refusal); every other (a retraction, a parse error, a NaN answer) is
                 kept, the document deleted and cut again all the same. What is set aside goes under
                 .replaced/<old id>[.<n>], so a refit back to an earlier Codex works; a change
                 wider than 1 % of the documents (at least 10) refuses unless --affected-max N states it; Parquet
                 parts and a collection file its writer cannot rewrite (tried on a copy) refuse. Then: the documents
                 the window cuts otherwise found in the parse pool (refused if none), their vector rows, index entries and marks reset; the new Codex written in one
                 rename, the old one and its snapshots set aside; their parts written again and the latest
                 snapshot made again under its id and signed; the old id replaced everywhere — file, pins,
                 coverage rows deleted, this node's attestations of the latest snapshot signed again (others set
                 aside), RAGE settings, carry records, the published marker and the publisher's row — and in every
                 annotations collection naming it, re-keyed in its turn with its cascade record; platform.toml's
                 quarantine_in_use_before re-keyed through its writer, and users.toml's hide lists the same
                 (2026-12-19: what the users tab hides stays hidden). At restart search is withheld until the
                 gate passes for the new space where quarantine enforces (where it reports, search goes on and
                 `show` reads quarantine until then). Resumable by its marker. No rollback in code: the dry run names
                 every dataset it writes by its real path and the host's source and mount point holding it
                 (/proc/self/mountinfo) — snapshot those (ZFS) first.
              refit-weights --was OLD.gguf --weights NEW.gguf [--label TEXT] [--dry-run]
                (added 2026-12-14, operator: "transform in place ... to adopt seamlessly the 3.5.1 nemo embedder";
                 app/hold/reweigh.py) OFFLINE, as `refit`: every held collection whose encoder is the file OLD (its
                 sha256 the Codexes' own) adopts NEW, proven the same tensors byte for byte before anything is
                 written — ids, snapshots, bundles and statements re-keyed in place, nothing embedded again;
                 --label sets the encoders' label in the new Codexes (default: kept). --dry-run prints the proof,
                 the members in order and what each file becomes, writing nothing. A rerun continues where a crash
                 stopped it; the ZFS snapshot taken first is the rollback.
              create <plugin> --recipe FILE --encoder URL [--query-encoder URL] [--api A] [--embed-model M] [--query-model M]
              [--space-from CODEX] [--calibration-set FILE]
                                                                       the model flags: required where a URL names no model (§7.8, amended 2026-10-09)
                                                                       write a Codex; print its id. A pair space (09 §9.3) names its calibration set's file,
                                                                       the pairs `tools/build_pair_calibration_set.py` drew from the collection's records
                                                                       (09 §9.12); `--space-from` a pair space reads it from that space's member
                                                                       [--calibration-from NAME]: a held collection whose document-side reference vectors and envelope the new
                                                                       Codex reuses (RULE 1) — the same space but the query side; only the query side is embedded (added 2026-10-25)
                                                                       (amended 2026-10-08)
                                                                       [--run YYYYMMDD] (added 2026-11-17, München): for a plugin whose origin publishes dated dumps, the
                                                                       Codex names the FIRST run its records are built from and its whole identifying half (09 §9.17):
                                                                       every key of `origin.spec` the recipe — a TOML or a whole Codex — states none for, from the
                                                                       plugin's acquisition spec, in wikipedia's form (a stated key is never touched). The run: the
                                                                       recipe's own `files`; else --run (an operator's); else DETERMINED (RULE 2) — the run the corpus
                                                                       holds where the update's completion check says it is complete (the newest, never an older one
                                                                       while a newer is not), else for `<name>.next` the run the held `<name>` holds, else the origin's
                                                                       latest complete run (its index, through the budget) — said on stderr and in the Library's
                                                                       notice; refused (exit 2) where none can tell, saying what would supply it; an origin away is
                                                                       exit 3. A Codex whose records name a keyed unit and which names no run is refused by every create
              create deposit --name N [--encoder URL [--api A] [--embed-model M] [--query-model M]] [--space-from CODEX | --space FILE]
                                                                       a deposit collection (02 §2.9): no recipe; the node's deposit encoder unless one is named
              create step --of C --name N
                                                                       a step-sister (02 §2.7; amended 2026-11-29): a collection whose corpus is a method's
                                                                       output over C's records. Everything but her name is the node's (RULE 2; review
                                                                       2026-11-29): C's latest snapshot and space (copied, so her calibration member is C's
                                                                       bytes), the describer `[models] image_to_text` names and its load in force as VeGa states
                                                                       it (`/vega/loads?model=<its LocalAI name>`, then `/vega/runs/<id>`: the engine and the load's weights digest),
                                                                       its model file as served (`/api/models/edit`, `step_of.method.config`), the platform's
                                                                       `describe/method.json` and read set; her prompt is her source plugin's own `describe_prompt`,
                                                                       the platform's where it supplies none, or `--prompt-file FILE` (operators only, never a
                                                                       dialog; operator, 2026-12-07), and which one is said. Refused before anything is made where the stated
                                                                       run lacks `parallel:1`, `cache_ram:0` or its vendor's mode (app/hold/step_create.py)
              read N [--gate] [--batch K] [--limit L] [--only FILE]
                                                                       a step-sister's method run (03 §3.2): `--gate` reads the read set one at a time, in
                                                                       reverse, over three fresh loads and at the slots, and records the verdict with the run
                                                                       and the file; without it, C's snapshot figures in batches, each written only if the
                                                                       served file and the load in force are the Codex's and the same before and after —
                                                                       otherwise the batch defers. One figure never stalls the others: one the source does not
                                                                       hold yet waits; one whose held bytes are not its sha256, or do not decode, is recorded as
                                                                       that figure's error (`hold collection show` names it, `read` skips it until cleared).
                                                                       Refused without a passing gate on the load in force. Exit 3 on a failed gate or a
                                                                       deferral (app/hold/read_run.py)
                                                                       --only FILE: the figures of the records listed (a uid or native id a line) alone, under
                                                                       the same gate and checks, whatever her slices; it writes no progress and prunes nothing, and
                                                                       the whole pass then carries what it read; it names the listed records it read no figure of (`unread`) (added 2026-12-08: the scoring campaign first)
              create annotations --claims FILE --name N [--annotates C [--from-snapshot S] [--annotates C2 --from-snapshot S2 …]] [--title T] [--summary S] [--annotator A] [--snapshot ID] [--container jsonl|parquet] [--repin] [--select FILE|- …] [--dry-run]
                                                                       an annotations collection (02 §2.10; amended 2026-10-09): no recipe, no encoder; each claim's
                                                                       target hashes read from C's snapshot S; writes the parts, the relations, the first snapshot
                                                                       (signed with the node's key when there is one) and the file; prints its id. `--dry-run`
                                                                       (2026-10-19) checks the file against S exactly as the write would and prints the counts.
                                                                       Without --annotates the targets are the held collections the claims' uids name, each
                                                                       from its newest snapshot; a target without --from-snapshot, its newest (2026-10-25, §7.4).
                                                                       `--repin` (2026-11-18): the claims' own pins are dropped and every claim is pinned anew
                                                                       against the targets, as `annotations update` re-checks the claims it holds — for a target
                                                                       re-created at a new parser, whose records' text and snapshot moved; the dry run and the
                                                                       log count the claims whose record's text moved, by method, and those moved to another
                                                                       snapshot of the same text
                                                                       (claims, target records named, by type and method), writing nothing. Several claims
                                                                       files for one collection are merged first with `tools/annotations_merge.py` (the
                                                                       wikidata claims whole, a matcher claim only where its books are not one work yet)
                                                                       --select FILE, one per --annotates ('-' for a target taken whole): the rule
                                                                       choosing which of that target's records the claims are about, pinned in the
                                                                       Codex as {id, version, sha256 of the file} (09 §9.3, version 12; 2026-11-18), and
                                                                       the file itself written into the SHARD as `select/<sha256 hex>.toml` (09 §9.4,
                                                                       §9.16; 2026-11-23): a pin whose bytes are not given is refused before a byte is written
              derive <codex> [--space-from CODEX | --space FILE] [--layers FILE] [--update FILE] [--work FILE] [--archives ID …] --accept
                                                                       a sister: same corpus, new space or new schedule; refuses one that differs in nothing.
                                                                       Prints what would be inherited — vectors, coverage, credits — and waits for --accept;
              derive … [--encoder URL [--query-encoder URL] [--api A] [--embed-model M] [--query-model M]] [--calibration-set FILE] [--name N]
                                                                       a sister in a new space embeds her own reference at --encoder (her calibration, once,
                                                                       signed with the node's key) and her file names it; in a space a held collection is in,
                                                                       she inherits its member and its file's [encoder] (amended 2026-10-09)
                                                                       without it, with no terminal, exit 2. To inherit nothing, change the space (02 §2.7)
              continue <codex> --platform-image D --through ID [--origin FILE] [--origin-reachable-until ID]
                                                                       a daughter: new toolchain, same space
                                                                       [--reslice]: the slicing a creation would get now (wikidata's family map), every record and vector
                                                                       reused (02 §2.2, A1g; added 2026-10-25). `--continues-through` is --through's earlier spelling, kept
              replace <codex> --defect FILE [--platform-image D] [--space FILE]
                                                                       a corrective sister, with its reproducible defect
              ack <collection> [--yes]                                 print the licence terms; record this peer's acknowledgement
              ack <collection> --origin-unchecked [--yes]              print what passed and what could not run; record the decision to use a copy whose origin could not be checked (03 §3.6)
              ack --web-sources [--yes]                                print the web-sources disclaimer; record this node's acceptance, once (04 §4.4)
              certify <collection> <snapshot>                          sign a snapshot as this collection's certifier
              forget <collection> [--kinds …] [--yes] [--dry-run] [--here] [--with-corpus]
                                                                       stop holding: remove this peer's copy and its state; --here when no worker runs.
                                                                       Its CORPUS (the origin folder) is kept and named with its size unless
                                                                       --with-corpus (operator, 2026-12-02); one inside the collection is refused
                                                                       without it; a deposit's documents go with it (02 §2.9)
              unshare <collection>                                read no sister's text index any more: an empty index of its own, its fts marks reset, indexed again (its lock: `node pause` it first; 2026-11-27)
              rename <collection> <new-name> [--dry-run]               the same collection under another local name; nothing recomputed
              lock <collection> | unlock <collection>                 kept as it is / served again: the file's `locked` (§7.8; added 2026-11-27)
              ask-again <collection>                                   ask the origin once more for what it held back — degraded units, what it said
                                                                       it does not serve, what waits out a backoff — once each, in a fetch the worker
                                                                       starts now (or when the running one ends); the Library's Options › "ask the
                                                                       origin again" (app/rage/ask_again.py; added 2026-12-10). Exit 2 where the
                                                                       node does not fetch it, its fetch is off or its licence is not acknowledged
              state <collection> ready|lazy|shelved|boxed [--apply]   online (ready, lazy) or offline (shelved, boxed): the file's `state` (§7.8;
                                                                       added 2026-11-29). ready / lazy: its vector table in the Lance root / the
                                                                       directory beside it; without --apply the move is printed (`vectors move`'s
                                                                       dry run), with it the table moves (the collection paused, exit 2 otherwise).
                                                                       shelved / boxed: with --apply its whole folder goes to the archive root
                                                                       (LOUISE_ARCHIVE_ROOT) behind a link, and comes back when it is online
                                                                       again — an offline pass: the node-wide worker lock, exit 3 while the
                                                                       worker runs, whose own mover does the same in the background
                                                                       (app/hold/shelf_mover.py, 2026-12-07). boxed first prunes every derived index
                                                                       (the text index, its catalogue and facets, every Lance index; never the
                                                                       records, the vectors or the corpus), rebuilt by the worker once online
              migrate <collection> [--apply]                           the 09 §9.3 fields a Codex predates added, each as null — collection_id moves; printed unless --apply
              update <collection> [--dry-run] [--retry]                (*amended 2026-11-17*, docs/notes/collection-updates.md) the update by cadence of a collection
                                                                       whose origin publishes dated runs and whose plugin declares how the origin says a run is
                                                                       complete: the next complete run fetched, read (02 §2.7: the same collection), built into the
                                                                       next snapshot (09 §9.4 `origin_run`), embedded where it changed, and its previous run
                                                                       deleted once that snapshot is published and its annotations cascade has started; resumes at
                                                                       the step `state/update.json` names; the worker runs it at night; --dry-run says what it would
                                                                       fetch and its size; --retry a step that failed three times. Exit 0, 1 (a step failed), 2, 3
                                                                       (waiting), 130. `--release-oom cause|diagnostic --text …` lifts the pass's
                                                                       memory hold (a child a memory kill ended), saying the cause determined or the
                                                                       diagnostic added — what deploy/release-oom.sh runs (2026-12-10)
              list                                                     collections held, by lineage (amended 2026-10-25: `--all` dropped — dormant is a state of the
                                                                       network's catalogue, 04 §4.7, and every held collection is listed)
              show <collection> [--card]                               Codex, snapshots, holdings, trust, certification, vitality, configuration, and the copy's state — refused, quarantine or in use — with every reason
                                                                       — and its stages as `node show` counts them, with what holds each (`status`, one status, added 2026-11-07)
                                                                       `--card` (added 2026-12-19): also the collection's whole card (`card`), as the Library's page renders it — one
                                                                       function gives both (§7.3 "One card"); read only: no count begun, nothing kept, what it did not count is said
  annotations claims <collection> --out FILE                    the claims the latest snapshot holds, one per line, each pinned as its record holds it — a claims
                                                                       file `create annotations` reads: a re-created target's annotations collection is created from it
                                                                       against the new target, every end read there and every pin checked (amended 2026-11-17); where
                                                                       the target's text moved (a new parser), with `--repin` (2026-11-18)
  annotations update <collection> [--claims FILE] [--against TARGET=SNAPSHOT …] [--snapshot ID] [--dry-run] [--whole]
                                                                       (amended 2026-10-23, operator: updated, not replaced; 02 §2.10) the next snapshot of the SAME
                                                                       annotations collection: the claims checked against each target's newest snapshot (or
                                                                       --against), a new FILE the whole set from now on (kept claims keep their uids, left out ones
                                                                       tombstoned), no FILE a re-check of the claims held; signed with the node's key; prints
                                                                       what changed. The Library's annotations card: *re-check claims*, *update with a claims file*.
                                                                       FROM THE DELTA (2026-11-17, docs/notes/collection-updates.md §4): a target record its
                                                                       snapshots since the claims' pin did not change is re-pinned from the claims' own pins, not
                                                                       read, where that can pay — the same bytes; `--whole` reads every one (to measure the two)
  annotations derive <collection> [--dry-run]                          (2026-11-12, RULE 2) the method the collection's file records (`method`, §7.8) run now and
                                                                       `update` with its whole output — a claim whose end the target's snapshot does not hold yet
                                                                       set aside and named; the worker does this by itself once the collection annotated holds a
                                                                       newer snapshot than the claims are pinned to. --dry-run says whether it is due and why
  deposit     add <collection> FILE [--key K] [--here]                 store a file as a deposit; an existing key is replaced whole
              erase <collection> <key> [--yes] [--here]                remove a deposit, leaving no trace (02 §2.9)
              list <collection>                                        the collection's deposit keys
              show <collection> <key>                                  a deposit's text and its chunk count
  source      add <collection> <url> [--interval MIN]                  subscribe a deposit collection to a URL; fetched now, then every interval (06 §6.7)
              erase <collection> <url> [--yes]                         end the subscription and erase its deposit
              list <collection>                                        the subscriptions, each with its last fetch
  issues      list <collection> [--code C] [--limit N]                 the origin's inconsistencies the last parse of each document met, by uid, with the
                                                                       counts per code and each code's meaning (06 §6.1; added 2026-10-25, operator: "… logged and flagged")
  config      show [<collection>]                                      the effective configuration, each value with its tier (§7.8)
              apply [<collection>] [--set KEY=VALUE …]                 write the effective values into the files; the node applies them
                                                                       (`--set` built 2026-10-25: one collection's file, below)
  records     fetch <collection> [--slice … | --profile P] [--snapshot ID]
                                                                       run the acquisition spec to the cutoff, for these slices or the profile's (06 §6.2);
                                                                       the slices fetched recorded in the file (built 2026-10-25, below)
              build <collection> [--snapshot ID]                       parse, slice, cut into parts, hash
                                                                       [--corpus DIR]: another origin directory than the collection's own; [--records-from C]: the record lines
                                                                       of a held collection's latest snapshot taken instead of parsing — a re-creation changing only the slicing or the layers, each line cut again for its part's chunks (RULE 1, 02 §2.7); or the parser, where the plugin names the lines its parser moves: those parsed again from --corpus, the rest taken (amended 2026-11-08, pubmed 8 → 9);
                                                                       [--records-from-discarded S]: those of its own discarded snapshot S, a document S does not list parsed
              relations <collection> [--snapshot ID]                   the relations parts (09 §9.14) of the record parts the build database names — the latest
                                                                       snapshot's once its build is frozen — from the plugin's `relations()` over their lines, into
                                                                       the SHARD; no record part touched, nothing parsed (RULE 1). --snapshot: the snapshot the edges
                                                                       are written for (default: the one `snapshot create` takes); `snapshot create` refuses any other.
                                                                       Resumable by part; the node's pool (added 2026-11-11, operator: A)
              validation <collection>                                  validation.json written from the Codex's plan (03 §3.2)
              carry <collection> --from C [--workers N] [--dry-run]
                                                                       a re-created collection's parts from C's latest snapshot, each line's `origin` rewritten by the
                                                                       plugin (`carried_origin`) and every other byte taken, written by the build's framing — byte for
                                                                       byte a build by the book; each part held to C's (uids, records_root, counts) before it takes its
                                                                       place; then its first snapshot under C's id, signed where this peer has a key, and the proof that
                                                                       `dev carry --reconcile` reads instead of both snapshots. Refused (exit 2) unless only the parser
                                                                       and its image differ and C's parts are cut as a build by the book cuts them. Resumable by part,
                                                                       the node's pool (amended 2026-11-17: wikipedia parser 5 → 6, the origin by page). Admits the
                                                                       origin pinned to the run C's records were read in (`dev carry` A1j), each part held to it: a
                                                                       line naming another run refuses its part. Refused, nothing written, into a Codex whose records
                                                                       name a keyed unit (wikidata's entity, wikipedia's page) and which names no run; so are
                                                                       `records build` and `snapshot create` of one (09 §9.4 `origin_run`; München, 2026-11-17)
              relocate <collection> --corpus DIR [--workers N] [--dry-run]
                                                                       every record's `origin` written again from the manifest by the build's own function, the parts
                                                                       that change rewritten by the build's own writer — byte for byte a rebuild (RULE 1); refused while
                                                                       a snapshot lists the parts (amended 2026-10-28: wikipedia-v8's archive records carried bare names)
              check <collection> [--origin DIR | --origin-else DIR] [--seal [--live DIR]] [--sample F]
                    [--shards SLICE/NNNNN …]                           records against their own hashes and roots, against the origin, against the seal;
                                                                       --shards: these parts alone, in place of the seeded sample (added 2026-11-17)
              seal <collection> <snapshot> --files DIR --trusted-list FILE --lotl FILE --lotl-signers FILE
                   [--format cades|pades|xades] [--revocation FILE …] [--fetch-revocation] [--url URL]
                                                                       the certifier captures the seals' evidence (03 §3.7; 09 §9.15) into seals/<snapshot>.json
                                                                       before `snapshot create` signs it; the LOTL verified by a key the Official Journal
                                                                       announced (`--lotl-signers`), the national list by a key the LOTL's pointer names,
                                                                       both kept by their hash for archival mode; revocation responses embedded, given or
                                                                       fetched now on the budget (added 2026-10-07: 07 named the member and no command to
                                                                       write it; the lists' signatures, XAdES and revocation the same day)
              show <collection> (<record-id> | --shard <slice>/<n>) [--raw]   with the layer and chunker derived for it (02 §2.3)
                                                                       one record and its chunks, or a whole part as JSON Lines
  snapshot    create <collection>                                      fix the current records as this month's snapshot
              create <to> --shards-from <from>[:<snapshot>] [--snapshot ID]
                                                                       seed the parts from another collection's byte-identical ones — refused unless every field
                                                                       that decides a record (02 §2.7), record_line, facets and the layers' chunkers agree — each
                                                                       COPIED: her own (operator, 2026-11-27, choice B; never a link — a reflink where the
            filesystem clones blocks), after a preflight of its bytes, and checked against the
            source snapshot's root, the staging
                                                                       claim and build database written as a build would leave them; then the ordinary create, of
                                                                       the source snapshot's period unless --snapshot names one (added 2026-10-09). Then the
                                                                       snapshot's checks from what the seed proved (amended 2026-12-18): `roots` from the seed's own
                                                                       hash of each part, and `records`, `chunks`, `records-vs-origin` carried from this key's PASS of
                                                                       the source where that attestation's seed draws the same parts, each equal; each line `[seeded checks]`
              delta <collection> <from> <to>                           what changed between two snapshots
              list <collection>
              discard <collection> <snapshot> [--yes]                  the LATEST snapshot, which this node never served and attested nothing of, moved
                                                                       with its parts under <SHARD>/.discarded/<snapshot>/ (the parts' own filesystem); what was
                                                                       derived from it (index/facets/, its edges) goes, never the text index or the catalogue. Refused otherwise: a snapshot a peer may hold is superseded, never recalled
                                                                       (01 promise 8). Then `records build --records-from-discarded <snapshot>` takes its
                                                                       record lines, cut afresh, and parses only what it did not list (added 2026-10-30,
                                                                       RULE 1: wikipedia-v8's 2026-09 listed 21.9 M twins of archive pages). Each part's OWN
                                                                       version moves: under its superseded name where a records build since put a newer one at
                                                                       the path, which stays; a part that build left as it was stays at its path, named in the
            discarded folder's kept-in-place.json beside a symbolic link (never a hard link, 2026-11-27)
                                                                       (2026-11-16, NeuRIS5). --repair: after a discard made before that, which moved the
                                                                       build's parts — the latest snapshot's come back, the discarded one's go aside; a dry run
                                                                       without --yes
  embedder    check <collection>                                       the calibration gate (§3.3) against the run the endpoint states; a pass validates it and keeps its signed statement in `state/`
  embedder    tree-diff <before> <after>                               what differs between two backend trees, path by path: digests read from VEGA_URL or JSON files (vega.md §12); exit 1 when they differ
              benchmark <collection>                                   tokens per second on the calibration set
              cpu-reference <collection> [--model M] [--query-model Q] [--again|--compare]   the calibration set as the encoder's CPU twin embeds it, kept for every later gate to compare
                                                                       its run with (near-exact-runs.md §2); refused unless the twin states a CPU run of the space's
                                                                       weights and gives back its own bytes; writes (added 2026-10-31). PER MODEL, NOT PER COLLECTION
                                                                       (operator, 2026-11-22): kept once in the node's store, <LOUISE_ROOT>/state/cpu-reference/<key>/,
                                                                       keyed on the weights, set, ctx, cut, instruction and role, and resolved there by every
                                                                       collection of those inputs through RAGE's API (app/rage/reference.py); no collection holds a
                                                                       copy. --model / --query-model default to the encoder's model with -cpu.
                                                                       --check, the collection optional (every one held where none is named): read-only, per role
                                                                       its space declares, whether the gate would find its reference and, where not, the command
                                                                       that makes it; exit 1 when one is missing (added 2026-11-24, before an engine cut-over)
                                                                       --compare: read-only, per role the node keeps a reference for, the twin's answers to the
                                                                       sixteen fingerprint texts against the kept rows, byte for byte and worst cosine; exit 1 when
                                                                       one differs or none is kept. A gate reads the reference by its key, never by the twin's run,
                                                                       so a difference changes no gate (added 2026-12-15, before the CPU twins' engine swap)
                                                                       A space with `figures` (09 §9.3) adds the figures role to `check` and to `cpu-reference`:
                                                                       the figure set's raw bytes, embedded by the figure load (`[encoder] figures_model`) and
                                                                       its twin `<figures_model>-cpu`, keyed on the figure load's weights and `figures.input`
                                                                       (added 2026-12-13, docs/notes/figure-embeddings.md)
  rage-settings show <collection> [--card D:V:P]                       every signer's recommended RAGE settings in the SHARD (09 §9.19), the entry this node's
                                                                       card type takes, and what the collection file states (its keys win); exit 1 when a file was set aside
              record <collection> [--batch N] [--concurrency M] [--busy F] [--chunks-per-s F] [--window-s S] [--card D:V:P]
                                                                       sign this node's measured settings for its card type into `<SHARD>/rage-settings/`,
                                                                       replacing its own entry for that card; only under a run validated here; writes (added 2026-11-01)
              calibrate --encoder-weights D --engine FILE --against FILE … --ctx N --cut characters|tokens [--document-instruction TEXT] [--set SHA256 | --pairs FILE]
                                                                       the tolerance a space can bear, measured between the reference engine and each --against
                                                                       encoder (a file of `weights` and `[engine]`, 09 §9.3's form)
                                                                       over the calibration set: run BEFORE `collection create`, its output being the recipe's `space.tolerance`
                                                                       (JSON: per-encoder cosines, and `tolerance` — the worst cosine minus three standard
                                                                       deviations, rounded down to six places). Each file also names its endpoint as an
                                                                       `[encoder]` block does (§7.8): top-level `url`, with `api` and `model` (the body's model, one side: an `[encoder]`'s `embed_model`) where needed;
                                                                       `--engine`'s may omit `weights`. `--ctx` is the space's, the texts cut as the gate cuts
                                                                       them; `--set` defaults to the platform's text set. Exit 3 when an endpoint is unreachable
                                                                       (amended 2026-10-08: the endpoint and `--ctx` were unstated). `--pairs` is a pair space's
                                                                       set, its file, every lane embedding the pairs as pairs (09 §9.12, amended 2026-10-08)
              rebaseline <collection> [--yes]                          a Codex below version 3 only: accept a changed backend by re-recording the probe baseline (`app/verify/backend_gate.py`); exit 2 for version 3, whose runs `check` validates
              run --encoder URL [--api A] [--model M] [--query] [--pair]   the run the endpoint states now — run id, engine, weights, driver — as JSON, for writing a
                                                                       recipe's `space.encoder`; exit 3 when unreachable. `create` (and `derive`) hold the runs that
                                                                       embedded a new reference at an `api = "vega"` endpoint to the recipe's engine and weights,
                                                                       and refuse a mismatch before anything is written (added 2026-10-09)
  figures     embed <collection> [--snapshot ID] [--shard <slice>/<n>] [--slice S …] [--dry-run]
                                                                       the space's `figures` (09 §9.3): every figure the records carry, at its own resolution
                                                                       (the space's `figures.input`), embedded once by the figure load and written to the
                                                                       collection's `figures` table (09 §9.6), each only from an answer whose run the gate
                                                                       validated for the figures role (03 §3.3). Re-run, it asks for no figure already held
                                                                       at the same sha256; a changed figure is replaced, a vanished one dropped. A figure that
                                                                       does not decode is that figure's fault (`state/figure-faults.json`), skipped until it
                                                                       changes; it never stalls the others. Refused (exit 2) where the space has no `figures`,
                                                                       but for --dry-run where the records carry figures: it counts the images the latest
                                                                       snapshot holds for the card and says no side embeds them (exit 0; amended 2026-12-17:
                                                                       every snapshot of such a collection counts them too, so every collection holding
                                                                       images shows its images row); exit 3 on a deferral (no validated run); writes (added
                                                                       2026-12-13, docs/notes/figure-embeddings.md)
              drop-left-out <collection> [ROWS]
                                                                       a plugin that embeds its main picture only (the Met, the Louvre): the held vectors of
                                                                       its other pictures, over every part of the latest snapshot, under the figures lease. No
                                                                       encoder is asked, no embed setting or Images box read, no pass started. Without ROWS:
                                                                       their count and size, nothing dropped. With ROWS: dropped only if ROWS is the count
                                                                       found now (exit 2 otherwise), 2,000 a commit; a stop finishes its commit and says how
                                                                       many went (exit 130); then compacted. `figures embed --drop-left-out` refuses and
                                                                       names this verb (added 2026-12-26, the operator through München: a deletion tied to
                                                                       the embedding pass "is fucking wrong")
  vectors     build <collection> [--shard <slice>/<n> | --delta ID]    embed; a signed bundle about every 15,000 chunks
              import <collection> (--bundle DIR | --archive ID [--retry] [--corpus DIR] [--shards …]) [--snapshot ID]
                     [--strict --allow KEY …] [--require-t3] [--budget] [--seed HEX]
                                                                       a signed bundle, or a public pre-embedded archive, through the ladder
                                                                       --strict admits only the --allow keys; --require-t3 exits 3 rather than import when no encoder answers;
                                                                       --budget subjects the arrival to 08 §8.2's allowance (amended 2026-10-25: the bundle is a directory, 09 §9.7)
              export <collection> [--shard <slice>/<n>] --out DIR      a signed bundle of what this peer produced — a DIRECTORY of four files (09 §9.7), not a container
                                                                       [--max-chunks N]: chunks per bundle, 15,000 unless said, split on record boundaries
              check <collection> [--drop]                              are stored vectors still what this encoder produces; --drop removes the ones that are not
              show <collection>                                        coverage, producers, verification
  index       build <collection> [--text | --vector]                   the text index per part; the centres and labels of the space
                                                                       [--type T] [--partitions N]: the vector index type and its IVF partitions (default: VECTOR_INDEX_TYPE, from the row count)
              show <collection>
  check       <collection> [--checks …] [--sample F] [--seed HEX]      run the validation plan; print the report
              [--keep-attested]                                        a check this key attested PASS of this very snapshot within one cadence is KEPT, not run:
                                                                       roots where its attestation covers every part held, a sampled check where its seed draws the
                                                                       parts the plan's fraction draws; the report names the kept attestation and writes none. The
                                                                       scheduler passes it on a snapshot's FIRST run only (03 §3.4, amended 2026-12-18)
              <collection> --build [--checks …]                        the BUILD's checks instead (added 2026-11-25, operator: "a consistency check shall be available
                                                                       also for whom is willing to create a compliant collection"): how the collection was MADE on this
                                                                       node, read from its manifest, read-only — `units` (no unit held by two live rows), `chunkless`
                                                                       (a document indexed with no chunk states why, as an issue), `licence` (a yellow- or red-class
                                                                       source's terms are acknowledged: the node's own resolution) and `space-pin` (the space held is
                                                                       the Codex's: the start's own refusal, asked without pinning; the last two added the same day);
                                                                       in no Codex, never attested; each
                                                                       verdict in plain words with what would supply what is missing; exit 1 when one failed
                                                                       (app/hold/build_check.py; docs/notes/compliance-check.md lists the checks still to come)
              [--live DIR]                                             `origin-seal` in live mode: the sealed files under DIR re-validated now (03 §3.7)
              [--shards S,…] [--origin DIR] [--against FILE]           --shards: these parts alone, how a received claim is reproduced (03 §3.6);
                                                                       --against: image-equivalence's reference lines (03 §3.4) (both 2026-10-07)
  key         create                                                   this peer's key, at NODE_KEY_PATH
              trust <key> [--deny | --remove | --restore]              the trust list: allow, deny, forget, lift a burn
              anchor <collection>                                      check a certifier's key against its anchor
              show                                                     this peer's public key; the trust list with each key's state

louise share
  <collection> [--slices …] [--kinds …] [--stop]                       serve what you hold — and announce it
  fetch <collection> [--slice …] [--kinds …] [--snapshot ID]           take a portion
        [--from ADDRESS] [--dht] [--encoder URL] [--name N]            … from a peer given by hand, or found
        [--api A] [--embed-model M] [--query-model M]                  … the rest of the file's [encoder] (§7.8, amended 2026-10-09)
        [--embed off|on-demand|all|p2p]                                … what this node's encoder spends on it, into the file (§7.8; off unless said)
  contribute [<collection>] [--once] [--interval S]                    vectors build, under rendezvous, shared
  attest <collection> [--checks …]                                     check, shared
  peers show                                                           who this peer knows, what they hold
  peers add <address> [--key <key>]                                    a peer given by hand; --key pins its key
  offer                                                                the collections neighbours announce that this node does not hold, and who serves each (04 §4.2); `fetch` takes one (added 2026-10-20)

louise ask
  search <query> [--collections …] [--space …] [--limit N] [--rerank-depth N] [--as-of DATE] [--freshness] [--versions] [--translate [--all-languages [main|extended|all]]] [--kind auto|facts|literature|all] [--search-in text|images|both] [--annotations …] [--speed] [--quick] [--mode hybrid|fts|dense|catalog] [--show-in LANG] [--filter FACET=VALUE | --filter FACET=!VALUE | --filter FACET=[!]FROM..TO …]
                                                                       the fused list of §5.1, with what §5.3 says about each result; --as-of searches the snapshot
                                                                       current at that date (§5.1); --filter restricts the legs and never ranks (§5.2, §5.7; amended
                                                                       2026-10-07 from per-facet flags: one flag, the facet named in its value, since the facets are
                                                                       the collection's and not known before it is); --filter keys=<id> keeps the records tagged with an
                                                                       identifier, which a query naming it never does by itself (§5.2, amended 2026-10-25);
                                                                       --versions fetches the past versions of a cited EU act's article that the node does not
                                                                       hold, bounded (§5.3 `versions`); the Ask page's options, --annotations to --show-in, are §5.4's
                                                                       (amended 2026-12-26)
  facets <collection> [<field>] [--under VALUE]                        the fields this collection can be filtered on, or one field's values with this peer's counts (§5.7)
  lookup <id>                                                          a fact by key, from a reference source
  traverse <id> [--relation T] [--depth N] [--collection C] [--resolve-in C …]
                                                                       the records reached along declared relations (§5.5), in --collection's edges; --resolve-in names the collections an
                                                                       edge into another collection is resolved against, nothing else is (added 2026-10-07)
  chat <question> [--collections …] [--json]                           the model with the three tools of §5.4 and nothing else; needs CHAT_URL (§7.8)
  serve                                                                expose search, lookup and traversal as MCP tools

louise node
  start [--acquire-only | --seed-only] [--only worker|web]             the daemon — the worker's rounds and the web interface; runs until stopped; a mode flag sets the
                                                                       node's mode as `pause` does; `--only` runs one of the two, a container each (amended 2026-10-25)
  stop                                                                 the worker finishes its current units, commits, exits 0 — asked through state/node.sqlite, which
                                                                       every container of the node shares; it does not wait (built 2026-10-25)
  show                                                                 state per collection, the current stage, the last round's cost, overrides in force
  pause [<collection>] [--acquire-only | --seed-only] [--wait SECONDS] [--lease SECONDS [--holder NAME]]
                                                                       a runtime override: the node's mode — nothing, seeding only, or download and seeding only — until resume; it survives a restart (§7.8).
                                                                       ONE collection's pause WAITS until it is applied: until the worker has let go of the collection's write lock, at the end of
                                                                       its current unit, or no worker runs it — said once ("waiting for the worker to finish <collection>'s current unit…"), then
                                                                       exit 0. At most --wait (default 120 s: the worker's retirement of the collection's threads, 60 s at most, and a round to
                                                                       reach it; 0: not at all, the pause recorded and nothing waited for); past it, exit 3 — the route's 503, a deferral — the
                                                                       pause recorded and still being applied. The node's own pause releases no lock and waits for nothing (amended 2026-11-28).
                                                                       A TOOL'S pause is a LEASE (amended 2026-12-23, after the 22:56Z reset left a dead chain's four
                                                                       pauses standing): `--lease S --holder H` pauses the collection while H renews within S seconds
                                                                       (the same command again) and lapses on its own once H stops, so a chain that dies frees it. A
                                                                       pause without --lease is the operator's: it survives a restart (§7.8) and only a resume lifts it
  ask-hold --minutes N [--why TEXT] | --off                            ASK ON HOLD (added 2026-12-06, operator: "B it is better for any user trying to connect";
                                                                       app/ask/ask_hold.py): every question — a POST to an Ask path, its voice included — is answered
                                                                       503 with a Retry-After and the reason ("the node is measuring an engine; back in about N min"),
                                                                       and nothing of it runs; every page stays up. Lifted by `--off`, or by itself after N minutes,
                                                                       so a gate that dies never leaves Ask closed. The engine-swap gate uses it in place of stopping
                                                                       the web container, which TrueNAS read as the app crashed
  resume [<collection>] [--holder NAME]                                the node goes back to what its mode of use runs — everything in embed mode and in custom mode,
                                                                       query mode's own run mode in query mode (amended 2026-11-25) — or one collection, every pause
                                                                       and lease on it; with --holder, only that holder's lease, an operator's pause kept
  mode [embed|query|custom]                                            the node's MODE OF USE, read or switched (added 2026-11-25, operator; a third mode and the word
                                                                       "query" the same day): `embed` — heavy embedding: the small chat model answers, everything is parsed,
                                                                       indexed and embedded; `query` — the system is kept unloaded for a question's models: the large chat
                                                                       model answers, nothing is parsed, indexed or embedded; `custom` — the node as it was before modes:
                                                                       the run mode stays the operator's (any of the four) and the chat model is `[models] chat`. Embed and
                                                                       query mode each have their own NETWORK CHOICE (download and seed, seed only, none) and network
                                                                       budget (§7.8 `[modes]`), which a switch brings with it. A switch to the mode the node is in changes
                                                                       nothing. `chat`, the first word for query mode, is still taken. A RESCAN asked for on the Library
                                                                       is offered in every mode (operator: "The rescan all collections remains usable from any
                                                                       profile"): in query mode, whose run mode parses nothing, the scan runs all the same and records
                                                                       what is new or changed, parsed and indexed once the node is in embed mode; in custom mode it
                                                                       follows the run mode, as before. It survives a restart (§7.8). The
                                                                       System page's Mode panel and `POST /api/mode {"mode": …}` (§7.4, for a cron job) do the same
  freeze <collection>                                                  a runtime override: the collection keeps the version it holds — nothing fetched from its origin, its origin not scanned, nothing
                                                                       taken in from peers; parsed, indexed, embedded here, searched and checked as it is; shared, only its parts
                                                                       still current upstream (04 §4.3); it survives a restart (§7.8) (added 2026-11-07, operator)
  unfreeze <collection>                                                the collection follows its origin and its peers again and catches up: a fetch, a scan, the newer snapshot and its members
  checkpoint save [--note TEXT] [--dev-unit UNIT …] [--replace]        THE DEVELOPMENT WATCHDOG (operator, 2026-11-07; below): record the node's state now as its working state — the mode, the
                                                                       collections' own pauses and freezes, each held collection's embed as its file states it, the host's dev units (louise-…) —
                                                                       open the checkpoint and beat; refused while one is open unless --replace (its units carried) (added 2026-11-07)
  checkpoint beat [--for DURATION | --hold-until ISO] [--dev-unit UNIT …] [--dev-pid PID …]
                                                                       the heartbeat; --for / --hold-until declare a known-long unattended step (at most 24 h, capped and said; --for 0
                                                                       withdraws it); --dev-pid records a process of this container a step runs; refused with no checkpoint open
  checkpoint run [--note TEXT] -- <command…>                           a development step inside the container: started as a child, recorded in the open checkpoint (pid, command
                                                                       line, start time), SIGTERM/SIGINT forwarded, its exit code returned; refused, nothing started, with none open;
                                                                       it does not beat
  checkpoint status [--json]                                           open or closed, saved and last beaten when, the deadline, the dev units, what restore would change; writes nothing
  checkpoint restore [--dry-run] [--by TEXT]                           the recorded steps stopped first (SIGTERM, up to 300 s, then SIGKILL; a reused pid never signalled), then the node
                                                                       put back to the checkpoint and closed: only what differs, through `pause`/`resume`'s and `hold config apply
                                                                       --set embed=`'s own functions; with none open, nothing (exit 0); a change that fails leaves it open (exit 1)
  checkpoint close                                                     development finished, the node in a good state: closed, nothing restored, no unit stopped
  checkpoint watch [--after 2h] [--dry-run] [--json]                   the watchdog's one check: no beat for --after and past any declared step -> the dev units on stdout one a line (or
                                                                       JSON) and the restore; exit 0 nothing to do, 10 restored, 11 expired under --dry-run, 1 the restore failed in part
  health [<collection>] [--errors]                                     every stage's state per collection; exit 1 when a stage has work it cannot start (added 2026-10-08)
  release-oom --cause TEXT | --diagnostic TEXT [--check COLLECTION]   lift the OOM HOLD (operator, 2026-11-19: "the very first time a worker is killed because of OOM, it is
                                                                       not relauched until the cause has been determined or diagnostics has been added"): the first time
                                                                       the kernel kills for memory in the worker's cgroup — the worker, a parse-pool child, any process in
                                                                       it — state/oom-hold.json is written with what it was doing (the worker's last lines, the parts in
                                                                       flight, the cgroup's peak), the worker stops at its units and its guard (`python -m
                                                                       app.worker_guard`, the container's command) starts none while it is in force; `node show` says
                                                                       it first. --cause names what was determined, --diagnostic what was added that names it the next
                                                                       time, one of them in words; both kept in state/oom-holds.jsonl; exit 2 with none in force. An
                                                                       operator pass has its own beside its supervisor's hold file: `deploy/release-oom.sh <name>
                                                                       --cause|--diagnostic` (added 2026-11-19). A kill of a process the worker runs as a child of its
                                                                       own and holds itself — a scheduled check (its session), an update pass (it and its children) —
                                                                       is that owner's: the worker writes no hold and goes on, the line `[oom] … its owner holds it`
                                                                       kept in state/oom-holds.jsonl. The check is then held (`hold collection show` says it) until
                                                                       --check COLLECTION with --cause or --diagnostic, kept in its state/oom-holds.log (2026-12-18)
  speech show                                                          the Ask page's voice: the speech models as the node resolves them (platform.toml `[speech]`, §7.8),
                                                                       the model server they run on, what the page offers and why not, whether the server lists each
                                                                       model (`GET /v1/models`) (added 2026-11-07, operator)
  speech set [--stt M] [--vad M] [--tts M] [--voice V] [--name N]      the models into `[speech]`, every other line of the file kept; an empty value removes one, and its
                                                                       voice is no longer offered; nothing given is exit 2, and a file the result would not load is
                                                                       refused, unchanged (exit 2)
  streets show | ack | get                                             the street map a car's map is drawn on: OpenStreetMap's, of the whole world, held by this node (added 2026-12-26)
  roads show | ack | get                                               the roads a route is found on: OpenStreetMap's, as BRouter reads them, of the whole world, held by this node (added 2026-12-26)
  pins                                                                 the models Louise holds pinned in LocalAI now, with their holders, the restores left failing and the pin failures (state/model-pins.json); read-only (added 2026-11-09)
  resident show                                                        the models the worker preloads on the card for Ask (a trial): `[models] keep_ask_resident`
                                                                       and `preload_speech` (§7.8), the node's mode and whether it preloads, the budget (the line,
                                                                       the growth measured over 6 h, or the 3.0 GiB default, the shared context budget — the two
                                                                       largest contexts of the set's on-demand models, never under 3,262 MiB, kept beside the
                                                                       weights; operator, 2026-11-24 — the eviction penalty, and what is left for weights; a model
                                                                       loaded with context_on_demand counts at its weights), each model in priority order with its rank, tier, roles, collections, loaded
                                                                       state, at-rest and largest size, in the budget or not and why, last use, and pin holders
                                                                       (an embed batch's, the operator's; never the preload's); and how a load that does not fit
                                                                       gets its room (`[models] make_room`, §7.8: in "page" the host's available memory against
                                                                       its floor, and LocalAI's reclaimer if it is still on); read-only (added 2026-11-08,
                                                                       operator; the budget the same day)

louise dev                                                             operator instruments; read-only unless the line says otherwise
  schedule-report      what the worker spent its rounds on; --gpu [--minutes N]: the card's busy, gaps and who held it, per minute;
                       --bench <collection> [--since T] [--until T] [--json]: one collection's row for a window — busy, chunks/s,
                       lost and gaps per minute, alone or not, the characters its chunks carried (a second, a chunk, per
                       request-second: what two windows are compared by) and the TOKENS its encoder's server stated (a second,
                       a text, per request-second; a rate only where every answer of the window stated them) — and the
                       `hold rage-settings record` command when it ran alone ≥ 10 min;
                       --throughput [--since T] [--until T | --minutes N] [--json]: the WHOLE NODE's tokens a second for a
                       window, every collection on every encoder, its encoders and collections by share; then the window's
                       minutes by how many collections were embedding at once, each level with the tenth, the median and the
                       ninetieth of its minutes, and the minutes left out (a query, a short record, a dry feed, an answer
                       stating no tokens) counted (added 2026-12-20, operator: the speed in tokens, and "as a global throughput")
  embedder-profile     the concurrency an endpoint sustains
  migrate schema [<collection>] [--no-backup]                          apply pending schema changes to a state database; a .bak copy first unless --no-backup; writes; never runs on its own
  refs-sync            reference tables from their origins; writes. A source that reads a plugin's corpus (normattiva, legi, neuris,
                       eurlex, wikidata) reads it from the origins of the collections of that plugin held here, each once by its
                       physical directory, and from `<src>/<plugin>` only for a plugin none of them carries (amended 2026-11-13: a
                       rename moves a collection's origin with its name). One source a child of the pass's pool (2026-11-16);
                       --only SOURCE syncs that source alone; --ack SOURCE records the acknowledgement of a yellow source's
                       terms (the sha256 of <src>/<source>/TERMS.txt, invariant 9) and syncs it alone (eurovoc)
  wikidata-classes <dump> [--candidate roots.json]                     why the family map gives a class its family (its shortest P279 path to each family's root), and what candidate roots would move, estimated from the codes pass (added 2026-10-24)
  wikidata-regroup <collection> [--row-group N] [--workers N]         the collection's wikidata pack rewritten file by file with small row groups (default 64), the lines byte for byte; resumable, safe beside a records build; writes the pack only
  genesis recheck <collection>                                         reopen final archive shards that still have documents the archive could serve; writes
  genesis recount <collection> [--yes]                                 an archive ledger's docs and chunks recounted from chunk_verification; writes only with --yes (added 2026-10-08)
  drop-rows <collection> --ids FILE [--yes]                            02 §2.4's remedy: the rows FILE lists (a chunk id a line) dropped and their documents marked to embed
                                                                       again — as `vectors check --drop` also does since 2026-11-07; the collection's lock held; writes (added 2026-10-19)
                                                                       — a document left with no row has its embed_version set to 0, as a document never embedded has (2026-11-07)
  superseded-repair <collection> [--done-without-vectors] [--apply]    the documents the manifest counts SUPERSEDED (§7.3 "One status": an earlier version still held and searched,
                                                                       the Library's grey) that hold no vector — a wipe that cleared the marks and kept the version (wikidata,
                                                                       2026-11-07) — counted, a sample of each kind printed; with --apply their embed_version set to 0, as a
                                                                       document never embedded has. Rowid windows of 50,000 (at most 1,000 candidates, fewer on a table of many
                                                                       fragments): one vector-table question each (`book_id IN (…)`, a store that cannot answer stops the run),
                                                                       then one short write guarded `embed_done = 0` and the version read, the predicate re-checked inside it;
                                                                       resumable from its cursor in the manifest's control table, keyed on the manifest's path; beside a running
                                                                       worker — no lock, no stop; SIGINT/SIGTERM end it after the window in flight (exit 130); read-only without
                                                                       --apply (added 2026-11-07). --done-without-vectors: instead the documents marked EMBEDDED (embed_done = 1,
                                                                       chunks > 0) that hold no vector — never embedded again, missing from dense search — with --apply marked not
                                                                       embedded (embed_done 0, embed_version 0), guarded `embed_done = 1` and the version read; its own cursor
                                                                       (added 2026-11-07)
  cpu-reference-legacy                                                 the CPU references collections kept under <collection>/state/cpu-reference/ before the node's
                                                                       store (2026-11-06), each held to the store by the space's key: identical (redundant), differs
                                                                       (the store's is what every gate reads), unproven (the store holds none: never filed under a key,
                                                                       since the copy names no inputs — wikidata's held characters-cut vectors for a tokens space),
                                                                       refused (another set, unreadable, not a CPU run's); read-only; exit 1 on unproven or differs
                                                                       (added 2026-11-22; the deploy prints it)
  retire-superseded <collection> [--yes]                               a unit held under two ids keeps the one it has now; the other rows are retired from every index
                                                                       and kept DEGRADED (in_scope 3, the reason in the manifest's `degraded` table; never an error),
                                                                       and rows an earlier platform tombstoned as errors made degraded (app/hold/identity.py; one
                                                                       unit, one document, 2026-11-21; degraded 2026-11-29); a dry run without
                                                                       --yes; with it, the collection's write lock (exit 2 when held)
  rederive <collection> [--yes] [--again] [--verify [--every N] [--limit N]] [--ids FILE [--retry-errors] [--first]] [--release [--ids FILE]]
                                                                       every document's derived marks reset, so the worker parses each again at the collection's parser
                                                                       and writes its validity, catalogue and text-index rows again, its vectors kept (app/hold/carry.py;
                                                                       the A1c repair where no source snapshot is left); --verify instead resets only the documents whose
                                                                       chunks, fields or validity row differ from what the worker would derive now, strays deleted first
                                                                       (app/hold/derived_check.py; on the parse pool, resumable; --every N one document in N, --limit N
                                                                       at most N); --again starts over once one finished; --ids FILE instead the documents FILE lists, a
                                                                       uid or a document's path a line (the EUR-Lex units check's --list-included), their embedding
                                                                       reset too where the collection holds no records (its vectors are its chunks'; added 2026-11-20);
                                                                       --retry-errors a listed document's error cleared too (never a superseded row's); --first every
                                                                       OTHER row held out of every stage (in_scope 2) until --release, which puts them back and applies
                                                                       the scope again, those --ids FILE lists kept held (operator, 2026-11-22: "A, problem slice
                                                                       first"); a dry run without --yes; writes
                                                                       (added 2026-11-19)
  reindex <collection> --ids FILE [--yes]                              the documents FILE lists (a uid a line) queued for the text-index stage again — fts_done = 0, embedding untouched; for rows indexed under an earlier parse (`index-drift --ids-out` lists them); writes (added 2026-10-25)
  index-drift <collection> [--shards S,…] [--cut-all] [--sample F] [--seed HEX] [--snapshot ID] [--ids-out FILE]
                                                                       the documents whose SERVED state disagrees with the latest held snapshot's records (added
                                                                       2026-10-25, the 127-part gap): the manifest's chunk count against the record's own cut, the
                                                                       text index's count against both, on a seeded `--sample` of parts (03 §3.2's rule, 0.05 unless
                                                                       said, 0 for none) the index's stored chunks against the cut chunk for chunk, the manifest's
                                                                       `content_hash` against the record's and its `txt_hash` against the record's `origin_hash`.
                                                                       Rows the worker has not indexed, or will re-index itself (a version below the current), are
                                                                       counted, not named. Walked a part at a time in windows of 2,000 records; a part is cut only
                                                                       where its manifest total is not the snapshot's `chunks`, or with --cut-all. --ids-out: the
                                                                       uids `reindex --ids` repairs (chunks, index, text; never one whose live origin moved). Exit 1
                                                                       when a document is named; prints the seconds it took. Not a plan row: it checks this node's
                                                                       derived state, not the copy, and proves nothing to another peer (03 §3.2)
  wikipedia-coverage [<collection>] [--lang L] [--samples N]          per wiki of a wikipedia collection's run, the articles its multistream index lists against
                                                                       the rows the manifest holds in either layer: how many no row holds, how many of those the
                                                                       archive covers (the dump pass skips them: held by neither layer), the rows the run does not
                                                                       list, and a seeded sample of N (default 20) with their titles; one pass over the manifest and
                                                                       one over each index, on the parse pool; read-only, writes nothing (added 2026-11-17)
  unindexable <collection> <uid> [--yes]                               a document the plugin now refuses: out of every index, its error written at once; writes
  mark-embedded <collection>                                           documents whose every chunk has a vector here and whose row says embed_done = 0, marked; writes
  embed-select <collection> [--apply [--redo]]                        what the collection's embed selection chooses (wikipedia: smart; app/engines/embed_select.py): documents,
                                                                       embedded here, declined, with a Wikidata item, English; read-only. --apply writes the marks,
                                                                       under the collection's lock; --redo (added 2026-12-14) decides again from the first document
                                                                       although nothing the pass is keyed on moved (the worker redoes it itself once the text
                                                                       index has measured what waits)
  embed-first <collection> (--native-range LO:HI | --ids FILE)         these documents embedded before the rest (operator, 2026-12-02: wikidata's property records):
                                                                       each held and not yet embedded one queued in the worker's embed queue, which every embed
                                                                       selection reads before its rowid order — the worker embeds them under its own gates; one
                                                                       embedded or declined (-1) is counted and left. --native-range: numeric native ids, read
                                                                       as primary-key ranges (one per digit count), so give it tight (wikidata's properties:
                                                                       1000000000:1000099999); --ids: uids or native ids, one a line. Writes the queue only, in
                                                                       short windows; nothing to stop (app/engines/embed_first.py)
  feed-record <collection> [--minutes N] [--out FILE] [--max-mb N]   the collection's embedding requests recorded as sent (operator, 2026-12-21; measuring.md
              [--stop]                                                 §15): one JSON line a request — its body, untagged texts, lane, send time, seconds to
                                                                       answer, stated tokens — for `python -m tools.measure.feed_replay`, the very same feed
                                                                       replayed alone. Writes the control file the embed stream reads within one rollover
                                                                       (default 30 min, the file capped at 2048 MB, under <root>/measure/feed/); --stop ends it
                                                                       (app/engines/feed_record.py)
  fetch-first <collection> (--ids FILE | --clear)                      these Met objects fetched before the rest (operator, 2026-12-07): the next acquisition pass
                                                                       takes the CSV, then the listed objects in the list's order, then the rest, each through
                                                                       its own unit fetch (images first, the JSON last, the budget); a held one is not asked
                                                                       again. Read at a pass's start: restart a running one. Writes the corpus's
                                                                       .met-first.json (app/acquire/met.py FIRST)
  model-rename OLD=NEW [OLD=NEW …] [--apply]                          a model server entry renamed on this node's side: the quoted value in the collection files,
                                                                       the recipes and platform.toml, and the `server|model` keys of the gated loads, the pins
                                                                       and our own unloads (`state/gate-twin/loads.json`, `model-pins.json`, `model-unloads.json`).
                                                                       A served name is in no run id: no statement, receipt or vector moves. Without --apply:
                                                                       what would change, and what else under state/ names an old name (left alone). --apply
                                                                       writes, under the worker lock (exit 3 while the worker runs); refused (exit 2) where a
                                                                       new key is already held (added 2026-12-26, docs/notes/nemotron-served-names.md)
  cache-evict [--idle-hours H] [--dry-run]                             the packs built from the source downloads idle H hours (default 24), removed and built again
                                                                       upon need — what the worker does once an hour (operator, 2026-11-14: "only upon need");
                                                                       never one being built, nor one a reader asked for; writes
  rewrite-vectors <collection> [--yes] [--restart] [--drop-old] [--group N]
                                                                       the vector table copied row for row into one with Lance's stable row ids, so a compaction
                                                                       never re-maps the index (operator, 2026-10-31): copy (resumable by fragment group), verify
                                                                       (rows, schema, a sample byte for byte), index, swap under the vector write lock — refused
                                                                       when the table moved since the copy began; a PAUSED collection; the plan without --yes;
                                                                       --restart drops a copy in progress; --drop-old removes the old table once every process
                                                                       reads the new one; writes
  deprecate-duplicates <collection> [--yes]                            this peer's bundles duplicating another of its own for a part, deprecated (03 §3.6; 09 §9.8):
                                                                       served one more day, never offered for a new fetch; writes
  withdraw-covered <collection> [--yes]                                this peer's bundles whose every record another bundle held here covers, withdrawn (09 §9.8); writes
  adopt-bundles <collection>                                           an existing collection's state/bundles moved under BUNDLES_ROOT and linked, as a new one's is (§7.8); writes
  carry <from> <to> [--copy] [--keep producer:<archive>] [--rebuilt|--reconcile|--resign|--recut] [--yes]  amendment A1 (02 §2.4): the manifest (after a TRUNCATE checkpoint), index/ and lance/ moved
                                                                       — or copied, reflinked where it can — into a collection with the same records whose space
                                                                       differs only by engine or input form, both write locks held; refused unless the agreement of
                                                                       `snapshot create --shards-from` holds, the space's function (weights, dim, dtype, ctx,
                                                                       pooling, normalise, query, epoch) is equal, the target's latest snapshot names the source's
                                                                       parts, and the target is empty; re-pins the space row to the target's Codex and clears the
                                                                       source's coverage rows — but in the SAME space keeps them under their own part ids, as
                                                                       provenance (never the target's coverage), copies the bundle tree with --copy (never hard-links it, 2026-11-27) and names
                                                                       the predecessors in the carry marker (04 §4.5, 2026-10-22); --predecessor-rows does that
                                                                       after a same-space carry made before. --keep: then only the rows that archive produced (chunk_verification
                                                                       imported or verified) stay; every other is deleted and its document embedded again, a window
                                                                       at a time, resumable, the table's row count checked against the kept count (exit 1 if it
                                                                       differs). Before use, `hold check <to> --checks vectors-sample`. A dry run without --yes;
                                                                       writes (added 2026-10-09). --rebuilt (A1c, 2026-10-11): only the parser and its image may
                                                                       differ; no snapshot is compared and the target builds its own records; --reconcile, after
                                                                       that build and snapshot, keeps the vectors of every document whose content_hash did not move,
                                                                       resets the rest to embed again and sets each txt_hash to its record's origin_hash. --rebuilt
                                                                       also admits an origin that only ADDS files beside those read (A1d, 2026-10-18), and (A1j,
                                                                       2026-11-17) one that only PINS the run the source's records were read in — `origin.spec` given
                                                                       `delta.mode` "dated-dumps", the plugin's filters and that run's files where the source's names
                                                                       none (wikidata parser 2 -> 3; the run as this node resolves it: the source Codex's current run,
                                                                       else its collection file's `snapshot`), a pin to another run refused; --resign, where
                                                                       the source holds no records: the target's own discovery once, every moved document taking its
                                                                       new locator and signature with txt_hash unset and every mark and vector kept, then a seeded
                                                                       sample re-cut by the target's parser must hold exactly the chunk texts the vector table holds
                                                                       (exit 1 otherwise). --recut (A1e, 2026-10-18): the target's space differs only by cutting
                                                                       by tokens; then every row over the source's ctx x 4 characters that no archive made is
                                                                       dropped and its document embedded again, in one read of the table; a dense-script row
                                                                       refuses it, nothing written — dropped too where every input was embedded alone (a pair layer)
                                                                       --resliced (A1g): into a collection differing only by its slicing, every vector carried, then `records build <to>
                                                                       --records-from <from>`; --unembedded (A1h): from a collection holding NO vector into one with the same records, layers and
                                                                       cleaning (the encoder side of the space alone differing), the manifest and text index carried, no vector table, every document not embedded set to embed_version 0 (none holds an earlier version; 2026-11-07), then `records build <to> --records-from <from>`; --scan: with --keep, one pass over the vector table instead of a walk by document.
                                                                       Every drop above — --keep, --scan, --reconcile, --recut — sets a document left with no row to embed_version 0, after its rows are gone (2026-11-07)
                                                                       The target reads the source's corpus through its own `origin` link: the carry links it to the
                                                                       source's corpus, removes `create`'s empty folder and re-roots the copied paths, and refuses a
                                                                       target whose origin holds another corpus; --share-origin does that alone, for a carry finished
                                                                       before it did (2026-11-15)
  carry <from> <to> --rechunked [--dry-run | --yes] [--window N] [--processes N]
                                                                       A1k (02 §2.4; adopted by architecture 2026-11-23; app/hold/rechunk.py,
                                                                       docs/notes/legal-chunker-v4.md §4.3): into a successor whose space differs ONLY by its layers'
                                                                       chunker version — the same records but for the layers, each layer the same chunker, params,
                                                                       rule and input, the space's function equal (nothing crossed, not even the query instruction or
                                                                       the cut). Refused, nothing written, for any other difference, a target not empty, a source
                                                                       table not its space's, or without both write locks. Always copies: the manifest as a relayered
                                                                       sister's (every embed and index mark and count emptied, the chunk-hash holders, queues, bundles
                                                                       and gate state too; A1i), the catalogue index, the CPU reference (the same encoder side and
                                                                       set), the space re-pinned; then the RE-KEY: the source's documents in windows of --window
                                                                       rowids (500) from a cursor, each cut at the target's layers on the parse pool at the profile's
                                                                       cores (--processes asks fewer), and every new chunk whose text a row of the same document holds
                                                                       (by its BLAKE2b-128, never its position) written with that row's vector bytes under its new id;
                                                                       a document whose every chunk carried marked embedded, every other left to the embed stage. A
                                                                       window's range is committed before its first write and its marks and cursor after its last; a
                                                                       stop in between is undone by the next run; SIGTERM at a window boundary (exit 130); the end
                                                                       holds the table to the rows carried (exit 1). Per language: documents, chunks, carried, to
                                                                       embed, dropped. --dry-run: the same refusals and the same pass, nothing written; without --yes
                                                                       or --dry-run, the refusals and the plan
  pin-run <collection> [--run YYYYMMDD] [--dry-run | --yes]            an UNPUBLISHED collection whose dated-dump Codex names no run (wikidata.next, München,
                                                                       2026-11-17) given the Codex that names the run its records were read in, IN PLACE (RULE 1;
                                                                       amends §7.8's "a name holds one collection for its life" for a collection whose id never left
                                                                       this node): the Codex is `create --run`'s pin of it; its one snapshot written again — the same
                                                                       parts and members, `collection_id` replaced and `origin_run` written, spliced as a stream —
                                                                       held to the build database and re-signed; codex.json, the collection file's `codex`, the
                                                                       staging's claim, the carry markers and the manifest's cursors re-pointed; every other file a
                                                                       writer under `shard/` and `state/` puts the old id in taken as app/hold/pin_run.py's table says
                                                                       (removed: attestations, the origin note and ack, gate statements made under it — the gate runs
                                                                       again before any embed —, the scheduled check's files, a do-nothing update; this node's RAGE
                                                                       settings signed again); then no file may still name the old id. The same sweep runs FIRST,
                                                                       every file streamed whatever its size, the kinds not read named: a file naming the old id the
                                                                       pass does not know, or one it cannot read, refuses the pin. The run from the manifest's
                                                                       locators, the line carry's source and the file's `snapshot`, which must agree (--run is
                                                                       checked against them). Refused (exit 2), nothing written: a Codex naming a run, an origin of no
                                                                       dated dumps, more than one snapshot, an update under way, a peer's RAGE settings, and anything
                                                                       published or shared — `share = true`, a snapshot the seeder served, the publisher's
                                                                       `publish:<name>` row, coverage rows, a published attestation, a certifier's pointer or anchor,
                                                                       a chain fetched from a peer, a held Codex naming the id; and whatever of these cannot be read
                                                                       (a locked node database, a Codex file, a missing manifest): a doubt refuses. The plan with
                                                                       --dry-run or without --yes (a pin under way is said so); resumable (`state/pin-run.json`).
                                                                       Outside its folder (2026-12-19): platform.toml's quarantine_in_use_before and users.toml's
                                                                       hide lists follow the id, each through its writer
  eurlex-dump <collection> [--dump <dir>] [--languages <codes>] [--carry-from <dir>]
                                                                       every EUR-Lex unit the Data Dump gives, built from it alone into a parser-4 collection's corpus:
                                                                       the MTD tree scoped to each language and the items of the form Cellar would choose; no Cellar
                                                                       request; a form the dump does not hold whole is left to the API; a landed unit is never written
                                                                       again; each language stamped once used whole, before which the collection asks Cellar nothing
                                                                       per unit (bulk first). --dump: the dump's folder (default EURLEX_DATADUMP_DIR); --languages:
                                                                       comma-separated codes (default the collection's slices); --carry-from: an earlier eurlex corpus,
                                                                       its units the dump did not give copied in (never hard-linked, 2026-11-27) without their notice, in the base or the history
                                                                       slice (RULE 1). Writes (2026-11-15)
```

`--dry-run`, `--json` and `--yes` are not shown per line; §7.7 says which
commands take them and what they do.

Where the artefact a command produces is defined in another document,
that document's rules are the command's, and these are the ones a
reader needs at the command line:

- **`collection create`.** The recipe is a TOML with every Codex field
  the plugin does not default (02 §2.1; 09 §9.3). The plugin defaults
  what it declares — origin, parser, licence class, privacy, modality,
  erasure, the chunker family, `default_layers`, `default_slicing` and
  `default_facets` (06 §6.1–6.3); it never defaults `space` or `work`,
  and `create` refuses (exit 2) a recipe without them unless
  `--space-from` supplies the space — which is refused in its turn when
  the named Codex's `cleaning_version` differs from the plugin's, since
  the two would not then land in one space (below).
  `toolchain.platform_image` is the digest of the platform the command
  runs in unless the recipe states it. A certified collection is a
  recipe whose `publication` is `certified` and whose `certifier` block
  is filled (02 §2.8). Re-running with the same recipe prints the same
  id and exits 0: the hash is the identity, and writing it twice is
  nothing.
  A `git` collection (06 §6.8, *amended 2026-11-29*) names its
  repository and the ref it follows in the recipe (`origin.url`,
  `origin.ref`), nothing else of the origin: `create` resolves the ref
  to its commit — the first run — fetches the repository's `LICENSE`
  at it as the terms text, and stops for the acknowledgement before the
  repository's objects move.
- **`derive`, `continue`, `replace`.** The flags are the fields the
  relation may change and nothing else (02 §2.7); `derive` refuses a
  change outside the sister's set. `--space-from` copies the named
  Codex's `space` block and `layers` byte for byte, and `cleaning_version`
  is never among them: a sister keeps that of the sister she is derived
  from, since changing it would re-derive the corpus she is defined to
  inherit. `derive` instead REFUSES, naming both values, when the named
  Codex's `cleaning_version` differs from her sister's — the resulting
  `space_id` could not then equal the source's, and landing in the
  source's space is the whole of what the flag promises. `create --space-from` refuses the same
  mismatch against the plugin's `cleaning_version` (06 §6.3), for the
  same reason and with the same message: the flag exists so that two
  collections land in one space by construction (02 §2.7), and it never
  copies a cleaner version the plugin could not run. `--archives` names
  the pre-embedded archives a sister in a NEW space draws on, expanded
  into the `kind: "archive"` entries of `credits` from the platform's
  registry as `create` does; it is
  refused when `space_id` matches her sister's, and when `--space-from`
  supplied the space, both of which bring their own archive credits
  (02 §2.7). It reaches no other kind: the corpus entry is inherited on
  every relation — a sister's or a corrective sister's from her sister, a
  daughter's from her mother — and the community entry follows `embedding`.
  The defect file is the `replaces.defect` object of 03 §3.6.
- **`ack`.** Prints `LICENSE-TERMS` from the copy (04 §4.4; 09 §9.13),
  and a step-sister's `LICENSE-TERMS-OWN` after it (her own licence, the
  ODbL 1.0; each checked against its own pin, one acknowledgement over
  both, *amended 2026-12-06*), and, on a terminal, waits for consent; `--yes` records without asking.
  The Library's "acknowledge license…" is the same act (*amended
  2026-12-25*): it shows every text whole and records the acknowledgement of
  the text shown, by its hash, through the same function (app/hold/ack.py).
  The acknowledgement is written to the collection's state directory
  (§7.8). A yellow or red collection is not fetched, built, embedded,
  indexed, shared or searched until it exists: every such command exits
  2 and names this one. `--origin-unchecked` (*no longer needed since 2026-11-01*: the
  origin check waits for nothing, 03 §3.6; an acknowledgement already
  recorded is still read and shown) is the other thing an
  operator may acknowledge: that this peer's own
  `records-vs-origin` could not run — the origin unreachable, or this
  platform image neither the Codex's nor equivalent (03 §3.4) — while
  every other test of the copy passed. It prints what passed, what
  could not run and when it was last tried, waits for consent as above,
  and records the decision with its time and the peer's key beside the
  licence acknowledgement; the copy is then in use like any other, with
  no mark. It is refused (exit 2) while another test is still open or
  has failed, and when the origin check has in fact run: a decision
  stands in for a test that cannot run, never for one that failed.
- **`rename`.** The same collection under another local name (*added
  2026-10-13*): a name is this peer's own (§7.8) — no Codex, record,
  chunk or vector holds it — so nothing is recomputed. The directory, its
  folders under the shared roots (an origin folder another held
  collection also links stays where it is), the absolute paths the
  manifest stores, a per-collection pause and the held file move, the
  held file last; the new name must be free. The fast drive's caches
  keyed on a folder or file under what moves (wikidata's pack is keyed on
  the dump file) are carried to their new key (*amended 2026-10-27*: they are keyed on
  the origin's resolved path, app/store/derived.py, and a moved origin rebuilt
  wikidata's pack from the dump); `--dry-run` lists them. It takes the collection's
  lock, so a running node pauses the collection first (§7.7); an
  interrupted rename is finished by running it again. *Amended
  2026-12-19:* it is refused, the dry run too, while a refit of the
  layers or of the weights, the refit of the collection it annotates or
  a pinned run is left half done on it: a refit's journal names the
  annotations collections it re-targets by name, and one renamed under
  it left the refit unable to end. *Amended 2026-12-19:* what the
  shelf's mover keeps by the name follows it too — the record that the
  collection is owed its way back online and the mover's last word
  (`state/shelf/<name>.back`, `.said`); a begun move of the folder still
  refuses the rename.
- **`forget`.** Removes the copy, or with `--kinds` only those members,
  and the local state that goes with them; the Codex, this peer's
  attestations and anything another peer holds are untouched (01,
  promise 7 is about the network; a peer may stop holding). On a
  running node it runs in the worker, the one writer of a collection's
  indexes (§7.4's deposit writes go the same way), which retires the
  collection's threads first; `--here` runs it in this process when no
  worker runs; `--dry-run` names what would go — the folders its links
  name under the shared roots included, and the origin folders it keeps
  because another held collection links them (*amended 2026-11-07*: it
  named the directory alone). A never-share
  collection's deposits are erased first (02 §2.9). `--kinds` takes
  `vectors` today. Nothing is announced yet, so nothing is withdrawn.
  *Amended 2026-12-19:* a forget is the way out of a change of that
  collection alone left half done (its own refit with nothing to
  re-target, its own pinned run), and is refused where that change names
  another collection or another name — the refit of the collection it
  annotates, its own refit re-targeting others, a weights refit, a
  rename: finish it first. With `--kinds` the collection stays held and
  any change left half done refuses.
  *Amended 2026-12-19:* what the node keeps by the name ends with the
  collection — its pause, its freeze, the publisher's record, a begun
  move's record and what the shelf's mover keeps (owed its way back
  online, its last word: left behind, a collection made later under the
  name read "coming back online" and was not searched or processed until
  the mover's next beat) — and a forget run again on a collection
  already gone ends what a cut one left of them. A forget of the name a
  rename cut short moved the folder away from is refused, the dry run
  too: half of the collection is under each name, and the rename run
  again finishes it.
  *Amended 2026-11-07:* `--kinds vectors` renames the vector store aside
  under the vector write lock, removes it, and then marks every document
  not embedded (`embed_done = 0`, `embed_version = 0`; the declined keep
  theirs) — left marked embedded with its vectors gone, a document is
  never embedded again and dense search misses it without a word. It
  does not change the collection's `embed`: under `all` the worker embeds
  every document again, under `p2p` the parts rendezvous gives the node,
  under `on-demand` what a search needs, under `off` nothing — they wait,
  counted as waiting. The output names the setting (`embed`) and what
  follows (`next`); to stop holding vectors here, `hold config apply
  <collection> --set embed=off`. A run stopped after the removal resets
  the marks when run again.
  `--here` exits 2 while the node holds the collection (§7.7), as the
  other three do.
- **`records fetch`.** Runs the acquisition spec (06 §6.2) for the
  named slices — by default the slices of the collection's file (§7.8),
  `all` for everything — drawing from the peer's one budget (04 §4.3).
  A slice fetched once is recorded in the file so the monthly cycle
  continues it. *As built (2026-10-08, step 12):* the old `corpus
  add|grow`, wrapped — `--profile P` (default: the file's `profile`) and
  `--dry-run`. A missing acknowledgement is exit 2, naming `hold
  collection ack`. *Amended 2026-10-25 (built):* `--slice` names slices
  as the SHARD's paths do, or `all`. An origin delivers whole only the
  slices its acquisition spec declares (`slice_profiles`, the local half,
  09 §9.17) — Wikipedia's and the pre-embedded archive's `lang=<code>`,
  one dump or directory each; a slice under one (`lang=it/pages=3M`) is
  fetched as that one, and said; a slice the origin does not deliver
  apart — every PubMed update file may hold any year — is exit 2, naming
  the slices it does deliver and `--slice all`. A fetch that completes
  (exit 0) writes what it took into the file's `slices`, joined with what
  the file says (`all` wins; a `profile` the file still names is spelt as
  its slices, and one no list spells is refused before anything moves),
  through the file's one writer; the node then derives the profile and
  fetches it every cycle (`acquire_enabled` follows unless the file
  states one). A dry run, a refusal, a failure or a stop records nothing.
  `--snapshot ID` runs the spec to that snapshot's cutoff by the origin's
  cutoff rule (06 §6.2): an origin of update files takes the files its
  listing dates before the cutoff; a dated-dump origin takes the dump its
  Codex pins, refused (exit 2) when the Codex pins none or a dump not
  before the cutoff; an origin that keeps only its present state (a full
  resync, a zip rebuilt in place) is fetched as it is now, and the
  command says that `records build --snapshot ID` applies the cutoff per
  record. An id not of the Codex's cadence is exit 2.
- **`records build`.** Refuses (exit 2) a record without `origin_hash`
  (02 §2.3), refuses one whose `native_id` sorts before the open part's
  `first_id` (02 §2.2), and writes a tombstone for a document the origin
  retracted (06 §6.1). It writes `relations/<slice>/NNNNN.jsonl.zst`
  beside each record part from the plugin's `relations()` (06 §6.1),
  sorted and framed as 09 §9.14 fixes, and nothing at all when the
  plugin does not implement it. `hold snapshot create` lists what is
  there in the snapshot's `relations`, `[]` when there is none. A re-run
  over the same origin files writes the same bytes. The edges are computed
  from the part's record lines, so a part taken with `--records-from` has
  the relations a parsed one has; each edge names the snapshot the build
  is for (`--snapshot` where it is a snapshot id, else the one `snapshot
  create` takes by default), or the earlier one the previous snapshot's
  part of the same slice and number lists it under (09 §9.14 "first
  listed"), and `snapshot create` refuses to freeze them under another id
  (added 2026-11-11).
- **`records show`.** A record id is a uid, `pubmed:38112034`. `--shard`
  streams the part as stored (09 §9.5); `--raw` prints records without
  their chunks.
- **`snapshot create`.** Signs the snapshot's sidecar with this peer's
  key when one exists — the attestation *I computed this too* of 02 §2.2
  (09 §9.4). Re-run for an existing id: identical bytes → nothing to do,
  exit 0; different bytes → refused, exit 2, the differing part named;
  a snapshot is not created while the fetch for its cutoff is
  incomplete — exit 3. `--snapshot 2026-11.01` freezes what the build
  holds beyond 2026-11 as a snapshot WITHIN the open period (09 §9.4,
  *amended 2026-12-08*): refused, exit 2, nothing written, on an
  annotations collection, where a later snapshot is held, where the one
  before it is not the newest held, and once the next period has closed;
  the "different bytes" refusal names the id to give.
- **`certify`.** Appends the certifier's signature to the sidecar and
  writes the pointer of 03 §3.7 (09 §9.11) for `share` to publish.
  Refuses (exit 2) when this peer's key is not the Codex's
  `certifier.key`.
- **`embedder check <EMBEDDER>`.** The calibration check of 03 §3.3,
  PER EMBEDDER (*amended 2026-12-06*, operator: "you delete any trace of
  the per collection gating"). `<EMBEDDER>` is a model a collection file
  names (`embed_model` or `query_model`), or a held collection, which
  stands for its embedders. One call checks every held collection on the
  embedder, each on the sides that ask it, longest window first: the first
  gates the run in full, every other is judged on that gate's measurements
  and kept answers against its own reference and asks the encoder only
  which run answers (03 §3.3). Exit: the worst over the collections; a
  deferral (3) ends the call. `hold collection new` checks its one new
  collection. Each is checked against its
  calibration member (09 §9.12), for the run the endpoint states (its
  `Louise-Run`): pass or fail at the Codex's `tolerance`. A pass
  validates that run and keeps its signed statement in
  `state/calibration/` (09 §9.12: "kept in `state/` and published in this
  peer's digest"), one per run. A failure is kept too, so the run is not
  retried against the same set. A run the SPACE already holds a passing
  statement for (another collection of the space, on this peer) is not
  measured again: the statement is taken as the worker takes it (03
  §3.3: a pass validates the run for the space; the batching record
  comes with it), after its sixteen texts are re-checked on the load
  that answers now (*2026-11-12*: NeuRIS's `new` measured for 27
  minutes a run normattiva-nemo's statement covered). `--remeasure`
  gates it again. It stores no vectors: the statement
  already carries the seed, so anyone can reproduce the sample and
  recheck the verdict, and a 512-row baseline beside it would be a second
  answer to a question the statement answers. Of the endpoint's output it
  keeps only the fingerprint, a hash. The node runs the same check by
  itself the first time an answer names a run it has not validated (03
  §3.3). `vectors build` and `share contribute` write a vector only from
  an answer naming a validated run; an endpoint that states no run
  identity is refused for them (exit 2). `--model NAME` and
  `--query-model NAME` ask the same endpoint for a CANDIDATE model instead
  of the collection file's `embed_model` / `query_model`: a new engine is
  gated before the collection's model moves to it, so its searches never
  wait on a run being gated. The statement is the run's, and a run does
  not include the model's name: once the collection's model equals the
  candidate but for the name, it answers with a run already validated
  (*2026-10-31*).
- **`vectors build`.** `--delta ID` embeds exactly `delta.added ∪
  delta.changed` of snapshot `ID` — a snapshot id, never a file. About every
  fifteen thousand chunks a bundle (09 §9.7) is signed and its rows written
  to the collection's LanceDB table (09 §9.6); the bundle is kept for `share`.
- **`vectors import`.** A bundle binds its space and, per record, the
  content hash it embedded; its `collection` and `snapshot_id` are
  provenance and gate nothing (03 §3.5; 09 §9.7). `import` refuses at
  T0 (exit 1 — the bundle is the failing unit) one whose `space_id` is
  not `<collection>`'s. A record whose `content_hash` in
  `possession.json` differs from this copy's has that record's rows
  refused and the refusal recorded — the record was re-issued since —
  and the import exits 0, never a failure. An archive import records the
  archive id as
  producer; `--retry` puts the archive's rejected shards back in line.
  `--strict` refuses a bundle whose producer is not on this peer's
  allow list and never admits below T3. It is a local choice and the
  only place the allow side decides a bundle (03 §3.5); with an empty
  allow list — the newcomer's (08 §8.1) — it admits nothing at all,
  which is why it is off by default.
- **`vectors check`.** Is `hold check --checks vectors-sample` over this
  peer's own vectors; `--drop` turns a failing row into an empty one
  (02 §2.4) so the coverage map stops claiming it, and — *amended
  2026-11-07* — marks its document not embedded, as `dev drop-rows`
  does (its version 0 when no row of it is left, kept when some are):
  left marked embedded, the document would never be embedded again.
  What follows is the collection's `embed`: `all` embeds it again,
  `off` leaves it waiting, counted as waiting.
- **`vectors reembed`.** Every vector of a collection made again by the
  encoder that serves it now — for vectors whose run does not give back
  its own bytes (invariant 12). It marks every embedded document; the
  embed stage's version walk replaces each document's vectors, keeping
  none of its own, and in a versioned collection carries a text from a
  document already re-embedded (06 §6.3, amended 2026-10-21). The old
  vectors serve search until replaced. No lock: the marks are written in
  windows of rows, one transaction each, beside the running node.
- **`vectors validity-columns`.** The repair for a versioned collection
  (05 §5.1's validity) whose vector table was written without its three
  columns: the table is rebuilt in place with the columns read from the
  manifest's version table, every vector kept, nothing re-embedded; the
  vector index is not carried, so `index build --vector` follows. Until
  it runs, the embed stage defers every document of that collection and
  no search as of a date is answered from vectors (the leg is withheld
  and says so). Takes the collection's lock: the node must not be running
  it (`node pause <collection>` releases the lock).
- **`vectors source-hashes <collection> [--apply]`** (*amended
  2026-11-07*, operator: A; docs/notes/pubmed-updatefiles.md §10). The
  `source_hash` column (09 §9.6) for a vector table written before it:
  each row gets the 09 §9.5 `content_hash` of the record its vector stands
  for, wherever the current snapshot's line and the manifest prove it — the
  document `embed_done`, in error nowhere, its manifest `content_hash` the
  line's and its origin bytes the line's — and NULL elsewhere, which never
  matches; no encoder is called. A dry run by default (the tables, their
  rows, which lack the column, the documents marked embedded, the snapshot
  the sources come from). `--apply` writes the table, so the collection
  must be paused (`node pause <collection>`; exit 2 otherwise) and its lock
  is taken. Two resumable phases: the parts of the snapshot read in the
  parse pool, each committed to a work file under `state/` (a rerun skips
  the parts done); then Lance's own `add_columns`, one commit, every other
  column untouched (a kill leaves the table as it was; its checkpoint,
  named by the table's version, keeps the fragments done). A table of the
  legacy file format (0.1) with deletions is first COMPACTED, every
  deletion made physical (Lance's merge refuses a deleted run that empties a
  row group: pubmed, 2026-11-07): the dry run says whether, and what it
  rewrites — fragments, rows, GiB, the index it re-maps, the free space it
  needs (exit 2, nothing written, when short); the partial files a killed
  writer left in `data/` are removed first. A table that has the column is
  left as it is; the work files go at the end. Run it before a collection's records change —
  a document re-opened since the last build has no provable source.
- **`vectors move <collection> --to hot|build|lazy [--apply]`** (*added
  2026-11-07*, operator: B, docs/notes/storage-tiering.md §8; `lazy`
  *added 2026-11-29*: with a Lance root, the directory beside the collection
  on the data pool, §7.8 `state = "lazy"` — a cold dense search there is
  ×3.8 slower, storage-tiering.md §8 — copied out of the Lance root like any
  move; and a table that is that directory goes `--to hot` by a COPY where
  the root is another filesystem, by the adoption's rename where it is the
  same). The
  collection's vector table moved between the data pool (`hot`, beside the
  collection, where searches read it) and the build area (`build`,
  `LOUISE_BUILD_DIR`, §7.8). A dry run by default: the files and bytes, what
  is still to copy, the free space on the destination against the vectors'
  floor, the time at the rates measured on the node, and the bytes the
  source's removal frees; exit 2, nothing written, where the room or the
  build area is missing. `--apply` needs the collection paused (`node pause
  <collection>`; exit 2 otherwise) and takes its lock: a COPY into a staging
  name on the destination, a file a unit, each hashed as it is read and
  journalled under `state/` once in place; a VERIFICATION, every copied file
  read back and hashed — the tree digest of both sides and the rows Lance
  counts; then, under the vector write lock, the source re-checked against
  the journal (a write since is copied first) and an ATOMIC SWITCH — one
  `renameat2(RENAME_EXCHANGE)` of `lance` and its replacement, so the name
  holds the old table or the new, never neither (three renames where the
  filesystem has no exchange, finished by the next run after a stop
  between them); then the SOURCE REMOVED, part of the move, its bytes
  printed. Resumable at every step: SIGTERM finishes the file in flight and
  exits 130, a kill anywhere leaves one valid table under the name, and a
  run again goes on from the journal. A table already where `--to` says is
  nothing to do. `rename` refuses while a move is begun; `forget` takes the
  build area's folder with the collection. With a LANCE ROOT set
  (`LOUISE_LANCE_ROOT`, §7.8, *amended 2026-11-23*), `hot` is the root:
  a table built in the build area moves there, and a table that is still
  the directory beside its collection is ADOPTED by `--to hot --apply` — a
  rename on its own filesystem, nothing copied: a link into the root takes
  the name in one exchange with the directory, then the directory is
  renamed under it (a stop between the two leaves the link dangling, the
  collection refused meanwhile, and a run again finishes it). On two
  filesystems the adoption is refused (exit 2) and names the copy.
- **`vectors show`.** Prints the coverage map (09 §9.10): per part of
  the current snapshot the chunks accepted here, whether it is open, and
  — among the live peers whose digests carry a benchmark for the space,
  this peer included — its leader and the end of the leader's grace
  window (04 §4.5); the producers with the signed work of each in the
  trailing work period; the collection's vitality (04 §4.7). An
  inspection: it reads the manifest and the attestations held, and no
  acknowledgement gates it. Rows are written by `vectors import` (a
  bundle accepted, `fetched`), by `vectors export` (this peer's own,
  `local`, accepted once its own ladder has run over it) and by the
  claims in neighbours' digests, which count for nothing (02 §2.5).
- **`index build`.** `--text` builds the text index of every held part
  that lacks one. `--vector` trains the centres when the space has none
  and ships them as a member (02 §2.4); when it has, it labels every
  held vector against the newest version held and never moves a centre.
  *As built (2026-10-08, step 12):* `--vector` builds the local vector
  table's book_id and vector indexes (what `index vector build` did); the
  centres member is not built yet. `--text`, and no flag, exit 2: the
  node's fts stage builds the text index as documents land, and nothing
  rebuilds it on demand. `index vector prune` has no successor: the node
  prunes superseded Lance versions hourly.
- **`records show`, `snapshot delta`.** `records show` reads the current
  snapshot. `snapshot delta` composes the deltas the snapshots after
  `<from>` up to `<to>` already carry (09 §9.4) and prints them as one
  `delta` object; a period between the two not held, or a broken
  `previous` link, is exit 2.
- **`config show`, `config apply`.** `show` prints, per collection, the
  embed mode, the encoder, the reranker and the share settings, each
  labelled `environment`, `files`, `state database` — or `codex` for what
  the space fixes. `apply` replaces each runtime embed-mode override by
  the file's value, as the node does at start, and names (exit 1) a file
  the node refuses. *Amended 2026-10-25 (built):* `--set KEY=VALUE`,
  repeatable, names a collection and writes its file first, through the
  file's one writer — the Library's, so the embed-mode and sharing
  controls and `--set` leave the same bytes (app/engines/collection_file.py) —
  then applies it. The keys are the file's editable values, as `config
  show` names them: `embed` (`embed_mode` too: `off`, `on-demand`, `all`,
  `p2p`), `share`, `locked` (*added 2026-11-27*), `hidden` (*added 2026-11-28*), `state` (*added 2026-11-29*), `title`, `slices`, `kinds`, `share_slices`,
  `share_kinds` (comma-separated; `all` lifts a narrowing),
  `encoder.url`, `encoder.query_url`, `encoder.api`,
  `encoder.embed_model`, `encoder.query_model`, `reranker.url` (empty:
  no `[reranker]`), `reranker.api`, `reranker.rerank_model`,
  `reranker.window`, `acquire_enabled` (*added 2026-11-25*: `false`, the
  node fetches nothing for this collection from its origin — what is there
  is still scanned, parsed, indexed and embedded; `true`; `default`, the
  line removed and the collection's kind decides — it was written into a
  file by hand before, and a from-scratch collection must not need a hand.
  *Amended 2026-11-26*: `false` takes effect AT ONCE — a fetch already
  running, the corpus's or an archive's, ends at its next unit as a pause
  ends it, what landed kept and nothing marked failed; until then the
  switch was read only where a fetch starts, and one went on for 4 min 45 s
  after it),
  and for an annotations collection `method`
  (2026-11-12: the method the node re-runs, `wikipedia-versions`; empty:
  none; refused where the method did not make the claims and they are
  not of its kind, since its output becomes the whole claim set —
  2026-11-13; the Library's card sets it with a checkbox). Never `codex` or `source` (§7.8). The values are set
  together, the file rendered whole and loaded back by the node's own
  loader before it replaces the old one: an unknown key, a malformed
  value, a model its URL does not name, `share = true` on a never-share
  collection, `embed = p2p` with `share = false` in one call, or `--set`
  without a collection is exit 2 with nothing written, the keys named.
  `embed = p2p` alone turns sharing on and `share = false` alone under
  `p2p` takes the mode to `all`, as the Library does after asking (§7.8);
  the output names what else changed. A collection the node refuses for
  naming no encoder is given one this way. The file's comments do not
  survive the rewrite.
- **`check`.** Runs the plan (03 §3.2) with the seed given or a fresh
  one. A check's outcome is `pass`, `fail` or `inconclusive` (03 §3.1);
  the first two yield an attestation (09 §9.8), signed when this peer
  has a key and stored in the collection's state directory; without a
  key the report counts on this peer alone. `records check` is `hold
  check --checks roots,records[,records-vs-origin][,origin-seal]` and
  nothing else — `records` (03 §3.2) is the only local check that proves
  what is inside a part rather than that the file matches the snapshot,
  and leaving it out made `--sample F` on this command affect nothing
  unless `--origin` was given. `--sample F` raises the plan's sample for
  this run and cannot
  lower it; the attestation records the sample actually taken.
  `--origin-mib N` raises what `records-vs-origin` may read of the origin
  for this run — 256 MiB by default — and cannot lower it either (03 §3.2).
  *Added 2026-11-17:* `records check --shards SLICE/NNNNN …` (or one
  comma-separated list, as `hold check --shards` takes it) runs every check
  on the parts named, in place of the seeded sample — an operator verifying
  chosen parts, e.g. one dump-layer part of each wiki; the slice is written
  as the snapshot names it (`lang=en/pages=12M/00042`), and a name the
  snapshot does not list is said, never skipped silently. The bound still
  applies to what the named parts reach. `records-vs-origin`'s report says,
  per layer and per group of the origin (wikipedia: archive or dump, and the
  wiki), how many sampled records were compared and why the others were
  not; a layer of which none was compared is said first (03 §3.2).
  *Added 2026-11-18:* a dated dump that is ONE bzip2 stream (wikidata's
  `all.json.bz2`) is asked by its blocks: with no `--origin`,
  `records-vs-origin` fetches by Range only the compressed blocks around
  each sampled record and compares them with the copy's (03 §3.2). The
  copy's block index is built first where it is missing — on the cores the
  node allows, resumable (a stop exits 130 and the next check goes on from
  where it stopped), placed on the fast cache. By hand the copy is the
  collection's corpus (its file's, else `<root>/<name>/origin`) and the
  index is built whole; the nightly check (`--origin-else`) builds it for at
  most an hour a night and, until it is whole, re-parses the kept copy and
  says so. `--origin <the kept copy>` is still INCONCLUSIVE "kept copy".
- **`key`.** `create` writes a new seed at `NODE_KEY_PATH` in the form
  of 09 §9.2, refuses to overwrite one, and prints the public key; a key
  file readable by anyone but its owner is refused at load, never
  repaired. There is no rotation: a lost key is a new key, and the old
  one's standing does not transfer. The trust list is peer-wide: `trust
  <key>` allows, `--deny` denies, `--remove` deletes the entry, and
  `--restore` lifts a burn (03 §3.5) — the one state a command never
  creates, only a proof of forgery does.
- **`share <collection>`.** Records the shared set in the collection's
  file (§7.8), hashes the members (09 §9.16), announces them under the
  keys of 04 §4.2, and returns; the node serves. With the node not
  running, exit 0 with a notice that nothing is served yet. What it
  publishes is exactly what `hold collection show` lists as held, never
  more, and nothing of a copy that is refused or in quarantine (03
  §3.6): what this peer has not tested it does not offer. `--stop`
  (the Library's SHARE box unchecked) withdraws the announcement and serves
  nothing new; the transfers under way finish first — libtorrent's graceful
  pause, each torrent removed once no peer is left and at most 10 minutes
  later, its files kept until then (operator, 2026-11-01:
  app/acquire/seeding.py `drain`). It refuses (exit 2) a
  `never-share` collection and announces a `restricted` one to trust-list
  peers only (04 §4.4). Sharing is automatic after a completed fetch for
  a `public` collection unless its file says `share = false`.
- **`share fetch`.** Takes `codex.json`, `snapshots/*` and
  `LICENSE-TERMS` first — the members a peer may hold before an
  acknowledgement — then the members named; pieces are checked against
  roots and parts promoted from staging as 04 §4.3 says. What arrived
  is what `hold collection show` then lists as held. `<collection>` is a
  collection id or a lineage id (§7.6); who is asked, in order: `--from
  ADDRESS`, a peer given by hand; the neighbours whose digest lists it;
  the `[peers]` list, blind; and with `--dht` the DHT under the
  collection and lineage keys of the current snapshot id and the eleven
  before it (04 §4.2). The Codex comes with its chain and the snapshot
  with its chain, each link checked by hash (09 §9.4, §9.9); a peer
  whose bytes hash otherwise than its digest advertised is a liar and
  banned for a day (04 §4.2), and the next peer is asked. A snapshot
  with no verified signature waits in `state/staging/` and is not
  promoted (09 §9.4). `--encoder URL` goes into the collection's file
  as `hold collection create`'s does; without it the file names no
  encoder, and the copy is held and shared but not embedded or searched
  until the operator adds one (§7.8). `--name` is the local name. No
  peer known is exit 2; every peer down is exit 3. `--slice` and
  `--kinds` are written into the collection's file (§7.8), joined with
  what it already says — no `--slice` means every slice, `"all"` — as is
  `share = true` for a public collection, since sharing is automatic after
  a completed fetch (04 §4.3; until 2026-10-19 the file said `share =
  false`, and a fetched copy's records and bundles were offered to nobody
  until `share <collection>` was run by hand) — and
  the node's worker fetches what the SHARD lacks of them at its next
  beat, member by member: `LICENSE-TERMS` first and, for a yellow or red
  collection, nothing else until the acknowledgement is recorded
  (04 §4.4); each file by the torrent whose infohash the snapshot gives,
  into `state/staging/`, its pieces root computed and compared to the
  snapshot's, then one rename into the SHARD and the holdings mark
  (04 §4.3). `--here` fetches the members in this process instead, for
  a node whose worker is not running; it takes the collection's lock
  (§7.7). The worker fetches without being asked, too: a `snapshot`
  event (09 §9.9) announcing a snapshot newer than the one held here is
  answered by pulling it, with its chain, from the announcer — a peer
  whose digest gave its address — and the members follow at the next
  beat. The attestations the sharer holds for the collection come with
  it, by `pull attestations` (04 §4.2), and the worker pulls them again
  once an interval from every neighbour whose digest lists the
  collection, from the newest one held here less one interval: an
  attestation travels as an event forwarded once and kept seven days, so
  a peer that joined after a check never received it and could not
  contribute (2026-10-19). *(Flags added 2026-10-06 with migration step
  9d; the worker's pull 2026-10-07; the attestation pull 2026-10-19.)*
- **`share contribute`.** Chooses parts by 04 §4.5, on a collection
  whose `roots` and `chunks` pass on the parts this peer holds (a
  `records-vs-origin` attestation is no longer required, 2026-11-01);
  then `hold
  vectors build`, then `share` of the bundles. While either embeds it
  holds an ENCODER LEASE in `state/node.sqlite` (renewed per batch,
  expiring on its own; *amended 2026-10-19*), so the worker's sweep of
  idle embedders leaves the model alone — a GPU-bound backend reads idle
  by CPU while it embeds. `--once` first bundles
  the vectors this peer already holds for every open part it does not
  lead (04 §4.5, amended 2026-10-19: no GPU beyond the challenge rows;
  one read of each such part's records), then takes the parts this
  peer currently leads, builds and shares them, and exits instead
  of looping until stopped. The worker runs the same pass without the
  build as its PUBLISHER for every shared collection it runs (§7.8,
  *amended 2026-10-19*); the command is for a node whose worker does not
  run the collection, since both need its writer lock. A bundle is announced with its event only
  where this peer SERVES the collection — `share = true` in its file and
  a mode that seeds; otherwise it is accepted here, listed under the
  digest's coverage, and offered as a member once this peer serves
  (04 §4.5, amended 2026-10-19). Exactly: the open parts of the current
  snapshot are read off the coverage map (09 §9.10), the live peers off
  the digests (a benchmark for the space, this peer's own from its
  statements); the top of the ordering leads, its window running from
  the later of the part's first opening here and its last accepted
  bundle, the next in line taking over when it runs out with no bundle,
  its own window starting there, and the top again when every window
  has run out. Each part led is built, exported into
  `state/bundles/<space>/<slice>/<n>/<id>/`, passed through this peer's
  own ladder (T0–T2; T3 is for another key's encoder), accepted in the
  map as `local`, and announced with a `bundle` event; one refused by its
  own ladder is kept and not announced. Without `--once` the pass repeats
  every `--interval` seconds (default 900) until a signal, which finishes
  the batch in flight and exits 130 (§7.7). It takes the collection's
  lock (§7.7), so on a node whose worker runs it the collection is paused
  first. A restricted or never-share collection is skipped: its bundles
  would leave for nobody. The receiving side is the worker's: a `bundle`
  event for a collection held here, acknowledged and in use, has its
  four files fetched by the torrents the event's file list gives
  (09 §9.9), each checked against its root, the bundle judged by this
  peer's ladder with T3 skipped (no encoder is asked in that thread; the
  chunks land *unverified here*, 03 §3.5, for `vectors check` to
  confirm), its vectors merged, its coverage row accepted as `fetched`,
  and the bundle kept under `state/bundles/` where the seeder serves it
  — every completed fetch makes the fetcher a sharer (04 §4.3). One the
  ladder refuses is set aside and said. Duplicates are checks (04
  §4.5): a second compliant bundle over chunks this peer already holds
  vectors for is compared against them — cosine per chunk against the
  space's tolerance — and the comparison is published as a
  `vectors-sample` attestation naming both producers; the first accepted
  vector stays what is stored and searched, the rest of the second
  bundle lands. A `flag` event has the attestations it names pulled
  from the announcer and kept, where the trust level reads them: a
  stranger's failure is a claim until this peer reproduces it or a
  second key says the same (03 §3.6); a `codex` event's chain enters
  the catalogue (`share peers show`). *(2026-10-06/07, migration step
  9e.)*
- **`share attest`.** Runs `hold check` with the named checks and a
  fresh seed and publishes the resulting attestations as events (04
  §4.2). It never republishes an old one: the attestation ids published
  are recorded in the node's state database, and the events wait there
  for the worker's beat to forward to every neighbour. The receiving
  side is the worker's too: an `attestation` event that arrives for a
  collection held here, whose payload verifies as an attestation of it
  (09 §9.8), is kept at the attestation's path beside the catalogue,
  where the copy's state, the trust level and vitality read it (03
  §3.6; 04 §4.7); one for a collection not held here is not kept. Takes
  `hold check`'s flags (`--checks`, `--seed`, `--sample`, `--snapshot`,
  `--origin`). `--republish` runs no check: this key's held attestations
  that no event of this peer ever carried are published now, once each —
  for a check that ran before the peer had neighbours, whose attestations
  a newcomer would otherwise have to pull (above). *(2026-10-06, migration
  step 9e; `--republish` 2026-10-19.)*
- **`share peers`.** `add` is one of the two bootstraps, beside
  `platform.toml [peers]` (§7.8) — it writes that list, each address
  once, and with `--key` pins the address to a key (04 §4.2: a digest
  from that address under another key is discarded and logged). A peer
  given by hand receives this peer's digests from the worker's next beat
  and is a neighbour from the moment its own digest arrives: a neighbour
  is a key at an address (09 §9.9), and an address alone has no key to
  list. *(Amended 2026-10-06; it read "a neighbour until three digest
  intervals pass without a digest from it", which named a neighbour with
  no key.)* `show` lists the peer list and every peer heard from — whether
  it is a neighbour now, its ban, and what its last digest says it holds;
  and the catalogue — every Codex announced by a `codex` event, held
  here or not, by id and lineage with its title for display (08 §8.2:
  a name decides nothing).
- **`ask`.** `search` returns the result of 05 §5.3; `lookup` and
  `traverse` are the MCP tools `louise_lookup` and `louise_traverse` of
  05 §5.4, one to one, and `search` is `louise_search`. `chat` needs
  `CHAT_URL`; `serve` needs nothing but what is held. `pdf` (*added
  2026-11-11*; operator: the Ask page's saved PDF "available through the
  other interfaces too") is `chat`'s answer saved as the Ask page saves it.
  The PDF holds the question, the answer and every reference with the link
  to its original source, on `--paper a4` (the default) or `letter`, written
  to `--out` or the page's file name here, in `--answer-lang` (an ISO
  code; default: the question's language). Over HTTP it is
  `POST /api/ask/pdf`: a question Louise answers, or, with `answer` and
  `references`, a client's own answer laid out the same way. Over MCP it is
  `louise_pdf` (05 §5.4, amended). The links to this node's reader use
  `[node] address`; with it unset they are left out (app/ask/ask_pdf.py).
- **`node start`.** Each round gives every held collection its turn at
  the stages of 06 §6.6, in that order — fetch, build, snapshot at the
  cutoff, embed (under rendezvous when the node shares), index, check by
  the plan, share — calling the same functions the commands call and
  nothing else. A collection that refuses to start is skipped and says
  why (§7.8). The node is in one of four **modes**, and a mode is a
  statement of what it does (operator, 2026-09-19):

  | mode | fetches | seeds | parses | indexes |
  |---|---|---|---|---|
  | *paused* (`pause`) | — | — | — | — |
  | *seeding only* (`--seed-only`) | — | yes | — | — |
  | *download and seeding only* (`--acquire-only`) | yes | yes | — | — |
  | *running* (`resume`) | yes | yes | yes | yes |

  Parsing is reading what was fetched: the scan of the origin into the
  state database, `records build`. Indexing is the text index, the vector
  index, and taking in vectors others computed. In *download and seeding
  only* what lands is scanned when the node runs again; until 2026-09-19
  that mode also built, which is parsing under a name that says download.
  A scan already running when the mode changes ends at its next unit
  (§7.7). **Embedding is not a mode's business**: it happens only where
  everything runs, and there each collection's own `embed` setting
  (§7.8: `off`, `on-demand`, `all`) decides it. No mode changes that
  setting and none is changed by it. `stop` ends the daemon at its units
  (§7.7), exit 0.
  `pause` and `resume` are runtime overrides: they live in the state
  database and survive a restart until `resume` (§7.8).
- **One card: the Library's page, `hold collection show --card`,
  `GET /api/hold/collection/show?card=true`.** *Added 2026-12-19
  (docs/notes/architecture-layout.md §5.5).* What a collection's card says
  beyond its stages — the fetch, the archive, the queue, the pictures and
  the descriptions, its encoder and gates, what holds it, what it shares —
  is assembled once, in `app/node/collection_card.py` (`card`), and every
  surface gives that function's result: the page renders it, the command
  prints it under `card`, and the command's route returns it. The page's
  process keeps the counts (it scans behind the request, stores the count
  in the manifest and samples the rates); A COMMAND'S CARD ONLY READS — it
  opens the manifest read-only, begins no count, keeps no sample — so its
  counts are the stored ones with their age (`counts_age`), and
  `not_counted` says in plain words what it could not count and what
  counts it. An annotations collection's card is its own (no stage, no
  encoder); a tree that is not this node's (`--root` elsewhere) has no
  card and the command says so: a card is the node's reading of its own
  collection. The pages and the API may not query: the functions of
  `app/surfaces/web.py` and `app/surfaces/api.py` that still run SQL are a list that only
  goes down (`tests/test_collection_card.py`).
- **One status: `node show`, `node health`, `hold collection show`, the
  Library's card, `/api/status`.** *Added 2026-11-07 (operator: "The
  interface with which a model status is queried must me common, as the
  fetching, parsing, indexing and embedding").* A collection's status is
  defined once, in `app/hold/status.py`, and every surface reads it. Per stage
  (fetch, parse, index, embed): **target** (in scope, less the documents
  the origin gave no text for — and for embed, less those *declined*,
  `embed_done = -1`, not embedded here by choice), **done**, **waiting**
  (cleared the stage before, not this one, no error: what the worker's own
  selection takes), **errored** (at the stage with an error: out of every
  selection, never waiting), **blocked** (stopped by a stage failure, here
  or upstream), **superseded** (not done here, the earlier version still
  held — its text in the lexical index, its vectors in the table — and
  searched until the stage redoes it; the card draws it grey,
  "present but not active", operator, 2026-11-07 — for embed, held to
  that: a command that deletes a document's last vector sets its version
  back to 0, a vector store holding no row counts none on every surface,
  and `dev superseded-repair` repairs a state database written before,
  2026-11-07) and, for embed,
  **reembed** (done at an older embedding version, which the worker takes
  again). What holds a stage is one list in one order — the node's mode,
  the collection's own pause, the node profile, the embed setting, the
  licence, the copy's state, the vector store's floor — each said in one
  sentence, the same on every surface; a single-line surface names the
  first that blocks, else the first that holds. Two costs, one
  definition: the card and `/api/status` read the full scan (cached; the
  card says how old), `node show`, `node health` and `hold collection
  show` (its `status` key) count live along the state database's index,
  capped; where both are exact they are the same number, and what the
  index cannot see (a re-embed; a version above the bound) the live count
  takes from the last full count and names that count's time
  (`from_scan`). *What changed with it:* `node show` and `node health`
  call a collection paused on its own held at every stage (they said
  running), say the mode and `embed = "off"` in the card's sentences, and
  count a re-embed beside the embed stage's waiting; the card's
  "awaiting the encoder" takes the worker's selection exactly (parsed,
  indexed, then new or older-version); `/api/status` keeps its shape and
  takes the card's counts — up to the card's recount interval old, where
  it scanned on every request — with `errors` as blocked plus not
  indexable.
- **`node freeze`, `node unfreeze`.** *Added 2026-11-07* (operator: "no
  updated are fetched and it stays as it is (you can still embed locally)";
  docs/notes/collection-freeze.md). A frozen collection keeps the version it
  holds. Its fetch stage does nothing — a fetch already running ends at its
  unit (§7.7) —, its origin is not scanned, so no document is re-opened or
  added because a file changed on disk, and nothing is taken in from peers:
  no member, no newer snapshot, no bundle. Each is a deferral, said in the
  collection's log, never an error on a document. Everything else runs on
  the version held: parsing, indexing, local embedding of what is pending
  (under `p2p` as under `all`: it takes no bundle in, so it leaves no part
  to a leader, and leads none, 04 §4.5), search, the plan's checks. Shared,
  it serves and announces only its ALIGNED parts (04 §4.3). It is not a
  pause, which runs nothing, and not a daughter: no Codex is written and no
  id changes (02 §2.7). The two compose by the stricter, each with its own
  command. `unfreeze` resumes everything, and the worker asks the fetch and
  the scan the freeze held back. `freeze` refuses (exit 2) a name this node
  holds no file for. Who froze and when is recorded as for `pause`, and
  read by `node_state.frozen_since`. A command a person types — `records
  fetch`, `share fetch`, `records build` — is not stopped: freeze governs
  what the node does on its own. *In the Library (added 2026-11-08):* a
  frozen collection's card carries a *frozen* badge, and its Details line
  says since when and by whom where the history records it — one sentence,
  app/hold/status.py `frozen`, from the record the worker reads (invariant 10).
  Its Options carry *unfreeze…*, beside *resume* and admin only like it,
  behind the card's warning of what it gives up (the version held); it
  posts `/admin/library/<name>/unfreeze`, which calls `node_state.set_frozen`
  as `unfreeze` does, recorded as the Library's. Freeze is not offered
  there, as pause is not: both are the operator's choice on the command
  line (RULE 2); the card offers the way back.
- **`node title show`, `node title set TEXT`, `node title reset`.** *Added
  2026-11-11* (operator: "The label on top left is 'Project Louise',
  customizable is the settings"). The node's title: the label at the top
  left of every page, the browser tab's name and the header of a PDF saved
  from Ask. It lives in platform.toml `[node] title` (§7.8), "Project
  Louise" when unset. `set` writes that one line and keeps every other line
  of the file byte for byte, reading the file back as the node reads it
  before replacing it. `reset` removes it. Every page shows it at its next
  load, with no restart (`app/store/site_title.py`).
- **`node streets show`, `node streets ack`, `node streets get`.** *Added
  2026-12-26* (operator: "add the streets from OpenStreetMap"; 06 §6.5). The
  street map behind `/api/ask/streets`. `ack` records the acknowledgement of
  its licence (the ODbL 1.0, laid as `<LOUISE_ROOT>/streets/TERMS.txt`); before
  it `get` is exit 2 and fetches nothing. `get` fetches the newest map, ~70 GB,
  under the node's network budget, then removes the one before; stopped, or cut
  off (exit 1), it goes on where it was when run again. It keeps 20 GB of the
  disk free, or is exit 2: `<LOUISE_ROOT>/streets` may be a link to a larger
  disk. The whole world is fetched, never a region, so the origin learns nothing
  of where a reader is. It is not renewed by itself.
- **`node roads show`, `node roads ack`, `node roads get`.** *Added 2026-12-26*
  (operator: "yes, build the route to a destination with BRouter"; 06 §6.5). The
  roads behind `/api/ask/route`, ~10 GB in 1,142 files, under
  `<LOUISE_ROOT>/roads`. As `node streets` in everything else: `ack` before the
  first byte, `get` resumed where it stopped, the ones before kept until the new
  are whole, 20 GB of the disk left free, no region, not renewed by itself. They
  are made anew every week; ones that change while they are fetched are fetched
  again.
- **`node identity show`, `node identity set TEXT`, `node identity reset`.**
  *Added 2026-12-08* (operator: "Implement the default peer id identity and
  the customized identity"; 06 §6.2). The name this node declares to an
  origin that asks who is fetching — the User-Agent (with the project's
  contact URL and the client library), NCBI's `tool` (spaces as `_`). It
  lives in platform.toml `[node] fetch_identity` (§7.8); unset, it is the
  node's peer id, and "Project Louise" on a node with no key. `show` prints
  the name, where it comes from, the User-Agent it makes and the peer id;
  `set` writes that one line (printable ASCII, at most 100 characters: it
  travels in an HTTP header) and keeps every other line of the file byte
  for byte, reading the file back as the node reads it before replacing it;
  `reset` removes it. In force at the next request in every process, with
  no restart; a torrent session's trackers hear it at its next start
  (`app/store/fetch_identity.py`). The Network tab's "Identity to origins" panel
  shows and sets the same line (`POST /admin/network/identity`, admin
  only).
- **`node speech show`, `node speech set`.** *Added 2026-11-07* (operator:
  "voice support in Louise's web GUI, after the node's speech models run on
  the GPU"). The Ask page's microphone and speaker run on the node's model
  server (CHAT_URL's), with models that are the NODE's choice, never a
  reader's (RULE 2): `--stt` speech to text (`POST /v1/audio/transcriptions`),
  `--vad` voice activity (LocalAI's `POST /v1/vad`), `--tts` text to speech
  (`POST /v1/audio/speech`), `--voice` an admin's voice for every language
  (unset, the server's first voice profile), `--admin-voices "it=<voice>"`
  an admin's voice in a language, before `--voice` (*amended 2026-12-08*,
  operator: "keep admin's choice of Philippe for italian"), `--synthetic "it=<voice>,
  en=<voice>"` the synthetic voice of each language that every other reader
  hears (*amended 2026-11-16*, operator: "limit the cloned voices to the
  admin account … For the users account allow only synthetic voices
  according to the language spoken"; unset, the answer is read aloud to
  admins only). One resolution (`app/ask/voice.py`
  `settings`) for every reader of them. A model unset is a voice the page
  does not offer: no button, nothing asked; `show` says why, with the
  `set` that supplies it. `set` writes desired state into the file
  (§7.8), not the database: the page offers what the file says at its next
  load, with no restart. The browser opens a microphone only for a page
  reached over https or at localhost; `show` says so.
- **`node speech synthetic <lang>`.** *Added 2026-11-27* (operator: "Add a
  spanish voice"; the rule of the same day: "Anything requiring a manual
  edit because not covered by the API goes back to architecture for
  implementation or fix" — on 11-24 the it, en, fr and de voices were made
  by hand calls to the model server). One command makes a language's
  synthetic voice (app/ask/synthetic_voice.py), also `POST
  /api/node/speech/synthetic` with `{"lang": "es"}`:
  1. the `--tts` model reads the language's fixed sentence with NO voice (the
     request's `voice` absent: no person is in the clip);
  2. the `--stt` model hears it back, and its words must be the sentence's;
     a draw that fails is discarded and said, and another drawn;
  3. the clip is recorded as the voice profile "Synthetic <lang>" on the
     model server, its description saying how it was made;
  4. `[speech] synthetic_voices` gets the language's voice, the others kept;
  5. one short synthesis in the voice has the engine encode its clip.
  `--candidates N` makes "Synthetic <lang> A", "B", … (the first letters no
  profile holds) and sets none, to be chosen by ear (Italian's is
  "Synthetic it C", the operator's choice of 11-25); `--use NAME` sets the
  one chosen and makes nothing. *Amended 2026-11-27* (München: three
  no-voice draws were one voice, the model's default speaker): candidates
  are DESIGNED, as Italian's were on 11-24 — the first N of its six designs
  ("male, elderly, low pitch" … "male, elderly"), each sent as the
  request's `instructions` — and `--designs "…; …"` gives them (one design
  makes one voice and sets it). The sentence
  is Louise's for it, en, fr, de and es; for another language `--text`
  gives it (and `--tag` the profile's region, es-ES). A profile is never
  replaced or deleted here: a name already held is refused, naming `--use`.
- **`node resident show`, and the resident set.** *Added 2026-11-08, a
  TRIAL* (operator, option A: "keep every model Ask uses resident on the
  card"; "The load all is a test"; "It applies to any collection, on demand
  or all embedding preloads the model. Chat, speech, rerankers, madlad are
  preloaded too, nothing is evicted only because it's idle, only if space
  is claimed."; app/engines/resident.py). The worker preloads the models a
  question meets: the chat model (CHAT_URL), the translation model
  (TRANSLATE_URL), the reranker every served collection names, the encoders
  — document and query model — of every served collection whose embed is
  `on-demand`, `all` or `p2p`, and the `[speech]` models. The set is the
  system's, from the resolutions the question path itself uses; nobody
  types it (RULE 2). A collection refused, paused (`node pause
  <collection>`) or on `off` is not in it: its query encoder loads at its
  first search (a switch to `off` drops it from the set at once).
  PRELOADED, NOT PINNED: the reclaimer evicts the least-recently-used model
  when space is claimed (operator 2026-11-08) — the operator's own load, a
  corpus encoder's load-time peak — so a load never fails for a model Ask
  keeps. Every minute a model of the set that is not loaded is loaded, one
  at a time, each bounded by its load bound, IF IT FITS: its last known
  size (LocalAI's `size_vram`; never seen: loaded) under threshold × total
  − used, the card as the GPU probe reads it, the threshold LocalAI's
  `memory_reclaimer_threshold` (else 0.95). Otherwise it waits, said once
  ("stays unloaded: the card has room for it only after space is given
  back"). One the keeper loaded and finds evicted again within 10 min
  waits 10, 20, 40 min … at most 2 h, said each time. Paused or seed-only
  — the node's mode or a profile's — preloads nothing ("the node suspended
  because the operator needs the GPU", 2026-10-23); running and
  acquire-only preload (a profile never limits a query). NOTHING IS
  UNLOADED FOR BEING IDLE, in any mode: the worker unloads only a `vega-`
  model no held collection names (a collection removed), LocalAI's idle
  watchdog is off, and a model goes when LocalAI's reclaimer needs its
  space (past 0.95). Two switches in `[models]` (§7.8), both true:
  `keep_ask_resident` (everything but speech) and `preload_speech`. `show`
  reads them, the mode, the set, the budget's file, and asks the model
  server what is loaded and pinned; it writes nothing. The standard
  alternative is LocalAI's own `LOAD_TO_MEMORY`: a list kept by hand,
  loaded once at its start, and skipped under `max_active_backends = 1`
  (app/engines/resident.py).
  THE BUDGET (*amended 2026-11-08*, the node's measurement at 03:25: with
  every collection on on-demand the set was 11 models, 28.3–28.5 GB on the
  32.7 GB card; every load passed the room check, but the compute buffers
  took the card past the 0.95 line and the reclaimer evicted the chat
  model, silero, omnivoice and vega-medcpt-query while idle — one question
  paid two chat cold starts of 11–15 s). What is PRELOADED is fitted first
  to threshold × total − a WORKING MARGIN − an EVICTION PENALTY, the set
  counted AT REST (each model's fewest bytes of `size_vram` seen, as its
  load left it). The margin is the GROWTH: the peak, over the last 6 h, of
  the card's count minus the at-rest sizes of every model LocalAI lists
  loaded — compute buffers grown by requests, loads in flight — sampled
  each beat (none while the keeper's own load runs); 3.0 GiB while nothing
  is measured (the night: ~28.4 GB at rest, the reclaimer reading 95.9 %
  of 32.7 GB = 31.36 GB). The penalty is the feedback a minute's sample
  cannot give (AIMD, RFC 5681's shape): each reclaimer eviction of a
  preloaded model within 10 min of its load adds that model's at-rest size
  at once, and it halves after each 2 h without another. All of it —
  peaks, at-rest and largest sizes, the card's total, the penalty — is
  kept in `state/resident-budget.json`, so a restart keeps it. The set
  fills the budget by priority, first-fit (one on the CPU at 0; one never
  seen at the median of the set's known sizes), by the ONE tier table the
  room's order reads too (`resident.TIER_OF`; amended 2026-12-23,
  docs/notes/room-order.md): (1) chat, translation (MADLAD), speech;
  (2) query encoders, then rerankers; (3) document encoders and every
  other model — within a tier the most recently used first
  (node.sqlite's `encoder_use`, which the translation model's requests now
  write too), the never used after them, smaller first. The loads run in
  that order, chat first. A model out of the budget is not preloaded: it
  loads at its first request and follows the reclaimer's LRU. The budget
  unloads nothing; the room check (on the largest size) and the back-off
  guard each load as before (the back-off's line names the model's tier).
  The event log says once per change which models fell out and why, and
  each time the budget shrinks for an eviction. Its standard is a
  knapsack-style admission by priority, the shape of Ollama's scheduler
  (server/sched.go); LocalAI's own eviction would need a priority per
  model and a size-aware admission upstream (app/engines/resident.py).
- **`node checkpoint`.** *Added 2026-11-07* (operator: "when the limit of
  usage approaches, and you are going to be frozen for more than 2 hours,
  put all the developments on hold and resume the last working state before
  freezing"; app/node/working_state.py, deploy/watchdog/). An agent cannot see
  its own usage limit, so the node keeps the watch. Before a development
  changes anything, the agent runs `save`, naming the host's systemd units
  the development runs; it `beat`s at least every hour. When no beat has
  come for two hours and no declared step (`beat --for`) is still running,
  the host's timer (deploy/watchdog/louise-watchdog.sh, every 10 min) stops
  those units — `louise-…` names only, never the watchdog's own — and
  `watch` restores the node: its mode, each collection's own pause and its
  embed setting, through the functions `pause`, `resume` and `hold config
  apply --set embed=…` use, and nothing else (§7.8). A collection held now
  and not at the save is left as it is; one held then and not now is
  skipped; a freeze, an operator decision, is recorded and never changed.
  Each write names the restore in the mode's and the pause's history.
  Before any of it, the restore stops the steps recorded inside the
  container (`run`, `beat --dev-pid`): stopping a host unit that runs
  `docker exec` does not stop the process it started there (München,
  2026-11-07). A step is named by its pid, command line and start time and
  pid namespace, so a reused pid, or one of another container, is said and
  never signalled; one still running gets SIGTERM — a pass ends its unit and
  exits 130 (§7.7) —, at most 300 s, then SIGKILL, each said. `run` does not
  beat: the agent's beat is the liveness signal. The
  record is `state/working-state.json`, written whole and renamed, every
  change under an exclusive lock (exit 3 while another checkpoint command
  holds it); one that cannot be read is refused (exit 2), never taken for
  none — `save --replace` writes a new one. `watch`'s exits 10 and 11 are
  its own, for the timer: restored, and expired under `--dry-run`.
- **`dev migrate schema`.** Creating the schema of a new state database
  is not a migration and happens on first open. Changing an existing
  schema happens here only; a process that finds a schema other than its
  own refuses to write that collection and says so in `hold collection
  show`. *Amended 2026-10-25 (operator: "… logged and flagged"):* a
  table ADDED beside the existing ones, which no older process reads and
  which changes no existing row, is created on open like a new database's
  — `issues` (06 §6.1) is the one such table; there is nothing for this
  command to do for it, and nothing to refuse.
- **`issues list`.** *Added 2026-10-25 (06 §6.1).* The inconsistencies in
  the origin that the last parse of each document met: `uid`, code and
  detail a line on stdout, the counts per code with each code's meaning
  on stderr first (both under `issues` with `--json`). *Amended
  2026-11-26* (operator, of the orphan images: "Add this check to the
  collections' parsing consistency checks"): `hold check` prints the
  counts per code itself, by default, as its last line — a count, never a
  verdict: it fails no check, and the `--json` form (09 §9.8) is unchanged. `--code` keeps one
  code's documents, read through its index; `--limit` stops after N. A
  code the collection's plugin does not declare is exit 2, naming the
  codes it does. Read-only, no lock. `hold collection show` prints the
  same counts under `issues`, `node health` one line per collection, and
  the Library's card their total; none of them blocks anything — an
  issue is the origin's, flagged for a person to look at, and the
  document stays parsed and served.

## 7.4 The API

The Python API is the same tree with dots:

```
app/surfaces/louise.py   the tree: one function per command, calling the modules below
app/hold/       codex.py  collection.py  records.py  records_fetch.py  snapshot.py  embedder.py  vectors.py  vectors_build.py
                vectors_check.py  check.py  node_key.py  deposit.py  sources.py  annotations.py  carry.py  forget.py  rename.py  certify.py  seals.py
                (`hold issues`: app/store/issues.py, which the build and the node's metadata stage write through too)
app/share/      seeder.py (serve)  fetch.py  contribute.py  attest.py  peers.py  offer.py  deprecate.py  withdraw.py
app/ask/        api.py (search, the routes)  filters.py  facets.py  lookup.py  traverse.py  chat.py  mcp.py
node            app/node/worker.py (the rounds) + app/node/worker_*.py (the stages, the fetch and archive threads, the maintainers, the publishers)
                app/surfaces/api.py + app/surfaces/web.py (HTTP, the pages)  app/store/node_state.py (the mode)  app/node/jobs.py
app/plugins/    base.py  <source>/
```

These are the modules the command tree names, one per noun, and the
listing is that surface rather than a directory listing (*amended
2026-10-25* to the layout the migration left: a noun may span two modules —
`vectors.py` and `vectors_build.py`; *amended 2026-12-19*: `node` is a
package since the modules went to their layers, below, and the worker's one
module is its loop and ten parts): a
module that backs no command sits beside them (`hold/shard.py`, the
member names and roots of 09 §9.16, which `records`, `snapshot`, `check`,
`serve` and `fetch` all read) and is free to exist, but it never becomes
the place a command's behaviour lives.

**The layers** (*amended 2026-12-18*; operator, on
docs/notes/architecture-layout.md: "D plus import-linter"). Every module
under `app/` is in one of seven layers, and a module imports its own
layer and the layers BELOW it — at the top of the file or inside a
function:

| | Layer | What it is |
|---|---|---|
| 6 | **surfaces** | The command tree, the HTTP routes, the pages, MCP. Each parses, calls one function below, and renders. |
| 5 | **node** | The daemon: the rounds, the stages and maintainers, the job queue, health. It adds no operation of its own (§7.1). |
| 4 | **share**, **ask** | `share` is a `hold` function plus a transport (§7.1); `ask` is retrieval, reading, chat and voice. They stand beside each other: neither imports the other. |
| 3 | **hold** | Custody with no other peer involved: one module per noun, each verb a resumable change to one collection. |
| 2 | **engines** | The machines that do one kind of work for any caller and know no command: `acquire` with `transfer`, `plugins`, RAGE (docs/notes/rage.md) with the model clients it feeds, `parallel`. |
| 1 | **store** | A node's files (§7.8) and the only code that opens them: the manifest, the node database, the vector table, the lexical index, the derived caches, the configuration tiers. |
| 0 | **format** | Every byte 09 fixes and the pure functions that make it, the plugin protocols, and the plain utilities that know nothing of a node. No file of a node, no model, no network, no pool. |

`app/layout.toml` is the table, and every module has exactly one row in
it. A package's row covers what is inside it; a module inside may have a
row of its own: `hold` is custody, `hold/codex.py` is format, and
`hold/embedder.py` is an engine — RAGE's model work, which rage.md §4
moves into `app/rage` when its code is next changed. A layer is a row in
the table before it is a directory, and since 2026-12-19 it is a directory
too: every module that was directly under `app/` is in its layer's package
(`app/store/db.py`, `app/node/worker.py`), moved by script as the last
stage of that note. THE NAME A MODULE HAD STILL GIVES IT (`app/_moved.py`,
read by `app/__init__.py`): `python -m app.louise`, `app.api:app` and
`from app import db` are what the node's containers, its scheduled lines
and the runbooks say, and no command changes.

The check is import-linter's `layers` contract, generated from the table
(`python -m tools.layout`, `tests/test_layout.py`). A new module with no
row fails it, and so does a new import that points upward. *Amended
2026-12-19:* where import-linter is not installed — the app's own image —
the same command reads the imports from the files and gives the same
verdict itself, saying that it did, so the rule is checked in every image;
a test holds that reading to the tool's own graph. The imports
that break the rule — 142 upward, and 15 between `share` and `ask`; 144
upward on the day it was written, 2026-12-18 — are listed in the table as
a DEBT THAT ONLY SHRINKS: an entry whose import is gone must be deleted
(the check fails on it), and none is added without the operator.

`hold.records.build(collection, snapshot)` is what `louise hold records
build` calls and nothing else; `share.contribute(collection)` builds the
vectors of the parts this peer leads and announces them; `share
<collection>` writes what is served into the collection's file, and the
worker's seeder (`share.seeder`) serves it — `share serve <collection>`
is its long form. A test that greps for a command's name finds the
function that implements it and the section of these documents that
describes it. Every function is idempotent and resumable: a write is
delete-then-insert on its key, a stage marks itself done only after its
durable commit, and an interrupted run continues rather than
restarting — §7.7 names the unit at which each stage stops.

The **plugin protocol** (§6.1) is versioned; a plugin declares the
version it implements (`protocol_version`), and that version is part of
the platform image the Codex names by digest. "A plugin conforms to the
standard" is therefore a statement that hashes.

The node also exposes `hold` and `ask` over HTTP for the web interface,
and `share` is HTTP between peers by nature; but `hold` is not a
service. Scripts, tests and a peer maintaining a collection alone do not
start a server to build a snapshot.

Over HTTP every command is one route, named by the tree:

```
/api/<surface>/<noun>/<verb>        POST /api/hold/records/fetch    GET /api/hold/collection/show
                                    POST /api/ask/search            POST /api/node/pause
```

`show` and `list` are `GET`; everything else is `POST`. The body's keys
are the command's flags without their dashes; the response is the
command's `--json` output (§7.7). The exit code is the status: 0 → 200,
1 → 500, 2 → 409, 3 → 503, and the body carries `exit` and the message.
A verb that outlives the request answers 202 and runs under the node;
`node show` lists it. So does a verb that SIGNS, asked of the web
process, which holds only the public key (§7.8; operator, 2026-09-29):
`hold collection create` and the Library's bundle export are queued in
`state/node.sqlite` and run by the worker, and `GET /api/jobs/<id>`
follows one. A create waits while the node's mode does not embed. The web interface is a client of these routes and
shows the command line of every action it offers.

*Built 2026-10-25 (operator: "Http api, I choose A"), app/surfaces/api_commands.py.*
One route answers every command of the tree, built from `louise`'s own
parser, so a command added to the tree is a route; an explicit route for
the same path answers first. Positional arguments are keys too, by name
(`{"collection": "pubmed"}`); a list is a flag's several values; `true`
sets a switch. A `GET` (`show`, `list`) runs the command at once — the
CLI itself, in a child process, bounded at two minutes — and the status
is its exit code as above. EVERY `POST` with no explicit route is queued (202) and run by the
worker's command thread, one at a time, in every mode: the worker holds
the key and the locks, and a command may outlive any request. Its job's
result carries `exit`, `status`, `output` (the `--json` object) and
`message`; a command a stop interrupts is queued again (invariant 2). Not
routed: `node start` (the daemon itself), `ask` (its own routes, answered
at once under the user's token), `user` (prints a token once, which a job
row would keep — invariant 8; `/admin/api/users`), `dev` (operator
instruments stay on the command line, RULE 2). Every route takes the admin
token.

*Amended 2026-10-19.* `hold collection create annotations` (§7.3; 02
§2.10) is `POST /api/hold/collection/create-annotations`, whose input
that is not a flag is the claims file: the flags are query parameters
(`name`, `annotates`, `from_snapshot`, `title`, `summary`, `annotator`,
`snapshot`), the file is the raw request body (`application/x-ndjson`,
as the bundle import takes its tar), and `dry_run` is `--dry-run` — the claims checked against the
target snapshot and counted, nothing written, answered at once (200).
Without it the same check runs first (a refusal is the 409 above and
queues nothing), then the create is queued for the worker (202) like
`create` — it signs the first snapshot — but it embeds nothing, so it
runs in every mode. The Library's *new collection* offers the type. `hold
annotations update <name>` is `POST /api/hold/annotations/<name>/update`, the
same way: the whole claim set as the body, or an empty body to check again the
claims held; `dry_run`, 409 and 202 as above.

*Amended 2026-10-20 (operator).* The offer (04 §4.2) is `GET
/api/share/offer/show` — `share offer` — and taking a collection from it
is `POST /api/share/fetch` — `share fetch <collection>` with the flags
as the body's keys (`collection_id`, `name`, `slices` as `"all"` or a
list, `kinds`, `encoder`, `api`, `embed_model`, `query_model`,
`snapshot`). A collection nobody announced, a local name already held,
or encoder keys that do not read are refused at once (409) and queue
nothing; otherwise the fetch is queued for the worker (202), which signs
the pulls, runs in every mode, and `GET /api/jobs/<id>` follows it. The
Library's *Offered by peers* is a client of both.

*Amended 2026-10-25 (CLAUDE.md RULE 2: "A regular user chooses what only
they can know — a local name — and nothing else").* Every Library dialog
asks a local name, plus what only the user has — the source (plugin) of a
new collection, the claims file of an annotations collection — and SENDS
nothing else; the routes keep every key above for the command line and
scripts, and work when only those are given. The node determines the
rest:

- **The encoder** (`encoder`, `api`, `embed_model`, `query_model`, and
  `query_encoder` on create), for a take and a create alike, by WEIGHTS:
  the server is the node's model server (the address its collection
  files share, else `platform.toml`'s `[deposit] encoder`); the models
  are a held collection's in the same space (the same document and query
  weights), else the models on that server whose STATED RUN — a VeGa
  receipt or `Louise-Run`, its description verified against the run id
  (03 §3.3, 09 §9.12) — loads exactly the Codex's `space.encoder.weights`
  (and `space.query.encoder.weights` for the query side). A model counts
  only if its weights digest matches; its name orders which models are
  asked first and never decides, and a model that states no run does not
  count (app/engines/encoder_resolve.py). Where none matches, a TAKE is held
  anyway — its texts and the peers' vectors arrive, embed `off`; its file
  names no `[encoder]`, so it is shown under *Held, not served* with its
  reason and is not searched until one is added (the 2026-09-18 rule
  above stands) — and the answer says in plain words which model to
  install; a CREATE is
  refused (409) in the same words and creates nothing, since a Codex
  holds reference vectors only its own encoder computes (06 §6.6).
  `GET /api/encoders/suggest[?collection_id=]` answers what the node
  decided, for the take dialog to say before anything is queued.
- **The recipe** of `POST /api/hold/collection/create` without a
  `recipe`: the node's own for the plugin, `recipes/<plugin>.toml` (§7.8);
  without one, the 409 says where it goes and that a collection a peer
  offers is taken with none. What the file then takes and spends is the
  node's too: every slice and the default kinds, `embed = "on-demand"`
  (`slices`, `embed` in the body change it; a create given a `recipe`
  writes what the command writes, no slice and `off`).
- **An annotations collection's targets**: `annotates` and
  `from_snapshot` may be omitted — each claim end's uid names its
  target's plugin by its prefix (09 §9.3), the target is the collection
  of that plugin held here (where several are, the one whose newest
  snapshot holds every record named; several still, nothing is guessed
  and the 409 says to name it with `--annotates`), held from its newest
  snapshot, as `hold annotations update` re-checks; a target named
  without its snapshot takes its newest. The title and summary are
  derived from the targets and the claims, the annotator is the claims'
  one contributor (several: the 409 says to give a file with one, or
  `--annotator`). `hold collection create annotations` takes the same
  omissions.
- **What a take holds**: the whole collection, every slice and kind, the
  latest snapshot, embed `p2p` where the encoder resolved and `off` where
  it did not (above).

**Every route is public** (*amended 2026-12-26; the routes are built, the web
interface that calls them is not*; operator,
2026-12-25: strict API only, for the whole GUI; decisions of 2026-12-26:
docs/notes/public-api-amendment.md). The web interface is a client like any
other: it calls the explicit routes of this section and nothing else on the
node, and whatever it can do, a script or the phone client can do the same way.
The addresses of its pages (`/ask`, `/read/…`, `/library`, `/admin/…`) answer
the application's shell and carry no data, once the new web interface is there.
The rest of this document still writes some addresses of before: they answer
too until the old web interface goes, and the tables below name the new ones.

**The names.** An act that is a command has the command's name (above). One that is
not is named under the same tree. A collection is named by the `collection`
key, in the query of a `GET` and in the body otherwise, never in the path; a raw
or multipart body leaves it in the query.

**At once, or queued.** An explicit route answers when the act is written (200),
and the worker takes it up at its next round; sent a key that only its command
knows, it is queued as that command. What signs, or outlives a request, is
queued (202) and followed at `/api/jobs/<id>`. A command with no explicit
route is queued as above. `/openapi.json` describes the explicit routes.

**No version in the address, as LocalAI** (operator, 2026-12-26: "Use the same
LocalAI 's approach"; it replaces the choice of `/api/v1` made the same day). A
route, a key a request may leave out and a key of an answer may be ADDED at any
time, and a client ignores the keys it does not know. Removing or renaming one,
giving it another meaning, or requiring a new one changes the route in place: it
is named and dated in this section, and the web interface and the phone client
are changed with it. An address that goes answers 410 for one release, its
`detail` naming the address that replaces it. `GET /version`, open, states what
the node runs: the platform image (`{"version": "sha256:…"}`), so that a client
can tell that the node changed under it. A command with no explicit route is
the command line over HTTP and changes with the command: the web interface and
the phone client do not call one.

**Kept for the clients that call them**, whatever becomes of the old web
interface: `/v1/…` (OpenAI's), `/api/ask/mcp`, `/api/collections/…` (LocalAGI's),
the peers' messages under `/api/share/` (09 §9.9), `/api/mode` (cron jobs), and
three routes from before the tree, each the same as a command: `/api/control`
(`node pause` / `resume`), `/api/search` (`ask search`) and `/api/verify` (T4 on
demand, 03 §3.5).

**Errors.** Every answer that is not a success is JSON with `detail`: the reason,
in words a reader can be shown. 400 and 422, the request does not read (at 422
`detail` lists the keys); 401, no token, or one that does not admit the caller;
403, the licence is not acknowledged, or the header below is missing; 404, not
held, or hidden from this reader; 409, refused by a rule; 429 and 503, not now:
ask again; 500, it failed. A command's answer keeps `exit` and `message`, and an
`ask` route's `exit` and `error`, beside it.

**A request made with the cookie** that is not a `GET` carries the header
`X-Louise-Client: <name>`, or is refused (403). Another site's page cannot add a
header without the node's permission, which it never gives. `SameSite=Lax` alone
does not stop another service on the same host at another port: to a browser
that is the same site. It is OWASP's custom-header defence. A bearer token or
`X-Admin-Token` needs no such header. The old pages send none: the new
addresses of the tables ask for it from the start, every other from the day the
old pages go.

**Who.** Every route under `/api/ask/` is for a reader the node admits, and
obeys what is hidden from them, the deposit and the licence, by its row of
`app/reader_gives.toml`. `/version`, `/api/login`, `/api/logout` and
`/api/me` are open. The routes kept above have the rule they have. Every other
`/api` route takes the admin token or an admin's. *Enforced by test (tests/test_public_api.py,
tests/test_public_api_admin.py): every address of the tables is built, and none
is built beside them; a cookie request without the header is refused.*

**The new web interface** (`gui/`: React and TypeScript, built into the image)
stands beside the old one under `/app/` until it has replaced every page: the
old address of a page then opens the new one, and `/app/` goes. `GET /app/…`,
open, gives one file with no data in it, whatever the address, and 503 in plain
words where the interface was not built. Every page is built (2026-12-26):
`/app/ask`, `read/<collection>/<id>`, `library`, `archive`, `network`, `system`,
`users`, `connect`, `debug`, `help` and `login`.
*Enforced by test (tests/test_gui.py: it calls no route outside this section;
tests/test_gui_browser.py, tests/test_gui_pages_browser.py: nor do the pages while
they run, and what they read is what the node answers).*

**The phone app** (`phone/`: React Native with Expo, Android; *added
2026-12-26*) is one more client of the same routes, with a bearer token. It asks
nobody for an address: the Connect page's link `louise://connect?node=<origin>`,
opened on the phone, gives it the node's, never a key. The position and the
compass are read while the reader asks for it ("Use where I am", or "Guide me"); then each question
first tells the node where they are (`/api/ask/places`), and nobody else. In a
car, Android Auto shows the guide as a media app, with a map of the places around as its picture, and steers it, and no other app
on the phone may read it. *Enforced by test (tests/test_phone.py; `CarTest.kt`).*

**The addresses.** The old address answers too until the old web interface goes;
then neither it nor the template behind it stays. **†**: a command route
of that name existed, queued (202); its explicit route answers at once (200). An explicit route that is under `/api` already
and is not in the tables stays where it is.

**Reader**

| new | today | what it does |
|---|---|---|
| `/api/ask/<rest>`, same method | `/ask/<rest>`: `relay`, `relay/<id>`, `relay/<id>/events`, `active`, `followups`, `suggest`, `translate`, `translate/stream`, `voice`, `voices`, `voice/name`, `voice/phrases`, `voice/heard`, `voice/fillers`, `voice/fillers/<id>`, `voice/fillers/used`, `voice/report`, `voice/timeline`, `voiceprint` | as today, but `relay`'s `search` is the body of `/api/ask/search` and its `result` event that route's answer, as JSON, not HTML |
| `POST /api/ask/places {latitude, longitude, heading, accuracy, lang, limit}` | none | what is around a position (*added 2026-12-26*, operator: "use the GPS position in questions"): `places`, near and well known first, each with the names sources may call it (`names`, 12 at most), its distance, its bearing and, where a heading is given, its side; `inside`, what the reader is in; `said`, the two in one sentence, which a client sends as an earlier turn of the conversation; `why`, in words, where there is nothing. From the collections whose records say where they are (wikidata); no other service is asked, and the position is neither kept nor logged |
| `POST /api/ask/streets {latitude, longitude, radius_m}` | none | the streets and waters to draw around a position (*added 2026-12-26*, operator: "add the streets from OpenStreetMap"), from the node's own street map (`node streets`, §7.3): `main`, `streets`, `rivers`, lines `[e, n, e, n, …]` in metres east and north of it; `water`, areas, each its rings; `names`, of `main` and of `streets`, which of their lines each name is of (a motorway by its number, a road without a name by its); `credit`, to be written on what is drawn; `as_of`; `why`, in words, where the node holds no map. Small streets up to 4 km. No other service is asked, and the position is neither kept nor logged |
| `POST /api/ask/route {latitude, longitude, to, to_latitude, to_longitude, lang}` | none | the way a car drives to a place (*added 2026-12-26*, operator: "yes, build the route to a destination with BRouter"), on the node's own roads (`node roads`, §7.3), by BRouter in the image. Where to: a name (`to`: "Colmar", "Frauenkirche in Munich"), found among the places of `/api/ask/places`, or a position. `line`, `[latitude, longitude]` each; `length_m`; `seconds`, without traffic; `to`, the place taken, and `others`, up to 4 more of its name, near and well known first; `credit`, `as_of`; `why`, in words, where there is no line. An end no car reaches is taken from the nearest road around it, up to 1 km. Bounded at 100 s, two at once (measured 2026-12-26 on four cores: 425 km 21 s, 781 km 32 s). No turn is announced. No other service is asked, and neither end is kept or logged `turns` (*added 2026-12-26*, operator: "add turn directions to the route"): `[{at, kind, exit, name}]`, `at` the place in `line`, `kind` one of `left`, `right`, `slightly_left`, `slightly_right`, `sharply_left`, `sharply_right`, `keep_left`, `keep_right`, `back`, `roundabout` (its `exit`, by number), `name` the street turned into, where the node's street map knows it |
| `POST /api/ask/pdf` | `POST /ask/pdf` | one body: the page's `mode`, `results` and `reranked_from` are added to it |
| `GET /api/ask/options` | `GET /ask` | what the page offers: collections, annotations, languages, limits, voice, and whether a collection can be searched by its images (`image_search`) |
| `GET /api/ask/document?collection=&id=` | `GET /read/<c>/<id>` | the text, its highlights, footnotes, plates and credits |
| `GET /api/ask/document/screen` | `GET /read/<c>/<id>/screen` | its first screen, to translate ahead |
| `GET /api/ask/library` | `GET /library` | the reader's Library; each card has its `label`, the name pages show, and `fetches` says whether the node fetches in its mode |
| `GET /api/ask/connect` | `GET /connect` | how to reach the node, with the caller's own token |
| `GET /api/ask/skill.md`, `skill.zip` | `/connect/louise-skill.md`, `.zip` | the agent skill |
| `POST /api/login`, `POST /api/logout` | `POST /login`, `POST /admin/login`, `POST /logout` | one login: it takes the admin token too |
| `GET /api/me` | the same | who the caller is, whether they have the debug log, and the node's `title`, which is given to nobody too: a client heads its login page with it |
| `GET`, `POST {recording}`, `DELETE /api/ask/debug`; `GET /api/ask/debug/log?limit=`, `GET /api/ask/debug/download`, `POST /api/ask/debug/timings` | none | the caller's own debug log (below): its state, its switch, its deletion; the newest entries; the whole, one JSON object a line; the browser's own times |

**Library and Archive** (admin)

| new | today, under `/admin/library/<name>/` | what it does |
|---|---|---|
| `GET /api/hold/collection/cards[?collection=]` | `GET /admin/library`, `GET /admin/archive` | every card, or one; each has its `label`. `node_mode` is the mode of use; `run_modes` the run modes: their name, what each does (`says`, `runs`), and why one is refused now |
| `POST /api/hold/config/apply` † `{collection, set: {key: value}}` | `embed-mode`, `embed-slices`, `embed-kinds`, `embed-select`, `share`, `hidden`, `title`, `method` | writes the file's keys, all or none; `null` takes one out (of `share`, `hidden`, `locked` and `embed`, which always have a value, it is refused). A list of `KEY=VALUE` is still taken |
| `POST /api/hold/collection/lock` †, `/api/hold/collection/unlock` † | `lock` | |
| `POST /api/hold/collection/state` † `{collection, state, apply}` | `state/plan`, `state` | without `apply`, the plan, as the command does |
| `POST /api/hold/collection/ask-again` † | `ask-again` | |
| `GET /api/hold/collection/terms` | `terms` | the terms to read, and their hash |
| `POST /api/hold/collection/ack` † `{collection, terms_sha256}` | `ack` | of the text read, by its hash. With the command's `yes`, `web_sources` or `origin_unchecked`: queued, as today |
| `POST /api/node/resume` †, `/api/node/unfreeze` † | `resume`, `unfreeze` | |
| `POST /api/hold/collection/grow/plan`, `/api/hold/collection/grow/run`, `/api/hold/collection/grow/read` | the same | |
| `POST /api/hold/collection/discover`, `/api/hold/collection/reset` | the same | look at the corpus again; clear a stage |
| `POST /api/hold/collection/remove` `{collection, mode}` | `remove` | `retire` or `forget` |
| `POST /api/hold/bundle/export`, `GET …/export/<job>`, `POST /api/hold/bundle/import` | `bundle/export`, `bundle/export/<job>`, `bundle/import` | |

**Network, System, Users** (admin)

| new | today | what it does |
|---|---|---|
| `GET /api/node/bandwidth/stream`, `POST /api/node/bandwidth/override` | `/admin/network/bandwidth/…` | |
| `GET /api/share/seeding/show?collection=` | `/admin/network/seeding/members` | one collection's torrents |
| `GET /api/node/identity/show`, `POST /api/node/identity/set` † | `/admin/network/identity` | |
| `GET /api/node/show` | `GET /admin/system` | gains `system`: the settings in force, the models and modes, health, refusals, the boot report and pins, and `run_modes` as the cards'; `?part=system` gives `system` alone, without counting the collections' waiting work (*added 2026-12-26*) |
| `GET /api/node/log`, `GET /api/node/cards` | `/admin/system/log`, `/admin/system/gpu` | the log; the cards, their models and memory, the name each model is shown by, the share of a card's memory in use and what of it is no model's |
| `POST /api/node/models/set`, `/api/node/modes/set`, `/api/node/pins/clear` | `/admin/system/models`, `/modes`, `/pins/clear-failures` | JSON in and out, where a form was |
| `GET /api/users` | `GET /admin/users`, `GET /admin/api/users` | gains the collections, annotations and voices to choose from |
| `/api/users…`, `/api/guest`, same methods | `/admin/api/users…`, `/admin/api/guest` | |

**Not carried over.** `POST /ask/query` (the relay does it),
`/admin/library/new/preview` and `new/create` (dead), `/admin/system/mode` (`/api/mode` does it), and the routes of one
collection per node: `/api/status`, `/api/stats`, `/api/events`, `/api/scope`,
`/api/discover`, `/api/reset`, `/api/books…`. They are removed with the old GUI,
once the node's access log shows no caller.
Shells with no data: `/help`, `/login`, `/admin/login`, `/admin/network`.

**`/api/mode` is for a cron job** (*added 2026-11-25*, operator: "The mode
shall be selectable through the api as well for cron jobs"): `POST
/api/mode {"mode": "embed"|"query"|"custom"}` with the admin token switches the
node's mode of use as `node mode` does — synchronous, the mode and its run
mode written before the answer, which states the mode, the run mode, the
network choice, the chat model in force and what each mode sets; `GET
/api/mode` reads the same. *Amended the same day* (operator: "Add a 3rd
mode custom"; "The API constrain is only for query mode"; of the network
choice: "set for each embed/query mode, a cron job then simply switches
that"): `chat` is still taken for `query`; called again with the mode the
node is in, it changes NOTHING (`"changed": false`) — a scheduled call
never undoes a pause set by hand, and `node resume` is what goes back to
the mode's own run mode; a real switch brings the mode's own network
choice with it. In query mode, and only there, `/api/control` refuses
`running` (409, saying to switch to embed or custom mode). `/api/status`
states the mode beside the run mode.

**What is not JSON** (*amended 2026-12-26*). Bytes travel as bytes, never base64 inside JSON, and a stream as a
stream. These routes, and no other:

| route | answers |
|---|---|
| `/api/ask/figure` | an image, or its file (below) |
| `/api/ask/pdf`, `/api/ask/pdf/<id>` | a PDF |
| `/v1/audio/speech`, `/api/ask/voice/fillers/<id>` | audio |
| `/api/ask/skill.md`, `/api/ask/skill.zip` | the agent skill |
| `/api/hold/bundle/export/<job>` | the bundle, once its job has made it (JSON until then) |
| `/api/ask/relay/<id>/events`, `/api/node/bandwidth/stream` | Server-Sent Events, each event's data JSON |
| `/api/ask/translate/stream` | one JSON object per line |
| `/v1/chat/completions` with `stream` | OpenAI's stream |

Taken as raw bytes: a claims file and a bundle. Taken as multipart: audio clips.

```
GET /api/ask/figure?collection=<id>&uid=<uid>&hash=<id>
```

answers with the figure's bytes and its `Content-Type` — never base64,
never wrapped: a search result carries a
plate's HASH (05 §5.3) and a client fetches the picture separately, so
that a result stays small however illustrated the book is. Encoding a
1.8 MB plate into JSON would put 2.4 MB inside a search response, and
several of them inside one answer.

It is an `ask` route because it is read-only and returns nothing secret,
and it obeys the same licence rule as the text beside it: a collection's
class decides whether its figures travel at all (04 §4.4), so a
red-class figure is never served, exactly as its text never is. The
peer answers 404 for a hash it does not hold and for one the record
marks `carried: false` — the result object already told the caller
which of those it was, before the request was made.

*Amended 2026-10-25 (operator: "Every plate", 08 §8.7):* every plate is
carried and served, but only a DISPLAYABLE one is answered inline under
its type — `image/jpeg` or `image/png` that the bytes really are, within
16 MiB and 64 megapixels declared in the header. Any other answers `415`
with the reason (type, size) and no bytes, so an `<img>` pointed at it
has nothing to decode. `&download=1` asks for the file: the bytes, byte
for byte, as `application/octet-stream` with `Content-Disposition:
attachment; filename="<hash prefix>.<ext>"` — never inline, never
`image/svg+xml` — for a displayable plate as for any other. Every answer
carries `X-Content-Type-Options: nosniff`.

*Amended 2026-11-26 (08 §8.7, "A preview"):* a plate whose record names
`image/tiff` is answered inline as the PNG PREVIEW this node renders from
it (at most 1,600 px wide), with `X-Louise-Preview` saying so. Where none
can be rendered: `415` with the reason when it is the file's (a cap, a
coding outside the list, a decoder that fails on it), `503` with
`Retry-After` when it is the moment's (every renderer busy, not done in
time). `&download=1` answers the plate itself, as for any other. A plate
that will not be shown is refused on its type and its length BEFORE its
bytes are read, and a download over 32 MiB is sent in pieces, hashed as it
goes, its LAST piece held back until the whole is its hash — a plate that
is not its hash arrives short of the length declared, never whole:
EUR-Lex's largest plate is 565 MB and the web holds none whole. A result's
plate entry for such a figure reads `kind: "img"` with `preview: true`,
its `media_type` and its `size`.

**Two routes are not under `/api` at all** (*added 2026-10-07*): the
documents 09 §9.11 fixes at a certifier's domain, served by the node for
whatever domain fronts it —
`GET /.well-known/louise-certifier.json`, this node's anchor document
(its key from `[certifier]`, §7.8, and the held collections whose Codex
names that key), and
`GET /.well-known/louise-pointer/<collection_id hex>.json`, the pointer
`hold collection certify` wrote. Both open; both nothing but what the
node would gossip.

Who may call what:

- `hold` and `node` routes require the token read from
  `ADMIN_TOKEN_FILE`, presented as a bearer token. With no token file
  configured they answer 401 — never open.
- `ask` routes are read-only and open on the LAN by default, so a guest
  and an MCP client (§5.4) need no token. They return nothing secret —
  and so they never return a deposit collection, which is searched only
  with the deposit token or the admin token. Never-share is not only
  about peers: a guest on the LAN is not the depositor either.

*Amended 2026-10-22 (operator: "a search-only gui (aka user gui). A user
token giving only access to the ask tab").* **Users.** A user is a local
name, a role and a token (`app/ask/users.py`): `user` reaches Ask, the
reader, its pictures and translation, Connect, `/v1` and the `ask`
routes, MCP included; `admin` reaches everything, as the admin token
does. Until the first ACTIVE user exists, the `ask` routes stay open as
above; from then on they need a token, presented as a bearer token (an
OpenAI client's API key, an MCP client's header) or as the cookie
`/login` sets. Login, Help, `/healthz`, the peers' routes and the
well-known documents stay open. A token is printed once, by `user add`
and `user reissue`; only its SHA-256 is kept, in `users.toml` (§7.8).

| command | route (admin) |
|---|---|
| `louise user add <name> [--role user\|admin] [--expires never\|90d\|<date>]` | `POST /admin/api/users` `{name, role, expires}` → `{…, token}` |
| `louise user list [--json]` | `GET /admin/api/users` |
| `louise user role <name> <role>`, `louise user expire <name> <expiry>`, `louise user voice <name> <voice\|none>` (*added 2026-11-11*: the voice the user's answers are read in, a profile `GET /ask/voices` lists; none: the node's) | `PATCH /admin/api/users/{name}` `{role?, expires?, voice?}` |
| `louise user reissue <name>` — the old token dies at once; a revoked user is active again | `POST /admin/api/users/{name}/reissue` → `{…, token}` |
| `louise user revoke <name>` — the entry stays, and its voiceprint | `POST /admin/api/users/{name}/revoke` |
| `louise user remove <name>` — its voiceprint deleted with it | `DELETE /admin/api/users/{name}` |
| `louise user voiceprint <name> [--forget]` (*added 2026-12-09*, docs/notes/speechbrain-stt-and-speaker-id.md §3.3): whether the user has a voiceprint and when it was made, never its vector; `--forget` deletes it. The operator enrols nobody | — |
| `louise user hides [--repair] [--json]` (*added 2026-12-19*, app/ask/hide_lists.py): what each id of the users tab's hide lists is today — held; an id a held collection HAD, lost at a change of id before the lists followed one (its own folder proves it: `.replaced/<old hex>`, `pin-run.json`, `recreated-from.json`); or gone, a forgotten collection's. `--repair` re-points the lost ones to the id their collection has now, through the file's writer; nothing else is touched, and an id nothing held ever had is the operator's to tick again. Read-only without it; exit 1 while a list names an id nothing holds | — |

The person's own: `GET /login`, `POST /login` `{token}` (a cookie for 30
days or until the token expires), `POST /logout`, `GET /api/me` →
`{name, role, expires}`. A dialog never manages users (RULE 2: choices
for operators live in the command line); System lists them, read-only.
The one choice a user makes for their own account is the voice their
answers are read in (operator, 2026-11-11: "Shall a user account can
choose it?"): Ask › Settings › voice, `POST /ask/voice` `{voice}` (null:
the node's), kept as `voice` in `users.toml` and heard by every browser
and client of the account; 409 without an account, where the browser
keeps it.

**SPEAKER RECOGNITION** (*added 2026-12-09*, operator: "Build step 2";
docs/notes/speechbrain-stt-and-speaker-id.md §3.3): off until `[models]
speaker` names a model — then nothing is offered, called or logged. A
reader's own token only (consent is theirs): `GET /ask/voiceprint` →
`{available, account, enrolled, enrolled_at, again}` (and, where available,
the consent text, its sha256 and the recordings' bounds; where not, `why` in
plain words); `POST /ask/voiceprint`, multipart `clip` ×3–5 (16 kHz WAV,
4–15 s each, ≥ 20 s of speech after the VAD) and `consent` (the text's
sha256) → `{enrolled, enrolled_at}`, 422 naming the recording refused;
`DELETE /ask/voiceprint`, whether recognition is set up or not. Kept in
`<LOUISE_ROOT>/state/voiceprints/<name>.json` (0600), never in users.toml, a
log or an answer; swept at each start where the account is gone. A name
changes the greeting, the voice (within the token's) and the reader's own
toggles: NEVER a role or any access.
*Amended 2026-12-26 (operator: "B", a passenger's voice on the reader's
phone):* A COMPANION is somebody with no account who gave their voice on a
reader's phone. `POST /api/ask/voiceprint/companions`, by the reader's own
token: as above with `name` (1–40 letters) and the sha256 of a consent text of
the companion's own (`companion_consents` of the `GET`, 13 languages) → `{id,
name, enrolled, enrolled_at}`; the reader's own name, a voice like the
reader's or like another companion's, and an eleventh companion are refused
(422). `GET /ask/voiceprint` lists them (`companions`: `id`, `name`,
`enrolled_at`, `again`); `DELETE /api/ask/voiceprint/companions/{id}` forgets
one. Kept in `state/voiceprints/companions/<account>/` (0600), compared with
that account's questions alone, named in no log, deleted with the account, by
the sweep, and by `louise user voiceprint <name> --forget`.

**THE USERS TAB** (*amended 2026-11-28*, operator: "on top a drop down
menu to select the user. On the tab the user's first name and name (both
optional), then the admin flag (off by default), the list of the models
with the hide flag (off by default), the list of the annotations with the
hide flag … and the list of the voices"; "every voice disabled by default:
if there is no voice, the read aloud feature is disabled (not shown)";
"I don't want to keep track of synthetic vs cloned"). `GET /admin/users`,
one reader at a time; its first entry is the readers with no account. Per
account in `users.toml`: `first_name`, `last_name`, `hide_collections`
and `hide_annotations` (collection ids, so a rename keeps them; A CHANGE OF
ID CARRIES THEM, *amended 2026-12-19*: a refit, a weights refit and a
pinned run re-point the lists to the new id through their writer, and a
re-creation's successor is listed beside its predecessor from its create
and alone after the swap — `users.follow`; a users file that does not read
refuses each of them before anything is written) and
`voices` (the voices enabled), and `debug` (off by default: the debug log
below; *added 2026-12-26*); `[guest]` holds the same three lists for
readers with no account. `PATCH /admin/api/users/{name}` and
`PATCH /admin/api/guest` write them. A collection or annotations
collection a reader's lists hide does not exist for that reader, exactly
as a hidden one (§7.8 `hidden`): not listed, searched, read nor consulted.
A reader who is not an admin is read to only in a voice enabled for them,
recorded or synthetic alike — the one chosen, else the answer language's,
else the node's default, else the first. THE NODE'S DEFAULT VOICE
(`[speech] tts_voice`) IS ENABLED FOR EVERY READER (*amended 2026-12-08*,
operator: "Make HAL the fallback and default voice for everyone including
admin"; "Yes for everyone; at least one default voice shall be selected,
and by default it's HAL"): the tab shows it on and not to be cleared, and
it is not written into a reader's `voices`, so a new default follows
`tts_voice`. Only on a node that names no `tts_voice` does a reader with no
voice enabled get no reading aloud.
An admin sees and hears everything; the last admin keeps the flag while no
admin token is set. This supersedes the 2026-11-16 rule that a regular
reader hears the synthetic voice of the answer's language.

**The OpenAI-compatible endpoint** names its models (*same amendment*):
`GET /v1/models` lists `louise` — every collection — and
`louise/<name>` for each collection a search may use, so a client that
sends nothing but a model name (Open WebUI) chooses what is searched by
choosing the model; a body's own `collections` wins; `gutenberg-rag`,
the old name, is still taken as `louise`. **`louise-chat`** (*amended
2026-12-05, operator: "Build louise-chat"*; app/ask/plain_chat.py) is the
node's chat model itself, with no search: one model name whatever the
node's mode, answered by the chat model the mode names when the request
comes (`[models] chat_large` in query mode, `chat_small` in embed mode,
`chat` in custom; §7.8), through Louise's own client and so its memory
management (loaded first, room made where the card refuses it, its use
counted). The messages go as the client sent them, a system message
included; its `temperature`, `top_p`, `top_k`, `min_p`, the penalties,
`seed` and `max_tokens` (or `max_completion_tokens`) go as sent, and what
it leaves out the model's own file decides — never the 0.3 of a search's
answer. The answer's `model` names the model that wrote it. NATIVE
FUNCTION CALLING (*amended 2026-12-05, operator: "B"*): the client's
`tools`, `tool_choice` and `parallel_tool_calls` go to the model as sent;
the calls it asks for come back as OpenAI's `tool_calls` — in a stream as
the endpoint's own `delta.tool_calls`, relayed as they come, word by word —
with `finish_reason` "tool_calls"; the client runs its tools and sends their
results as `tool` messages, which go as sent. A conversation over the model's context is a 400
`context_length_exceeded`. An answer the token cap ended says so as
OpenAI does, by `finish_reason` "length" alone, streamed or whole, its text
the model's only (*amended 2026-12-05*: a client's own short cap, an Open
WebUI title, carried "[answer cut: …]" in its text); a stream that broke
(an error, no end marker) says so in its text. Nothing of the conversation is logged:
one event line per answer with its size, time and model. A body with `sources: true` gets the hits the answer's [n] number beside it, `louise_sources` (in a stream, the first chunk, before any word; an OpenAI client ignores the key): one search for both, which the Open WebUI pipe (`deploy/openwebui/`) shows as its sources; and `louise_pdf` (in a stream, the chunk after the last word): the path `/api/ask/pdf/<id>` of the answer's PDF, which `GET` lays out (`?paper=a4|letter`), kept 24 hours in the node's memory, 404 after (*amended 2026-11-11, operator: "The links to the origin are available in the list of the sources"*; docs/notes/ask-pdf.md). And `kind` (`auto`, the default, `facts`, `literature` or `all`; *amended 2026-11-27*, docs/05 §5.4, docs/notes/fact-fiction-search.md), which `/api/search`, `/ask/query`, `/api/ask/search` and MCP's `louise_search` take alike: what the search leaves out before its rerank, answered as `kind_applied`, `kind_by` and `left_out {count, by_basis}`, and recorded in an admin's query trace. And `search_id`, the `X-Louise-Search` header of the Ask page's `/ask/query`: the answer is written from that search's hits instead of searching again (one question, one search; kept 10 minutes; unknown or expired, the answer searches as before). And `style` (`answer`, the default, or `tale`; *added 2026-12-26*, operator: "start the storyteller style"): a tale is told to be heard, at most 180 words on one matter, no list and no heading, from the same sources under the same rules, still cited; what the conversation before it told is not told again. The phone's guide asks for it. **A follow-up is searched standing alone** (*amended 2026-12-09, operator: "A"*; docs/notes/hands-free-voice.md §6 Decision 4A, §10.1): where the conversation before a question holds an earlier question — a `/v1/chat/completions` body's `messages`, or `/ask/query`'s `history`, and `/api/ask/search`'s and the relay's once built (*amended 2026-12-26*, 05 §5.4) (its earlier `{role, content}` turns, oldest first, at most 12; the Ask page sends its last 6) — the question is rewritten to stand alone by the mode's chat model before it is searched (app/ask/condense.py: one call, bounded at 8 s, the standard "condense question" step); the result carries `searched_as` where it differs from the words asked, which the Ask page shows and the answer's sources turn asks, and `condense {by, ms}` wherever a conversation was read; a rewrite that fails or does not read as one question searches the words asked, and says why; and a question of *here*, asked by a client that said where its reader is (`/api/ask/places`' `said`), is never searched without the place's name: where the rewrite failed or changed nothing, the name goes beside the words (*amended 2026-12-26*, operator: "'what happened here?' is used litterally"). A kept search is still named by the words asked. **The Ask page asks through a relay** (*amended 2026-10-28, operator: "the web gui session is not reset by the browser dropping a query … if the query is stuck or dropped I should see a notification"*): `POST /ask/relay` starts its search (`{"kind": "search", "search": <the /ask/query body>}`) or its answer (`{"kind": "answer", "answer": <the /v1/chat/completions body>}`) as a job on the node and returns its `id`; `GET /ask/relay/<id>/events` is the job as Server-Sent Events — a `status` first, then numbered `result`, `delta`, `stuck`, `moving`, `cut` and a final `end` (`done`, `failed` or `dropped`, with why) — from the event after `Last-Event-ID`, so a browser that reconnects loses nothing; `GET /ask/relay/<id>` is where it stands and `DELETE` cancels it. The job runs whatever happens to the connection; it is cancelled when nobody has listened for 120 s (a search never runs for nobody), said to be stuck after 60 s without progress (never cancelled for it), kept 10 minutes after its end for a page that reloads, and its owner's alone (app/ask/relay.py). `/ask/query` and `/v1/chat/completions` are unchanged for every other client. **MCP over HTTP**
(`POST /api/ask/mcp`) is the Streamable HTTP transport with JSON
answers: 202 with no body for a notification, a batch answered as a
batch, `GET` 405 (no server-initiated stream). **Connect** (`/connect`)
shows each viewer how to reach these from Open WebUI, an agent or a
script, filled in with the address they used and their own token.
*Amended 2026-11-03* (operator: "Make a skill or whatever works, add it
to the 'connect to' section"): `GET /connect/louise-skill.md` and
`/connect/louise-skill.zip` give the agent skill (the Agent Skills
format, app/ask/SKILL.md), with the node's address in it and no token.
It says how a model searches with the three tools and how it cites.
The MCP server's `initialize` gives the same text as its
`instructions`.

**The Ask page's question** (*2026-10-28; amended 2026-11-25*;
`app/ask/relay.py`): the page starts its search and its answer as jobs
(`POST /ask/relay`), listens to each (`GET /ask/relay/<id>/events`,
Server-Sent Events) and may cancel one (`DELETE /ask/relay/<id>`). Its
one button is **Ask**, and **Abort** from the press until the question
ends (operator, 2026-11-25: "while a query is in processing I want the
Ask button to switch to Abort to be able to abort the query in case I
change my mind or I want to change the query"). Pressed, the question's
jobs are cancelled on the node — a search at its next checkpoint, an
answer between two words of the model; a call to a model already made
finishes first — and nothing more of them reaches the page, which says
so, keeps the hits and the words it had already shown (the answer marked
as cut short) and leaves the question in its box with the cursor in it.
A job whose start the node had not answered yet is cancelled when the
node names it. A new question asked over one still running (Ctrl/Cmd+
Enter) replaces it, as before.

**Speech** (*added 2026-11-06, -07*; `app/ask/speech.py`, `app/ask/transcribe.py`,
`app/ask/voice.py`). OpenAI's two audio endpoints, relayed to the node's model
server with what only Louise knows. `POST /v1/audio/speech` `{input, model,
voice, language, context}`: nothing in square brackets is read (a citation, in
whatever shape the language writes it), one voice for every language, the
text's language sent as `language`. Where the sentence alone cannot tell its
language, `context` (the answer so far, which the page sends when it shows
the answer in its original language; never relayed) tells it. THE SENTENCE'S
OWN LANGUAGE COMES FIRST (*amended 2026-11-25*, operator: "the
language/country tag must be aligned to the language to speak, otherwise the
voice has always a thick italian accent"): the sentence's where it is clear,
else the answer's (`context`), and only then the `language` the request
carries — the page sends the language the answer was asked in, which is not
always the one it is written in. What is sent is a language's primary
subtag, lower case (`en-GB` → `en`): the engine knows languages, not
countries, and a tag with a region is no language to it. A reader who is
not an admin hears the synthetic voice of that same language. A recorded
voice with no language known is sent `language = "none"`, OmniVoice's auto,
never left to its profile's own tag, which is the recording's language and
read every language with its accent (*2026-11-23*). The model is pinned from the first
sentence until 120 s after the end of the last; a request naming no model
or voice gets `[speech] tts_model` and `tts_voice` (§7.8), and one naming a
voice profile the model server no longer holds gets `tts_voice` too (the
reader's voice, *added 2026-11-11*); 400 for a text that is only citations.
A VOICE'S ENCODING IS MADE BEFORE A READER WAITS FOR IT (*added 2026-11-25*,
operator: "The only voice ping purpose is to do the re-encode for voices
without it cached to avoid the extra delay upon the first usage";
`app/ask/voice_ping.py`): the speech engine keeps a clip's encoding beside the
clip, bound to the clip and to the engine's build, and a voice with none
pays it in its first sentence (0.8 to 3.2 s on the node). Beside the
keeper's beat the worker sends one short synthesis in the voice — `{model,
input: "OK", voice}` — to each voice the node is set to use (`tts_voice`,
each of `synthetic_voices`, each account's kept voice) that it has not
pinged under the engine the speech model is loaded on (its `backend` in the
model server's `GET /system`) with the clip the profile lists (its size, its
length, `updated_at`): a profile new to the node, a clip replaced in place,
every set voice once after the engine changed — and no other. Not a warm,
and not sent because a voice was selected; only while the speech model is
loaded and the node's mode preloads, never under a question. What each
voice was last pinged under is `voice_pings` in `state/node.sqlite`.
`GET /ask/voices` → `{voices: [{name, voice, language}], default, account}`:
the model server's recorded voice profiles, oldest first, the one the node
speaks in, and `{name, voice}` for a reader with an account (§7.4 users);
the Ask page's Settings offer them by name where there are two or more,
the choice kept with the account, else in the browser, and sent as
`voice`. A request naming no voice is read in the asker's account voice,
then the node's. THE PHRASES THAT COVER THE WAIT (*added 2026-11-26*,
operator: "prepare the phrases in the main 5 languages and per voice. Each
time you regenerate the used ones"; `app/ask/fillers.py`,
docs/notes/hands-free-voice.md §7): `GET /ask/voice/fillers?lang=xx`
(`voice=…`, the page's choice; a user's only among the voices their profile enables) → `{lang, voice,
ready: [{id, kind, url}]}`, the clips ready in the voice the reader's
answer is read in, for one of en, de, fr, it, es (any other: none);
`voice` is an opaque id, null where nothing is offered. Per voice and
language one `short` clip (under a second) and one `long` (about two), each
a synthesis of a text of `app/filler_phrases/<lang>.toml`; a pool short of
one is made in the background — the route answers at once with what is
ready — one synthesis at a time, holding no question's claim, started only
while no search, question step or reading has run for 5 s and no
interactive call is live on the node. `GET /ask/voice/fillers/{id}` → the
clip's audio (404: gone, in a voice the reader is not read to in, or not
made under the key the answer would be made under now — the model, its
steps, the voice's recording and the speech engine, which must be known).
*Amended 2026-11-27 (operator: "Make ahead"; the spoken question's
language):* the web asks for every language's pools itself, every 60 s, so
they are made at idle before anyone asks; `GET /ask/voice/fillers` takes
`text=` (the spoken question), whose own language wins over `lang`.
**HANDS-FREE** (*added 2026-11-27*, operator: 1A, 2A, 3;
docs/notes/hands-free-voice.md step 1): `POST /ask/voice/heard`, multipart
`file` (the page's 16 kHz WAV of one utterance), `language`, `follow` ("1"
within the continuation window), `said` (the sentences just read, for the
echo guard) → `{addressed, command, text}` (and, for a question where a
voiceprint of the speaker model exists, `speaker` — a name or null — and
with a name `speaker_settings` `{voice, phrases, followups}`, one `[voice]
speaker` line of names and scores; `companion`, a name, with `speaker` null
where the voice is a companion's of the asking account: SPEAKER RECOGNITION above): `command` is `wait`, `resume`,
`stop` or `listen` (the name alone), `text` the question without the name.
An utterance not addressed is answered with no text, and its words are never
logged, kept or traced; each clip writes one `[voice] heard <s> s, vad …, stt
<s> s: addressed (…) | dropped (…) | failed (HTTP …)` line, counts only. An
addressed one keeps the question open; an open microphone does not. The
name is the reader's own (*amended 2026-11-27*, operator: "the activation
name can be customized, and every time in the speech there is that name the
mic is muted"): Settings › name, kept with the account (`POST
/ask/voice/name {name}`; empty, back to the node's; 409 without an account,
whose browser keeps it and sends it with each clip as `name`), else the
node's `[speech] wake_name` (`node speech set --name`; unset, Philippe).
`GET /ask/voice/name` → `{wake_name, forms, mine}`: the page mutes
hands-free while a sentence holding one of the forms is read aloud, and
600 ms after it.
**SUGGESTED FOLLOW-UPS** (*added 2026-12-09*, operator: "A", Q1 A, Q2 A;
docs/notes/hands-free-voice.md §6b Decision 6, §10.2): a reader's setting,
off by default, kept with the account as `followups` in `users.toml` (`POST
/ask/followups {on}` → `{followups}`; 409 without an account, whose browser
keeps it); `GET /ask/followups` → `{on, account, picked, made}`, the last two
the node's week (`ask-pick` lines; the questions `ask-suggested` gave). On,
the Ask page asks when an answer's text ends: `POST /ask/suggest {question,
answer, lang}` → `{suggestions, by, ms, lang, spoken}` — one call to the
mode's chat model (bounded at 15 s, its JSON asked through `response_format`
where the server is OpenAI's shape), 2–3 questions in the answer's language,
each standing alone, checked (8–200 characters, distinct, none the question
asked), else none and `by` says why ("none: …"); `spoken` is the sentence that offers them aloud
in it/en/fr/de/es, else null. Logged as `ask-suggested`, with no words of the
answer. The page shows them under the answer, "suggested by the model", and
starts one relay job of kind `ahead` per suggestion (`{"kind": "ahead",
"search": <the last question's search body, the suggestion as its query,
history []>}`): its search waits until no person is busy on the card, runs
one at a time for the node, declares `ahead` on every model call (09 §9.12)
and holds no claim; logged as `ask-ahead`; never cancelled for having no
listener; cancelled by the owner's next search or answer job, else by its
own bounds (10 minutes to start, its result kept 10 minutes). A pick, tapped
or said (`POST /ask/voice/heard` with `choices` 1–3, the suggestions
showing: `command` `pick` and `pick` its number, "the second", "la seconda",
"numero due" …, in the five languages), is a search job with `"reuse": <the
ahead job's id>`: a finished one is answered from its result at once, a
running one is waited for and then runs at the person's levels, any other is
searched afresh; logged as `ask-pick`. A typed question never reuses.
`POST /ask/voice/fillers/used` `{ids}` (at most 16) → `{removed}`: a clip
is played once; each reported goes, and its kind is remade from another
text, as a new synthesis, never a kept clip. The pools are derived data
under `LOUISE_CACHE_DIR`. The engine is read without loading the model (the
backend it is loaded on, else the one its config names in LocalAI's
`GET /api/models/config-json/<model>`); where it cannot be read nothing is
served, and an engine swap empties every pool of another engine. Without a
fast drive, or where the voice's recording is not listed, none is kept and
none offered. `POST /v1/audio/transcriptions` (multipart `file`,
`model`, `language`, `response_format`, … — OpenAI's shape; at most 25 MB,
413 above): the node's `stt_model` where none is named, 400 where there is
neither; `diarize=false` where the request does not say, so a model with a
diarization companion labels speakers only when asked (*amended
2026-12-09*: ~25 % of each clip went to an unread diarization;
docs/notes/speechbrain-stt-and-speaker-id.md §4.1). Where `[speech] vad_model` is set, a clip that is a WAV of 16-bit
samples at 16 kHz, mono (the Ask page's) goes first to LocalAI's `POST
/v1/vad` (`{model, audio: [float32 samples]}` → `{segments: [{start, end}]}`
in seconds, an `end` of 0 being a segment still open at the clip's end), and
only its speech is transcribed — the segments in order, 0.2 s of silence
between two; a clip with no speech is answered empty (`{"text": ""}`, or the
format's empty form) and the speech-to-text model is not called. Any other
audio goes on untouched; a VAD that fails sends the clip whole and writes a
warn line under `models`. The answer's `Louise-VAD` header says which:
`off`, `skipped: …`, `failed: …`, `silence: …`, `trimmed: …`. The models
are pinned while a reader speaks and released 120 s after the last clip.
`GET /ask/voice` is what the Ask page offers: `{input: {available, why,
trimmed}, output: {available, why}}`, `why` in the operator's words with the
`node speech set` that supplies it; the page renders a button only for an
available voice. Where output is offered, the page reads the answer WHILE IT
IS WRITTEN (*amended 2026-11-08*, operator; `app/static/voice.js`): a
sentence — the browser's `Intl.Segmenter`, a piece under 24 characters read
with its neighbour — is complete once a later one has begun past that length
or the stream has ended, never half of one; each goes to `/v1/audio/speech`
as soon as it is complete, two at a time, whatever the stream and the player
are doing (chat and speech run on different GPU resources), and they play in
order. HANDS-FREE (*amended 2026-11-11*, operator: "click to activate and
automatically ask at the end of the speech, then automatically tts of the
answer"): a tap opens the microphone, the recording ends by itself after
the speech, and the question is ASKED at once as Ask asks it (the page's
switch: search, or search and answer) — the spoken text added to a
question typed and not yet asked, else in place of the last one — and its
answer is read by itself, the microphone's tap unlocking the sound; a typed
question waits for the speaker, which also starts at the first sentence.
A MICROPHONE THAT GIVES NOTHING IS SAID (*amended 2026-11-11*, operator:
"when the phone is connected to the car the mic of louise does not work"):
the page records at the microphone's own rate (a Bluetooth car or headset
gives 16 or 8 kHz); no sound at all after 3 s (the audio woken once) and
the page RECORDS THE SECOND WAY (operator: "Mic: no sound at all") —
WebAudio is clocked by the audio output, which a car's Bluetooth can stall;
MediaRecorder records the microphone's track itself, an OfflineAudioContext
decodes it at 16 kHz, the same energy check ends it after the speech and
the same WAV is sent — and only where that cannot start either, or nothing
but digital silence comes after 8 s, the recording ends with one plain
line, and a quiet sound that is not silence goes to the node after 8 s for
its VAD to judge. Each recording's outcome — the device the browser opened,
its rate and state, how much sound came, how it ended, the VAD's note — is
`POST /ask/voice/report` (known keys only, at most 4 KB, never the audio;
204) and one line in the node's log under `models`: `voice: microphone
<outcome> (<who>) — {…}`, warn unless a question was heard. A tap stops
it, as does a new question: the fetches in flight are cancelled, nothing
more is read. A browser that refuses the sound anyway gets the speaker and
one line saying so. An answer the page then shows in another language (the
reader switched the drop-down and the page translated it) has no sentence
that is exactly one already read: a reading under way moves to the
translation, from its first sentence; the same text shown again repeats
nothing. A FULL STOP THAT ENDS NO SENTENCE (*amended 2026-11-08*, operator:
"G. Cesare" read with a long pause): a piece ending in an initial or a title
before a name ("G.", "Prof.") is read with the next, and `/v1/audio/speech`
drops that stop before the model reads it. NUMBERS AND DATES ARE SAID IN THE TEXT'S LANGUAGE (*amended
2026-11-08*, operator: A): before the model reads it, `/v1/audio/speech` writes them as words of the
language sent or found (`app/ask/speech_numbers.py`, `num2words`): cardinals with the language's separators,
years, ordinals, percentages, eras, times, dates ("12/03/2024", ISO, "12 marzo 2024", "March 12"),
and a run of more than six digits as an identifier, digit by digit; a language it does not know is left as
written. `/v1/audio/speech` answers with
`Server-Timing: synth;dur=…, audio;dur=…` (the model server's call and the
clip's length, ms), and the page keeps the reading's times
(`louiseVoice.timeline()`: the answer's first and last word, each start of
the reading, each sentence cut, sent, received, played and ended, ms from the Ask press).
THE FIRST SOUND WITHIN A SECOND (*amended 2026-11-26*, operator: "Knowing the processing time at 16 steps
(first sentence only), process enough so that the speech starts within 1 second. The next speech chunk after
the first must start with a proper gap from the previous one (you know already if the first cut is at a gap
between 2 words, a comma, semi comma or full stop). Also, to have a smooth transition (less perceivable)
between 16 and 32 steps, increase the encoding at steps of 4 (16, 20, 24, 28, 32), it will give even more
margin"; replacing the same day's first sentence read whole, which replaced 2026-11-08's cut at a comma past
90 characters). A reading goes in PIECES. Piece n of a reading (`Louise-Reading: <id>/<n>`) is synthesized
at half `[speech] tts_steps` (unset: half the model's own 32) plus 4 a piece, up to full — 16, 20, 24, 28, 32
— and the clip's `Server-Timing` says its `steps`. The page sizes the first piece so it is made within a
second at its steps, and each next so it is made while the one before plays, from rates it measures (each
clip's `synth`, `audio` and `steps`; until then ~1.5 ms a character a step, 71 ms of sound a character); a
sentence that fits goes whole, a longer one — the stream's open sentence too, as soon as there is more of it
than the budget — is cut at the best boundary within it: a ; or :, a comma (，、；： in a language written
without spaces), else a gap between two words; never after a full stop inside a sentence (an abbreviation,
an initial: "art. 5", "G. Cesare"). The budget of each next piece is the LEAD the pieces before it leave —
the time from when the last is made to when its playing ends, predicted per reading — so a long piece
playing lets the next sentence go whole. A clip far slower than predicted (a cold load) is not learned as
speed, and one answer's rates are taken once, when it is asked: read again, it is cut in the same pieces and
the node's kept clips serve it.
The next piece starts after that boundary's pause (a word's none, a comma's 180 ms, a ; or :'s 300 ms; a
sentence's its own), the silence the model left at the cut trimmed first. A kept clip still takes its turn:
it waits for the piece before it, and the next one does not wait for it. The reading's line in the node's log
says each piece's budget, steps and boundary. A TAP ON THE SPEAKER PAUSES THE READING WHERE IT IS, the next resumes it (*amended 2026-11-27*,
operator: "I do", to a true pause, replacing the tap that stopped it): the player paused at its position,
the pieces made and being made kept, nothing aborted; resumed, the same piece goes on and the next follow.
A new answer, another language or voice, or ten minutes of pause end it as the stop did. THE READY TONE (*added
2026-11-26*, operator: "Send a gentle ping when the microphone is ready (both car and no car) so the user
knows when to talk without watching the screen"): one soft 160 ms tone at 880 Hz when the microphone turns
red — only once it gives sound — from the page's own audio context; the microphone's energy check does not
count the windows that may hold its echo (on the recording's own clock: the audio captured when it played,
the output's latency, 400 ms for the route and the buffering, and the tone with its tail), and the
recording's report says its context's state and latency.
- AN ADMIN'S QUESTIONS ARE TRACED (*added 2026-11-26*, operator: "Log admin only queries with timestamps for
  timing analysis. Include which models are loaded, system and gpu memory usage, cpu load, load/unload/parking
  of the models, together with query and results for a full analysis of both speed and quality";
  `app/ask/query_trace.py`). Every question an admin asks — the Ask page's relay (search, answer), `/ask/query`,
  `/v1/chat/completions`, `/api/ask/search|chat|pdf|lookup|traverse`, MCP over HTTP, and `ask serve`'s
  stdio, which only the node's operator runs — is one JSON line in `<LOUISE_ROOT>/state/query-traces/<UTC
  day>.jsonl`, kept 30 days: its start and end, marks in ms (`search_done`, `first_word`, `last_word`, `cut`,
  `error`), the search's own timings, the node sampled every second (CPU busy %, load average, RAM and swap,
  each card's VRAM and its processes where they changed), the models loaded (with the reading's age) and
  parked per model server at its start and end, the node's `models` event lines meanwhile (loads, unloads,
  evictions, parks, returns), the query, the top 50 results with their scores and `moved_by`, and the
  answer's text and how many sources it read. Joined by `search_id`. Nobody else's question is read; no
  token, cookie or key is recorded (invariant 8).
- THE DEBUG LOG (*added 2026-12-26*, operator: "yes, start with the debug log"; docs/notes/client-interfaces.md §5;
  `app/ask/debug_log.py`): what one reader's interface asks, and how long each part took. An ADMIN gives it to an
  account (`debug` in `users.toml`, the users tab, `PATCH /api/users/{name}`), never the reader; the reader then has a
  Debug page with its switch, and only while that is on is anything recorded. Each request, whatever client sent it:
  its address, its body when it is text (16,000 characters), status, bytes in and out, the ms to the answer's first and last byte, a
  stream's events, a search's own stages, and why it was refused; beside it the browser's times for the same request, and how
  long the page took to draw. NOT kept: an answer's content, audio and other uploads, tokens, cookies, headers, and
  any value named like a secret (invariant 8). It is in `<LOUISE_ROOT>/state/debug-log/<name>/`, 16 MiB at most, the
  oldest going first; the reader reads, downloads and deletes their own and nobody else's, and it goes with the account.
- the LocalAGI routes below require the token read from
  `DEPOSIT_TOKEN_FILE`, reads included, and that token opens nothing
  else: an agent that can write its memory cannot pause the node.
- `share` is not an HTTP API of the node: it is the signed peer-to-peer
  messages of 09 §9.9 and the torrents of 09 §9.16. A sender is
  identified by its key and nothing else, and the aggregate limit of
  08 §8.2 bounds what an unknown key can cost.

**OpenAI's vector stores and files** (*amended 2026-10-22*, operator: "add the
OpenAI missing interface calls"; `app/surfaces/openai_stores.py`). A third alias: code
written against OpenAI's SDK sets `base_url` to this node. A vector store is
a collection, its id the local name. A collection built from its origin is
read-only here: listed, searched, its records listed and read. A deposit
collection is the writable kind:

| route | is |
|---|---|
| `GET /v1/vector_stores`, `GET /v1/vector_stores/{id}` | the collections a search may use; deposit ones only for the deposit token or an admin |
| `POST /v1/vector_stores {name, file_ids, metadata}` | `hold collection create deposit`, then each file attached |
| `POST /v1/vector_stores/{id} {metadata}` | the store's metadata (kept in `state/openai/`; a rename is refused) |
| `DELETE /v1/vector_stores/{id}` | `hold collection forget` of a deposit collection |
| `POST /v1/vector_stores/{id}/search {query, max_num_results, filters, ranking_options}` | `ask search` over that collection, not logged; filters `eq`, `ne`, `in`, `and` on its facets; `score_threshold` cuts the list |
| `POST /v1/vector_stores/{id}/files {file_id, attributes}`, `…/file_batches` | `hold deposit add`, the key being the file's name |
| `GET …/files`, `GET …/files/{file_id}`, `GET …/files/{file_id}/content` | the deposits, or a curated collection's records by uid (a cursor on the primary key) and their text |
| `POST …/files/{file_id} {attributes}`, `DELETE …/files/{file_id}` | the attributes; `hold deposit erase` |
| `POST /v1/files` (multipart), `GET`, `GET {id}`, `GET {id}/content`, `DELETE {id}` | uploads waiting for a store, in `state/openai/files/` |

Every write, and every route about a deposit collection, needs the deposit
token or an admin; reading a curated store is an `ask` route. Errors are
OpenAI's `{error: {message, type, param, code}}`. Not offered: the
Responses API's `file_search` tool (a second chat API), chunking strategies
(a collection's chunker is fixed in its Codex), expiry (stored, echoed).

**The LocalAGI routes** (operator, 2026-09-29;
`notes/deposit-collections.md`). The second protocol alias beside
`/v1/chat/completions`: the knowledge-base API that LocalAGI's HTTP
client speaks (`pkg/localrag/client.go`), so that an agent pointed at
this node (`LOCALAGI_LOCALRAG_URL`, or an agent's `local_rag_url`) uses
it as its knowledge base unchanged. Each route is one command of the
tree, answered in LocalAGI's shape rather than §7.7's:

| route | is |
|---|---|
| `POST /api/collections` `{name}` | `hold collection create deposit --name` — 201 |
| `GET /api/collections` | `hold collection list`: deposit collections, and every held collection read-only |
| `GET /api/collections/{c}/entries` | `hold deposit list` |
| `GET /api/collections/{c}/entries/{key}` | `hold deposit show` — the whole text and `chunk_count` |
| `DELETE /api/collections/{c}/entry/delete` `{entry}` | `hold deposit erase`, then the remaining keys |
| `POST /api/collections/{c}/search` `{query, max_results}` | `ask search` over `{c}` alone |
| `POST /api/collections/{c}/reset` | `hold deposit erase` of every key |
| `POST /api/collections/{c}/upload` (multipart `file`) | `hold deposit add`, the key being the BASE NAME of the part's file name — LocalAGI's client sends the path it uploaded from, and Go's own server keeps the last component; the answer is the bare object `{status, filename, key}` |
| `POST`, `DELETE`, `GET /api/collections/{c}/sources` | `hold source add`, `erase`, `list` |

Every other answer is the envelope `{success, message, data, error:
{code, message, details}}`; success is 200 except create's 201, and a
failure carries §7.7's status with the envelope. A search result is
`{id, content, metadata, similarity}`: the uid, the chunk text, the
record's citation fields as strings, and the vector leg's cosine — 0
for a hit the text index alone found. A write to a collection that is
not a deposit collection answers 409; a source added before the
web-sources disclaimer is accepted answers 409 and fetches nothing
(04 §4.4). A write through these routes is DONE BY THE WORKER: the web
queues it and waits (a bounded wait, then 503 with the job still queued),
because tantivy allows one writer per index directory and the worker keeps
its writers open. `hold deposit add` and `erase` queue the same way on a
running node; `--here` writes in the command's own process, for a root no
worker runs on. A search through these routes is not written to the query
log, which the open `/api/stats` shows: an agent's queries are its
memory's business. A deposit is searchable by text as soon as its upload is
answered — record, chunks and text index are committed in the request —
and by vector once the node's next round has embedded it; the request
never waits on the encoder.

## 7.5 Rules for anyone adding a command

1. The noun is a word from these documents. If it is not, either the
   concept is missing from the documents or the command is.
2. The verb is from §7.2, with its meaning there.
3. `show` is the only word for state.
4. The help line says what you get, not what happens inside.
5. Nothing lives outside the tree. An instrument is `dev`, listed and
   marked as such.
6. A `share` command names the `hold` command it wraps, and the state it
   publishes is what that command shows.
7. A command that writes takes `--dry-run`; a command that removes takes
   `--yes`; `show`, `list` and `check` take `--json` (§7.7).

## 7.6 Migration from the previous names

The previous command tree was organised by internal artefact. The
command is `louise`; `python -m app.louise` is the same parser. The old
names lived one release as hidden aliases and are **retired
(2026-10-08)**: `python -m app.cli` is gone and `louise <old …>` is an
unknown command. The table says where each went.

| previous | now |
|---|---|
| `corpus add` / `grow` (`--profile P`) | `hold records fetch --profile P` — both fetched; neither created |
| `corpus add --ack-terms FILE` | `hold collection ack` |
| the web interface's *new collection* | `hold collection create --recipe FILE`; the annotations type, `hold collection create annotations` (*amended 2026-10-19*). The step-sister type, `hold collection create step` (*amended 2026-11-29*). It asks the source and a local name — and the claims file — only; the recipe is `recipes/<plugin>.toml`, the encoder, the targets and the rest are the node's (§7.4, *amended 2026-10-25*) |
| `corpus status` | `hold collection show` |
| `pack build`, `tools/pack_convert` (removed 2026-10-25) | `hold records build` |
| `pack verify` | `hold check` |
| `pack cat` / `dump` | `hold records show` / `hold records show --shard` |
| `pack adopt`, a pack with `manifest.json` and several spaces | none: every pre-Codex pack was migrated in step 8, and `dev adopt` and `dev migrate pack` were dropped unbuilt (*amended 2026-10-08*) |
| `snapshot record` / `delta` / `list` | `hold snapshot create` / `delta` / `list` |
| `snapshot vectors` | `hold vectors build --delta` |
| `space repin` | `hold collection derive`, then `hold collection forget <sister> --kinds vectors`, `<sister>` the collection derived from, when its vectors are no longer wanted here. Nothing is re-pinned in place: a shared space is never destroyed under the peers that hold it |
| `backend check` / `rebaseline` | `hold embedder check`, `hold embedder rebaseline`. The probe baseline and its cosine threshold give way to validating each run once and checking the run identity on every answer (03 §3.3). The batch-integrity check becomes the gate's `batch_invariant`. A Codex below version 3 keeps the probe baseline (`app/verify/backend_gate.py`); its changed backend is accepted with `hold embedder rebaseline` (*2026-10-08*) |
| `tools/calibrate_space`, `build_space_artifact` | `hold embedder calibrate` (`tools/calibrate_space.py` stays as the statistics module that command imports — app/hold/calibrate.py — and as `--live`'s cross-backend harness; not a command) |
| `bundle keygen` / `trust` / `trust --quarantine` | `hold key create` / `trust` / `trust --deny` |
| `bundle export` / `import` / `status` | `hold vectors export` / `import` / `show` |
| `bundle resweep`, `tools/vector_compliance`, `vector_sweep` | `hold vectors check [--drop]` |
| `genesis import` / `status` | `hold vectors import <collection> --archive ID` / `hold vectors show` |
| `genesis retry` | `hold vectors import <collection> --archive ID --retry` |
| `index vector build` / `status` | `hold index build --vector` / `show` |
| `index vector prune` | none: the node prunes hourly |
| `health` | `node health` |
| `genesis recheck` / `recount` | `dev genesis recheck` / `recount` |
| `pack status`, `bundle public-key` | none: `hold collection show`, `hold key show` |
| `embed materialize` | `hold config apply` (it writes; `hold config show` displays) |
| `contribute` | `share contribute` |
| `torrent publish`, `torrent seed` | `share <collection>`; serving is the node's |
| `python -m app.worker`, `python -m app.api` | `louise node start` |
| `/api/control`, the Library's pause and embed-mode controls | `node pause` / `resume`, `hold config apply --set embed=…` |
| `/admin/…`, `/api/search`, `/api/verify` | the tables of §7.4, `/api/ask/search`; T4 runs on use (`/api/search` and `/api/verify` are kept for their clients, §7.4) |
| `/v1/chat/completions` | kept as an alias of `/api/ask/chat` for clients that speak that protocol |
| LocalAGI's `/api/collections/…` | kept as aliases of `hold deposit`, `hold source` and `ask search` for LocalAGI (§7.4) |
| `tools/sched_report`, `profile_embed`, `migrate_manifest`, `sync_refs`, `wikidata_classes` | `dev schedule-report`, `dev embedder-profile`, `dev migrate schema`, `dev refs-sync`, `dev wikidata-classes` (`dev load-profile` retired 2026-10-18) |

## 7.7 Contracts: exit codes, arguments, output, concurrency, interruption

These hold for every command in the tree. A script, the node's round
loop and the web interface all decide "retry later" or "stop and tell
someone" from them, so a command that breaks one is a bug, however
sensible its own behaviour looks.

**Exit codes.**

| exit | meaning |
|---|---|
| 0 | done, or nothing to do |
| 1 | failed: an error, recorded against the unit it names — a check that failed, a bundle refused as forged, a record that would not build |
| 2 | refused: a rule stood in the way before anything was done — an invariant, a licence, a missing acknowledgement, an unknown collection, no key, a schema not this platform's |
| 3 | deferred: nothing is wrong and nothing was done — an origin, an encoder or a peer was unreachable, a lock was held; retry later |
| 130 | interrupted after a clean commit (SIGTERM or SIGINT) |
| 137 | a process of the pass's cgroup was killed for memory — the pass itself, or a parse-pool child, whose parts are then not computed again (`parallel.MemoryKilled`); `deploy/supervise-pass.sh` holds it until `deploy/release-oom.sh` names the cause or the diagnostic (operator, 2026-11-19; added the same day) |
| 75 | the worker alone: it stopped at its units after a memory kill in its cgroup, the OOM hold written; its guard keeps it down until `node release-oom` (added 2026-11-19) |
| 142 | the worker or the web alone: its dead-man's switch. One thread held the process for `LOUISE_DEADMAN_S` (600 s for the worker, 120 s for the web; 0 switches it off), so nothing else in it could run; every thread's stack is on stderr before it, and its restart policy starts it again. What the worker was parsing in its own process is read at that start (`state/parsing.journal`, `state/parse-suspects.json`) and parsed elsewhere (added 2026-11-24) |

A command never exits 1 for a deferral and never 0 for a failure. The
message on stderr names the unit — the part, the document, the bundle,
the file — and for exit 2 names the rule and the command that satisfies
it (`hold collection ack …`).

**Arguments.** Wherever a command takes `<collection>` it accepts, in
this order:

1. a full collection id, with or without its `sha256:` prefix;
2. a unique prefix of the id of at least 12 hex characters;
3. a local name — the collection's directory under
   `<LOUISE_ROOT>/collections/` (§7.8);
4. a lineage id, which resolves to the leading daughter (04 §4.6) held
   here, with a notice naming the collection id it chose.

Ambiguity is exit 2, naming the candidates. A plugin name never
resolves (08 §8.2); a command that only reads also takes the name a page
shows (the collection file's title, else the Codex's; operator,
2026-11-13), after the four forms. `<codex>` in `derive`, `continue` and
`replace` resolves by the first three only: those commands name one
Codex, and a lineage is not one. **A command that removes or overwrites
resolves by the first three only** (*amended 2026-12-16*, after `hold
collection forget wikipedia --here` — run while a forget cut short had
left wikipedia's Codex unreadable — resolved "wikipedia" by the name a
page shows and removed wikipedia.next, restored from snapshots): every
`dev` verb that writes, `forget`, `rename`, `unshare`, `state`, `lock`,
`unlock`, `ask-again`, `ack`, `certify`, `records build|carry|seal|relations`,
`snapshot discard`, `vectors build|import|reembed|move|archive-import|archive-retry|validity-columns|source-hashes`,
`figures embed`, `index build`, `embedder rebaseline`, `key anchor`, `refit`. A name
those forms do not resolve is refused, naming the collection a looser
form would have chosen, so it can be given by its local name on purpose.
`forget` given a name no collection file holds acts on exactly
`<LOUISE_ROOT>/collections/<name>` — finishing a forget cut short — and
never on another collection. A forget also sets aside the run of `new`
that made what it removes (`state/new/<name>.json`, the predecessor's
for a `<name>.next`), renamed `….forgotten-<UTC stamp>` beside it, so
`new` run again starts afresh; a re-creation's own run is kept when its
predecessor is forgotten, the step its swap waits for (*amended
2026-12-16*: met.next forgotten, its calibrate, make and carry resumable). `<snapshot>` and `ID` after
`--snapshot` are snapshot ids — `2026-08` on a monthly cadence,
`2026-W36` on a weekly one (09 §9.4). `DATE` after `--as-of` is
`YYYY-MM-DD` and nothing shorter or longer (exit 2, since `2019` and
`2019-03` would each name a different instant to two implementers); it
is read as `00:00:00` of that day in the collection's `origin.clock`,
and the search takes, per collection, the newest snapshot of the chain
whose cutoff is at or before it (05 §5.1) — a date after every cutoff
therefore names the chain's newest snapshot, and one before every cutoff
names none, which the response reports for that collection rather than
answering from a later one. For a collection whose Codex `profile`
declares a validity axis (09 §9.3; *amended 2026-10-12*) the date selects
instead, in the newest held snapshot, the version of each Work whose
validity covers it — the start on the record, the end derived as the next
version's start, the day a version takes force belonging to it (05 §5.1). `<record-id>` is a uid,
`<plugin>:<native_id>` (02 §2.3). `<key>` is `ed25519:` and 64 hex
characters (09 §9.2). `--shard` takes `<slice>/<n>` —
`year=1975-1979/00003` — because part numbers restart per slice; the
flag keeps the old word until the code follows.
`--slice` takes slice values as they appear in the SHARD's paths.
`<pack-dir>` is a filesystem path to a pre-Codex pack (§7.6); it is the
one argument in the tree that is a path and not a name, which is why it
says so. A
filter is `--filter FIELD=VALUE` (`FIELD=!VALUE` excludes), and is
accepted for a field the collection's Codex declares as a facet (02 §2.1)
and for `keys`, the identifier filter every collection has (05 §5.2,
amended 2026-10-25); any other field is exit 2, listing the fields that
are. A `tree` facet matches a value and everything under it, so
`--filter subjects=Neoplasms` takes `Neoplasms/genetics` with it; a `range`
facet takes `FROM..TO`, either end omitted for open (`2000..`,
`..1999`), and `!FROM..TO` excludes it as `!` excludes any value
(*amended 2026-10-25*, built: `ask search --filter date=2000..2005`, the
same string in `filters` of `/api/ask/search` and of `louise_search`).
Both ends are included and are read as the facet's type orders them,
never as text: `date` is a date (09 §9.5), and a value of
`YYYY` or `YYYY-MM` is the whole year or month, so `2000..2005` runs from
the first day of 2000 to the last of 2005; any other range field is a
date or a number by its values. A record is admitted when one of its
values lies wholly within the range — `1999-06..` does not admit a record
dated only `1999`. A malformed range, a range on a `flat` or `tree`
facet, or a single value on a `range` facet is exit 2, naming what is
accepted.
`--profile` takes a profile name the collection's acquisition spec
declares (06 §6.2) and expands to that profile's slices; it may not be
combined with `--slice` (exit 2). `--set` takes `KEY=VALUE`, a key of
the collection's file as `hold config show` names it (§7.3, amended
2026-10-25). `--space` and `--work` take a TOML holding
that Codex block in the form 09 §9.3 fixes; a new encoder is named by
its whole space block (*amended 2026-10-25*: the `--encoder-weights D
--engine FILE` shorthand for `derive` and `replace` was never built and
is dropped — one way to name a space, the calibration and envelope
computed from the named encoder as `create` computes them).
`--kinds` takes the kind names of 02 §2.6; the default is records and
vectors. `--checks` takes the check names of 03 §3.2. `--seed` takes 32
bytes as hex (03 §3.2).

**Output.** Stdout is for the result, stderr for progress and log
lines; a pipe never sees a progress bar. `--json` on every `show`,
`list` and `check` prints, as one JSON object, the artefacts shown in the
form 09 defines — the Codex (09 §9.3), snapshots and their sidecars (09
§9.4), the coverage map (09 §9.10), attestations (09 §9.8), the search
result of 05 §5.3 — under keys named by the noun, plus the effective
configuration with each value's tier for `hold collection show` and
`hold config show`. A test that compares that output with the files on
disk finds them equal.

`--dry-run` prints the plan — the files or members, the bytes to move,
the records or chunks to process, the licence state — and exits 0
without writing a byte or moving one. It is accepted by `records fetch`,
`records build`, `vectors build`, `index build`, `vectors import`,
`share fetch`, `derive`, `continue`, `replace` and `forget`. `--yes` is
required by `forget`, `vectors check --drop` and `key trust --deny |
--remove` when stdin is not a terminal, and skips the confirmation when
it is; `ack --yes` records without printing the terms.

**One writer per collection.** A collection has one write lock,
`state/lock` in its directory (§7.8). The node holds it for every
collection it runs, for as long as it runs it. A `hold` command that
writes takes the lock or exits 3 naming the holder; `show`, `list` and
`check` never take it, and neither does `ask` — `embedder check` does,
because it writes a statement. Four commands exit 2, not 3, while
the node holds the collection, because retrying them later is not the
answer: `collection forget`, `vectors check --drop` and `dev migrate schema`
— and `collection migrate --apply`, the Codex-field
migration of 2026-09, the same way. `node pause <collection>` releases
the lock at the end of the current unit, and those then run (built
2026-10-06; `dev migrate schema` 2026-10-07). The pause waits for that
release, bounded (`--wait`, 120 s), and a writing command that finds a
PAUSED collection still held by the worker waits for it within the same
bound instead of refusing at once, saying so once; past the bound it exits
3, the pause still being applied — 3 for the four too, since a retry is
then the answer. Any other holder, or a collection not paused, is refused
at once as before (amended 2026-11-28). ONE PASS RUNS BESIDE THE NODE
(amended 2026-12-17, München: met's ~10 h of figures would otherwise have
stopped its fetch): `figures embed` writes only the collection's `figures`
table and its own progress and fault files, which the worker never
writes, so it takes its own lease, `state/figures.lock`, and not
`state/lock`. Each side takes its own lock and then looks at the other's,
so a writer of the whole collection (`forget`, `rename`, `snapshot
create`, a carry, the shelf mover, the update pass) and a figures pass
exclude each other — 3, naming the other, even for the four — and two
figures passes never run at once. AN ANNOTATIONS COLLECTION'S WRITERS
TAKE THE LOCK TOO (amended 2026-12-19): the rounds never run one, so the
node holds no lock of it between wakes; the cascade's wake takes it for
its run and gives it back, and `hold annotations update` and `derive`
take it as every writing command does (their dry runs take nothing). A
command that finds a wake holding it exits 3 naming "the node
(annotations wake of <name>)" — 2 for the four; a wake that finds a
command holding it waits for its next pass, nothing written, said once.
Before, neither took it: a rename, a forget or an update by hand ran
under a wake (the node, 2026-11-19: a folder made again under a name its
collection had left). A reader never blocks a
writer or is blocked by one: the state database runs in write-ahead
mode, and a writer that reads first begins immediately, never deferred.
Two nodes on one machine are two roots (§7.8) and share nothing.

**Interruption.** On SIGTERM or SIGINT a command finishes its current
unit, commits and exits 130, within the time one unit takes; a second
signal does not shorten that. The unit per stage:

| stage | unit |
|---|---|
| `records fetch`, `share fetch` | the current file, at byte granularity — a checkpoint mid-file, the byte offset committed |
| `records build` | the document; a part cut short is re-cut on resume; its relations pass, the part |
| `records relations` | the part: its relations part promoted whole, then recorded done |
| `snapshot create` | atomic: the file is written last and is there entire or not at all |
| `snapshot discard` | the member: the parts move first and the snapshot file last, so an interrupted discard still names its snapshot and a re-run moves the rest |
| `vectors build` | the batch: the chunks in flight to the encoder, each written only from an answer naming a validated run (03 §3.3) |
| `figures embed` | the request in flight: its answers written, the rest asked again on resume; answers are written every 256 figures and at the stop (added 2026-12-13). A resume starts at the first part its cursor does not show finished (`state/figure-cursor.json`, judged by the part's content, the rule and the table; `--rescan` reads every part; amended 2026-12-24). A plugin that embeds its main picture only (the Met, the Louvre: `FIGURES_EMBEDDED = "main"`) keeps the held vectors of its other pictures until `hold figures drop-left-out <c> ROWS` deletes them, ROWS the count it finds over every part at that moment (amended 2026-12-24, the operator: "only the main one is. Delete the embeddings of the other ones"; its own verb since 2026-12-26) |
| `vectors import`, `share contribute` | the bundle, marked applied in the same transaction as its last row |
| `index build` | the part |
| `check`, `share attest` | the sampled part; an attestation is written only for a completed check |
| `forget` | the member; a member is gone entire or still there |
| `deposit add`, `deposit erase`, `source erase` | the deposit: stored or erased entire, never half |
| a source's refresh | the source: its deposit is replaced entire or kept as it was |
| the corpus scan (discovery) | the plugin's SCAN UNIT, named beside its cursor and bounded: a container (a PubMed file, a Gutenberg book, a Wikidata pack chunk, a SHARD part), or a position inside one (a Wikipedia dump's stream), recorded only once every ref before it is committed, and kept with the SHA-256 of the bytes it was taken over (amended 2026-12-09, operator's choice A; app/plugins/cursor.py) |

A re-run after 130 continues from the last committed unit and writes the
same bytes it would have written uninterrupted.

*Amended 2026-12-09 (operator, choices A then B).* The scan's cursor
judges a container by its content: its stat (size, modification time) and
its stamp (inode, change time — a write after the record always moves it)
decide only when to look again, its SHA-256 whether it changed. What no
stat can show — new bytes under an identical stamp — is a weekly scrub's:
every container the scan walks is hashed again within seven days, in the
background at no more than 50 MB/s, and one found changed is walked at the
next scan (CLAUDE.md, the content rule). A
scan resumed over a container whose bytes are not the ones its position was
taken over walks it from its start. The node stops every
collection at its unit and exits 130 on a signal, 0 on `node stop`.

*Amended 2026-10-27 (node profiles, docs/notes/node-profiles-design.md).* A
profile's `cpu_cores` is not an interruption: `records build` and the
node's parse stages keep at most that many parse-pool parts in flight,
re-read at each page or batch, and `0` holds them at the same unit — the
work in flight finished and committed — until a profile allows cores again,
with no exit. A signal during that hold is the ordinary one: 130.

## 7.8 Configuration and the state directory

Three tiers, sorted by how often they change. Every value has exactly
one home.

| tier | carries | changes by |
|---|---|---|
| **environment** — identity | `LOUISE_ROOT` (the one directory), `LOUISE_BUILD_DIR` (the build area, *amended 2026-11-07*), `LOUISE_LANCE_ROOT` (the searched vector tables' root, *amended 2026-11-23*), `LOUISE_ARCHIVE_ROOT` (where a shelved collection's folder lives, *added 2026-11-29*, app/hold/shelf.py), `NODE_KEY_PATH`, `NODE_PUBLIC_KEY_PATH`, `ADMIN_TOKEN_FILE`, `DEPOSIT_TOKEN_FILE`, `GIT_PRIVATE_KEY_FILE`, `GITHUB_TOKEN_FILE` (the bearer token a `git` collection of a private repository is read with, a path; sent to the forge only, *added 2026-11-29*, 06 §6.8), `CHAT_URL`, `TRANSLATE_URL`, `TRANSLATE_MODEL` (the model TRANSLATE_URL's server is asked for, as `CHAT_MODEL` is for chat; amended 2026-10-09), `RERANK_URL`, `GPU_PROBE_URL`, `VEGA_URL` | restart |
| **files** — desired state | `platform.toml` and `collections/<name>.toml` under `LOUISE_ROOT` | editing the file; `hold config apply` |
| **files** — desired state | `users.toml` beside `platform.toml` (*amended 2026-10-22*): the users of §7.4, each token as its SHA-256 only; when each was last seen is `state/users-seen.json`, not desired state | `louise user …`, the admin API — never by hand |
| **files** — desired state | `recipes/<plugin>.toml` beside `collections/` (*amended 2026-10-25, RULE 2*): this node's recipe for a plugin (06 §6.6) — what the Library's *new collection*, which names a plugin and a local name only, creates from | editing the file |
| **state database** — runtime overrides | the node's mode — `node pause`, `--seed-only`, `--acquire-only` — in force until `resume`; its mode of use — `node mode embed\|chat` — until switched (*amended 2026-11-25*); a collection's pause until `resume <collection>`, and its freeze until `unfreeze <collection>` (*amended 2026-11-07*) | the commands; a restart keeps them |

Desired state is never written into the database, and a runtime override
never survives the node applying the files — at start, at `hold config
apply`, and when a file changes. The one exception is the node's mode
(§7.3) — which no file sets, so there is nothing to
apply over it: it survives a restart until `resume`. An expiry would turn
a node the operator holds at acquire-only back into a running one, encoder
and all, on every restart (operator decision, 2026-09-13). A collection's
pause and its freeze survive a restart for the same reason: no file sets
either, and an expiry would let a restart fetch the updates a freeze held
out (*amended 2026-11-07*). The node's MODE OF USE — embed, query or
custom, `node mode` — survives a restart for the same reason again
(*amended 2026-11-25*): no file says which of them the node is in, and a
node that came back from a restart in embed mode would start every encoder
under the large chat model. A node never switched is in custom mode: the
node as it was before there were modes. What each mode MEANS — its chat
model, embed and query mode's network choice and network budget, embed
mode's embedding choice — is desired state, in `platform.toml` (`[models]`,
`[modes]`). What `hold config show` prints comes
from the same resolution the node uses, each value labelled with its
tier; a value shown anywhere else comes from that resolution too.

`LOUISE_ROOT` has no default; a node without it refuses to start.
`NODE_PUBLIC_KEY_PATH` names the key's public half in 09 §9.2's textual
form, one line, for a process that recognises what this peer signed and
signs nothing — the web process, which is given it INSTEAD of
`NODE_KEY_PATH` (operator, 2026-09-29). The file is trusted — whoever
replaces it decides which signatures count as this peer's — so it is kept
beside the key, read-only, never under `state/` or the files; one writable
by group or others is refused, and a process given both refuses to start
when they disagree. `hold key create` writes it with the key when
`NODE_PUBLIC_KEY_PATH` is set; for a key that has none, `hold key show` prints the line to put there.
`NODE_KEY_PATH` unset means this peer cannot sign — no bundles, no
attestations, no `share` of its own work; import, check and search work
without it. `ADMIN_TOKEN_FILE` unset means the `hold` and `node` routes
answer 401 (§7.4); `DEPOSIT_TOKEN_FILE` unset means the LocalAGI routes
do. `GIT_PRIVATE_KEY_FILE` names the SSH key a deposit collection's
`.git` sources are cloned with (06 §6.7); unset, such a source is
cloned without one and needs the web-sources disclaimer like any
URL. There is no default encoder at run time: a collection names
its own in its file's `[encoder]`, and a file that names none is a
non-compliant collection — refused, not served, shared or searched, the
reason named by `hold collection show` — and everything that would need
its encoder (`vectors build`, T3, T4) defers (exit 3). The default
encoder is a CREATION default (02 §2.4, *amended 2026-11-29*): `hold
collection new` gives a recipe that states no `space` block Nemotron's,
and writes the endpoint into the file it makes like any other. `TRANSLATE_URL`
unset means the chat model translates (05 §5.2); `CHAT_URL`
unset refuses `ask chat` (exit 2); `RERANK_URL` unset returns
`reranked: false` (05 §5.6) for every collection whose file names no
`[reranker]` of its own; `GPU_PROBE_URL` unset leaves the node's GPU
panel empty and says why, and nothing else changes (a run is learnt from
VeGa's receipts).
`VEGA_URL` is where the receipts of an `api = "vega"` encoder
are read (`/vega/receipts`, `/vega/runs/<run_id>`); unset, every answer of
such an encoder is a deferral and nothing is written or searched through
it (amended 2026-10-08, docs/notes/vega.md). Secrets are named
by path only — the key, the token — never by value in an environment
variable, a file, a log line or a message.

**`platform.toml`** — the node:

```toml
[node]       http_port = 8742   peer_port = 6881   name = "nas"   address = "http://nas:8742"   # address: where THIS node answers pulls, as peers reach it (09 §9.9; added 2026-10-06)
             # peer_port: where this node's swarm listens, as peers reach it; named in its digest (09 §9.9) so a
             # fetcher with the DHT off still finds the swarm; absent, the session's own port is named when one runs
             # title = "Project Louise": the label at the top left of every page, the browser tab's name and a
             # saved PDF's header; one line, ≤ 80 characters; written by `louise node title set|reset` (added 2026-11-11)
             # fetch_identity = "Project Louise": the name declared to an origin that asks who is fetching (User-Agent,
             # NCBI's tool); unset, the node's peer id; one line of printable ASCII, ≤ 100 characters; written by
             # `louise node identity set|reset` and the Network tab (added 2026-12-08; 06 §6.2)
             # build_place_index = false: whether the worker builds the index of where a collection's records are
             # (wikidata; what `/api/ask/places` answers from), one pass over all its records per snapshot. Off
             # until the operator turns it on (~12.4 min a snapshot, measured 2026-12-26); one that is there is used either way (added 2026-12-26)
[budget]     down_max = "400Mbit"   up_max = "40Mbit"   schedule = "01:00-07:00 full; else 30%"
             # up_max is the swarm's upload ceiling too: the session uploads no faster (invariant 5; until
             # 2026-10-19 seeding was only counted); `[bandwidth]`, the older spelling, still loads
[modes]      embed_network = "download-seed"   query_network = "seed"   # THE NODE'S MODES OF USE (added 2026-11-25, operator;
             # §7.3 `node mode`, app/store/node_mode.py). EMBED, for heavy embedding — the card is the embedders', the
             # small chat model answers, a switch to it sets the run mode to everything. QUERY — the system is kept
             # unloaded for a question's models, the large chat model answers, a switch to it sets the run mode to
             # download/seeding only (nothing parsed, indexed or embedded, and the question's models preloaded);
             # `/api/control` refuses "running" there. CUSTOM — the node before modes: the run mode stays the
             # operator's, the chat model is `[models] chat`, and nothing here applies. EACH OF EMBED AND QUERY MODE
             # HAS ITS OWN NETWORK CHOICE (operator: "In both embed and query modes you can choose to download and
             # seed, seed only, no network"; "set for each embed/query mode, a cron job then simply switches that"):
             # "download-seed" (the default), "seed" or "none". It holds fetching and seeding only — in embed mode
             # with "none" everything is still parsed, indexed and embedded — and every gate reads it from this
             # file, so an edit is in force at once. `chat_run`, the first name of query mode's choice
             # ("acquire-only" | "seed-only" | "paused"), is still read as it; naming both is refused
             embed_embedding = "p2p"   # EMBED MODE'S EMBEDDING CHOICE (operator, 2026-11-25: "In embed mode you
             # can also choose local/p2p embedding"; "Network and embedding mode remain personal choices"): who
             # embeds the backlog of the collections that embed one — "collection" (the default, and the key's
             # absence: each as its own file says), "local" (every part here, as `embed = "all"`) or "p2p" (the
             # parts rendezvous gives this node, published as it goes, as `embed = "p2p"`). In force while the
             # node is in embed mode, over the collections whose own file says all or p2p; one whose file says off
             # or on-demand keeps its word (the choice says WHO embeds a backlog, never WHETHER), and p2p on a
             # collection that is not shared stays all local and says so. The worker applies it at its next
             # round — an edit or a switch needs no restart — and each collection's file is in force again in
             # any other mode. One resolution for the worker and every page (`collections.desired_embed_mode`)
             embed_down_max = "400Mbit"   embed_up_max = "40Mbit"   chat_down_max = "50Mbit"   chat_up_max = "10Mbit"
             # each mode's own network budget, in [budget]'s grammar: while the node is in the mode it stands in
             # `[budget] down_max` / `up_max`'s place (the schedule, the reserve and an override apply on top;
             # query mode's keys keep the first name, `chat_*`; custom mode has none: [budget]'s);
             # unset, [budget]'s. Read by the worker each round: an edit needs no restart. A key this table does
             # not know is refused. WHICH mode the node is in is not here: it is the node's state (§7.8's tiers)
[peers]      addresses = ["http://peer.example.org:8742"]   # the bootstrap of 04 §4.2, where the peer answers the
             # messages of 09 §9.9 (a bare host:port is http); `share peers add` writes here, each address once
[peers.pins] "http://peer.example.org:8742" = "ed25519:…"   # a digest from that address under another key is discarded
[share]      patch_cache_s = 604800   # how long a part patch computed for a peer is kept for the next (09 §9.9;
             # added 2026-10-12): 0 deletes it once served
[translate]  reading = { la = "index-translate-9b", grc = "index-translate-9b" }   # what is READ (the Ask
             # page's results, the reader) in a listed source language goes to that model, one item per call,
             # falling back to TRANSLATE_MODEL; searches never use it. Node-wide, in no Codex (added 2026-10-12)
             slots = 4   # optional: how many segments TRANSLATE_MODEL's server decodes at once (MADLAD's
             # `parallel:N`, 1–32). The worker writes it into the model's file through LocalAI's model-config
             # API at start and every 10 minutes; the client sends a question's segments as one wave of the
             # server's own slots. Absent, the model's file is left as it is (added 2026-11-10)
[dht]        enabled = true
[admission]  bytes_per_hour = "64MB"   objects_per_hour = 1000   queue = "256MB"
             # 08 §8.2: what this peer accepts per hour from keys whose work it has not seen
             # reproduced. Local, never negotiated; 0 accepts nothing from strangers
[ask]        latency_budget_ms = 8000                   # the reranker's bound at the default depth
             translate_share = 0.90                     # a translated query goes out only into each collection's
             # MAIN languages: its one-language text indexes, largest first by documents, until they hold this
             # share of the collection (0 < share <= 1; 1.0 is every one of them). The others are searched by
             # the vector leg, and by text only in the query's own language (05 §5.2; amended 2026-10-10)
             extended_share = 0.99                      # the reader's EXTENDED scope (all_languages: "extended";
             # 05 §5.2, added 2026-12-12): the same walk to this share — every language but the very rare ones.
             # Below translate_share it is read as translate_share
             answer_lang = "en"                         # the AI summary's language for a question
             # written in NO language — a name alone ("Caravaggio"), never read as the language of the name's
             # nation — where the reader chose none in the Ask page's settings; a question written in a language
             # is answered in it (05 §5.6, added 2026-12-16)
             speed_rerank = {}                          # under the reader's SPEED,
             # a collection reranked by a model named here is reranked by the model it maps to, on the same server
             # and API, in that model's window of 2,048 tokens (05 §5.6, added 2026-12-13), e.g.
             # { "louise-rerank-nemotron-1b" = "louise-rerank-bge" }. A model not named keeps its own. Absent: this
             # default, which names none — Speed reranks as Quality does (operator, 2026-12-13, B: bge saved 0.18 s
             # a median list, cost 0.39 s at p95 and MRR@10 0.314 against 0.531)
[web]        idle_trim_s = 900                          # after this many seconds without a QUESTION (an Ask request:
             # the Ask page's routes, /api/search, /api/ask/…, /v1/chat/completions), the web gives back the heap
             # it freed, once, with glibc's malloc_trim(0); 0 never. Read at every check, so an edit needs no
             # restart; `node show` and the System page show the value in force (app/engines/idle_trim.py `timeout_s`;
             # operator, 2026-11-22: the web under 1 GB, "after 15 minutes without a question")
[models]     load_timeout_s = 120                       # the bound on LOADING a model its runner reports as not
             # loaded (LocalAI's GET /system): Louise warms it with a minimal request first, so no request's
             # budget or timeout holds a cold start; a model measured on the node has its own bound
             # (app/model_loads.json, docs/notes/model-profile.md), this is every other's. A load past it is a
             # deferral (embedding) or a fallback that says "model loading took longer than N s" (05 §5.6)
             # (added 2026-10-09)
             keep_ask_resident = true                   # A TRIAL (operator, 2026-11-08: "keep every model Ask uses
             # resident on the card"; "The load all is a test"): the worker preloads, never pins, the chat,
             # translation and reranking models and the encoders of every served collection on on-demand, all or
             # p2p, each when the card has room under the reclaimer's line and the set's budget holds it
             # (app/engines/resident.py; §7.3 `node resident show`); false: not preloaded
             preload_speech = true                      # the [speech] models preloaded the same way (operator,
             # 2026-11-08: "Chat, speech, rerankers, madlad are preloaded too"); false: loaded at their first use.
             # Paused or seed-only preloads neither. Either way nothing is unloaded for being idle — "only if
             # space is claimed", and then in THE ROOM'S ORDER below (added 2026-11-08; amended 2026-12-23)
             encoder_silent_alarm_s = 600
             # AN ENCODER THAT ANSWERS NOBODY IS SAID (added 2026-12-23, the operator's "4";
             # docs/notes/backend-recovery.md R4): past this many seconds with no answer to anyone while
             # documents wait, the card of every collection it encodes says so (a hold that lifts by itself at
             # its first answer), and the log says it once. No document is blamed
             make_room = "unload"   page_floor_gib = 12   page_over_gib = 3
             # HOW A LOAD THAT DOES NOT FIT THE CARD GETS ITS ROOM (added
             # 2026-11-24, operator: "Extend page instead of unload to the dense models"). "unload" (the default):
             # models give way in THE ROOM'S ORDER (amended 2026-12-23, docs/notes/room-order.md; it replaces
             # 2026-11-16's "oldest real use first", which survives as the order's ageing): a park before a stop;
             # the models not needed soon by the mode first, by GreedyDual-Size (H = L + cost to bring back cold
             # per GiB, L in node.sqlite `room_inflation`); then the needed soon, the cheapest to bring back
             # first and the biggest last; and IN QUERY MODE a load that is no person's question's takes room
             # only from its own tier and below — a higher tier's model stays and the load waits (B2, 12-20).
             # Needed soon: query mode, the mode's chat model, MADLAD, the voice and the LAST QUESTION's
             # collections' query encoders and rerankers (until the next question, node.sqlite
             # `last_question_scope`, operator 2026-12-23 "B"); embed mode, the encoders with documents to
             # embed; custom, both. The costs: app/model_costs.json (`tools/measure/paged_or_parked.py
             # --write`), estimated and said so where unmeasured. Every path follows it: a load, a refusal,
             # the question's card, the card given back to the embedders, the host's claims. "page": for a load WORK
             # is waiting on, nothing is unloaded while the host can hold what the card cannot — MemAvailable
             # less the shortfall stays at or above `page_floor_gib` — and the driver moves idle models' memory
             # to host memory and back at their next use (measured on the B70: 0.2–0.4 s more on a small model's
             # next request, 7.5–8.7 s after an unload); under the floor, the host unread, or a model whose
             # paged load failed: unloaded as before. NEVER FURTHER OVER THE CARD THAN WAS MEASURED: the loaded
             # models at their largest plus the load may exceed the card by `page_over_gib` at most (3; 3.5 held
             # on the B70 with a context made on demand in it), and the host keeps a context's worth
             # (3,262 MiB, the keeper's reserve) above its floor — a context a full card refuses kills its
             # backend. Past either, unloaded as before. The keeper's own preloads keep "unload" either way. It
             # needs the engine's two switches in every llama.cpp model's file and LocalAI's memory reclaimer
             # off (deploy/vega/stage/localai_settings.py reads this key); `node resident show` says the rule,
             # the host's memory against the floor, and a reclaimer left on (app/engines/model_evict.py).
             # IN QUERY MODE THE RULE IS "page" WHATEVER THIS KEY SAYS (amended 2026-11-25, operator: "A for
             # paging" — in query mode nothing is unloaded to make room while system memory allows): for every
             # load, the keeper's own too, and with no bound over the card but the host's floor
             # (`page_floor_gib` and a context's worth above it). Measured that day in query mode: about 45 GiB
             # of models on the 32 GiB card, 13–15 GiB of them in host memory, the large chat model at the speed
             # of an unloaded card, a query encoder wholly in host memory back in 0.2–0.3 s against 5–24 s for
             # a cold start; and since engine 619655e5833b a context the card cannot hold is refused and asked
             # again, no longer a dead backend. In embed and custom mode this key and `page_over_gib` stand.
             # A REFUSAL IS ANSWERED BY UNLOADING, IN EVERY MODE (amended 2026-11-29, operator: "B"): where the
             # card refuses a question's query encoder memory (503 `no_room_on_device`), the driver could not
             # page it, so a context's worth is made by unloading in the room's order — never the question's
             # own chat model, translator or reranker — and the query is asked once more (app/engines/embeddings.py
             # `embed_query`, app/engines/model_evict.py `room_for_refused`). A MODEL LOADED BY HAND (LocalAI's page,
             # a script) IS ADOPTED (the same day, "B": "Louise adopts what it finds"): a candidate like the
             # others, its last use the later of when Louise first saw it and when it last saw it working
             # (`state/hand-loads.json`, apart from the use record); LocalAI's own pin still keeps it.
             # ONE CHAT MODEL AT A TIME (operator, 2026-12-14: "Not more than one chat model is loaded a a time,
             # make it permanent"; it widens 2026-11-29's one LARGE chat model at a time): EVERY chat model —
             # the modes' three, the describer, the summaries', every candidate — shares LocalAI's
             # `concurrency_groups` "louise-large-chat" in its file, so LocalAI unloads the other first, whoever
             # asks; the translator, rerankers, encoders and voices stay out. The worker's start says any chat
             # model platform.toml names whose served file is outside the group (app/engines/chat_group.py).
             # LEAVING A PAGING RULE GIVES THE HOST ITS MEMORY BACK (added 2026-11-25, after the first switch from
             # query to embed mode left 15.9 GiB of idle models in host memory beside the parse pool): where
             # the rule in force is not "page", a model known to Louise that the driver holds in host memory
             # (it reads nothing on the card, or under half of what it holds AT REST where the node knows
             # that — never judged against its largest, which holds a working context), idle for a minute,
             # not pinned and not busy, is unloaded by the keeper's next beat, at most once an hour a model
             # and never beside a load of the keeper's own — and loaded back ONTO THE CARD by the keeper where
             # its budget holds it, at its first request otherwise; one that is on the card stays, LocalAI's
             # to claim (app/engines/model_evict.py `host_leftovers`)
             # LocalAI's memory reclaimer follows the rule IN FORCE, held by the keeper's beat: off where idle
             # models are paged (query mode, or "page" here), on otherwise — a switch of mode moves it, and a
             # deploy that set it from this key alone is corrected at the next beat (app/engines/localai_reclaimer.py)
             # PARKED, WHERE A MODEL CAN, INSTEAD OF STOPPED (added 2026-11-25, operator: "Do parking."; it needs
             # LocalAI's park patch and `park: true` in the model's file, and changes nothing without them):
             # wherever the lines above say "unloaded", a model LocalAI lists as one that parks gives its room
             # back by moving its weights to host memory — its process stays, and its next request brings them
             # back in the time of a copy (15.5 ms measured for bge-m3, against 6–34 s for a load) — and is
             # stopped only where it cannot be parked. `page_floor_gib` is ALSO the host memory that must stay
             # available once weights are parked there: the keeper writes it to LocalAI
             # (`park_host_floor_bytes`), which checks it before each park, and when the host falls under it
             # the parked model used longest ago is stopped, one a beat. A parked model is listed as loaded and
             # is not on the card: its return is a load its room is made for, and a return the card refuses is
             # "no room now" (HTTP 503, type no_room_on_device) — a deferral for every caller, never an error
             # on a document. `node resident show` says which models park and which are parked
             # (app/engines/model_evict.py, app/engines/model_load.py, docs/notes/parking-keeper.md)
             chat_large = "louise-chat-qwen3.6-35b-a3b"   chat_small = "louise-chat-qwen3.5-9b-q4-p0"
             translate = "louise-translate-madlad"
             image_to_text = "<a vision model>"
             speaker = "<a speaker encoder>"
             # SPEAKER RECOGNITION (added 2026-12-09; docs/notes/speechbrain-stt-and-speaker-id.md §3.3): the
             # speaker encoder LocalAI's `POST /v1/voice/embed` answers for, on CHAT_URL's model server. Unset:
             # speaker recognition is off — nothing offered, called or logged. Its bounds are [speaker]'s.
             # IMAGE TO TEXT (added 2026-11-29, operator: "Add in the configuration parameters a model for image to
             # text"): the model that says in words what a picture shows, on CHAT_URL's model server — a step-sister's
             # describer reads it (02 §2.7). Unset: no picture is described here, and no chat model stands in for it.
             # The System page's Models panel writes it with the others; read on every request (app/store/config.py
             # `image_to_text_model`).
             # the chat and translation models OVER the environment's CHAT_MODEL and TRANSLATE_MODEL, which stay
             # the defaults; unset, the environment's. Read on every request, no restart (app/store/config.py). The
             # System page's Models panel writes them, with [translate] reading and [speech] (amended 2026-11-15,
             # operator: "I want them to be editable from the page for quick testing"). TWO CHAT SETTINGS (amended
             # 2026-11-25, operator: "The current chat model setting becomes 2 chat settings, large one and a small
             # one"): `chat_large` answers in query mode, `chat_small` in embed mode (§7.3 `node mode`). `chat`, the
             # one setting there was, is CUSTOM mode's model ("freely select the chat model") and what each of the
             # two reads when unset — so a file that names only `chat` answers with it in every mode — before the
             # environment's
[room]       # EVERY TIMING OF THE CARD'S ROOM (added 2026-12-23, operator: "make any hard coded timing
             # configurable (i.e. K4 120s) for future tuning"; docs/notes/room-order.md §4.7): seconds, each
             # a positive number; a key left out keeps its default, below. Desired state, read again on edit
             # within a second, no restart (app/engines/room_timings.py). Not here: HTTP timeouts, the
             # lifetimes of cached reads, the rate of a log line
             chain_idle_s = 120                         # a question's chain with no step is dropped (K4)
             conversation_s = 300                       # query mode: a load no question asked for never unloads a model used within this (B3)
             embed_recent_s = 1800                      # embed mode: an embedder used within this is not unloaded (12-02)
             embed_late_s = 120                         # embed mode: how much longer a question's load may wait (12-17)
             question_linger_s = 300                    # corpus work stays aside, and the keeper loads nothing, this long after a question's last step
             embed_pin_idle_s = 120                     # an idle embed stage's encoder pin is released after this
             room_wait_s = 10                           # the wait for the card to show the memory an unload gave back
             room_poll_s = 0.5                          # its poll
             work_wait_s = 30                           # a load that waits for the work beside it
             work_poll_s = 1                            # its poll
             page_again_s = 3600                        # a model whose paged load failed gets its room by unloading for this long
             paging_held_s = 600                        # how long a page's promise of host memory holds
             host_idle_s = 60                           # a paged leftover must be idle this long to be stopped
             leftover_again_s = 3600                    # the same model is stopped as a leftover at most once in this
             park_bind_after_s = 120                    # a new process is stopped, not parked, until its run is bound this long
             park_refused_s = 3600                      # a refused park is not tried again within this
             keeper_reevicted_within_s = 600            # a preload found off the card within this is backed off
             keeper_retry_unloaded_s = 120              # a warm that left its model unloaded is tried again after this, doubled at each repeat
             keeper_penalty_halving_s = 7200            # the keeper's eviction penalty halves after each of these
             keeper_settle_s = 600                      # after a resume the keeper waits this long
             keeper_margin_window_s = 21600             # the working margin is the peak over this window
             keeper_margin_bucket_s = 600               # in buckets of this
             keeper_start_hold_s = 600                  # embedding waits for the keeper's preload this long after a start
             keeper_first_beat_wait_s = 120             # and for its first beat at most this
             at_rest_s = 10                             # a model's bytes must stay the same this long to read as at rest
             ahead_every_s = 0.5                        # the question's load ahead reads the card this often
             ahead_fast_s = 10                          # for its first this many seconds
             ahead_slow_s = 2                           # then this often
             ahead_for_s = 60                           # and stops after this
             card_unload_retry_s = 2                    # the question card asks a busy model again after this
             card_watch_every_s = 1                     # the worker's question watcher looks this often
             twin_room_wait_s = 15                      # a gate twin's wait for its room
             twin_room_poll_s = 0.5                     # its poll
             mode_answer_wait_s = 120                   # a mode switch waits for an answer in flight this long
             mode_room_poll_s = 5                       # a mode switch asks the new chat model's room again this often
             mode_wake_s = 0.25                         # a mode switch checks the condition it waits on this often (W1)
             behind_grace_s = 60                        # a caller behind a load goes on this long after the load ended
             keeper_backoff_first_s = 600               # the keeper's first back-off
             keeper_backoff_cap_s = 7200                # the cap of the keeper's back-off
             keeper_own_unload_slack_s = 5              # Louise's own unloads are told from evictions within this slack
             park_idle_s = 1.2                          # the idle a model is left before a park (LocalAI refuses one within ~1 s of a request)
             mode_room_wait_s = 240                     # a mode switch waits for the new chat model's room this long
             person_quiet_s = 5                         # a person's question or reading holds the card within this
[speaker]    threshold = 0.60   margin = 0.10   enrol_min = 0.70
             # (added 2026-12-09) cosines of L2-normalised voice vectors, all PROVISIONAL and favouring "unknown"
             # until the household measurement sets them (speechbrain-stt-and-speaker-id.md §3.3 item 8): a name
             # needs the best enrolled voice at `threshold` or over and `margin` over the second; an enrolment
             # clip under `enrol_min` to the clips' mean is refused
[speech]     stt_model = "whisper-large-v3"   vad_model = "silero-vad"   tts_model = "omnivoice-cpp"
             tts_voice = "localai://voice-profiles/<id>"   admin_voices = "it=<voice>"
             synthetic_voices = "it=<voice>, en=<voice>"   tts_steps = "24"
             # the Ask page's voice, on CHAT_URL's model server (§7.4 "Speech"; added 2026-11-07): speech to text,
             # voice activity (a clip trimmed to its speech, silence never transcribed), text to speech and its
             # voice. Each optional: a model unset is a voice the page does not offer. `node speech set` writes here.
             # A READER HEARS THE VOICES THEIR PROFILE ENABLES (operator, 2026-12-06: "Users can use cloned
             # voices now if they are enabled in their profile"; replacing 11-16's admin only): an admin hears
             # the voice chosen, else `admin_voices`' voice of the language ("it=<voice>"), else `tts_voice`
             # (operator, 2026-12-08: "Make HAL the fallback and default voice for everyone including admin;
             # keep admin's choice of Philippe for italian"); every other reader the voice they chose among those their
             # Users-tab
             # row enables, else the enabled synthetic voice of the answer's language (`synthetic_voices`), else
             # `tts_voice` (enabled for every reader), else the oldest enabled recorded voice; with no `tts_voice`
             # and none enabled, not read to (`node speech show` says so)
             # `tts_steps` (added 2026-11-25, operator): the steps of one synthesis, 4 to 64, sent with every
             # request to the text-to-speech model; fewer are faster and coarser; unset, the model's own (32).
             # A reading's pieces are made at half of it, then 4 more a piece up to it (16, 20, 24, 28, 32;
             # amended 2026-11-26, operator; 7.4); unset, from half the model's own 32, nothing sent at 32.
             # The node's choice, never a reader's: `node speech set --steps N`, or the System page's Models panel
             # `wake_name` (added 2026-11-27, operator): the name a hands-free reader calls the page by
             # ("Philippe, …"; docs/notes/hands-free-voice.md); unset, Philippe. `node speech set --name N`
[certifier]  valid_from = "2026-10-07T00:00:00Z"        # this node as a certifier (09 §9.11): from when its own key certifies, and
             # revoked_at = "…"                          # when it was revoked — the anchor document it serves at
                                                        # /.well-known/louise-certifier.json says so; the collections listed there are
                                                        # the held ones whose Codex names this key (added 2026-10-07)
             # of 50; a deeper list gets it in proportion (05 §5.6)
[deposit]    encoder = "http://nas:30450/upstream/granite-embedding-107m-multilingual"
             # the encoder a deposit collection is created with when none is named (02 §2.9);
             # granite-embedding-107m-multilingual, LocalAGI's own default, unless changed here.
             # The SERVER, as [encoder]'s url; with it, the rest of the [encoder] block a new deposit
             # collection's file is written with (amended 2026-10-09):
             api = "openai"                     # openai (default) · ollama · vega, as [encoder]'s
             # embed_model = "…"   query_model = "…"
             #                                  # optional; absent, the model the URL names (…/upstream/<model>),
             #                                  # else `create deposit` is refused — never the encoder's label.
             #                                  # Required, both, with api = "vega" (LocalAI: one address, every model)
             space = "deposit-space.toml"       # its space block (a TOML, or a JSON file by its `.json` name), beside this file: read once, by the
                                                # first deposit collection on it; later ones copy its space
             # or: space_from = "sha256:…"      # a Codex to copy the space from instead
[deposit.collections.alice]  space_from = "sha256:…"    # one name's encoder, for a collection a client creates
```

**`collections/<name>.toml`** — one held collection; the file existing
is the collection being held:

```toml
codex  = "sha256:…"                            # the collection_id this name holds; shard/codex.json's inner hash must equal it (09 §9.3)
title  = "PubMed"                              # optional: the name every page shows for this collection on this peer (Library, Ask,
                                               # System), never published; else the Codex's descriptive.title up to its first " — ".
                                               # Names two collections would share get " · " + their ENCODER's name, in as few of
                                               # its words as tell them apart ("Project Gutenberg · Nemotron", "· Qwen3"; operator
                                               # 2026-11-28, A), and where two share the encoder too, " · " + their collection_id's first 6 hex
                                               # (app/store/display_names.py; operator 2026-11-13). The card's "rename…" writes it and moves
                                               # no folder: the local name stays the folders', the files' and the command line's, and
                                               # `hold` commands also take the shown name where it is unique
slices = ["year=1975-1979", "year=1980-1984"]  # or "all"; a list is PART of the collection, held by `share fetch --slice` (§7.3)
                                               # (2026-10-31) where one origin holds every slice (wikidata: one dump, every
                                               # family), the node PROCESSES only the slices listed: in_scope is narrowed to
                                               # them after each scan, and the stages wait for it (app/engines/slice_scope.py)
embed_slices = ["family=person", "family=work"]  # optional (2026-10-31): the slices the encoder spends on, out of those held;
                                               # absent = every slice held. A document outside them is marked "not embedded
                                               # here" (embed_done = -1): never an embed candidate, never counted embedded,
                                               # back to 0 when the list grows; one already embedded keeps its vectors.
                                               # The Library shows it on the card ("Embedded: 9 of 14 families: …") and
                                               # offers it in the grow dialog's "embed" group, both read from
                                               # `slice_scope.embed_view` (amended 2026-11-07); an edit makes the worker
                                               # scan at once, the pipeline waiting until it is applied
embed_select = "smart"                         # optional (2026-11-02): which documents held are embedded — "all", or "smart"
                                               # (wikipedia's default): every English article, plus for each Wikidata item the
                                               # longest article in another language when the English one is missing or shorter;
                                               # the rest marked "not embedded here" as above (app/engines/embed_select.py,
                                               # docs/notes/wikipedia-smart-embedding.md); `louise dev embed-select` previews it
embed_text = false                             # optional (2026-12-24): the grow profile's Text box — while `embed` embeds, whether
                                               # this node embeds its text; absent = true. Unchecked, the embed stage offers no
                                               # document and marks none; checked again, it goes on where it stood
embed_figures = true                           # optional (2026-12-24): the grow profile's Images box — while `embed` embeds,
                                               # whether this node embeds its figures (a space with `space.figures` only; refused
                                               # elsewhere); absent = true. `embed = "off"` embeds neither (operator, 2026-12-24:
                                               # "Embedding mode rules any kind of embedding. Embedding of text and images must be
                                               # different check boxes in the grow profile page"). The worker's figures keeper runs
                                               # `hold figures embed` (app/node/worker_figures.py, docs/notes/figures-embed-stage.md)
# A STEP-SISTER (02 §2.7, amended 2026-11-29) names no `method` here: her method is in her Codex
# (`step_of.method`, inside collection_id). Her state (`state`, as it is merged) is her own: when her source is offline she
# keeps it, and the cascade waits for the source, as for a locked one.
method = "wikipedia-versions"                  # an ANNOTATIONS collection only (2026-11-12): the method its claims are made by,
                                               # re-run by the worker once the collection annotated holds a newer snapshot,
                                               # then `annotations update` with its output (app/hold/annotation_methods.py,
                                               # docs/notes/annotation-methods.md); absent = the claims are given by hand;
                                               # the Library's card ticks it ("update by itself", 2026-11-13)
kinds  = ["records", "vectors"]
embed  = "on-demand"                           # off | on-demand | all | p2p: what the node's encoder spends, never what search uses;
                                               # all = every part itself ("all local"), p2p = the parts rendezvous gives this node,
                                               # published as it goes ("all p2p", 04 §4.5) — p2p needs share = true (below; 2026-10-19)
share  = true
locked = true                                  # optional (2026-11-27, operator: "It simply stays frozen as it is"): KEPT AS IT IS —
                                               # not searched or shared, nothing fetched or processed for it, its models not
                                               # loaded for it (another collection's use of them aside); it can only be renamed,
                                               # exported or removed. Absent = false. The node refuses it as it refuses a file
                                               # naming no encoder (§7.8 "Refusals"), and shows it on a Locked card with those
                                               # three acts and its lock box; every other command naming it exits 2, and its
                                               # file takes no other value but `title` until it is unlocked. Refused while a
                                               # sister reads its text index (docs/notes/sister-shared-index.md): she is
                                               # unshared, or locked, first. `hold collection lock|unlock`, `--set locked=…`
                                               # (app/hold/collection_lock.py, docs/notes/collection-lock.md)
hidden = true                                  # optional (2026-11-28, operator: "hides the collection to the non admin users"):
                                               # SHOWN TO ADMINS ONLY. Run as any other — fetched, embedded, shared as `share`
                                               # says — and to every viewer who is not an admin (§7.4: a user, the depositor, a
                                               # guest) as if it did not exist: not listed, searched or read, its claims (an
                                               # annotations collection's) never attached, shown or walked; named, it is unknown.
                                               # Absent = false. The Library's hide box, `--set hidden=…`
                                               # (collections.hidden_from, docs/notes/collection-hide.md).
                                               # A re-creation's interim (`<name>.next`) is created with its
                                               # predecessor's `hidden = true` (2026-12-19, recreate.predecessor_display)
state = "ready"                                # optional (2026-11-29, operator; docs/notes/collection-states.md): ONLINE — `ready`
                                               # (its vector table on the fastest disk) or `lazy` (on a slower, bigger one, its
                                               # indexes too) — or OFFLINE — `shelved` (a whole copy on the archive root) or
                                               # `boxed` (the same, every derived index pruned: the form a collection travels in).
                                               # Offline is kept as a lock keeps it — searched by nobody, admins included, nothing
                                               # fetched or processed for it, its models not loaded for it, only renamed, exported,
                                               # removed or given another state — and, unlike a lock, it STILL SEEDS what it holds
                                               # as `share` says (operator's Q3: peers do not see it go dormant, 08 §8.6), and
                                               # `share` is the one setting it still takes, from the Archive tab's seed box
                                               # (operator, 2026-12-17: "Boxed collections can be seeded or not, it shall be
                                               # selectable in the archive tab"; a locked one does not). Absent:
                                               # online, where its table is. Going offline asks the lock's refusals (a sister reading
                                               # its text index, a folder it fetches for another); coming online asks the unlock's.
                                               # ready / lazy place the vector table: the Lance root / the directory beside
                                               # the collection (`hold collection state <c> <state> --apply`, the collection
                                               # paused; app/store/vector_place.py `LAZY`, 2026-11-29). shelved / boxed place the
                                               # whole folder on the archive root (LOUISE_ARCHIVE_ROOT) behind a link that
                                               # takes its name, copied, verified, switched, resumable (app/hold/shelf.py); boxed
                                               # first prunes every derived index (`shelf.prune`), which the worker builds
                                               # again once it is online. THE RUNNING WORKER moves them (operator, 2026-12-07,
                                               # "C": app/hold/shelf_mover.py, a beat a minute, one collection at a time, under its
                                               # own lock, the seeder let go of its manifest); with the node stopped,
                                               # `--apply` does the same. Back ONLINE with its folder still on the archive
                                               # root, it stays kept — not searched, not run — until the worker has moved it
                                               # back (`collections.coming_back`), then served from its place.
                                               # `hold collection state`, `--set state=…` (app/hold/collection_lock.py `set_state`),
                                               # and the web's buttons (operator, 2026-12-07): a Library card's shelf…, the
                                               # Archive tab's unshelf… / box… (shelved) and unbox… (boxed), each confirmed
                                               # first; online = ready, or lazy where its table is beside it (app/hold/archive.py).
share_slices = ["year=1980-1984"]              # optional: serving narrowed to these slices (`share --slices`); absent = all held
share_kinds  = ["records"]                     # optional: and these member kinds (`share --kinds`); terms, validation,
                                               # calibration and seals are served whatever it says (amended 2026-10-07)
source = "origin"                              # origin | shard: where the documents are read from — the plugin's corpus, or
                                               # the record parts held (the value was "drag" until 2026-10-11); `share fetch` writes "shard", and such a collection
                                               # is never `records build`-able here (amended 2026-10-07: the key did not exist)

[encoder]                                      # required: a collection names its own encoder, there is no default at run time
                                               # (the default encoder is a creation default, 02 §2.4, amended 2026-11-29)
                                               # the endpoint that serves the Codex's encoder: a MODEL on the node's model
                                               # server (LocalAI, behind VeGa), never a device — VeGa states the run,
                                               # device included, with a receipt for every answer (03 §3.3)
url = "http://nas:30450/upstream/medcpt-article"   # the SERVER, never the endpoint: the client appends
                                               # /v1/embeddings (openai, vega) or /api/embed (ollama) — a url that
                                               # already ends in either is wrong (amended 2026-10-09)
query_url = "http://nas:30450/upstream/medcpt-query"   # a bi-encoder's query side, a server too; absent when symmetric
embed_model = "medcpt-article"                 # required: the model documents are embedded with
query_model = "medcpt-query"                   # required: the model questions are embedded with; one model doing both
                                               # is named twice. Where the URL names a model (`…/upstream/<model>`) the
                                               # key is that model, else the file is refused; where it names none
                                               # (LocalAI's /v1/embeddings, vega) the key is the request body's `model`,
                                               # each side its own (amended 2026-10-08: one `model` key named the
                                               # document side only; no alias, an old file is refused until
                                               # tools/migrate_model_keys.py rewrites it)
figures_model = "medcpt-article-figures"      # optional, a space with `figures` only (09 §9.3): the model its figures are
                                               # embedded with; absent, `<embed_model>-figures`, and its CPU twin that name
                                               # with -cpu. Refused where the URL names a model (added 2026-12-13,
                                               # docs/notes/figure-embeddings.md)
figures_concurrency = 3                        # optional, figure requests in flight at once on the figure load; absent, 3
                                               # (operator 2026-12-17, "A"); the gate measures the run at these lanes
api = "openai"                                 # openai (default) · ollama · vega: LocalAI's /v1/embeddings with a `vega-` model
                                               # named by `embed_model`/`query_model`; every vector, a query's too, taken only with its VeGa
                                               # receipt, whose run is the answer's (amended 2026-10-08, docs/notes/vega.md)
batch = 16                                     # optional: chunks a request carries; absent or 0, the node's EMBED_BATCH. A run
                                               # writes batched answers only once the gate measured it at this batching
                                               # (it runs again by itself when the batching changes). Not in the space
                                               # (added 2026-10-31: wikipedia's embedding was bound by one chunk a request)
concurrency = 4                                # optional: requests in flight; absent, 1. `batch` and `concurrency` are RAGE's
                                               # settings (01, docs/notes/rage.md). ABSENT, each takes the setting
                                               # recommended for this node's card type in the SHARD
                                               # (09 §9.19), when one is; written here, the file's value wins — the
                                               # recommendation is never binding (amended 2026-11-01). WRITTEN AT CREATE
                                               # from a collection held here the same encoder serves — the same space
                                               # first, else the same model at the same endpoint: its `batch`,
                                               # `concurrency` and `device`, the keys its file states (amended
                                               # 2026-11-10, operator: what is built for normattiva-nemo is reusable
                                               # for the other legal collections); the gate measures them as any other

[fetch]                                        # optional (*added 2026-11-30*, the operator: "Add fetching parameters per
                                               # source (collection) like num parallel connections, retry delay, max
                                               # requests per day"; app/acquire/fetch_settings.py `effective_spec`)
connections = 2                                # at most this many at once on each endpoint; only TIGHTENS the origin's
                                               # own etiquette (the spec's max_conns), never loosens it
retry_delay_s = 60                             # the first wait after an origin's episode (a 5xx, 429, a timeout),
                                               # doubling each attempt; a Retry-After wins whatever its size
max_requests_per_day = 50000                   # requests a pass starts on the source in a UTC day (a file and its
                                               # sidecar one each, a unit one); past it the rest stays pending for the
                                               # next day — deferred, nothing written. Counted in the collection's state
refresh = "weekly"                             # weekly | monthly | off (*added 2026-12-22*, the operator: "Weekly for
                                               # legal, monthly for the rest. The update frequency from source can be set
                                               # by each peer, or not be set at all relying on the p2p seeding"): how
                                               # often THIS PEER asks the source once the collection is made — the
                                               # fetch and the whole corpus walk, at night (`update.window_open`).
                                               # Absent: the plugin's template's — weekly for eurlex, legi, neuris and
                                               # normattiva, monthly for the rest (fetch_settings.refresh_of). "off":
                                               # never asked again; what changes arrives from the peers. Until a fetch
                                               # pass has seen the origin whole (the creation), it is asked at every
                                               # DISCOVER_INTERVAL_MIN whatever this says (worker_acquire.discovery_reason)

[reranker]                                     # optional (05 §5.6): this node's reranker for this collection
url = "http://nas:30447/v1/rerank"             # the full endpoint, path included — unlike [encoder]'s url
                                               # (amended 2026-10-09)
api = "jina"                                   # jina: {query, documents} (llama.cpp's /v1/rerank) · tei: {query, texts}
rerank_model = "bge-reranker-v2-m3"            # required with the block: the request body's `model`; equal to the model
                                               # a `…/upstream/<model>` URL names (amended 2026-10-08)
window = 2048                                  # optional: the longest candidate read, in the model's tokens; a longer one
                                               # is cut before it is sent (05 §5.6, amended 2026-10-21). 0: uncut
calibration = { a = 0.83, b = -2.1, rerank_model = "bge-reranker-v2-m3", judged = 2140, set = "fusion-1" }
                                               # optional: this reranker's score as a probability of relevance on THIS
                                               # collection, P = 1/(1+e^-(a·score+b)); a > 0. Written from the output of
                                               # tools/measure/fusion_calibration.py score. Used only under the model it
                                               # names (05 §5.6, amended 2026-10-31)

[[sources]]                                    # a deposit collection only (06 §6.7): one per subscribed URL
url = "https://example.org/sitemap.xml"
interval = 60                                  # minutes
```

The encoder endpoint is the collection's `[encoder]` and nothing else: a
node has no default encoder at run time, and a file that names none is
refused (operator, 2026-09-18). The default encoder (02 §2.4, *amended
2026-11-29*) is chosen once, when a collection whose recipe states no
`space` is made by `hold collection new`, and written here like any
other; a plain `create` of such a recipe is refused, naming `new`. `hold collection create` writes the endpoint it
was given (`--encoder`, `--query-encoder`) into the file it creates, with
`api` (`--api`, openai unless given) and `embed_model` and `query_model`:
the model each side is given (`--embed-model`, `--query-model`), else the
model its URL names; a symmetric encoder's query side is the document
side's model. A URL that names no model (LocalAI's one address, `vega`)
and no flag naming it is refused before anything is created — never
answered with the space's encoder label, which names no model any server
is asked for — and so is a flag that is not the model its URL names. The
calibration set is embedded on that `api` with those models. The flags
are node-local, beside `--encoder`, and never in the recipe, whose
`space` block is hashed into the Codex; the create route takes
them as `api`, `embed_model` and `query_model`, and `share fetch
--encoder` takes the same three flags (amended 2026-10-09; 2026-10-08
fell back to the label). The Library sends none of them: where a route is
given no `encoder`, the NODE determines all four — its model server, and
the model there whose stated run loads the Codex's weights, each side its
own — and where nothing it runs loads them it says so in plain words
instead of asking (§7.4, *amended 2026-10-25*, RULE 2). A deposit
collection's file (02 §2.9) takes `[deposit]`'s `encoder`, `api`,
`embed_model` and `query_model` — the models, where `[deposit]` names
none, from the URL, under the same refusal. `[deposit]` is checked at
load as an `[encoder]` is: `api` one of the three, both models with
`vega`, a model the URL names agreeing with it. A creator naming another
endpoint (`--encoder`) names its `--api` and models with the flags, else
gets the default `api` and the model its URL names (amended 2026-10-09). A file whose
`[encoder]` or `[reranker]` lacks its model keys, still has `model`, or
names a model its URL does not is refused for that collection, its
reason where refusals are shown; the node keeps the others. The reranker resolves
the collection's `[reranker]`, then `RERANK_URL`; with neither, the list
keeps its fused order and says so (05 §5.6). `embed
= on-demand` computes vectors lazily, for the chunks a search needs; a
vector computed that way is bundled and shared like any other. Search
runs over whatever vectors exist regardless of the mode.

**Two axes, one meeting point** (amended 2026-10-19, operator). `embed`
says what this node's ENCODER spends: `all` ("all local" in the Library)
embeds every part itself, whoever leads it, and its duplicates become
checks (04 §4.5); `p2p` ("all p2p") embeds the parts rendezvous gives
this node, with the cascade, and publishes as it goes — the embed stage
does the first and the worker's PUBLISHER the second (*amended
2026-10-19*): on its own thread, every `PUBLISH_BEAT_S`, where the mode
embeds, the open parts whose vectors the node holds are bundled through
the node's own ladder, recorded in the coverage map and announced; a
pass is bounded by `PUBLISH_BUDGET_S` and resumes at the next beat. It
is `share contribute`'s pass without the build, run under the lock the
worker already holds, so a node no longer has to pause a collection to
publish it — and it runs for EVERY shared collection whatever its
`embed` says, since sharing means every embedding held leaves as
bundles (below): the parts a night under `p2p` finished leave in the
morning under `on-demand`, not at the next night's flip. `share` says what
this node makes AVAILABLE — its records, and every embedding it holds as
bundles (04 §4.3), whatever `embed` says and wherever the vectors came
from; a node whose embed is `off` still bundles what an archive or an
earlier run gave it, and every node takes peers' bundles in. The two
meet in one place: `p2p` publishes, so it needs `share = true`. Switching
`embed` away from `p2p`/`all`, or `share` off, releases the parts this
node leads under rendezvous: the next digest, sent at once, carries no
benchmark for the space (04 §4.5, *amended 2026-10-20*). The
Library asks before writing either pair — setting `all p2p` with sharing
off enables sharing; disabling sharing under `all p2p` switches the mode
to `all local`; proceed or abort — and a file edited by hand to say
`p2p` with `share = false` runs as `all`, shown as such on its card.
*Amended 2026-11-25* (operator: "In embed mode you can also choose
local/p2p embedding"): while the node is in EMBED MODE, its embedding
choice (`platform.toml` `[modes] embed_embedding`, the System page) may
stand in the `all` / `p2p` word of every collection whose file says one of
the two — all local or all p2p for the node at once; `off` and
`on-demand` keep their own word, `p2p` still needs the collection shared,
and the card says what the choice did to it.
Beside the drop-down the card reads the two axes: the bounty list (the
open parts of the current snapshot — any peer may embed any of them, 04
§4.5; the parts this node is first for, and those it leaves to the fetch)
and availability (chunks bundled here, chunks taken from peers).

An `[encoder]` URL names a model and never a device. Where the model
runs is the model container's placement, and a change of device is a
change of run, which the gate tests by itself (03 §3.3): nothing in a
collection's file has to follow it. Every request the node makes to a
model endpoint carries the request header `Louise-Level` (09 §9.12).

An encoder that answers as a wrong endpoint would — 404, 405, 401, 403,
a redirect, a body that is not embeddings — pauses that collection's
embedding with the answer as its reason, shown where the gate's pauses
are, until its `[encoder]` changes or the endpoint answers again (asked
every five minutes). A busy one (408, 429, a 5xx) or an unreachable one
defers the batch. Neither is ever an error on a document; only a 400,
413 or 422 about one input, the batch split down to it, is (amended
2026-10-09). A request that times out defers too, and holds the encoder
as busy — nothing sent to it for a minute, doubling to ten while it
answers no one; a search withholds its vector leg and says why. A
document is blamed for a timeout only after three, each one after the
encoder answered other documents since the last, so a hung encoder
blames no one (amended 2026-10-09).

`hold collection create` and `share fetch` write the
file; `hold collection forget` removes it. The name is `--name` when
given, otherwise the plugin's name, or the plugin's name and the first
12 hex characters of the id when that is taken. A file's `codex` is
never edited: a name holds one collection for its life, and another
collection is another name.

**The state directory.** Everything under one root:

```
<LOUISE_ROOT>/
├── platform.toml
├── collections/
│   ├── pubmed.toml
│   └── pubmed/
│       ├── shard/           the copy, the SHARD (`drag/` until 2026-10-11): exactly the tree of 02 §2.6 — what `share` serves, and nothing else; the bytes may live on other storage, mounted here
│       ├── state/           manifest.sqlite (with the origin's flagged issues, 06 §6.1, and its `degraded` rows: a document kept and held out of every stage, `documents.in_scope` 3 — 1 in scope, 0 scoped out, 2 held by rederive — never an error, amended 2026-11-29), cursor, ack.json, attestations/, bundles/, lock — this peer's alone; frozen/: while the collection is frozen, the newer snapshot its alignment is read against, never in the copy (04 §4.3, added 2026-11-07)
│       ├── index/           the text index of the parts held, and the facet values (05 §5.7); a sister reading her sister's text index keeps only her catalogue and facets here (state/text-index.json names `<sister>/index`)
│       ├── lance/           the vector table search reads; while it is built, a link into the build area (`LOUISE_BUILD_DIR`, below); with a Lance root, a link into it (`LOUISE_LANCE_ROOT`, below)
│       └── origin/          the origin files the records are parsed from — 06 §6.2's corpus directory, kept for records-vs-origin; the bytes may live on other storage, mounted here
├── state/                   node.sqlite: the catalogue, coverage maps (09 §9.10), peers seen, runtime overrides, and the node's own telemetry — the query log, the node-wide events, the worker's published samples (*amended 2026-11-28*, operator's choice A: never the first collection's manifest, which a damaged header took down with it; the log copied once from the manifests at the worker's boot); trust.json; web-sources-ack.json (09 §9.13); working-state.json (`node checkpoint`, §7.3); resident-budget.json (the resident budget's measured margin, at-rest and largest model sizes, card total and eviction penalty, written by the worker, read by `node resident show`; §7.3, 2026-11-08)
├── streets/                 the street map (`node streets`), its terms and their acknowledgement; may be a link to a larger disk
├── roads/                   the roads a route is found on (`node roads`), their terms and their acknowledgement; may be a link to a larger disk
└── keys/                    the peer key, at NODE_KEY_PATH
```

**The whole list** (*amended 2026-12-18*, architecture-layout.md §5.1). The
tree above names what a reader needs. EVERY file and folder a collection's
own folder may hold is a row of `app/collection_files.toml`: its path, what
it is, the module that owns it, its kind (the copy, the origin, this peer's
state, the vectors, derived, a verb's marker, a lock, a log, set aside) and
whether it states the collection's id or its space's. Every test that
leaves a collection's folder behind has it walked against that table: a
path no row claims fails the test. `python -m app.collection_files
<folder>` is the same walk, read-only.


**No hard links** (*amended 2026-11-27*, operator, verbatim: "Never use
hard links, always consciously load from a path. It already happened that
you deleted important files because you forgot the hard links"). Nothing
makes a second name for a file. What two collections both use is read
WHERE IT LIES, by its path: a sister's text index (her sister's own, set once at
her creation, moving nothing; checked at boot, withheld in words when
her identity no longer matches, `hold collection unshare` to index her own), a re-check's claims, a re-created collection's origin directory (a symbolic
link, handed over at its holder's forget), a discarded snapshot's part the
build since shares (kept in place). What becomes another owner's own is
COPIED, a reflink where the filesystem clones blocks, after a preflight of
its bytes: a sister's seeded SHARD parts (her own copy, operator's choice B
of 2026-11-27; the standard alternative, content-addressed parts, is in
hold/seed.py), a carried bundle tree, an earlier corpus's units. What an
operation consumes is moved: a method's claims. A symbolic
link names a path and deleting it never deletes its target: it is
allowed; a COPY dereferences it (`cp -L`: the copy holds the bytes, never
the link). A forget whose origin directory goes to a heir whose write lock
is held refuses and names `louise node pause <heir>` (exit 3; nothing
removed). The backend archives (tools/archive_backend.py) hold no hard-link
entry: files sharing an inode are written whole, and an older archive's
link entry is unpacked as a COPY of its target. A third party's runtime
archive is refused if it holds a hard-link member, before it is
extracted. app/format/file_copy.py; enforced by tests/test_no_hard_links.py,
per line.

One mount per kind, a folder per collection (amended 2026-10-12, operator):
with `SHARDS_ROOT` and `ORIGINS_ROOT` set (environment: this node's
paths), `create` makes `<name>/shard` a link to `<SHARDS_ROOT>/<name>` and
`<name>/origin` a link to `<ORIGINS_ROOT>/<name>`; a custom origin is
linked by hand. The paths above, which every manifest stores, do not move,
and a new collection needs no new mount. With `BUNDLES_ROOT` set (amended
2026-10-19, operator), `<name>/state/bundles` is likewise a link to
`<BUNDLES_ROOT>/<name>`: the bundles a peer makes and takes in (09 §9.7)
are a second copy of the vectors its table holds — about 5 KB a chunk, some
55 GB for Gutenberg — and rest with the SHARDs on the bulk storage, not on
the disk that keeps what queries read. An existing collection's bundles
move there with `dev adopt-bundles <collection>`: copied with their sizes
and times (the seeder's root cache stays valid), verified byte for byte,
the old directory set aside as `state/bundles.moved-<time>` for the
operator to delete, the link put in its place. `rename` and `forget` follow
the link as they do the SHARD's.

Parts held once per filesystem (*amended 2026-12-20*, operator, choice A;
docs/notes/sisters-share-the-work.md B1): a part or figures container two
SHARD trees hold with the same bytes rests ONCE, in the node's store
`<SHARDS_ROOT>/.parts/<pieces root hex><suffix>` (`<root>/.parts` without
SHARDS_ROOT), named by its 09 §9.5 `root`; each tree names it at its usual
path by a relative symbolic link (app/hold/part_store.py). A REST form
only: nothing hashed, signed or moved changes, and every reader opens the
path it always has. A seed links where it copied; a re-issue replaces its
own path; a forget removes its own links and says which stored parts no
tree names any more, with their size; they are deleted only on the
operator's yes (`louise hold sisters unreferenced --delete --confirm-bytes
N`). Held parts move into the store, and reading sisters' chunk text
(09 §9.6's REST form) is dropped, by `louise hold sisters migrate`: a dry
run by default, `--apply --confirm-bytes N` with the node stopped. A table
the dry run cannot size (no `source_hash`, a reader's or her writer's) is
named `unsized`; `--prepare` adds the column first, deleting nothing, and
`--apply` refuses until then, so the yes is given to the size deleted.

A fast drive for derived data (*amended 2026-10-20*, operator: "a cache
folder on a fast drive, like nvme or ssd, to be used for such
operations"): with `LOUISE_CACHE_DIR` set (environment: this node's path),
every cache a plugin BUILDS FROM ITS ORIGIN and seeks in while it parses —
pubmed's per-container pack, wikipedia's page-props pack, wikidata's pack
and label table — lives under `<LOUISE_CACHE_DIR>/<kind>/<tag>/`, the tag
the origin's resolved path (physical identity: two corpora may hold a
file of one name). Such a cache is re-creatable and never exchanged; the
archive it derives from, the SHARDs, the bundles and the state stay where
they are. Unset, each cache stays beside its origin, as before. A cache
already built beside its origin is carried in once, whole or not at all,
and left where it was for the operator to delete; a plugin's own setting
(`PUBMED_PACK_DIR`) wins where set. Measured on the node: wikidata's parse
is ~95 % label lookups, 133–179 entities/s a core from the HDD pool while
the scan writes, 1,763 from RAM.

Two caches (*amended 2026-11-14*, operator: "You need 2 caches, one for fast
mmap operations (like vectors caching) and one for things like files
caching (a decompressed corpus archive to be parsed)";
docs/notes/storage-tiering.md §10): with `LOUISE_FILES_CACHE_DIR` set
(environment: this node's path), the kinds app/store/derived.py names `FILES` —
the packs, decompressed archives a parse streams through (pubmed's,
wikidata's chunk files, legi's, wikipedia's page-props) — live under
`<LOUISE_FILES_CACHE_DIR>/<kind>/<tag>/`; every other kind, read at random
or memory-mapped, stays under `LOUISE_CACHE_DIR`. The tag does not depend
on the root, so a kind moves between the two as the same bytes. Wikidata's
label table, read at random inside its pack, is its own kind
(`wikidata-labels`) on the fast cache whenever the two are apart: one
place a configuration, a reader of a table not there yet defers, and the
pack's writer carries it there once (SQLite's online backup), removing the
old copy. Unset, every kind stays where `LOUISE_CACHE_DIR` puts it. The
packs are kept only upon need (*amended 2026-11-14*, operator: "don't
permanently use the solid state caching for them, only upon need"): stamped
when used, removed once idle 24 hours by the worker (once an hour; `dev
cache-evict` by hand), never while being built or asked for, and built
again by their readers.

A build area for vector tables (*amended 2026-11-07*, operator: "B, ssd3
as the build area", docs/notes/storage-tiering.md §8): with
`LOUISE_BUILD_DIR` set (environment: this node's path; app/store/vector_place.py
alone resolves it), a vector table BEING BUILT — a collection `hold
collection new` makes, case A or F's `<name>.next`, not yet the one people
search — is written under `<LOUISE_BUILD_DIR>/lance/<name>`, and
`<name>/lance` is a link to it, made before the collection's file exists.
Every reader and writer opens `<name>/lance` as before, so nothing that
caches on that path re-reads anything when the table moves. It moves to
the data pool when it takes over: case F's swap moves it, after the
operator's forget of the predecessor made the room; a case A collection
moves with `hold vectors move <name> --to hot`. The searched tables stay
on the data pool (a cold dense search measured ×3.8 slower on the build
area's disk). Only the node's own root is placed; `rename` carries the
folder with the name and `forget` removes it. When `LOUISE_BUILD_DIR` is
set but not a directory, nothing is placed (exit 2), never built in the
container's own storage; a collection whose `lance` link reaches nothing
— the area not mounted — is refused, named in the refusals, never served
with an empty table in its place. Unset, every table stays beside its
collection, as before.

A Lance root for the searched vector tables (*amended 2026-11-23*,
operator: "Ssd4 is for lancedb only", then "A";
docs/notes/storage-tiering.md §12): with `LOUISE_LANCE_ROOT` set
(environment: this node's path; app/store/vector_place.py alone resolves it),
the data pool's tier (`hot`) is `<LOUISE_LANCE_ROOT>/<name>`, behind the
same `<name>/lance` link, so a collection's folder — its manifest, text
index and state — can live on another pool while its vectors stay on
theirs. A table made since (a new collection's without a build area, the
first of a collection that had none) is placed there; a table built in
the build area moves there when it takes over; a table that is the
directory beside its collection stays so until `hold vectors move <name>
--to hot --apply` adopts it, by a rename. Nothing moves by itself; only
the node's own root is placed; `rename` carries the root's folder with
the name and `forget` removes it. Set but not a directory: nothing is
placed (exit 2), and a collection whose link reaches nothing is refused,
named in the refusals, never served with an empty table.

`dev mark-embedded <collection> [--dry-run]` (amended 2026-10-19): the
documents whose every chunk has a vector here and whose manifest row still
says `embed_done = 0`, marked as the embed stage marks them. The one-off
repair for what `share contribute`'s build embedded and never marked (372
documents on the node); the build marks what it completes since, after the
write. Per shard of the current snapshot, one lookup of its chunk ids.

`dev withdraw-covered <collection> [--dry-run] [--yes]` (added
2026-10-22) is the producer's side of 03 §3.6's `withdraw` for bundles
another bundle already covers: this peer's accepted bundles of the
collection whose every record is held, with the same content_hash, by an
accepted bundle that is not one of them — another producer's, or a
same-space predecessor's of anyone (04 §4.5) — counted, then, asked or
`--yes`, named in ONE `withdraw` attestation (09 §9.8) published for the
beat to forward; their directories and coverage rows go here, their
vectors stay. Candidates never cover one another. First use: the 117
bundles the node's held path made for gutenberg 6f030405 after the carry
cleared the predecessor's rows.

`dev deprecate-duplicates <collection> [--dry-run] [--yes]` (amended
2026-10-19, operator) is the producer's side of 03 §3.6's `deprecate`:
this peer's accepted bundles that share a `content_digest` with another of
its own for the same part (the holder pass bundled 418 partially held
parts again after every restart, a new id each time since `created_at` is
in the signed header), and this peer's bundles whose CHUNK rows equal an
accepted bundle of another producer made earlier (`content_digest` covers
the challenge rows too, which each producer embeds itself; a peer
re-signed 44 parts of the node's rows, 2026-10-19). It lists the pairs,
keeps the earliest of each as the CURRENT copy, and — asked, or `--yes`
— writes ONE attestation
(`check` and `result` `deprecate`, `detail.bundles` pairing each
deprecated id with its current one, 09 §9.8), keeps it at the attestation
path and publishes it as an event for the beat to forward. NOTHING is
removed by the command: the copies stay served for one day
(`deprecate.KEEP_S`) and the digest lists them under `deprecated_members`
from its next send; at the fetch beat after the window a holder removes a
deprecated copy where it holds the current one too (its vectors stay — the
current copy covers them), and keeps it where it does not. Every peer
reads the attestation the same way: never starts a fetch of a deprecated
copy while a live neighbour offers the current one, finishes a fetch in
flight past half its bytes and drops one before, falls back to a
deprecated copy when the current one is offered by nobody or came back
nobody-served, and counts two equivalent copies held together once. Takes
the collection's lock; exit 2 without `--yes` off a terminal, or when the
process cannot name its image (an attestation names it). The `withdraw`
attestation (a FAULTY bundle; peers drop it and its vectors) has no
command yet — `hold vectors check --drop` is the spec's.

A deposit collection (02 §2.9) has the same tree, and its `shard/` holds
only `codex.json` and the calibration member. Its `origin/` holds the
deposits, byte-exact — one directory per deposit, named by its deposit
number, with the file under the name the client gave it (a URL source's
page as fetched, under its source key: 06 §6.7, amended 2026-10-25) — and is the
only copy of them anywhere; `state/`, `index/` and `lance/` hold what is
derived from them, and erasing a deposit removes it from all four.

`shard/` holds only what the Codex or a snapshot names, so a member is
hashed as it lies and `share` refuses a SHARD directory holding a file
that neither the Codex names, nor a snapshot of the chain lists — as a
record part, a relations part, a figures container, or in its `files`
(09 §9.4) — nor 09 §9.6 defines as a local derived file under
`vectors/`.

The list is spelled out because it is a refusal and a refusal that
omits a member kind does not omit a file, it refuses THE WHOLE SHARD.
Until the figures amendment this sentence said "as a shard or in its
`files`", which named neither the relations parts nor the figures
containers — both of which 09 §9.4 lists in their own top-level arrays
rather than in `shards` or `files`. A collection with relations was
unshareable and nothing said why.

`index/`, `lance/`, `origin/`, the configuration files and the keys never travel,
and neither does the state database, which holds the cursor of 06 §6.1,
the acknowledgement of 09 §9.13 and the attestations of 09 §9.8. Two
things it keeps DO travel, by their own routes rather than as SHARD
members: a bundle, as the member `bundle-<space>-<bundle id>` served
from `state/bundles/` (09 §9.7, §9.16), and an attestation, as an event
(09 §9.9). Lance holds the vectors a search reads and is a local
rebuild of what the bundles carry, never a member. The trust list is
peer-wide, one file
for every collection. Two nodes on one machine are two roots, two ports
and two keys.

**Pickup.** A running node re-reads `collections/` between rounds: a new
file joins the next round, an edit — slices, kinds, embed, share,
encoder — applies at the next round, and the change is logged with the
collection's name. An edited `[encoder]` re-runs `embedder check`
before the next embed. `hold config apply` is the same reload on demand
and, with `--set`, the way a script or the web interface edits one value
without opening the file; `--set` writes the file, then applies it. A
list value is given as the file writes it (`--set 'embed_slices=["a", "b"]'`)
or by commas (`--set embed_slices=a,b`); a refusal names the key set
(*amended 2026-11-18*).

**A copy's state is per collection, and derived.** A copy is *refused*,
in *quarantine* or *in use* (03 §3.6): computed at start and between
rounds from what the peer holds, and stored nowhere.

*Refused* — refuse-to-start — is a collection whose
`shard/codex.json` has an inner hash other than its file's `codex`
(09 §9.3), whose vector table's space or width
is not its Codex's (02 §2.4), or whose state database carries a schema
other than this platform's. Only a person clears it.

*Quarantine* is a copy this peer has not finished testing: a check of
03 §3.6 still open, an encoder stating a run not yet tested, a licence
not acknowledged (04 §4.4), or an origin that could not be checked and
awaits its operator's decision. It clears by itself as the tests pass,
or by `hold collection ack` — for the licence, and with
`--origin-unchecked` for the origin.

Either way the copy is not served, not shared and not searched; the
node keeps running its other collections, `node show` lists it with its
state, and `hold collection show` prints every reason with the test or
the command that clears it.
