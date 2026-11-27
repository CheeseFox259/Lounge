#!/usr/bin/env bash
set -euo pipefail
lounge_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
if (( $# > 0 )); then
    exec python3 -B "$lounge_root/tools/check-home.py" "$lounge_root" "$@"
fi
python3 -B "$lounge_root/tools/check-home.py" "$lounge_root"
agy plugin validate --strict "$lounge_root/harnesses/antigravity"
zsh -n "$lounge_root/harnesses/antigravity/lounge.sh"
zsh -n "$lounge_root/harnesses/codex/lounge.sh"
bash -n "$lounge_root/harnesses/codex/lounge.sh"
printf 'OK: Antigravity plugin and Harness launchers\n'
