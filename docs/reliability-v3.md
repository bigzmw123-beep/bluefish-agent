# Reliability and evidence boundaries — 2026-12-06

This release adds runtime boundaries as well as evaluations. It does not claim that
synthetic scores are production success rates. All committed examples are synthetic.

## Runtime changes

`validation.py` repairs malformed/empty model output at most once. Cancellation
propagates and execution is outside the repair loop. `planning.py` validates the
whole plan and every argument before dispatch, rejects identity overrides and
compares explicit verbatim text without rewriting it.

The installed voice, Qzone publication and comment providers fetch a fresh human
request from Host before textual actions. Bot messages, another scope and messages
older than 180 seconds cannot supply this context. A mismatch is rejected before
publication/send. Literal Qzone text retains leading/trailing whitespace; audio
rendering still normalizes whitespace internally. This is a lexical guard, not
general intent understanding. A long-running request can conservatively fail the
freshness check. Automatic routines that use their separate approved execution
paths are not converted into administrator commands.

The new owner-private `bluefish_execute_request` tool reads the original Host
message, plans with bounded repair and checkpoints each action using
`RequestExecutor`. The model cannot replace the request or scope. Duplicate tool
invocation for the same message reuses persisted results. Permissions are checked
for the whole plan and before each action. A confirmed failure skips following
actions. An uncertain result stops without replay. Provider calls are conservatively
treated as writes unless explicitly audited as pure reads: a “view avatar” tool can
also send an image. This protects this execution entry point; it does not promise
exactly-once delivery across all legacy paths or remote systems.

The owner-private `bluefish_grounded_recall` tool retrieves registered memory and
extracts evidence. It deterministically checks source scope and exact quote presence,
preserves publication metadata and limits response size. Relevance and answerability
are still model judgments. It is an optional verification tool, not a replacement
for all daily replies or proof of semantic entailment.

## Tool regression

The same 100-case observed fixture was rerun with all-plan validation, verbatim
checking, at most two planning attempts and explicit simulated object references.
Strict mocked outcome was **99/100**, versus previously 95/100 and 96/100. Exact
executable plans were 74/75; 25/25 refusal/clarification cases reached no provider.
There were 101 actual model requests. One case had two empty outputs, was rejected
and did not execute. The initial harness run had a local variable-name conflict
before any API request; that failed harness run is excluded, not a model result.

Several mechanisms and prompt context changed together. This is regression on an
already-observed synthetic set, not an independent holdout or causal estimate of
which change improved the score. Providers are mocked. Runtime behavior is separately
checked using the actual installed plugin classes: **12 checks passed**, including
rejected rewrites, byte-preserving Qzone text, fabricated-quote repair, other-scope
denial, planning repair and duplicate invocation without a second dispatch. No real
QQ/Qzone mutation or real model call occurred in those 12 checks.

## Grounding audit and retained failures

Grounding v1 contained 40 existing synthetic questions and 20 edge cases. Auditing
its outputs exposed benchmark defects: some game records mixed different hands,
“that hand” was ambiguous, cancellation/purchase questions had debatable labels and
strict substring grading rejected correct paraphrases. Historical v1 scores are
retained but must not be used as reliable semantic comparisons.

Grounding v2 explicitly distinguishes third and seventh hands and rewrites ambiguous
absence questions. Labels are frozen in a new file; v1 is unchanged. Before role
binding, freeform rule scoring was 58/60 and extraction 52/60. The extractor did not
know that “you” in the question referred to BlueFish and sometimes refused valid
evidence. Adding explicit current-speaker bindings and guidance for documented
uncertainty produced **59/60**, with 22/22 unanswerable cases abstaining and 60/60
valid citation structures/spans. One semantic case still failed.

This revised prompt reused observed regression cases. No broad improvement or
statistical significance is claimed. V1, v2-before-role-binding and v2-after-binding
reports are all kept. Actual quote existence is different from answer correctness;
these checks do not replace human scoring.

## Local real-conversation dataset

The preparation command selected the installation's existing owner activity scope,
read its archive using SQLite read-only mode and kept only owner/bot messages.
It generated **54 local draft questions**, with **0 reviewed labels**. Author names,
IDs, common credentials, URLs, email, paths and long numbers are pseudonymized with
a local random HMAC key. Automatic redaction can miss information. Nothing from
this real draft was sent to a model or committed to GitHub.

Questions are grouped by source archive windows; history is trimmed to the same
group. Before any review, HMAC-group ordering allocated 8 dev questions and 46 test
questions. This is one owner's correlated conversation, not a general user sample.
Related facts can still recur across groups; human deduplication is needed.

Desktop **Engineering acceptance → Local real-scenario annotation** allows further
redaction, privacy confirmation, reference answers and source quotes. Edits invalidate
the case's prior review. Revision hashes reject stale saves. Freezing requires at
least ten reviewed questions from both partitions; frozen versions cannot overwrite
an existing version. The endpoint has the panel's existing cookie/Host/CSRF checks.
It has no cloud submission or GitHub export action.

Local files: `BlueFish/data/engineering/evaluation/draft.json` and `redaction-key`.
These are private artifacts, not anonymization guarantees or public-ready data.
The review UI keeps all data locally even after a human review. No measured
real-conversation accuracy exists until review and an explicit evaluation run.

## Validation and deployment

The portable suite contains 46 distinct unit tests, including bounded repair,
literal preservation, fake/cross-scope quote rejection, local draft guards, stale
annotation rejection, permission preflight, same-message deduplication and partial
unknown-write handling. Hosted CI runs without model keys or private data.

The local package is v0.3.0. Timestamped source backups precede installation. Only
the MaiBot Python host was restarted to load tools; NapCat's QQ session, local
vision and the independent 72-hour observer were retained. The 72-hour observation
remains pending; upgrades do not turn its current partial duration into completion.

Still pending: human privacy/answer review of the 54 drafts, truly unseen and
human-authored evaluations, real remote delivery tests and completed long observation.
