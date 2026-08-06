from __future__ import annotations

import importlib.util
import argparse
import contextlib
import io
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
        self.assertEqual(result["checks"][0]["measurements"]["testCount"], 2)
        self.assertEqual(
            result["checks"][0]["measurements"]["coverageStatus"],
            "not_available",
        )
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

    def test_git_adapter_checks_configured_revision(self) -> None:
        subprocess.run(
            ["git", "-C", str(self.repository), "config", "user.email", "test@example.com"],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(self.repository), "config", "user.name", "Test"],
            check=True,
        )
        tracked = self.repository / "tracked.txt"
        tracked.write_text("clean\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.repository), "add", "tracked.txt"], check=True)
        subprocess.run(
            ["git", "-C", str(self.repository), "commit", "-m", "baseline"],
            check=True,
            capture_output=True,
        )
        tracked.write_text("trailing whitespace   \n", encoding="utf-8")
        result = ONEC_TEST.build_verify_result(
            self.repository,
            "onec-development",
            "git_diff_check",
            {"kind": "git", "base": "HEAD", "head": None},
            self.repository / "artifacts",
        )

        self.assertEqual(result["status"], "product_failure")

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

    def run_pipeline(
        self,
        adapters: dict[str, object],
        doctor_requirements: dict[str, object] | None = None,
    ) -> tuple[int, dict[str, object]]:
        subprocess.run(
            ["git", "-C", str(self.repository), "config", "user.email", "test@example.com"],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(self.repository), "config", "user.name", "Test"],
            check=True,
        )
        tracked = self.repository / "tracked.txt"
        tracked.write_text("before\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.repository), "add", "tracked.txt"], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(self.repository),
                "commit",
                "--allow-empty",
                "-m",
                "baseline",
            ],
            check=True,
            capture_output=True,
        )
        tracked.write_text("after\n", encoding="utf-8")
        policy = self.repository / "policy.json"
        policy.write_text(
            json.dumps({"version": 1, "always": ["git_diff_check"], "path_rules": [], "content_rules": [], "risk_rules": {"low": [], "medium": [], "high": []}}),
            encoding="utf-8",
        )
        verify = self.repository / "verify.json"
        verify.write_text(
            json.dumps({"schemaVersion": 1, "adapters": adapters}),
            encoding="utf-8",
        )
        doctor = None
        if doctor_requirements is not None:
            doctor = self.repository / "doctor.json"
            doctor.write_text(
                json.dumps(
                    {"schemaVersion": 1, "requirements": doctor_requirements}
                ),
                encoding="utf-8",
            )
        output = self.repository / "run-output"
        with contextlib.redirect_stdout(io.StringIO()):
            code = ONEC_TEST.run_command(
                argparse.Namespace(
                    repository=str(self.repository),
                    profile="onec-development",
                    policy=str(policy),
                    doctor_config=str(doctor) if doctor else None,
                    verify_config=str(verify),
                    base="HEAD",
                    head=None,
                    advisor_file=None,
                    output=str(output),
                )
            )
        return code, json.loads((output / "run.json").read_text(encoding="utf-8"))

    def test_run_command_executes_planned_checks(self) -> None:
        code, result = self.run_pipeline(
            {"git_diff_check": self.command_adapter(0)}
        )

        self.assertEqual(code, 0)
        self.assertEqual(result["status"], "pass")
        self.assertTrue(Path(result["plan"]).is_file())
        self.assertTrue(Path(result["doctor"]).is_file())
        self.assertTrue(Path(result["result"]).is_file())
        self.assertTrue(Path(result["metrics"]).is_file())
        self.assertTrue(Path(result["report"]).is_file())
        metrics = json.loads(Path(result["metrics"]).read_text(encoding="utf-8"))
        self.assertEqual(metrics["checkCount"], 1)
        self.assertEqual(metrics["passedCheckCount"], 1)

    def test_analyze_history_recommends_slowest_check_and_coverage(self) -> None:
        history = self.repository / "history.jsonl"
        records = [
            {
                "profile": "onec-development",
                "durationMs": 1000 + index,
                "checkDurationsMs": {"bsl_syntax": 100, "target_yaxunit": 800},
                "regressionStatus": "pass",
                "quality": {"coverageStatus": "not_available"},
            }
            for index in range(3)
        ]
        history.write_text(
            "".join(json.dumps(item) + "\n" for item in records),
            encoding="utf-8",
        )

        analysis = ONEC_TEST.analyze_history(
            history, "onec-development"
        )

        self.assertEqual(analysis["sampleCount"], 3)
        self.assertEqual(analysis["slowestChecks"][0]["id"], "target_yaxunit")
        recommendation_ids = {
            item["id"] for item in analysis["recommendations"]
        }
        self.assertIn("enable-code-coverage", recommendation_ids)

    def test_run_command_appends_history_and_compares_previous_run(self) -> None:
        self.run_pipeline({"git_diff_check": self.command_adapter(0)})
        _, result = self.run_pipeline(
            {"git_diff_check": self.command_adapter(0)}
        )

        metrics = json.loads(Path(result["metrics"]).read_text(encoding="utf-8"))
        history = self.repository / "history.jsonl"
        records = history.read_text(encoding="utf-8").splitlines()

        self.assertEqual(len(records), 2)
        self.assertIsNotNone(metrics["comparison"])
        self.assertIn("durationDeltaMs", metrics["comparison"])

    def test_metrics_compare_only_equivalent_check_sets(self) -> None:
        history = self.repository / "history.jsonl"
        first_summary = {
            "profile": "onec-development",
            "status": "pass",
            "startedAtUtc": "2026-08-06T06:00:00Z",
            "finishedAtUtc": "2026-08-06T06:00:01Z",
        }
        ONEC_TEST.record_run_metrics(
            first_summary,
            {"checks": [{"id": "git_diff_check", "status": "pass", "durationMs": 10}]},
            self.repository / "first",
            history,
        )
        second_summary = {
            "profile": "onec-development",
            "status": "pass",
            "startedAtUtc": "2026-08-06T06:01:00Z",
            "finishedAtUtc": "2026-08-06T06:01:02Z",
        }
        path = ONEC_TEST.record_run_metrics(
            second_summary,
            {"checks": [{"id": "bsl_syntax", "status": "pass", "durationMs": 20}]},
            self.repository / "second",
            history,
        )

        metrics = json.loads(path.read_text(encoding="utf-8"))
        self.assertIsNone(metrics["comparison"])

    def test_metrics_compare_with_legacy_history_without_key(self) -> None:
        history = self.repository / "history.jsonl"
        history.write_text(
            json.dumps(
                {
                    "profile": "onec-development",
                    "status": "pass",
                    "durationMs": 1000,
                    "checkDurationsMs": {"git_diff_check": 100},
                    "run": "legacy/run.json",
                }
            )
            + "\n",
            encoding="utf-8",
        )
        summary = {
            "profile": "onec-development",
            "status": "pass",
            "startedAtUtc": "2026-08-06T06:01:00Z",
            "finishedAtUtc": "2026-08-06T06:01:01Z",
        }
        path = ONEC_TEST.record_run_metrics(
            summary,
            {"checks": [{"id": "git_diff_check", "status": "pass", "durationMs": 90}]},
            self.repository / "current",
            history,
        )

        metrics = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(metrics["comparison"]["previousRun"], "legacy/run.json")

    def test_metrics_policy_marks_regression_as_test_failure(self) -> None:
        history = self.repository / "history.jsonl"
        first_summary = {
            "profile": "onec-development",
            "status": "pass",
            "summary": "passed",
            "startedAtUtc": "2026-08-06T06:00:00Z",
            "finishedAtUtc": "2026-08-06T06:00:01Z",
        }
        checks = [{"id": "git_diff_check", "status": "pass", "durationMs": 100}]
        ONEC_TEST.record_run_metrics(
            first_summary,
            {"checks": checks},
            self.repository / "first",
            history,
        )
        second_summary = {
            "profile": "onec-development",
            "status": "pass",
            "summary": "passed",
            "startedAtUtc": "2026-08-06T06:01:00Z",
            "finishedAtUtc": "2026-08-06T06:01:02Z",
        }
        path = ONEC_TEST.record_run_metrics(
            second_summary,
            {"checks": [{**checks[0], "durationMs": 200}]},
            self.repository / "second",
            history,
            {
                "schemaVersion": 1,
                "failOnRegression": True,
                "thresholds": {
                    "maxDurationIncreasePercent": 20,
                    "maxCheckDurationIncreasePercent": 20,
                    "minimumDurationIncreaseMs": 0,
                },
            },
        )

        metrics = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(second_summary["status"], "test_failure")
        self.assertEqual(metrics["regressionStatus"], "regression")
        self.assertEqual(len(metrics["regressions"]), 2)

    def test_run_command_reports_missing_adapter(self) -> None:
        code, result = self.run_pipeline({})

        self.assertEqual(code, 1)
        self.assertEqual(result["status"], "insufficient_coverage")

    def test_run_command_stops_when_environment_is_not_ready(self) -> None:
        code, result = self.run_pipeline(
            {"git_diff_check": self.command_adapter(0)},
            {
                "infobase": {
                    "required": True,
                    "kind": "path",
                    "path": str(self.repository / "missing-infobase"),
                }
            },
        )

        self.assertEqual(code, ONEC_TEST.EXIT_NOT_READY)
        self.assertEqual(result["status"], "infra_failure")
        self.assertIsNone(result["result"])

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

    def test_verify_suite_reuses_explicitly_equivalent_result(self) -> None:
        config_path = self.repository / "verify.json"
        target_adapter = self.adapter("pass")
        dependent_adapter = self.adapter("pass")
        dependent_adapter["reuseResultOf"] = "target_yaxunit"
        config_path.write_text(
            json.dumps(
                {
                    "schemaVersion": 1,
                    "adapters": {
                        "target_yaxunit": target_adapter,
                        "dependent_tests": dependent_adapter,
                    },
                }
            ),
            encoding="utf-8",
        )

        result = ONEC_TEST.build_verify_suite(
            self.repository,
            "onec-development",
            ["target_yaxunit", "dependent_tests"],
            config_path,
            self.repository / "artifacts",
        )

        self.assertEqual(result["status"], "pass")
        self.assertEqual(len(result["checks"]), 2)
        self.assertEqual(result["checks"][1]["durationMs"], 0)
        self.assertIn(
            "Reused equivalent result from target_yaxunit",
            result["checks"][1]["summary"],
        )

    def test_verify_suite_rejects_forward_reuse_reference(self) -> None:
        adapter = self.adapter("pass")
        adapter["reuseResultOf"] = "target_yaxunit"
        config_path = self.repository / "verify.json"
        config_path.write_text(
            json.dumps(
                {
                    "schemaVersion": 1,
                    "adapters": {"dependent_tests": adapter},
                }
            ),
            encoding="utf-8",
        )

        with self.assertRaisesRegex(
            ONEC_TEST.InputError, "must reference an earlier check"
        ):
            ONEC_TEST.build_verify_suite(
                self.repository,
                "onec-development",
                ["dependent_tests"],
                config_path,
                self.repository / "artifacts",
            )


if __name__ == "__main__":
    unittest.main()
