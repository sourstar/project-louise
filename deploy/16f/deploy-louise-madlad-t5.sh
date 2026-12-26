#!/bin/bash
# Deploy a gated commit to the node (the pattern of deploy-louise-bundles-root.sh@c572c3b,
# without its one-off steps: the bundles are on tank already, contribute.sh is
# retired). /tmp/louise-src.tgz = git archive <sha> app tests tools docs
# calibration describe native gui phone deploy requirements.txt requirements-dev.txt requirements-build.txt
# constraints.txt Dockerfile .dockerignore .gitignore .gitattributes platform.toml.example
# pytest.ini CLAUDE.md (native/ and
# requirements-build.txt since D + E: the image compiles louise_cdc and the textifier);
# /tmp/louise-commit = <sha>.
#   ssh root@<node> bash -s < deploy-louise-tip.sh
# Run each deploy from a PRIVATE COPY (cp … /root/deploy-run-<sha>.sh; bash that copy):
# bash reads a script as it runs, and a copy over the running one broke a deploy between
# its stop and its start (lessons-learned.md, 2026-10-31).
# A deploy that dies between app.stop and a verified start STARTS THE APP ITSELF (the
# trap after the stop job) — UNLESS LOUISE IS HELD: an operator who wants Louise to stay
# down does `touch /root/supervise/louise.hold` (the convention of supervise-pass.sh's
# passes). While that file exists no deploy begins, and the trap does not start the app
# (operator, 2026-10-31: "if I stop it from freenas, likely because I want to fix
# something ... it shouldn't restart by itself"). `rm` it to deploy again.
# deploy-louise-madlad-t5.sh — main 931887e (2026-10-28): MADLAD on llama.cpp, the t5 shape of
# app/engines/translate.py (3c376ca: one raw "<2xx> segment" completion per segment, the shape read off
# the server), the Library recount wording (7c969a6). Run with UNTIL=3 first; the backend
# `vega-llama-cpp-t5` and the model swap (louise-translate-madlad = the GGUF with an f32 KV
# cache, the torch one kept as louise-translate-madlad-torch) go in between, then the full run
# promotes and restarts, so the old client meets the new model for minutes, not longer.
# Second run, 2c7ab36 (24d41b9): the t5 shape told by the vocabulary (the real /v1/tokenize
# makes "<2en>" two pieces, so 931887e's client took the batch shape: a 92 s warm), and every
# batch-shape request bounded by max_tokens.
# Third run, b7a0324: the answer's [n] kept out of MADLAD's sight (it dropped and renumbered
# them, so the Ask page refused the answer), a missed answer said on the page, the stream
# logged; pubmed's facets pass marked durably (index/facets/snapshot.json), paid once more here.
# Before it, deploy-louise-profiles.sh@c572c3b — main (2026-10-27): node profiles (platform.toml [schedule]/[profiles]/
# [gpu.levels]; app/store/node_profile.py, app/store/cpu_limit.py, app/engines/gpu_level.py — power1_cap where the
# card has no power1_max), rename carries the fast drive caches (b50d844), a plain create
# refuses --dry-run (33243a5), model pins exit release (43f1556). The secrets moved in the
# previous deploy (deploy-louise-secrets.sh@c572c3b): here they are only checked. The GPU governor
# app is updated from deploy/truenas-gpu-governor.yaml after the start (hwmon, /config, TZ).
# Before it, deploy-louise-secrets.sh@c572c3b (16a4349); before that, deploy-louise-888a9be.sh@c572c3b — 888a9be: the possession index cache's own temp file, explain_part (29398cf); then a0c43b6: possession part entries without a shared temp file, a failed count no figure (f386934, 5863f81); then 50030dc: query processing first, corpus embedding last, corpus work stands aside on the card while a query step holds the claim (7cc6975, the claim per step); a reranker 5xx asked again once, the fallback carrying the server message, a person's requests read /system fresh (b573be4, ec26d80); on c3a7612; then c3a7612: annotation updates (next snapshot of the same collection; newer snapshots pulled), the BM25F knob, the network origin check, deploy/agent, the restated rule; then a fetched SHARD's content hashes fill the manifest's empty column (267a212 cherry-picked); then a record held in an accepted bundle file is carried, not embedded (2ef7b18, f2525db, 229b105 cherry-picked); then a refresh writes a delta, deltas merge past four (af5fd62), every mode write recorded (644c1f1), measuring.md clone lesson; then seed-only stands down settle-runs (8f2c394) and the publisher (979bdfe), the worker logs the mode it acts on (94964dd); then nothing statically pinned (11505cf), pins by use on any LocalAI model, summaries hold the chat model (5ace2dc); then a pin holder in flight is never dropped (abe1cf4), refresh/compaction 'started' lines (1069478); then scoped model pins with restore (1f59e16, 51a52c2), staged encoders unpinned (a819c6b), LocalAI threshold 0.85 in the repo (1b08113), staged YAMLs = deployed (29583b8), rewrite drains writers (3be0cf2), annotations cached snapshot (aa8edff), catalog fresh start (9c984c4); then every package pinned to the node's freeze (e264ae6, constraints.txt); tantivy==0.26.2 pinned (68a1835); fragment_count in the Lance layer (9ab13d8); the keep's Lance deletes sized from the fragment count, night steps capped (701c2d2); phase B review, predecessors.json locked, possession rebuilds logged (07b4a08); OpenAI vector stores and files over the collections (61d3be3); the search side reads the cached snapshot (f4ab0bf); one question, one search (484de1b); the Open WebUI pipe and /v1 sources (22a95fe); users and tokens, Ask open until the first user (a0edc9c); then coverage by possession across a same-space re-mint, phase B (dcdc0cf); plates by part root (9032303); then edition facts by part root (aca74d4); one passage one translation (52b1433), reader plates (3ea07f5); coverage by possession, withdraw-covered (a718a6c), the changed-record rule (33ff40b); provenance across a same-space carry (067a36f, 06547c8), edition facts by three columns (844923e), scan signature with the record's files (9ed5ed2); unindexable withdrawal (9a4d53c), the refusal in every reader (1652337); a cursor is valid only for its pair (c34c86e); gutenberg parser 10 (f9bdf66), annotations_from_titles v2 (db990c0), sort-merge keep (7b0f3e0), edition choice (0b3d245); on b561ef8
set -euo pipefail
# a check that fails stops the deploy and SAYS WHICH: `grep -q` is quiet, and
# 73930ab's deploy stopped three times at stage 1 with nothing on the screen
# (München, 2026-11-07; tests/test_deploy_stage1_checks.py runs every check)
trap 'rc=$?; echo "deploy: stopped at line $LINENO (exit $rc): $BASH_COMMAND" >&2' ERR
ROOT=/mnt/ssd4/apps/louise-rag
TREE="app tests tools docs calibration describe native gui phone"
FILES="requirements.txt requirements-dev.txt requirements-build.txt constraints.txt Dockerfile .dockerignore .gitignore .gitattributes platform.toml.example pytest.ini CLAUDE.md"
TGZ=/tmp/louise-src.tgz
COMMIT=$(cat /tmp/louise-commit)
HOLD=/root/supervise/louise.hold
PASS_BIN=/root/supervise/bin
# THE DEPLOY'S TESTS AGAINST THE NODE'S OWN LOAD (München, 2026-11-21: #789's first two
# tries died at 95 % and 65 % of a 900 s `timeout -s KILL`, the host at 15-16 on 12 cores —
# worker 215 %, LocalAI 186 %, louise-ocr 98 %, web 76 %; the third passed with the node in
# acquire-only). Their containers get cgroup v2 cpu.weight above the node's (docker's
# --cpu-shares 8192 against the default 1024 the node's containers run at — CLAUDE.md: CPU
# weighting is cgroups v2's), so a busy node yields the CPU to them and keeps running; the
# kill bound stays, for a run that hangs, at twice the old one
TEST_CPU_SHARES=${TEST_CPU_SHARES:-8192}
TEST_BOUND=${TEST_BOUND:-1800}
say() { printf '\n=== %s %s\n' "$(date -u +%H:%M:%SZ)" "$*"; }
[ ! -e "$HOLD" ] || { echo "$HOLD exists: Louise is held by the operator; no deploy begins (rm it to deploy)"; exit 1; }
# >>> ONLY_EXTRA — THE RELEVANT TESTS ALONE (operator, 2026-12-01, to München: "only the relevant
# tests are run before deployment; in case the deployment has subsequently an issue in an
# untested area, a full testing is done"). ONLY_EXTRA=1 skips the fixed lists below and runs
# TESTS_EXTRA alone — the list tools/relevant_tests.py writes, each test with the rule that
# picked it. The image build, its import checks, the config reads and the pinned-tokenizer
# check stay. Without TESTS_EXTRA it would test nothing: said and stopped
ONLY_EXTRA=${ONLY_EXTRA:-0}
[ "$ONLY_EXTRA" != 1 ] || [ -n "${TESTS_EXTRA:-}" ] || {
  echo "ONLY_EXTRA=1 needs TESTS_EXTRA (python -m tools.relevant_tests --base <live> --out <file>)"; exit 1; }
# <<< ONLY_EXTRA

say "1. stage $COMMIT beside the live tree (live: $(cat $ROOT/src/.deployed-commit))"
test -s "$TGZ" || { echo "no $TGZ"; exit 1; }
rm -rf "$ROOT/src.new"; mkdir -p "$ROOT/src.new"
tar -xzf "$TGZ" -C "$ROOT/src.new"
# >>> STAGED TREE — the staged bytes, hashed before anything runs in them (a test, the
# config load and python's caches all write under src.new): what PROVED below compares
STAGED_TREE=$(cd "$ROOT/src.new" && { find . -type f -print0 | LC_ALL=C sort -z | xargs -0 -r sha256sum
  find . -type l -printf '%p -> %l\n' | LC_ALL=C sort; } | sha256sum | cut -d' ' -f1)
