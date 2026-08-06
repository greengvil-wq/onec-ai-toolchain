#!/usr/bin/env python3
"""Fail-closed authorization and MCP execution gate for 1C."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import ProxyHandler, Request, build_opener


PURPOSES = {"tool-development", "production-copy", "production"}
OPERATIONS = {"query-read", "code-read", "code-write", "migration"}
EXECUTABLE_OPERATIONS = {"query-read", "code-read"}
TOOL_DEVELOPMENT_OPERATIONS = {"query-read", "code-read"}
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
DENIED_QUERY_PATTERNS = {
    "temporary-table": re.compile(r"\b(поместить|уничтожить)\b", re.IGNORECASE),
    "locking": re.compile(r"\bдля\s+изменения\b", re.IGNORECASE),
    "batch-separator": re.compile(r";\s*\S"),
}
DENIED_CODE_PATTERNS = {
    "dynamic-execution": re.compile(r"\b(выполнить|вычислить)\s*\(", re.IGNORECASE),
    "privileged-mode": re.compile(r"\bустановитьпривилегированныйрежим\s*\(", re.IGNORECASE),
    "transaction": re.compile(
        r"\b(начатьтранзакцию|зафиксироватьтранзакцию|отменитьтранзакцию)\s*\(", re.IGNORECASE
    ),
    "data-write": re.compile(
        r"\.(записать|удалить|провести|отменитьпроведение|установитьпометкуудаления)\s*\(",
        re.IGNORECASE,
    ),
    "object-creation": re.compile(
        r"\.(создатьэлемент|создатьгруппу|создатьдокумент|создатьнаборзаписей|создатьменеджерзаписи)\s*\(",
        re.IGNORECASE,
    ),
    "filesystem": re.compile(
        r"\b(удалитьфайлы|копироватьфайл|переместитьфайл|записьтекста|записьjson|записьxml)\b",
        re.IGNORECASE,
    ),
    "external-process": re.compile(r"\b(запуститьприложение|comобъект|comobject)\b", re.IGNORECASE),
    "network-write": re.compile(r"\.(post|put|patch|delete|отправитьдляобработки)\s*\(", re.IGNORECASE),
}


class PolicyError(ValueError):
    pass


class BackendError(RuntimeError):
    pass


def load_registry(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as error:
        raise PolicyError(f"cannot read registry: {error}") from error
    validate_registry(data)
    return data


def validate_registry(data: dict[str, Any]) -> None:
    if data.get("schemaVersion") != 1:
        raise PolicyError("schemaVersion must be 1")
    databases = data.get("databases")
    if not isinstance(databases, list) or not databases:
        raise PolicyError("databases must be a non-empty array")

    seen: set[str] = set()
    for database in databases:
        if not isinstance(database, dict):
            raise PolicyError("each database must be an object")
        database_id = database.get("id")
        purpose = database.get("purpose")
        connection = database.get("connection")
        allowed = database.get("allowedOperations")

        if not isinstance(database_id, str) or not database_id.strip():
            raise PolicyError("database id must be a non-empty string")
        if database_id in seen:
            raise PolicyError(f"duplicate database id: {database_id}")
        seen.add(database_id)
        if purpose not in PURPOSES:
            raise PolicyError(f"invalid purpose for {database_id}: {purpose}")
        if not isinstance(connection, str) or not connection.strip():
            raise PolicyError(f"connection is required for {database_id}")
        if not isinstance(allowed, list) or not set(allowed).issubset(OPERATIONS):
            raise PolicyError(f"invalid allowedOperations for {database_id}")
        if not isinstance(database.get("productionMarker"), bool):
            raise PolicyError(f"productionMarker must be boolean for {database_id}")

        if purpose == "production" and allowed:
            raise PolicyError(f"production database {database_id} must allow no operations")
        if database["productionMarker"] and allowed:
            raise PolicyError(f"production-marked database {database_id} must allow no operations")
        if purpose == "tool-development" and not set(allowed).issubset(TOOL_DEVELOPMENT_OPERATIONS):
            raise PolicyError(
                f"tool-development database {database_id} may only allow query-read and code-read"
            )

        backend = database.get("mcp")
        if backend is not None:
            if not isinstance(backend, dict):
                raise PolicyError(f"mcp must be an object for {database_id}")
            endpoint = backend.get("endpoint")
            token_environment = backend.get("tokenEnvironment")
            timeout_seconds = backend.get("timeoutSeconds", 60)
            if not isinstance(endpoint, str) or not endpoint.strip():
                raise PolicyError(f"mcp.endpoint is required for {database_id}")
            parsed = urlparse(endpoint)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                raise PolicyError(f"invalid mcp.endpoint for {database_id}")
            if purpose == "tool-development" and parsed.hostname not in LOOPBACK_HOSTS:
                raise PolicyError(f"tool-development endpoint must be loopback for {database_id}")
            if purpose == "production-copy" and parsed.scheme != "https" and parsed.hostname not in LOOPBACK_HOSTS:
                raise PolicyError(f"remote production-copy endpoint must use HTTPS for {database_id}")
            if not isinstance(token_environment, str) or not token_environment.strip():
                raise PolicyError(f"mcp.tokenEnvironment is required for {database_id}")
            if not isinstance(timeout_seconds, int) or not 1 <= timeout_seconds <= 300:
                raise PolicyError(f"mcp.timeoutSeconds must be from 1 to 300 for {database_id}")


def find_database(data: dict[str, Any], database_id: str) -> dict[str, Any]:
    database = next((item for item in data["databases"] if item["id"] == database_id), None)
    if database is None:
        raise PolicyError(f"database is not registered: {database_id}")
    return database


def authorize(data: dict[str, Any], database_id: str, operation: str, backup: bool) -> dict[str, Any]:
    if operation not in OPERATIONS:
        raise PolicyError(f"unknown operation: {operation}")
    database = find_database(data, database_id)
    if database["purpose"] == "production" or database["productionMarker"]:
        raise PolicyError(f"execution is forbidden for production database: {database_id}")
    if operation not in database["allowedOperations"]:
        raise PolicyError(f"operation {operation} is not allowed for {database_id}")
    if operation in database.get("backupRequiredFor", []) and not backup:
        raise PolicyError(f"operation {operation} requires a verified backup")
    return {
        "authorized": True,
        "database": database_id,
        "purpose": database["purpose"],
        "operation": operation,
        "backupVerified": backup,
    }


def inspect_payload(operation: str, payload: str, max_characters: int = 20_000) -> dict[str, Any]:
    text = payload.strip()
    if not text:
        raise PolicyError("payload must not be empty")
    if len(text) > max_characters:
        raise PolicyError(f"payload exceeds limit of {max_characters} characters")

    findings: list[str] = []
    if operation == "query-read":
        if not re.match(r"^выбрать\b", text, re.IGNORECASE):
            findings.append("query-must-start-with-select")
        findings.extend(name for name, pattern in DENIED_QUERY_PATTERNS.items() if pattern.search(text))
    elif operation == "code-read":
        if not re.search(r"\bрезультат\s*=", text, re.IGNORECASE):
            findings.append("result-assignment-required")
        findings.extend(name for name, pattern in DENIED_CODE_PATTERNS.items() if pattern.search(text))
    else:
        raise PolicyError(f"operation {operation} is not executable in this increment")

    if findings:
        raise PolicyError("payload rejected: " + ", ".join(sorted(set(findings))))
    return {
        "safeForPilot": True,
        "operation": operation,
        "characters": len(text),
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
    }


def parse_sse_json(text: str) -> dict[str, Any] | None:
    data_lines = [line[5:].lstrip() for line in text.splitlines() if line.startswith("data:")]
    if not data_lines:
        return None
    try:
        return json.loads("\n".join(data_lines))
    except json.JSONDecodeError as error:
        raise BackendError(f"invalid MCP SSE response: {error}") from error


class McpClient:
    def __init__(self, endpoint: str, token: str, timeout: int):
        self.endpoint = endpoint
        self.token = token
        self.timeout = timeout
        self.session_id: str | None = None
        hostname = urlparse(endpoint).hostname
        self.opener = build_opener(ProxyHandler({})) if hostname in LOOPBACK_HOSTS else build_opener()

    def post(self, message: dict[str, Any]) -> dict[str, Any] | None:
        body = json.dumps(message, ensure_ascii=False).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json, text/event-stream",
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        request = Request(self.endpoint, data=body, headers=headers, method="POST")
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                self.session_id = response.headers.get("Mcp-Session-Id", self.session_id)
                response_text = response.read().decode("utf-8-sig")
        except HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")
            raise BackendError(f"MCP HTTP {error.code}: {detail[:300]}") from error
        except (URLError, TimeoutError, OSError) as error:
            raise BackendError(f"MCP connection failed: {error}") from error
        return parse_sse_json(response_text)

    def initialize(self) -> None:
        response = self.post(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "onec-sandbox", "version": "1.0"},
                },
            }
        )
        if not response or "result" not in response or not self.session_id:
            raise BackendError("MCP initialization did not create a session")
        self.post({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})

    def call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        response = self.post(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": tool, "arguments": arguments},
            }
        )
        if not response or "result" not in response:
            raise BackendError("MCP tool call returned no result")
        return response["result"]


def append_audit(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")


def execute_request(
    registry: dict[str, Any],
    database_id: str,
    operation: str,
    payload: str,
    audit_path: Path,
) -> dict[str, Any]:
    started = time.monotonic()
    request_id = str(uuid.uuid4())
    database = find_database(registry, database_id)
    record: dict[str, Any] = {
        "schemaVersion": 1,
        "requestId": request_id,
        "timestampUtc": datetime.now(timezone.utc).isoformat(),
        "database": database_id,
        "purpose": database["purpose"],
        "operation": operation,
        "payloadSha256": hashlib.sha256(payload.strip().encode("utf-8")).hexdigest(),
    }
    try:
        authorize(registry, database_id, operation, backup=False)
        inspection = inspect_payload(operation, payload)
        if operation not in EXECUTABLE_OPERATIONS:
            raise PolicyError(f"operation {operation} is not executable")
        backend = database.get("mcp")
        if not backend:
            raise PolicyError(f"MCP backend is not configured for {database_id}")
        token = os.environ.get(backend["tokenEnvironment"], "")
        if not token:
            raise PolicyError(f"required token environment is not set: {backend['tokenEnvironment']}")
        client = McpClient(backend["endpoint"], token, backend.get("timeoutSeconds", 60))
        client.initialize()
        if operation == "query-read":
            result = client.call("execute_query", {"query": payload, "limit": database.get("maxRows", 100)})
        else:
            result = client.call("execute_code", {"code": payload, "execution_context": "server"})
        serialized_result = json.dumps(result, ensure_ascii=False, sort_keys=True)
        record.update(
            {
                "status": "success",
                "inspection": inspection,
                "responseSha256": hashlib.sha256(serialized_result.encode("utf-8")).hexdigest(),
            }
        )
        return {"requestId": request_id, "result": result}
    except (PolicyError, BackendError) as error:
        is_policy_error = isinstance(error, PolicyError)
        record.update(
            {
                "status": "rejected" if is_policy_error else "backend_error",
                "error": str(error) if is_policy_error else "MCP backend error",
                "errorClass": type(error).__name__,
            }
        )
        raise
    finally:
        record["durationMs"] = round((time.monotonic() - started) * 1000)
        append_audit(audit_path, record)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    validate = subparsers.add_parser("validate-registry")
    validate.add_argument("--registry", type=Path, required=True)
    auth = subparsers.add_parser("authorize")
    auth.add_argument("--registry", type=Path, required=True)
    auth.add_argument("--database", required=True)
    auth.add_argument("--operation", required=True)
    auth.add_argument("--backup-verified", action="store_true")
    inspect = subparsers.add_parser("inspect")
    inspect.add_argument("--operation", choices=sorted(EXECUTABLE_OPERATIONS), required=True)
    inspect.add_argument("--payload-file", type=Path, required=True)
    execute = subparsers.add_parser("execute")
    execute.add_argument("--registry", type=Path, required=True)
    execute.add_argument("--database", required=True)
    execute.add_argument("--operation", choices=sorted(EXECUTABLE_OPERATIONS), required=True)
    execute.add_argument("--payload-file", type=Path, required=True)
    execute.add_argument("--audit", type=Path, required=True)
    return parser


def read_payload(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except OSError as error:
        raise PolicyError(f"cannot read payload: {error}") from error


def main() -> int:
    args = build_parser().parse_args()
    try:
        if args.command == "inspect":
            result = inspect_payload(args.operation, read_payload(args.payload_file))
        else:
            registry = load_registry(args.registry)
            if args.command == "validate-registry":
                result = {"valid": True, "databases": len(registry["databases"])}
            elif args.command == "authorize":
                result = authorize(registry, args.database, args.operation, args.backup_verified)
            else:
                result = execute_request(
                    registry,
                    args.database,
                    args.operation,
                    read_payload(args.payload_file),
                    args.audit,
                )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except PolicyError as error:
        print(json.dumps({"authorized": False, "error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 4
    except BackendError as error:
        print(json.dumps({"authorized": False, "error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 5


if __name__ == "__main__":
    raise SystemExit(main())
