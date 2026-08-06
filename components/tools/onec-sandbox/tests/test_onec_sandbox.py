import json
import hashlib
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "runtime"))
from onec_sandbox import (  # noqa: E402
    BackendError,
    PolicyError,
    authorize,
    execute_request,
    inspect_payload,
    load_registry,
    validate_backup_manifest,
    validate_tool_result,
    validate_registry,
)


class MockMcpHandler(BaseHTTPRequestHandler):
    token = "test-token"
    require_authentication = True

    def log_message(self, *_args):
        return

    def do_POST(self):
        if self.require_authentication and self.headers.get("Authorization") != f"Bearer {self.token}":
            self.send_response(401)
            self.end_headers()
            return
        length = int(self.headers.get("Content-Length", "0"))
        message = json.loads(self.rfile.read(length).decode("utf-8"))
        method = message["method"]
        if method == "initialize":
            response = {"jsonrpc": "2.0", "id": message["id"], "result": {"protocolVersion": "2025-03-26"}}
            session = "test-session"
        elif method == "notifications/initialized":
            response = None
            session = None
        else:
            response = {
                "jsonrpc": "2.0",
                "id": message["id"],
                "result": {"content": [{"type": "text", "text": "{\"success\":true}"}]},
            }
            session = None
        self.send_response(202 if response is None else 200)
        self.send_header("Content-Type", "text/event-stream")
        if session:
            self.send_header("Mcp-Session-Id", session)
        self.end_headers()
        if response is not None:
            data = json.dumps(response, ensure_ascii=False, indent=2)
            self.wfile.write("\n".join(f"data: {line}" for line in data.splitlines()).encode("utf-8"))


