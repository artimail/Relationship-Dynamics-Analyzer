import unittest
from pathlib import Path
from app.config import load

ROOT = Path(__file__).resolve().parents[1]


class ReleaseDefaults(unittest.TestCase):
    def test_examples_never_select_private_storage(self):
        for name in ("config.example.yaml", "web.demo.yaml"):
            with self.subTest(name=name):
                cfg = load(ROOT / name)
                self.assertEqual(cfg.mode, "synthetic")
                self.assertEqual(cfg.data_dir, ROOT / "data")
                self.assertEqual(cfg.reports_dir, ROOT / "reports")
                self.assertEqual(cfg.sender_aliases, {})
