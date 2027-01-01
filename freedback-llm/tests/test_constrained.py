"""Tests for schema-constrained decoding (tranche 4).

The core guarantee: the automaton accepts exactly the byte strings
that are prefixes of schema-valid completions, so a decoder masked by
it cannot emit malformed structure. Content is never constrained.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from freedback_llm.constrained import SchemaConstraint, allowed_token_ids  # noqa: E402
from freedback_llm.data import completion_text, load_dataset  # noqa: E402
from freedback_llm.schema import validate_translate_output  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def _machine_fed(text: str) -> SchemaConstraint:
    machine = SchemaConstraint()
    assert machine.feed_text(text), f"machine died on prefix of {text[:60]!r}"
    return machine


class TestMachineAcceptsGold(unittest.TestCase):
    def test_all_seed_completions_accepted_and_complete(self):
        rows = load_dataset(ROOT / "data" / "seed_sft.jsonl")
        self.assertEqual(len(rows), 72)
        for row in rows:
            text = completion_text(row["output"])
            machine = _machine_fed(text)
            self.assertTrue(machine.is_complete(), row["id"])
            # And the accepted text really is the validated contract.
            validate_translate_output(json.loads(text))

    def test_every_gold_prefix_is_alive(self):
        rows = load_dataset(ROOT / "data" / "seed_sft.jsonl")
        for row in rows[:12]:
            text = completion_text(row["output"])
            machine = SchemaConstraint()
            for i, ch in enumerate(text):
                self.assertTrue(
                    machine.feed_text(ch), f"{row['id']} died at char {i} ({ch!r})"
                )
            self.assertTrue(machine.is_complete())

    def test_extra_bytes_after_completion_die(self):
        rows = load_dataset(ROOT / "data" / "seed_sft.jsonl")
        machine = _machine_fed(completion_text(rows[0]["output"]))
        self.assertFalse(machine.feed_text(" "))


class TestMachineRejectsCorruption(unittest.TestCase):
    def _gold(self) -> str:
        rows = load_dataset(ROOT / "data" / "seed_sft.jsonl")
        return completion_text(rows[0]["output"])

    def test_wrong_key_order_dies(self):
        self.assertFalse(SchemaConstraint().feed_text('{"intent":'))

    def test_missing_key_dies(self):
        self.assertFalse(SchemaConstraint().feed_text('{"summary":"x","confidence":'))

    def test_bad_priority_dies(self):
        text = self._gold()
        bad = text.replace('"priority":"', '"priority":"critical-', 1)
        if bad == text:  # gold priority wording differs; craft directly
            bad = text.replace('"priority":"low"', '"priority":"critical"')
        machine = SchemaConstraint()
        # Feed up to the priority value, then an invalid enum continuation.
        marker = '"priority":"'
        head = bad[: bad.index(marker) + len(marker)]
        self.assertTrue(machine.feed_text(head))
        self.assertFalse(machine.feed_text("critical"))

    def test_confidence_above_one_dies(self):
        # "1.5" is out of range: the machine dies exactly at the '5',
        # because after "1." only zeros may follow.
        machine = SchemaConstraint()
        self.assertFalse(
            machine.feed_text('{"summary":"x","intent":"bug_report","confidence":1.5')
        )
        machine = SchemaConstraint()
        self.assertTrue(
            machine.feed_text('{"summary":"x","intent":"bug_report","confidence":1.')
        )
        self.assertFalse(machine.feed_text("5"))
        # A failed feed may leave the machine mid-transition, so the
        # valid continuation is checked on a fresh machine.
        machine = SchemaConstraint()
        self.assertTrue(
            machine.feed_text('{"summary":"x","intent":"bug_report","confidence":1.0')
        )

    def test_confidence_leading_zero_form_dies(self):
        machine = SchemaConstraint()
        self.assertTrue(machine.feed_text('{"summary":"x","intent":"bug_report","confidence":0'))
        self.assertFalse(machine.feed_text("1"))  # "01" is not valid JSON

    def test_empty_summary_dies(self):
        machine = SchemaConstraint()
        self.assertTrue(machine.feed_text('{"summary":'))
        self.assertFalse(machine.feed_text('""'))

    def test_empty_tasks_array_dies(self):
        machine = SchemaConstraint()
        head = '{"summary":"x","intent":"bug_report","confidence":0.5,"tasks":['
        self.assertTrue(machine.feed_text(head))
        self.assertFalse(machine.feed_text("]"))

    def test_raw_control_byte_in_string_dies(self):
        machine = SchemaConstraint()
        self.assertTrue(machine.feed_text('{"summary":"a'))
        self.assertFalse(machine.feed_bytes(b"\n"))

    def test_truncated_document_is_alive_but_incomplete(self):
        text = self._gold()
        machine = _machine_fed(text[: len(text) // 2])
        self.assertFalse(machine.is_complete())


class TestAllowedTokens(unittest.TestCase):
    def test_first_tokens_are_opening_brace_only(self):
        sys.path.insert(0, str(ROOT / "src"))
        from freedback_llm.tokenizer import ByteBPETokenizer

        tokenizer = ByteBPETokenizer()
        token_bytes = [
            tokenizer.id_to_bytes[i]
            for i in range(tokenizer.byte_offset, tokenizer.vocab_size)
        ]
        allowed = allowed_token_ids(SchemaConstraint(), token_bytes, tokenizer.byte_offset)
        # Only tokens that are a prefix of '{"summary":' survive: the
        # single byte '{' and (with no merges trained) nothing else.
        self.assertEqual(allowed, [tokenizer.byte_offset + ord("{")])

    def test_allowed_tokens_keep_gold_alive(self):
        from freedback_llm.tokenizer import ByteBPETokenizer

        tokenizer = ByteBPETokenizer.load(ROOT / "artifacts" / "smoke" / "tokenizer.json")
        token_bytes = [
            tokenizer.id_to_bytes[i]
            for i in range(tokenizer.byte_offset, tokenizer.vocab_size)
        ]
        rows = load_dataset(ROOT / "data" / "seed_sft.jsonl")
        text = completion_text(rows[0]["output"])
        machine = SchemaConstraint()
        # Walk the gold text token by token with the real tokenizer:
        # every gold token must be in the allowed set at its position.
        ids = tokenizer.encode(text)
        for token_id in ids:
            allowed = allowed_token_ids(machine, token_bytes, tokenizer.byte_offset)
            self.assertIn(token_id, allowed)
            self.assertTrue(machine.feed_bytes(tokenizer.id_to_bytes[token_id]))
        self.assertTrue(machine.is_complete())


class TestConstrainedGenerationGuarantee(unittest.TestCase):
    def test_random_model_output_always_validates_when_it_completes(self):
        """A random-weight model under the constraint can only produce
        schema-valid structure; the mask, not the model, guarantees it."""
        from freedback_llm.config import ModelConfig
        from freedback_llm.data import prompt_ids
        from freedback_llm.generation import generate_ids
        from freedback_llm.model import FreedbackLM
        from freedback_llm.schema import extract_json_object, validate_translate_output
        from freedback_llm.tokenizer import ByteBPETokenizer

        tokenizer = ByteBPETokenizer.load(ROOT / "artifacts" / "smoke" / "tokenizer.json")
        config = ModelConfig(vocab_size=tokenizer.vocab_size, context_length=512,
                             d_model=32, n_layer=2, n_head=4, d_ff=64)
        model = FreedbackLM(config, seed=7)
        request = {"feedback": "the page is broken", "project_context": "", "source": ""}
        prompt = prompt_ids(tokenizer, request)
        ids = generate_ids(model, tokenizer, prompt, max_new_tokens=400,
                           temperature=0.0, constrained=True)
        text = tokenizer.decode(ids)
        machine = SchemaConstraint()
        self.assertTrue(machine.feed_text(text))
        if machine.is_complete():
            validate_translate_output(extract_json_object(text))


if __name__ == "__main__":
    unittest.main()
