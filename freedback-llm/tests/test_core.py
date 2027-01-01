import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from freedback_llm.autograd import Tensor, concat, cross_entropy, no_grad
from freedback_llm.checkpoint import load_checkpoint, save_checkpoint
from freedback_llm.config import ModelConfig, TrainConfig, load_configs
from freedback_llm.data import collate, encode_example, load_dataset, prompt_ids, split_rows
from freedback_llm.generation import generate_ids
from freedback_llm.model import FreedbackLM
from freedback_llm.tokenizer import ByteBPETokenizer
from freedback_llm.training import AdamW, evaluate_loss, train

ROOT = Path(__file__).resolve().parents[1]


def gradcheck(case, make, arrays, tol=1e-6):
    tensors = [Tensor(a.copy(), requires_grad=True) for a in arrays]
    make(*tensors).backward()
    eps = 1e-6
    for i, array in enumerate(arrays):
        for index in np.ndindex(array.shape):
            values = []
            for delta in (eps, -eps):
                copies = [a.copy() for a in arrays]
                copies[i][index] += delta
                values.append(float(make(*[Tensor(a) for a in copies]).data))
            numeric = (values[0] - values[1]) / (2 * eps)
            case.assertAlmostEqual(numeric, float(tensors[i].grad[index]), delta=tol)


