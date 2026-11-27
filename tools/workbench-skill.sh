#!/usr/bin/env bash
set -euo pipefail
lounge_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
exec python3 -B "$lounge_root/tools/skill_workbench.py" "$@"
