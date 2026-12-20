# Node runbook — operating München

For a person who has never seen the node. It says what runs where, how to start, stop,
update and measure it, and what to do when the usual things go wrong. Addresses,
ports beyond the defaults, the client machine and other node-specific facts live in
`deploy/reference/DEPLOYMENT.md` (gitignored, on the operator's machine): this note
points there and never copies them. **Secrets are named by path only, never by value.**

Read first: `CLAUDE.md` (the rules), `docs/notes/STATUS.md` (where things stand),
`docs/notes/scheduling.md` (what runs when), `docs/notes/measuring.md` (how to measure).

## 1. The machine

- **TrueNAS SCALE** host, 12 cpus, 61 GB RAM: 2 × 32 GB DDR5 on channels A and B
  (dual channel), an EXPO-6400 kit with a 5600 JEDEC base, **running at 5200 MT/s**
  by the firmware's own report (`dmidecode -t memory`, `Configured Memory Speed`,
  read 2026-11-19) although the BIOS menu shows the EXPO profile selected — the
  profile is not in effect (AM5 falls back to JEDEC after a failed training); open
  until a bandwidth measurement or a BIOS session settles it. ZFS ARC capped at 16 GB.
- **ZFS KEEPS 6 GiB OF RAM FREE** (`zfs_arc_sys_free` = 6442450944; the
  operator, 2026-12-09, "B": at 14 GiB the ARC sat at no_grow, 6.5–10.4 GB
  of its 16 GiB c_max, and dropped gutenberg's ~1.5 GB of file metadata
  between passes. A scan then read it back from disk at queue depth 1,
  1,148.6 s cold against 4–8 s warm; München's scanrows2,
  scheduling-log.md 2026-12-09. Until then 14 GiB, 15032385536, from the
  operator's 2026-11-26/27 option C: "Make it persistent with the init
  script … keep in the install notes so it doesn't get lost"). It stays
  above the engine's park reserve, 2 GiB by default (no model's YAML
  sets `GGML_SYCL_PARK_HOST_RESERVE`), as parking-step-2.md §15 requires:
  a reserve above it waits for memory ZFS never frees. The ARC
  shrinks AHEAD of demand to keep that much free, so a model's park (the
  keeper's floor is 12,288 MiB) finds real room, not ARC that gives back
  2.3 GiB in ~24 s under a 10-GiB demand (measured 2026-11-27, OpenZFS
  2.4.4). Linux's MemAvailable does not count the ARC.
  - **Persistent ONLY through TrueNAS's post-init command** (a write to
    `/sys/module/zfs/parameters` is lost at a reboot). It is set and checked
    through TrueNAS's own API. In place since 2026-11-27 07:00Z as post-init
    command id 7, enabled, comment "louise: ZFS ARC keeps 14 GiB free for
    model parking (operator 2026-11-27, option A)"; checked the same day at
    15032385536. From 2026-12-09, 6 GiB, the same command changed in place:
    - change it (id 7) and apply it live: `midclt call initshutdownscript.update 7 '{"command": "echo 6442450944 > /sys/module/zfs/parameters/zfs_arc_sys_free", "comment": "Louise: ZFS keeps 6 GiB of RAM free (operator 2026-12-09, B)"}'`, then `echo 6442450944 > /sys/module/zfs/parameters/zfs_arc_sys_free`;
    - set (only where `query` shows none): `midclt call initshutdownscript.create '{"type": "COMMAND", "command": "echo 6442450944 > /sys/module/zfs/parameters/zfs_arc_sys_free", "when": "POSTINIT", "enabled": true, "timeout": 10, "comment": "Louise: ZFS keeps 6 GiB of RAM free (operator 2026-12-09, B)"}'`;
    - check that it exists: `midclt call initshutdownscript.query`;
    - check the value in force: `cat /sys/module/zfs/parameters/zfs_arc_sys_free`.
  - **After any reboot or reinstall, read the value back**: on a fresh
    TrueNAS install, or a restore of its config without the init scripts,
    it is gone. The same is in UI as System → Advanced → Init/Shutdown
    Scripts.
  - The cost: 6 GiB less file cache for the NAS. The cap of 16 GB above
    (`zfs_arc_max`) still applies.