class SandboxPolicyTests(unittest.TestCase):
    def registry(self, endpoint=None):
        tool_dev = {
            "id": "tool-dev",
            "purpose": "tool-development",
            "connection": "test",
            "allowedOperations": ["query-read", "code-read"],
            "productionMarker": False,
        }
        if endpoint:
            tool_dev["mcp"] = {
                "endpoint": endpoint,
                "tokenEnvironment": "ONEC_SANDBOX_TEST_TOKEN",
                "timeoutSeconds": 5,
            }
        return {
            "schemaVersion": 1,
            "databases": [
                tool_dev,
                {
                    "id": "copy",
                    "purpose": "production-copy",
                    "connection": "copy",
                    "allowedOperations": ["query-read", "migration"],
                    "productionMarker": False,
                    "backupRequiredFor": ["migration"],
                },
                {
                    "id": "prod",
                    "purpose": "production",
                    "connection": "prod",
                    "allowedOperations": [],
                    "productionMarker": True,
                },
            ],
        }

    def test_tool_development_allows_read_code(self):
        self.assertTrue(authorize(self.registry(), "tool-dev", "code-read", False)["authorized"])

    def test_tool_development_rejects_write(self):
        with self.assertRaises(PolicyError):
            authorize(self.registry(), "tool-dev", "code-write", False)

    def test_production_is_always_rejected(self):
        with self.assertRaises(PolicyError):
            authorize(self.registry(), "prod", "query-read", False)

    def test_migration_requires_backup(self):
        with self.assertRaises(PolicyError):
            authorize(self.registry(), "copy", "migration", False)
        self.assertTrue(authorize(self.registry(), "copy", "migration", True)["authorized"])

    def test_registry_can_be_loaded_with_utf8_bom(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "registry.json"
            path.write_text(json.dumps(self.registry()), encoding="utf-8-sig")
            self.assertEqual(load_registry(path)["schemaVersion"], 1)

    def test_remote_tool_development_endpoint_is_rejected(self):
        registry = self.registry("https://example.com/mcp")
        with self.assertRaises(PolicyError):
            validate_registry(registry)

    def test_read_query_is_accepted(self):
        result = inspect_payload("query-read", "ВЫБРАТЬ 1 КАК Значение")
        self.assertTrue(result["safeForPilot"])

    def test_locking_or_temporary_query_is_rejected(self):
        for query in ("ВЫБРАТЬ 1 ПОМЕСТИТЬ ВТ", "ВЫБРАТЬ * ИЗ Справочник.Т ДЛЯ ИЗМЕНЕНИЯ"):
            with self.subTest(query=query), self.assertRaises(PolicyError):
                inspect_payload("query-read", query)

    def test_read_code_is_accepted(self):
        result = inspect_payload("code-read", "Результат = Метаданные.Имя;")
        self.assertTrue(result["safeForPilot"])

    def test_write_and_dynamic_code_are_rejected(self):
        for code in (
            "Результат = Объект.Записать();",
            'Результат = Выполнить("Сообщить(1)");',
            "УстановитьПривилегированныйРежим(Истина); Результат = 1;",
        ):
            with self.subTest(code=code), self.assertRaises(PolicyError):
                inspect_payload("code-read", code)

    def test_write_requires_explicit_mutation_and_rejects_external_effects(self):
        self.assertTrue(
            inspect_payload(
                "code-write",
                'ЗаписьЖурналаРегистрации("onec-sandbox.validation"); Результат = Истина;',
            )["safeForPilot"]
        )
        for code in (
            "Результат = 1;",
            'ЗапуститьПриложение("cmd.exe"); Результат = Истина;',
        ):
            with self.subTest(code=code), self.assertRaises(PolicyError):
                inspect_payload("code-write", code)

    def test_backup_manifest_is_bound_to_database_and_hash(self):
        with tempfile.TemporaryDirectory() as folder:
            backup = Path(folder) / "copy.dt"
            backup.write_bytes(b"verified backup")
            manifest = Path(folder) / "backup.json"
            manifest.write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "database": "copy",
                        "createdAtUtc": "2999-01-01T00:00:00+00:00",
                        "backupPath": str(backup),
                        "sha256": hashlib.sha256(backup.read_bytes()).hexdigest(),
                        "sizeBytes": backup.stat().st_size,
                        "verified": True,
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(PolicyError):
                validate_backup_manifest(manifest, "copy")

            data = json.loads(manifest.read_text(encoding="utf-8"))
            from datetime import datetime, timezone

            data["createdAtUtc"] = datetime.now(timezone.utc).isoformat()
            manifest.write_text(json.dumps(data), encoding="utf-8")
            self.assertEqual(validate_backup_manifest(manifest, "copy")["database"], "copy")
            with self.assertRaises(PolicyError):
                validate_backup_manifest(manifest, "another")

    def test_mutation_execute_requires_backup_manifest(self):
        registry = self.registry()
        registry["databases"][1]["allowedOperations"].append("code-write")
        with tempfile.TemporaryDirectory() as folder, self.assertRaises(PolicyError):
            execute_request(
                registry,
                "copy",
                "code-write",
                'ЗаписьЖурналаРегистрации("test"); Результат = Истина;',
                Path(folder) / "audit.jsonl",
            )

    def test_application_level_error_is_not_success(self):
        with self.assertRaises(PolicyError):
            inspect_payload("code-write", "Результат = 1;")
        with self.assertRaises(BackendError):
            validate_tool_result(
                {"content": [{"type": "text", "text": '{"success":false,"error":"failure"}'}]}
            )

    def test_unprotected_backend_is_rejected_when_authentication_is_required(self):
        class UnprotectedHandler(MockMcpHandler):
            require_authentication = False

        server = ThreadingHTTPServer(("127.0.0.1", 0), UnprotectedHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        old_token = os.environ.get("ONEC_SANDBOX_TEST_TOKEN")
        os.environ["ONEC_SANDBOX_TEST_TOKEN"] = MockMcpHandler.token
        try:
            with tempfile.TemporaryDirectory() as folder:
                registry = self.registry(f"http://127.0.0.1:{server.server_port}/mcp")
                registry["databases"][0]["mcp"]["requireBackendAuthentication"] = True
                with self.assertRaises(BackendError):
                    execute_request(
                        registry,
                        "tool-dev",
                        "code-read",
                        "Результат = 1;",
                        Path(folder) / "audit.jsonl",
                    )
        finally:
            server.shutdown()
            server.server_close()
            if old_token is None:
                os.environ.pop("ONEC_SANDBOX_TEST_TOKEN", None)
            else:
                os.environ["ONEC_SANDBOX_TEST_TOKEN"] = old_token

    def test_execute_uses_mcp_and_writes_hash_only_audit(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), MockMcpHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        old_token = os.environ.get("ONEC_SANDBOX_TEST_TOKEN")
        os.environ["ONEC_SANDBOX_TEST_TOKEN"] = MockMcpHandler.token
        try:
            with tempfile.TemporaryDirectory() as folder:
                audit = Path(folder) / "audit.jsonl"
                registry = self.registry(f"http://127.0.0.1:{server.server_port}/mcp")
                result = execute_request(registry, "tool-dev", "code-read", "Результат = 1;", audit)
                self.assertIn("result", result)
                record = json.loads(audit.read_text(encoding="utf-8"))
                self.assertEqual(record["status"], "success")
                self.assertIn("payloadSha256", record)
                self.assertNotIn("Результат", audit.read_text(encoding="utf-8"))
        finally:
            server.shutdown()
            server.server_close()
            if old_token is None:
                os.environ.pop("ONEC_SANDBOX_TEST_TOKEN", None)
            else:
                os.environ["ONEC_SANDBOX_TEST_TOKEN"] = old_token


if __name__ == "__main__":
    unittest.main()
