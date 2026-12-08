# Quantified benchmark v1 — 2026-12-06

These are reproducible engineering measurements, not production SLA claims.
All documents and questions are synthetic; no personal chat history is exported.

## Frozen retrieval protocol

`benchmarks/memory-v1.json` contains 22 documents and 66 questions. Labels and
SHA-256 were saved before the first run. Twelve questions from four scenario
families form the development split; 54 form the held-out test split, including
36 answerable and 18 unknown/cross-scope questions. Each question has at most one
relevant document, so answerable Hit@5 equals Recall@5 here.

This harness uses scoped FTS5, real local BGE-small-zh-v1.5 cosine search and the
package RRF function. It does not invoke the entire production adapter, context
builder or chat model. The inherited vector threshold is 0.42; it was not tuned
after viewing these results.

| Test metric | Lexical | Vector | Hybrid |
| --- | ---: | ---: | ---: |
| Answerable Hit@5 | 33/36 (91.7%) | 35/36 (97.2%) | 35/36 (97.2%) |
| MRR | 0.903 | 0.958 | 0.972 |
| No-result correctness on unknown/cross-scope questions | 17/18 | 8/18 | 8/18 |
| Cross-scope document leaks | 0 | 0 | 0 |
| Warm retrieval P95, local milliseconds | 0.10 | 3.92 | 4.02 |
| Retrieved character reduction vs all authorized documents | 92.6% | 85.0% | 84.1% |

Hybrid Hit@5 has a nominal 95% Wilson interval of 85.8–99.5%. Template-related
questions are correlated, so even that interval is not a production confidence
claim. Latency uses sequential warm local inference and excludes model loading,
network and generation. Character savings are not actual tokenizer/API usage.
Character averages and latency include all 54 test questions, including unknowns;
the baseline is all authorized synthetic documents, not a measured previous prompt.

**Known failure:** hybrid search returned unrelated authorized documents in 10/18
no-answer cases. This is retrieval abstention failure, not a measured LLM
hallucination rate. Scope isolation passed six explicit cross-scope probes, but
does not establish comprehensive privacy. Next iteration should calibrate a
relevance/abstention stage on a new development set and evaluate a new test version;
do not silently change v1 labels or tune against this held-out result.

Full per-question results, failed examples and timing samples are in
`docs/results/memory-v1-report.json`. CI's lexical-only report does not imply
vector testing on hosted runners.

## Task and recovery protocol

`benchmarks/run_tasks.py` runs six fault families, five repetitions each: normal,
transient read failure, permanent read failure, unknown write receipt,
cancellation and reconstruction of an Engine on the persisted database.

| Metric | Local result |
| --- | ---: |
| Expected outcome handling | 30/30 |
| Completion on executable normal/retry/resume cases | 15/15 |
| Unknown write stops without automatic replay | 5/5 |
| Verified receipt recovery without repeating write | 5/5 |
| Duplicate synthetic side effects | 0 |
| Case elapsed P50 / P95 | 130.6 / 213.2 ms |

Expected failures and cancellations count as correctly handled, not successfully
completed tasks. The harness verifies its own synthetic receipt before resolving
unknown writes. Reconstructed Engine testing is not process termination; local
SQLite timing is not QQ response timing. Five successful repetitions still have
a Wilson lower bound of only 56.6%. See `docs/results/task-benchmark.json`.

## CI and resume use

CI enforces no cross-scope result, no incorrect task outcome and no duplicate
synthetic side effect. The suite now includes 20 distinct unit tests. Reports are
uploaded as Actions artifacts for Linux/Windows and Python 3.11/3.13. Accuracy
results remain visible even when imperfect.

Suitable resume wording: “Built a versioned Agent evaluation harness covering
66 synthetic memory queries and 30 fault-injection cases; measured Recall/MRR,
abstention, P95, scoped retrieval and unknown-write recovery, with CI regression
checks.” Quote percentages only alongside the synthetic dataset and sample size.

Still unmeasured here: actual conversation token savings, model answer correctness,
multi-day reliability, concurrent user load and real remote-service write success.
