from __future__ import annotations

import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path


COMPONENT_ROOT = Path(__file__).resolve().parents[1]
TOOLCHAIN_ROOT = COMPONENT_ROOT.parents[2]
RUNTIME_PATH = COMPONENT_ROOT / "runtime" / "onec_test.py"
POLICY_PATH = (
    TOOLCHAIN_ROOT
    / "components"
    / "policies"
    / "onec-development"
    / "test-policy.json"
)

SPEC = importlib.util.spec_from_file_location("onec_test", RUNTIME_PATH)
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


class PlanTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.repository = Path(self.temporary.name)
        run_git(self.repository, "init", "-b", "main")
        run_git(self.repository, "config", "user.name", "onec-test")
        run_git(
            self.repository,
            "config",
            "user.email",
            "onec-test@example.invalid",
        )
        self.policy = json.loads(POLICY_PATH.read_text(encoding="utf-8"))

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def commit_file(self, relative_path: str, content: str) -> None:
        path = self.repository / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        run_git(self.repository, "add", "--", relative_path)
        run_git(self.repository, "commit", "-m", "test change")

    def create_change(
        self,
        initial_path: str,
        initial_content: str,
        changes: dict[str, str],
    ) -> dict[str, object]:
        self.commit_file(initial_path, initial_content)
        for relative_path, content in changes.items():
            path = self.repository / relative_path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        run_git(self.repository, "add", "--all")
        run_git(self.repository, "commit", "-m", "changed implementation")
        return ONEC_TEST.collect_change(
            self.repository,
            "HEAD~1",
            "HEAD",
        )

    def build(self, change: dict[str, object]) -> dict[str, object]:
        advisor = ONEC_TEST.load_advisor(None)
        return ONEC_TEST.build_plan(
            "onec-development",
            change,
            self.policy,
            advisor,
        )

    def check_ids(self, plan: dict[str, object]) -> list[str]:
        return [item["id"] for item in plan["checks"]]

    def test_bsl_module_has_deterministic_plan(self) -> None:
        path = "src/cf/CommonModules/Example/Ext/Module.bsl"
        change = self.create_change(
            path,
            "Функция Значение() Экспорт\n    Возврат 1;\nКонецФункции\n",
            {
                path: (
                    "Функция Значение() Экспорт\n"
                    "    Возврат 2;\n"
                    "КонецФункции\n"
                )
            },
        )
        first = self.build(change)
        second = self.build(change)

        self.assertEqual(first, second)
        self.assertEqual(first["risk"], "low")
        self.assertIn("bsl_syntax", self.check_ids(first))
        self.assertIn("target_yaxunit", self.check_ids(first))
        self.assertIn("dependent_tests", self.check_ids(first))

    def test_permission_change_raises_risk_and_adds_integration(self) -> None:
        path = "src/cf/CommonModules/Security/Ext/Module.bsl"
        change = self.create_change(
            path,
            "Функция Доступ() Экспорт\n    Возврат Ложь;\nКонецФункции\n",
            {
                path: (
                    "Функция Доступ() Экспорт\n"
                    "    Возврат ПроверитьПраво();\n"
                    "КонецФункции\n"
                )
            },
        )
        plan = self.build(change)

        self.assertEqual(plan["risk"], "high")
        self.assertIn("integration_test", self.check_ids(plan))
        integration = next(
            item
            for item in plan["checks"]
            if item["id"] == "integration_test"
        )
        self.assertIn(
            "content_rule:permissions",
            integration["requiredBy"],
        )

    def test_test_module_does_not_require_dependent_tests(self) -> None:
        path = "src/tests/Approval/CommonModules/TestApproval/Ext/Module.bsl"
        change = self.create_change(
            path,
            "Процедура Тест() Экспорт\nКонецПроцедуры\n",
            {
                path: (
                    "Процедура Тест() Экспорт\n"
                    "    ЮТест.ОжидаетЧто(Истина).Равно(Истина);\n"
                    "КонецПроцедуры\n"
                )
            },
        )
        plan = self.build(change)
        ids = self.check_ids(plan)

        self.assertIn("target_yaxunit", ids)
        self.assertNotIn("dependent_tests", ids)

    def test_form_and_common_module_merge_required_checks(self) -> None:
        initial = "src/cf/CommonModules/Example/Ext/Module.bsl"
        form = "src/cf/Documents/Order/Forms/DocumentForm/Ext/Form.xml"
        change = self.create_change(
            initial,
            "Процедура Выполнить() Экспорт\nКонецПроцедуры\n",
            {
                initial: (
                    "Процедура Выполнить() Экспорт\n"
                    "    Сообщить(\"Изменено\");\n"
                    "КонецПроцедуры\n"
                ),
                form: "<Form><Title>Order</Title></Form>\n",
            },
        )
        plan = self.build(change)
        ids = self.check_ids(plan)

        self.assertIn("form_validate", ids)
        self.assertIn("target_ui_test", ids)
        self.assertIn("dependent_tests", ids)
        self.assertEqual(len(ids), len(set(ids)))

    def test_untracked_bsl_module_is_included_in_worktree_plan(self) -> None:
        self.commit_file("README.md", "baseline\n")
        path = "src/cf/CommonModules/NewModule/Ext/Module.bsl"
        source = self.repository / path
        source.parent.mkdir(parents=True)
        source.write_text(
            "Функция НоваяФункция() Экспорт\n"
            "    Возврат Истина;\n"
            "КонецФункции\n",
            encoding="utf-8",
        )

        change = ONEC_TEST.collect_change(self.repository, "HEAD", "WORKTREE")
        plan = self.build(change)

        self.assertEqual(change["files"], [path])
        self.assertIn("bsl_syntax", self.check_ids(plan))
        self.assertIn("partial_load", self.check_ids(plan))
        self.assertIn("update_db_cfg", self.check_ids(plan))
        self.assertIn("target_yaxunit", self.check_ids(plan))

    def test_cyrillic_path_is_not_quoted_or_corrupted(self) -> None:
        path = "src/cf/CommonModules/Расчеты/Ext/Module.bsl"
        self.commit_file(path, "Функция Сумма() Экспорт\nВозврат 1;\nКонецФункции\n")
        run_git(self.repository, "config", "core.quotePath", "true")
        (self.repository / path).write_text(
            "Функция Сумма() Экспорт\nВозврат 2;\nКонецФункции\n",
            encoding="utf-8",
        )

        change = ONEC_TEST.collect_change(self.repository, "HEAD", "WORKTREE")
        plan = self.build(change)

        self.assertEqual(change["files"], [path])
        self.assertIn("bsl_syntax", self.check_ids(plan))

    def test_staged_and_unstaged_changes_are_collected(self) -> None:
        path = "src/cf/CommonModules/Example/Ext/Module.bsl"
        self.commit_file(path, "Функция Значение() Экспорт\nВозврат 1;\nКонецФункции\n")
        source = self.repository / path
        source.write_text("Функция Значение() Экспорт\nВозврат 2;\nКонецФункции\n", encoding="utf-8")
        run_git(self.repository, "add", "--", path)
        source.write_text("Функция Значение() Экспорт\nВозврат 3;\nКонецФункции\n", encoding="utf-8")

        change = ONEC_TEST.collect_change(self.repository, "HEAD", "WORKTREE")

        self.assertEqual(change["files"], [path])

    def test_rename_uses_destination_path(self) -> None:
        original = "src/cf/CommonModules/Old/Ext/Module.bsl"
        renamed = "src/cf/CommonModules/New/Ext/Module.bsl"
        self.commit_file(original, "Функция Значение() Экспорт\nВозврат 1;\nКонецФункции\n")
        (self.repository / renamed).parent.mkdir(parents=True)
        run_git(self.repository, "mv", original, renamed)

        change = ONEC_TEST.collect_change(self.repository, "HEAD", "WORKTREE")

        self.assertEqual(change["files"], [renamed])

    def test_ignored_files_do_not_enter_worktree_change(self) -> None:
        self.commit_file(".gitignore", "ignored/\n")
        ignored = self.repository / "ignored" / "Module.bsl"
        ignored.parent.mkdir(parents=True)
        ignored.write_text("Процедура Игнорировать()\nКонецПроцедуры\n", encoding="utf-8")

        change = ONEC_TEST.collect_change(self.repository, "HEAD", "WORKTREE")

        self.assertEqual(change["files"], [])


if __name__ == "__main__":
    unittest.main()