- **GPU**: Intel Arc Pro B70 (`8086:e223`; `lspci` labels it "Battlemage G21" from its
  id table, the AOT target is `bmg-g31` — build.sh), 32 GB VRAM, 608 GB/s, xe
  driver, at PCI `0000:03:00.0`, on a **PCIe 5.0 x16 link** — read 2026-11-19 from
  sysfs: the card's upstream bridge `01:00.0` to the root port `00:01.1` is
  `max 32.0 GT/s x16, now 32.0 GT/s x16`. The endpoint `03:00.0` and the on-card
  downstream bridge `02:01.0` report an INTERNAL link of 2.5 GT/s x1: read the
  bridge, never the endpoint, for the slot link (`/sys/bus/pci/devices/…/..`,
  `max_link_speed`, `current_link_width`). What a VRAM overcommit costs over that
  link: idle-context-brief.md §6 "What the spill costs". The
  iGPU is `0000:13:00.0`. `/dev/dri/cardN` numbers can swap across reboots (§12):
  always check by PCI address.
  - **THE B70'S FIRMWARE COMES FROM A PREINIT SCRIPT, NOT FROM TRUENAS**
    (operator, 2026-12-11, option B, set before the upgrade to 27.0.0).
    TrueNAS 27.0.0 shipped without the i915/xe firmware packages
    (NAS-145691): `/lib/firmware/xe/bmg_*` does not exist on the node, and
    without `xe/bmg_guc_70.bin` the card does not initialize.
    - The script `/mnt/tank/firmware-xe/intel-b70-guc.sh` (PREINIT, enabled)
      sets `firmware_class.path=/mnt/tank/firmware-xe`, which holds
      `xe/bmg_guc_70.bin` (70.72.1) and `xe/bmg_huc.bin`, then reloads xe so
      that it asks for its firmware again. There is no `bmg_dmc.bin`, and none
      is needed: `kernel_extra_options` has `xe.probe_display=0` (no display).
      The script uses absolute paths because 27.0.0 no longer passes
      middlewared's environment to init scripts. Its header records the same.
    - Check (read 2026-12-19, 27.0.0, kernel 6.18.65-production+truenas):
      debugfs `gt0/uc/guc_info` reads `GuC firmware: xe/bmg_guc_70.bin,
      status: RUNNING, wanted 70.49.4, found 70.72.1`. After any reboot,
      upgrade or reinstall, read it again. A card with no GuC running serves
      nothing.
    - TrueNAS 27.0.1 (2026-12-15, kernel 6.18.67) puts the Intel firmware
      packages back. The script's path is searched first, so on the B70 the
      firmware stays 70.72.1 either way: the image's copy becomes a fallback.
      The upgrade is the operator's decision: a new kernel means every
      encoder run on the card goes through the gate again (invariant 12).
    - **The script stays as it is, and its 70.72.1 always wins** (operator,
      2026-12-20, A; the other choices were B, the script fills the gap only
      when the image has no file, and C, the newer version wins by its
      header). In the 27.0.1 upgrade window, read the version of the image's
      `xe/bmg_guc_70.bin`. If it is 70.72.1 or newer, the script is retired;
      if it is older, the script stays. A firmware change on the card is
      gated in the same window as the kernel change.
- **Pools**:
  - `ssd4` (NVMe, **not redundant**): Louise's app and data (`/mnt/ssd4/apps/louise-rag`);
  - `ssd5` (**not redundant**): LocalAI's models (`/mnt/ssd5/apps/localai/models`);
  - `ssd3` (Samsung 870 QVO 8 TB, SATA QLC, **not redundant**; since 2026-11-07,
    storage-tiering.md §9): the TrueNAS apps pool (`ssd3/ix-apps`: Docker's
    images, app_mounts), LocalAI's backends (`/mnt/ssd3/apps/localai-backends`),
    Open WebUI's data (`/mnt/ssd3/apps/open-webui-data`), the vector build area
    (`/mnt/ssd3/louise-build` → `/build`), and cold files (`ssd3/attic`);
  - `tank` (ZFS, redundant): corpora (`louise-corpora` → `/corpora`, Project Gutenberg's
    mirror → `/corpora-custom/gutenberg`), SHARDs, backups, scratch.
- **Reach**: ssh as root with the operator's key (path in DEPLOYMENT.md); the root shell
  is **zsh**, so run multi-line logic as `bash -s` or as a script file. Tailscale gives
  an address off the LAN (DEPLOYMENT.md).
- **Clock**: Europe/Rome, and the apps carry `TZ=Europe/Rome`. DST changes shift
  `date -d` targets; a sleeper computed before a change still fires at the right
  absolute time.

## 2. Apps (TrueNAS) and containers

