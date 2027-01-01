# Freedback LLM tranche 5 GPU bundle

A self-contained package that trains the Freedback LLM dev config (97,211,136 parameters, Sujay's own from-scratch tokenizer, transformer, and training code) on a GPU, evaluates it with the project's own eval suite, and packages the results to bring back. Built Dec 20, 2026 as tranche 5 preparation: tranche 4 proved the full pipeline end to end and showed this VM cannot train the dev config (CPU-only, about 1.5 shared cores; 60 steps took 447 seconds and one epoch of the pool would take about 3 hours of step time alone). This bundle makes training start in one step the moment a GPU is reachable. Nothing in here calls a third-party model API, and there are no pretrained weights.

## Launch card: Google Colab (free T4)

Sujay, or an agent working in your browser with your sign-in, follows these steps. The sign-in is yours to do; no account is created by this bundle.

1. Zip this folder (`freedback-gpu-bundle.zip`), or copy it into Google Drive as `MyDrive/freedback-gpu-bundle`. The Drive route is recommended: training outputs then survive a runtime restart.
2. Open `freedback_tranche5_colab.ipynb` (in this folder) in Google Colab, signed in with your Google account.
3. In Colab: Runtime, Change runtime type, Hardware accelerator GPU (T4), Save.
4. Run the notebook cells top to bottom. Step 0 confirms the GPU. Step 1 takes the Drive cell (Option B) or the upload cell (Option A). Step 2 installs requirements. Step 3 is the optional LangSmith key cell; skip it and nothing leaves the machine. Step 4 is the run itself: train, evaluate, zip.
5. Expected outputs, printed live: the GPU name, the data pool line (`pool 7346`), `initial loss` near 9.81 on the seed held out, then `eval step ... seed heldout loss` lines every 25 steps. Training is working when that loss falls. At the end, the summary cell prints the best step, the best seed held-out loss, and the seed-12 generation metrics.
6. Download `tranche5_results.zip` when offered (best checkpoint, training log, eval JSON, and the human review markdown). Copy it back into the project, under `~/workspace/freedback-llm/artifacts/tranche5/`, or hand it to the Developer chat, so the numbers land in BUILD_REPORT.md. On the upload route only, also run the last cell to download the resume state if training has not finished.

One run of Step 4 is the whole launch. Re-running Step 4 in a later session resumes training from the last resume checkpoint instead of starting over (Drive route, or upload route with the resume state restored).

## What runs

`run_all.py` runs `run_training.py`, then `run_eval.py` as a separate process, then writes the results zip.

Training (`run_training.py`) uses the exact tranche 4 dev discipline, from `configs/tranche4_dev_torch.json` and `tokenizer/dev_tokenizer16k.json` (vocab 15,960):

- Pool: corpus v3.1 train (5,321) plus extra copies of the four thin intents (1,425) plus the 60 seed train rows repeated 10 times, 7,346 examples total, files unchanged.
- AdamW (lr 0.0006, warmup 500, cosine to 10 percent, betas 0.9 and 0.95, weight decay 0.1, grad clip 1.0), batch 32, up to 20,000 steps.
- Early stopping on the original seed held-out loss, evaluated every 25 steps, patience 6 evals, minimum 50 steps. The best checkpoint is snapshotted the moment the loss improves.
- Batch order is seeded per step, so a resumed run draws the same batches an uninterrupted run would have drawn.

What the bundle adds over the repo trainer (`pytorch_port/train_torch.py`, which is CPU-only): CUDA device selection (`--device auto` uses the GPU when present; `--device cuda` refuses to start without one), fp16 mixed precision with a GradScaler on CUDA (the loss itself is still computed in float32; `--amp bf16` and `--amp off` exist), a resume checkpoint every `--checkpoint-every` steps at `outputs/tranche5_dev/last`, and `--resume` (on by default). All paths resolve relative to the bundle folder, not the working directory.

Three honest details. The config carries `grad_accum_steps: 4`, and the project trainer has never applied it (tranche 4 trained with the plain batch size, 2 for the dev feasibility run); this bundle mirrors the trainer, so the effective batch is 32, not 128. The `best` snapshot is saved without optimizer state, to keep the return zip near 400 MB instead of about 1.1 GB; `last` carries the optimizer state and is the resume point. Checkpoints are written with tensors on CPU so the repo's existing loader reads them unchanged; the checkpoint.json `backend` field keeps the format tag that loader requires, and the device actually trained on is recorded in the checkpoint metadata (`trained_on`) and the training log.

Evaluation (`run_eval.py`) is the tranche 4 eval suite on the available device: token-weighted loss on seed train, seed held out, corpus held out (100), and corpus dev (100); greedy generation metrics on the original 12 seed held out with constrained decoding off and on; constrained generation on corpus held out (48) and dev (24); the quality rubric (an automated proxy; no human has scored these outputs) with a review markdown of raw outputs next to gold answers. Defaults match `pytorch_port/evaluate_torch.py` exactly.

## Expected scale on a T4 (estimate)

Derived from tranche 4's measured CPU timings, labeled an estimate, not measured on a GPU in this session. Tranche 4 dev run: batch 2, median step 2.99 seconds on about 1.5 shared CPU cores, sequences short under this tokenizer (mean 59 tokens, max 161). At batch 32 on a T4 with fp16 autocast, expect roughly 0.1 to 0.3 seconds per step: one epoch of the 7,346-example pool is about 230 steps, on the order of a minute, and the full 20,000-step plan is roughly 1 to 2 hours if early stopping never fires. In practice the smoke config early-stopped at step 375 of 800, so expect the early-stopping rule or the notebook's 3.5 hour session budget to end most runs first. Memory is not the constraint: model plus gradients plus AdamW state is about 1.6 GB, and activations at these sequence lengths are a few GB at most, well inside a 16 GB T4.

## Session limits and resume

Colab free tier, as of this writing (not verified live in this session; check the notebook's troubleshooting section if behavior differs): runtimes cap at about 12 hours, idle sessions time out at about 90 minutes, GPU assignment is not guaranteed at busy times, and everything outside Google Drive is deleted when the runtime ends. The bundle is built around those limits: a resume checkpoint (full optimizer state, about 1.1 GB) is written every 250 steps in the notebook's run and after every eval, the trainer's own time budget stops a session cleanly at 3.5 hours, and resuming needs nothing but the `outputs/tranche5_dev/last` folder in place. On Drive that folder persists on its own. On the upload route, download it before the session ends (notebook, last cell) and restore it into the bundle next time.

## Kaggle variant

No second notebook is needed; the bundle runs on Kaggle Notebooks with these changes. Upload the bundle as a Kaggle Dataset (zip it, create a private dataset), enable a GPU accelerator (T4 x2 or P100) and the Internet toggle in the notebook settings (Internet is required for pip and for the optional LangSmith step). In the notebook cells, skip both Colab Step 1 cells and set `BUNDLE` to the dataset mount, `/kaggle/input/<dataset-name>/freedback-gpu-bundle` (adjust to the uploaded layout), and set the output folder to `/kaggle/working/outputs/tranche5_dev` by passing `--out /kaggle/working/outputs/tranche5_dev` in the Step 4 command, because only `/kaggle/working` persists as notebook output. The `google.colab` import cells (upload, Drive, download) do not apply; results come back through Kaggle's notebook output instead. Session limits differ (Kaggle GPU sessions run up to about 12 hours with a weekly GPU quota, as of this writing, unverified in this session); the same resume checkpoint covers an interrupted session.

## Paid fallback (needs Sujay's budget approval; nothing was rented)

If free GPUs are unavailable, the same bundle runs unchanged on a rented box: unzip, `pip install -r requirements.txt`, `python3 run_all.py` with the same flags. December 2026 pricing snapshots (from published pricing pages as reported that month; not verified on the provider's own page in this session, and prices move): RunPod RTX 4090 (24 GB) at $0.34 per hour on Community Cloud and $0.89 on Secure Cloud; RunPod A100 80 GB at $1.19 to $1.39 Community and $2.09 to $2.19 Secure; Vast.ai RTX 4090 listings roughly $0.30 to $0.80 per hour. At the estimated 1 to 2 hours for a full run, the paid route costs on the order of one to three dollars. LangChain and LangSmith offer no training compute, and Sujay's own PC remains a later option once its GPU is known and it is online.

## LangSmith (optional)

The eval can log the seed held-out set as a LangSmith dataset and experiment, through `integrations/langchain/tracing.py` and its `run_langsmith_eval`, following the langchain-agent-tracing skill: agent addressing (`LANGSMITH_AGENT_ID` freedback, `LANGSMITH_AGENT_ENVIRONMENT` local), the AWS endpoint Sujay's key is verified on (`https://aws.api.smith.langchain.com`), and no legacy project variables combined with agent addressing. It runs only when `LANGSMITH_TRACING` is on AND `LANGSMITH_API_KEY` is present in the runtime environment (the notebook's Step 3 cell sets both from a hidden prompt). No key is embedded in this bundle, read by this code beyond a presence check, or stored anywhere; with no key the step reports `skipped` and the local eval is complete without it. LangSmith is a hosted cloud, so enabling it sends the eval inputs and outputs to LangSmith's servers. This code path has never run with a real key; it is structured and gated, and it is labeled untested here and in BUILD_REPORT.md.

## Layout

- `run_training.py`, `run_eval.py`, `run_all.py`: the bundle entry points.
- `freedback_tranche5_colab.ipynb`: the Colab notebook.
- `configs/`: the dev config (and the smoke config, if a quick pipeline check on the GPU is wanted first, with `tokenizer/smoke_tokenizer.json`).
- `data/`: `seed_sft.jsonl`, `corpus_v31.jsonl`, `corpus_v31_dev.jsonl`.
- `tokenizer/dev_tokenizer16k.json`: the dev tokenizer, byte-identical to the one inside the tranche 4 dev checkpoint.
- `src/freedback_llm/`, `pytorch_port/`, `scripts/evaluate_quality.py`, `integrations/langchain/tracing.py`: unmodified copies of the project code the entry points import.
- `requirements.txt`, `.env.example`: environment. The `.env.example` carries only non-secret LangSmith routing values.

## Local verification (no GPU)

Verified locally on Dec 20, 2026, from a clean copy of this bundle outside the repo tree, using the project's `.venv-torch` (torch 2.16.0+cpu). Full detail is in the tranche 5 section of the project's BUILD_REPORT.md. Short version:

- Training dry run (dev config, CPU, batch 2, 6 steps, eval and checkpoint every 3): pool built identically to tranche 4 (7,346 examples) and the initial losses matched tranche 4 to four decimals (seed held out 9.809, corpus dev sample-100 9.8339, corpus held out sample-100 9.8134). Best seed held-out loss 9.7729 at step 6, median step 3.15 seconds, consistent with tranche 4's 2.99.
- Resume: a second invocation resumed from `last` at step 6 with the exact best state (9.772876462838756 at step 6), trained to step 8, and improved the best to 9.7580. `best` is 372 MB (model only); `last` is 1.1 GB (with optimizer state and train_state.json).
- Compatibility: the repo's own checkpoint loader (`pytorch_port/common.py`, run from the repo tree) loads the bundle's `best` checkpoint unchanged: 97,211,136 parameters, production_ready false.
- Eval dry run (reduced sizes, 64-token budget, on the 8-step checkpoint): losses computed on all four sets, generation metrics all 0.0 (expected; an 8-step checkpoint is near random and the small budget truncates constrained documents, the known tranche 4 budget behavior), LangSmith reported `skipped` with no key present, and `eval.json` plus `eval.md` were written. Wall 530.5 seconds, nearly all of it CPU generation.
- Packaging: `run_all.py --skip-train --skip-eval` produced `tranche5_results.zip` (360.6 MB) with exactly the training log, eval JSON and markdown, and the best checkpoint files.
- Notebook: all code cells compile; the notebook itself was not executed (it needs Sujay's Google sign-in, which is his step).
- One real constraint the dry run exposed: the 1.1 GB resume checkpoint needs real disk headroom. A first attempt pointed at a 512 MB tmpfs failed mid-write with an iostream error; the bundle code was not at fault, and Colab's roughly 100 GB disk is unaffected, but do not point `--out` at a tiny filesystem.
