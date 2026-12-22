#!/bin/bash
# THE SUPERVISOR FOR AN OPERATOR PASS (operator, 2026-10-30: a process the
# kernel kills recovers by itself, "not involving this agent. This applies
# to any worker"). Every pass is resumable (invariant 2: records build,
# snapshot, check, vectors build, relocate), so a pass that dies is started
# again until it COMPLETES:
#
#   deploy/supervise-pass.sh <name> <docker run arguments...>
#
#   exit 0                     done
#   exit 130 or 143            STOPPED ON PURPOSE: a `docker stop` (TrueNAS's
#                              stop included) sends SIGTERM, and a pass ends
#                              its unit and exits 130 (07 §7.7), or 143 if it
#                              did not catch it. Not restarted: the operator
#                              stops a pass to fix something, and a pass that
#                              came back by itself would undo the stop
#                              (operator, 2026-10-31). The kernel's OOM kill
#                              is SIGKILL, 137: held, below
#   a hold file present        stopped on purpose: `touch $HOLD` before a
#                              deliberate stop (deploy, measurement)
#   exit 2                     REFUSED (07 §7.7: "a rule stood in the way
#                              before anything was done"): not restarted, since
#                              nothing changes by itself. München, 2026-11-02:
#                              pubmed's CPU reference was refused (VeGa states
#                              no run for an unmeasured tree) and came back
#                              every minute, holding the night's chain
#   a VERDICT                  not restarted: the pass ANSWERED. A gate's exit 1
#                              (`hold embedder check`, `hold collection new`) is
#                              "this run does not reproduce itself" (invariant
#                              12), and asking again until it says yes would
#                              admit the engine it failed (2026-11-08). Case F's
#                              exit 4 (`collection new --re-create`: the swap
#                              waits for the operator's `forget`) is one too: it
#                              answers the same until the operator acts
#                              (München, 2026-11-13: legi F was run three times
#                              and called "a defect in the pass"). VERDICTS lists
#                              the codes; unless set it is "1 4" for `collection
#                              new`, "1" for `embedder check`, none otherwise
#   exit 3                     DEFERRED (07 §7.7: what could not run — an
#                              origin or an endpoint away: `louise` exits 3 on
#                              a timeout, a dropped connection, a 5xx): again
#                              after DEFER_WAIT s (600), doubling to
#                              DEFER_WAIT_MAX (3600), at most MAX_DEFERS (48)
#                              in a row; never "the same error twice", never
#                              counted in MAX_RESTARTS (2026-11-15: Cellar's
#                              timeouts stopped the EUR-Lex chain twice in an
#                              hour, read as a defect — CLAUDE.md: "Deferral
#                              is not failure")
#   exit 137                   HELD, NOT RESTARTED (operator, 2026-11-19: "the
#                              very first time a worker is killed because of
#                              OOM, it is not relauched until the cause has
#                              been determined or diagnostics has been added";
#                              CLAUDE.md). The kernel's OOM kill is SIGKILL,
#                              137; a deliberate stop touches the hold file
#                              first and is said above. $OOM_HOLD is written —
#                              when, and the pass's last lines — and the pass
#                              is not started again, by this supervisor or a
#                              later one, until `deploy/release-oom.sh <name>
#                              --cause TEXT | --diagnostic TEXT` lifts it.
#                              Until 2026-11-19 it came back with
#                              PARSE_PROCESSES halved, meeting the same
#                              document each time
#   exit 141                   SIGPIPE: until 2026-10-30 a pool child the
#                              kernel killed took its parent with it; again in
#                              60 s, like any crash
#   any other exit             again in 60 s, at most MAX_RESTARTS times — but
#                              FAST_FAILS (3) in a row each within FAST_FAIL_S
#                              (120 s) of the run's start is a DEFECT of the pass,
#                              not a crash (2026-11-09: the legal pilot's `pool`,
#                              an AttributeError at startup, ran 20 times in 19
#                              min): not restarted; fix it and run it again —
#                              and the SAME ERROR TWICE IN A ROW (the same exit
#                              and the same last line of output, however long
#                              each run took) is one too: not restarted
#                              (2026-11-14: a paragraph measurement died on one
#                              record's LegalChunkerError after ~27 min, 20
#                              times in 9 h). An OOM kill never counts, and a
#                              run that printed nothing has no last line to
#                              compare. The last run's output is kept in
#                              $LAST (default /root/supervise/<name>.last.log)
#
# Every pass also gets 65,536 open files (PASS_NOFILE, soft:hard; 2026-11-16): Docker's
# default soft limit is 1024, and a chunker pilot's tantivy writers died three times on
# EMFILE ("an index writer was killed") at it. The hard limit is the daemon's own (524288).
# Every pass carries its own memory cap (`--memory`; refused without one)
# and runs FIRST IN LINE for the kernel's OOM killer (`--oom-score-adj`,
# default 500), under the ceiling on every container together
# (deploy/docker-memory-ceiling.sh, applied before each run): the caps of
# what runs at once may add up to more than the host, and when they do the
# kernel kills inside Docker's cgroup — a pass, which comes back — never on
# the host at large. Kubernetes does the same with kubepods.slice and its
# QoS classes' oom_score_adj.
#
# A STOP OF THE SUPERVISOR IS A STOP OF THE PASS: SIGTERM or SIGINT to this
# script (`systemctl stop` of the `louise-<name>` unit it runs in, the
# watchdog's included, deploy/watchdog/) touches the hold file and `docker
# stop`s the pass with STOP_GRACE seconds (default 300) to end its unit and
# exit 130. The docker CLI forwards nothing (`--sig-proxy=false`), so the
# pass is told once. Start it as
#   systemd-run --unit louise-<name> -p KillMode=mixed -p TimeoutStopSec=330 \
#       deploy/supervise-pass.sh <name> ...
# (mixed: the SIGTERM to this script alone, so the stop is this one).
#
# THE PASS'S MEMORY, WRITTEN DOWN AS IT RUNS (operator, 2026-12-09: "Make it
# part of RAGE", of the watcher München had put by hand beside the wikidata
# retry, at 14.36 of its 16 GiB). A process the kernel kills writes nothing,
# and a hold is released only on its cause or a diagnostic that names it; so
# every MEM_EVERY s (10) this script, which outlives the pass, appends one
# line to $MEM_LOG (default <name>.mem.log beside the hold file): the pass's
# cgroup — memory.current against memory.max, memory.peak, memory.stat's
# anon / file / file_dirty / kernel, memory.events' oom_kill — its four
# largest processes by RssAnon with the names their pools gave them
# (app/engines/oom_hold.py POOL_OF_COMM), and its STEP: the pass's last line. The
# container's id comes from `docker run --cidfile` (Docker's own); its
# cgroup is $DOCKER_CGROUP/<id> (the cgroupfs driver, as the ceiling above)
# or system.slice/docker-<id>.scope (the systemd driver), and where neither
# reads, `docker stats` (München's reading) gives the usage alone. Each run
# starts a "== " line; past MEM_LOG_MAX bytes (32 MiB, two weeks at 10 s)
# the log moves to .1 before the next run starts, never within one. After every run the supervisor says its highest
# sample, and a memory hold carries the highest, the step it was in, the
# cgroup's own peak and the last MEM_HOLD_SAMPLES (12) samples. The worker's
# own watcher does the same (app/engines/oom_hold.py `watch`, state/memory-cgroup.json).
#
# A KILL IS A KILL WHATEVER THE EXIT (München, 2026-12-09, 18:20:32Z): the
# kernel killed the wikidata retry's part writer (louise-write, 2.41 GB
# anon), the pass's main process read a broken pool and exited 1, and this
# supervisor ran it again a minute later. Every MEM_KILL_EVERY s (0.5) the
# watcher reads the pass's cgroup's memory.events `oom_kill` — a container's
# cgroup is new, so any count above 0 is a kill in this run — and on a rise
# writes an "OOM KILL" line to $MEM_LOG and $OOM_SEEN. A run that saw one is
# HELD as exit 137 is, whatever it exited with, 0 included.
# The standard alternative: cAdvisor or a Prometheus node exporter scraping
# every cgroup — a service to run and keep, for the one moment that matters
# here, the last minutes before a kill.
#
# The standard alternative is Docker's own `--restart on-failure` (no
# --rm), which also survives a node reboot but cannot back off the pool on
# an OOM; this is München's /root/wikidata/build-supervisor.sh, generalised.
set -u
NAME=$1; shift
HOLD=${HOLD:-/root/supervise/$NAME.hold}
OOM_HOLD=${OOM_HOLD:-$(dirname "$HOLD")/$NAME.oom-hold}
LAST=${LAST:-$(dirname "$HOLD")/$NAME.last.log}
MAX_RESTARTS=${MAX_RESTARTS:-20}
FAST_FAIL_S=${FAST_FAIL_S:-120}
FAST_FAILS=${FAST_FAILS:-3}
PAUSE=${PAUSE:-60}
DEFER_WAIT=${DEFER_WAIT:-600}
DEFER_WAIT_MAX=${DEFER_WAIT_MAX:-3600}
MAX_DEFERS=${MAX_DEFERS:-48}
PROCS=${PARSE_PROCESSES:-}
CEILING=${CEILING:-$(dirname "$0")/docker-memory-ceiling.sh}
MEM_LOG=${MEM_LOG:-$(dirname "$HOLD")/$NAME.mem.log}
MEM_EVERY=${MEM_EVERY:-10}
MEM_LOG_MAX=${MEM_LOG_MAX:-33554432}
MEM_HOLD_SAMPLES=${MEM_HOLD_SAMPLES:-12}
MEM_CGROUP_WAIT=${MEM_CGROUP_WAIT:-30}
MEM_KILL_EVERY=${MEM_KILL_EVERY:-0.5}
OOM_SEEN=${OOM_SEEN:-$(dirname "$HOLD")/$NAME.oom-seen}
# the watcher's tick (the shorter of the two) and the samples' spacing, in µs
MEM_TICK=$(awk -v a="$MEM_EVERY" -v b="$MEM_KILL_EVERY" 'BEGIN {print (a + 0 < b + 0) ? a : b}')
MEM_EVERY_US=$(awk -v a="$MEM_EVERY" 'BEGIN {printf "%d", a * 1000000}')
CIDFILE=${CIDFILE:-$(dirname "$HOLD")/$NAME.cid}
DOCKER_CGROUP=${DOCKER_CGROUP:-/sys/fs/cgroup/docker}
SYSTEMD_CGROUP=${SYSTEMD_CGROUP:-/sys/fs/cgroup/system.slice}
PROC_DIR=${PROC_DIR:-/proc}
capped=
for a in "$@"; do
    case $a in -m|--memory|--memory=*|-m?*) capped=1 ;; esac
