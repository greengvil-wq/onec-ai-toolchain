from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


COMPONENT_ROOT = Path(__file__).resolve().parents[1]
RUNTIME_PATH = COMPONENT_ROOT / "runtime" / "onec_test.py"
SPEC = importlib.util.spec_from_file_location("onec_test_doctor", RUNTIME_PATH)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError(f"Cannot load module: {RUNTIME_PATH}")
ONEC_TEST = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ONEC_TEST)


def run_git(repository: Path, *arguments: str) -> None:
    process = subprocess.run(
        ["git", "-C", str(repository), *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if process.returncode != 0:
        raise RuntimeError(process.stderr or process.stdout)


class DoctorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.repository = Path(self.temporary.name)
        run_git(self.repository, "init", "-b", "main")

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_default_environment_is_ready_with_optional_warnings(self) -> None:
        requirements = {
            key: dict(value)
            for key, value in ONEC_TEST.DEFAULT_DOCTOR_REQUIREMENTS.items()
        }
        for requirement in requirements.values():
            requirement["required"] = False
            requirement["path"] = "missing-component"

        result = ONEC_TEST.build_doctor_result(
            self.repository,
            "onec-development",
            requirements,
        )

        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["checks"][0]["id"], "git")
        self.assertEqual(result["checks"][1]["id"], "python")
        self.assertTrue(
            all(
                check["status"] == "warn"
                for check in result["checks"][2:]
            )
        )

    def test_missing_required_component_blocks_environment(self) -> None:
        requirements = {
            "yaxunit": {
                "required": True,
                "kind": "path",
                "path": "missing-yaxunit",
                "environment": None,
            }
        }
        result = ONEC_TEST.build_doctor_result(
            self.repository,
            "onec-development",
            requirements,
        )

        self.assertEqual(result["status"], "not_ready")
        yaxunit = next(
            check for check in result["checks"] if check["id"] == "yaxunit"
        )
        self.assertEqual(yaxunit["status"], "fail")

    def test_existing_required_paths_are_ready(self) -> None:
        platform = self.repository / "tools" / "1cv8.exe"
        infobase = self.repository / "test-db"
        yaxunit = self.repository / "tests" / "yaxunit"
        bsl = self.repository / "tools" / "bsl-language-server.exe"
        platform.parent.mkdir(parents=True)
        platform.write_text("", encoding="utf-8")
        infobase.mkdir()
        yaxunit.mkdir(parents=True)
        bsl.write_text("", encoding="utf-8")

        requirements = {
            "platform_1c": {
                "required": True,
                "kind": "executable",
                "path": str(platform),
            },
            "infobase": {
                "required": True,
                "kind": "path",
                "path": str(infobase),
            },
            "yaxunit": {
                "required": True,
                "kind": "path",
                "path": str(yaxunit),
            },
            "bsl_language_server": {
                "required": True,
                "kind": "executable",
                "path": str(bsl),
            },
        }
        result = ONEC_TEST.build_doctor_result(
            self.repository,
            "onec-development",
            requirements,
        )

        self.assertEqual(result["status"], "ready")
        self.assertTrue(
            all(check["status"] == "pass" for check in result["checks"])
        )

    def test_python_requirement_matches_current_runtime(self) -> None:
        result = ONEC_TEST.build_doctor_result(
            self.repository,
            "onec-development",
            {},
        )
        python = next(
            check for check in result["checks"] if check["id"] == "python"
        )

        self.assertEqual(python["status"], "pass")
        self.assertEqual(
            python["version"],
            ".".join(str(item) for item in sys.version_info[:3]),
        )

    def test_version_command_records_component_version(self) -> None:
        component = self.repository / "component.jar"
        component.write_text("", encoding="utf-8")
        requirements = {
            "bsl_language_server": {
                "required": True,
                "kind": "executable",
                "path": str(component),
                "versionCommand": [
                    sys.executable,
                    "-c",
                    "print('version: 1.0.3')",
                    "{path}",
                ],
            }
        }

        result = ONEC_TEST.build_doctor_result(
            self.repository,
            "onec-development",
            requirements,
        )
        bsl = next(
            check
            for check in result["checks"]
            if check["id"] == "bsl_language_server"
        )

        self.assertEqual(result["status"], "ready")
        self.assertEqual(bsl["version"], "version: 1.0.3")

    def test_failed_required_version_command_blocks_environment(self) -> None:
        component = self.repository / "component.jar"
        component.write_text("", encoding="utf-8")
        requirements = {
            "bsl_language_server": {
                "required": True,
                "kind": "executable",
                "path": str(component),
                "versionCommand": [
                    sys.executable,
                    "-c",
                    "raise SystemExit(9)",
                ],
            }
        }

        result = ONEC_TEST.build_doctor_result(
            self.repository,
            "onec-development",
            requirements,
        )

        self.assertEqual(result["status"], "not_ready")


if __name__ == "__main__":
    unittest.main()