# <<< STAGED TREE
grep -q "^REPLACED_VERSION = -1" "$ROOT/src.new/app/engines/embeddings.py"            # 77148be
grep -q "def _current_holders" "$ROOT/src.new/app/engines/embeddings.py"              # 77148be
grep -q "^def fit_to_window" "$ROOT/src.new/app/ask/retrieval.py"                # 6f00cfa
grep -q "_tell_tree" "$ROOT/src.new/deploy/vega/vega_wrapper.py"             # 8cbb8ad
grep -q "def seed_holder" "$ROOT/src.new/app/hold/seed.py"                    # 44c4a4f
grep -q "PACK_DIRNAME in p.relative_to" "$ROOT/src.new/app/plugins/wikidata/source.py"   # 9c36a98
grep -q "recut with --rebuilt needs --keep" "$ROOT/src.new/app/surfaces/louise.py"     # 0a3118f
grep -q "^MEASURED_ENV" "$ROOT/src.new/deploy/vega/vega_wrapper.py"           # 23c7506
grep -q "def determinism_lacks" "$ROOT/src.new/deploy/vega/vega_wrapper.py"   # 671359b
grep -q "def keep_producer_scan" "$ROOT/src.new/app/hold/carry.py"           # e3f4687
grep -q "embeddings.scan_columns(coll" "$ROOT/src.new/app/hold/carry.py"     # b561ef8
grep -q "^def mentions" "$ROOT/src.new/app/ask/figures.py"                   # de64164
grep -q "PARSER_VERSION = 12" "$ROOT/src.new/app/plugins/gutenberg/source.py"   # parser 12: whole credits (11: 693ffcc, 10: f9bdf66)
grep -q "gh-115634" "$ROOT/src.new/app/engines/parallel.py"                              # c3dcb4c
grep -qE "^(PAGES|ROWS)_AHEAD = " "$ROOT/src.new/app/engines/parallel.py"                 # 21da0e3 (PAGES_AHEAD = 16; in rows since 4cafea4)
grep -q "CREATE TABLE IF NOT EXISTS issues" "$ROOT/src.new/app/store/db.py"            # 787ebad
grep -q 'env.get("ADMIN_TOKEN_FILE")' "$ROOT/src.new/app/store/config.py"              # invariant 8
test -s "$ROOT/src.new/app/store/node_profile.py"                                       # cfad93d
test -s "$ROOT/src.new/app/store/cpu_limit.py"                                          # b1995ed
grep -q '"power1_max", "power1_cap"' "$ROOT/src.new/app/engines/gpu_level.py"              # this deploy
grep -q "^def _cache_moves\|derived.held" -r "$ROOT/src.new/app/hold/rename.py"   # b50d844
grep -q "belongs to \`create annotations\`" "$ROOT/src.new/app/surfaces/louise.py"          # 33243a5
grep -q "gpuhwmon" "$ROOT/src.new/deploy/truenas-gpu-governor.yaml"               # fcafd3a
grep -q "carry-keep-runs" "$ROOT/src.new/app/hold/carry.py"                  # 7b0f3e0
grep -q "gutenberg-same-title" "$ROOT/src.new/tools/annotations_from_titles.py" "$ROOT/src.new/app/hold/gutenberg_titles.py"   # db990c0; in app/ since #728
grep -q "^def edition_facts" "$ROOT/src.new/app/ask/works.py"                 # 0b3d245
grep -q "^def _cursor" "$ROOT/src.new/app/hold/carry.py"                       # c34c86e
grep -q "^def withdraw" "$ROOT/src.new/app/engines/unindexable.py"                     # 9a4d53c
grep -q "_refuse_if_broken(rdf.parse" "$ROOT/src.new/app/plugins/gutenberg/source.py"   # 1652337
grep -q "^def predecessors" "$ROOT/src.new/app/share/contribute.py"            # 067a36f
grep -q "own_work" "$ROOT/src.new/app/share/contribute.py"                     # 06547c8
grep -q "^MEMBERS = " "$ROOT/src.new/app/plugins/cursor.py"                   # 9ed5ed2
grep -q "^def covered_by_others" "$ROOT/src.new/app/share/possession.py"        # a718a6c
grep -q "_reader_plates" "$ROOT/src.new/app/surfaces/web.py"                          # 3ea07f5
grep -q "facts" "$ROOT/src.new/app/ask/works.py"                                # aca74d4
grep -q "^def records_by_uid" "$ROOT/src.new/app/hold/land.py"                  # dcdc0cf
grep -q "^def add_predecessor" "$ROOT/src.new/app/share/contribute.py"          # dcdc0cf
grep -q "^def _row_shard" "$ROOT/src.new/app/share/accept.py"                    # dcdc0cf
grep -q "^class PartCache" "$ROOT/src.new/app/ask/part_cache.py"                # 9032303
grep -q "^def cached_snapshot" "$ROOT/src.new/app/share/seeder.py"              # f4ab0bf
grep -q "web.kept_search(body.search_id" "$ROOT/src.new/app/surfaces/api.py"             # 484de1b
test -s "$ROOT/src.new/deploy/openwebui/louise_pipe.py"                          # 22a95fe
grep -q "^class UserError" "$ROOT/src.new/app/ask/users.py"                          # a0edc9c
test -s "$ROOT/src.new/app/surfaces/openai_stores.py"                                      # 61d3be3
grep -q "^PREDECESSORS_LOCK_S" "$ROOT/src.new/app/share/contribute.py"           # 07b4a08
grep -q "possession index rebuilt" "$ROOT/src.new/app/share/possession.py"         # 07b4a08
grep -q "^def _delete_batch" "$ROOT/src.new/app/hold/carry.py"                  # 701c2d2
grep -q "^def fragment_count" "$ROOT/src.new/app/engines/embeddings.py"                 # 9ab13d8
grep -q "^tantivy==0.26.2" "$ROOT/src.new/requirements.txt"                     # 68a1835
grep -q "^RUN pip install --no-cache-dir -c constraints.txt -r requirements.txt" "$ROOT/src.new/Dockerfile"   # e264ae6
grep -qx "lancedb==0.40.0" "$ROOT/src.new/constraints.txt"                       # e264ae6
test -s "$ROOT/src.new/app/engines/model_pins.py"                                          # 1f59e16
grep -q "def using" "$ROOT/src.new/app/engines/model_pins.py"                              # abe1cf4
grep -q "speaks_localai" "$ROOT/src.new/app/engines/model_pins.py"                          # 5ace2dc
grep -q "^def newer_from_digests" "$ROOT/src.new/app/share/accept.py"             # annotation updates
grep -q "REWRITE_DRAIN_S" -r "$ROOT/src.new/app"                                  # 3be0cf2
grep -q "^RERANK_RETRY_PAUSE_S = 0.25" "$ROOT/src.new/app/ask/retrieval.py"             # e9cf8d9 (b573be4)
grep -q "^def _rerank_call" "$ROOT/src.new/app/ask/retrieval.py"                        # e9cf8d9 (b573be4)
grep -q "^def stand_aside" "$ROOT/src.new/app/rage/dispatch.py"                           # 50030dc (7cc6975)
grep -q "mkstemp" "$ROOT/src.new/app/share/possession.py"                              # a0c43b6 (f386934)
grep -q '^SHAPE_T5 = "t5"' "$ROOT/src.new/app/engines/translate.py"                              # 3c376ca
grep -q "^def _batch_bound" "$ROOT/src.new/app/engines/translate.py"                             # 24d41b9: the shape by vocabulary, max_tokens
grep -q "^def _strip_cites" "$ROOT/src.new/app/engines/translate.py"                             # b7a0324: the [n] out of the model's sight
grep -q '^MARKER = "snapshot.json"' "$ROOT/src.new/app/ask/facets.py"                    # b7a0324: the facets pass marked durably
grep -q "^def _unglue" "$ROOT/src.new/app/engines/translate.py"                                  # ce64954: a space back between glued sentences
grep -q "^def _first_delta" "$ROOT/src.new/app/hold/snapshot.py"                         # 06ddecd: a first snapshot's delta from the uids alone (~11 GB)
grep -q "os.replace(tmp, out)" "$ROOT/src.new/app/hold/snapshot.py"                       # de3ca8f: the snapshot file written whole or not at all
grep -q '@ask_router.post("/ask/relay")' "$ROOT/src.new/app/surfaces/web.py"                       # 32e1a01: the Ask relay
grep -q "^def release_idle" "$ROOT/src.new/app/engines/parallel.py"                               # 32e1a01: an idle parse pool released
grep -q 'run `hold records validation`' "$ROOT/src.new/app/hold/snapshot.py"              # 5d01178: the members checked before the read
grep -q "^class OriginOutsideBase" "$ROOT/src.new/app/engines/plugin_io.py"                       # 3e9b198: an origin reaches the base through a link, or the build stops
test -s "$ROOT/src.new/app/hold/relocate.py"                                              # 3e9b198: `hold records relocate`
grep -q "interrupted: bool = False" "$ROOT/src.new/app/hold/relocate.py"                  # 6893b8a: relocate's row before its file; a stop exits 130, a re-run continues
grep -q "replaced version(s) of" "$ROOT/src.new/app/hold/snapshot.py"                      # c96add6 (0710ee4): a later snapshot's delta from the versions held
grep -q 'add_argument("--api", choices=("openai", "vega")' "$ROOT/src.new/tools/encoder_bakeoff.py"   # 09e61a5: the bake-off tags vega- inputs
grep -q "^def paired(" "$ROOT/src.new/tools/encoder_bakeoff.py"                            # 05adb54: the paired randomization test
grep -q "queries = Queries(texts=queries.texts\[:limit\]" "$ROOT/src.new/tools/encoder_bakeoff.py"  # fd74d32: a smoke cuts the questions too
grep -q 'p.add_argument("--from-collection"' "$ROOT/src.new/tools/encoder_bakeoff.py"        # 454c35c: the served query side
grep -q "^def files(root" "$ROOT/src.new/app/plugins/walk.py"                              # e7c8732 (3051ad1): every corpus walk follows links
test -s "$ROOT/src.new/tools/wikipedia_drop_twins.py"                                      # e7c8732 (2f20c8e): the 21.9 M dump twins
grep -q "^def discard(" "$ROOT/src.new/app/hold/discard.py"                                # e7c8732 (9b099ae): hold snapshot discard
grep -q "token = body.token.strip()" "$ROOT/src.new/app/surfaces/web.py"                             # e5abaa9 (c321771): /admin/login strips the pasted token
grep -q '^DISCARDED = ".discarded"' "$ROOT/src.new/app/hold/discard.py"                    # f1492ad (15428cd): discarded parts stay inside the SHARD (EXDEV)
grep -q '<div class="brand">' "$ROOT/src.new/app/templates/base.html"                      # db3a5c1 (d3fdc91): the name centred above the menu
grep -q '<div class="brand">{{ site_title() }}</div>' "$ROOT/src.new/app/templates/base.html"  # a48f5f0 (#546): the header says the node's title ("Project Louise" unless [node] title), replacing bc066c4's literal
grep -q 'name="how" value="search"' "$ROOT/src.new/app/templates/ask.html"                  # 1fc7880 (f485cbe): Ask — one button, the Search only / AI summary switch
grep -q "^def _map_parts(fn, tasks" "$ROOT/src.new/app/hold/check.py"                       # 8f3cf19 (5dd76db): hold check's parts in processes
grep -q "^def each_part(fn, tasks" "$ROOT/src.new/app/engines/parallel.py"                          # 981e3f1 (1776cc1): later delta and vectors-sample in processes; whole quota
grep -q "since the last line" "$ROOT/src.new/app/node/worker_shared.py"                                  # 512d99e (7233fe3): the throttled batch line carries every batch
grep -q "^_codes_by_dump: dict" "$ROOT/src.new/app/plugins/wikidata/pack.py"                # 3785520 (dc2df1c): the pack's place asked once a build
grep -q "^PLAN_WINDOW = 50_000" "$ROOT/src.new/app/pack/build.py"                            # a599f65 (235d13b): the plan walked in rowid windows by the pool
grep -q "^def write_tags(con, uid" "$ROOT/src.new/app/engines/entities.py"                          # a599f65: fts tags computed in the children, the worker writes them
grep -q '^PLAN_INDEX = "CREATE INDEX IF NOT EXISTS idx_plan_slice' "$ROOT/src.new/app/pack/build.py"   # 5a399c6 (5fc83ff): the plan's index built once the plan is done
grep -q "cpu.stat" "$ROOT/src.new/tools/sched_measure.sh"                                    # 1a031e3 (#83): the harness reads the container's cgroup
grep -q "^def record_hash_of(root: Path, name: str" "$ROOT/src.new/app/share/possession.py" # b844137 (09e747b): a held record's hash from its bundle's part
grep -q "_build_locks.setdefault(key" "$ROOT/src.new/app/share/possession.py"               # 6554842 (fa21777): the possession index built by one thread at a time
grep -q "errored, not waiting" "$ROOT/src.new/app/node/health.py"                                 # ca907a8 (1728a75): node show counts errored documents apart
grep -q "^def place_kept(kind: str, origin: Path)" "$ROOT/src.new/app/store/derived.py"            # d915a4d (7f47a68): the pack's place once per process; a row group per task
test -s "$ROOT/src.new/deploy/supervise-pass.sh"                                           # 772abed (55d37eb): the pass supervisor
grep -q 'if \[ "$code" -eq 130 \] || \[ "$code" -eq 143 \]; then' "$ROOT/src.new/deploy/supervise-pass.sh"   # #125 (4dcdd0b): a pass stopped on purpose is not restarted
grep -q "mem_limit: 24g" "$ROOT/src.new/deploy/truenas-app.yaml"                           # 772abed: the caps set_mem_limits.py applies live
test -s "$ROOT/src.new/deploy/16f/set_mem_limits.py"
grep -q "^ROW_GROUP = 64" "$ROOT/src.new/app/plugins/wikidata/pack.py"                      # 009eeaf (c3f7d62): the wikidata pack in row groups of 64
grep -q "^def cmd_dev_wikidata_regroup" "$ROOT/src.new/app/surfaces/louise.py"                       # 009eeaf: dev wikidata-regroup
grep -q "bundle_genesis.forget_residuals(collection, stale)" "$ROOT/src.new/app/node/worker_embed.py"  # ddfc36f (8734c2e): the embed backfill fills its limit across windows
grep -q "^ROWS_AHEAD = 64_000" "$ROOT/src.new/app/engines/parallel.py"                              # 4cafea4 (a840121): the page stream's look-ahead in rows
grep -q '^WRITER = "writer.lock"' "$ROOT/src.new/app/plugins/wikidata/pack.py"               # a4acc13 (7476af6): one wikidata pack writer across processes
test -s "$ROOT/src.new/app/engines/backend.py"                                                       # a4acc13: every collection declares its backend template
grep -q '^_groups = read_cache("wikidata pack")' "$ROOT/src.new/app/plugins/wikidata/pack.py"      # #348: one read budget per process (app/engines/backend.py read_cache); was GroupCache(256 << 20) (#97)
grep -q "^def rechecked(" "$ROOT/src.new/app/engines/backend.py"                                     # #98 (d75cde9): the files asked once a second per process
test -s "$ROOT/src.new/app/engines/container_pack.py"                                                # #99 (97b2833): one CONTAINER_PACK for pubmed's pack and page_props
grep -q 'replace({column}, ?, ?)' "$ROOT/src.new/app/hold/rename.py"                         # 954ed47: a rename re-roots every path a locator names
grep -q "confirmLogout" "$ROOT/src.new/app/templates/base.html"                              # #100 (3fecd20): "Log out" with a confirmation; Ask's report above the answer
grep -q '^PREFIX = "origin missing: "' "$ROOT/src.new/app/node/origin_missing.py"                 # #101 (9afeed9): a missing file, the self-healing error
grep -q "THE FAST PATH, a str and a dict lookup" "$ROOT/src.new/app/plugins/wikidata/pack.py" # #101: wikidata's pack_dir fast path
grep -q "THE SWEEP RESTARTS WHEN THE COVERAGE CHANGES" "$ROOT/src.new/app/node/worker_embed.py"         # #102 (3960c64): the backfill cursor keyed on coverage, not the epoch
grep -q "^def light_compact_due(" "$ROOT/src.new/app/store/vector_index.py"                        # #103 (270ff0c): the light compaction (small fragments, book_id index delta)
grep -q "THE NEW WALK'S WINDOW READS THE CANDIDATES" "$ROOT/src.new/app/node/worker_embed.py"           # #104 (086ef34): the new walk seeks the scope index plus the rowid range
grep -q "def settle_empty(group_rows, held)" "$ROOT/src.new/app/node/worker_embed.py"                   # #105 (122da4e): a document cut to nothing is marked with its group, never sent
grep -q "^REWRITE_WAIT_S = 1800.0" "$ROOT/src.new/app/store/vector_index.py"                       # #106 (528b2af): writes wait out a rewrite; 60 s -> 30 min, in slices that see the stop (#1280)
grep -q "with embeddings._write_lock(con, parts=" "$ROOT/src.new/app/bundles/genesis.py"  # #106: genesis's flush through the writer registration (per part since #155)
grep -q "# THE LIGHT COMPACTION BEFORE EVERYTHING" "$ROOT/src.new/app/store/vector_index.py"        # #107 (e9f345b): the light compaction first in the maintainer's pass
grep -q '"gate-batching.json"' "$ROOT/src.new/app/hold/runs.py"                              # #108 (ede18a2): a run's batch verdict counts only at the batching it was measured at
grep -q "^def small_fragments(collection)" "$ROOT/src.new/app/store/vector_index.py"               # #109 (5e0d5fa): the light compaction on its own one-minute cadence
grep -q "^VECTOR_INDEX_LIGHT_CHECK_S = " "$ROOT/src.new/app/store/config.py"                       # #109
grep -q "^def _as_candidate(recipe, a):" "$ROOT/src.new/app/surfaces/louise.py"                         # 5388ade: `hold embedder check --model` gates a candidate model name
grep -q '^TREE_TYPES = ("file", "dir", "link", "setting")$' "$ROOT/src.new/app/vega/service.py"   # #116 (f1fd164): the receipts service takes the wrapper's `setting` entry, BEFORE the wrappers move
grep -q "^def node_find(d: Path, \*, set_id: str, count: int" "$ROOT/src.new/app/hold/cpu_reference.py"   # #119 (bbf6628): the stored CPU reference, statement version 5, own bytes enforced (in the node's store since 2026-11-22)
grep -q "^def fresh_loads(texts: Sequence, embed_one, reload: " "$ROOT/src.new/app/hold/embedder.py"   # #120 (5f49e24): the multi-load gate, `exactness = "near"` opt-in
grep -q '^IDLE, RUNNING, HELD, BLOCKED = "idle", "running", "held", "blocked"$' "$ROOT/src.new/app/hold/status.py"   # #126 (2c765fa): a stage the profile pauses says so — in app/hold/status.py since one status (2026-11-07)
grep -q "^def _merge_by_relevance(lists: list\[tuple\[list\[dict\], Any\]\]) -> list\[dict\]:" "$ROOT/src.new/app/ask/retrieval.py"   # #128 (a46fe9b): lists merged on calibrated relevance (off until a calibration)
test -s "$ROOT/src.new/tools/measure/fusion_calibration.py"                                  # #128
grep -q "^    batch: int = 0$" "$ROOT/src.new/app/engines/collections.py"                               # #129 (93b435e): [encoder] batch, a collection's own, gated at it
grep -q '"weight": "catalog_first"' "$ROOT/src.new/app/ask/retrieval.py"                        # #130 (4ee000d): invariant 4's weights say what moved a result
grep -q '^ONE_ORIGIN = ("wikidata",)$' "$ROOT/src.new/app/engines/slice_scope.py"                    # #131 (90b44fa): what a node holds is what it processes (wikidata's families)
test -s "$ROOT/src.new/tools/measure/wikidata_encoder_ab.py"                                 # #132 (572357c): wikidata's encoder A/B, jina-v3 against bge-m3
grep -q "^class StaleUnit(ValueError):" "$ROOT/src.new/app/engines/plugin_io.py"                            # #135 (5d95bbd): the records build stops on a stale unit (wikipedia's QID-less archive records)
grep -q "^def _hints(collection, rows, context, slice_hint, pooled: bool)" "$ROOT/src.new/app/engines/slice_scope.py"   # #136 (125aaaa): the slice-scope hints in the parse pool
grep -q "^DECLINED = -1$" "$ROOT/src.new/app/engines/slice_scope.py"                                  # #137 (f830784): hold all, embed some (embed_slices, embed_done = -1)
grep -q "^JINA_INSTRUCTIONS = " "$ROOT/src.new/tools/measure/wikidata_encoder_ab.py"                         # #138 (60c74e3): jina-v3 on llama.cpp joins the wikidata encoder comparison
grep -q "A HELD LINE IS TAKEN UNLESS THE MANIFEST PROVES ITS UNIT CHANGED" "$ROOT/src.new/app/pack/build.py"     # #139 (6db02bd, 7812979): wikipedia re-cut from held lines; index-drift bounded by a part
grep -q "^def unembedded_why_not" "$ROOT/src.new/app/hold/carry.py"                                      # A1h: dev carry --unembedded (wikidata into bge-m3, nothing embedded)
grep -q '^NEW_TABLE_STORAGE = {"new_table_enable_stable_row_ids": "true"}' "$ROOT/src.new/app/engines/embeddings.py"        # #145 (388fff5): vector tables created with stable row ids
grep -q '^STATE = "rewrite-stable.json"' "$ROOT/src.new/app/store/vector_rewrite.py"                       # #146 (40c2127): dev rewrite-vectors, an existing table onto stable row ids
grep -q "^def build_lang_table(tbl, \*, log=None) -> dict:" "$ROOT/src.new/app/store/vector_index.py"           # #147 (d5f6c11): a BITMAP on lang
grep -q "^def _unship(shipped) -> bytes:" "$ROOT/src.new/app/pack/build.py"              # #148 (65b6261), #221: lines cross compressed (in batches since #221) from child to part writer
grep -q "^def prefetch_held(collection, rows: list\[dict\]) -> None:" "$ROOT/src.new/app/pack/build.py"   # #149 (e8e4025): a part queued behind each child; held lookups per part
grep -q "^def _columns_of(buf: list\[dict\], lines: list) -> tuple | None:" "$ROOT/src.new/app/pack/build.py"   # #150 (5487524): a part to its writer as columns and one bytes object
grep -q "^def _reparse_many_from(codex, name: str, origin_dir" "$ROOT/src.new/app/surfaces/louise.py"   # #152 (a2100c5): records-vs-origin re-parses in the parse pool
grep -q "^def _compared_in_part(ctx: Ctx, tasks: list\[tuple\], of_task: list, unit_id: dict," "$ROOT/src.new/app/hold/check.py"   # #153 (698dcfd): a heavy origin unit is compared in part, by the seed; cb383ed3: one frame per task
grep -q '^WHOLE_KINDS = ("terms", "validation", "slicing", "select", "calibration", "seals")' "$ROOT/src.new/app/share/holdings.py"   # a8fa256: the family map is a whole-collection member; 2026-11-23: the selection rules too
grep -q '^SHOWN_ONLY = ("origin",)' "$ROOT/src.new/app/hold/copy_state.py"   # #154 (28b265f): records-vs-origin is optional and gates nothing (operator 2026-11-01)
grep -q '^TABLE_KEYS: dict\[str, str\] = {}' "$ROOT/src.new/app/pack/slicing.py"   # #155 (b7d54a7): per-value vector tables, INERT while no key is declared; grow fix (bb0a391)
grep -q "^def settle_stopped(collection, state_dir: Path, con, log=None) -> bool:" "$ROOT/src.new/app/share/seeder.py"   # #156 (0333c15): the SHARE box's graceful stop
grep -q "^def _profile_held(collection" "$ROOT/src.new/app/node/collection_card.py"   # #156: held languages checked in grow
grep -q "^def held(recipe, \*, holder: str" "$ROOT/src.new/app/engines/encoder_use.py"   # #157 (103c22a): embedder commands hold the encoder lease for their whole run
grep -q '^def _exactness(raw: dict, where: str) -> str:' "$ROOT/src.new/app/engines/collections.py"   # #160 (55840ac): a collection's exactness; its default is "exact" again since #244 (marker below)
grep -q "^CODEX_VERSIONS = (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16)" "$ROOT/src.new/app/hold/codex.py"   # #161 (5b2698e): Codex 10, space.exactness; 11 since #252; 12 since 2026-11-18 (annotates[].select); 13 since 2026-11-29 (step_of); 14 since 2026-12-08 (reliability); 15 since 2026-12-11 (license.origin_only); 16 since 2026-12-15 (space.figures)
grep -q "^def unchanged_books(table, rows, natives, collection=None) -> set\[int\]:" "$ROOT/src.new/app/bundles/genesis.py"   # #162 (b50a3be): genesis skips byte-identical re-imports; own statements first
grep -q "^def parse_counters(text: str) -> Counters | None:" "$ROOT/src.new/app/engines/gpu_busy.py"   # #164: the card's busy time (I1-I3)
grep -q '^CARRIED = ("GPU_PROBE_URL",)' "$ROOT/src.new/deploy/16f/set_platform_image.py"   # #165: the worker gets GPU_PROBE_URL in the image's app.update
grep -q "    def declare(self, plugin: str, capacity: int | None) -> None:" "$ROOT/src.new/app/rage/dispatch.py"   # #166: a gate's capacity no longer flips to the last caller
grep -q "^def request_timeout(ctx: int | None, in_flight: int) -> float:" "$ROOT/src.new/app/hold/cpu_reference.py"   # #168: the CPU twin's requests bounded by the window
grep -q "^class XePmu:" "$ROOT/src.new/app/engines/gpu_pmu.py"   # #169: the card's busy from xe's perf PMU (CAP_PERFMON), never 0 when blind
grep -q "^def card_busy(engines: Mapping\[str, float\]) -> float:" "$ROOT/src.new/app/engines/gpu_busy.py"   # #170: busy = the busiest compute engine (a resident copy context does not count)
grep -q "^class Coalescer:" "$ROOT/src.new/app/engines/embeddings.py"   # #174: step 1 lever 2, requests filled across documents
grep -q "^def cpu_line_from(worst: float" "$ROOT/src.new/app/hold/embedder.py"   # #175, #205: a CPU review line per quantization level, computed
grep -q '        if "batch" in stated or getattr(encoder, "batch", 0):' "$ROOT/src.new/app/engines/collection_file.py"   # #180: a rewrite keeps [encoder] batch and exactness
test ! -e "$ROOT/src.new/app/dispatch.py"   # #181: dispatch is RAGE's, app/rage/dispatch.py
grep -q "(s := f.stat()).st_ino, s.st_mtime_ns, s.st_size" "$ROOT/src.new/app/rage/settings.py"   # the settings cache sees a rewrite within one timestamp tick (the 536e9a3 deploy failed on it)
grep -q "^def row(collection: str, since: float, until: float" "$ROOT/src.new/app/rage/bench.py"   # #183: a BEFORE/AFTER row is one command (schedule-report --bench)
grep -q "    def done(self) -> dict" "$ROOT/src.new/app/store/stats.py"   # #183: the card record carries the chunks done
grep -q 'refused (exit 2), not restarted' "$ROOT/src.new/deploy/supervise-pass.sh"   # #185: a refused pass (exit 2) is not restarted
grep -q "^class LoadRefused(ConnectionError):" "$ROOT/src.new/app/engines/model_load.py"   # #187: a warm-up that VeGa refuses is a refused load, never noted loaded
grep -q '^VEGA_NO_RUN = model_load.VEGA_NO_RUN' "$ROOT/src.new/app/engines/embeddings.py"   # #186: VeGa's refusal is EndpointRunRefused, exit 2
grep -q "RELAY_RETRY_MS=500" "$ROOT/src.new/app/templates/ask.html"   # #189: the Ask page names the last event itself (?after=), not the browser's Last-Event-ID
grep -q '    mode: str = "running"' "$ROOT/src.new/app/store/node_profile.py"   # #192/#193: a profile takes a mode (quiet = acquire-only, 12 cores)
grep -q 'processing suspended' "$ROOT/src.new/app/store/cpu_limit.py"   # #192: the quiet window says it once
grep -q 'rows = rows.filter(pc.is_in(rows.column("id"), value_set=wanted))' "$ROOT/src.new/app/engines/embeddings.py"   # vectors_by_chunk_id keeps the asked ids in Arrow (the bakeoff pool's OOM)
grep -q '^def obtain(d: Path, role: str' "$ROOT/src.new/app/hold/cpu_reference.py"   # cpu-reference skips a role its run already kept (the node's store)
test -s "$ROOT/src.new/app/engines/embed_select.py" && grep -q 'waiting for the embed selection' "$ROOT/src.new/app/node/worker.py"   # #200: wikipedia's smart embedding
grep -q 'Embed which' "$ROOT/src.new/app/templates/library.html"                                  # #204: the Library's embed-which select
grep -q '^MEASURED_CPU_WORST: dict\[str, float\] = {' "$ROOT/src.new/app/hold/embedder.py"       # #205: the 16-bit review line
grep -q '^RUN python -m compileall -q -j 0 app tools' "$ROOT/src.new/Dockerfile"                   # #208: the image compiles its own code
grep -q '^def _structured_code(code' "$ROOT/src.new/app/plugins/wikipedia/wikitext.py"           # #219 A, #222 A2: the wikitext parse (IDENTICAL on 100,000 real pages first)
test -s "$ROOT/src.new/app/node/worker_guard.py" && grep -q "'app.worker_guard'" "$ROOT/src.new/deploy/truenas-app.yaml"   # #779: the worker run by its guard (the OOM hold)
grep -q '^def apply(cfg: dict, want: dict' "$ROOT/src.new/deploy/16f/set_commands.py"            # the file's commands reach the live app, in the image's update
grep -q 'HELD, not restarted' "$ROOT/src.new/deploy/supervise-pass.sh" && test -x "$ROOT/src.new/deploy/release-oom.sh"   # #779: a pass killed for memory is held
grep -q '^def spans_are_exact(tok: Any) -> bool:' "$ROOT/src.new/app/format/chunking_legal.py"   # the legal chunker reads a text in bounded spans
grep -q '"auto_upgrade_backends": False,' "$ROOT/src.new/deploy/vega/stage/localai_settings.py"   # LocalAI's auto-upgrade held off, at every deploy
grep -q '^def resolve(codex, role: str, weights: str, count: int[,)]' "$ROOT/src.new/app/rage/reference.py"   # the CPU reference resolved by its key, through RAGE
grep -q '^_CITE_SHORT = re.compile' "$ROOT/src.new/app/refs/normattiva.py"                        # #219 B: the citation scan
grep -q '^SHIP_BATCH_RECORDS = 64' "$ROOT/src.new/app/pack/build.py" && grep -q '^orjson==3.13.0' "$ROOT/src.new/constraints.txt"   # #221 C+F: the records child, orjson
grep -q '^def set_paused(name: str, paused: bool, \*, by: str = "") -> set\[str\]:' "$ROOT/src.new/app/store/node_state.py"   # #122 (4ef5c49): a pause records who and when
grep -q "^def _non_finite(vector: bytes) -> bool:" "$ROOT/src.new/tools/vega_repro_check.py"   # #123 (e9ca1da): a NaN fails the repro check and the gate
grep -q "^def _stdout_widowed() -> bool:" "$ROOT/src.new/app/format/process_exit.py"               # SIGPIPE ignored: a killed pool child no longer kills its parent
test -x "$ROOT/src.new/deploy/docker-memory-ceiling.sh"                                     # the ceiling on every container together
grep -q "^def building(dest: Path)" "$ROOT/src.new/app/store/derived.py"                          # one pack builder across processes (the plan's pool children)
grep -q "derived = root / name / INDEX / facets_mod.CACHE" "$ROOT/src.new/app/hold/discard.py"  # c1b6156 (0fc6451): discard removes only index/facets
grep -q '"held-record"' "$ROOT/src.new/app/engines/parallel.py"                                     # 7faa83b (39d0086): held record lines through the parse pool (the kind's test reshaped in 5cec41d)
grep -q "^def with_line(collection" "$ROOT/src.new/app/pack/build.py"                       # 5cec41d (060b4c7): the pool's children encode each record line
grep -q "^def part_writers() -> int:" "$ROOT/src.new/app/pack/build.py"                     # 6a36ff7 (f616b6c): parts written by writer threads
grep -q "^def _slim(record: dict) -> dict:" "$ROOT/src.new/app/pack/build.py"               # 8cfc602 (055d6eb): children find their documents, return slim records
grep -q "^def part_writer_pool():" "$ROOT/src.new/app/pack/build.py"                        # 9797782 (325aa08): parts written by processes
grep -q "^FIRST_DELTA_READERS = " "$ROOT/src.new/app/hold/snapshot.py"                      # 6f7232b (478e160): a first snapshot's delta from the parts' indexes, by threads
grep -q ':root\[data-theme="kelsch"\]' "$ROOT/src.new/app/static/admin.css"                 # 474fa3e (9abeeb3): four colour themes
test ! -e "$ROOT/src.new/deploy/vega/stage/models/louise-translate-madlad-torch.yaml"      # 931887e kept it; removed 2026-12-08 (operator: "Delete the file")
! grep -q 'cache_type_' "$ROOT/src.new/deploy/vega/stage/models/louise-translate-madlad.yaml"   # d372ba5: the F16 cache (P5); b68820c had f32
test ! -e "$ROOT/src.new/deploy/reference"
grep -q '^def journal_in(d: Path' "$ROOT/src.new/app/hold/cpu_reference.py"   # #231: the CPU reference's roles journalled (in the node's store)
grep -q '^_NATIVE = None if _louise_cdc is None' "$ROOT/src.new/app/format/chunking.py" && test -s "$ROOT/src.new/native/louise_cdc/Cargo.lock"   # D: the compiled cdc loop (cdc_identity IDENTICAL, 100,000 wikipedia records, 2026-11-02)
test -s "$ROOT/src.new/app/plugins/wikidata/pure.py" && test -s "$ROOT/src.new/requirements-build.txt"   # E: the compiled textifier (textify_identity IDENTICAL, 100,018 entities, 2026-11-02)
grep -q '^def near_exact_relaxed' "$ROOT/src.new/deploy/vega/vega_wrapper.py"   # #241: one setting of a vendor's mode declared near-exact
grep -q '^def loads_an_embedder' "$ROOT/src.new/deploy/vega/vega_wrapper.py"    # #248: one wrapper package for every llama.cpp model
grep -q '^    exactness: str = "exact"' "$ROOT/src.new/app/engines/collections.py"       # #244: bit-exact by default
grep -q 'document_instruction: str | None = None' "$ROOT/src.new/app/hold/codex.py"   # #252: space.document.instruction (Codex 11), the long texts in the gate's batch check
grep -q '^def announce(collection, uids) -> None:' "$ROOT/src.new/app/bundles/genesis.py" && grep -q 'bundle_genesis.announce(collection' "$ROOT/src.new/app/node/worker.py"   # #255/#256: a local archive's demand announced by the fts commit, the walk in windows from a cursor
grep -q '^_BY_UID_WHERE = ("+in_scope=1' "$ROOT/src.new/app/bundles/genesis.py"   # #257: the uid lookup kept on the primary key (unary plus; 11.8 s a chunk on idx_documents_scope, 2026-11-03)
grep -q '^def _load_seed(collection, w: _Walk) -> None:' "$ROOT/src.new/app/bundles/genesis.py"   # #259: the archive demand seed's cursor saved beside the manifest, resumed after a restart
grep -q '^def records_slicing(c: Codex) -> Any:' "$ROOT/src.new/app/hold/seed.py"   # 8db6dc10: a declared "jsonl" container is the records of an undeclared one (wikidata into Codex 11)
grep -q 'with encoder_use.held(recipe, holder=encoder_use.holder("hold embedder calibrate")):' "$ROOT/src.new/app/hold/calibrate.py"   # a0e809b4: calibrate leases each lane's encoder
test -s "$ROOT/src.new/gui/package-lock.json" && grep -q "^FROM node:22-slim AS gui$" "$ROOT/src.new/Dockerfile"   # the new web interface, built by the image
echo "staged: $(find "$ROOT/src.new" -name '*.py' | wc -l) python files"

