#!/usr/bin/env bash
# Claude (cloud) -> AutoPips on the VPS: run a PowerShell script there and print the result.
# Needs: AutoPips Settings "Allow remote shell" ON + cloud sync working.
# Usage: tools/vps.sh 'Get-Process terminal64' [timeout_s] [upload_path ...]
#        echo 'script' | tools/vps.sh - [timeout_s]
# Env: LOGS=/path/to/fx-bot-logs clone (default /home/claude/fx-bot-logs), WAIT=max seconds to wait (default timeout+120)
set -euo pipefail
LOGS=${LOGS:-/home/claude/fx-bot-logs}
REPO=${REPO:-Cortexai88/fx-bot-logs}
script=$1; shift || true
[ "$script" = "-" ] && script=$(cat)
timeout=${1:-120}; shift || true
id="c$(date +%s)$RANDOM"
cd "$LOGS"
git pull -q --rebase origin main
mkdir -p shell
python3 - "$id" "$timeout" "$script" "$@" > shell/cmd.json <<'PY'
import json, sys, time
id_, to, script, *up = sys.argv[1:]
print(json.dumps({"id": id_, "ts": int(time.time() * 1000), "script": script, "timeout": int(to), "upload": up}))
PY
git add shell/cmd.json
git commit -q -m "shell $id"
for i in 1 2 3 4; do git push -q origin HEAD:main && break || { sleep $((i*2)); git pull -q --rebase origin main; }; done
echo "sent $id, waiting..." >&2
wait=${WAIT:-$((timeout + 120))}
t0=$(date +%s)
while :; do
  if out=$(gh api "repos/$REPO/contents/shell/$id.txt" -H "Accept: application/vnd.github.raw" 2>/dev/null); then
    echo "$out"; exit 0
  fi
  if [ $(( $(date +%s) - t0 )) -gt "$wait" ]; then
    echo "no result after ${wait}s. Check status.json 'shell' (allowed? app running? sync ON?)" >&2
    gh api "repos/$REPO/contents/status.json" -H "Accept: application/vnd.github.raw" 2>/dev/null \
      | python3 -c 'import json,sys; d=json.load(sys.stdin); print("status:", d.get("updated"), d.get("version"), d.get("shell"))' >&2 || true
    exit 1
  fi
  sleep 10
done
