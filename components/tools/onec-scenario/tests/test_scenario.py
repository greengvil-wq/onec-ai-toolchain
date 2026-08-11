import importlib.util
import json
import tempfile
import unittest
from pathlib import Path


RUNTIME = Path(__file__).parents[1] / "runtime" / "onec_scenario.py"
SPEC = importlib.util.spec_from_file_location("onec_scenario", RUNTIME)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MODULE)


def valid_scenario():
    return {
        "schemaVersion": 1,
        "id": "smoke",
        "actors": {"initiator": {"role": "Инициатор"}},
        "steps": [
            {"actor": "initiator", "action": "page.open", "params": {"path": ""}},
            {"actor": "initiator", "action": "session.login", "emit": "ready"},
            {
                "actor": "initiator",
                "action": "text.assert_visible",
                "params": {"text": "Главное"},
                "waitFor": "ready",
            },
        ],
    }


class ScenarioContractTests(unittest.TestCase):
    def test_rac_blocks_are_parsed(self):
        blocks = MODULE.parse_rac_blocks(
            "session : first\nuser-name : User A\n\nsession : second\n"
        )
        self.assertEqual(blocks[0]["user-name"], "User A")
        self.assertEqual(blocks[1]["session"], "second")

    def test_valid_scenario_returns_compact_summary(self):
        summary = MODULE.validate_scenario(valid_scenario())
        self.assertEqual(summary["actors"], 1)
        self.assertEqual(summary["steps"], 3)
        self.assertIn("session.login", summary["actions"])

    def test_unknown_action_is_fail_closed(self):
        scenario = valid_scenario()
        scenario["steps"][0]["action"] = "page.eval"
        with self.assertRaises(MODULE.ContractError):
            MODULE.validate_scenario(scenario)

    def test_unknown_actor_is_rejected(self):
        scenario = valid_scenario()
        scenario["steps"][0]["actor"] = "missing"
        with self.assertRaises(MODULE.ContractError):
            MODULE.validate_scenario(scenario)

    def test_wait_before_emit_is_rejected(self):
        scenario = valid_scenario()
        scenario["steps"][0]["waitFor"] = "ready"
        with self.assertRaises(MODULE.ContractError):
            MODULE.validate_scenario(scenario)

    def test_json_writer_uses_utf8_without_bom(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "result.json"
            MODULE.write_json(path, {"value": "Инициатор"})
            raw = path.read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
            self.assertEqual(json.loads(raw.decode("utf-8"))["value"], "Инициатор")

    def test_production_environment_is_rejected(self):
        config = {
            "schemaVersion": 1,
            "environment": {"id": "prod", "kind": "production"},
            "baseUrl": "https://example.invalid/",
            "actors": {},
            "elements": {},
        }
        with self.assertRaises(MODULE.ContractError):
            MODULE.validate_config(config, valid_scenario())

    def test_literal_password_is_rejected(self):
        config = {
            "schemaVersion": 1,
            "environment": {"id": "copy", "kind": "development-copy"},
            "baseUrl": "http://localhost/",
            "actors": {
                "initiator": {
                    "usernameEnv": "USER_ENV",
                    "passwordEnv": "PASSWORD_ENV",
                    "password": "secret",
                }
            },
            "elements": {
                "login.username": {},
                "login.password": {},
                "login.submit": {},
            },
        }
        with self.assertRaises(MODULE.ContractError):
            MODULE.validate_config(config, valid_scenario())


if __name__ == "__main__":
    unittest.main()