say "2. build louise-rag:staged"
docker build -q -t louise-rag:staged "$ROOT/src.new"
docker run --rm louise-rag:staged python -c "import app.web, app.worker, app.hold.carry; print('imports ok')"
docker run --rm louise-rag:staged python -c "import orjson; v = orjson.__version__; print('orjson', v); assert v == '3.13.0', v"   # #221
docker run --rm louise-rag:staged test -s app/static/gui/index.html && echo "the new web interface is in the image"
# D + E: the compiled modules are the live ones IN THE IMAGE (the tests below mount the
# source tree over /srv, which hides the image's compiled textifier)
docker run --rm louise-rag:staged python -c "
from app import chunking
from app.plugins.wikidata import pure
c = pure.compiled()
assert chunking._NATIVE is not None, 'louise_cdc is not imported'
assert c and all(c.values()), c
print('compiled: cdc', type(chunking._NATIVE).__name__, 'textifier', c)"
# the wheel built from native/louise_cdc freezes as a file URL; constraints.txt pins its version
docker run --rm louise-rag:staged pip freeze \
  | sed -E 's|^louise-cdc @ file:///tmp/wheels/louise_cdc-([0-9.]+)-.*$|louise-cdc==\1|' > /tmp/staged-freeze.txt
grep -v "^#" "$ROOT/src.new/constraints.txt" | grep -v "^$" | diff - /tmp/staged-freeze.txt && echo "staged freeze == constraints.txt" || { echo "the staged image moved off constraints.txt; NOT promoting"; exit 1; }
docker run --rm louise-rag:staged lbzip2 --version 2>&1 | head -1

