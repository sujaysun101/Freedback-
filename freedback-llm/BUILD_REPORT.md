# Freedback LLM build report

Date: 2026-12-16 (America/New_York). Local build in ~/workspace/freedback-llm/. No GitHub writes, no deploys, no spend, no private data, and no space updates in this tranche.

Writing blocker: Slashy Prose was not run for this report or the README in this tranche, because the task scope barred external API calls and Prose is a hosted external service. The text here is plain local technical copy with verified numbers. It still needs the normal Prose pass before it is used as writing for Sujay anywhere else. The local sujay-voice lint was run on this report and the README.

## What was built

A from-scratch decoder-only LLM stack for Freedback. Freedback turns vague client feedback into actionable technical tasks, and this model track is meant to power that. There is no API wrapper, no pretrained weights, and no rule-based or template fallback presented as the model. When the model output does not validate, the service returns 502 and says so.

PyTorch is not installed in this VM, and neither are JAX, TensorFlow, FastAPI, or pytest. Python 3.12.3 and NumPy 1.26.4 are available. Installing a large torch wheel into a memory constrained VM was the risky path the task told me to avoid, so the tested backend here is a small reverse-mode autograd engine over NumPy, with finite-difference gradient tests. The architecture, tokenizer, data format, and checkpoint metadata are the parts that carry forward. The tensor backend does not scale to GPU training, and porting model.py to PyTorch or JAX is required before any serious run.

The model is a modern decoder-only transformer with RMSNorm, rotary position embeddings, causal multi-head attention, SwiGLU, and tied embeddings. The tokenizer is trainable byte-level BPE. Special role tokens are inserted as ids and are never produced by encoding ordinary user text. Training uses AdamW, warmup plus cosine decay, gradient clipping, gradient accumulation support, checkpointing with optimizer state, and resume. Loss is on the JSON completion and end token only. Generation is autoregressive with greedy or temperature, top-k, and top-p sampling. There is no KV cache yet.

The agent layer sits around the model only. It validates the request, retries raw model generation when parse or schema checks fail, extracts a balanced JSON object without inventing fields, records traces with a request hash instead of raw feedback, and flags when clarification is needed. The model remains the core.

## Contract

GET /health reports checkpoint step, parameter count, vocab size, context length, training stage, and production_ready false for the smoke checkpoint.

POST /v1/translate accepts feedback, optional project_context, and optional source. On success it returns only summary, intent, confidence, tasks, missing_information, and suggested_client_reply. Each task has title, description, type, priority, acceptance_criteria, and clarifying_questions. Bad requests get 400. Model output that never validates gets 502 with a trace summary and no substituted result.

## Dataset

72 curated English examples in data/seed_sft.jsonl: 60 train and 12 held out. Ids and feedback strings are unique, and held-out scenarios do not share feedback with train. 71 rows have one task and 1 row has two tasks. This is a seed set for format and plumbing. It is far too small for production generalization, and the single multi-task example is a real weakness.

The smoke tokenizer was trained on the train split only and reached vocab size 1024. Train sequences max out at 319 tokens, held-out at 216 tokens, with 7582 supervised train tokens and 1481 supervised held-out tokens.

## Parameter counts

Smoke config: 984,192 parameters. Context 512, d_model 128, 4 layers, 4 heads, d_ff 384, vocab 1024.

Dev config: 97,536,768 parameters. Context 2048, d_model 768, 12 layers, 12 heads, d_ff 2048, vocab 16384.

Target config: 1,279,887,360 parameters. Context 4096, d_model 2048, 24 layers, 16 heads, d_ff 5504, vocab 32000.

Only the smoke config was trained here. The dev and target configs are counted and validated as configs, not trained models.

## Training and eval, verified

Smoke training ran 80 steps, batch size 4, learning rate 0.003 with 5 warmup steps, on CPU. Wall time in the training log was 208.0 seconds including loss eval, and the full command took 3m47.7s including tokenizer training.

Train loss went from 6.9643 to 5.9087. Held-out loss went from 6.9565 to 5.8523. Held-out perplexity went from 1050.0 to 348.0. The last logged train batch loss was 5.8304 at step 80.

Held-out generation eval ran all 12 examples, greedy, max 192 new tokens. JSON parseable rate 0.0. Schema valid rate 0.0. Intent exact rate 0.0. Task count exact rate 0.0. A raw held-out output repeats the start of the JSON summary key over and over. The model learned that answers start like JSON and basically nothing useful past that. That is the honest quality bar right now. A smoke-trained model on 60 examples is not a useful production LLM.

End-to-end verification loaded the checkpoint, started the real HTTP service on an ephemeral local port, got GET /health 200 with checkpoint_step 80 and production_ready false, generated raw model text, posted a held-out example to /v1/translate and got 502 model_output_invalid after 3 attempts with no fallback, and got 400 for an empty feedback request. Details are in artifacts/smoke/verification.json.

Tests: 47 unittest tests passed in 3.140s. That covers autograd finite-difference gradients, cross-entropy masking, BPE round trips and special-token safety, causal masking, parameter counts, dataset split separation, loss masking, train plus checkpoint plus resume plus generation mechanics, schema validation, JSON extraction boundaries, agent retries and failure traces, and live local HTTP health, success with a test double, 400, 502, 404, and 405 paths. The test double exists only in tests. It is not in the serving path.

## Compute limits

This VM has no GPU path in the tested stack, no PyTorch, and tight memory. NumPy CPU training at smoke size took about 2.5 seconds a step. Generation recomputes the full sequence for every token because there is no KV cache. The dev and target configs are not trainable here in any serious sense.

## Still missing before this can power Freedback

A PyTorch or JAX port with GPU training, mixed precision, and a KV cache. A real corpus, orders of magnitude bigger, with licensing or consent sorted out, plus pretraining or a much larger instruction set than 60 examples. More multi-task, ambiguous, and messy real feedback examples, with a bigger held-out set that stays held out. Longer training with loss curves that actually get to useful JSON, then human eval on task quality, not just schema validity. Serving work for latency, auth, rate limits, and observability. A decision with Developer on where the checkpoint lives and how Freedback calls it. Until those exist, Freedback should not ship this checkpoint to users.

## Files

.gitignore, pyproject.toml, README.md, BUILD_REPORT.md
configs/smoke.json, configs/dev.json, configs/target.json
data/seed_sft.jsonl, data/dataset_schema.json
scripts/build_seed_dataset.py, scripts/train.py, scripts/evaluate.py, scripts/serve.py, scripts/verify.py
src/freedback_llm/__init__.py, src/freedback_llm/autograd.py, src/freedback_llm/tokenizer.py, src/freedback_llm/config.py, src/freedback_llm/model.py, src/freedback_llm/data.py, src/freedback_llm/checkpoint.py, src/freedback_llm/training.py, src/freedback_llm/generation.py, src/freedback_llm/schema.py, src/freedback_llm/agent.py, src/freedback_llm/service.py, src/freedback_llm/evals.py
tests/__init__.py, tests/test_core.py, tests/test_schema_agent_service.py
artifacts/smoke/tokenizer.json, artifacts/smoke/checkpoint.npz, artifacts/smoke/checkpoint.json, artifacts/smoke/training_log.json, artifacts/smoke/eval.json, artifacts/smoke/verification.json

## Tranche 2: synthetic data scale and longer training

Date: 2026-12-17 (America/New_York). Local build in ~/workspace/freedback-llm/. No GitHub writes, no deploys, no spend, no external APIs, and no private data in this tranche.

