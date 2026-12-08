# Four-stage first iteration: evidence and limits

Recorded on 2026-12-06, Windows, Python 3.13.3. No real QQ messages or Qzone posts
were sent by these acceptance runs. Existing personal memory was not used in the
benchmark fixture. This is an engineering baseline, not a claim of production readiness.

| Stage | Delivered | Verification |
| --- | --- | --- |
| 1: reproducibility | Independent Python package, wheel/sdist, lockfile, offline demo, unit suite, health command | Wheel installed into a new clean virtualenv; 16 core tests passed; offline demo completed |
| 2: memory | Independent lexical/vector union + RRF, scoped revision cache, deleted-source invalidation | 9 storage/retrieval tests passed; real BGE evaluation on 9 synthetic labeled questions |
| 3: tasks | Fixed five-step game-review workflow, persistence, worker leases, cancellation, read retries, unknown-write stop, artifact hash verification | Failure/restart/idempotency tests; real DeepSeek run on synthetic evidence completed |
| 4: operations | Per-client grants/revocation/quotas, payload-free JSONL traces, opt-in OTLP, local engineering panel, CI config | 7 MCP/permission tests passed; health and host plugin validation passed; local HTTP panel tested |

The 16 core, 9 retrieval and 7 MCP tests are separate suites (32 tests total).
The integration suites currently live with the Windows installation's migration
workspace; they are not dependencies of the portable account-free core suite.

## Real local embedding baseline

Model: `BAAI/bge-small-zh-v1.5`, CPU ONNX inference. Fixture: four synthetic game
sessions, one belonging to another user; nine labeled questions. Both retrieval
routes use the same scope filter. Document-level rankings deduplicate chunks.

| Method | Recall@3 | MRR |
| --- | ---: | ---: |
| Lexical | 1.000 | 0.944 |
| Vector | 0.889 | 0.833 |
| Hybrid RRF | 1.000 | 1.000 |

This tiny fixture **does not establish a general improvement percentage**. It is
especially insufficient for temporal ambiguity, large corpora, zero-answer behavior,
subjective language quality or real-world leakage rates. All queries and rankings
are in `results/embedding-baseline.json`; rerun `examples/evaluate_embedding.py`.
The separate pre-ranked-candidate report tests fusion only and is not an embedding
or LLM evaluation.

## Real model smoke test

The configured DeepSeek model received only synthetic game evidence, with a known
7-to-2 score and missing move details. The persistent retrieve → summarize → save →
verify → remember workflow completed. API usage was 112 input tokens, 152 completion
tokens, 264 total tokens; elapsed time was 1.459 seconds for this single run.
This is not a P50/P95 statistic or a production task-success estimate. It does not
prove that the generated text contains no unsupported reasoning. See
`results/live-model-smoke.json`. No price calculation is claimed.

## Negative cases covered

- Cross-conversation results excluded before ranking.
- Deleted source removed from index and generated document; cached answer invalidated.
- Source update replaces old chunks; unchanged sync is idempotent.
- Current corrections and hidden fragments respected.
- Different task payload cannot reuse an idempotency key.
- Concurrent task lease blocks another executor.
- Restart skips completed steps; interrupted writes require operator verification.
- Cancelling a queued task prevents its steps.
- Unauthorized capability/scope, revoked credential and rate excess denied.
- MCP arguments cannot spoof a conversation identity.
- Trace metadata excludes a supplied private prompt sentinel.

## Remaining acceptance work

1. Hosted CI now passed on Linux and Windows, Python 3.11 and 3.13 (see below).
2. Docker build, two container executions and persisted-step verification passed on the GitHub Linux runner. The local desktop still has no Docker command.
3. Expand and freeze a larger dataset, with time references, no-answer cases,
   preference conflicts, multi-turn intent and human-rated conversational quality.
4. Real-host MCP game-review workflow is now verified (see below). QQ message reception
   and delivery still require the account to log in; the account was offline in this run.
5. Measure production task success, retrieval quality, latency and token distribution.
6. Actual OTLP HTTP/protobuf export to a local capture collector is now verified.
   A deployed Jaeger/Grafana collector and UI have not been exercised.
7. Gradually retire the broad legacy local-admin credential after existing clients
   migrate to scoped credentials. No real external client has been granted access.
8. Continue extracting remaining historical adapter paths/configuration into portable
   settings; full QQ/NapCat installation is not bundled in the independent core.


## Extended verification, 2026-12-06

- A 60.88-second local synthetic run completed **366 tasks**. There were 29 deliberately
  ambiguous writes; the harness checked their local artifacts before explicitly resolving
  them. Duplicate write count was zero. Task P50 was 134.35ms and P95 was 259.71ms in
  this synthetic workload. These are not LLM/QQ response times or long-term reliability
  claims. Python tracemalloc peak was 106,086 bytes (not whole-process RSS).
- An actual subprocess exited abruptly inside a write. The next executor classified the
  interrupted write as uncertain and did not replay it. Lease expiry was simulated by
  resetting its timestamp; the test did not wait for the real lease duration.
- The real OTLP exporter sent a protobuf span over loopback HTTP to a capture collector.
  The protobuf was decoded and checked; the supplied private prompt sentinel was absent.
  No external observability service received the data.
- The actual MaiBot host, plugin runtime, SDK API routing, local model configuration and
  MCP HTTP gateway executed a review of existing local game records. All five stages
  completed once: retrieve, summarize, save, verify, remember. This created a local review
  artifact and memory record, but sent no QQ/Qzone writes. It does not establish automatic
  semantic correctness of every generated sentence.
- The QQ account was not logged in. A read-only profile request correctly failed rather
  than reporting success. QQ receiving/sending is therefore **not verified**.
- During the host run, inbound private/group chats and automatic posting/replies were
  disabled. All five temporary configuration changes were restored byte-for-byte with
  zero concurrent-edit conflicts; the backend returned to its initial stopped state.

Evidence: `results/extended-verification.json`, `results/otlp-verification.json`,
`results/host-readonly.json`. The test scripts are in `examples/`. The real-host script
is Windows deployment-specific and is not run in the account-free CI matrix.

### External blockers still requiring an environment or operator

1. Resolved: the private GitHub repository is configured and all five hosted jobs passed.
2. Resolved remotely: Docker is still absent locally, but actual image execution passed on the GitHub Linux runner.
3. The owner subsequently logged into QQ; a read-only profile request through the gateway returned HTTP 200 and success. Actual message reception/delivery still needs an explicit conversational probe; no unsolicited validation message was sent.
4. The 60-second run is a bounded smoke/soak test, not a 24-hour soak or production SLO.


## Hosted CI and Docker verification, 2026-12-06

Tested code commit: `19b46affd315c9c06a48636009e416aa7f967f9d`. [GitHub Actions run](https://github.com/bigzmw123-beep/bluefish-agent-private-history-20261208/actions/runs/47624034418). Repository remains private.

All five jobs passed: Ubuntu/Python 3.11, Ubuntu/Python 3.13, Windows/Python 3.11, Windows/Python 3.13, and Docker. Each platform job ran the 16 portable core tests, the demo twice, the component evaluator and the health check. The Windows-specific RAG/MCP integration suites are not claimed as remote CI coverage.

The Docker job built the actual image, ran two fresh containers against the same mounted data directory and asserted that every saved step had exactly one execution attempt. The downloaded artifact was independently opened locally and verified: four completed steps, each with attempts=1. This proves persistence/idempotency for the offline synthetic workflow, not desktop QQ inside Docker. Five evidence artifacts were downloaded. Machine-readable status is in `results/github-ci.json`.
