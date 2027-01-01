"""Tests for the PyTorch port (tranche 4). Skipped when torch is absent.

Run them inside the port venv:
    PYTHONPATH=src .venv-torch/bin/python -m unittest tests.test_torch_port

Covered: parameter parity on a tiny config, weight-mapping forward
parity against the NumPy model with identical weights, torch
checkpoint save/load round trip, and constrained generation on the
torch backend producing machine-valid text.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pytorch_port"))

try:
    import torch
except ImportError:  # system python has no torch; the venv does
    torch = None

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(torch is not None, "torch not installed in this interpreter")
class TestTorchPort(unittest.TestCase):
    def _tiny_config(self):
        from freedback_llm.config import ModelConfig

        return ModelConfig(vocab_size=263 + 40, context_length=64, d_model=32,
                           n_layer=2, n_head=4, d_ff=64)

    def test_parameter_parity_tiny(self):
        from model_torch import FreedbackLMTorch

        config = self._tiny_config()
        model = FreedbackLMTorch(config, seed=3)
        self.assertEqual(model.parameter_count(), config.parameter_count())

    def test_weight_mapping_forward_parity(self):
        import numpy as np

        from common import numpy_to_torch_state
        from freedback_llm.autograd import no_grad
        from freedback_llm.model import FreedbackLM
        from model_torch import FreedbackLMTorch

        config = self._tiny_config()
        numpy_model = FreedbackLM(config, seed=11)
        torch_model = FreedbackLMTorch(config, seed=99)
        state = numpy_to_torch_state(numpy_model.state_dict())
        self.assertEqual(set(state), set(torch_model.state_dict()))
        torch_model.load_state_dict(state)
        torch_model.eval()
        rng = np.random.default_rng(5)
        ids = rng.integers(0, config.vocab_size, size=(2, 24)).astype(np.int64)
        with no_grad():
            expected = numpy_model(ids).data
        with torch.no_grad():
            actual = torch_model(torch.from_numpy(ids)).numpy()
        self.assertLess(float(np.abs(expected - actual).max()), 1e-4)

    def test_checkpoint_round_trip(self):
        from common import load_torch_checkpoint, save_torch_checkpoint
        from model_torch import FreedbackLMTorch

        config = self._tiny_config()
        model = FreedbackLMTorch(config, seed=4)
        optimizer = torch.optim.AdamW(model.parameters(), lr=1e-3)
        with tempfile.TemporaryDirectory() as tmp:
            save_torch_checkpoint(tmp, model, optimizer, 17,
                                  {"training_stage": "test", "production_ready": False})
            loaded, opt_payload, meta = load_torch_checkpoint(tmp)
            self.assertEqual(meta["step"], 17)
            self.assertEqual(loaded.parameter_count(), model.parameter_count())
            self.assertIsNotNone(opt_payload)
            for (name_a, a), (name_b, b) in zip(
                model.state_dict().items(), loaded.state_dict().items()
            ):
                self.assertEqual(name_a, name_b)
                self.assertTrue(torch.equal(a, b))

    def test_constrained_generation_torch(self):
        from freedback_llm.constrained import SchemaConstraint
        from freedback_llm.data import prompt_ids
        from freedback_llm.tokenizer import ByteBPETokenizer
        from inference_torch import generate_ids_torch
        from model_torch import FreedbackLMTorch

        tokenizer = ByteBPETokenizer.load(ROOT / "artifacts" / "smoke" / "tokenizer.json")
        from freedback_llm.config import ModelConfig

        config = ModelConfig(vocab_size=tokenizer.vocab_size, context_length=512,
                             d_model=32, n_layer=2, n_head=4, d_ff=64)
        model = FreedbackLMTorch(config, seed=7)
        request = {"feedback": "the page is broken", "project_context": "", "source": ""}
        prompt = prompt_ids(tokenizer, request)
        ids = generate_ids_torch(model, tokenizer, prompt, max_new_tokens=400,
                                 temperature=0.0, constrained=True)
        text = tokenizer.decode(ids)
        machine = SchemaConstraint()
        self.assertTrue(machine.feed_text(text))


if __name__ == "__main__":
    unittest.main()