Writing blocker: Slashy Prose was not run for this section or the README update, because the task scope barred external API calls and Prose is a hosted external service. The local sujay-voice lint was run on this report and the README. A Prose pass is still owed before this text is used as writing for Sujay anywhere else.

Tranche 1 named two bottlenecks that were possible with no spend: data scale and training length. This tranche attacked both and kept the rest fixed. Same smoke architecture and 984,192 parameters. Same vocab size 1024, context 512, batch size 4, and learning rate 0.003. Same greedy held-out eval with a 192 token cap. The original 12 held-out seed examples stayed held out and untouched. They were never trained on and never seen by the tokenizer. data/seed_sft.jsonl was not modified.

### Synthetic dataset

scripts/generate_synthetic.py builds data/synthetic_v2.jsonl programmatically. It combines 42 product domains with 54 issue archetypes across all 8 intents. Feedback styles include plain, reported, vague, messy with light typos, question form, and short. Severity wording in the feedback usually matches task priority. Confidence runs from 0.53 to 0.93 and drops for vague, messy, and multi-issue rows.

The file has 4,000 unique examples: 3,600 train and 400 held out. Every row is labeled synthetic in input.source, with values like synthetic_email and synthetic_support_ticket. The row schema allows exactly id, split, input, and output, so source is the honest label slot. Feedback strings are unique within the file and disjoint from all 72 seed rows. Held-out seed scenario vocabulary is blocklisted in the generator and checked in tests, so the synthetic rows do not copy or paraphrase the 12 held-out scenarios.

Task counts fix the tranche 1 weakness directly. There are 1,680 single-task, 1,458 two-task, and 862 three-task examples, so 58 percent are multi-task. Tranche 1 had one multi-task row in 72. Intent counts run from 346 design_change to 690 bug_report. All 7 task types appear, led by frontend at 2,123 of 7,182 tasks. Priorities are 1,086 low, 3,031 medium, 2,507 high, and 558 urgent. Clarifying questions appear in 2,323 examples and missing_information in 2,246, with both empty in the rest. Project context is empty in 435 examples. Every output validates against src/freedback_llm/schema.py, and data/dataset_schema.json now documents the synthetic file next to the seed spec.

Synthetic template data teaches format and some cue to intent and task mapping. It does not teach real-world generalization. The combinations are sometimes semantically odd, because domains and issue archetypes combine freely. The phrasing comes from 54 archetypes, so a good synthetic score would only prove the model learned the templates. The seed held-out score below is the number that matters, and even that is only 12 examples.

### Training

A fresh smoke-size model trained on the 60 seed train rows plus synthetic train rows. The tokenizer reached vocab 1024 from a deterministic sample of 500 training rows only, 60 seed train and 440 synthetic train, in 62.6 seconds. The naive BPE trainer scans the whole corpus per merge, so training it on all 3,660 rows would have taken far longer than the training itself. Sixteen synthetic train rows encoded past the 512 token context and were excluded, with their ids logged in artifacts/tranche2/training_log.json. That left 3,644 training examples, mean sequence 295 tokens, max 511, with 759,407 supervised tokens. Tranche 1 had 7,582 supervised tokens.

Step time was measured on real batches before training. The median was 5.47 seconds a step, slower than tranche 1 because synthetic sequences are longer. Against a 3,000 second training budget that planned 500 steps. Training ran all 500 steps in 2,691 seconds, 44.9 minutes of CPU training, batch size 4, warmup 20, cosine decay to 10 percent. It saw 2,000 examples, about 0.55 of an epoch over the training set. Checkpoints saved every 50 steps with optimizer state, and the run trained in 50 step chunks through the resume path, so resume is exercised, not just claimed. Artifacts are under artifacts/tranche2/.

Loss moved a lot on synthetic data and barely on seed data. Synthetic train sample loss ended at 1.008 and synthetic held-out sample loss at 1.116, both on 100 row samples in the training log. Seed held-out loss went from 6.954 to 5.791, perplexity 327.5. Tranche 1 went from 6.957 to 5.852, perplexity 348.0. So the final seed held-out loss is only slightly better than tranche 1.

The curve inside the run is the honest warning. Seed held-out loss was 5.178 at step 100, then rose at every check: 5.299 at 200, 5.565 at 300, 5.738 at 400, and 5.791 at 500. Train batch loss kept falling over the same span, with a mean of 1.186 over the last 50 steps. More synthetic training after step 100 pulled the model toward the template distribution and away from the seed distribution. The 60 seed train rows are 1.6 percent of the training mix, and it shows.

### Eval against tranche 1

Held-out generation eval ran all 12 original held-out examples, greedy, max 192 new tokens, exactly as tranche 1. JSON parseable rate 1.0, up from 0.0. Schema valid rate 0.417, 5 of 12, up from 0.0. Intent exact rate 0.083, 1 of 12, up from 0.0. Task count exact rate 0.333, 4 of 12, up from 0.0. Held-out loss 5.791 and perplexity 327.5, against tranche 1 at 5.852 and 348.0.

Format is learned. Usefulness is not. The raw outputs are complete JSON objects with the right keys, but summaries and titles are template fragments that usually do not address the feedback. Intent is wrong in 11 of 12. Schema failures are mostly structure drift late in the object, with task keys leaking to the top level or clarifying_questions going missing. A schema-valid answer here is still not a useful task list, and nobody should ship it to a client.

The synthetic-on-synthetic eval is labeled separately in artifacts/tranche2/eval_synthetic.json and must not be confused with the seed score. On a 100 row sample of synthetic held-out rows, loss was 1.072 with perplexity 2.92. Greedy generation on 12 of those rows gave JSON parseable 0.583, schema valid 0.0, intent exact 0.0, and task count exact 0.0. Five synthetic held-out rows were over context and excluded from that sample pool, with the count reported in the eval file. Multi-task synthetic outputs are longer, so they drift or hit the 192 token cap more often. Low synthetic loss with zero schema-valid generations is exactly why synthetic scores cannot stand in for real evals.

### Service verification and tests

End-to-end verification loaded the tranche 2 checkpoint and started the real HTTP service on an ephemeral local port. GET /health returned 200 with checkpoint_step 500, parameter_count 984192, training_stage synthetic_sft_tranche2, and production_ready false. POST /v1/translate with the first held-out example returned 200, because that greedy output happens to validate. The content is still template fragments, so the 200 proves the contract path works, not that the answer is good. An empty feedback request returned 400. There is still no fallback anywhere in the path. Details are in artifacts/tranche2/verification.json.

Tests: 56 unittest tests passed in 3.723s. That is the 47 tranche 1 tests plus 9 new ones covering synthetic schema validity, synthetic source labeling, uniqueness and seed disjointness, held-out vocabulary absence, vocabulary and task count coverage, optional field variation, generator determinism, split sizes, the shipped synthetic file contract, and chunked training with stop_step, checkpoint, and resume.

### What still blocks powering Freedback

Data quality is now the binding constraint, ahead of raw data scale. Synthetic templates saturated: synthetic loss is near 1.1 while seed intent accuracy is 1 of 12, and longer synthetic training made seed held-out loss worse after step 100. The next lever is a real corpus with licensing or consent sorted out, ideally seed-style examples at scale, with the seed rows upweighted and early stopping judged on the seed held-out curve. More synthetic rows of the same templates will not fix semantics.

