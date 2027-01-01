#!/usr/bin/env python3
"""Tranche 5 eval suite for a bundle-trained checkpoint.

Runs the same headline eval as ``pytorch_port/evaluate_torch.py``,
with the same metrics and the same output shape, on whatever device
is available (the repo evaluator is CPU-only):

- token-weighted loss on seed train, seed held out, corpus held out
  (sample 100), corpus dev (sample 100);
- generation metrics (JSON parseable, schema valid, intent exact,
  task count exact) on the original 12 seed held out with constrained
  decoding OFF and ON, greedy, one attempt, no agent retries;
- generation metrics with constrained decoding ON (the serving
  configuration) on corpus held-out and dev samples;
- the tranche 3 quality rubric on the constrained generations, with
  a human review markdown holding raw outputs next to gold answers.
  The rubric is an automated proxy; no human has scored these
  outputs, and the output files say so.

Optional LangSmith experiment: when tracing is enabled in the
environment (``LANGSMITH_TRACING`` on AND ``LANGSMITH_API_KEY``
present, per ``integrations/langchain/tracing.py`` and the
langchain-agent-tracing skill), the seed held-out set is also logged
as a LangSmith dataset plus experiment through
``run_langsmith_eval``, with Sujay's Dec 20, 2026 routing values as
defaults (endpoint https://aws.api.smith.langchain.com, agent id
freedback, environment local). No key is read, printed, or stored by
this script; with no key the step is skipped and the eval result is
complete without it. This LangSmith path has never run with a real
key; it is structured, gated, and labelled untested in the bundle
README.

Usage (from the bundle root):
    python3 run_eval.py --checkpoint outputs/tranche5_dev/best \
        --out-prefix outputs/tranche5_dev/eval
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np
import torch

BUNDLE = Path(__file__).resolve().parent
sys.path.insert(0, str(BUNDLE / "src"))
sys.path.insert(0, str(BUNDLE / "pytorch_port"))
sys.path.insert(0, str(BUNDLE / "scripts"))

from common import evaluate_loss_torch, load_torch_checkpoint  # noqa: E402
from evaluate_quality import review_markdown  # noqa: E402
from freedback_llm.constrained import SchemaConstraint, allowed_token_ids  # noqa: E402
from freedback_llm.data import encode_example, load_dataset, prompt_ids, split_rows  # noqa: E402
from freedback_llm.quality import band, score_raw  # noqa: E402
from freedback_llm.schema import (  # noqa: E402
    ValidationError,
    extract_json_object,
    validate_translate_output,
)
from freedback_llm.tokenizer import ByteBPETokenizer  # noqa: E402


def _load_tracing_module():
    """Load the bundle's integrations/langchain/tracing.py by path."""
    path = BUNDLE / "integrations" / "langchain" / "tracing.py"
    spec = importlib.util.spec_from_file_location("freedback_tracing", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@torch.no_grad()
def evaluate_loss_device(model, examples, pad_id, device, batch_size=8):
    """evaluate_loss_torch computes on CPU tensors; move model inputs.

    common.evaluate_loss_torch calls the model on CPU batches, so for
    a device model this mirrors its math (token-weighted mean of the
    same weighted loss) with batches moved to ``device``.
    """
    import math

    import torch.nn.functional as F

    from freedback_llm.data import collate

    if device.type == "cpu":
        return evaluate_loss_torch(model, examples, pad_id, batch_size=batch_size)
    if not examples:
        return {"loss": float("nan"), "perplexity": float("nan"), "supervised_tokens": 0}
    was_training = model.training
    model.eval()
    total_loss, total_tokens = 0.0, 0.0
    for start in range(0, len(examples), batch_size):
        batch = collate(examples[start:start + batch_size], pad_id)
        input_ids = torch.from_numpy(batch["input_ids"]).to(device)
        targets = torch.from_numpy(batch["targets"]).to(device)
        weights = torch.from_numpy(batch["weights"]).to(device)
        logits = model(input_ids)
        log_probs = F.log_softmax(logits.float(), dim=-1)
        picked = log_probs.gather(-1, targets.unsqueeze(-1)).squeeze(-1)
        loss = -(picked * weights).sum() / weights.sum()
        tokens = float(batch["weights"].sum())
        total_loss += float(loss.item()) * tokens
        total_tokens += tokens
    if was_training:
        model.train()
    value = total_loss / total_tokens
    return {"loss": value, "perplexity": float(math.exp(min(value, 50))),
            "supervised_tokens": int(total_tokens)}


def _sample(logits, temperature, top_k, top_p, rng):
    """inference_torch._sample_torch, device-safe."""
    if temperature <= 0:
        return int(torch.argmax(logits).item())
    probs = torch.softmax(logits.float() / temperature, dim=-1)
    if top_k and top_k < probs.numel():
        values, _ = torch.topk(probs, top_k)
        probs = torch.where(probs >= values[-1], probs, torch.zeros_like(probs))
    if top_p and top_p < 1.0:
        sorted_probs, sorted_idx = torch.sort(probs, descending=True)
        cumulative = torch.cumsum(sorted_probs, dim=0)
        keep = cumulative - sorted_probs < top_p
        filtered = torch.zeros_like(probs)
        filtered[sorted_idx[keep]] = sorted_probs[keep]
        probs = filtered
    probs_np = probs.detach().cpu().numpy()
    probs_np = probs_np / probs_np.sum()
    return int(rng.choice(len(probs_np), p=probs_np))


@torch.no_grad()
def generate_ids_device(model, tokenizer, prompt, device, max_new_tokens=256,
                        temperature=0.0, top_k=40, top_p=0.95,
                        seed=20261216, constrained=False):
    """inference_torch.generate_ids_torch with tensors on ``device``.

    Same sampling, same banned-token rule, same schema automaton.
    """
    config = model.config
    if len(prompt) >= config.context_length:
        raise ValueError(
            f"prompt is {len(prompt)} tokens, context_length is {config.context_length}"
        )
    rng = np.random.default_rng(seed)
    ids = list(prompt)
    generated = []
    eos = tokenizer.special("<eos>")
    banned = [i for i in range(tokenizer.byte_offset) if i != eos]
    machine = SchemaConstraint() if constrained else None
    token_bytes = None
    if machine is not None:
        token_bytes = [
            tokenizer.id_to_bytes[i]
            for i in range(tokenizer.byte_offset, tokenizer.vocab_size)
        ]
    model.eval()
    for _ in range(max_new_tokens):
        if len(ids) >= config.context_length:
            break
        logits = model(torch.tensor([ids], dtype=torch.long, device=device))[0, -1].clone()
        logits[banned] = -1e9
        if machine is not None:
            if machine.is_complete():
                break
            keep = torch.zeros(tokenizer.vocab_size, dtype=torch.bool, device=device)
            for token_id in allowed_token_ids(machine, token_bytes,
                                              tokenizer.byte_offset):
                keep[token_id] = True
            logits = torch.where(keep, logits, torch.full_like(logits, -1e9))
        next_id = _sample(logits, temperature, top_k, top_p, rng)
        if next_id == eos:
            break
        if machine is not None:
            if not machine.feed_bytes(tokenizer.id_to_bytes[next_id]):
                raise AssertionError("constrained decoding emitted a dead token")
        generated.append(next_id)
        ids.append(next_id)
        if machine is not None and machine.is_complete():
            break
    return generated


class DeviceInference:
    """TorchInference's generate/health shape, on a chosen device."""

    def __init__(self, artifact_dir, device, max_new_tokens=256):
        self.artifact_dir = Path(artifact_dir)
        self.device = device
        self.tokenizer = ByteBPETokenizer.load(self.artifact_dir / "tokenizer.json")
        self.model, _, self.metadata = load_torch_checkpoint(self.artifact_dir)
        self.model.to(device)
        if self.tokenizer.vocab_size != self.model.config.vocab_size:
            raise ValueError("tokenizer and checkpoint vocabularies disagree")
        self.max_new_tokens = max_new_tokens

    def generate(self, request, attempt=0, constrained=False):
        prompt = prompt_ids(self.tokenizer, request)
        temperature = 0.0 if attempt <= 1 else 0.7
        ids = generate_ids_device(
            self.model, self.tokenizer, prompt, self.device,
            max_new_tokens=self.max_new_tokens,
            temperature=temperature,
            seed=20261216 + attempt,
            constrained=constrained,
        )
        return self.tokenizer.decode(ids)

    def health(self):
        return {
            "status": "ok",
            "model": "freedback-llm-from-scratch",
            "backend": f"torch-{self.device.type}",
            "checkpoint": str(self.artifact_dir),
            "checkpoint_step": self.metadata.get("step"),
            "parameter_count": self.model.parameter_count(),
            "vocab_size": self.tokenizer.vocab_size,
            "context_length": self.model.config.context_length,
            "training_stage": self.metadata.get("training_stage", "unknown"),
            "production_ready": bool(self.metadata.get("production_ready", False)),
        }


def generation_metrics(inference, rows, constrained):
    """Identical to evaluate_torch.generation_metrics."""
    records = []
    parseable = schema_valid = intent_exact = task_count_exact = 0
    quality = []
    for row in rows:
        raw = inference.generate(row["input"], attempt=0, constrained=constrained)
        record = {"id": row["id"], "raw_output": raw,
                  "json_parseable": False, "schema_valid": False}
        try:
            parsed = extract_json_object(raw)
            record["json_parseable"] = True
            parseable += 1
            output = validate_translate_output(parsed)
            record["schema_valid"] = True
            schema_valid += 1
            record["intent_exact"] = output["intent"] == row["output"]["intent"]
            record["task_count_exact"] = (
                len(output["tasks"]) == len(row["output"]["tasks"]))
            intent_exact += int(record["intent_exact"])
            task_count_exact += int(record["task_count_exact"])
        except ValidationError as exc:
            record["error"] = "; ".join(exc.errors)
        records.append(record)
        scores = score_raw(row["input"]["feedback"], row["output"], raw)
        quality.append({"id": row["id"], "feedback": row["input"]["feedback"],
                        "gold": row["output"], "raw_output": raw,
                        "scores": scores, "band": band(scores["total"])})
    n = len(rows) or 1
    totals = [q["scores"]["total"] for q in quality]
    return {
        "examples": len(rows),
        "json_parseable_rate": parseable / n,
        "schema_valid_rate": schema_valid / n,
        "intent_exact_rate_over_all": intent_exact / n,
        "task_count_exact_rate_over_all": task_count_exact / n,
        "records": records,
        "quality": {
            "mean_total": sum(totals) / n,
            "records": quality,
        },
    }


def maybe_log_langsmith(inference, seed_heldout_rows, dataset_name):
    """Log the seed held-out eval to LangSmith when enabled, else skip.

    Returns a status dict for the eval payload. Never raises: a
    LangSmith failure must not destroy a finished local eval.
    """
    try:
        tracing = _load_tracing_module()
        tracing.load_project_env()
        if not tracing.tracing_is_enabled():
            return {"status": "skipped",
                    "reason": "tracing disabled (LANGSMITH_TRACING off or no "
                              "LANGSMITH_API_KEY in the environment); nothing sent"}
        settings = tracing.langsmith_settings()

        def target_fn(request):
            raw = inference.generate(request, attempt=0, constrained=True)
            try:
                return validate_translate_output(extract_json_object(raw))
            except ValidationError:
                return {}

        examples = [{"input": row["input"], "output": row["output"]}
                    for row in seed_heldout_rows]
        result = tracing.run_langsmith_eval(
            examples, target_fn, dataset_name=dataset_name)
        if result is None:
            return {"status": "skipped",
                    "reason": "run_langsmith_eval returned None; nothing sent"}
        return {"status": "logged", "dataset": dataset_name,
                "endpoint": settings["endpoint"],
                "agent_id": settings["agent_id"],
                "agent_environment": settings["agent_environment"],
                **result}
    except Exception as exc:  # noqa: BLE001 - recorded, never fatal
        return {"status": "error", "error": f"{type(exc).__name__}: {exc}"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", required=True)
    parser.add_argument("--out-prefix", required=True)
    parser.add_argument("--seed-data", default=str(BUNDLE / "data" / "seed_sft.jsonl"))
    parser.add_argument("--corpus-data", default=str(BUNDLE / "data" / "corpus_v31.jsonl"))
    parser.add_argument("--dev-data", default=str(BUNDLE / "data" / "corpus_v31_dev.jsonl"))
    parser.add_argument("--max-new-tokens", type=int, default=192)
    parser.add_argument("--corpus-sample", type=int, default=48)
    parser.add_argument("--dev-sample", type=int, default=24)
    parser.add_argument("--seed-limit", type=int, default=0,
                        help="debug aid: cap the seed held-out rows (0 means all 12)")
    parser.add_argument("--device", choices=("auto", "cuda", "cpu"), default="auto")
    parser.add_argument("--langsmith-dataset", default="freedback-tranche5-seed-heldout")
    parser.add_argument("--no-langsmith", action="store_true",
                        help="skip the LangSmith experiment step even if enabled")
    args = parser.parse_args()

    if args.device == "cuda" and not torch.cuda.is_available():
        print("ERROR: --device cuda but no CUDA GPU is available.", flush=True)
        return 2
    device = torch.device(
        "cuda" if (args.device == "auto" and torch.cuda.is_available())
        or args.device == "cuda" else "cpu")
    print(f"eval device {device}", flush=True)
    started = time.time()

    inference = DeviceInference(args.checkpoint, device,
                                max_new_tokens=args.max_new_tokens)
    tokenizer, model = inference.tokenizer, inference.model
    pad = tokenizer.special("<pad>")
    context = model.config.context_length

    seed_rows = load_dataset(args.seed_data)
    corpus_rows = load_dataset(args.corpus_data)
    dev_rows = load_dataset(args.dev_data)
    seed_train = split_rows(seed_rows, "train")
    seed_heldout = split_rows(seed_rows, "heldout")
    if args.seed_limit:
        seed_heldout = seed_heldout[: args.seed_limit]
    corpus_heldout = split_rows(corpus_rows, "heldout")

    def encode(rows):
        out, excluded = [], 0
        for row in rows:
            try:
                out.append(encode_example(tokenizer, row, context))
            except ValueError:
                excluded += 1
        return out, excluded

    losses = {}
    for name, rows in (("seed_train", seed_train), ("seed_heldout", seed_heldout),
                       ("corpus_heldout_sample100", corpus_heldout[:100]),
                       ("corpus_dev_sample100", dev_rows[:100])):
        examples, excluded = encode(rows)
        losses[name] = {**evaluate_loss_device(model, examples, pad, device,
                                                batch_size=8),
                        "rows": len(rows), "excluded_over_context": excluded}
        print(f"loss {name}: {losses[name]['loss']:.4f}", flush=True)

    seed_off = generation_metrics(inference, seed_heldout, constrained=False)
    print(f"seed heldout unconstrained: parseable {seed_off['json_parseable_rate']:.3f} "
          f"schema {seed_off['schema_valid_rate']:.3f}", flush=True)
    seed_on = generation_metrics(inference, seed_heldout, constrained=True)
    print(f"seed heldout constrained: parseable {seed_on['json_parseable_rate']:.3f} "
          f"schema {seed_on['schema_valid_rate']:.3f}", flush=True)
    corpus_on = generation_metrics(
        inference, corpus_heldout[: args.corpus_sample], constrained=True)
    print(f"corpus heldout constrained: schema {corpus_on['schema_valid_rate']:.3f}",
          flush=True)
    dev_on = generation_metrics(inference, dev_rows[: args.dev_sample], constrained=True)
    print(f"dev constrained: schema {dev_on['schema_valid_rate']:.3f}", flush=True)

    if args.no_langsmith:
        langsmith_status = {"status": "skipped", "reason": "--no-langsmith passed"}
    else:
        langsmith_status = maybe_log_langsmith(
            inference, split_rows(seed_rows, "heldout"), args.langsmith_dataset)
    print(f"langsmith: {langsmith_status['status']}", flush=True)

    payload = {
        "checkpoint": str(args.checkpoint),
        "health": inference.health(),
        "loss": losses,
        "seed_heldout_generation_unconstrained": seed_off,
        "seed_heldout_generation_constrained": seed_on,
        "corpus_heldout_generation_constrained": corpus_on,
        "corpus_dev_generation_constrained": dev_on,
        "max_new_tokens": args.max_new_tokens,
        "langsmith": langsmith_status,
        "wall_seconds": round(time.time() - started, 1),
        "note": "Greedy, one attempt, no agent retries. Quality rubric is an "
                "automated proxy; no human has scored these outputs.",
    }
    prefix = Path(args.out_prefix)
    prefix.parent.mkdir(parents=True, exist_ok=True)
    prefix.with_suffix(".json").write_text(
        json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    def bands_of(result):
        return dict(Counter(q["band"] for q in result["quality"]["records"]))

    md = ("# Freedback LLM quality review (tranche 5 bundle eval, constrained decoding)\n\n"
          + review_markdown("Original seed held out, constrained", {
              "examples": seed_on["examples"],
              "mean_total": seed_on["quality"]["mean_total"],
              "bands": bands_of(seed_on), "records": seed_on["quality"]["records"]})
          + "\n" + review_markdown("Corpus v3.1 held out (sample), constrained", {
              "examples": corpus_on["examples"],
              "mean_total": corpus_on["quality"]["mean_total"],
              "bands": bands_of(corpus_on), "records": corpus_on["quality"]["records"]}))
    prefix.with_suffix(".md").write_text(md, encoding="utf-8")
    summary = {
        "seed_heldout_loss": losses["seed_heldout"]["loss"],
        "seed_unconstrained": {k: seed_off[k] for k in
                               ("json_parseable_rate", "schema_valid_rate",
                                "intent_exact_rate_over_all",
                                "task_count_exact_rate_over_all")},
        "seed_constrained": {k: seed_on[k] for k in
                             ("json_parseable_rate", "schema_valid_rate",
                              "intent_exact_rate_over_all",
                              "task_count_exact_rate_over_all")},
        "seed_constrained_quality_mean": seed_on["quality"]["mean_total"],
        "corpus_constrained_schema": corpus_on["schema_valid_rate"],
        "dev_constrained_schema": dev_on["schema_valid_rate"],
        "langsmith": langsmith_status["status"],
        "wall_seconds": payload["wall_seconds"],
    }
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
