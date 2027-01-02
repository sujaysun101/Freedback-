import unittest
from pathlib import Path

MAIN_PY = Path(__file__).resolve().parents[1] / "backend" / "main.py"


class TestStripeWebhookAndErrorGuards(unittest.TestCase):
    def test_webhook_requires_secret_and_signature_verification(self):
        source = MAIN_PY.read_text(encoding="utf-8")
        self.assertIn('os.getenv("STRIPE_WEBHOOK_SECRET"', source)
        self.assertIn("stripe.Webhook.construct_event(body, sig_header, webhook_secret)", source)
        self.assertIn("SignatureVerificationError", source)
        self.assertIn("HTTP_503_SERVICE_UNAVAILABLE", source)
        self.assertNotIn("# event = stripe.Webhook.construct_event", source)

    def test_translate_endpoint_does_not_leak_exception_text(self):
        source = MAIN_PY.read_text(encoding="utf-8")
        self.assertNotIn('f"Translation failed: {str(e)}"', source)


if __name__ == "__main__":
    unittest.main()