The rest of the tranche 1 list still stands. A PyTorch or JAX port with GPU training, mixed precision, and a KV cache is required before any serious run, because NumPy CPU training took about 5.4 seconds a step at smoke size and generation recomputes the full sequence for every token. A bigger held-out set that stays held out, longer training on real data, and human eval on task quality, not just schema validity, are still required. Serving work for latency, auth, rate limits, and observability is still open. The decision with Developer on where the checkpoint lives and how Freedback calls it is still open. Until those exist, Freedback should not ship this checkpoint to users, and production_ready stays false.

### Tranche 2 files

configs/tranche2.json
data/synthetic_v2.jsonl, data/dataset_schema.json (synthetic_v2 section added)
scripts/generate_synthetic.py, scripts/train_tranche2.py, scripts/evaluate_synthetic.py
src/freedback_llm/training.py (stop_step chunking for checkpointed, resumable runs)
tests/test_synthetic_generator.py
artifacts/tranche2/tokenizer.json, artifacts/tranche2/checkpoint.npz, artifacts/tranche2/checkpoint.json, artifacts/tranche2/training_log.json, artifacts/tranche2/dataset_stats.json, artifacts/tranche2/eval.json, artifacts/tranche2/eval_synthetic.json, artifacts/tranche2/verification.json

## Tranche 3: diverse seed-style corpus, seed upweighting, early stopping, PyTorch port, quality rubric

Date: 2026-12-17 (America/New_York). Local build in ~/workspace/freedback-llm/. No GitHub writes, no deploys, no spend, no external APIs, and no private data in this tranche. Sujay approved this build on Dec 17, 2026 at 10:34pm ET.

Writing blocker: Slashy Prose was not run for this section or the README update, because the task scope barred external API calls and Prose is a hosted external service. The text here is plain local technical copy with verified numbers. It still needs the normal Prose pass before it is used as writing for Sujay anywhere else. The local sujay-voice lint was run on this report and the README.

### Corpus v3

Tranche 2 failed by template saturation, so tranche 3 did not crank the same generator. scripts/generate_corpus_v3.py is a new generator: 69 scenario families across 24 domains (healthcare admin, legal ops, education, hospitality, logistics, retail ops, finance ops, nonprofits, trades, creators, B2B SaaS admin, consumer mobile, marketplaces, internal IT, and more), 3,842 distinct scenarios, and surface transforms for tone and noise: clean, terse, rambling, angry, polite, formal, typo noise, and voice-to-text garble with fillers, homophones, and run-ons. 1,835 rows (14.3 percent) are deliberately vague or ambiguous, and their gold outputs carry clarifying questions and missing_information with confidence at or below 0.58. 451 rows are conflicting requests, and their gold outputs keep both tasks and ask which instruction takes precedence. 4,351 rows (34.0 percent) are multi-task.

The corpus is 12,800 rows: 10,170 train in data/corpus_v3.jsonl, 1,414 held out in the same file, and 1,216 dev in data/corpus_v3_dev.jsonl. Dev lives in its own file because the dataset loader originally accepted only train and heldout; load_dataset now accepts dev as well. Scenario keys are encoded in row ids and never cross splits: scenario overlap between splits is 0. Feedback overlap with all 72 seed rows is 0, exact and normalized. Held-out seed scenario vocabulary is blocklisted, with 0 hits across all 12,800 rows. Intent coverage runs from bug_report at 4,501 down to design_change at 308, which is a real skew worth fixing next time. Sampled token lengths with the tranche 2 tokenizer peak at 475, inside the 512 context, and training confirmed 0 rows over context. Full counts are in artifacts/tranche3/dataset_stats.json.

### Training with upweighting and early stopping

Same smoke architecture, 984,192 parameters, vocab 1024, context 512, batch size 4, learning rate 0.003. The training pool was 10,770 examples: the 10,170 corpus train rows plus the 60 original seed train rows repeated 10 times, so the hand-authored examples were upweighted instead of drowned. Mean sequence was 257 tokens, max 444, with 1,689,699 supervised tokens across the unique rows. The tokenizer trained on 600 training rows only in 189.3 seconds. Median measured step time was 4.07 seconds. The plan allowed up to 800 steps; early stopping was keyed to the original 12-example seed held-out loss, evaluated every 50 steps, with patience of 4 non-improving evals.

Seed held-out loss by step: 5.618 at 50, 4.851 at 100, 4.763 at 150, 4.756 at 200, then 4.937, 4.937, 5.064, and 5.023 at 250 through 400. Training stopped at step 400 under the patience rule, and the deliverable checkpoint is the best one, step 200, seed held-out loss 4.7563, perplexity 116.3. Training wall time was 2,316 seconds. One warning from the curve: corpus dev sample loss kept falling the whole run, reaching 1.789 at step 400, while seed held-out loss rose after step 200. The two distributions pull apart as training continues, which is exactly why the stop was keyed to the seed set and not the corpus.

### Eval against tranche 2, and the honest problem

On loss, this is a clear win. Seed held-out loss 4.756 against tranche 2 at 5.791 for its final checkpoint and 5.178 for its best. On greedy generation over the same 12 held-out examples with the same 192 token cap, this tranche is worse. JSON parseable rate 0.667 against tranche 2 at 1.0. Schema valid 1 of 12 against 5 of 12. Intent exact 0 of 12 against 1 of 12. Task count exact 1 of 12 against 4 of 12. The step 400 checkpoint was worse still (parseable 0.5, schema valid 0 of 12), so the early-stopped checkpoint is genuinely the better one; the regression is not a checkpoint-selection artifact.

The read: token loss and generation quality have diverged at this scale. Tranche 2's rigid templates made the JSON shape easy to complete greedily, even though the content was fragments. Corpus v3's varied wording and shorter, less formulaic outputs raised the format burden on a 984,192 parameter model, and the model now spreads probability well (better loss) without reliably finishing valid JSON (worse generation). Loss is not a quality metric at this size, and this tranche is the proof. The binding constraint is now model capacity and decoding, not data variety alone.

### Quality rubric eval

src/freedback_llm/quality.py scores generated outputs on task quality, not just schema: intent fit, task coverage, actionability, clarification handling, and grounding, 0 to 2 each, 10 total, with a written rubric. An output that does not parse or validate scores 0. scripts/evaluate_quality.py ran it on the best checkpoint. Mean total on the 12 seed held out was 0.33 of 10, on a 48 row sample of corpus held out 0.23, and on a 24 row dev sample 0.42. Valid outputs were 1 of 12, 4 of 48, and 3 of 24, which is why the means sit near zero: the rubric cannot reward content the model never produced in valid form. The review artifact at artifacts/tranche3/quality_review.md and .json holds every raw output next to its gold answer and scores, so a human can check the scoring instead of trusting it. No human has scored these outputs yet; the rubric is an automated proxy and the report says so.

### PyTorch port

The port attempt succeeded. Disk before: 250G total, 6.6G used, 243G available. A venv at .venv-torch installed CPU-only torch 2.16.0+cpu from the PyTorch CPU wheel index inside the bounded attempt (one install command was interrupted by a runtime restart and rerun once, unchanged; no other indexes were tried). pytorch_port/model_torch.py implements the same architecture (RMSNorm, RoPE, causal attention, SwiGLU, tied embeddings) on the project's own ModelConfig, and pytorch_port/train_smoke.py trains it with AdamW and the same schedule and loss masking. Parameter parity is exact: 984,192 in both backends. A 40 step CPU smoke run on the 60 seed train rows took loss from 6.9549 to 6.1254, with a 29.19 second training loop. No GPU is available in this VM and none is claimed. Still missing on the port: weight-level forward parity against the NumPy model, checkpoint interop with the .npz format, full training and eval entry points, and tests. Details in artifacts/tranche3/pytorch_attempt.json.

