---
name: lounge-orchestrate
description: Coordinate multi-step or multi-repository work safely in Agent Lounge through human-approved dispatches and durable result forwarding.
---

# Lounge Orchestration Workflow

1. **Inspect before proposing**: Call `lounge_run_status` first to read bound repositories, approved scopes, roles, and active dispatches. Never guess missing scopes or invent repository IDs.
2. **Propose, never auto-execute**: Call `lounge_request_dispatch` with an exact `scope`, `project`, `role`, concrete `instructions`, and optional `retryOf`. Every dispatch waits for human confirmation in Lounge (`Ctrl+G` or CLI) per ADR-0004.
3. **Avoid busy-wait polling**: Finish your turn after proposing when awaiting approval or long execution; Lounge surfaces completion and failures automatically.
4. **Wait & read results accurately**: If `lounge_read_results` returns `status: "not_ready"`, the run is still `pending` or `running`—wait cleanly rather than treating it as missing. Forward recorded evidence (`result.id`) with `lounge_publish_result` using `result_id` and a stable `requestId`.
5. **Preserve independence**: Keep simple Q&A and small direct analysis in the main conversation without unnecessary dispatches.