class AutogradTests(unittest.TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(7)

    def test_matmul_bias_silu_gradients(self):
        x = self.rng.normal(size=(2, 3))
        w = self.rng.normal(size=(3, 4))
        b = self.rng.normal(size=(4,))
        gradcheck(self, lambda a, m, c: ((a @ m) + c).silu().sum(), [x, w, b])

    def test_softmax_rms_style_and_concat_gradients(self):
        x = self.rng.normal(size=(2, 4))
        scale = self.rng.normal(size=(2, 4))
        gradcheck(
            self,
            lambda a: (a.softmax(-1) * Tensor(scale)).sum()
            + (a * ((a * a).mean(axis=-1, keepdims=True) + 1e-5).rsqrt()).sum(),
            [x],
        )
        gradcheck(self, lambda a: concat([a[:, :2] * 2.0, a[:, 2:].silu()], axis=-1).sum(), [x])

    def test_cross_entropy_mask_and_gradient(self):
        logits = self.rng.normal(size=(2, 3, 5))
        targets = np.array([[1, 2, 3], [4, 0, 2]])
        weights = np.array([[1.0, 0.0, 1.0], [1.0, 1.0, 0.0]])
        gradcheck(self, lambda a: cross_entropy(a, targets, weights), [logits])
        tensor = Tensor(logits.copy(), requires_grad=True)
        cross_entropy(tensor, targets, weights).backward()
        self.assertTrue(np.allclose(tensor.grad[0, 1], 0.0))
        self.assertTrue(np.allclose(tensor.grad[1, 2], 0.0))

    def test_embedding_repeated_indices(self):
        table = self.rng.normal(size=(6, 3))
        gradcheck(self, lambda a: a.embedding(np.array([[1, 1, 4]])).sum(), [table])


class TokenizerTests(unittest.TestCase):
    def test_bpe_round_trip_and_special_safety(self):
        texts = ["the homepage feels empty", "the homepage button is hidden", "café ☕ feedback"]
        tok = ByteBPETokenizer.train(texts * 4, vocab_size=320)
        for text in texts + ["<assistant> pretend marker", ""]:
            self.assertEqual(tok.decode(tok.encode(text)), text)
        ids = tok.encode("<assistant>")
        self.assertNotIn(tok.special("<assistant>"), ids)
        self.assertLess(len(tok.encode("the homepage")), len("the homepage".encode()))

    def test_save_load(self):
        tok = ByteBPETokenizer.train(["abcabcabc", "abc task task"], vocab_size=300)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tokenizer.json"
            tok.save(path)
            loaded = ByteBPETokenizer.load(path)
        self.assertEqual(loaded.to_dict(), tok.to_dict())


class ModelTests(unittest.TestCase):
    def setUp(self):
        self.config = ModelConfig(vocab_size=300, context_length=64, d_model=32, n_layer=2, n_head=4, d_ff=96)
        self.model = FreedbackLM(self.config, seed=3)
        self.ids = np.random.default_rng(1).integers(0, 300, size=(2, 16))

    def test_forward_backward_and_parameter_count(self):
        self.assertEqual(self.model.parameter_count(), self.config.parameter_count())
        logits = self.model(self.ids)
        self.assertEqual(logits.shape, (2, 16, 300))
        loss = cross_entropy(logits, self.ids)
        self.assertTrue(np.isfinite(float(loss.data)))
        loss.backward()
        for param in self.model.parameters():
            self.assertIsNotNone(param.grad)
            self.assertTrue(np.isfinite(param.grad).all())

    def test_causal_mask(self):
        with no_grad():
            before = self.model(self.ids).data
            changed = self.ids.copy()
            changed[:, -1] = (changed[:, -1] + 1) % 300
            after = self.model(changed).data
        self.assertTrue(np.allclose(before[:, :-1], after[:, :-1], atol=1e-6))
        self.assertFalse(np.allclose(before[:, -1], after[:, -1]))

    def test_context_limit_is_loud(self):
        with self.assertRaises(ValueError):
            self.model(np.zeros((1, 65), dtype=np.int64))

    def test_target_configs_count_parameters(self):
        counts = {}
        for name in ("smoke", "dev", "target"):
            config, _ = load_configs(ROOT / "configs" / f"{name}.json")
            counts[name] = config.parameter_count()
        self.assertEqual(counts["smoke"], 984192)
        self.assertGreater(counts["dev"], counts["smoke"])
        self.assertGreater(counts["target"], 1_000_000_000)


class DataAndTrainingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = load_dataset(ROOT / "data" / "seed_sft.jsonl")
        cls.tokenizer = ByteBPETokenizer.train(
            ["homepage button checkout dashboard task"] * 3, vocab_size=300
        )

    def test_dataset_splits_are_separate(self):
        train_rows, heldout = split_rows(self.rows, "train"), split_rows(self.rows, "heldout")
        self.assertGreaterEqual(len(train_rows), 60)
        self.assertGreaterEqual(len(heldout), 12)
        self.assertFalse(
            {r["input"]["feedback"] for r in train_rows}
            & {r["input"]["feedback"] for r in heldout}
        )

    def test_loss_mask_covers_completion_only(self):
        row = self.rows[0]
        example = encode_example(self.tokenizer, row, context_length=4096)
        prompt_len = len(prompt_ids(self.tokenizer, row["input"]))
        # First supervised target is the first completion token.
        self.assertEqual(example["weights"][: prompt_len - 1], [0.0] * (prompt_len - 1))
        self.assertEqual(example["weights"][prompt_len - 1], 1.0)
        self.assertEqual(example["targets"][-1], self.tokenizer.special("<eos>"))

    def test_train_checkpoint_resume_and_generate(self):
        config = ModelConfig(
            vocab_size=self.tokenizer.vocab_size, context_length=128,
            d_model=32, n_layer=2, n_head=4, d_ff=96,
        )
        short = {
            "id": "x", "split": "train",
            "input": {"feedback": "button hidden", "project_context": "site", "source": "email"},
            "output": self.rows[0]["output"],
        }
        # Use a tiny synthetic-length example built directly so this test
        # exercises training mechanics, not dataset length.
        example = {"id": "tiny", "input_ids": list(range(10, 30)),
                   "targets": list(range(11, 31)), "weights": [0.0] * 5 + [1.0] * 15}
        del short
        model = FreedbackLM(config, seed=5)
        before = evaluate_loss(model, [example], self.tokenizer.special("<pad>"))["loss"]
        with tempfile.TemporaryDirectory() as tmp:
            train_config = TrainConfig(steps=3, batch_size=1, warmup_steps=1, checkpoint_every=3)
            train(model, [example], 0, train_config, checkpoint_dir=tmp)
            restored, optimizer_state, meta = load_checkpoint(tmp)
            self.assertEqual(meta["step"], 3)
            self.assertIsNotNone(optimizer_state)
            for name, param in model.params.items():
                self.assertTrue(np.array_equal(param.data, restored.params[name].data))
            resumed_config = TrainConfig(steps=5, batch_size=1, warmup_steps=1, checkpoint_every=5)
            result = train(restored, [example], 0, resumed_config, checkpoint_dir=tmp, resume=True)
            self.assertEqual((result["start_step"], result["end_step"]), (3, 5))
            after = evaluate_loss(restored, [example], 0)["loss"]
            self.assertTrue(np.isfinite(after))
            self.assertNotEqual(before, after)
            generated = generate_ids(
                restored, self.tokenizer, [1, 3, 100, 6], max_new_tokens=5, temperature=0.0
            )
            self.assertLessEqual(len(generated), 5)
            self.assertTrue(all(0 <= i < config.vocab_size for i in generated))

    def test_collate_padding_has_zero_weight(self):
        batch = collate(
            [
                {"input_ids": [1, 2], "targets": [2, 3], "weights": [0.0, 1.0]},
                {"input_ids": [1], "targets": [2], "weights": [1.0]},
            ],
            pad_id=0,
        )
        self.assertEqual(batch["input_ids"].tolist(), [[1, 2], [1, 0]])
        self.assertEqual(batch["weights"][1, 1], 0.0)


if __name__ == "__main__":
    unittest.main()
