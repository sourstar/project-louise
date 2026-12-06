#!/bin/bash
# deploy/engine-swap/undo.sh — A STOP IS A ROLLBACK (München, 2026-12-05).
#
# The engine-qwen4 swap pass (pass-host.sh's structure, `trap finish EXIT`)
# was stopped by the operator with `systemctl stop` at 11:54Z and did NOT
# roll back: the VeGa package stayed live on the new engine, gutenberg
# paused, the web stopped, until München put them back by hand. bash does
# run an EXIT trap on SIGTERM; what it does not do is protect the rollback
# from what comes next: `set -e` ends the trap at its first failing command
# (a command the stop itself interrupted), a second signal cuts it, and
# systemd SIGKILLs whatever is left of the unit at TimeoutStopSec (90 s by
# default), leaving nothing behind that knows what was changed.
#
# So the rollback is an UNDO JOURNAL, the standard compensating-action
# pattern: before (or as) a pass changes something, it writes the command
# that puts it back; the journal is replayed newest first, whatever ended
# the pass, and a step is struck off only once it has run. It is replayed
#   - by the pass itself on any exit it did not `undo_commit` — a failure,
#     TERM, INT or HUP (a second stop is ignored while it runs);
#   - by systemd after the pass, however it ended, SIGKILL included
#     (`ExecStopPost=`, which systemd runs once the unit's processes are
#     gone): `deploy/engine-swap/undo.sh --replay <dir>`.
#
# In a pass (each undo line is a SELF-CONTAINED shell command, run with
# `bash -c` — in the pass or after it — and IDEMPOTENT: a replay cut by a
# SIGKILL runs its interrupted step again):
#
#   source deploy/engine-swap/undo.sh
#   undo_init /mnt/…/state/engine-swap      # exit 2 if an earlier swap there was never undone
#   cp -a "$PKG" "$BAK"; undo_push "rm -rf '$PKG' && cp -a '$BAK' '$PKG'"
#   # Ask on hold, never the web stopped (operator, 2026-12-06: TrueNAS read the app
#   # "crashed" while the web was stopped; app/ask_hold.py): questions wait, pages stay up
#   # (`louise` is not on the web container's PATH: `python -m app.louise`)
#   docker exec ix-louise-rag-web-1 python -m app.louise node ask-hold --minutes 90 --why "the node is measuring an engine"
#   undo_push "docker exec ix-louise-rag-web-1 python -m app.louise node ask-hold --off"
#   for m in $(python3 deploy/engine-swap/gates.py list --config … --before … --after …); do
#     undo_run docker exec ix-louise-rag-worker-1 python -m app.louise hold embedder check "$m"   # ONCE PER EMBEDDER
#   done                                     # a stop reaches the running gate at once
#   undo_commit                              # the swap is kept: nothing to undo
#
# Started as a unit whose stop leaves the pass time to roll back, and whose
# end replays what is left (KillMode=mixed: the stop's SIGTERM goes to the
# pass only, which forwards it to its running child, so that child ends its
# unit — 07 §7.7 — before the rollback):
#
#   systemd-run --unit=munchen-qwen4-run -p KillMode=mixed -p TimeoutStopSec=30min \
#     -p ExecStopPost="/…/deploy/engine-swap/undo.sh --replay /…/state/engine-swap" \
#     /…/pass-qwen4.sh
#
# Status: 143 / 130 / 129 after TERM / INT / HUP rolled back; the pass's own
# code after a failure rolled back; 1 when a rollback step failed (the step
# stays in the journal, the next `undo_init` refuses until it is replayed);
# 2 when `undo_init` finds a journal not yet undone.

_UNDO_DIR=""
_UNDO_CHILD=""
_UNDO_TRIED=0
_UNDO_FAILED=0

_undo_log() { printf '%s\n' "$_UNDO_DIR/undo.log"; }