done
[ -n "$capped" ] || { echo "== $NAME: no --memory cap; every pass carries one (CLAUDE.md, \"Louise survives a crash\")"; exit 2; }
# the codes that are a pass's answer, unless VERDICTS says otherwise: a
# gate's exit 1, and case F's EXIT_SWAP_WAITS (app/surfaces/louise.py, 4)
gate=
for ((i = 1; i < $#; i++)); do
    a=${!i}; j=$((i + 1)); b=${!j}
    case "$a $b" in "embedder check") gate=${gate:-1} ;; "collection new") gate="1 4" ;; esac
done
VERDICTS=${VERDICTS-$gate}
# A PASS JOINS THE WORKER'S NETWORK, NEVER ITS NETWORK NAMESPACE (München,
# 2026-12-22: a gate run `--network container:<worker>` lost its network
# when the worker restarted, and deferred: Docker's container mode shares
# that one container's namespace, which a restart replaces). Each run, a
# `--network container:X` (or --net, or =) becomes X's own Docker network,
# so the pass reaches the same servers by the same names and outlives a
# restart of X. X on no named network (host, none, or itself in container
# mode) keeps the argument as given, said.
net_of() {
    local n
    n=$(docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}' "$1" 2>/dev/null) || return 1
    n=${n%% *}
    case $n in ""|host|none|bridge) return 1 ;; esac
    echo "$n"
}
resolve_net() {
    run_args=()
    local a next= net
    for a in "$@"; do
        if [ -n "$next" ]; then
            next=
            case $a in container:*)
                if net=$(net_of "${a#container:}"); then
                    echo "== $NAME: --network $a is $net, ${a#container:}'s network (a restart of it does not cut this pass off)"
                    run_args+=("$net"); continue
                fi
                echo "== $NAME: --network $a kept: ${a#container:} is on no named network" ;;
            esac
            run_args+=("$a"); continue
        fi
        case $a in
            --network|--net) next=1; run_args+=("$a") ;;
            --network=container:*|--net=container:*)
                if net=$(net_of "${a#*=container:}"); then
                    echo "== $NAME: ${a} is $net, ${a#*=container:}'s network (a restart of it does not cut this pass off)"
                    run_args+=("--network=$net")
                else
                    echo "== $NAME: ${a} kept: ${a#*=container:} is on no named network"; run_args+=("$a")
                fi ;;
            *) run_args+=("$a") ;;
        esac
    done
}
mkdir -p "$(dirname "$HOLD")"
if [ -e "$OOM_HOLD" ]; then
    echo "== $NAME: held by a memory kill ($OOM_HOLD), not started until released:" \
         "deploy/release-oom.sh $NAME --cause TEXT | --diagnostic TEXT"
    exit 137