**NEVER delete a TrueNAS app** (operator's standing order). Stop it, or leave it.

| app | containers | what |
|---|---|---|
| `louise-rag` | `ix-louise-rag-web-1` (port 30042: Ask, Library, System, API), `ix-louise-rag-worker-1` (the pipelines, share, maintainers), `ix-louise-rag-gpu-probe-1` | Louise; both run the image `louise-rag:local` built from `/mnt/ssd4/apps/louise-rag/src` |
| `louise-gpu-governor` | `ix-louise-gpu-governor-gpu-governor-1` | holds the card's clock up while a person waits (§9). Its own app by design: an optional helper must not share an app with what it helps |
| `louise-vega` | `ix-louise-vega-vega-1` | VeGa, the receipts wrapper in front of LocalAI's encoders (docs/notes/vega.md) |
| `localai` | `ix-localai-localai-1` (port 30286) | every model: encoders, rerankers, translator, chat. **The sole owner of VRAM** |
| others | jellyfin, tailscale, cloudflared-*, localagi; stopped: immich, nextcloud, … | not Louise's; leave them alone |

Start or stop: `midclt call app.stop louise-rag` / `app.start` (a job; poll
`core.get_jobs` until SUCCESS). `docker restart` is not the way: TrueNAS recreates
containers from its compose config.

## 3. Where things are

- **Code**: `/mnt/ssd4/apps/louise-rag/src` (the deployed tree; `.deployed-commit` names
  it); `src.old/` is the previous one until the next deploy.
- **Config** (`/config` in the containers):
  - `collections/<name>.toml`: desired state per collection;
  - `platform.toml`: the node, its peers, budgets;
  - `recipes/`.
- **Data** (`/data`):
  - `collections/<name>/state/manifest.sqlite`: SQLite WAL; never VACUUM a manifest;
  - `collections/<name>/index/`: the text indexes;
  - `collections/<name>/lance/`: the vectors;
  - `collections/<name>/state/build/`: a staged records build;
  - `state/node.sqlite`: the node's mode, claims, peers, governor heartbeat, GPU samples;
  - `cache/` = `LOUISE_CACHE_DIR`: derived and re-creatable, e.g. the wikidata pack;
  - `refs.db`: the reference sources.
- **Corpora**: `/corpora/<collection>` (tank), gutenberg's mirror `/corpora-custom/gutenberg`.
- **SHARDs**: `/shards/<collection>`; bundles: `/bundles/<collection>`.
- **LocalAI**:
  - model YAMLs: `/mnt/ssd5/apps/localai/models/*.yaml`;
  - weights: under `models/weights/`;
  - staged copies in the repo: `deploy/vega/stage/models/` (deployed = staged; keep them equal).
- **Node scripts**: `/root/` and `/root/louise-scheduled/`. Their committed copies are
  `deploy/scheduled/` (cron and window scripts) and `deploy/16f/` (deploy scripts).

## 4. Secrets (by path)

- **Node key**: `NODE_KEY_PATH` = `/config/node.key` (it moves to a secrets dataset
  mounted on the worker alone, read-only, in the next deploy; the `/config` copy is
  then moved to `/mnt/ssd4/apps/louise-rag/secrets-moved/`, mounted nowhere). It
  signs the node's digests and SHARDs, so losing it means a new identity for every
  peer. Public half: `ed25519:ba2168c0…`.
  - **Backup on the node** (2026-10-25, made by the operator, checked
    byte-identical): `/mnt/tank/homes/alanari/louise-node.key` (0400, alanari) with
    `louise-node.pub` (0444) beside it, the public half derived from that copy. It
    is on tank, so it covers a lost ssd4 dataset, but it is on the SAME machine.
  - **Off the machine** (password manager, paper or USB): the common practice,
    for the operator to keep.
- **Tokens**: `DEPOSIT_TOKEN_FILE` (path). `ADMIN_TOKEN` is today an env VALUE in the
  app's compose config, against invariant 8 (open item, §13).
- **LocalAI**: its `/api/settings` JSON carries `api_keys` and a p2p token; never print it.
- **The ssh key** sits on the operator's client (DEPLOYMENT.md).
- **Never print** the TrueNAS app config (`midclt call app.config louise-rag`): it holds
  the env.

## 5. Updating Louise (the deploy)

ONE change per deploy wherever a measurement is pending, so its numbers stay
attributable.

1. **Gate, on the client**: the full suite, serially, in the gate image, on the exact tree:
   `docker run --rm -v <tree>:/srv -w /srv -e PYTHONPATH=/srv -e PYTHONDONTWRITEBYTECODE=1 louise-rag:gate timeout -s KILL 2700 python -m pytest -q -p no:cacheprovider`
   (~20 min; no `-n`). A red test blocks the deploy.
2. **Archive** the commit:
   `git archive --format=tar.gz <sha> app tests tools docs calibration deploy requirements.txt requirements-dev.txt constraints.txt Dockerfile platform.toml.example`
   → the node's `/tmp/louise-src.tgz`, and `<sha>` → `/tmp/louise-commit`.
3. **Script**: derive `/root/deploy-louise-<sha>.sh` from the last one
   (`deploy/16f/deploy-louise-madlad-t5.sh`, the newest). Add `grep -q` markers that prove the new
   code is in the staged tree, and the new tests to its node test run.
4. **Run** `bash /root/deploy-louise-<sha>.sh`. It:
   - stages the tree beside the live one;
   - builds `louise-rag:staged` and checks its `pip freeze` equals `constraints.txt`;
   - loads every collection under the staged code and requires no refusal;
   - runs the named tests;
   - promotes (`src` → `src.old`), builds `louise-rag:local` and tags `louise-rag:pre-<sha>`;
   - saves both containers' logs to `/root/louise-logs/`;
   - stops the app (waits for the job), sets `LOUISE_PLATFORM_IMAGE` and starts it;
   - checks both containers run the new image and `GET /ask` answers 200.
5. **The way back**: `louise-rag:pre-<sha>` and `src.old/`.

A **records build** runs in its own container (§7) and may mount a NEWER tree than
the deployed one (`-v <tree>:/srv:ro`). Do that only after an A/B proves its parts
byte-identical (`tools/measure/records_ab.py`).

## 6. Modes, pauses, cron

- **The node's mode**: paused / acquire-only / seed-only / running. It survives a
  restart by design (CLAUDE.md invariant 10). Read it with
  `docker exec ix-louise-rag-worker-1 python -m app.louise node status`.
- **One collection**: `… node pause <collection>` / `node resume <collection>`;
  wrapped by `deploy/scheduled/set-pause.sh <collection> pause|resume`.
- **Embedding mode**: `set-embed.sh <collection> <from> <to>` rewrites one line of
  the TOML and applies it.
- **Cron jobs** (TrueNAS, `midclt call cronjob.query`). **All DISABLED as of 2026-11-02** (München, checked): 5–14 and 18–21. The in-app profiles (`platform.toml` `[schedule]`/`[profiles]`, app/store/node_profile.py, app/store/cpu_limit.py, the GPU governor) apply the day's periods; `node-period.sh` is kept, current, for a cron that runs it again. The table records what each was:

| id | when | what |
|---|---|---|
| 13 / 14 | 06:00 / 22:30 daily | normattiva pause / resume |
| 18 | 06:00, 12:00 daily | `node-period.sh quiet` |
| 19 | 16:30 daily | `node-period.sh quiet` |
| 20 | 08:00 daily | `node-period.sh day` |
| 21 | 13:30 daily | `node-period.sh day` |
| 6 | 22:30 daily | `node-period.sh night` |
| 5, 7–12 | — | DISABLED, kept: the earlier 06:00 switch, pubmed/wikidata/contribute windows |

- **The day's periods** (the operator, 2026-10-26; replaces every earlier window; every
  day, weekends too; the NAS is where people live). Applied by the in-app profiles; `deploy/scheduled/node-period.sh
  night|day|quiet` did it while its crons ran (log `/root/louise-scheduled/node-period.log`). **Since 2026-11-02 the quiet periods SUSPEND PROCESSING** (the operator: "During the day keep gpu at full power, suspend processing during the quiet time frames in the morning, at lunch time and in the evening", confirmed with "12 CPU cores always"; `[profiles.quiet] mode = "acquire-only"`, `cpu_cores = 12`, node-profiles-design.md decision 6): the worker parses, indexes and embeds nothing; downloads, seeding, searches, the records build and supervised passes go on. Day and night: 12 cores, GPU 230 W, everything runs. The table's 110 W quiet limit is the level kept declared, unused. **GPU measurements go outside the quiet periods**:

