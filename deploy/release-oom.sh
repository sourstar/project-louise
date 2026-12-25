#!/bin/bash
# THE RELEASE OF A PASS HELD BY A MEMORY KILL (operator, 2026-11-19; CLAUDE.md,
# "An OOM kill is not relaunched until its cause is known"):
#
#   deploy/release-oom.sh <name> --cause TEXT        the cause determined (what it
#                                                    was processing, the measured peak)
#   deploy/release-oom.sh <name> --diagnostic TEXT   the diagnostic added that will
#                                                    name it the next time
#
# The hold supervise-pass.sh wrote ($OOM_HOLD, beside its hold file) is kept,
# with the release, in oom-holds.log in the same directory; the pass may then
# be started again. The worker's own hold is released by
# `louise node release-oom` (app/engines/oom_hold.py).
set -u
NAME=${1:?usage: release-oom.sh <name> --cause TEXT | --diagnostic TEXT}
KIND=${2:-}
TEXT=${3:-}
case "$KIND" in --cause|--diagnostic) ;; *) echo "release-oom: --cause TEXT or --diagnostic TEXT"; exit 2 ;; esac
[ -n "$TEXT" ] || { echo "release-oom: say it in words"; exit 2; }
HOLD=${HOLD:-/root/supervise/$NAME.hold}
OOM_HOLD=${OOM_HOLD:-$(dirname "$HOLD")/$NAME.oom-hold}
if [ ! -e "$OOM_HOLD" ]; then
    # THE WORKER'S UPDATE KEEPER holds a pass in the collection's update.json
    # (app/hold/update.py MEMORY_HOLD; 2026-12-10 04:08Z): lifted inside the
    # worker's container, which holds the collection's state
    WORKER=${WORKER_CONTAINER:-ix-louise-rag-worker-1}
    # THE WORKER'S FIGURES KEEPER holds its pass in figure-progress.json
    # (app/hold/figure_embed.py MEMORY_HOLD; 2026-12-24): asked when the update
    # pass holds nothing
    if command -v docker >/dev/null 2>&1 && docker inspect "$WORKER" >/dev/null 2>&1; then
        docker exec "$WORKER" python -m app.louise hold collection update "$NAME" \
            --release-oom "${KIND#--}" --text "$TEXT" && exit 0
        exec docker exec "$WORKER" python -m app.louise hold figures embed "$NAME" \
            --release-oom "${KIND#--}" --text "$TEXT"
    fi
    echo "release-oom: no memory hold for $NAME ($OOM_HOLD), and no worker container $WORKER to ask"
    exit 2
fi
LOG=$(dirname "$OOM_HOLD")/oom-holds.log
{ echo "== released $(date -u +%FT%TZ) $NAME ${KIND#--}: $TEXT"; cat "$OOM_HOLD"; } >> "$LOG"
rm -f "$OOM_HOLD"
echo "== $NAME released (${KIND#--}: $TEXT); its hold kept in $LOG"