### Verification and tests

End-to-end verification loaded the best checkpoint (artifacts/tranche3/best) into the real HTTP service. GET /health returned 200 with checkpoint_step 200, parameter_count 984192, training_stage seed_style_corpus_sft_tranche3, and production_ready false. POST /v1/translate on the first held-out example returned 502 model_output_invalid after the agent's retries, with no fallback. An empty feedback request returned 400. Details in artifacts/tranche3/verification.json.

Tests: 76 unittest tests passed. That is the 56 from tranche 2 plus 15 corpus v3 tests (schema validity, uniqueness, seed disjointness, scenario disjointness, blocklist absence, split minimums, ambiguous and conflict contracts, determinism, stats consistency) and 5 quality tests (rubric scoring, invalid output zero, clarification penalty, dev split loading).

### Still missing before this can power Freedback

Model capacity is the binding constraint now. The dev config (97.5M parameters) on the finished PyTorch backend is the next real lever, with GPU time when it exists; the NumPy backend and the 984K smoke size have taught what they can. Constrained or grammar-guided decoding would attack the format failures directly and is worth testing against the same eval. The corpus intent skew (bug_report 4,501 against design_change 308) should be rebalanced, and the review artifact needs an actual human scoring pass before quality claims mean anything. A real consented corpus is still missing. Serving work for latency, auth, and rate limits is still open, and the checkpoint hosting decision with Developer is still open. production_ready stays false, and Freedback should not ship this checkpoint to users.

### Tranche 3 files

configs/tranche3.json
data/corpus_v3.jsonl, data/corpus_v3_dev.jsonl
scripts/generate_corpus_v3.py, scripts/train_tranche3.py, scripts/evaluate_quality.py
src/freedback_llm/quality.py
pytorch_port/model_torch.py, pytorch_port/train_smoke.py
tests/test_corpus_v3.py, tests/test_quality.py
artifacts/tranche3/dataset_stats.json, artifacts/tranche3/training_log.json, artifacts/tranche3/best/ (early-stopped checkpoint at step 200 plus tokenizer), artifacts/tranche3/eval.json (written into artifacts/tranche3/best/eval.json by the evaluator), artifacts/tranche3/last_eval/, artifacts/tranche3/quality_review.json, artifacts/tranche3/quality_review.md, artifacts/tranche3/verification.json, artifacts/tranche3/pytorch_attempt.json

## Tranche 4: full PyTorch pipeline, constrained decoding, corpus v3.1, dev-config feasibility, LangChain and LangSmith hooks

Run Dec 20, 2026. The governing direction for this tranche, in Sujay's words from Dec 16, is that this stack is the first build of his own reusable AI and ML infrastructure: his code, his training, his serving, on his own cloud or hardware, with other projects reusing it later. It is not a wrapper around a third-party LLM API. The PyTorch code finished here is config-driven for that reason: nothing in pytorch_port/ knows a Freedback-specific size, and the checkpoint format, training loop, and inference class work for any config the project defines. Slashy Prose was not run on this report section, because this tranche's scope bars external model API calls; the local sujay-voice lint was run instead, the same as prior tranches, and code was not voice-rewritten.

### PyTorch pipeline, finished

pytorch_port/ now has real entry points instead of a smoke script. common.py holds the torch checkpoint format (checkpoint.pt plus checkpoint.json with format_version 2 and backend torch-cpu, refused by the NumPy loader and vice versa), the NumPy to torch weight mapping, the weighted completion-only loss, and loss evaluation. train_torch.py is the config-driven trainer: corpus plus seed upweighting, thin-intent extra copies, early stopping on the original seed held-out loss, a wall-clock budget, and throughput and peak-memory logging. inference_torch.py provides TorchInference with generate and health, evaluate_torch.py runs the same headline eval as the NumPy path, verify_torch.py serves a torch checkpoint through the shared HTTP service, and parity_check.py compares the two backends weight by weight.

Parity is proven, not assumed. The tranche 3 best NumPy checkpoint (984,192 parameters, step 200) was mapped into the torch model: parameter counts equal, parameter names match exactly, logits max abs diff 1.12e-05 and mean abs diff 6.09e-07 on a shared batch, argmax agreement 1.0. Details in artifacts/tranche4/parity.json. The NumPy path stays the reference implementation and its tests stay green.

One real bottleneck was found and fixed on the way. Bulk-encoding the training pool with the reference BPE encoder did not finish 6,953 rows in 7 minutes, because the reference encode rescans every adjacent pair after each merge round. common.encode_fast does the same algorithm with a linked list and a heap keyed by merge rank, and tests/test_encode_fast.py pins it token for token equal to the reference encoder on the seed rows, on corpus rows, and on edge cases. With it, the full pool encoded in under 100 seconds.

### Corpus v3.1: the intent skew, rebalanced

scripts/rebalance_corpus.py builds corpus v3.1 from v3 with per-split, per-intent caps (train 1,000, held out 150, dev 150), deterministic evenly spaced downsampling, rows only dropped and never moved between splits, and 24 new hand-authored scenarios for the thin intents (design_change, accessibility, performance, integration, 6 each) in 3 surface variants each, 72 new rows, scenario-disjoint from everything else. The original 12 held out are untouched.

Train split, before and after. bug_report 3,568 to 1,000. feature_request 2,403 to 1,000. ux_improvement 1,926 to 1,000. content_update 896 to 896. integration 433 to 445. performance 418 to 430. accessibility 282 to 294. design_change 244 to 256. Across all splits the ratio between the largest and smallest intent went from about 14.5 to 1 down to about 3.9 to 1. Totals: v3 was 12,800 rows (10,170 train, 1,414 held out, 1,216 dev); v3.1 is 6,881 rows (5,321 train, 815 held out, 745 dev). The rebalance trades raw volume for balance, and the training pools below added extra copies of the four thin intents on top. Full counts in artifacts/tranche4/corpus_v31_stats.json.

### Constrained decoding

src/freedback_llm/constrained.py implements a byte-level schema automaton for the exact output grammar: the fixed key order the serializer emits, the priority enum, the confidence grammar (0, 0.x, or 1.0 only, so 1.5 and 01 cannot be emitted), non-empty strings, and at least one task. generation.py gained a constrained flag on both the NumPy and torch paths; at each step, logits for tokens that cannot legally continue the document are masked out. It constrains format only. It cannot invent content, and it does not make a weak model's words good.

tests/test_constrained.py carries 15 tests: all 72 gold completions and every one of their prefixes are accepted by the automaton, and corruptions are rejected (wrong key order, a priority outside the enum, confidence 1.5, confidence 01, an empty summary, an empty tasks array, a raw control byte). A random-weights model generating under the constraint can only emit token sequences the automaton accepts.

The honest limit showed up in eval. The constraint guarantees that a completed generation is valid JSON in the contract shape. It does not guarantee completion inside a token budget: at the standard 192-token eval budget, the smoke model's constrained generations on the seed 12 were valid prefixes that rambled inside strings and hit the cap mid-document, so the parseable rate there is 0.0. A completion probe at a 512-token budget on the same checkpoint finished the document (1,055 characters) and the output validates against validate_translate_output (artifacts/tranche4/completion_probe.json). Format is now a solved problem by construction; finishing inside a budget and saying something true are model problems, and they are still open.