say "3. the live config loads every collection in the staged code"
# what the LIVE code loads now is the floor (a collection mid-re-creation is
# loaded as <name>.next until its swap: normattiva, 2026-11-07); the named
# pipeline collections, each as itself or <name>.next, when the web is down
LIVE_NAMES=$(docker exec ix-louise-rag-web-1 python -c "
from app import collections as c
print(' '.join(sorted(x.name for x in c.load_all())))" 2>/dev/null || true)
echo "live load_all: ${LIVE_NAMES:-(the live web did not answer)}"
LIVE_MOUNTS=$(docker inspect ix-louise-rag-web-1 \
  --format '{{range .Mounts}}-v {{.Source}}:{{.Destination}}{{if eq .Destination "/config"}}:ro{{else if not .RW}}:ro{{end}} {{end}}')
docker run --rm --cpu-shares "$TEST_CPU_SHARES" -v "$ROOT/src.new:/srv" -w /srv -e PYTHONPATH=/srv $LIVE_MOUNTS \
  -e CONFIG_DIR=/config -e DATA_DIR=/data -e LIVE_NAMES="$LIVE_NAMES" louise-rag:staged python -c "
import os
from app import collections as c
names = sorted(x.name for x in c.load_all())
print('load_all:', names)
print('refusals:', [str(r)[:200] for r in c.refusals()])
live = set(os.environ['LIVE_NAMES'].split())
if live:
    assert live <= set(names), ('the live code loads', sorted(live - set(names)), 'and the staged does not')
else:   # annotations collections are not pipeline collections
    # by name regardless of case: a collection's local name is the operator's
    # ("Normattiva" since M1's swap, 2026-11-24, failed a deploy's staging)
    # A collection KEPT on purpose (boxed, shelved, locked) is not loaded
    # and still counts: the node's app stopped, Normattiva boxed, failed
    # deploy-3977612's staging (2026-12-14) with nothing wrong in the tree.
    low = {x.lower() for x in names} | {r.name.lower() for r in c.refusals() if r.kept}
    for n in ('gutenberg', 'normattiva', 'pubmed', 'wikidata', 'wikipedia'):
        assert n in low or n + '.next' in low, (n, names)
# a collection KEPT on purpose (locked, or offline: shelved, boxed) is the
# operator's act, said and not asserted (07 §7.8; Normattiva-DAR boxed, 2026-12-03)
print('kept on purpose:', [r.name for r in c.refusals() if r.kept])
assert not c.faults(), c.faults()
"
# >>> PROVED CHECK — NO TEST RUNS TWICE ON THE SAME BYTES (RULE 1; München, 2026-12-03: the
# driver's UNTIL=3 run and the full run after it ran the same tests on the same commit, twice
# 72 min). A run whose tests all pass writes $ROOT/.proved: the commit, the staged tree's
# bytes (STAGED TREE, above), the staged image's id and the tests asked (this script's own
# bytes, ONLY_EXTRA, TESTS_EXTRA's list). A later run whose four are the same runs no test
# below; anything else (a rebuilt image, another list, an edited script) runs them all. The
# config load above runs every time: the live config is read again. A script read from
# stdin (`bash -s`) has no bytes to name, so it proves nothing and skips nothing
STAGED_IMAGE=$(docker image inspect -f '{{.Id}}' louise-rag:staged)
SCRIPT_SUM=$(sha256sum "${BASH_SOURCE[0]:-}" 2>/dev/null | cut -d' ' -f1 || true)
TESTS_SAID=$({ echo "$SCRIPT_SUM"; echo "ONLY_EXTRA=$ONLY_EXTRA"
  if [ -f "${TESTS_EXTRA:-}" ]; then cat "$TESTS_EXTRA"; else echo "${TESTS_EXTRA:-}"; fi; } | sha256sum | cut -d' ' -f1)
PROOF="$COMMIT $STAGED_TREE $STAGED_IMAGE $TESTS_SAID"
if [ -n "$SCRIPT_SUM" ] && [ "$(cat "$ROOT/.proved" 2>/dev/null || true)" = "$PROOF" ]; then
  say "3a. PROVED before on these bytes (commit, staged tree, image, tests: $ROOT/.proved): no test runs twice"
else
# <<< PROVED CHECK
# >>> FIXED TESTS (skipped under ONLY_EXTRA=1)
if [ "$ONLY_EXTRA" != 1 ]; then
docker run --rm --cpu-shares "$TEST_CPU_SHARES" -v "$ROOT/src.new:/srv" -w /srv -e PYTHONPATH=/srv \
  louise-rag:staged timeout -s KILL "$TEST_BOUND" python -m pytest -q -p no:cacheprovider \
    tests/hold/test_carry.py tests/ask/ tests/test_annotations_from_titles.py tests/test_gutenberg_broken_encoding.py tests/test_unindexable_stability.py tests/test_catalog_index.py tests/share/test_contribute.py tests/share/test_remint_end_to_end.py tests/share/test_accept.py tests/test_gutenberg_scan_signature.py tests/test_users.py tests/deposit/test_openai_stores.py tests/share/test_predecessors_lock.py tests/test_invariant_guards.py tests/test_image_constraints.py tests/test_model_pins.py tests/test_rewrite_drain.py tests/test_model_load.py tests/test_rerank_reasons.py tests/test_dispatch.py tests/test_louise_level.py tests/test_rerank_per_collection.py tests/share/test_possession_part_cache.py \
    tests/test_invariant_8_secrets.py tests/test_identity.py tests/test_node_init.py \
    tests/test_parallel.py tests/test_parallel_exit.py tests/test_issues.py tests/ask/test_figures.py \
    tests/test_gpu_level.py tests/test_gpu_governor.py tests/test_node_start_stop.py tests/test_worker_hot_reload.py \
    tests/test_translate_t5.py tests/test_translate_model.py tests/test_query_translation.py tests/test_madlad_translate_server.py \
    tests/test_encoder_bakeoff.py tests/test_web_pages.py tests/test_gpu_models.py \
    tests/test_batch_log.py tests/test_plugins_wikidata_families.py tests/pack/test_build.py tests/test_stage_locking.py tests/test_embed_window.py tests/test_possessed_vectors.py tests/test_refs_normattiva.py tests/test_health.py tests/test_invariant_6_storage.py tests/test_deploy_set_mem_limits.py tests/test_deploy_set_platform_image.py tests/test_worker_selection_cost.py tests/test_process_exit.py tests/test_deploy_supervise_pass.py tests/test_derived_cache.py tests/test_plugins_pubmed_pack.py tests/test_backend_templates.py tests/test_wikipedia_page_props.py tests/test_plugins_wikipedia_source.py tests/test_origin_missing.py tests/test_vector_index.py tests/test_embed_producers.py tests/test_run_check.py \
    tests/test_embed_select.py tests/test_wikitext_identity.py tests/test_citations_fast_path.py tests/test_refs_normattiva.py tests/pack/test_ship_batches.py tests/test_layers.py tests/test_parallel.py tests/test_library_card_drawers.py tests/test_library_embedder_tag.py tests/test_web_compact_details.py tests/test_web_worker_modes.py tests/test_toml_roundtrip.py tests/test_pipeline_eval.py tests/test_encoder_bakeoff_rerank.py tests/test_profile_embed_stages.py \
    tests/test_vectors_by_chunk_id.py tests/test_profile_mode.py tests/test_worker_settle_runs.py tests/test_ask_relay_browser.py tests/test_endpoint_refusal_exit.py tests/test_deploy_supervise_pass.py tests/test_rage_bench.py tests/test_embed_materialize.py tests/test_rage_settings.py tests/hold/test_rage_settings.py tests/hold/test_rage_settings_cli.py tests/test_rage_name.py tests/test_card_record.py \
    tests/hold/test_discard.py tests/hold/test_check.py tests/hold/test_embedder_cli.py tests/hold/test_cpu_reference.py tests/hold/test_near_exact.py tests/test_encoder_batch.py tests/test_slice_scope.py tests/hold/test_relocate.py tests/test_toml_roundtrip.py tests/test_measure_wikidata_encoder_ab.py tests/test_merge_by_relevance.py tests/test_record_rerank.py tests/test_measure_fusion_calibration.py tests/test_node_show.py tests/test_vega_repro_check.py tests/test_worker_boot_node_state.py tests/hold/test_embedder.py tests/hold/test_backend_engine.py tests/hold/test_engine_options.py tests/hold/test_pair_calibration.py tests/hold/test_vectors_check.py tests/hold/test_later_delta.py tests/test_discovery_moved_corpus.py tests/test_plugin_walk.py tests/test_wikipedia_drop_twins.py tests/test_wikipedia_two_sources.py tests/hold/test_drift.py tests/test_record_source.py tests/test_lance_stable_row_ids.py tests/test_vector_rewrite.py \
    tests/test_cdc_native.py tests/hold/test_cdc_identity.py tests/test_plugins_wikidata_textify_compiled.py tests/test_nemotron_conversion_tools.py \
    tests/bundles/ \
    $(cd "$ROOT/src.new" && ls tests/test_node_profile*.py tests/test_cpu_limit*.py 2>/dev/null)
# test_rename.py in its own run: in one invocation with tests/ask/ its directory's
# conftest `codex` fixture is not found (2026-10-27; alone and in the full suite it passes)
docker run --rm --cpu-shares "$TEST_CPU_SHARES" -v "$ROOT/src.new:/srv" -w /srv -e PYTHONPATH=/srv \
  louise-rag:staged timeout -s KILL "$TEST_BOUND" python -m pytest -q -p no:cacheprovider tests/hold/test_rename.py
# tests/hold/test_codex.py the same (its `codex` fixture; 61 errors in the long run, 2026-11-02),
# with #252's document-instruction tests beside it
docker run --rm --cpu-shares "$TEST_CPU_SHARES" -v "$ROOT/src.new:/srv" -w /srv -e PYTHONPATH=/srv \
  louise-rag:staged timeout -s KILL "$TEST_BOUND" python -m pytest -q -p no:cacheprovider \
    tests/hold/test_codex.py tests/hold/test_codex_document_instruction.py
else
  say "3b. ONLY_EXTRA=1: the fixed lists skipped; the relevant tests run below (TESTS_EXTRA)"
fi
docker run --rm --cpu-shares "$TEST_CPU_SHARES" -v "$ROOT/src.new:/srv" -w /srv -e PYTHONPATH=/srv -v "$ROOT/config:/config:ro" \
  -e CONFIG_DIR=/config louise-rag:staged python -c "
from app import node_profile as np
print('the live platform.toml, read by the staged code: profile now', np.active())"
if [ "$ONLY_EXTRA" != 1 ]; then
docker run --rm --cpu-shares "$TEST_CPU_SHARES" -v "$ROOT/src.new:/srv" -w /srv -e PYTHONPATH=/srv \
  louise-rag:staged timeout -s KILL "$TEST_BOUND" python -m pytest -q -p no:cacheprovider \
    tests/vega/ tests/test_localai_backends.py
fi
# <<< FIXED TESTS
# the legal chunker's bounded encode, byte for byte the whole one, against the image's OWN pinned
# tokenizer (2026-11-20, the second OOM hold): required here, never skipped
docker run --rm --cpu-shares "$TEST_CPU_SHARES" -v "$ROOT/src.new:/srv" -w /srv -e PYTHONPATH=/srv -e LOUISE_REQUIRE_PINNED_TOKENIZER=1 \
  louise-rag:staged timeout -s KILL "$TEST_BOUND" python -m pytest -q -p no:cacheprovider tests/test_chunking_legal_spans.py
# >>> TESTS_EXTRA — A RELEASE'S OWN TESTS (München, 2026-11-27: the tests-extra-<sha> list was
# handed to this script from bcdf0dc to d62c8eb and never read — the block lived only in the
# node's private copies since af66d00, so a release's NEW test files ran in the architecture's
# container alone). TESTS_EXTRA is a file of test paths (one or more a line, `#` comments) or the
# paths themselves; each must be in the staged tree, and they run in one more pass here
if [ -n "${TESTS_EXTRA:-}" ]; then
  if [ -f "$TESTS_EXTRA" ]; then
    EXTRA=$(sed -e 's/#.*$//' "$TESTS_EXTRA" | tr -s ' \t\n' ' ')
  else
    EXTRA=$TESTS_EXTRA
  fi
  # a conftest.py is no test: pytest loads it by itself, and named as a path two
  # of them collide on the module name "conftest" (f4ebb4e, 2026-11-28: the deploy
  # stopped at collection). Dropped here, and said
  DROPPED=$(printf '%s\n' $EXTRA | grep -E '(^|/)conftest\.py$' || true)
  [ -z "$DROPPED" ] || say "3c. TESTS_EXTRA: dropped (pytest loads them itself): $(echo $DROPPED)"
  EXTRA=$(printf '%s\n' $EXTRA | grep -vE '(^|/)conftest\.py$' | tr -s ' \t\n' ' ' || true)
  # IN THE TREE'S ORDER, EACH ONCE, as a whole run collects them (f4ebb4e's second
  # stop, 2026-11-28: tests/hold/test_collection_new_sister.py, then
  # tests/test_collection_file.py, then tests/hold/test_codex.py lost every fixture of
  # tests/hold/conftest.py — pytest left the package and came back, and the module it
  # came back to was collected without the package's fixtures; sorted, 77 passed)
  EXTRA=$(printf '%s\n' $EXTRA | sort -u | tr -s ' \t\n' ' ' || true)
  # an empty list would run pytest on the whole tree: a mistake, said and stopped
  [ -n "${EXTRA// /}" ] || { echo "TESTS_EXTRA: no test path in $TESTS_EXTRA"; exit 1; }
  say "3c. the release's own tests: $(printf '%s\n' $EXTRA | grep -c .) path(s) (TESTS_EXTRA)"
  for t in $EXTRA; do
    [ -e "$ROOT/src.new/$t" ] || { echo "TESTS_EXTRA: $t is not in the staged tree"; exit 1; }
  done
  docker run --rm --cpu-shares "$TEST_CPU_SHARES" -v "$ROOT/src.new:/srv" -w /srv -e PYTHONPATH=/srv \
    louise-rag:staged timeout -s KILL "$TEST_BOUND" python -m pytest -q -p no:cacheprovider $EXTRA
fi
# <<< TESTS_EXTRA
# >>> PROVED MARK — every test above passed (set -e stops at the first that does not)
[ -z "$SCRIPT_SUM" ] || echo "$PROOF" > "$ROOT/.proved"
fi
# <<< PROVED MARK
find "$ROOT/src.new" -name '__pycache__' -type d -prune -exec rm -rf {} +
rm -rf "$ROOT/src.new/tests/fixtures/pubmed-mini/.pack"

if [ "${UNTIL:-}" = 3 ]; then
  find "$ROOT/src.new" -name '__pycache__' -type d -prune -exec rm -rf {} +
  echo "PROVED $COMMIT; stopped before the swap (UNTIL=3)"; exit 0
fi

say "4. promote (src -> src.old, src.new -> src; deploy/ overlaid)"
docker tag louise-rag:local "louise-rag:pre-$COMMIT"
cd "$ROOT"
rm -rf src.old && mkdir -p src.old
for d in $TREE; do chmod -R u+w "src/$d" 2>/dev/null || true; mv "src/$d" src.old/ 2>/dev/null || true; mv "src.new/$d" src/; done
for f in $FILES; do mv "src/$f" src.old/ 2>/dev/null || true; mv "src.new/$f" src/; done
cp -a --no-preserve=links src/deploy src.old/deploy
cp -a --no-preserve=links src.new/deploy/. src/deploy/
rm -rf src.new
docker build -q -t louise-rag:local "$ROOT/src"
echo "$COMMIT" > "$ROOT/src/.deployed-commit"
NEW_ID=$(docker inspect louise-rag:local --format '{{.Id}}')
echo "louise-rag:local = $NEW_ID"

say "4b. the pass supervisor and its release where the passes run them ($PASS_BIN)"
# The passes run /root/supervise/bin/supervise-pass.sh, a copy no deploy updated: #779's
# memory hold reached it by hand (München, 2026-11-20). Installed by RENAME, never written
# over: a pass running the one before keeps reading the file it opened (bash reads a
# script as it runs; lessons-learned.md, 2026-10-31), and the next pass runs this one.
mkdir -p "$PASS_BIN"
for f in supervise-pass.sh release-oom.sh; do
  dst="$PASS_BIN/$f"
  if cmp -s "$ROOT/src/deploy/$f" "$dst"; then echo "$f unchanged"; continue; fi
  [ ! -e "$dst" ] || cp -p "$dst" "$dst.pre-$COMMIT"
  install -m 0755 "$ROOT/src/deploy/$f" "$dst.new.$$" && mv -f "$dst.new.$$" "$dst"
  echo "$f installed$( [ -e "$dst.pre-$COMMIT" ] && echo ", the one before kept as $f.pre-$COMMIT")"
done

say "5. restart: stop (wait for the job), LOUISE_PLATFORM_IMAGE, start"
# the containers are recreated: their logs go with them unless kept (2026-10-23: a
# mode write between 12:25 and 12:34 could no longer be looked for after the 13:49 deploy)
# the identity BEFORE the key moves: its public text and a deterministic ed25519 signature
# of one fixed message (neither is secret); the same two must come back after
IDPY='from app.bundles import keys; from app import identity; k = keys.load_signing_key(); print(identity.public_text(k), k.sign(b"louise: the node key moved, 2026-10-27").signature.hex())'
# a STOPPED app has no worker to ask (RULE 1: the node may be stopped at any time; München,
# 2026-12-14, a deploy from a stopped app ended here): the same question asked of a one-off
# container of the worker as configured — its image, mounts read-only, user and
# NODE_KEY_PATH, nothing else of its env (deploy/16f/oneoff_worker.py)
if [ "$(docker inspect -f '{{.State.Running}}' ix-louise-rag-worker-1 2>/dev/null)" = true ]; then
  ID_BEFORE=$(docker exec ix-louise-rag-worker-1 python -c "$IDPY")
else
  OO=$(mktemp)
  python3 "$ROOT/src/deploy/16f/oneoff_worker.py" ix-louise-rag-worker-1 > "$OO" \
    || { rm -f "$OO"; echo "the worker is not running and its configuration names no image: the identity before cannot be read; start the app, or hold it, and deploy again"; exit 1; }
  mapfile -d '' -t ONEOFF < "$OO"; rm -f "$OO"
  ID_BEFORE=$(docker run --rm --network none --entrypoint python "${ONEOFF[@]}" -c "$IDPY")
fi
echo "identity before: ${ID_BEFORE%% *}"
mkdir -p /root/louise-logs
for c in ix-louise-rag-web-1 ix-louise-rag-worker-1; do docker logs "$c" > "/root/louise-logs/$c-$(date +%Y%m%d-%H%M)-before-$COMMIT.log" 2>&1 || echo "$c: no container, no log to keep"; done
ls -la /root/louise-logs | tail -2
STOP_JOB=$(midclt call app.stop louise-rag); echo "stop job $STOP_JOB"
js=""
for i in $(seq 1 180); do
  js=$(midclt call core.get_jobs "[[\"id\",\"=\",$STOP_JOB]]" | python3 -c "import sys,json; j=json.load(sys.stdin)[0]; print(j['state'], (j.get('error') or '').replace(chr(10),' ')[:300])")
  case "$js" in SUCCESS*|FAILED*|ABORTED*) break;; esac; sleep 5
