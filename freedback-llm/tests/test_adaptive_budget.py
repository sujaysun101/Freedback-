"""Tests for tranche 6 adaptive generation budgets.

Run with the project suite:
    PYTHONPATH=src python3 -m unittest tests.test_adaptive_budget
The torch cases skip cleanly when torch is not installed, like
tests.test_torch_port, and run inside the port venv:
    PYTHONPATH=src .venv-torch/bin/python -m unittest tests.test_adaptive_budget

Covered:
- the AdaptiveBudget policy arithmetic (sequence, growth, cap);
- legacy equivalence: with no policy, generate_ids returns exactly
  what generate_ids_outcome returns;
- the tranche 4 truncation case on the torch smoke checkpoint
  (artifacts/tranche4/completion_probe.json): heldout-001 constrained
  greedy truncates at the fixed 192 budget, completes under an
  adaptive budget, and fails honestly naming the cap when the hard
  cap is set below the completion point;
- the same honest-cap failure on the NumPy path with the tranche 3
  best checkpoint, whose heldout-001 constrained generation truncates
  at 192 and, given room, rambles to the context limit instead of
  completing (measured in tranche 6; the cap failure is the honest
  outcome the policy guarantees there);
- adaptive budgets refuse to run unconstrained.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pytorch_port"))

try:
    import torch  # noqa: F401
except ImportError:  # system python has no torch; the venv does
    torch = None

ROOT = Path(__file__).resolve().parents[1]
TRANCHE3_BEST = ROOT / "artifacts" / "tranche3" / "best"
TORCH_SMOKE_BEST = ROOT / "artifacts" / "tranche4" / "smoke_torch" / "best"


def _heldout001():
    from freedback_llm.data import load_dataset, split_rows

    rows = split_rows(load_dataset(str(ROOT / "data" / "seed_sft.jsonl")), "heldout")
    return rows[0]


class TestAdaptiveBudgetPolicy(unittest.TestCase):
    def test_sequence_doubles_to_cap(self):
        from freedback_llm.adaptive import AdaptiveBudget

        policy = AdaptiveBudget(initial_tokens=192, growth_factor=2.0, hard_cap_tokens=1024)
        self.assertEqual(policy.budgets(), [192, 384, 768, 1024])

    def test_next_after_none_at_cap(self):
        from freedback_llm.adaptive import AdaptiveBudget

        policy = AdaptiveBudget(initial_tokens=100, growth_factor=2.0, hard_cap_tokens=250)
        self.assertEqual(policy.next_after(100), 200)
        self.assertEqual(policy.next_after(200), 250)
        self.assertIsNone(policy.next_after(250))

    def test_invalid_policies_rejected(self):
        from freedback_llm.adaptive import AdaptiveBudget

        with self.assertRaises(ValueError):
            AdaptiveBudget(initial_tokens=0)
        with self.assertRaises(ValueError):
            AdaptiveBudget(initial_tokens=512, hard_cap_tokens=256)
        with self.assertRaises(ValueError):
            AdaptiveBudget(growth_factor=1.0)

    def test_exception_names_the_cap(self):
        from freedback_llm.adaptive import GenerationBudgetExceeded

        exc = GenerationBudgetExceeded(200, 200)
        self.assertEqual(exc.cap_tokens, 200)
        self.assertIn("200", str(exc))
        self.assertIn("hard cap", str(exc))


@unittest.skipUnless(TRANCHE3_BEST.exists(), "tranche 3 checkpoint not present")
class TestNumpyAdaptive(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from freedback_llm.data import prompt_ids
        from freedback_llm.generation import FreedbackInference

        cls.inference = FreedbackInference(TRANCHE3_BEST)
        cls.request = _heldout001()["input"]
        cls.prompt = prompt_ids(cls.inference.tokenizer, cls.request)

    def test_legacy_generate_ids_matches_outcome(self):
        from freedback_llm.generation import generate_ids, generate_ids_outcome

        legacy = generate_ids(
            self.inference.model, self.inference.tokenizer, self.prompt,
            max_new_tokens=32, temperature=0.0,
        )
        outcome = generate_ids_outcome(
            self.inference.model, self.inference.tokenizer, self.prompt,
            max_new_tokens=32, temperature=0.0,
        )
        self.assertEqual(legacy, outcome.ids)
        self.assertEqual(outcome.budgets_tried, [32])

    def test_adaptive_requires_constrained(self):
        from freedback_llm.adaptive import AdaptiveBudget
        from freedback_llm.generation import generate_ids_outcome

        with self.assertRaises(ValueError):
            generate_ids_outcome(
                self.inference.model, self.inference.tokenizer, self.prompt,
                constrained=False, adaptive_budget=AdaptiveBudget(),
            )

    def test_fixed_budget_truncates(self):
        from freedback_llm.generation import generate_ids_outcome

        outcome = generate_ids_outcome(
            self.inference.model, self.inference.tokenizer, self.prompt,
            max_new_tokens=192, temperature=0.0, constrained=True,
        )
        self.assertEqual(outcome.stop_reason, "budget")
        self.assertEqual(outcome.tokens_used, 192)
        self.assertFalse(outcome.completed)

    def test_cap_failure_names_the_cap(self):
        from freedback_llm.adaptive import AdaptiveBudget, GenerationBudgetExceeded
        from freedback_llm.generation import FreedbackInference

        inference = FreedbackInference(
            TRANCHE3_BEST,
            adaptive_budget=AdaptiveBudget(
                initial_tokens=192, growth_factor=2.0, hard_cap_tokens=200
            ),
        )
        with self.assertRaises(GenerationBudgetExceeded) as caught:
            inference.generate(self.request, attempt=0, constrained=True)
        self.assertEqual(caught.exception.cap_tokens, 200)
        self.assertIn("200", str(caught.exception))
        self.assertEqual(inference.last_outcome.stop_reason, "hard_cap")
        self.assertEqual(inference.last_outcome.budgets_tried, [192, 200])


@unittest.skipUnless(torch is not None, "torch not installed in this interpreter")
@unittest.skipUnless(TORCH_SMOKE_BEST.exists(), "tranche 4 torch checkpoint not present")
class TestTorchAdaptive(unittest.TestCase):
    """The documented tranche 4 completion-probe case, now adaptive."""

    @classmethod
    def setUpClass(cls):
        from freedback_llm.data import prompt_ids
        from inference_torch import TorchInference

        cls.inference = TorchInference(TORCH_SMOKE_BEST)
        cls.request = _heldout001()["input"]
        cls.prompt = prompt_ids(cls.inference.tokenizer, cls.request)

    def test_fixed_budget_truncates(self):
        from inference_torch import generate_ids_torch_outcome

        outcome = generate_ids_torch_outcome(
            self.inference.model, self.inference.tokenizer, self.prompt,
            max_new_tokens=192, temperature=0.0, constrained=True,
        )
        self.assertEqual(outcome.stop_reason, "budget")
        self.assertEqual(outcome.tokens_used, 192)

    def test_adaptive_completes_the_truncated_generation(self):
        from freedback_llm.adaptive import AdaptiveBudget
        from freedback_llm.schema import extract_json_object, validate_translate_output
        from inference_torch import generate_ids_torch_outcome

        outcome = generate_ids_torch_outcome(
            self.inference.model, self.inference.tokenizer, self.prompt,
            temperature=0.0, constrained=True,
            adaptive_budget=AdaptiveBudget(
                initial_tokens=192, growth_factor=2.0, hard_cap_tokens=1024
            ),
        )
        self.assertEqual(outcome.stop_reason, "schema_complete")
        self.assertTrue(outcome.completed)
        self.assertGreater(outcome.tokens_used, 192)
        self.assertEqual(outcome.budgets_tried, [192, 384])
        text = self.inference.tokenizer.decode(outcome.ids)
        # Same deterministic greedy text the tranche 4 probe recorded.
        self.assertEqual(len(text), 1055)
        validate_translate_output(extract_json_object(text))

    def test_adaptive_cap_failure_names_the_cap(self):
        from freedback_llm.adaptive import AdaptiveBudget, GenerationBudgetExceeded
        from inference_torch import TorchInference

        inference = TorchInference(
            TORCH_SMOKE_BEST,
            adaptive_budget=AdaptiveBudget(
                initial_tokens=192, growth_factor=2.0, hard_cap_tokens=256
            ),
        )
        with self.assertRaises(GenerationBudgetExceeded) as caught:
            inference.generate(self.request, attempt=0, constrained=True)
        self.assertEqual(caught.exception.cap_tokens, 256)
        self.assertIn("256", str(caught.exception))
        self.assertEqual(inference.last_outcome.stop_reason, "hard_cap")


if __name__ == "__main__":
    unittest.main()