### Smoke config on torch, with the tranche 3 comparison

The smoke architecture (984,192 parameters) was trained on the torch backend with corpus v3.1, the seed upweighted 10 times, and thin-intent extra copies: pool 7,346, planned 800 steps, early stopped at step 375, best step 225, train wall 175 seconds, median step 0.41 seconds, peak memory 537.9 MB, 916,577 supervised tokens on unique rows.

Headline comparison on the original 12 held out, against tranche 3's best checkpoint (NumPy, step 200):

- Seed held-out loss: 4.7332, against tranche 3 at 4.756. A small win, and it is the metric early stopping selects on.
- Corpus held-out sample-100 loss 2.4139; dev sample-100 loss 2.6256.
- Seed 12 generation, unconstrained: JSON parseable 0.25, schema valid 0 of 12, intent exact 0, task count exact 0, quality rubric mean 0.0 of 10. Tranche 3 was parseable 0.667, schema valid 1 of 12, intent 0, task count 1 of 12, quality 0.33. Raw generation regressed against tranche 3 even though the loss improved. This is a different run (torch backend, rebalanced corpus, best step 225), not a controlled ablation, and the report does not pretend otherwise.
- Seed 12 generation, constrained, 192-token budget: all 0.0, for the budget reason above.
- Corpus held out, constrained, 48 rows: schema valid 8 of 48 (0.167), intent exact 0.0, task count exact 0.042, quality mean 0.25 of 10.
- Dev, constrained, 24 rows: schema valid 6 of 24 (0.25), intent exact 0.042, task count exact 0.125, quality mean 0.67 of 10.

Raw outputs sit next to gold answers in artifacts/tranche4/smoke_torch/eval.json and eval.md. The quality rubric is the same automated proxy as tranche 3; no human has scored any of these outputs, and nothing here claims otherwise. The read is the same as tranche 3, sharper: at 984K parameters the model spreads probability well and writes gibberish. Loss keeps improving while generation stays unusable. Capacity is the binding constraint, which is what the dev run below was for.

### Dev config on torch: pipeline proven, training not feasible in this VM

The dev architecture (d_model 768, 12 layers, 12 heads, d_ff 2048, context 2048) was trained on the torch backend with a tokenizer trained for it: 1,260 corpus rows reached vocab 15,960 in 2,392.6 seconds of tokenizer training, stopping 424 merges short of 16,384 at the minimum pair count of 2, so the run's config uses vocab 15,960 and the parameter count is 97,211,136 instead of 97,536,768 (the difference is exactly the 424 unlearned embedding rows times 768). Sequences are short under this tokenizer (sample mean 59 tokens, max 161), which is the one piece of good news for compute.

The run: 60 steps at batch size 2, learning rate 0.0006, same pool of 7,346, early stopping keyed to seed held-out loss with patience set high enough not to bind. It completed end to end. Steps actually run: 60 of 60 planned, 120 examples seen, median step 2.99 seconds, train wall 447.2 seconds, total wall 608.4 seconds, peak memory 3,463.7 MB. Seed held-out loss went from 9.809 before training to a best of 9.5436 at step 60, still descending when the run stopped; corpus dev sample-100 went 9.8339 to 9.0442 and corpus held-out sample-100 9.8134 to 9.1082 at the best checkpoint.

That is a pipeline proof, not a trained model, and the numbers say why. 120 examples is 1.6 percent of one epoch of the pool. One full epoch at batch 2 is 3,673 steps, roughly 3 hours of step time alone at the measured rate on this VM, before eval overhead, and the smoke config needed 225 steps at batch 4 just to reach 4.73 at one ninety-seventh of the size. A loss of 9.54 against a uniform baseline of about 9.68 for this vocab means the dev checkpoint is still near random; running the generation eval on it would measure noise, so it was not run, and its serving check below is a contract check only. The exact blocker is compute: this VM is CPU-only, cell-shared at roughly 1.5 cores, with about 8 GB of RAM (the run peaked at 3.46 GB, so memory fits; time does not). What unblocks it: any single modern GPU (the model and optimizer state are about 1.6 GB in fp32, so even an 8 GB card fits it with room to spare), or a many-core CPU box at roughly 10 to 20 times this VM's effective throughput. On either, this same command trains the dev config for real with no code changes. Artifacts in artifacts/tranche4/dev_torch/ (training_log.json, best/).

### Serving and contract

pytorch_port/verify_torch.py served the tranche 4 smoke checkpoint through the shared HTTP service in constrained mode. GET /health returned 200, backend torch-cpu, checkpoint step 225, production_ready false. POST /v1/translate on the first held-out example returned 502 model_output_invalid: constrained generation at the service's token budget did not complete a document across the agent's attempts, and no fallback was substituted. An empty feedback request returned 400. The raw constrained output begins as valid contract JSON and rambles inside a string, which matches the eval finding exactly. Details in artifacts/tranche4/smoke_torch/verification.json. The dev checkpoint's contract check (artifacts/tranche4/dev_torch/verification.json): /health 200 with 97,211,136 parameters and production_ready false, empty feedback 400, and /v1/translate returned 200 on a sampled agent attempt that completed a schema-valid document. That needs stating carefully: the greedy constrained raw output rambles ("from the" repeated to the token cap), and the validated response is stitched corpus fragments that are semantically incoherent. A near-random model occasionally finishing the format is the constraint and the retry loop working, not the model working. The response shape is unchanged and ready for Developer's shadow-mode comparison against the current OpenAI path in Freedback-; that wiring is Developer's, and nothing in the integration folder or any repo was touched by this tranche.

### LangChain adapter and LangSmith hooks

Added Dec 20, 2026 at Sujay's direction ("can wee pls usee langsmith or langchain for any work"), without changing the model story: LangChain is the agent framework, the model stays his.

Installed into .venv-torch: langchain 1.7.0, langchain-core 1.9.5, langsmith 0.18.0 (langgraph arrived as a langchain dependency and is unused). No install blocker.

integrations/langchain/freedback_langchain.py provides FreedbackChatModel, a LangChain BaseChatModel whose only job is calling the Freedback service (POST /v1/translate, GET /health): the last human message becomes the feedback, a system message becomes project_context, and the reply is the service's contract JSON, with the parsed contract also in response_metadata. A 502 from the service raises FreedbackServiceError; nothing substitutes another model's answer. There is no OpenAI, Anthropic, or Google class anywhere in the integration, and no provider key of any kind. build_translate_chain composes the intended LCEL shape (request dict to messages to the chat model to a JSON parser) so future agent chains are built in LangChain style while every model call still lands on his service.

integrations/langchain/tracing.py holds the LangSmith hooks, behind flags, default off. Tracing is enabled only when a tracing flag (LANGSMITH_TRACING or LANGCHAIN_TRACING_V2) is on AND LANGSMITH_API_KEY (or LANGCHAIN_API_KEY) is present in the environment. With either missing, get_client returns None, make_trace_sink returns None, maybe_traceable returns the function unwrapped, run_langsmith_eval returns None, and no LangSmith client is constructed. tests/test_langchain_adapter.py proves that by rigging client construction to raise and confirming nothing calls it, and proves the adapter against a local stub server (health, invoke, chain parsing, and the 502 raising instead of falling back). The adapter tests run in the venv: 10 tests, all passing. No account was created by this work, no key was handled, and no trace or dataset was sent anywhere.