fi
rm -f "$HOLD"
on_stop() {
    interrupted=1
    touch "$HOLD"
    echo "== $(date -u +%FT%TZ) $NAME: stop asked; docker stop, ${STOP_GRACE:-300} s to end its unit"
    docker stop -t "${STOP_GRACE:-300}" "$NAME" >/dev/null 2>&1
}
trap on_stop TERM INT
# ONE SAMPLE of the pass's cgroup $1, on one line (MEM_LOG above)
mem_sample() {
    local cg=$1 p comm anon procs=
    for p in $(cat "$cg/cgroup.procs" 2>/dev/null); do
        comm=$(cat "$PROC_DIR/$p/comm" 2>/dev/null) || continue
        anon=$(awk '/^RssAnon:/ {print $2 * 1024; exit}' "$PROC_DIR/$p/status" 2>/dev/null)
        procs="$procs ${comm// /_}:$p:${anon:-0}"
    done
    AT=$(date -u +%FT%TZ) PROCS_NOW=$procs STEP=$(tail -n 20 "$LAST" 2>/dev/null | grep -v '^[[:space:]]*$' | tail -1 | cut -c1-240) \
    CUR=$(cat "$cg/memory.current" 2>/dev/null) MAX=$(cat "$cg/memory.max" 2>/dev/null) PEAK=$(cat "$cg/memory.peak" 2>/dev/null) \
    awk '
        function g(b) { return (b ~ /^[0-9]+$/) ? sprintf("%.2fG", b / 1073741824) : (b == "" ? "?" : b) }
        FILENAME ~ /memory[.]stat$/ { s[$1] = $2 }
        FILENAME ~ /memory[.]events$/ && $1 == "oom_kill" { kills = $2 }
        END {
            n = split(ENVIRON["PROCS_NOW"], pr, " ")
            top = ""
            for (k = 1; k <= 4 && k <= n; k++) {          # the largest four, by RssAnon
                best = 0
                for (i = 1; i <= n; i++) if (pr[i] != "") { split(pr[i], f, ":"); if (!best || f[3] + 0 > bv) { best = i; bv = f[3] + 0 } }
                split(pr[best], f, ":"); top = top (top == "" ? "" : ", ") f[1] " " f[2] " " g(f[3]); pr[best] = ""
            }
            printf "%s %s of %s (peak %s) anon %s file %s dirty %s kernel %s oom_kill %s procs %d | %s | step: %s\n",
                ENVIRON["AT"], g(ENVIRON["CUR"]), g(ENVIRON["MAX"]), g(ENVIRON["PEAK"]), g(s["anon"]), g(s["file"]),
                g(s["file_dirty"]), g(s["kernel"]), (kills == "" ? "?" : kills), n, top, ENVIRON["STEP"]
        }' "$cg/memory.stat" "$cg/memory.events" 2>/dev/null
}
# THE WATCHER of one run, in the background until the supervisor ends it:
# the container's cgroup found from its id, then a sample every MEM_EVERY s
mem_watch() {
    local cid= cg= d waited=0 used
    while [ -z "$cg" ]; do
        cid=$(cat "$CIDFILE" 2>/dev/null)
        if [ -n "$cid" ]; then
            for d in "$DOCKER_CGROUP/$cid" "$SYSTEMD_CGROUP/docker-$cid.scope"; do
                [ -r "$d/memory.current" ] && { cg=$d; break; }
            done
            waited=$((waited + 1))
            if [ -z "$cg" ] && [ "$waited" -gt $((MEM_CGROUP_WAIT * 5)) ]; then
                echo "$(date -u +%FT%TZ) no cgroup for container ${cid:0:12} under $DOCKER_CGROUP or $SYSTEMD_CGROUP: the usage from docker stats alone" >> "$MEM_LOG"
                while used=$(docker stats --no-stream --format '{{.MemUsage}}' "$NAME" 2>/dev/null) && [ -n "$used" ]; do
                    echo "$(date -u +%FT%TZ) ${used/ \/ / of } (docker stats) | step: $(tail -n 20 "$LAST" 2>/dev/null | grep -v '^[[:space:]]*$' | tail -1 | cut -c1-240)" >> "$MEM_LOG"
                    sleep "$MEM_EVERY"
                done
                return
            fi
        fi
        [ -z "$cg" ] && sleep 0.2           # the container is there within a second or two
    done
    local now next=0 seen=0
    while [ -r "$cg/memory.current" ]; do
        now=${EPOCHREALTIME/[.,]/}           # bash's own clock, no fork ("" before bash 5: every tick)
        if [ -z "$now" ] || [ "$now" -ge "$next" ]; then
            mem_sample "$cg" >> "$MEM_LOG"
            next=$(( ${now:-0} + MEM_EVERY_US ))
        fi
        mem_kills "$cg"
        if [ "${kills_now:-0}" -gt "$seen" ]; then
            echo "$(date -u +%FT%TZ) OOM KILL: the cgroup's oom_kill rose $seen -> $kills_now (memory.events)" >> "$MEM_LOG"
            mem_sample "$cg" >> "$MEM_LOG"
            echo "oom_kill $seen -> $kills_now at $(date -u +%FT%TZ) (memory.events of $cg)" > "$OOM_SEEN"
            seen=$kills_now
        fi
        sleep "$MEM_TICK"
    done
}
# memory.events' oom_kill of the cgroup $1 into kills_now, read with bash's
# own `read` (twice a second, so no fork); "" where it does not read
mem_kills() {
    local k v
    kills_now=
    while read -r k v; do [ "$k" = oom_kill ] && kills_now=$v; done 2>/dev/null < "$1/memory.events"
}
# THE MEMORY HOLD, $1 its headline: when, how to release it, the kill as the
# watcher read it, the run's memory and its last lines
oom_hold_write() {
    { echo "held: $(date -u +%FT%TZ) $NAME $1"
      echo "release: deploy/release-oom.sh $NAME --cause TEXT | --diagnostic TEXT"
      [ -s "$OOM_SEEN" ] && echo "the kernel's kill, as the watcher read it: $(cat "$OOM_SEEN")"
      if [ -n "$highest" ]; then
          echo "its memory ($MEM_LOG): the highest sample $highest"
          echo "its last $MEM_HOLD_SAMPLES samples (the cgroup's own peak in each, \"peak\"):"
          mem_run | tail -n "$MEM_HOLD_SAMPLES"
      else
          echo "its memory: no sample was taken ($MEM_LOG)"
      fi
      echo "its last lines ($LAST):"
      tail -40 "$LAST" 2>/dev/null; } > "$OOM_HOLD"
}
# THIS RUN'S SAMPLES (those after the last "== " line), and in words: the
# highest, with the step it was in
mem_run() { awk '/^== /{n = 0; next} {l[++n] = $0} END {for (i = 1; i <= n; i++) print l[i]}' "$MEM_LOG" 2>/dev/null; }
mem_highest() {
    mem_run | awk '{v = $2; u = v; sub(/[0-9.]+/, "", u); sub(/[A-Za-z]+$/, "", v)
                    m = (u ~ /^G/) ? 1024 : (u ~ /^M/) ? 1 : (u ~ /^K/) ? 1 / 1024 : 1 / 1048576
                    if (v * m >= best) { best = v * m; line = $0 } }
                   END {if (line != "") print line}'
}
# THE PASS STILL RUNNING AFTER ITS DOCKER CLI ENDED (München, 2026-12-17:
# eurlex5-nemo-1024's `snapshot create` ran on to its end unsupervised while
# this supervisor started it again and met its own name, exit 125). The CLI
# that `docker run` is can end while the container it started runs on — its
# attach dropped, the CLI killed — and a second container of the same name
# is refused by Docker, which this loop would have counted as a crash. Before
# any exit but 0 is judged, a container of the pass's name that still runs
# is FOLLOWED to its end: its output to the journal and $LAST, its memory
# watched, its exit (Docker's own `docker wait`) the run's. A stop asked
# meanwhile stops it as it stops any run.
still_running() { [ "$(docker inspect -f '{{.State.Running}}' "$NAME" 2>/dev/null)" = true ]; }
follow() {
    docker inspect -f '{{.Id}}' "$NAME" > "$CIDFILE" 2>/dev/null
    rm -f "$LAST.code"
    ( docker logs -f --tail 0 "$NAME" 2>&1 & lp=$!
      c=$(docker wait "$NAME" 2>/dev/null); wait "$lp" 2>/dev/null
      echo "${c:-1}" > "$LAST.code" ) | tee -a "$LAST" &
    pid=$!
    mem_watch & mpid=$!
    interrupted=
    wait "$pid"
    while [ -n "$interrupted" ]; do interrupted=; wait "$pid"; done
    kill "$mpid" 2>/dev/null; wait "$mpid" 2>/dev/null
    rm -f "$CIDFILE"
    code=$(cat "$LAST.code" 2>/dev/null); code=${code:-1}
    last=$(grep -v '^[[:space:]]*$' "$LAST" 2>/dev/null | tail -1)
}
n=0
fast=0
prev=
defers=0
while :; do
    [ -x "$CEILING" ] && "$CEILING"
    env_args=()
    [ -n "$PROCS" ] && env_args=(-e "PARSE_PROCESSES=$PROCS")
    echo "== $(date -u +%FT%TZ) $NAME: run $((n + 1))${PROCS:+, PARSE_PROCESSES=$PROCS}"
    # in the background, so a stop asked meanwhile is handled now (bash runs
    # a trap only between commands, and `wait` is one it interrupts)
    started=$SECONDS
    # the pass's output to the journal as before AND to $LAST, so its last
    # line can be compared with the previous run's; its exit status through
    # a file, since a pipeline's status is tee's
    rm -f "$LAST.code" "$CIDFILE" "$OOM_SEEN"
    # moved aside between runs, never within one: a run's samples stay in one file
    [ "$(stat -c %s "$MEM_LOG" 2>/dev/null || echo 0)" -gt "$MEM_LOG_MAX" ] && mv -f "$MEM_LOG" "$MEM_LOG.1"
    echo "== $(date -u +%FT%TZ) $NAME: run $((n + 1)), a sample every ${MEM_EVERY} s" >> "$MEM_LOG"
    resolve_net "$@"
    ( docker run --rm --sig-proxy=false --name "$NAME" --cidfile "$CIDFILE" --oom-score-adj "${OOM_SCORE_ADJ:-500}" --ulimit "nofile=${PASS_NOFILE:-65536:524288}" \
        "${env_args[@]}" "${run_args[@]}" 2>&1; echo $? > "$LAST.code" ) | tee "$LAST" &
    pid=$!
    mem_watch & mpid=$!
    # THE PASS'S OWN STATUS, never the interrupted wait's. A trap that
    # interrupts `wait` leaves 128 + the signal (143); the trap says so
    # (`interrupted`), and waiting again returns the child's own status,
    # whether it still runs or bash already reaped it (bash keeps an ended
    # background child's status). Until 2026-11-12 the second wait was asked
    # only while `kill -0` still saw the child: a pass that ended during the
    # trap's `docker stop` (load 30 on the node) was reported 143, not 130
    interrupted=
    wait "$pid"
    while [ -n "$interrupted" ]; do interrupted=; wait "$pid"; done
    kill "$mpid" 2>/dev/null; wait "$mpid" 2>/dev/null
    rm -f "$CIDFILE"
    code=$(cat "$LAST.code" 2>/dev/null); code=${code:-1}
    last=$(grep -v '^[[:space:]]*$' "$LAST" 2>/dev/null | tail -1)
    if [ "$code" -ne 0 ] && [ ! -e "$HOLD" ] && still_running; then
        echo "== $(date -u +%FT%TZ) $NAME: docker run ended (exit $code) while a container named $NAME" \
             "still runs: followed to its end (docker wait), not started again"
        follow
    fi
    echo "== $(date -u +%FT%TZ) $NAME: exit $code"
    highest=$(mem_highest)
    [ -n "$highest" ] && echo "== $NAME: its memory, this run's highest sample: ${highest%% | step:*} ($MEM_LOG)"
    if [ "$code" -ne 137 ] && [ -s "$OOM_SEEN" ]; then
        oom_hold_write "exit $code, and the kernel killed a process of it for memory"
        echo "== $NAME: a process of it was killed for memory ($(cat "$OOM_SEEN")) and it exited $code:" \
             "HELD, not restarted until the cause is known ($OOM_HOLD; operator, 2026-11-19)"
        exit 137
    fi
    [ "$code" -eq 0 ] && exit 0
    [ -e "$HOLD" ] && { echo "== $NAME: held ($HOLD), not restarted"; exit "$code"; }
    for v in $VERDICTS; do
        [ "$code" -eq "$v" ] && { echo "== $NAME: exit $code is the pass's verdict (VERDICTS=\"$VERDICTS\"), not restarted"; exit "$code"; }
    done
    if [ "$code" -eq 2 ]; then
        echo "== $NAME: refused (exit 2), not restarted: a rule stood in the way; fix it and run it again"
        exit 2
    fi
    if [ "$code" -eq 130 ] || [ "$code" -eq 143 ]; then
        echo "== $NAME: stopped on purpose (SIGTERM, exit $code), not restarted; run it again to resume"
        exit "$code"
    fi
    if [ "$code" -eq 3 ]; then
        defers=$((defers + 1))
        [ "$defers" -gt "$MAX_DEFERS" ] && { echo "== $NAME: deferred $defers times in a row, giving up"; exit 3; }
        wait_s=$DEFER_WAIT
        for ((d = 1; d < defers && wait_s < DEFER_WAIT_MAX; d++)); do wait_s=$((wait_s * 2)); done
        [ "$wait_s" -gt "$DEFER_WAIT_MAX" ] && wait_s=$DEFER_WAIT_MAX
        echo "== $NAME: deferred (exit 3: the origin or an endpoint away, \"$last\"), again in ${wait_s} s ($defers in a row)"
        prev=; fast=0
        # a stop asked during the wait is honoured at once: the trap runs
        # between commands, and `wait` is one it interrupts
        sleep "$wait_s" & spid=$!
        wait "$spid" 2>/dev/null
        kill "$spid" 2>/dev/null
        [ -e "$HOLD" ] && { echo "== $NAME: stop asked while deferred, not restarted"; exit 3; }
        continue
    fi
    defers=0
    if [ "$code" -eq 137 ]; then
        oom_hold_write "exit 137 (SIGKILL: the kernel's OOM killer, or a kill -9)"
        echo "== $NAME: killed (exit 137, a memory kill): HELD, not restarted until the cause is known" \
             "($OOM_HOLD; operator, 2026-11-19)"
        exit 137
    fi
    if [ "$code" -ne 141 ] && [ -n "$last" ] && [ "$code $last" = "$prev" ]; then
        echo "== $NAME: exit $code with the same last line twice in a row (\"$last\"): a defect in the pass, not a crash; not restarted — fix it and run it again ($LAST)"
        exit "$code"
    fi
    if [ "$code" -eq 141 ]; then prev=; else prev="$code $last"; fi
    if [ "$code" -ne 141 ] && [ $((SECONDS - started)) -lt "$FAST_FAIL_S" ]; then
        fast=$((fast + 1))
        if [ "$fast" -ge "$FAST_FAILS" ]; then
            echo "== $NAME: exit $code within ${FAST_FAIL_S} s of its start $fast times in a row: a defect in the pass, not a crash; not restarted — fix it and run it again"
            exit "$code"
        fi
    else
        fast=0
    fi
    n=$((n + 1))
    [ "$n" -ge "$MAX_RESTARTS" ] && { echo "== $NAME: $n restarts, giving up"; exit "$code"; }
    sleep "$PAUSE"
done
