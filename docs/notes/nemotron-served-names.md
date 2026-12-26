# Nemotron's served names say 3.5.1

STATUS (2026-12-26): DESIGN, then built on branch `nemotron-served-names`. The
operator, typed in the architecture session: "vega-nemotron-3-embed-1b-figures
shall be named vega-nemotron-3.5.1-embed-1b-figures and the version without the
figures vega-nemotron-3.5.1-embed-1b for consistency".

## 1. The names

| Old served name | New served name |
|---|---|
| `vega-nemotron-3-embed-1b` | `vega-nemotron-3.5.1-embed-1b` |
| `vega-nemotron-3-embed-1b-figures` | `vega-nemotron-3.5.1-embed-1b-figures` |
| `vega-nemotron-3-embed-1b-cpu` | `vega-nemotron-3.5.1-embed-1b-cpu` |
| `vega-nemotron-3-embed-1b-figures-cpu` | `vega-nemotron-3.5.1-embed-1b-figures-cpu` |

The two CPU twins follow the same scheme, for the same consistency. The app
derives the figures load (`-figures`, `embeddings.figures_model_of`) and the CPU
twin (`-cpu`) by suffix, so the four have to move together.

## 2. What a served name is, and is not, part of

Read in the code, not assumed.

- **Not in any identity.** A run id is the digest of driver, engine (backend
  name, build, image, args, env, device, options) and weights
  (`app/vega/runs.py`, `deploy/vega/vega_wrapper.py`). The served name is not in
  it. So every gate statement, every `gate-same.json` record (keyed by space,
  role and run) and every receipt stays valid. `space_id` and `collection_id`
  hold the weights digest and the engine, not the served name. **Nothing is
  re-embedded and nothing is re-gated** (RULE 1).
- **Not changed: the Codex labels.** Each Nemotron Codex's `space.encoder.label`
  ends "…; vega-nemotron-3-embed-1b)". The label is inside `collection_id`:
  changing it would make every Nemotron collection another one. It is a record
  of the GGUF as it was adopted, and the card shows only the part before the
  parenthesis ("Nemotron 3.5.1 Embed 1B", `display_names.encoder_name`). The
  default space for new collections (`app/hold/default_space.py`) keeps the same
  label, so a new collection's space block stays byte for byte the held ones'.
- **Desired state, on the node: the files that name the model.** The collection
  files' `[encoder]` (`model`, `query_model`, `cpu_model`, `figures_model`),
  `platform.toml`, the recipes. These are the operator's choice (invariant 10).
- **State on the node, keyed by `server|model`:**
  - `state/gate-twin/loads.json`: the run the gate last stated for a load
    (`runs.record_load`). V1 (one-nemotron-load.md) reads it to choose the
    figures load for text. Left behind, text would fall back to the text-only
    load until a new gate. So it is carried.
  - `state/model-pins.json`, `state/model-unloads.json`: records of pins and of
    our own unloads. Carried, so nothing reads as new.
  - `state/resident-budget.json`: the keeper's measured sizes and rest per
    load, and the loads seen on another card. Carried (added after the first
    rename on the node, 2026-12-26, which left them behind: the four models read
    as unmeasured until each was seen again).
- **Kept as they were, records of what was done:** a collection's
  `calibration.json` (`cpu_model`: the twin a calibration was measured
  against; nothing reads it back), `state/new/<name>.json` (a finished `new`
  run's request), the qualification records.
- **History: not rewritten.** Query traces and model-use rows keep the name
  they were written under. The timings the profiler derived from them are in
  the repo (`app/model_loads.json`, `app/model_costs.json`) and carried there
  under the new names: same weights, same engine, same measurements.
- **The model server's own files (München's, on the operator's word in its
  session):** the four YAMLs, file name and `name:`. VeGa's loads
  (`/vega/loads?model=`) are told again within a minute by the wrapper under the
  new name.

## 3. The change

1. `louise dev model-rename OLD=NEW [OLD=NEW …] [--apply]`
   (`app/hold/model_rename.py`).
   - Without `--apply`: what it would change, file by file. It also lists, and
     leaves alone, any other file under `state/` that names an old name, so
     nothing is missed in silence.
   - With `--apply`: it takes the node-wide worker lock (`lock.take_worker`; exit
     3 while the worker runs, RULE 1: stop the node for it). It rewrites the
     quoted value `"OLD"` in the collection files, the recipes and
     `platform.toml`, byte for byte otherwise (comments, order, line ends kept),
     and the `server|OLD` keys of the three state records. Each file is written
     to a temporary file and replaced. It refuses where a new key is already
     present with another value.
   - Standard: none fits; a quoted-token replace is what `sed` would do, with
     the refusal and the lock added. The standard alternative is
     a TOML round-trip editor (`tomlkit`), a new dependency: worth it only if
     names inside arrays or inline tables need structure.
2. In the repo (kept: every Codex label, and the comment "read on the node
   with … --model vega-nemotron-3-embed-1b" in the doc recipes' shared
   `[space]` block, which the recipes and their tests hold byte for byte; it
   records how the engine was read): the YAML copies (`deploy/localai-desktop/models/`,
   `deploy/vega/stage/models/`) renamed, file and `name`; the two timing files'
   keys; the workflow examples and the default space's hint; the tests that
   name them.

## 4. On the node (München, on the operator's word in its session)

1. Stop the node (`louise node stop`).
2. Rename the four YAMLs, file and `name:`, and have LocalAI read them.
3. `louise dev model-rename` with the four pairs, first without `--apply`, read,
   then with it.
4. Start the node. Check that `text_load.decide` names
   `vega-nemotron-3.5.1-embed-1b-figures`, and that the Library shows no
   collection refused.
