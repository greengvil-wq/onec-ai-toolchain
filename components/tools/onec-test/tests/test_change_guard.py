from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path


RUNTIME = Path(__file__).parents[1] / "runtime" / "onec_change_guard.py"
SPEC = importlib.util.spec_from_file_location("onec_change_guard", RUNTIME)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MODULE)


class ChangeGuardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.repository = Path(self.temp.name)
        self.app = self.repository / "src/cf/CommonModules/Feature/Ext/Module.bsl"
        self.tests = self.repository / "src/tests/Feature/CommonModules/Test/Ext/Module.bsl"
        self.app.parent.mkdir(parents=True)
        self.tests.parent.mkdir(parents=True)
        self.app.write_text("Функция Значение()\nВозврат 1;\nКонецФункции\n", encoding="utf-8")
        self.tests.write_text(
            'Процедура ИсполняемыеСценарии()\nЮТТесты.ДобавитьТест("СтарыйТест");\nКонецПроцедуры\n',
            encoding="utf-8",
        )
        self.baseline = MODULE.snapshot(self.repository)

    def tearDown(self):
        self.temp.cleanup()

    def test_application_change_without_new_test_is_rejected(self):
        self.app.write_text("Функция Значение()\nВозврат 2;\nКонецФункции\n", encoding="utf-8")
        plan = MODULE.evaluate(self.baseline, self.repository, [], None)
        self.assertEqual(plan["coverageStatus"], "insufficient_coverage")

    def test_application_and_new_test_are_linked(self):
        self.app.write_text("Функция Значение()\nВозврат 2;\nКонецФункции\n", encoding="utf-8")
        self.tests.write_text(
            self.tests.read_text(encoding="utf-8")
            + 'ЮТТесты.ДобавитьТест("НовоеПоведение");\n',
            encoding="utf-8",
        )
        plan = MODULE.evaluate(self.baseline, self.repository, [], None)
        self.assertEqual(plan["coverageStatus"], "sufficient")
        self.assertEqual(plan["expectedTests"], ["НовоеПоведение"])

    def test_justification_allows_non_behavioral_application_change(self):
        self.app.write_text("// комментарий\n" + self.app.read_text(encoding="utf-8"), encoding="utf-8")
        plan = MODULE.evaluate(
            self.baseline, self.repository, [], "Only documentation comment changed."
        )
        self.assertEqual(plan["coverageStatus"], "sufficient")

    def test_junit_must_contain_expected_test_and_full_count(self):
        plan = {"expectedTests": ["НовоеПоведение"], "currentTestCount": 2}
        junit = self.repository / "junit.xml"
        junit.write_text(
            '<testsuites><testsuite tests="2" errors="0" failures="0" skipped="0">'
            '<testcase name="СтарыйТест"/><testcase name="НовоеПоведение"/>'
            '</testsuite></testsuites>',
            encoding="utf-8",
        )
        result = MODULE.verify_junit(plan, junit)
        self.assertEqual(result["status"], "pass")

    def test_old_green_suite_cannot_substitute_new_test(self):
        plan = {"expectedTests": ["НовоеПоведение"], "currentTestCount": 2}
        junit = self.repository / "junit.xml"
        junit.write_text(
            '<testsuites><testsuite tests="1" errors="0" failures="0" skipped="0">'
            '<testcase name="СтарыйТест"/></testsuite></testsuites>',
            encoding="utf-8",
        )
        result = MODULE.verify_junit(plan, junit)
        self.assertEqual(result["status"], "fail")
        self.assertEqual(result["missingExpectedTests"], ["НовоеПоведение"])

    def test_failed_root_testsuite_is_rejected(self):
        plan = {"expectedTests": ["НовоеПоведение"], "currentTestCount": 1}
        junit = self.repository / "junit.xml"
        junit.write_text(
            '<testsuite tests="1" errors="0" failures="1" skipped="0">'
            '<testcase name="НовоеПоведение"><failure message="defect"/>'
            '</testcase></testsuite>',
            encoding="utf-8",
        )

        result = MODULE.verify_junit(plan, junit)

        self.assertEqual(result["status"], "fail")
        self.assertEqual(result["failures"], 1)

    def test_substring_of_expected_test_does_not_prove_coverage(self):
        plan = {"expectedTests": ["NewTest"], "currentTestCount": 1}
        junit = self.repository / "junit.xml"
        junit.write_text(
            '<testsuite tests="1" errors="0" failures="0" skipped="0">'
            '<testcase name="NotNewTest"/></testsuite>',
            encoding="utf-8",
        )

        result = MODULE.verify_junit(plan, junit)

        self.assertEqual(result["status"], "fail")
        self.assertEqual(result["missingExpectedTests"], ["NewTest"])

    def test_classname_qualified_identifier_must_match_exactly(self):
        plan = {"expectedTests": ["Approval::NewTest"], "currentTestCount": 1}
        junit = self.repository / "junit.xml"
        junit.write_text(
            '<testsuite tests="1" errors="0" failures="0" skipped="0">'
            '<testcase classname="Approval" name="NewTest"/></testsuite>',
            encoding="utf-8",
        )

        result = MODULE.verify_junit(plan, junit)

        self.assertEqual(result["status"], "pass")

    def test_unknown_junit_root_is_rejected(self):
        junit = self.repository / "junit.xml"
        junit.write_text("<report/>", encoding="utf-8")

        with self.assertRaises(MODULE.GuardError):
            MODULE.verify_junit({}, junit)


if __name__ == "__main__":
    unittest.main()
