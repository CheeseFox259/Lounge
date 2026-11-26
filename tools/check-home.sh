#!/usr/bin/env bash
set -euo pipefail
lounge_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
python3 "$lounge_root/tools/check-home.py" "$lounge_root"
agy plugin validate --strict "$lounge_root/harnesses/antigravity"
zsh -n "$lounge_root/harnesses/antigravity/lounge.sh"
printf 'OK: Antigravity plugin and launcher\n'
