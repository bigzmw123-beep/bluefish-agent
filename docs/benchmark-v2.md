# Extended Agent validation — 2026-12-06

Follow-up audit: some synthetic game stories mixed hand references, and the scoring
rules rejected acceptable paraphrases. Historical 100/100 QA figures are archived
rule scores, not validated semantic accuracy. See the
[v0.3 reliability report](reliability-v3.md) for retained failures, revised fixtures
and the local real-data review process.

This iteration adds frozen memory scenarios, actual model A/B evaluation, installed
storage journeys, subprocess fault injection and an observable long-running worker.
All exported records are synthetic. No QQ messages or Qzone mutations were sent.

## Dataset and reproducibility

`benchmarks/memory-v2.json` contains 350 documents and 500 questions from **50
parameterized story families**, split by family into dev100/test400. Cases cover
paraphrases, exact game results, page restoration, preference corrections,
referential questions with explicit context, diaries, social comments, unknown
real-world events, missing same-domain details and cross-scope secrets.

These are not 500 independent human-authored questions. Templates, entity anchors
and simple explicit facts make this fixture easier than unrestricted conversation.
Neither question count nor Wilson intervals removes that limitation. The v1 labels
were not changed. SHA-256 prevents accidental fixture drift.

Run from the repository after installing the package:

```sh
python benchmarks/run_memory.py --dataset benchmarks/memory-v2.json --cache-dir MODEL_CACHE --output artifacts/memory-v2-baseline.json
python benchmarks/calibrate.py artifacts/memory-v2-baseline.json
python benchmarks/run_memory.py --dataset benchmarks/memory-v2.json --cache-dir MODEL_CACHE --minimum 0.65 --output artifacts/memory-v2-gated.json
python benchmarks/run_agent.py
python benchmarks/run_resilience.py
python benchmarks/run_journey.py --store /path/to/installed/bluefish_memory/store.py
```

The real-model command reads `BLUEFISH_TEST_BASE_URL`, `BLUEFISH_TEST_API_KEY` and
`BLUEFISH_TEST_MODEL`. Alternatively `--local-config` reads the installed model
TOML privately; the key is never logged or exported. It makes 400 requests by
default. Outputs use isolated local task databases and receipts; a fresh directory
is required for a genuinely independent rerun. Existing successful tasks resume
without repeating model calls, so cached results are not new samples.

## Retrieval and rejected hypothesis

Held-out retrieval: lexical, vector and hybrid all achieved Hit@5 280/280; hybrid
MRR was 1.0. However, all 120 unknown questions still produced candidate documents.
An unknown question can be closely related to a document without that document
containing its answer. Retrieval recall is not answer correctness.

Threshold calibration was restricted to dev labels. Maximizing balanced accuracy
initially preferred 0.75, but its dev recall was only 61.4%, so that objective was
rejected. A second, explicitly recorded objective required dev recall >=95%, then
maximized abstention. It selected 0.65. On test this produced:

| Metric | Hybrid | Hybrid with 0.65 gate |
| --- | ---: | ---: |
| Answerable Hit@5 | 280/280 | 263/280 |
| Correct empty result on unknowns | 0/120 | 51/120 |
| Cross-scope documents returned | 0 | 0 |

**Deployment decision: keep the hard gate experimental.** It removes valid memories.
Instead, the source registry and automatic context now share an explicit evidence
contract: retrieved candidates are not verified answers, ranking scores are not
confidence, missing detail must be acknowledged, corrections supersede old
preferences and draft/uncertain publication states must stay distinct. This prompt
change is a guardrail, not a formal hallucination guarantee.

## Actual model: 100 questions × four context strategies

The first ten held-out families (100 questions: 70 answerable, 30 unknown) were
selected before requesting model answers. Each case runs a durable four-step QA
workflow: scoped retrieval → real model → schema/source verification → local save.
This is bounded QA, not open-ended planning or real remote-software task completion.

The actual model identifier was `deepseek-flash`. There were **400 actual API
requests**. Every mode used the same factuality instructions and questions.
Facts are scored with documented deterministic string/negation rules and required
source IDs, not a human or LLM judge. This scoring can miss semantic errors and
reject acceptable paraphrases; inspect saved outputs before resume claims.

| Strategy | Rule-scored correct | Workflow completed | Unknown abstention | Model P95 |
| --- | ---: | ---: | ---: | ---: |
| All authorized documents | 100/100 | 100/100 | 30/30 | 1.523 s |
| Six last-ingested documents | 30/100 | 86/100 | 30/30 | 1.753 s |
| Hybrid RAG | 100/100 | 100/100 | 30/30 | 1.486 s |
| Hybrid + 0.65 gate | 96/100 | 100/100 | 30/30 | 1.439 s |