done
echo "stop job: $js"
case "$js" in SUCCESS*) ;; *) echo "the stop did not succeed; NOT starting on top of it"; exit 1;; esac
# A DEPLOY THAT DIES BETWEEN app.stop AND A VERIFIED START STARTS THE APP ITSELF
# (2026-10-31: the runbook was copied over itself mid-run, bash read on into the new
# text and stopped at "syntax error" after the stop — Louise down until an agent
# noticed; restart: unless-stopped does not apply to a deliberate stop. CLAUDE.md:
# Louise survives a crash without an agent). Any exit from here on — an error, a
# signal, a check that fails — starts louise-rag on the image its config names
# (LOUISE_PLATFORM_IMAGE: the new one once set_platform_image.py ran, the one
# before otherwise; louise-rag:local is retagged to it so the two agree), says so
# loudly and exits non-zero. Cleared only once the start is verified (step 6).
STARTED=""
configured_image() {
  python3 - <<'PY'
from truenas_api_client import Client
with Client() as c:
    cfg = c.call("app.config", "louise-rag")
    print(((cfg.get("services") or {}).get("worker") or {}).get("environment", {}).get("LOUISE_PLATFORM_IMAGE") or "")
PY
}
heal() {
  local rc=$? want s i w
  [ -n "$STARTED" ] && return 0
  trap - EXIT INT TERM
  set +e
  if [ -e "$HOLD" ]; then
    echo "!!!!!! the deploy of $COMMIT ended (exit $rc) between app.stop and a verified start; $HOLD exists: held, NOT started" >&2
    exit $(( rc == 0 ? 1 : rc ))
  fi
  echo "!!!!!! the deploy of $COMMIT ended (exit $rc) between app.stop and a verified start: STARTING louise-rag" >&2
  want=$(configured_image)
  if [[ "$want" =~ ^sha256:[0-9a-f]{64}$ ]] && docker image inspect "$want" >/dev/null 2>&1; then
    docker tag "$want" louise-rag:local && echo "!!!!!! louise-rag:local -> $want (LOUISE_PLATFORM_IMAGE)" >&2
  else
    echo "!!!!!! LOUISE_PLATFORM_IMAGE '$want' is no image here: starting on louise-rag:local as it is" >&2
  fi
  s=$(midclt call app.query '[["name","=","louise-rag"]]' | python3 -c "import sys,json; print(json.load(sys.stdin)[0]['state'])")
  [ "$s" = "RUNNING" ] || midclt call app.start louise-rag >/dev/null
  for i in $(seq 1 120); do
    s=$(midclt call app.query '[["name","=","louise-rag"]]' | python3 -c "import sys,json; print(json.load(sys.stdin)[0]['state'])")
    w=$(curl -s -m 5 -o /dev/null -w "%{http_code}" http://127.0.0.1:30042/healthz)
    [ "$s" = "RUNNING" ] && [ "$w" = 200 ] && break; sleep 3
  done
  echo "!!!!!! louise-rag $s, web /healthz $w, worker $(docker inspect -f '{{.State.Status}} {{.Image}}' ix-louise-rag-worker-1 2>&1 | cut -c1-90); the deploy of $COMMIT did NOT complete" >&2
  exit $(( rc == 0 ? 1 : rc ))
}
trap heal EXIT
trap 'exit 130' INT TERM
if [ "${DEPLOY_TEST_DIE_AFTER_STOP:-}" = 1 ]; then echo "TEST: the deploy dies here, after the stop"; kill -TERM $$; sleep 10; fi
# the fast drive for derived data (07 §7.8; operator 2026-10-20): /data is on NVMe (ssd4);
# THE BUILD AREA (operator 2026-11-07, storage-tiering.md §8): the ssd3 dataset, when
# flatten_mounts.BUILD_HOST or LOUISE_BUILD_HOST names one that is mounted on this host, at
# /build in web and worker with LOUISE_BUILD_DIR=/build; no dataset, nothing set
python3 - "$ROOT/src/deploy/16f" <<'PY'
import os
import sys
sys.path.insert(0, sys.argv[1])
import flatten_mounts as fm
from truenas_api_client import Client
shared, build_env = fm.build_area(os.environ.get("LOUISE_BUILD_HOST") or None)
print(f"build area: {shared[0][0]} -> {shared[0][1]}" if shared else
      "build area: no ssd3 dataset named or mounted, LOUISE_BUILD_DIR left unset")
# THE LANCE ROOT (storage-tiering.md §12): the ssd4 folder of the searched vector tables
lance, lance_env = fm.lance_root(os.environ.get("LOUISE_LANCE_HOST") or None)
print(f"Lance root: {lance[0][0]} -> {lance[0][1]}" if lance else
      "Lance root: none on this host, LOUISE_LANCE_ROOT left as it is")
shared, build_env = tuple(shared) + tuple(lance), {**build_env, **lance_env}
# THE TWO CACHE AREAS (operator 2026-11-14, storage-tiering.md §10): ssd5 for what is
# read at random or memory-mapped, ssd3 for the decompressed archives a parse streams
# through; each once its copy is compared and READY, the fast one only beside the files one
# (and only when its copy holds every cache the node holds today: a missed one is rebuilt)
with Client() as c:
    cfg = c.call("app.config", fm.APP)
    caches, files_env, lines = fm.cache_areas(os.environ.get("LOUISE_FAST_HOST") or None,
                                              os.environ.get("LOUISE_FILES_HOST") or None,
                                              data=fm.data_host(cfg))
    print("\n".join(lines))
    shared = tuple(shared) + caches
    said = fm.apply(cfg, shared=shared, env={"LOUISE_CACHE_DIR": "/data/cache", **build_env, **files_env})
    print("\n".join(said) or "LOUISE_CACHE_DIR already set")
    if said:
        c.call("app.update", fm.APP, {"custom_compose_config": cfg}, job=True)
PY
test ! -e "$ROOT/config/node.key"
# #89's memory caps on the live app (operator 2026-10-30: a kernel kill recovers by itself): idempotent
python3 "$ROOT/src/deploy/16f/set_mem_limits.py"
# the containers' sum under 90 % of the host: an overlap of caps is an OOM inside Docker, never global
bash "$ROOT/src/deploy/docker-memory-ceiling.sh" || echo "the docker memory ceiling NOT set (above); the deploy goes on"
python3 "$ROOT/src/deploy/16f/set_platform_image.py" "$NEW_ID"
s=$(midclt call app.query '[["name","=","louise-rag"]]' | python3 -c "import sys,json; print(json.load(sys.stdin)[0]['state'])")
[ "$s" = "RUNNING" ] || midclt call app.start louise-rag >/dev/null
for i in $(seq 1 90); do
  s=$(midclt call app.query '[["name","=","louise-rag"]]' | python3 -c "import sys,json; print(json.load(sys.stdin)[0]['state'])")
  [ "$s" = "RUNNING" ] && break; sleep 2
done
echo "state after start: $s"; [ "$s" = "RUNNING" ]

say "6. web and worker run the same, new image"
sleep 5
WEB=$(docker inspect ix-louise-rag-web-1 --format '{{.Image}}'); WRK=$(docker inspect ix-louise-rag-worker-1 --format '{{.Image}}')
LANCE_HOST=${LOUISE_LANCE_HOST:-$(python3 -c "import sys; sys.path.insert(0, sys.argv[1]); import flatten_mounts as fm; print(fm.LANCE_HOST or '')" "$ROOT/src/deploy/16f")}
echo "web $WEB"; echo "worker $WRK"
[ "$WEB" = "$WRK" ] && [ "$WEB" = "$NEW_ID" ]
for c in ix-louise-rag-web-1 ix-louise-rag-worker-1; do
  v=$(docker exec "$c" printenv LOUISE_PLATFORM_IMAGE || true); echo "$c LOUISE_PLATFORM_IMAGE $v"; [ "$v" = "$NEW_ID" ]
  m=$(docker inspect "$c" --format '{{.HostConfig.Memory}} {{.HostConfig.MemorySwap}}'); echo "$c memory cap (bytes, with swap) $m"
  case "$c" in *web*) [ "$m" = "12884901888 12884901888" ];; *worker*) [ "$m" = "25769803776 25769803776" ];; esac
  v=$(docker exec "$c" printenv LOUISE_CACHE_DIR || true); echo "$c LOUISE_CACHE_DIR $v"; [ "$v" = "/data/cache" ]
  b=$(docker exec "$c" printenv LOUISE_BUILD_DIR || true); echo "$c LOUISE_BUILD_DIR ${b:-unset}"
  if [ -n "$b" ]; then docker exec "$c" test -d "$b" || { echo "$c: LOUISE_BUILD_DIR $b is not a directory: the build area is not mounted"; exit 1; }; fi
  # THE LANCE ROOT (operator 2026-11-22: "Ssd4 is for lancedb only"; storage-tiering.md §12)
  l=$(docker exec "$c" printenv LOUISE_LANCE_ROOT || true); echo "$c LOUISE_LANCE_ROOT ${l:-unset}"
  if [ -n "$l" ]; then docker exec "$c" test -d "$l" || { echo "$c: LOUISE_LANCE_ROOT $l is not a directory: the Lance root is not mounted"; exit 1; }; fi
  # and it IS the host's Lance root folder (device and inode), never the empty mount point beneath it
  if [ -n "$l" ] && [ -d "$LANCE_HOST" ]; then
    have=$(docker exec "$c" stat -c '%d %i' "$l"); want=$(stat -c '%d %i' "$LANCE_HOST")
    echo "$c LOUISE_LANCE_ROOT is $have, $LANCE_HOST is $want"
    [ "$have" = "$want" ] || { echo "$c: $l is not $LANCE_HOST: the Lance root's bind is missing"; exit 1; }
  fi
