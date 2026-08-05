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
        self.bsl_runner = self.repository / "fake_bsl.py"
        self.bsl_runner.write_text(
            """import json, pathlib, sys
target = pathlib.Path(sys.argv[1]) / 'bsl-json.json'
target.parent.mkdir(parents=True, exist_ok=True)
target.write_text(json.dumps({'fileinfos': [{
    'path': 'file:///Module.bsl',
    'diagnostics': [{
        'severity': 'Error',
        'code': 'SyntaxError',
        'message': 'bad syntax',
        'range': {'start': {'line': 4, 'character': 2}}
    }]
}]}), encoding='utf-8')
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

    def bsl_adapter(self, baseline: Path | None) -> dict[str, object]:
        adapter: dict[str, object] = {
            "kind": "bsl",
            "command": [
                sys.executable,
                str(self.bsl_runner),
                "{output}",
            ],
            "resultFile": "{output}/bsl-json.json",
            "failureSeverities": ["Error"],
            "timeoutSeconds": 30,
        }
        if baseline:
            adapter["baselineFile"] = str(baseline)
        return adapter

    def test_bsl_existing_error_is_suppressed_by_baseline(self) -> None:
        baseline_dir = self.repository / "baseline-output"
        subprocess.run(
            [sys.executable, str(self.bsl_runner), str(baseline_dir)],
            check=True,
        )
        result = ONEC_TEST.build_verify_result(
            self.repository,
            "onec-development",
            "bsl_syntax",
            self.bsl_adapter(baseline_dir / "bsl-json.json"),
            self.repository / "artifacts",
        )

        self.assertEqual(result["status"], "pass")
        self.assertIn("0 new blocking", result["summary"])

    def test_bsl_new_error_is_product_failure(self) -> None:
        result = ONEC_TEST.build_verify_result(
            self.repository,
            "onec-development",
            "bsl_syntax",
            self.bsl_adapter(None),
            self.repository / "artifacts",
        )

        self.assertEqual(result["status"], "product_failure")
        self.assertIn("1 new blocking", result["summary"])

    def test_bsl_fingerprint_ignores_shifted_line(self) -> None:
        first = {
            "severity": "Error",
            "code": "SyntaxError",
            "message": "bad syntax",
            "range": {"start": {"line": 4, "character": 2}},
        }
        shifted = {
            **first,
            "range": {"start": {"line": 40, "character": 8}},
        }

        self.assertEqual(
            ONEC_TEST.diagnostic_fingerprint("file:///Module.bsl", first),
            ONEC_TEST.diagnostic_fingerprint("file:///Module.bsl", shifted),
        )

    def command_adapter(self, exit_code: int) -> dict[str, object]:
        return {
            "kind": "command",
            "command": [
                sys.executable,
                "-c",
                f"raise SystemExit({exit_code})",
            ],
            "failureType": "product_failure",
            "successSummary": "Command passed.",
            "timeoutSeconds": 30,
        }

    def test_command_adapter_passes_on_zero_exit_code(self) -> None:
        result = ONEC_TEST.build_verify_result(
            self.repository,
            "onec-development",
            "git_diff_check",
            self.command_adapter(0),
            self.repository / "artifacts",
        )

        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["checks"][0]["summary"], "Command passed.")

    def test_command_adapter_uses_configured_failure_type(self) -> None:
        result = ONEC_TEST.build_verify_result(
            self.repository,
            "onec-development",
            "git_diff_check",
            self.command_adapter(1),
            self.repository / "artifacts",
        )

        self.assertEqual(result["status"], "product_failure")
        self.assertEqual(result["checks"][0]["status"], "fail")

    def test_xml_adapter_validates_well_formed_files(self) -> None:
        xml_path = self.repository / "Configuration.xml"
        xml_path.write_text("<Configuration><Name>Test</Name></Configuration>", encoding="utf-8")
        result = ONEC_TEST.build_verify_result(
            self.repository,
            "onec-development",
            "xml_validate",
            {"kind": "xml", "files": ["Configuration.xml"]},
            self.repository / "artifacts",
        )

        self.assertEqual(result["status"], "pass")
        self.assertIn("1 files", result["summary"])

    def test_xml_adapter_reports_malformed_file(self) -> None:
        xml_path = self.repository / "Configuration.xml"
        xml_path.write_text("<Configuration>", encoding="utf-8")
        result = ONEC_TEST.build_verify_result(
            self.repository,
            "onec-development",
            "xml_validate",
            {"kind": "xml", "files": ["Configuration.xml"]},
            self.repository / "artifacts",
        )

        self.assertEqual(result["status"], "product_failure")
        self.assertEqual(result["failures"][0]["type"], "product_failure")

    def test_verify_suite_combines_configured_checks(self) -> None:
        baseline_dir = self.repository / "baseline-output"
        subprocess.run(
            [sys.executable, str(self.bsl_runner), str(baseline_dir)],
            check=True,
        )
        config_path = self.repository / "verify.json"
        config_path.write_text(
            json.dumps(
                {
                    "schemaVersion": 1,
                    "adapters": {
                        "bsl_syntax": self.bsl_adapter(
                            baseline_dir / "bsl-json.json"
                        ),
                        "target_yaxunit": self.adapter("pass"),
                    },
                }
            ),
            encoding="utf-8",
        )
        result = ONEC_TEST.build_verify_suite(
            self.repository,
            "onec-development",
            ["bsl_syntax", "target_yaxunit"],
            config_path,
            self.repository / "artifacts",
        )

        self.assertEqual(result["status"], "pass")
        self.assertEqual(len(result["checks"]), 2)
        self.assertEqual(result["summary"], "Verification checks passed: 2/2.")


if __name__ == "__main__":
    unittest.main()