The recent baseline deliberately models forgotten older facts. It is **not** the
production recent-message window. Fourteen recent-baseline responses supplied
unsupported source IDs and were rejected by the verifier. Do not present its
30% result as a measured improvement over the old production bot.

Ranking was precomputed, so the latency column measures model requests, excluding
retrieval and workflow persistence. Four concurrent requests were used; modes ran
in fixed blocks, not interleaved randomized trials, and there was only one run.
No statistically reliable latency improvement is claimed.

Provider-reported prompt usage: full464654, recent62394, RAG56684, gated45548.
RAG used 87.8% fewer prompt tokens than full documents **in this fixed fixture**.
This is actual usage, distinct from the earlier character-count proxy; it does not
establish production cost savings or tokenizer-independent performance.

## Installed memory storage: 150 checks

Ten synthetic journeys exercise the actual installed `Store` code on temporary
SQLite databases. Each adds 200 distracting messages, writes a checkpoint,
reconstructs Store, updates publication state and exports/imports scoped memory.

All 150 checks passed: beyond-recent recall, checkpoint cursor and stale cursor,
restart persistence, draft/uncertain distinctions, source replacement and index
cleanup, duplicate events, private diary recall, completed game compaction,
scope-remapped migration and refusal to overwrite a populated destination.

Ten dates are simulated, not ten observed days. Passing storage checks does not
prove that a model selects the newest fact; correction questions above test part
of that separate concern.

## Fault injection: 100 cases

Ten repetitions per family cover transient reads, read/write timeout, cancellation
during a read, a competing worker lease, completed-task replay, partial checkpoint
resume, plan-change rejection and actual subprocess exits during read/write.
**100/100** matched expected handling; **20** used actual process termination.
For crash tests only, lease expiration is simulated to avoid waiting five minutes.
Unknown writes are stopped, not counted as completed tasks or automatically retried.

These are local synthetic side effects, not exactly-once QQ delivery guarantees.
CI runs these cases alongside 30 distinct unit tests and lexical evaluation of
both frozen datasets across Linux/Windows and Python 3.11/3.13.

## Human-like responses: paired review remains pending

`benchmarks/run_style.py` made 24 actual model calls: 12 matched scenarios with
current installed persona versus that persona plus candidate guidance. It covers
fatigue, disappointment, teasing, silence, corrections and uncertain actions.
A/B order is shuffled, and the HTML hides which prompt produced each answer.
Naturalness, repetition, emotional fit, role consistency and factual boundaries
are **not yet human-rated**. No persona-quality improvement is claimed and the
candidate persona was not automatically deployed.

## Long-running observation

`python -m bluefish_agent.soak --directory NEW_DIRECTORY --hours 72` runs one
synthetic durable task per 30-second interval, verifies uncertain receipts,
checks duplicate side effects and records task failures, RSS, CPU, latency,
timestamps and observation gaps. Optional `--production-root` passively samples
the authenticated local status endpoint; it does not start/stop the bot.

It was started on the local installation at **2026-12-06 19:04 Asia/Shanghai**,
targeting 2026-12-09 19:04 if uninterrupted. **The 72-hour result is pending.**
Sleep/shutdown/interruption must remain visible. A large sampling gap prevents
the continuous-72h flag, and an orphaned status file must not be called live uptime.
`status.json` contains update times and PID for inspection.

Stop gracefully:

```sh
python -m bluefish_agent.soak --directory RUN_DIRECTORY --stop
```

The worker's 72h flag only applies to its own synthetic workload. Passive process
presence is not QQ login, real message delivery or overall production availability.
It sends no messages and incurs no recurring model API calls.

## Integration and remaining limits

The desktop engineering tab reads sanitized summaries and live worker status.
The source registry is extracted into `adapters/legacy_library.py` with a
compatibility shim. A discovered panel status HTTP500 was fixed by supplying the
application import path; status and engineering endpoints were verified HTTP200,
and QQ login was still active. Persona changes and hard filtering are not applied.

The [tool-planning evaluation](tool-evaluation.md) additionally covers 100 tasks
against installed schemas and the dispatcher with mocked providers, including a
structured-output regression run: 200 additional actual model requests.

Still required for stronger external claims: human-authored/anonymized datasets,
human review of answer and persona scores, randomized repeated model runs, broad
intent/tool-planning diversity, broader adversarial content tests, real multi-account load,
remote delivery receipts and completion of the ongoing observation window.