done
for i in $(seq 1 60); do w=$(curl -s -m 5 -o /dev/null -w "%{http_code}" http://127.0.0.1:30042/healthz); [ "$w" = 200 ] && break; sleep 2; done
echo "web /healthz $w, worker $(docker inspect -f '{{.State.Status}}' ix-louise-rag-worker-1)"; [ "$w" = 200 ]
[ "$(docker inspect -f '{{.State.Status}}' ix-louise-rag-worker-1)" = running ]
# the worker runs what deploy/truenas-app.yaml says (set_commands.py, in the image's update)
want=$(python3 -c "import json, sys, yaml; print(json.dumps(yaml.safe_load(open(sys.argv[1]))['services']['worker']['command'], separators=(',', ':')))" "$ROOT/src/deploy/truenas-app.yaml")
got=$(docker inspect ix-louise-rag-worker-1 --format '{{json .Config.Cmd}}')
echo "worker command $got (the file: $want)"; [ "$got" = "$want" ]
STARTED=1; trap - EXIT INT TERM          # the start is verified: no self-healing past here
say "6a. the OOM hold sees the worker's memory kills (operator, 2026-11-19)"
# without the cgroup's counter the guard cannot tell a memory kill from a crash and
# restarts it like one: the rule would be void while every other check passed
if docker exec ix-louise-rag-worker-1 grep -q '^oom_kill ' /sys/fs/cgroup/memory.events; then
  echo "worker cgroup: $(docker exec ix-louise-rag-worker-1 grep '^oom_kill ' /sys/fs/cgroup/memory.events)"
else
  echo "the worker's /sys/fs/cgroup/memory.events has no oom_kill: the OOM hold cannot see a memory kill here"; exit 1
fi
docker top ix-louise-rag-worker-1 -eo pid,args | grep 'app.worker_guard' >/dev/null && echo "the guard runs the worker" \
  || { echo "no app.worker_guard process in the worker container"; exit 1; }
say "6a'. LocalAI's runtime settings Louise depends on (deploy/vega/stage/localai_settings.py)"
# the WatchDog's line and auto-upgrade OFF (operator, 2026-11-21: LocalAI's runtime settings,
# written from its UI, win over LOCALAI_AUTO_UPGRADE_BACKENDS=false, and v5 upgraded three
# upstream backends by itself): applied, idempotent, printed by its managed keys alone (the
# object carries api_keys), and the deploy fails where LocalAI does not take them
# THE NODE'S FILE DECIDES THE RECLAIMER (2026-11-24: platform.toml `[models] make_room = "page"` wants it
# off — a card paging idle models reads full at every tick): the mode is read from the live file, so this
# stage applies and checks the mode the node is in and never puts the other back
PLATFORM_ARG=""; [ -r "$ROOT/config/platform.toml" ] && PLATFORM_ARG="--platform $ROOT/config/platform.toml"
python3 "$ROOT/src/deploy/vega/stage/localai_settings.py" $PLATFORM_ARG "${LOCALAI_URL:-http://127.0.0.1:30286}" \
  || { echo "LocalAI did not take the settings Louise depends on (above)"; exit 1; }
python3 "$ROOT/src/deploy/vega/stage/localai_settings.py" $PLATFORM_ARG --check "${LOCALAI_URL:-http://127.0.0.1:30286}"
say "6a'+. every model behind VeGa pins its seed (deploy/vega/stage/seed_pinned.py, read-only)"
# Tensor, 2026-11-26: a model file that pins no seed gets one drawn by LocalAI at each load, and the
# wrapper states it — every load is another run, for an encoder one nobody validated (its gate asked
# again after each reload, no vector written until it passes). A NOTE, never a stop: the fault is a
# file of the node's, not the tree being deployed. The node's count that night: 59 files, 58 pinned,
# the one without a translation model outside Louise's set
python3 "$ROOT/src/deploy/vega/stage/seed_pinned.py" --models "${LOCALAI_MODELS:-/mnt/ssd5/apps/localai/models}" \
  || echo "NOTE: a model file behind VeGa pins no seed, or could not be read (above): an EMBEDDER among them is another run at every load, never validated — add \`seed: 0\` under \`parameters:\` in its file"
say "6a''. the CPU references collections kept before the node's store, held to it (read-only)"
# operator, 2026-11-22: "The CPU reference is per model, not per collection" — RAGE resolves it by
# its key from the node's store alone (app/rage/reference.py). A collection's own copy names no
# inputs and is never filed under a key; one the store does not hold is said here: that encoder's
# validated runs go on, its next new run waits for `hold embedder cpu-reference`
docker exec ix-louise-rag-worker-1 python -m app.louise dev cpu-reference-legacy \
  || echo "NOTE: a collection keeps a CPU reference the node's store does not hold (above): its encoder's next new run is not gated until one is made for the node"
say "6b. the secrets by path, the same identity"
for c in ix-louise-rag-web-1 ix-louise-rag-worker-1; do
  docker exec "$c" sh -c 'test -z "${ADMIN_TOKEN+x}"' && echo "$c: no ADMIN_TOKEN value in the env" || { echo "$c: ADMIN_TOKEN still in the env"; exit 1; }
  echo "$c ADMIN_TOKEN_FILE $(docker exec "$c" printenv ADMIN_TOKEN_FILE) NODE_KEY_PATH $(docker exec "$c" printenv NODE_KEY_PATH || echo unset)"
done
docker exec ix-louise-rag-web-1 sh -c 'test ! -e /run/louise/private && test ! -e /config/node.key' \
  && echo "web: no private key reachable" || { echo "web: a private key is reachable"; exit 1; }
ID_AFTER=$(docker exec ix-louise-rag-worker-1 python -c "$IDPY")
echo "identity after:  ${ID_AFTER%% *}"
[ "$ID_BEFORE" = "$ID_AFTER" ] && echo "same key text, same signature" || { echo "THE IDENTITY CHANGED"; exit 1; }
docker exec ix-louise-rag-worker-1 python -c "from app import identity; print('worker check_at_start:', identity.check_at_start())"
docker exec ix-louise-rag-web-1 python -c "
from app import identity, config
from app.bundles import keys
sig = bytes.fromhex('${ID_AFTER##* }')
pub = identity.read_public(config.NODE_PUBLIC_KEY_PATH)
keys.verify_key_from_hex(pub.split(':', 1)[1]).verify(b'louise: the node key moved, 2026-10-27', sig)
print('web: the signature verifies under', pub[:24] + '…')"
# the admin token from its file: a header file (0600) so the token reaches no command line
H=$(mktemp); chmod 600 "$H"; trap 'rm -f "$H"' EXIT
printf 'X-Admin-Token: %s\n' "$(cat "$ROOT/secrets/admin/admin-token")" > "$H"
for i in $(seq 1 30); do a=$(curl -s -o /dev/null -w "%{http_code}" -H @"$H" http://127.0.0.1:30042/api/node/show); [ "$a" = 200 ] && break; sleep 2; done
n=$(curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:30042/api/node/show)
rm -f "$H"
echo "GET /api/node/show with the file's token -> $a, without -> $n"; [ "$a" = 200 ] && [ "$n" = 401 ]

# open while no user exists (a0edc9c); closed once users.toml holds one —
# the operator added users on 2026-10-29 19:49, and e7c8732's run stopped here
if test -e "$ROOT/config/users.toml"; then want=401; else want=200; fi
say "7. Ask answers $want (users.toml $(test -e "$ROOT/config/users.toml" && echo present || echo absent))"
for i in $(seq 1 30); do c=$(curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:30042/ask); [ "$c" = "$want" ] && break; sleep 2; done
echo "GET /ask -> $c"; [ "$c" = "$want" ]

say "8. the GPU governor app from deploy/truenas-gpu-governor.yaml (hwmon writable, /config ro, TZ)"
# THE CARD BY ITS ADDRESS (2026-11-23: card numbers swap across boots): the
# colon-free links the file binds, made to point at the B70's PCI address
# every deploy; a card not at that address stops here, the governor as it was
GOVERNOR_GPU_PCI=${GOVERNOR_GPU_PCI:-0000:03:00.0}
GOVERNOR_LINKS=/mnt/ssd5/apps/louise-gpu-governor
mkdir -p "$GOVERNOR_LINKS"
for pair in "tile0/gt0/freq0 gpufreq" "hwmon gpuhwmon"; do
  set -- $pair
  src="/sys/bus/pci/devices/$GOVERNOR_GPU_PCI/$1"
  [ -d "$src" ] || { echo "governor: $src is not there: is the B70 at $GOVERNOR_GPU_PCI? (GOVERNOR_GPU_PCI)"; exit 1; }
  ln -sfn "$src" "$GOVERNOR_LINKS/$2"
  echo "governor: $GOVERNOR_LINKS/$2 -> $(readlink "$GOVERNOR_LINKS/$2")"
done
python3 - "$ROOT/src/deploy/truenas-gpu-governor.yaml" "$ROOT/src/deploy/16f" <<'PY'
import sys, yaml
sys.path.insert(0, sys.argv[2])
import flatten_mounts as fm
from truenas_api_client import Client
want = yaml.safe_load(open(sys.argv[1]))
with Client() as c:
    # its /data/state from the louise-rag app's own /data, wherever /data is (storage-tiering.md §12)
    want, said = fm.governor_config(want, c.call("app.config", fm.APP))
    print("\n".join(said) or "gpu-governor: /data/state already the louise-rag app's")
    have = c.call("app.config", "louise-gpu-governor")
    s = want["services"]["gpu-governor"]
    print("volumes:", have["services"]["gpu-governor"].get("volumes"), "->", s["volumes"])
    c.call("app.update", "louise-gpu-governor", {"custom_compose_config": want}, job=True)
PY
for i in $(seq 1 60); do
  s=$(midclt call app.query '[["name","=","louise-gpu-governor"]]' | python3 -c "import sys,json; print(json.load(sys.stdin)[0]['state'])")
  [ "$s" = "RUNNING" ] && break; sleep 2
done
echo "governor: $s"; [ "$s" = "RUNNING" ]
GOV=$(docker ps --filter "name=louise-gpu-governor" --format '{{.Names}}' | head -1)
echo "$GOV image $(docker inspect "$GOV" --format '{{.Image}}')"; [ "$(docker inspect "$GOV" --format '{{.Image}}')" = "$NEW_ID" ]
sleep 10; docker logs --tail 20 "$GOV" 2>&1

echo; echo "DEPLOYED $COMMIT. src.old/ and louise-rag:pre-$COMMIT are the way back."
