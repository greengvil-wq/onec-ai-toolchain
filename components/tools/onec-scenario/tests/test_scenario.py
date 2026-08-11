import importlib.util
import json
import os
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

    def test_registration_log_errors_fail_the_quality_gate(self):
        summary = MODULE.summarize_registration_events(
            [
                {"Level": "Information"},
                {"Level": "Warning"},
                {"Level": "Error"},
            ]
        )
        self.assertEqual(summary["gate"], "fail")
        self.assertEqual(summary["events"], 3)
        self.assertEqual(summary["warnings"], 1)
        self.assertEqual(summary["errors"], 1)

    def test_authentication_error_blocks_even_with_information_level(self):
        summary = MODULE.summarize_registration_events(
            [
                {
                    "Level": "Information",
                    "Event": "_$Session$_.AuthenticationError",
                }
            ]
        )
        self.assertEqual(summary["gate"], "fail")
        self.assertEqual(summary["blockingEvents"], 1)

    def test_initial_authentication_probe_is_unblocked_by_success_in_same_session(self):
        summary = MODULE.summarize_registration_events(
            [
                {
                    "Level": "Information",
                    "Event": "_$Session$_.AuthenticationError",
                    "Connection": "10",
                    "Session": "1",
                },
                {
                    "Level": "Information",
                    "Event": "_$Session$_.Authentication",
                    "Connection": "10",
                    "Session": "1",
                },
            ]
        )
        self.assertEqual(summary["gate"], "pass")
        self.assertEqual(summary["blockingEvents"], 0)

    def test_cluster_user_matching_normalizes_case_and_unicode(self):
        self.assertEqual(
            MODULE.ClusterSessionCleaner.normalize_user("  ВАСИЛЬЕВ И. "),
            MODULE.ClusterSessionCleaner.normalize_user("Васильев И."),
        )

    def test_cleanup_can_terminate_exactly_one_new_target_web_session(self):
        cleaner = MODULE.ClusterSessionCleaner.__new__(MODULE.ClusterSessionCleaner)
        cleaner.config = {
            "clusterSessionCleanup": {
                "adminEndpoint": "localhost:1545",
                "terminateUniqueNewTargetWebSession": True,
            }
        }
        cleaner.before = set()
        cleaner.infobase = "target-infobase"
        cleaner.cluster = "cluster-id"
        cleaner.actor_users = set()
        cleaner.sessions = lambda: [
            {
                "session": "session-id",
                "infobase": "target-infobase",
                "app-id": "WebClient",
                "user-name": "unexpected-display-name",
            }
        ]
        calls = []
        cleaner.run_rac = lambda arguments: calls.append(arguments) or ""
        cleaner.stop = lambda: None

        result = cleaner.cleanup()

        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["terminatedSessions"], ["session-id"])
        self.assertEqual(calls[0][0:2], ["session", "terminate"])

    def test_cleanup_preserves_multiple_unidentified_target_web_sessions(self):
        cleaner = MODULE.ClusterSessionCleaner.__new__(MODULE.ClusterSessionCleaner)
        cleaner.config = {
            "clusterSessionCleanup": {
                "adminEndpoint": "localhost:1545",
                "terminateUniqueNewTargetWebSession": True,
            }
        }
        cleaner.before = set()
        cleaner.infobase = "target-infobase"
        cleaner.cluster = "cluster-id"
        cleaner.actor_users = set()
        cleaner.sessions = lambda: [
            {
                "session": session_id,
                "infobase": "target-infobase",
                "app-id": "WebClient",
                "user-name": "unidentified",
            }
            for session_id in ("first", "second")
        ]
        calls = []
        cleaner.run_rac = lambda arguments: calls.append(arguments) or ""
        cleaner.stop = lambda: None

        result = cleaner.cleanup()

        self.assertEqual(result["status"], "warn")
        self.assertEqual(result["preservedNewSessions"], ["first", "second"])
        self.assertEqual(calls, [])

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

    def test_explicit_password_optional_maps_missing_environment_to_empty(self):
        config = {
            "actors": {
                "initiator": {
                    "usernameEnv": "USER_ENV",
                    "passwordEnv": "PASSWORD_ENV_THAT_MUST_NOT_EXIST",
                    "passwordOptional": True,
                }
            }
        }
        os.environ.pop("PASSWORD_ENV_THAT_MUST_NOT_EXIST", None)
        runner = MODULE.PlaywrightRunner(
            valid_scenario(), config, Path.cwd(), "test"
        )
        self.assertEqual(runner.env_secret("initiator", "passwordEnv"), "")

    def test_isolated_server_and_cluster_cleanup_are_mutually_exclusive(self):
        config = {
            "schemaVersion": 1,
            "environment": {"id": "copy", "kind": "development-copy"},
            "baseUrl": "http://localhost:8315/",
            "actors": {
                "initiator": {
                    "usernameEnv": "USER_ENV",
                    "passwordEnv": "PASSWORD_ENV",
                }
            },
            "elements": {
                "login.username": {"by": "css", "value": "#user"},
                "login.password": {"by": "css", "value": "#password"},
                "login.submit": {"by": "css", "value": "#submit"},
            },
            "clusterSessionCleanup": {
                "enabled": True,
                "rasExecutableEnv": "RAS_ENV",
                "racExecutableEnv": "RAC_ENV",
                "agentEndpoint": "localhost:1540",
                "adminEndpoint": "localhost:1545",
                "infobase": "copy",
            },
            "isolatedStandaloneServer": {
                "enabled": True,
                "ibsrvExecutableEnv": "IBSRV_ENV",
                "ibcmdExecutableEnv": "IBCMD_ENV",
                "databasePathEnv": "DB_ENV",
                "httpPort": 8315,
            },
        }
        with self.assertRaises(MODULE.ContractError):
            MODULE.validate_config(config, valid_scenario())

    def test_isolated_server_requires_matching_local_base_url(self):
        config = {
            "schemaVersion": 1,
            "environment": {"id": "copy", "kind": "development-copy"},
            "baseUrl": "http://example.invalid/",
            "actors": {
                "initiator": {
                    "usernameEnv": "USER_ENV",
                    "passwordEnv": "PASSWORD_ENV",
                }
            },
            "elements": {
                "login.username": {"by": "css", "value": "#user"},
                "login.password": {"by": "css", "value": "#password"},
                "login.submit": {"by": "css", "value": "#submit"},
            },
            "isolatedStandaloneServer": {
                "enabled": True,
                "ibsrvExecutableEnv": "IBSRV_ENV",
                "ibcmdExecutableEnv": "IBCMD_ENV",
                "databasePathEnv": "DB_ENV",
                "httpPort": 8315,
            },
        }
        with self.assertRaises(MODULE.ContractError):
            MODULE.validate_config(config, valid_scenario())

    def test_isolated_log_configuration_is_written_under_private_localappdata(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = {"isolatedStandaloneServer": {}}
            server = MODULE.IsolatedStandaloneServer(config, root / "output", "run")
            path = server.write_logcfg(root / "private-local-app-data")
            self.assertEqual(
                path,
                root
                / "private-local-app-data"
                / "1C"
                / "1cv8"
                / "conf"
                / "logcfg.xml",
            )
            text = path.read_text(encoding="utf-8")
            self.assertIn("technological", text)
            self.assertIn('value="EXCP"', text)
            self.assertIn(str(server.tech_log), text)

    def test_server_logcfg_is_filtered_and_original_is_restored(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_dir = root / "conf"
            config_dir.mkdir()
            logcfg = config_dir / "logcfg.xml"
            original = b"<config original='true'/>"
            logcfg.write_bytes(original)
            os.environ["TEST_LOGCFG_PATH"] = str(logcfg)
            try:
                config = {
                    "serverTechnologicalLog": {
                        "configPathEnv": "TEST_LOGCFG_PATH",
                        "infobase": "UT2507",
                        "reloadSeconds": 0,
                    }
                }
                evidence = MODULE.ServerTechnologicalLog(
                    config, root / "output", "run"
                )
                evidence.start()
                installed = logcfg.read_text(encoding="utf-8")
                self.assertIn('property="p:processName"', installed)
                self.assertIn('value="UT2507"', installed)
                process_dir = evidence.tech_log / "rphost_1"
                process_dir.mkdir()
                (process_dir / "test.log").write_text(
                    "00:00.0000-1,CONN,1,process=rphost\n", encoding="utf-8"
                )
                summary = evidence.stop_and_collect()
                self.assertEqual(summary["status"], "pass")
                self.assertEqual(summary["gate"], "pass")
                self.assertEqual(logcfg.read_bytes(), original)
            finally:
                os.environ.pop("TEST_LOGCFG_PATH", None)

    def test_server_log_ignores_declared_expected_exception_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = {
                "serverTechnologicalLog": {
                    "ignoredEventPatterns": ["expected probe"],
                }
            }
            evidence = MODULE.ServerTechnologicalLog(config, root / "output", "run")
            process_dir = evidence.tech_log / "rphost_1"
            process_dir.mkdir(parents=True)
            (process_dir / "test.log").write_text(
                "00:00.000001-0,EXCP,2,level=WARNING,Descr='expected probe'\n"
                "00:00.000002-0,CONN,1,level=INFO\n",
                encoding="utf-8",
            )
            summary = evidence.summarize()
            self.assertEqual(summary["gate"], "pass")
            self.assertEqual(summary["events"], 2)
            self.assertEqual(summary["exceptions"], 1)
            self.assertEqual(summary["ignoredEvents"], 1)
            self.assertEqual(summary["blockingEvents"], 0)

    def test_server_log_keeps_undeclared_query_error_blocking(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = {"serverTechnologicalLog": {"ignoredEventPatterns": []}}
            evidence = MODULE.ServerTechnologicalLog(config, root / "output", "run")
            process_dir = evidence.tech_log / "rphost_1"
            process_dir.mkdir(parents=True)
            (process_dir / "test.log").write_text(
                "00:00.000001-0,QERR,2,level=ERROR,Descr='unexpected'\n",
                encoding="utf-8",
            )
            summary = evidence.summarize()
            self.assertEqual(summary["gate"], "fail")
            self.assertEqual(summary["queryErrors"], 1)
            self.assertEqual(summary["blockingEvents"], 1)


if __name__ == "__main__":
    unittest.main()