Configuration, set by Sujay on Dec 20, 2026 and written into .env.example plus the config loader in tracing.py (load_project_env, which scripts/serve.py now calls; values already in the real environment win): LANGSMITH_ENDPOINT is https://aws.api.smith.langchain.com, LANGSMITH_AGENT_ID is freedback, LANGSMITH_AGENT_ENVIRONMENT is local. These are non-secret routing values. Key status, verified live by the main chat through the custom.langsmith connector on Dec 20, 2026: the key Sujay saved in secure storage belongs to the AWS deployment. GET /api/v1/workspaces returns 200 on aws.api.smith.langchain.com (personal workspace "Workspace 1", Admin role) and 403 on api.smith.langchain.com, so the configured endpoint is the correct one. The build itself does not contain or read the raw key; the runtime environment supplies LANGSMITH_API_KEY when tracing is enabled, and this code only checks for its presence.

When Sujay turns it on later, the setup is: put LANGSMITH_API_KEY in the environment, set LANGSMITH_TRACING to true, and run the service or the adapter as usual. Following the langchain-agent-tracing skill (which replaced the deprecated langsmith-trace skill at Sujay's direction): LangChain runs trace automatically once tracing and the destination are configured; agent runs through the agent layer's trace_sink create one LangSmith run per translate, tagged with the agent id freedback and the environment local, with the request hash as the thread key for this single-shot API. Do not set LANGSMITH_PROJECT, LANGCHAIN_PROJECT, or LANGCHAIN_SESSION in the same runtime as the agent addressing; legacy project destinations and agent addressing must not be combined. run_langsmith_eval is structured to upload an eval set as a LangSmith dataset and run an experiment with an intent-exact evaluator the day a key is present; it has never run, because it only runs when tracing is enabled.

What traces would contain: for adapter runs, the LangChain-standard payload (messages in, contract JSON out, run metadata). For agent-sink runs, only the agent trace's own fields: the request SHA-256 hash (never the raw feedback), success, attempt count, durations, and per-attempt error codes. Raw feedback and raw model text are not in the agent trace and are not forwarded by the sink. Privacy note, plainly: LangSmith is a hosted cloud. When tracing is enabled, trace payloads leave this machine for LangSmith's servers, and adapter traces would include client feedback text. LANGSMITH_HIDE_INPUTS and LANGSMITH_HIDE_OUTPUTS exist as process-wide redaction controls and are documented in .env.example. That is why the default is off and turning it on is Sujay's explicit choice.

### Verification and tests

Suites, all green. System Python (PYTHONPATH=src python3 -m unittest discover -s tests): 109 tests ran, OK, 18 skipped; the skips are the venv-only suites (torch port, fast encoder, LangChain adapter), which skip cleanly without their packages. In .venv-torch: tests.test_torch_port 4 tests OK (tiny-config parity, weight-mapping forward parity, checkpoint round trip, torch constrained generation), tests.test_encode_fast 4 tests OK, tests.test_langchain_adapter 10 tests OK. Plus the 15 constrained-decoding tests, which run under system Python and are part of the 109. Baseline was 76 passing in tranche 3.

### Still missing before this can power Freedback

Compute is now the whole bottleneck. The pipeline trains, evaluates, constrains, and serves the 97.2M dev config end to end, and this VM cannot train it past a proof. A GPU run of train_torch.py on the dev config is the next real step, on Sujay's hardware or cloud when he chooses it. After capacity: generation budget behavior (constrained decoding completes documents, but the service budget and the model's rambling inside strings need a length strategy), a human scoring pass over the review artifacts (still never done), a real consented corpus, and serving hardening (latency, auth, rate limits). production_ready stays false.

### Tranche 4 files

configs/tranche4_smoke_torch.json, configs/tranche4_dev_torch.json
data/corpus_v31.jsonl, data/corpus_v31_dev.jsonl
scripts/rebalance_corpus.py, scripts/train_dev_tokenizer.py
src/freedback_llm/constrained.py, src/freedback_llm/generation.py (constrained flag)
pytorch_port/common.py, pytorch_port/train_torch.py, pytorch_port/inference_torch.py, pytorch_port/evaluate_torch.py, pytorch_port/parity_check.py, pytorch_port/verify_torch.py
integrations/langchain/freedback_langchain.py, integrations/langchain/tracing.py
.env.example
tests/test_constrained.py, tests/test_torch_port.py, tests/test_encode_fast.py, tests/test_langchain_adapter.py
artifacts/tranche4/corpus_v31_stats.json, artifacts/tranche4/parity.json, artifacts/tranche4/dev_tokenizer16k.json, artifacts/tranche4/completion_probe.json, artifacts/tranche4/smoke_torch/ (training_log.json, best/, eval.json, eval.md, verification.json), artifacts/tranche4/dev_torch/ (training_log.json, best/, verification.json)

## Tranche 5 (preparation): portable GPU bundle, one-step Colab launch

Prepared Dec 20, 2026. This tranche is preparation only: no GPU training was run, nothing was rented, no account was created, and nobody signed in. Sujay approved tranche 5 on Dec 20, 2026 and chose the route himself: a cloud GPU for now (he will likely buy a GPU later; his PC is a backup option, but it was offline with an unknown GPU at preparation time, so nothing here plans around it). LangChain and LangSmith offer no training compute. The practical free route is Google Colab's free tier (T4), with Kaggle Notebooks as the alternate free route and a rented GPU box as a paid fallback that needs his budget approval. The Colab sign-in is Sujay's own step (noted in memory as his Dec 20 daytime step); the bundle is built so that training starts in one step the moment a GPU is reachable. Slashy Prose was not run on this report section, because this tranche's scope bars external model API calls; the local sujay-voice lint was run instead, the same as prior tranches.

### The bundle

gpu-bundle/ (8.9 MB, 41 files) is a self-contained copy of everything training and eval need, laid out to mirror the repo so the project's own path logic works unchanged: src/freedback_llm/, pytorch_port/, scripts/evaluate_quality.py, and integrations/langchain/tracing.py are unmodified copies; configs/ holds the dev config and the smoke config; data/ holds seed_sft.jsonl, corpus_v31.jsonl, and corpus_v31_dev.jsonl; tokenizer/ holds dev_tokenizer16k.json (byte-identical to the tokenizer inside the tranche 4 dev checkpoint) and the smoke tokenizer. New entry points at the bundle root: run_training.py, run_eval.py, run_all.py, plus requirements.txt, .env.example (non-secret LangSmith routing values only), the bundle README with the launch card, and freedback_tranche5_colab.ipynb. All bundle paths resolve relative to the bundle folder, never the caller's working directory.

### What the bundle adds over the repo trainer

pytorch_port/train_torch.py is CPU-only: no device selection, no mixed precision, no periodic checkpoint, no resume. run_training.py keeps its discipline exactly (same config, same pool construction, same per-step batch RNG seeded [seed, step, 0], same AdamW and cosine schedule via learning_rate_at, same early stopping on the seed held-out loss with the 0.005 improvement threshold, patience, and minimum steps) and adds: CUDA device selection (--device auto uses CUDA when available; --device cuda refuses to start without a GPU instead of silently training on CPU); fp16 autocast with GradScaler on CUDA (--amp auto; bf16 and off available; the loss is still computed in float32, the same form as common.weighted_loss); a full resume checkpoint every --checkpoint-every steps at <out>/last (model, optimizer, scaler, step, early-stopping state, history); and --resume (default on), which continues from <out>/last. Because batch sampling is seeded per step, a resumed run draws the same batches an uninterrupted run would have drawn.

