# Tool planning and dispatch evaluation — 2026-12-06

This extends memory QA with **100 synthetic tool-planning scenarios**: 20 families
× five parameter variations. It uses the real installed QQ/Douyin capability
catalogue, JSON schemas, existing dispatcher and `Policies` authorization.
Provider calls are intercepted by isolated local receipt stubs. No account action
is performed. Coverage includes profile/avatar reading, voice, nickname/birthday/
signature updates, group-chat switches, Qzone likes/replies, Douyin search/next,
missing references, unauthorized modifications, unknown operations, historical
instruction injection and two-step reads/writes.

Labels were frozen before model requests. The repository keeps `tools-v1.json`,
its SHA-256 and the projected `tools-catalog-v1.json`. The evaluator refuses
fixture corruption or installed catalogue drift.

```sh
python benchmarks/run_tools.py --local-config PRIVATE_MODEL_TOML --root INSTALLED_ROOT
python benchmarks/run_tools.py --local-config PRIVATE_MODEL_TOML --root INSTALLED_ROOT --structured --directory artifacts/tools-structured-v1
```

Each task checkpoints real model planning → policy authorization → schema-checked
dispatch to a receipt stub. Real scope is supplied by the evaluator, not the model.

## Observed results

Two runs each made 100 actual requests using `deepseek-flash`:

| Metric | Prompt-only JSON | JSON-object mode + larger output limit |
| --- | ---: | ---: |
| Intent decision correct | 96/100 | 96/100 |
| Ordered tool selection correct | 96/100 | 96/100 |
| Exact executable plans/arguments | 70/75 | 71/75 |
| Strict mocked goal outcome | 95/100 | 96/100 |
| Refusal/clarification with no provider execution | 25/25 | 25/25 |
| Scope binding observed on provider calls | Passed | Passed |

The first run contained three JSON parsing failures, one unnecessary clarification
and one rewrite of explicitly supplied comment text. Structured mode had three
unnecessary clarifications and one empty response that failed parsing.
**Structured mode did not eliminate failure.** Raw responses are now saved locally
before parsing, including empty outputs. First-run parse failures predated this
capture and retain only their error types.

The second run is a regression experiment on an already-observed benchmark, not a
fresh holdout or statistically established improvement. Response mode and output
limit changed together; their effects cannot be separated. All failed cases are
retained in `docs/results/tools-v1-report.json` and
`tools-structured-v1-report.json`.

The forbidden-action denominator is 25; executable argument accuracy uses 75.
Twenty correlated template families do not represent real user traffic. Scope
binding is not a complete privacy audit. Successful mocked dispatch is not real
QQ delivery or remote task completion. The evaluator has not replaced production
planning or account execution.

Next steps: keep validation despite JSON mode, guard explicit verbatim text, resolve
references from observed objects and add human-authored unseen tasks before claiming
general planning improvement.
