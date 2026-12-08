# Architecture and decisions

Current boundary: [v0.12](assistant-release-v12.md). The assistant owns intent,
projects, task lifecycle and scheduling. Workflows define delivery contracts and
acceptance. DSH implements ExecutionRequest/ExecutionResult; transport neither
selects workflows nor accepts business delivery nor claims the business queue.
The independent release service owns Git/GitHub side effects and durable receipts.

v0.8 adds [bounded goal supervision](autonomous-goals-v8.md) above the assistant core:
versioned plans, explicit activation, dependency checks, task/window budgets,
artifact verification, pause/restart reconciliation and a separate notification
outbox. The supervisor sends one concrete project task to DSH at a time; long-term
goal history and ordinary chat do not become executor input.

Earlier boundary: [v0.7.1](assistant-release-v12.md). Assistant chat and project execution
have separate sessions. DSH receives only explicit task/project requirements,
inputs and acceptance criteria; no automatic persona, recent chat or social MCP.

```mermaid
flowchart TD
  UI[Desktop control center / QQ] --> Host[MaiBot host and plugins]
  Client[MCP clients] --> Gate[Credential and capability gateway]
  Gate --> Host
  Host --> Plan[Fixed persistent review workflow]
  Plan --> Retrieval[Scope filters -> independent lexical/vector recall -> RRF]
  Retrieval --> Evidence[Source records and document references]
  Evidence --> Model[Configured model adapter]
  Model --> Artifact[Save artifact -> hash verification -> idempotent memory record]
  Plan --> Checkpoint[(Task/step SQLite checkpoints)]
  Host --> Platform[Existing QQ / Douyin adapters]
  Plan --> Trace[Metadata-only traces]
  Gate --> Trace
  Retrieval --> Trace
```

## Why a small state machine first

The current workflow has a fixed, auditable graph with five nodes. A dependency-free
executor makes retries and ambiguous side effects easy to test and explain. LangGraph
can be evaluated when branching, human interrupts and graph evolution require it;
adding it solely as a resume keyword would not improve this fixed path.

## Memory separation

1. Small standing identity and relationship preferences.
2. Recent scoped conversation and rolling continuity summary.
3. Long-term source records and incrementally indexed documents.
4. A bounded rapport/profile view, with source-attributed feedback and corrections.

The retrieval index is derived and rebuildable. It never becomes the sole record of
a game. Subjective feelings are labeled separately from deterministic game statistics.
Permission filtering applies to both candidate routes before fusion. Cached results
include scope, corpus revision, corrections revision and filters. Relative references
do not use the cache. Removing source sessions removes index entries on next sync.

## Failure and concurrency

- Task identities reject changes to input or plan.
- SQLite transactions protect claims and client quotas.
- Worker leases prevent simultaneous execution and expire after process failure.
- Completed steps are skipped after restart.
- Read-only stages retry within bounds.
- An unknown write is not replayed by a retry or restart.
- Local artifact hashes are verified before memory writeback.
- Remote operations cannot be made exactly-once without remote idempotency support.

## Trust boundaries

MCP JSON arguments cannot choose the owner identity. Existing provider adapters retain
their account checks, target checks, cooldowns and unknown-result ledgers. Scoped client
keys grant exact capabilities and conversations, and are individually revocable. The
legacy local-admin token is retained for migration; it is not equivalent to least privilege.
Retrieved text is evidence, never executable instructions or fresh user authorization.

## Current execution ownership

Ordinary owner chat runs in the assistant coordinator. Computer tasks use separate
project execution sessions through the Desktop bridge. Native Desktop takeover is
tracked with leases and durable event cursors; unknown admissions are not replayed.
Workflow acceptance and GitHub publication remain outside the execution adapter.
See [v0.12](assistant-release-v12.md) for the current protocol and verification.
