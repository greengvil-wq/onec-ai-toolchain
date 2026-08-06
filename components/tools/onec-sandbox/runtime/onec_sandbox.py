#!/usr/bin/env python3
"""Fail-closed authorization gate for 1C code/query execution."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


PURPOSES = {"tool-development", "production-copy", "production"}
OPERATIONS = {"query-read", "code-read", "code-write", "migration"}
TOOL_DEVELOPMENT_OPERATIONS = {"query-read", "code-read"}


class PolicyError(ValueError):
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

        if purpose == "production" and allowed:
            raise PolicyError(f"production database {database_id} must allow no operations")
        if database.get("productionMarker") is True and allowed:
            raise PolicyError(f"production-marked database {database_id} must allow no operations")
        if purpose == "tool-development" and not set(allowed).issubset(TOOL_DEVELOPMENT_OPERATIONS):
            raise PolicyError(
                f"tool-development database {database_id} may only allow query-read and code-read"
            )


def authorize(data: dict[str, Any], database_id: str, operation: str, backup: bool) -> dict[str, Any]:
    if operation not in OPERATIONS:
        raise PolicyError(f"unknown operation: {operation}")
    database = next((item for item in data["databases"] if item["id"] == database_id), None)
    if database is None:
        raise PolicyError(f"database is not registered: {database_id}")
    if database["purpose"] == "production" or database.get("productionMarker") is True:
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
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        registry = load_registry(args.registry)
        if args.command == "validate-registry":
            result = {"valid": True, "databases": len(registry["databases"])}
        else:
            result = authorize(registry, args.database, args.operation, args.backup_verified)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except PolicyError as error:
        print(json.dumps({"authorized": False, "error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 4


if __name__ == "__main__":
    raise SystemExit(main())