Three deliberate, documented differences. The best snapshot is saved without optimizer state (372 MB instead of about 1.1 GB) because it exists for eval, serving, and the trip back from Colab; last carries the optimizer state and is the resume point. Checkpoints are written with tensors on CPU so the repo loader reads them unchanged; checkpoint.json keeps the format tag that loader requires (backend torch-cpu), and the device actually trained on is recorded in the checkpoint metadata (trained_on) and the training log. The config's grad_accum_steps of 4 has never been applied by the project trainer (tranche 4 trained at the plain batch size); the bundle mirrors the trainer, so the effective batch on the GPU run is the config's 32, not 128.

run_eval.py is evaluate_torch.py's suite on the available device, with defaults identical to the repo evaluator: losses on seed train, seed held out, corpus held out (100), and corpus dev (100); greedy generation on the original 12 seed held out with constrained decoding off and on; constrained generation on corpus held out (48) and dev (24) at 192 tokens; the quality rubric and the review markdown. run_all.py chains training and eval as separate processes (so GPU memory is released between them) and writes tranche5_results.zip holding the training log, the eval JSON and markdown, and the best checkpoint; the 1.1 GB resume state is deliberately excluded from that zip and the packaging step says so.

### Launch card (summary; the full card is the bundle README)

Zip gpu-bundle/ or copy it to Google Drive as MyDrive/freedback-gpu-bundle (recommended, so outputs persist). Open freedback_tranche5_colab.ipynb in Colab under Sujay's Google sign-in, set the runtime to a T4 GPU, and run the cells in order: GPU check, bundle in (Drive or upload), pip install, the optional LangSmith key cell, then the single run cell (run_all.py with a 3.5 hour time budget and a resume checkpoint every 250 steps), the summary cell, and the results download. Expected outputs and the return path (copy tranche5_results.zip back under artifacts/tranche5/, or hand it to the Developer chat) are written in the notebook and the bundle README. The Kaggle variant is a short note in the bundle README (bundle uploaded as a Kaggle Dataset, BUNDLE pointed at /kaggle/input, outputs under /kaggle/working, Internet toggle on for pip), not a second notebook.

Expected scale on a T4, labeled an estimate derived from tranche 4's measured CPU timings and not measured on a GPU: batch 32 at roughly 0.1 to 0.3 seconds per step with fp16 autocast, so one epoch of the 7,346-example pool (about 230 steps) takes on the order of a minute, and the config's full 20,000-step plan takes roughly 1 to 2 hours if early stopping never fires. Memory is not the constraint (model plus gradients plus AdamW state about 1.6 GB; sequences max 161 tokens). Session limits that can interrupt, as of this writing and not verified live in this session: Colab free runtimes cap at about 12 hours, idle timeout is about 90 minutes, GPU assignment is not guaranteed, and non-Drive storage dies with the runtime. The resume checkpoint every 250 steps, the trainer's own clean time-budget stop, and per-step batch seeding are the cover for all of them. Paid fallback, December 2026 pricing snapshots from published pricing pages as reported that month, not verified on the providers' own pages in this session: RunPod RTX 4090 $0.34 per hour Community and $0.89 Secure, A100 80 GB $1.19 to $1.39 Community and $2.09 to $2.19 Secure, Vast.ai RTX 4090 roughly $0.30 to $0.80 per hour; at the estimated run length the paid route is on the order of one to three dollars, and it still needs Sujay's budget approval before anything is rented.

### LangSmith in the bundle

run_eval.py can log the seed held-out set as a LangSmith dataset and experiment through integrations/langchain/tracing.py (run_langsmith_eval), following the langchain-agent-tracing skill: agent addressing with LANGSMITH_AGENT_ID freedback and LANGSMITH_AGENT_ENVIRONMENT local, the AWS endpoint Sujay's key is verified on, and no legacy project variables combined with agent addressing. It runs only when LANGSMITH_TRACING is on AND LANGSMITH_API_KEY is present in the runtime environment; the notebook sets both from a hidden getpass prompt and stores the key nowhere. No key is embedded in the bundle, and this preparation sent nothing. With no key the step reports skipped and the local eval is complete without it. This code path has never run with a real key; it is structured and gated, and it is labeled untested here and in the bundle README.

### Local verification, no GPU (exact results)

The bundle was copied to a clean directory outside the repo tree (~/tranche5-dryrun/bundle) and run there with the project's .venv-torch (torch 2.16.0+cpu), so every result below proves the package is complete on its own files.

- Training dry run: python run_training.py --out outputs/dryrun --steps 6 --batch-size 2 --eval-every 3 --checkpoint-every 3 --min-steps 2 --patience-evals 99 --time-budget-seconds 900 --device cpu --amp off. Pool 7,346 (5,321 corpus + 1,425 thin-intent extra + 10x60 seed), thin intents the same four as tranche 4, excluded over context 0. Initial losses matched tranche 4 to four decimals: seed held out 9.809, corpus dev sample-100 9.8339, corpus held out sample-100 9.8134. Resume checkpoint saved at step 3; best snapshots at steps 3 and 6; end step 6, best step 6, best seed held-out loss 9.7729, stopped_reason max_steps, train wall 147.6 seconds, median step 3.15 seconds (tranche 4 CPU: 2.99 at the same batch size), peak RSS 2,662.3 MB.
- Resume dry run: the same command with --steps 8 printed "resumed from outputs/dryrun/last at step 6 (best 9.772876462838756@6)", trained steps 7 and 8, and snapshotted a new best at step 8 (9.7580). best/ is 372 MB (checkpoint.pt 388,878,799 bytes, model only); last/ is 1.1 GB (checkpoint.pt 1,166,660,225 bytes, with optimizer state and train_state.json).
- Checkpoint compatibility: the repo's own loader (pytorch_port/common.py load_torch_checkpoint, run from the repo tree) loaded the bundle's best checkpoint unchanged: 97,211,136 parameters, step 8, optimizer payload None (model-only by design), production_ready false.
- Eval dry run: python run_eval.py --checkpoint outputs/dryrun/best --out-prefix outputs/dryrun/eval --device cpu --seed-limit 4 --corpus-sample 4 --dev-sample 4 --max-new-tokens 64 (reduced sizes are a debug aid; the defaults are the full suite). Losses: seed train 9.7447, seed held out (first 4 rows) 9.8007, corpus held out sample-100 9.4431, corpus dev sample-100 9.4305. Generation metrics all 0.0, which is the expected reading for an 8-step near-random checkpoint at a 64-token budget (constrained documents truncate, the known tranche 4 budget behavior), not an eval failure: the suite ran end to end and wrote eval.json and eval.md. LangSmith reported skipped, no key present, nothing sent. Wall 530.5 seconds, nearly all CPU generation.
- Packaging: python run_all.py --skip-train --skip-eval --out outputs/dryrun wrote outputs/tranche5_results.zip, 360.6 MB, 6 entries (training_log.json, eval.json, eval.md, best/checkpoint.pt, best/checkpoint.json, best/tokenizer.json), and printed the note that the 1,167 MB resume state is not in the zip.
- Notebook: 17 cells (9 markdown, 8 code); every code cell compiles under Python. The notebook was not executed; it needs Sujay's Google sign-in, which is his step.
- One constraint the first dry-run attempt exposed: it was pointed at this VM's /tmp, a 512 MB tmpfs, and the 1.1 GB resume checkpoint write failed mid-write with a torch.save iostream error (disk full, not a code bug). The verification above ran on a filesystem with real headroom. Colab's roughly 100 GB disk is unaffected; the launch card's only disk rule is to not point --out at a tiny filesystem.