| period | wikipedia build | GPU | gutenberg embed |
|---|---|---|---|
| 22:30–06:00 night | 12 cores | power limit 230 W (the card's own) | `all` |
| 08:00–12:00, 13:30–16:30 day | 12 cores (8 until 2026-11-02) | 230 W | `all` |
| 06:00–08:00, 12:00–13:30, 16:30–22:30 QUIET | 12 cores (stopped until 2026-11-02) | 230 W, serving searches only | none: the worker's processing suspended |

  - **230 W is the B70's firmware maximum** (München, 2026-12-20, on the operator's
    "A"): `power1_cap` written to 260 W read back 230 W every 5 s for 60 s — xe
    clamps it (`power1_crit` 460 W; no `power1_max`, no `power1_rated_max`).
    Draws above 230 W are short excursions; PL1 bounds the average. The governor
    now reads a knob back after each write and says a clamp ("asked 260 W, the
    card holds 230 W") in its log, its status and the System tab
    (app/engines/gpu_level.py, READ BACK).
  - The quiet limit is the B70's `power1_cap` (xe hwmon, PL1), the only lever on its
    noise: its blower has no pwm (firmware-controlled), and `fancontrol.py` reads its
    rpm but never sets it. A power limit changes how fast a vector comes, never its
    bytes (invariant 12 untouched). `gpu-cap.sh@c572c3b` (the max-clock cap) is retired with
    cron 5; max_freq stays at rp0.
  - **Measured 2026-10-26** 22:45–23:12, kernel 6.18.52-production+truenas,
    `power_steps.py` (scratch): steady qwen3-embedding-4b load (16 texts of 2.4k
    chars a request, two in flight, beside gutenberg's own embedding), 30 s settle
    then 150 s at 5 s samples per step:

| power1_cap | draw | blower avg / max rpm | pkg °C | MHz | texts/s |
|---|---|---|---|---|---|
| 230 W | 199.6 W | 1619 / 1847 | 71.9 | 2320 | 6.2 |
| 190 W | 189.6 W | 1703 / 1833 | 73.7 | 2300 | 4.5 |
| 160 W | 159.9 W | 1546 / 1619 | 70.9 | 1876 | 5.1 |
| 130 W | 129.9 W | 1319 / 1875 | 67.5 | 1482 | 5.1 |
| 110 W | 110.0 W | 1213 / 1261 | 65.0 | 1039 | 3.4 |
| 90 W | 90.0 W | 1050 / 1105 | 62.1 | 641 | 1.7 |
| 75 W | 78.3 W | 880 / 1154 | 60.2 | 400 | 1.5 |

    The target was blower ≤ ~1,200 rpm: 110 W sits on it; the operator chose 110 W (2026-10-26).
    texts/s is noisy (gutenberg embedded beside the load). At idle the
    blower reads 0–48 rpm (the card stops it).
  - `fancontrol.py` uses the blower's rpm as an input only: the top intakes rise above
    1,600 rpm (a starved blower), the airflow balance counts it as 12 CFM at 2,000 rpm,
    and `gpu_wake` acts only on a sleeping GPU above 1,000 rpm. A limited blower
    lowers all three in the right direction; nothing there changed.
  - A short GPU probe in a quiet period: < 5 min, at most one an hour.
- **One-off timed work**: `deploy/scheduled/in-window.sh <END> <script> <log>` runs a
  resumable script and SIGTERMs only its own containers at END (label
  `louise.in-window=<id>`).

## 6a. The development watchdog (2026-11-07)

The operator: *"when the limit of usage approaches, and you are going to be
frozen for more than 2 hours, put all the developments on hold and resume the
last working state before freezing."* No agent sees its own usage limit, so
the node watches (`louise node checkpoint`, docs/07 §7.3; files and install
in `deploy/watchdog/README.md`).

- **Install, once** (and again after a TrueNAS update, which resets
  `/etc/systemd/system`): the script to `/root/louise-watchdog/`, the two
  units to `/etc/systemd/system/`, `systemctl daemon-reload`, `systemctl
  enable --now louise-watchdog.timer`.
- **Every 10 min** the timer runs `louise-watchdog.sh`: with a checkpoint open
  and no beat for 2 h (and no declared step running), it `systemctl stop`s
  the checkpoint's dev units (`louise-…` only, never `louise-watchdog`), then
  the node restores its mode, its collections' pauses and embed settings, and
  closes the checkpoint. Freezes are never changed. A worker container that
  is down is logged (exit 1); no app is started.
- **Log**: `/root/measure/watchdog.log` (actions only); `journalctl -u
  louise-watchdog` (every run); `… node checkpoint status` (open?, deadline,
  what a restore would change).
- **Agents (this session and München)**, through `docker exec
  ix-louise-rag-worker-1 python -m app.louise node checkpoint …`:
  `save --note "<what, who>" --dev-unit <unit> …` BEFORE changing anything;
  `beat` at least hourly; `beat --dev-unit <unit>` for a unit started later;
  `beat --for 5h` before a known-long unattended step (at most 24 h);
  `close` when done and the node is good. One checkpoint per node: a second
  agent beats the open one, or `save --replace`s it when the state now IS
  the working state.
- **A step inside the container** (a gate, `hold embedder check`, a fetch, a
  measurement) runs under the checkpoint:
  `docker exec ix-louise-rag-worker-1 python -m app.louise node checkpoint run --note "<what>" -- python -m app.louise …`.
  Stopping a systemd unit that runs
  `docker exec` does NOT stop the process in the container (München,
  2026-11-07: the docker CLI does not forward the signal), so the restore
  stops each recorded step itself first: SIGTERM, up to 300 s for its unit,
  then SIGKILL, each logged; a reused pid is never signalled. One started
  otherwise: `beat --dev-pid <pid>` (the worker container's pid). `run` does
  not beat.

## 7. The records build container (wikipedia-v8)

- `deploy/scheduled/wikipedia-build.sh start|stop` (log: `/root/louise-scheduled/wikipedia-build.log`).
  - **start**: does nothing if it is running, or if `/root/hold-wikipedia-build` exists
    (the file says why). Until the deployed tree carries the parse-pool fixes
    (`gh-115634` in `app/engines/parallel.py`), it mounts the tree `/root/louise-build-src`
    points at (a symlink).
  - **stop**: SIGTERM; the build finishes its part, commits, exits; after 15 min it
    SIGKILLs. Safe: the parts are staged and resumable.
- `deploy/scheduled/wk-build-step.sh` runs the container:
  - `--cpus` and `PARSE_PROCESSES` from `CPUS` (12 at night, 8 by day: §6), 24 GB, nice 19;
  - output to `/root/wikipedia-v8/build-night.log`.
- **Progress**: the staged build database
  `data/collections/wikipedia-v8/state/build/.build/build.db`. The table `shards`
  gives records, chunks and `written_at` per part; the table `plan` gives the total.
  `deploy/scheduled/build-children.sh` samples the pool's children and cpu every 60 s.
- **A stopped build promotes nothing.** The snapshot is created after the build ends:
  `hold snapshot create`, then `hold check`.

## 8. LocalAI and VeGa

- **Models** are YAMLs in LocalAI's models directory. Encoders carry their vendor's
  bitwise-determinism env (`GGML_SYCL_ENABLE_DNN=0` on the Arc;
  `docs/notes/approved-encoders.md`). A new engine is measured bit-exact before it
  embeds (invariant 12).
- **API** (on LocalAI's port):
  - `GET /system`: loaded models with pids;
  - `PUT /models/toggle-pinned/<m>/pin|unpin`;
  - `POST /backend/shutdown {"model": …}`: unloads a model;
  - `/v1/rerank`, `/v1/embeddings`.
  - VeGa requires a tag on every encoder input (`app/vega/client.tag_batch`); an
    untagged `/v1/embeddings` call is refused.
- **WatchDog**: memory threshold 0.95 (operator 2026-11-08, the all-resident trial; 0.85 from 2026-10-23; `deploy/vega/stage/localai_settings.py`, idempotent). Idle watchdog OFF (operator 2026-11-08: nothing evicted only for idleness, only when space is claimed); busy watchdog on. Auto-upgrade of backends and add-ons OFF in LocalAI's RUNTIME settings, not only its env (operator 2026-11-21: the UI's runtime_settings.json wins over LOCALAI_AUTO_UPGRADE_BACKENDS, and v5.0.1 upgraded three upstream backends by itself); the deploy applies the file and checks it (step 6a').
  Above it LocalAI evicts the least recently used model.
- **Pins**: nothing is pinned statically. Louise pins a model for the duration of its
  use and restores the prior state (`app/engines/model_pins.py`); failed pin calls show in the
  System tab.
- **Priority**: query steps outrank corpus embedding (`app/rage/dispatch.py` levels).
  Corpus work stands aside on the whole card while a person's query step holds the
  claim.
- **LocalAI's SERVER is our build, and this is its recipe** (as München ran it
  2026-11-21/22 for P1 and 2026-11-24 with P13; until then it was in nobody's
  repository — `deploy/localai/llama-cpp/build.sh` builds the llama.cpp BACKEND only):
  1. the tree: `git clone https://github.com/mudler/LocalAI`, checked out at the
     series' base (`v5.0.1`, `dd5780a`), then the patches that touch the server by
     `git am`, in order — `deploy/localai/patches/0001-system-list-load-options.patch`
     (P1), then `staged/0011-config-voice-cloning-opt-in-unknown-backend.patch` (P13).
     On the node: `/mnt/ssd3/louise-build/core-p1-v5/src-clone`;
  2. the build: `docker build --target builder -t louise-localai-p13-builder:v5.0.1 .`
     — LocalAI's own Dockerfile, its `builder` stage; only `/build/local-ai` is taken;
  3. the patch's own tests, inside the builder: `docker run --rm -w /build --entrypoint
     sh louise-localai-p13-builder:v5.0.1 -c "go test -tags nosqlite,purego_utp
     ./core/config/"` (`./pkg/model/` for P1);
  4. the image, three lines: `FROM quay.io/go-skynet/local-ai:v5.0.1-gpu-intel` /
     `COPY --from=louise-localai-p13-builder:v5.0.1 /build/local-ai /local-ai` /
     a `LABEL` naming the patches and the base; tagged
     `louise-localai:v5.0.1-gpu-intel-p1-p13`;
  5. the check: `docker run --rm --entrypoint /local-ai <image> --version` reads
     `v5.0.1-<commits past the tag>-g<the build tree's HEAD>` — `v5.0.1-1-g105104c32`
     with P1, `v5.0.1-2-gac69f2840` with P1 and P13 (the hash is the build tree's own:
     check the count and `git log`);
  6. the swap (`localai-v5-swap.sh`, on the node): the TrueNAS app pins the tag
     `quay.io/go-skynet/local-ai:v5.0.0-gpu-intel`, so the built image is tagged with
     that name locally, the previous one kept under its `louise-localai:…` tag as the
     way back, and the app redeployed — LocalAI restarts and every model unloads —
     then `--version`, `GET /system` still listing `load_options`, and the settings
     check (`deploy/vega/stage/localai_settings.py --check`).
  State on 2026-11-24: the P1+P13 image is BUILT, not swapped.

## 9. The GPU governor

- **What**: while a query holds the node claim, it sets the card's `min_freq` to half
  its maximum (`app/engines/gpu_clock.py` `HOLD_FRACTION`), and gives it back at the claim's end.
- **The profile's GPU level** (2026-10-27, `app/engines/gpu_level.py`;
  [node-profiles-design.md](node-profiles-design.md)): every tick it takes the level
  platform.toml's `[schedule]` puts in force now and writes only a difference —
  hwmon `power1_max` ("N%" of `power1_rated_max`, "NW", "max" = as read at its start);
  where that is absent or read-only, `max_freq` (`max_clock`: "N%" of `rp0_freq`,
  "NMHz"). The query hold is clamped to the cap; a cap below a live hold waits for it
  to end (`pending`). `fan_max_rpm` only through a writable `fanN_max`; xe has none,
  so the status says `fan: firmware-controlled`. A clean stop restores the card's own
  limits. platform.toml without `[schedule]`: nothing is written. A file that does
  not load is logged once and the last level kept. A limit changes how fast a vector
  comes, never its bytes. It reads the hwmon and freq files once at start and only
  writes after: no new wakes, no forcewake.
- **Install**: from `deploy/truenas-gpu-governor.yaml`; it binds
  `/sys/class/drm/card0/device/tile0/gt0/freq0` and `/sys/class/drm/card0/device/hwmon`
  (writable), the config directory read-only, and sets `TZ` to the node's. Check
  `card0` is `0000:03:00.0` first.
- **Switching over from gpu-cap.sh@c572c3b** (retired, kept for the crons): redeploy the app
  from the yaml, check its log names `power1_max` (or the `max_freq` fallback and
  why), then add `[schedule]`/`[profiles]`/`[gpu.levels]` to platform.toml and remove
  the `gpu-cap.sh@c572c3b` crons in the same step — both running would limit the card on
  two timetables.
- **Health**: its heartbeat is `control.gpu_governor` in `node.sqlite`, refreshed every
  few seconds, with the applied level under `level`; the System tab's GPU fragment
  and `louise node show` (`profile.gpu_applied`) show it.
- **Restart**: a crash restarts it. A `docker kill` counts as a manual stop, so bring
  it back with `midclt call app.start louise-gpu-governor`.

## 10. Backups

- **Snapshots**: task 3 takes `ssd4` recursively every hour and keeps 2 hours; task 2
  takes `ssd5` daily at 01:00 and keeps a week.
- **Replication**: 5 copies `ssd4` → `tank/backup/ssd4`, 4 copies `ssd5` →
  `tank/backup/ssd5`, both local push; `ssd3` → `tank/backup/ssd3` daily at 00:00,
  recursive, no excludes. These replications are the ONLY backup of the
  non-redundant pools: check them after any intervention
  (`midclt call replication.query`, state FINISHED).
- **Moving the TrueNAS apps pool** (`docker.update {pool, migrate_applications:
  true}`, TrueNAS 27.0.0-RC.1, 2026-11-07): it carries app_mounts but **NOT the
  locally built images**. Docker came up with an empty image store and
  louise-rag, louise-vega and the governor failed with "No such image:
  louise-rag:local". Before the old pool's docker dataset is destroyed, save
  every local tag (`docker save | docker load` from a temporary dockerd on the
  old dataset: separate socket, exec-root and containerd namespace) and check
  the image IDs. A dataset that holds backends gets the sources' ACL type
  (`acltype=nfsv4`, `aclmode`/`aclinherit=passthrough`): an engine's tree digest
  reads the exec bits.
- **A recovery dockerd** (a second daemon on an old image store) runs with its
  own network state, or not at all: on 2026-11-07 one started with
  `--bridge none` on the old store's network db removed the live `docker0`.
  After that, a plain `docker run` failed with "Device does not exist"; the
  apps' compose networks were unaffected. Prefer `docker load` from tars on
  tank. A vanished `docker0` is recreated from Docker's bridge record
  (172.16.0.1/24, fdd0::1/64, MTU 1500) and made permanent by a Docker restart.
- **Never make a ZFS clone inside ssd4 or ssd5**: the recursive snapshot task picks
  it up and replicates it in full (it happened, 2026-10-23). Measurement scratch goes
  on tank (`/mnt/tank/scratch-*`), which is redundant and not replicated.
- **The node key**: an offline copy (§4). The SHARDs on tank are re-creatable from the
  corpora; the manifests are re-creatable only at great cost (days of CPU), so the
  replication matters.

## 11. Logs

- **Containers**: `docker logs ix-louise-rag-worker-1` / `ix-louise-rag-web-1`; every
  line names its collection. A deploy recreates them, but the script saves the old
  logs to `/root/louise-logs/`.
- **LocalAI**: `docker logs ix-localai-localai-1`. It logs HTTP status, not causes;
  a refused call's reason is in the response body only.
- **Scripts**: `/root/louise-scheduled/*.log`, `/root/wikipedia-v8/build-night.log`,
  each campaign's `/root/*.log`.
- **The answer stream**: the web logs each Ask answer's end. `query_log` in each
  manifest records every search with its timings (`t_fts`, `t_dense`, `t_rerank`, …).

## 12. Measuring (summary of docs/notes/measuring.md)

- **Measure the deployed thing**: the deployed image or a mounted tree, the deployed env.
- **A harness that cuts records** uses the parse pool, so it runs as a FILE under
  `if __name__ == "__main__":` with `-e PYTHONPATH=/srv`, never from stdin. From
  stdin, the spawned children find no main file and the pool silently goes serial.
  Search-only harnesses may come on stdin.
- **Profiling**: `pyspy:local` from the host (`--pid=host --cap-add SYS_PTRACE`), as
  `py-spy dump` or `record --idle` (blocked threads) or `record --gil` (who holds the
  GIL). `docker top <c> -eo pid,args` needs the `pid` column.
- **Wikipedia**: normalise by chunks, and say what else ran (scheduling-log rules).

## 13. Common failures

| symptom | cause | what to do |
|---|---|---|
| a build does not exit after its stop (Python 3.12) | the pool lost its children (CPython gh-115634), exit joins forever | fixed in c3dcb4c; `wikipedia-build.sh stop` SIGKILLs after 15 min, nothing lost |
| a build at N children runs at one core | the stream waited on its oldest part (fixed 21da0e3) | profile with `--gil`; check `build-children.log` |
| rerank answers 500 at night; searches keep the fused order | the card shared with corpus embedding | 50030dc: priority + one retry; the reason now carries LocalAI's message |
| a model vanishes mid-work, or VRAM full | WatchDog eviction above 0.95; xe overcommit spills to host RAM | check `/system` and `/sys/kernel/debug/dri/0/vram0_mm`; unload idle models |
| after a reboot: governor or encoder fails, wrong card | DRM card numbers swapped | `ls -l /sys/class/drm/card*/device`; rebind by PCI address |
| `hold vectors show` reads covered far below what is held | stale `documents.chunks` (fixed by a targeted re-index), or the possession cache race (fixed f386934/5863f81: now no figure) | re-run once; `tools/measure/chunks_drift.py`, `coverage_explain.py` |
| replication FAILED or huge | a clone or a big new dataset in ssd4/ssd5 | abort the job, remove the clone (the operator's yes), confirm FINISHED |
| a timed job never ran | the client machine restarted (session timers die with it) | schedule node-side: cron, or a sleeper with `in-window.sh` |
| mounts land at `/mnt/mnt/…` | TrueNAS altroot on a created dataset | set the mountpoint explicitly |
| `pkill -f <pattern>` killed your own ssh session | the pattern matched the ssh command line | `docker stop/kill` by name, or a script file |

## 14. Open node-side items (2026-10-25)

Kept in `docs/notes/STATUS.md`; the list at the time of writing:

1. **wikidata, Monday 2026-10-26**: re-create (parser 2, sliced by family, map
   sha256:78399d60… approved), then discovery → text index → records build →
   snapshot → hold check. The pack is upgraded to v3 already.
2. **gutenberg**: the targeted re-index of the records with stale `documents.chunks`
   (`chunks_drift --all --ids-out` → `dev reindex --ids`). Then verify that the 127
   parts read fully covered.
3. **The rerank measurement (AFTER)**: the night of 2026-10-25 under 50030dc/888a9be.
   Read the per-call 500 rate, the bodies, per-query misses, the clock and the
   corpus slow-down. The heading-weight verdict (k = 2?) waits for those 117 queries.
4. **The next deploy**: 68dcde3 (boost removed) + 3fe8cb0 (05 §5.2 option A) +
   c14af77 (`--filter keys=`), and the parse-pool fixes (c3dcb4c, 7adde8a) for the
   worker. Afterwards, the TREC `none` arm must reproduce NDCG 0.3143.
5. **wikipedia-v8 build**: ~47 M records left on 2026-10-25 15:30, ~570 rec/s on 12
   cores. Then snapshot, hold check, the vector proof (wikipedia-qids.md §3, step 7).
6. **The first weekday stop** (Mon 06:00): time stop → exit and log it.
7. **Secrets**: move `ADMIN_TOKEN` from an env value to a file path (invariant 8);
   record where the node key's offline copy is.
8. **The dateless-record fix**: gutenberg RDF re-fetch, pubmed MedlineDate (counts in
   STATUS, 2026-10-25).
9. **Scratch on tank to delete when done**: `/mnt/tank/scratch-fts/k1,k2,k3` (30 GB
   each), `/mnt/tank/scratch-ab`, `/mnt/tank/scratch-trecpm`. Also the 99 GB
   version-1 wikidata pack beside the dump, once Monday's records build ends (the
   operator's yes, conditional).