undo_init() {
    _UNDO_DIR=${1:?undo_init: a state directory}
    mkdir -p "$_UNDO_DIR"
    local log
    log=$(_undo_log)
    if [[ -s $log ]]; then
        echo "undo: an earlier swap in $_UNDO_DIR was not undone ($(wc -l <"$log") step(s) left):" \
             "run deploy/engine-swap/undo.sh --replay $_UNDO_DIR first" >&2
        exit 2
    fi
    : >"$log"
    trap '_undo_stop TERM 143' TERM
    trap '_undo_stop INT 130' INT
    trap '_undo_stop HUP 129' HUP
    trap '_undo_exit' EXIT
}

undo_push() {
    local log
    log=$(_undo_log)
    printf '%s\n' "${1:?undo_push: a command}" >>"$log"
    sync "$log" 2>/dev/null || true
}

undo_commit() {
    rm -f "$(_undo_log)"
}

# A child a stop reaches at once: bash runs a trap only between commands, so
# a foreground child would keep the rollback waiting until it ended by
# itself (a 505 s gate). In the background, `wait` returns on the signal.
undo_run() {
    "$@" &
    _UNDO_CHILD=$!
    local rc=0
    wait "$_UNDO_CHILD" || rc=$?
    _UNDO_CHILD=""
    return "$rc"
}

# Newest first; a step that ran is struck off (lines before it keep their
# numbers), one that failed stays and the rest still run. 0 when nothing is
# left, 1 otherwise.
undo_replay() {
    local log n i line
    log=$(_undo_log)
    [[ -f $log ]] || return 0
    n=$(wc -l <"$log")
    for ((i = n; i >= 1; i--)); do
        line=$(sed -n "${i}p" "$log")
        if [[ -z $line ]]; then
            sed -i "${i}d" "$log"
            continue
        fi
        echo "undo: $line" >&2
        if bash -c "$line"; then
            sed -i "${i}d" "$log"
        else
            echo "undo: FAILED (exit $?), kept for the next replay: $line" >&2
        fi
    done
    if [[ -s $log ]]; then
        return 1
    fi
    rm -f "$log"
    return 0
}

_undo_finish() {
    set +e
    [[ $_UNDO_TRIED == 1 ]] && return 0
    _UNDO_TRIED=1
    [[ -n $_UNDO_DIR && -f $(_undo_log) ]] || return 0
    if undo_replay; then
        echo "undo: rolled back" >&2
    else
        _UNDO_FAILED=1
        echo "undo: ROLLBACK INCOMPLETE — $(wc -l <"$(_undo_log)") step(s) left in $(_undo_log);" \
             "deploy/engine-swap/undo.sh --replay $_UNDO_DIR" >&2
    fi
}

_undo_stop() {
    set +e
    trap '' TERM INT HUP                        # a second stop does not cut the rollback
    echo "undo: $1 — a stop is a rollback" >&2
    if [[ -n $_UNDO_CHILD ]] && kill -0 "$_UNDO_CHILD" 2>/dev/null; then
        kill -TERM "$_UNDO_CHILD" 2>/dev/null
        wait "$_UNDO_CHILD" 2>/dev/null         # it ends its unit (07 §7.7)
    fi
    _undo_finish
    [[ $_UNDO_FAILED == 1 ]] && exit 1
    exit "$2"
}

_undo_exit() {
    local rc=$?
    set +e
    trap '' TERM INT HUP
    _undo_finish
    [[ $_UNDO_FAILED == 1 ]] && exit 1
    exit "$rc"
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    if [[ ${1:-} != --replay || -z ${2:-} ]]; then
        echo "usage: $0 --replay <state directory>   (or source it in a swap pass)" >&2
        exit 2
    fi
    _UNDO_DIR=$2
    if [[ ! -f $(_undo_log) ]]; then
        echo "undo: nothing to undo in $_UNDO_DIR"
        exit 0
    fi
    if undo_replay; then
        echo "undo: rolled back"
        exit 0
    fi
    echo "undo: ROLLBACK INCOMPLETE — $(wc -l <"$(_undo_log)") step(s) left in $(_undo_log)" >&2
    exit 1
fi