### Still missing before this can power Freedback

The GPU run itself: launch the bundle on Colab (Sujay's sign-in), bring tranche5_results.zip back, and record the real numbers here. After that, the tranche 4 list stands: generation budget behavior, a human scoring pass, a real consented corpus, serving hardening, and Developer's shadow-mode comparison. production_ready stays false.

### Tranche 5 files

gpu-bundle/run_training.py, gpu-bundle/run_eval.py, gpu-bundle/run_all.py
gpu-bundle/freedback_tranche5_colab.ipynb, gpu-bundle/README.md, gpu-bundle/requirements.txt, gpu-bundle/.env.example
gpu-bundle/configs/, gpu-bundle/data/, gpu-bundle/tokenizer/, gpu-bundle/src/, gpu-bundle/pytorch_port/, gpu-bundle/scripts/, gpu-bundle/integrations/ (copies of the project files listed in the bundle section above)

## Tranche 6: quality and cutover readiness (no GPU)

Authorized by Sujay Dec 21, 2026 ("Do tranche six right after you do tranche five, and also I'll do Colab later"). Tranche 5's GPU run has not happened; the bundle waits on Sujay's Colab sign-in. This tranche builds everything around the coming checkpoint that does not need the GPU. Full definition, decision rule, and per-item detail: tranche6/TRANCHE6-PLAN.md. production_ready stays false everywhere.

### Adaptive generation budget

Constrained generations truncated at the fixed 192-token eval budget read as 0.0 generation metrics even where the model could finish with room. New src/freedback_llm/adaptive.py: an AdaptiveBudget policy (initial 192, doubling, hard cap 1024) wired into both inference paths through outcome-returning generation functions (generate_ids_outcome, generate_ids_torch_outcome); the legacy functions remain as wrappers and a test proves their output is unchanged. While the schema automaton is incomplete the budget grows mid-generation, continuing the same prefix and automaton state. Hitting the hard cap raises GenerationBudgetExceeded naming the cap; the service layer turns that into its existing honest HTTP 502, no fallback. The policy refuses to run unconstrained. scripts/serve.py gained --adaptive flags (adaptive serving runs constrained, the tranche 4 serving configuration), and health reports the budget block when a policy is set.

Measured (greedy, heldout-001): torch smoke step 225 truncates at fixed 192, completes under adaptive at 380 tokens (budgets 192, 384; 1,055 chars, the same deterministic text as the tranche 4 completion probe; validates), and fails honestly with the cap named at cap 256. NumPy tranche 3 best step 200 truncates at 192, fails honestly at cap 200, and with a 1024 cap still does not complete: it rambles inside a string until the 512 context fills at 445 generated tokens. The policy guarantees an honest outcome, not a completion the model cannot produce.

### Human scoring pack

tranche6/scoring/: scoring-prompts.json freezes the fixed eval set (the original 12 held-out seed examples, verbatim from data/seed_sft.jsonl). generate_outputs.py ran the tranche 3 best checkpoint over the set on CPU (greedy, 192, unconstrained): 1 of 12 schema valid, identical to the tranche 3 headline measurement on the same settings, which cross-checks the pack. scoring-sheet.csv holds 24 rows: the 12 tranche 3 rows with raw outputs and auto validity, plus 12 reserved tranche5-dev-gpu rows with empty outputs for the GPU checkpoint. Human columns (faithfulness 0-10, usefulness 0-10, notes) are empty everywhere and build_sheet.py preserves entered scores across rebuilds. SCORING-GUIDE.md carries the rubric anchors. No human has scored any output yet; that pass is Sujay's, and the cutover rule needs it.

### Serving hardening

tranche6/serving/: checkpoint_select.py picks the checkpoint with the lowest recorded held-out loss, reading both evaluator formats (heldout.loss; loss.seed_heldout.loss) and both eval placements (inside the checkpoint dir; beside it, only when the file's checkpoint field names the checkpoint). Training logs are deliberately not a ranking source, because a run's logged best loss belongs to its best checkpoint and would be misattributed to a sibling directory. Verified: artifacts/tranche3 selects best (step 200, 4.7563) over last_eval (step 400, 5.0232), the trap the Dec 20 e2e found by hand; tranche 4 torch smoke selects step 225 (4.7332); the never-evaluated tranche 4 dev run raises unranked with a listing instead of guessing. locked_inference.py serializes generation behind one lock and adds a serving block to health: in-flight (counted from call entry), requests served, last and mean latency, and a standing note with the real latency expectation (roughly 96 to 275 seconds per translate call, measured Dec 20). serve_tranche6.py composes selection, adaptive constrained inference, and the lock over the shared HTTP layer; verified live against artifacts/tranche3 (step 200 served, production_ready false).

### Shadow comparison report

tranche6/shadow_report/shadow_report.py turns a shadow-mode JSONL log into a markdown side-by-side: per call, served source, shadow output or failure kind, schema validity, latency, and the placeholder quality score imported unchanged from the shadow pack's shadow_langsmith.evaluate_output_quality. Run against the Dec 20 smoke log it reproduces the record exactly (shadow-smoke-report.md): served by current_path, schema valid, 96,292.2 ms, quality 0.497 low_quality, gibberish shown in full next to its validity so the two are never confused.

### Verification and tests

Project suite 120 tests, all passing, 21 skipped (baseline 109 and 18; +11 new adaptive tests, 3 of them torch cases that skip under system Python and pass in the venv: 11 of 11 there). Tranche 6 suite 11 tests, all passing. Venv suites unchanged and green (torch port 4, fast encoder 4, LangChain adapter 10). Shadow pack suite re-run read-only: 20 tests, all passing, 2 skipped (LangSmith-gated). No traces were sent; the LangSmith hooks stayed gated off. No GitHub pushes; everything in this tranche is local.

### Still missing before this can power Freedback

The GPU run itself (Sujay's Colab sign-in), then the staged steps in TRANCHE6-PLAN.md: fill the sheet's tranche 5 rows and get Sujay's human scores, run the checkpoint comparison, accumulate real shadow volume against the tranche 5 checkpoint, and only then the cutover decision (shadow evidence plus human scores, never schema validity alone; Sujay approves). The tranche 4 list otherwise stands: a real consented corpus is still the largest quality lever. production_ready stays false.

### Tranche 6 files

tranche6/TRANCHE6-PLAN.md
src/freedback_llm/adaptive.py, src/freedback_llm/generation.py, pytorch_port/inference_torch.py, scripts/serve.py, tests/test_adaptive_budget.py
tranche6/scoring/scoring-prompts.json, tranche6/scoring/generate_outputs.py, tranche6/scoring/build_sheet.py, tranche6/scoring/SCORING-GUIDE.md, tranche6/scoring/outputs-tranche3-best-step200.json, tranche6/scoring/scoring-sheet.csv
tranche6/serving/checkpoint_select.py, tranche6/serving/locked_inference.py, tranche6/serving/serve_tranche6.py
tranche6/shadow_report/shadow_report.py, tranche6/shadow_report/shadow-smoke-report.md
tranche6/tests/test_serving.py, tranche6/tests/test_shadow_report.py
