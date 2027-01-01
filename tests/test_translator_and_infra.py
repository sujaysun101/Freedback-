import pathlib
import unittest


class TestFreedbackBackendHardening(unittest.TestCase):
    def setUp(self) -> None:
        self.root = pathlib.Path(__file__).resolve().parent.parent

    def test_translator_uses_openai_v1_and_no_raw_response_log(self) -> None:
        src = (self.root / "backend" / "app" / "services" / "translator_service.py").read_text(encoding="utf-8")
        self.assertIn("AsyncOpenAI", src)
        self.assertNotIn("openai.ChatCompletion.create", src)
        self.assertNotIn("openai.error.RateLimitError", src)
        self.assertNotIn("Response was:", src)

    def test_compose_has_no_hardcoded_db_password(self) -> None:
        compose = (self.root / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertNotIn("freedback_dev_password", compose)
        self.assertIn("${POSTGRES_PASSWORD:?", compose)


if __name__ == "__main__":
    unittest.main()
