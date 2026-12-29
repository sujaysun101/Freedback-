import ast
import unittest
from pathlib import Path

AUTH_FILE = Path(__file__).resolve().parents[1] / "backend" / "auth.py"


class TestJwtConfigHardening(unittest.TestCase):
    def _load_resolve_fn(self):
        source = AUTH_FILE.read_text(encoding="utf-8")
        tree = ast.parse(source)
        needed = []
        for node in tree.body:
            if isinstance(node, ast.Assign):
                names = [t.id for t in node.targets if isinstance(t, ast.Name)]
                if any(n in ("ALLOWED_JWT_ALGORITHMS", "INSECURE_DEV_SECRETS") for n in names):
                    needed.append(node)
            elif isinstance(node, ast.FunctionDef) and node.name == "resolve_jwt_config":
                needed.append(node)
        mod = ast.Module(body=needed, type_ignores=[])
        ns = {"os": __import__("os"), "Optional": __import__("typing").Optional}
        exec(compile(mod, str(AUTH_FILE), "exec"), ns)
        return ns["resolve_jwt_config"]

    def test_no_hardcoded_dev_secret_fallback(self):
        source = AUTH_FILE.read_text(encoding="utf-8")
        self.assertNotIn("utcnow()", source)
        resolve = self._load_resolve_fn()
        with self.assertRaises(RuntimeError):
            resolve({"APP_ENV": "development"})

    def test_production_rejects_short_or_placeholder_secret(self):
        resolve = self._load_resolve_fn()
        with self.assertRaises(RuntimeError):
            resolve({"APP_ENV": "production", "JWT_SECRET": "dev-secret-key-change-in-production-min-32-chars"})
        with self.assertRaises(RuntimeError):
            resolve({"APP_ENV": "production", "JWT_SECRET": "too-short"})

    def test_rejects_disallowed_algorithm_and_bad_expiry(self):
        resolve = self._load_resolve_fn()
        secret = "a" * 40
        with self.assertRaises(ValueError):
            resolve({"APP_ENV": "production", "JWT_SECRET": secret, "JWT_ALGORITHM": "none"})
        with self.assertRaises(ValueError):
            resolve({"APP_ENV": "production", "JWT_SECRET": secret, "JWT_EXPIRATION_HOURS": "0"})
        with self.assertRaises(ValueError):
            resolve({"APP_ENV": "production", "JWT_SECRET": secret, "JWT_EXPIRATION_HOURS": "999"})

    def test_accepts_valid_production_config(self):
        resolve = self._load_resolve_fn()
        secret = "s" * 48
        got_secret, alg, hrs = resolve({"APP_ENV": "production", "JWT_SECRET": secret, "JWT_ALGORITHM": "hs256", "JWT_EXPIRATION_HOURS": "12"})
        self.assertEqual(got_secret, secret)
        self.assertEqual(alg, "HS256")
        self.assertEqual(hrs, 12)


if __name__ == "__main__":
    unittest.main()
