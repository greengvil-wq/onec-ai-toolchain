from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


COMPONENT_ROOT = Path(__file__).resolve().parents[1]
RUNTIME_PATH = COMPONENT_ROOT / "runtime" / "onec_test.py"
SPEC = importlib.util.spec_from_file_location("onec_test_verify", RUNTIME_PATH)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError(f"Cannot load module: {RUNTIME_PATH}")
ONEC_TEST = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ONEC_TEST)


class VerifyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.repository = Path(self.temporary.name)
        subprocess.run(
            ["git", "-C", str(self.repository), "init", "-b", "main"],
            check=True,
            capture_output=True,
        )
        self.runner = self.repository / "fake_yaxunit.py"
        self.runner.write_text(
            """import json, pathlib, sys
root = pathlib.Path(sys.argv[1])
mode = sys.argv[2]
target = root / 'temp' / 'run' / 'run-result.json'
target.parent.mkdir(parents=True, exist_ok=True)
passed = mode == 'pass'
target.write_text(json.dumps({
    'passed': passed,
    'durationMilliseconds': 25,
    'testCount': 2,
    'errorCount': 0,
    'failureCount': 0 if passed else 1,
    'skippedCount': 0,
    'failureReason': None if passed else 'assertion failed'
}), encoding='utf-8')
raise SystemExit(0 if passed else 1)
""",
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def adapter(self, mode: str) -> dict[str, object]:
        return {
            "kind": "yaxunit",
            "command": [
                sys.executable,
                str(self.runner),
                "{repository}",
                mode,
            ],
            "resultGlob": "temp/*/run-result.json",
            "timeoutSeconds": 30,
        }

    def test_yaxunit_pass_produces_pass_result(self) -> None:
        output = self.repository / "artifacts"
        result = ONEC_TEST.build_verify_result(
            self.repository,
            "onec-development",
            "target_yaxunit",
            self.adapter("pass"),
            output,
        )

        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["checks"][0]["status"], "pass")
        self.assertEqual(result["failures"], [])

    def test_yaxunit_assertion_is_product_failure(self) -> None:
        output = self.repository / "artifacts"
        result = ONEC_TEST.build_verify_result(
            self.repository,
            "onec-development",
            "target_yaxunit",
            self.adapter("fail"),
            output,
        )

        self.assertEqual(result["status"], "product_failure")
        self.assertEqual(result["checks"][0]["status"], "fail")
        self.assertEqual(result["failures"][0]["type"], "product_failure")


if __name__ == "__main__":
    unittest.main()
