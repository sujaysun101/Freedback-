"""Tests for tranche 6 checkpoint selection and the single-flight lock.

Run:
    PYTHONPATH=src:tranche6 python3 -m unittest discover -s tranche6/tests

Covered:
- selection on the real artifacts/tranche3 run directory picks the
  step 200 snapshot (held-out loss 4.756) over the step 400 last
  checkpoint (5.023), the exact trap the Dec 20, 2026 e2e found;
- selection reads the torch evaluator's beside-the-checkpoint
  eval.json only when it names the checkpoint (tranche 4 smoke);
- fabricated candidates in both eval formats rank by loss, and a
  root with no recorded losses raises NoRankedCheckpoint;
- the single-flight lock serializes generation (max concurrency 1),
  reports in-flight truthfully during a blocked generation, counts
  served calls, measures latency, and passes production_ready
  through unchanged (false for the real tranche 3 checkpoint).
"""

from __future__ import annotations

import json
import sys
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tranche6"))

from serving.checkpoint_select import (  # noqa: E402
    NoRankedCheckpoint,
    list_candidates,
    select_best_checkpoint,
)
from serving.locked_inference import LockedInference  # noqa: E402

TRANCHE3 = ROOT / "artifacts" / "tranche3"
TORCH_SMOKE = ROOT / "artifacts" / "tranche4" / "smoke_torch"


def _write_checkpoint(base: Path, name: str, step: int, eval_doc: dict | None,
                      beside_eval: dict | None = None) -> Path:
    directory = base / name
    directory.mkdir(parents=True)
    (directory / "checkpoint.json").write_text(json.dumps({"step": step}))
    (directory / "checkpoint.npz").write_bytes(b"fake")
    if eval_doc is not None:
        (directory / "eval.json").write_text(json.dumps(eval_doc))
    if beside_eval is not None:
        (base / "eval.json").write_text(json.dumps(beside_eval))
    return directory


class TestCheckpointSelectionReal(unittest.TestCase):
    @unittest.skipUnless(TRANCHE3.exists(), "tranche 3 artifacts not present")
    def test_tranche3_selects_step200_best_over_step400_last(self):
        chosen = select_best_checkpoint(TRANCHE3)
        self.assertEqual(chosen.path.name, "best")
        self.assertEqual(chosen.step, 200)
        self.assertAlmostEqual(chosen.heldout_loss, 4.7563, places=3)
        candidates = {c.path.name: c for c in list_candidates(TRANCHE3)}
        self.assertAlmostEqual(candidates["last_eval"].heldout_loss, 5.0232, places=3)
        self.assertFalse(candidates["last_eval"].production_ready)

    @unittest.skipUnless(TORCH_SMOKE.exists(), "tranche 4 artifacts not present")
    def test_torch_smoke_beside_eval_is_used(self):
        chosen = select_best_checkpoint(TORCH_SMOKE)
        self.assertEqual(chosen.step, 225)
        self.assertAlmostEqual(chosen.heldout_loss, 4.7332, places=3)
        self.assertIn("parent eval.json", chosen.loss_source)


class TestCheckpointSelectionFabricated(unittest.TestCase):
    def setUp(self):
        import tempfile

        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_numpy_format_ranks_by_loss(self):
        _write_checkpoint(self.base, "worse", 400, {"heldout": {"loss": 5.02}})
        _write_checkpoint(self.base, "better", 200, {"heldout": {"loss": 4.76}})
        chosen = select_best_checkpoint(self.base)
        self.assertEqual(chosen.path.name, "better")

    def test_torch_format_ranks_by_loss(self):
        _write_checkpoint(self.base, "a", 10, {"loss": {"seed_heldout": {"loss": 3.5}}})
        _write_checkpoint(self.base, "b", 20, {"loss": {"seed_heldout": {"loss": 2.5}}})
        chosen = select_best_checkpoint(self.base)
        self.assertEqual(chosen.path.name, "b")

    def test_beside_eval_for_another_checkpoint_is_not_borrowed(self):
        _write_checkpoint(
            self.base, "best", 200, None,
            beside_eval={"checkpoint": "somewhere/else/other",
                         "loss": {"seed_heldout": {"loss": 1.0}}},
        )
        with self.assertRaises(NoRankedCheckpoint):
            select_best_checkpoint(self.base)

    def test_unranked_root_raises_with_listing(self):
        _write_checkpoint(self.base, "only", 60, None)
        with self.assertRaises(NoRankedCheckpoint) as caught:
            select_best_checkpoint(self.base)
        self.assertIn("only", str(caught.exception))


class _SlowFakeInference:
    """Generation that blocks until released; records concurrency."""

    def __init__(self):
        self.release = threading.Event()
        self.inside = 0
        self.max_inside = 0
        self._lock = threading.Lock()

    def generate(self, request, attempt=0, constrained=False):
        with self._lock:
            self.inside += 1
            self.max_inside = max(self.max_inside, self.inside)
        try:
            self.release.wait(timeout=10)
            return "raw model text"
        finally:
            with self._lock:
                self.inside -= 1

    def health(self):
        return {"status": "ok", "production_ready": False, "checkpoint_step": 7}


class TestLockedInference(unittest.TestCase):
    def test_generation_is_single_flight_and_health_is_truthful(self):
        fake = _SlowFakeInference()
        locked = LockedInference(fake)

        threads = [
            threading.Thread(target=locked.generate, args=({"feedback": "x"},))
            for _ in range(3)
        ]
        for thread in threads:
            thread.start()
        # Wait until all three calls are inside the wrapper.
        deadline = time.time() + 10
        while time.time() < deadline:
            if locked.health()["serving"]["requests_served"] + (
                1 if locked.health()["serving"]["generation_in_flight"] else 0
            ) >= 1 and fake.inside == 1:
                break
            time.sleep(0.02)
        health = locked.health()
        self.assertTrue(health["serving"]["generation_in_flight"])
        self.assertEqual(fake.max_inside, 1)
        fake.release.set()
        for thread in threads:
            thread.join(timeout=10)
        health = locked.health()
        self.assertFalse(health["serving"]["generation_in_flight"])
        self.assertEqual(health["serving"]["requests_served"], 3)
        self.assertIsNotNone(health["serving"]["last_generation_ms"])
        self.assertIsNotNone(health["serving"]["mean_generation_ms"])
        self.assertFalse(health["production_ready"])

    def test_raising_generation_still_counts_and_unlocks(self):
        class Raiser:
            def generate(self, request, attempt=0, constrained=False):
                raise RuntimeError("boom")

            def health(self):
                return {"status": "ok", "production_ready": False}

        locked = LockedInference(Raiser())
        with self.assertRaises(RuntimeError):
            locked.generate({"feedback": "x"})
        health = locked.health()
        self.assertEqual(health["serving"]["requests_served"], 1)
        self.assertFalse(health["serving"]["generation_in_flight"])

    @unittest.skipUnless(TRANCHE3.exists(), "tranche 3 artifacts not present")
    def test_real_checkpoint_health_passes_production_ready_false(self):
        from freedback_llm.generation import FreedbackInference

        locked = LockedInference(FreedbackInference(TRANCHE3 / "best"))
        health = locked.health()
        self.assertFalse(health["production_ready"])
        self.assertEqual(health["checkpoint_step"], 200)
        self.assertIn("latency_note", health["serving"])


if __name__ == "__main__":
    unittest.main()
