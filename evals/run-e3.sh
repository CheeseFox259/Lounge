#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

echo "=== Agent Lounge E3 Offline Eval Suite ==="
node --test \
  evals/prototypes/lounge-eval-harness.mjs \
  evals/prototypes/envelope-and-receipts.mjs \
  evals/prototypes/bookshelf-and-skills.mjs \
  evals/prototypes/tool-contract-benchmark.mjs \
  evals/t1-t5-regressions.mjs
