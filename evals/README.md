# Agent Lounge Evaluation Harness (`lounge-eval`)

> **Scope & Packaging Rule**: Everything under `evals/` is development/release validation tooling only. It MUST NOT be included in the Agent Lounge Product Manifest (`lounge/contracts.py` / `tools/build-product.py`).

## Four-Tier Architecture

| Tier | Trigger | Paid LLM Calls? | Location | Purpose |
|---|---|---|---|---|
| **Tier 0** | Every change / build gate | No (`E3`, ms) | [`t1-t5-regressions.mjs`](t1-t5-regressions.mjs) | License fail-closed guard, forbidden external CLI version gate scan, `evals/` Product exclusion, doc/skill consistency |
| **Tier 1** | Control-plane / runtime changes | No (`E3`, sec) | [`prototypes/lounge-eval-harness.mjs`](prototypes/lounge-eval-harness.mjs) & [`t1-t5-regressions.mjs`](t1-t5-regressions.mjs) | 16 mandatory scenario positive/negative invariants + T1–T5 control-plane boundary regressions + isolated SQLite/envelope prototypes |
| **Tier 2** | Skill / tool prompt ablation (`EV-MT-01..05`) | Yes (`E4`, MiniMax CN validated) | [`run-live-minimax.mjs`](run-live-minimax.mjs) | Sandboxed `$TMP_HOME` live coordinator, `askReadOnly`, redacted FTS5 tool calls, and compaction |
| **Tier 3** | Release candidate / Pi SDK bump (`pass^k >= 3`) | Yes (`E5`, MiniMax CN validated) | [`run-live-minimax.mjs`](run-live-minimax.mjs) | Full end-to-end daemon socket RPC + live model turn settlement + audit checks |

## Quick Run (`E3` Offline Verification & Live Smoke)

```bash
./evals/run-e3.sh
MINIMAX_CN_API_KEY=... node --test evals/run-live-minimax.mjs
```
