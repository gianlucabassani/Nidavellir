#!/usr/bin/env bash
# Research supervisor: re-run one BYO research agent on one campaign directory in
# bounded cycles, re-reading the campaign's BRIEF.md at the start of every cycle.
#
#   NV_RESEARCH_AGENT='<agent command>' scripts/research-supervisor.sh <campaign-dir> [hours]
#
# The agent command is word-split (no quoting inside it); the prompt is passed as its
# last argument: the current BRIEF.md followed by NV_RESEARCH_SUFFIX (or the default
# below). Agent output goes to <dir>/run.log; cycle markers go to <dir>/log.md.
#
# Control files in the campaign directory (create with `touch`):
#   APPLY_NOW  end the running cycle now; the next one starts with the current brief.
#   STOP       finish after the running cycle (the file is left in place).
#
# Each cycle marker records the brief's digest and modification time, so the log shows
# which brief a cycle ran with. A brief edited mid-cycle is noted once in log.md with the
# time the next cycle is expected to pick it up.
#
# Environment:
#   NV_RESEARCH_AGENT     agent command (required)
#   NV_RESEARCH_SUFFIX    text appended to the brief (default: the standing rules below)
#   NV_RESEARCH_ENV_FILE  file sourced (and exported) before the first cycle, e.g. a .env
#   NV_CYCLE_SECONDS      per-cycle limit (default: hours * 3600)
#   NV_TOTAL_SECONDS      supervisor lifetime (default: hours * 3600)
#   NV_CYCLE_PAUSE        seconds between cycles (default 60)
#   NV_POLL_SECONDS       how often a running cycle checks the control files (default 15)
set -uo pipefail

DIR=${1:?usage: research-supervisor.sh <campaign-dir> [hours]}
HOURS=${2:-3}
AGENT_CMD=${NV_RESEARCH_AGENT:?set NV_RESEARCH_AGENT to the agent command}
CYCLE_SECONDS=${NV_CYCLE_SECONDS:-$((HOURS * 3600))}
TOTAL_SECONDS=${NV_TOTAL_SECONDS:-$((HOURS * 3600))}
PAUSE=${NV_CYCLE_PAUSE:-60}
POLL=${NV_POLL_SECONDS:-15}
DEFAULT_SUFFIX="Work in this directory. Start from hypotheses.md and the last 60 lines of log.md; never read run.log (megabytes of
your own past output). If the brief names an arena, call the digest tool for it first. Append new hypotheses before
testing them.
Do not contact any host outside the local arena. Stop this run when you have a confirmed finding or the
hypothesis class is exhausted."
SUFFIX=${NV_RESEARCH_SUFFIX:-$DEFAULT_SUFFIX}

cd "$DIR" || { echo "campaign directory not found: $DIR" >&2; exit 2; }
[[ -f BRIEF.md ]] || { echo "no BRIEF.md in $DIR" >&2; exit 2; }
mkdir -p findings

# One supervisor per campaign: two would interleave cycles in the same log.
exec 9>>.supervisor.lock
if command -v flock >/dev/null 2>&1 && ! flock -n 9; then
    echo "another supervisor holds $DIR/.supervisor.lock" >&2
    exit 3
fi

if [[ -n ${NV_RESEARCH_ENV_FILE:-} ]]; then
    set -a
    # shellcheck disable=SC1090
    . "$NV_RESEARCH_ENV_FILE"
    set +a
fi

read -ra AGENT <<<"$AGENT_CMD"

now() { date -Is; }
brief_digest() { sha256sum BRIEF.md | cut -c1-12; }
brief_mtime() { date -Is -r BRIEF.md; }
note() { printf '%s\n' "$*" >>log.md; }

END=$(($(date +%s) + TOTAL_SECONDS))
i=0
while (($(date +%s) < END)); do
    if [[ -e STOP ]]; then
        note "=== supervisor stopping at $(now): STOP present ==="
        break
    fi
    i=$((i + 1))
    digest=$(brief_digest)
    started=$(date +%s)
    note ""
    note "=== cycle $i start $(now) brief=$digest (modified $(brief_mtime)) ==="
    prompt="$(cat BRIEF.md)

$SUFFIX"
    timeout --kill-after=30 "$CYCLE_SECONDS" "${AGENT[@]}" "$prompt" >>run.log 2>&1 &
    pid=$!
    reason="exit"
    noticed=""
    while kill -0 "$pid" 2>/dev/null; do
        sleep "$POLL" &
        wait $! 2>/dev/null
        kill -0 "$pid" 2>/dev/null || break
        if [[ -e APPLY_NOW ]]; then
            rm -f APPLY_NOW
            reason=apply-now
            note "--- apply-now at $(now): ending cycle $i to pick up brief=$(brief_digest) ---"
            kill -TERM "$pid" 2>/dev/null
            break
        fi
        current=$(brief_digest)
        if [[ $current != "$digest" && $current != "$noticed" ]]; then
            noticed=$current
            pickup=$(date -Is -d "@$((started + CYCLE_SECONDS + PAUSE))")
            note "--- brief changed at $(now) (brief=$current); applies at the next cycle, at the latest $pickup; touch APPLY_NOW to apply now ---"
        fi
    done
    wait "$pid"
    rc=$?
    if [[ $reason == exit && $rc -eq 124 ]]; then
        reason=timeout
    fi
    note "=== cycle $i end $(now) rc=$rc reason=$reason ==="
    if (($(date +%s) + PAUSE >= END)) || [[ -e STOP ]]; then
        continue
    fi
    note "--- next cycle at $(date -Is -d "@$(($(date +%s) + PAUSE))") ---"
    sleep "$PAUSE"
done
note ""
note "=== supervisor finished $(now) ==="
