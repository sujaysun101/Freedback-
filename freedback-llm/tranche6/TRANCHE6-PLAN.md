# Freedback LLM, Tranche 6 plan: quality and cutover readiness

## Goal

Take the tranche 5 checkpoint from trained to honestly evaluated and
cutover-ready. Tranche 5 produces a trained dev-scale checkpoint on a
GPU (the bundle is built and verified; the run itself waits on
Sujay's Colab sign-in). Tranche 6 builds everything around that
checkpoint that does not need the GPU: the generation fix, the
serving hardening, and the two judgment instruments (human scoring
and shadow comparison) the cutover decision will rest on.

## The cutover decision rule

The model replaces the current OpenAI path in Freedback only when
both of these hold, and Sujay approves:

1. Shadow evidence: real shadow-mode calls against the tranche 5
   checkpoint show outputs that are schema valid AND content sound,
   measured by the shadow comparison report (item 5), over enough
   calls to mean something. Schema validity alone never counts: the
   Dec 20, 2026 shadow smoke was schema valid and gibberish
   (placeholder quality 0.497, low_quality).
2. Sujay's human scores on the scoring sheet (item 3) for the
   tranche 5 checkpoint clear a bar Sujay sets when he sees the
   tranche 3 baseline scores next to them.

`production_ready` stays false in every health response, checkpoint
metadata file, and report until Sujay approves cutover. Nothing in
this tranche flips it.

## Work items

### 1. This plan (done)

`tranche6/TRANCHE6-PLAN.md`. Written last, with the measured results
of items 2 to 5 in it.

### 2. Generation budget fix (done)

The problem, from tranches 4 and 5: constrained generations truncate
at low fixed token budgets (the tranche 4 eval used 192), and a
truncated prefix is not a contract answer, so generation metrics read
0.0 even where the model could finish given room. The tranche 4
completion probe proved the shape of it: one held-out example
truncated mid-document at 192 tokens and completed, valid, at 512.

The fix is an adaptive budget in the model service path
(`src/freedback_llm/adaptive.py`, used by both the NumPy and torch
inference paths):

- Generation starts at an initial budget (default 192). While the
  schema automaton has not reached its terminal state, the budget
  grows (default doubling) and generation continues from the exact
  prefix and automaton state already produced. Nothing restarts.
- A hard cap (default 1024) bounds the growth. Hitting it raises
  `GenerationBudgetExceeded`, which names the cap, instead of
  returning a truncated document as if it were an answer. The
  service layer already turns inference exceptions into an honest
  HTTP 502 with no fallback.
- The policy applies only to constrained generation, the mode whose
  automaton defines "needs more room". Unconstrained generation keeps
  the exact legacy behavior; the default code path is byte-for-byte
  the old one, proven by an equivalence test.

Measured on the existing small checkpoints (greedy, heldout-001):

- Torch smoke checkpoint (step 225, the tranche 4 probe case):
  fixed 192 stops at the budget, truncated. Adaptive completes at
  380 tokens (budgets tried 192, 384), 1,055 characters, validates
  against the contract; the same deterministic text the tranche 4
  probe recorded at a 512 budget. With the cap set to 256 it fails
  honestly: stop reason hard_cap, cap named.
- NumPy tranche 3 best (step 200): fixed 192 truncates. An adaptive
  cap of 200 fails honestly naming the cap. Given a 1024 cap the
  generation still does not complete: it rambles inside a string
  until the 512-token context fills at 445 generated tokens. That is
  a model limitation, reported as one; the policy guarantees an
  honest outcome (completion or a named failure), not a completion
  the model cannot produce.

Files: `src/freedback_llm/adaptive.py` (new),
`src/freedback_llm/generation.py` and
`pytorch_port/inference_torch.py` (outcome-returning variants added,
legacy functions kept as wrappers), `scripts/serve.py` (`--adaptive`
flags; adaptive serving runs constrained, the tranche 4 serving
configuration). Tests: `tests/test_adaptive_budget.py`, 11 tests.

### 3. Human scoring pack (done, baseline half)

`tranche6/scoring/`:

- `scoring-prompts.json`: the fixed eval prompt set, the original 12
  held-out seed examples, extracted verbatim from
  `data/seed_sft.jsonl`. The set is frozen; comparability across
  checkpoints depends on it.
- `generate_outputs.py`: runs a checkpoint over the set with the
  headline eval settings (greedy, 192 tokens, unconstrained) and
  records raw outputs with auto-computed validity. Nothing is
  repaired or dropped.
- `outputs-tranche3-best-step200.json`: the current best
  checkpoint's raw outputs, generated on CPU for this tranche.
  Result: 1 of 12 schema valid, matching the tranche 3 headline
  measurement of the same checkpoint on the same settings, which
  cross-checks the pack.
- `scoring-sheet.csv`: 24 rows. Twelve tranche 3 rows with outputs
  filled, and twelve `tranche5-dev-gpu` rows with the same prompts
  and empty output cells, reserved for the GPU run's checkpoint.
  Columns: the prompt, the raw output, `schema_valid_auto`, then
  `faithfulness_0_to_10`, `usefulness_0_to_10`, and `notes`, all
  human columns empty. No human score is prefilled anywhere, and
  `build_sheet.py` carries existing human scores over by row key
  when the sheet is rebuilt, so filling the tranche 5 block later
  cannot erase scoring already done.
- `SCORING-GUIDE.md`: the rubric anchors for Sujay.

### 4. Serving hardening (done)

`tranche6/serving/`:

- `checkpoint_select.py`: startup selection by held-out loss, never
  by recency. It reads both evaluator formats (NumPy
  `heldout.loss`; torch `loss.seed_heldout.loss`) and both eval file
  placements (inside the checkpoint dir; beside it, used only when
  the file's own `checkpoint` field names this checkpoint). A
  training log is deliberately not a ranking source: its best loss
  belongs to the run's best checkpoint, and reading it from a
  directory holding different weights would misattribute it. If no
  candidate has a recorded held-out loss, selection raises and lists
  what it found instead of guessing.
  Verified on real artifacts: `artifacts/tranche3` selects `best`
  (step 200, loss 4.7563) over `last_eval` (step 400, loss 5.0232),
  the exact trap the Dec 20 e2e found by hand; the tranche 4 torch
  smoke selects its step 225 best (4.7332); the tranche 4 dev run,
  which was never evaluated, honestly raises unranked.
- `locked_inference.py`: a single-flight lock around generation.
  The health payload gains a `serving` block: whether a generation
  is in flight (counted from call entry, so queued callers show),
  requests served, last and mean generation latency, and a standing
  latency note stating the real expectation (CPU, no KV cache, tens
  of seconds to minutes per call; measured Dec 20, 2026 at roughly
  96 to 275 seconds per translate call). The wrapped health passes
  through unchanged otherwise, including `production_ready`.
- `serve_tranche6.py`: the composed server. It prints the candidate
  table and its selection before serving, then serves the shared
  HTTP layer with constrained adaptive generation behind the lock.
  Verified live: `--root artifacts/tranche3` serves step 200 with
  `production_ready: false`, the adaptive budget block, and the
  serving block in `/health`.

Tests: `tranche6/tests/test_serving.py`, 9 tests, including a
three-thread lock test proving max concurrency 1 and truthful
in-flight health during a blocked generation.

### 5. Shadow comparison report tool (done)

`tranche6/shadow_report/shadow_report.py`: reads a shadow-mode JSONL
log and writes a markdown report. Per call: the served answer source,
the shadow output or the failure kind, schema validity, latency, and
the placeholder quality score, imported unchanged from the shadow
pack's own `shadow_langsmith.evaluate_output_quality` so the report
and any future LangSmith experiment score identically. The summary
header carries counts, the schema-valid rate, failure kinds, and
mean latency and quality.

Verified against the real Dec 20, 2026 smoke log
(`shadow_report/shadow-smoke-report.md`): 1 record, served by
current_path, model status ok, schema valid, latency 96,292.2 ms,
quality 0.497 (low_quality), the gibberish output reproduced in
full. Tests: `tranche6/tests/test_shadow_report.py`, 2 tests,
including a fabricated plausible-plus-timeout log.

## Test results for this tranche

- Project suite (system Python): 120 tests, all passing, 21 skipped
  (baseline before this tranche: 109 tests, 18 skipped; the 11 new
  adaptive tests account for the growth, and 3 of them are the torch
  cases skipping without torch).
- Adaptive tests inside the torch venv: 11 tests, all passing,
  including the torch completion case.
- Venv suites unchanged and green: torch port 4, fast encoder 4,
  LangChain adapter 10.
- Tranche 6 suite: 11 tests, all passing.
- Shadow pack suite (read-only use): 20 tests, all passing,
  2 skipped (the LangSmith-gated tests, key absent by design).

## What runs now vs what waits

Runs now (all built in this tranche): the adaptive budget, the
hardened serving path, the scoring pack baseline, and the shadow
report tool.

Waits on the tranche 5 GPU results (`tranche5_results.zip`):

1. Fill the sheet: run `generate_outputs.py` against the returned
   checkpoint, rebuild `scoring-sheet.csv`, and hand it to Sujay for
   the human scoring pass. His scores on the tranche 3 block can be
   entered any time before that.
2. The checkpoint comparison: if the returned eval file does not
   land where `checkpoint_select.py` can attribute it, run the torch
   evaluator on the returned checkpoint locally and record the
   comparison (seed held-out and corpus held-out loss against the
   tranche 4 baselines) in BUILD_REPORT.md. Selection then ranks the
   tranche 5 checkpoint against the earlier ones by the same rule.
3. Real shadow volume: point shadow mode at the selected tranche 5
   checkpoint behind its existing flag, accumulate real calls, and
   run the report tool over them. The one-record smoke log proves
   the pipe, not the model.
4. The cutover decision itself, by the rule above. Until then the
   OpenAI path stays the default and `production_ready` stays false.
