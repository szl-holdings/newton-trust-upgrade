"""Offline checks for Newton's documented Docker build context."""
from pathlib import Path
import json
import unittest

ROOT = Path(__file__).resolve().parents[1]


class DockerContract(unittest.TestCase):
    def test_build_context(self):
        lines = (ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines()
        self.assertIn("FROM python:3.12-slim", lines)
        self.assertIn("COPY app.py .", lines)
        self.assertIn("COPY static/ ./static/", lines)
        self.assertTrue((ROOT / "app.py").is_file())
        self.assertTrue((ROOT / "static/index.html").is_file())

    def test_space_entrypoint(self):
        lines = (ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines()
        self.assertIn("EXPOSE 7860", lines)
        cmd = next(line[4:] for line in lines if line.startswith("CMD "))
        self.assertEqual(json.loads(cmd),
                         ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "7860"])


if __name__ == "__main__":
    unittest.main()
