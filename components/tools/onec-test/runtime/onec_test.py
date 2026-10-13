#!/usr/bin/env python3

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import shutil
import subprocess
import sys
import xml.etree.ElementTree as element_tree
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence


CHECK_ORDER = [
    "git_diff_check",
    "xml_validate",
    "form_validate",
    "bsl_syntax",
    "partial_load",
    "update_db_cfg",
    "target_yaxunit",
    "dependent_tests",
    "full_yaxunit",
    "integration_test",
    "target_ui_test",
    "two_session_notification_test",
    "manual_test",
]

RISK_LEVELS = {
    "low": 0,
    "medium": 1,
    "high": 2,
    "unknown": 3,
}

EXIT_SUCCESS = 0
EXIT_INPUT_ERROR = 2
EXIT_GIT_ERROR = 3
EXIT_CONTRACT_ERROR = 4
EXIT_NOT_READY = 5

DEFAULT_DOCTOR_REQUIREMENTS: dict[str, dict[str, Any]] = {
    "platform_1c": {
        "required": False,
        "kind": "executable",
        "path": None,
        "environment": "ONEC_PLATFORM_PATH",
        "commands": ["1cv8", "1cv8c"],
    },
    "infobase": {
        "required": False,
        "kind": "path",
        "path": None,
        "environment": "ONEC_TEST_INFOBASE",
    },
    "yaxunit": {
        "required": False,
        "kind": "path",
        "path": None,
        "environment": "YAXUNIT_PATH",
    },
    "bsl_language_server": {
        "required": False,
        "kind": "executable",
        "path": None,
        "environment": "BSL_LS_PATH",
        "commands": ["bsl-language-server"],
    },
}


class InputError(RuntimeError):
    pass


class GitError(RuntimeError):
    pass


class ContractError(RuntimeError):
    pass


def read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise InputError(f"JSON file not found: {path}")

    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as error:
        raise InputError(f"Invalid JSON file {path}: {error}") from error

    if not isinstance(value, dict):
        raise InputError(f"JSON root must be an object: {path}")

    return value


def run_git(repository: Path, arguments: Sequence[str]) -> str:
    process = subprocess.run(
        ["git", "-C", str(repository), *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )

    if process.returncode != 0:
        message = process.stderr.strip() or process.stdout.strip()
        raise GitError(
            f"Git command failed ({process.returncode}): "
            f"git {' '.join(arguments)}\n{message}"
        )

    return process.stdout


def run_git_bytes(repository: Path, arguments: Sequence[str]) -> bytes:
    process = subprocess.run(
        ["git", "-C", str(repository), *arguments],
        capture_output=True,
        check=False,
    )

    if process.returncode != 0:
        message = (
            process.stderr.decode("utf-8", errors="replace").strip()
            or process.stdout.decode("utf-8", errors="replace").strip()
        )
        raise GitError(
            f"Git command failed ({process.returncode}): "
            f"git {' '.join(arguments)}\n{message}"
        )

    return process.stdout


def parse_name_status(value: bytes) -> list[str]:
    records = [item for item in value.split(b"\0") if item]
    files: list[str] = []
    index = 0
    while index < len(records):
        status = records[index].decode("ascii", errors="replace")
        index += 1
        if not status:
            continue
        if status[0] in {"R", "C"}:
            if index + 1 >= len(records):
                raise GitError("Malformed NUL-delimited git name-status output")
            index += 1
        if index >= len(records):
            raise GitError("Malformed NUL-delimited git name-status output")
        files.append(records[index].decode("utf-8", errors="replace"))
        index += 1
    return files


def untracked_diff(repository: Path, paths: Sequence[str]) -> str:
    chunks: list[str] = []
    for relative_path in paths:
        path = repository / relative_path
        if not path.is_file():
            continue
        content = path.read_text(encoding="utf-8", errors="replace")
        lines = content.splitlines(keepends=True)
        chunks.extend(
            [
                f"diff --git a/{relative_path} b/{relative_path}\n",
                "new file mode 100644\n",
                "--- /dev/null\n",
                f"+++ b/{relative_path}\n",
                f"@@ -0,0 +1,{len(lines)} @@\n",
            ]
        )
        chunks.extend(
            f"+{line}" if line.endswith("\n") else f"+{line}\n"
            for line in lines
        )
    return "".join(chunks)


def revision_arguments(base: str, head: str | None) -> list[str]:
    if not base.strip():
        raise InputError("Base revision must not be empty")

    if head is None or head.upper() == "WORKTREE":
        return [base]

    if not head.strip():
        raise InputError("Head revision must not be empty")

    return [base, head]


def collect_change(
    repository: Path,
    base: str,
    head: str | None,
) -> dict[str, Any]:
    repository = repository.resolve()
    if not repository.is_dir():
        raise InputError(f"Repository directory not found: {repository}")

    run_git(repository, ["rev-parse", "--git-dir"])
    revisions = revision_arguments(base, head)

    name_status = run_git_bytes(
        repository,
        ["diff", *revisions, "--name-status", "-z", "--"],
    )
    diff = run_git(
        repository,
        ["diff", *revisions, "--unified=0", "--"],
    )

    files = parse_name_status(name_status)
    if head is None or head.upper() == "WORKTREE":
        untracked = run_git_bytes(
            repository,
            ["ls-files", "--others", "--exclude-standard", "-z", "--"],
        )
        untracked_files = [
            item.decode("utf-8", errors="replace")
            for item in untracked.split(b"\0")
            if item
        ]
        files.extend(untracked_files)
        diff += untracked_diff(repository, untracked_files)

    files = sorted(set(files))
    return {
        "base": base,
        "head": head if head and head.upper() != "WORKTREE" else None,
        "files": files,
        "diff": diff,
    }


def normalize_path(value: str) -> str:
    return value.replace("\\", "/").lower()


def path_matches(path: str, rule: dict[str, Any]) -> bool:
    normalized = normalize_path(path)
    excluded_fragments = [
        str(fragment).lower()
        for fragment in rule.get("exclude_contains", [])
    ]
    if any(item in normalized for item in excluded_fragments):
        return False
    suffixes = [
        str(suffix).lower()
        for suffix in rule.get("suffixes", [])
    ]
    fragments = [
        str(fragment).lower()
        for fragment in rule.get("contains", [])
    ]
    return any(normalized.endswith(item) for item in suffixes) or any(
        item in normalized for item in fragments
    )


def raise_risk(current: str, proposed: str | None) -> str:
    if proposed is None:
        return current

    if proposed not in RISK_LEVELS:
        raise InputError(f"Unknown risk level: {proposed}")

    if RISK_LEVELS[proposed] > RISK_LEVELS[current]:
        return proposed

    return current


def validate_checks(checks: Sequence[str], source: str) -> None:
    unknown = sorted(set(checks) - set(CHECK_ORDER))
    if unknown:
        raise InputError(
            f"Unknown checks in {source}: {', '.join(unknown)}"
        )


def load_advisor(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {
            "status": "disabled",
            "model": None,
            "confidence": None,
            "addedChecks": [],
            "reasons": [
                "Deterministic plan created without AI advisor."
            ],
        }

    value = read_json(path)
    checks = value.get("addedChecks", [])
    if not isinstance(checks, list):
        raise InputError("advisor.addedChecks must be an array")
    validate_checks(checks, str(path))

    confidence = value.get("confidence")
    if confidence is not None and not 0 <= confidence <= 1:
        raise InputError("advisor.confidence must be between 0 and 1")

    return {
        "status": "used",
        "model": value.get("model"),
        "confidence": confidence,
        "addedChecks": sorted(set(checks)),
        "reasons": [str(item) for item in value.get("reasons", [])],
    }


def create_run_id(
    profile: str,
    change: dict[str, Any],
    policy: dict[str, Any],
    advisor: dict[str, Any],
) -> str:
    stable_input = {
        "profile": profile,
        "change": {
            "base": change["base"],
            "head": change["head"],
            "files": change["files"],
            "diff": change["diff"],
        },
        "policy": policy,
        "advisor": advisor,
    }
    encoded = json.dumps(
        stable_input,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "plan-" + hashlib.sha256(encoded).hexdigest()[:16]


def build_plan(
    profile: str,
    change: dict[str, Any],
    policy: dict[str, Any],
    advisor: dict[str, Any],
) -> dict[str, Any]:
    checks: set[str] = set()
    reasons: dict[str, set[str]] = defaultdict(set)
    targets: dict[str, set[str]] = defaultdict(set)
    changed_files = change["files"]
    diff_lower = change["diff"].lower()
    risk = "low"

    def add_checks(
        values: Sequence[str],
        source: str,
        matched_targets: Sequence[str] = (),
    ) -> None:
        validate_checks(values, source)
        for check in values:
            checks.add(check)
            reasons[check].add(source)
            targets[check].update(matched_targets)

    revision_target = (
        f"{change['base']}..{change['head']}"
        if change["head"]
        else f"{change['base']}..WORKTREE"
    )
    add_checks(
        policy.get("always", []),
        "policy:always",
        [revision_target],
    )

    for rule in policy.get("path_rules", []):
        matched = [
            path for path in changed_files if path_matches(path, rule)
        ]
        if matched:
            add_checks(
                rule.get("checks", []),
                f"path_rule:{rule['id']}",
                matched,
            )

    for rule in policy.get("content_rules", []):
        matched_terms = [
            str(term)
            for term in rule.get("terms", [])
            if str(term).lower() in diff_lower
        ]
        if matched_terms:
            add_checks(
                rule.get("checks", []),
                f"content_rule:{rule['id']}",
                changed_files,
            )
            risk = raise_risk(risk, rule.get("minimum_risk"))

    add_checks(
        advisor["addedChecks"],
        "advisor",
        changed_files,
    )

    risk_checks = policy.get("risk_rules", {}).get(risk, [])
    add_checks(
        risk_checks,
        f"risk_rule:{risk}",
        changed_files,
    )

    ordered = [check for check in CHECK_ORDER if check in checks]
    plan = {
        "schemaVersion": 1,
        "runId": "",
        "profile": profile,
        "change": {
            "base": change["base"],
            "head": change["head"],
            "files": changed_files,
        },
        "risk": risk,
        "checks": [
            {
                "id": check,
                "required": True,
                "requiredBy": sorted(reasons[check]),
                "targets": sorted(targets[check]),
            }
            for check in ordered
        ],
        "coverage": {
            "status": "sufficient",
            "uncoveredRisks": [],
        },
        "advisor": advisor,
    }
    plan["runId"] = create_run_id(profile, change, policy, advisor)
    validate_plan(plan)
    return plan


def validate_plan(plan: dict[str, Any]) -> None:
    required = {
        "schemaVersion",
        "runId",
        "profile",
        "change",
        "risk",
        "checks",
        "coverage",
    }
    missing = sorted(required - set(plan))
    if missing:
        raise ContractError(
            f"Plan is missing required fields: {', '.join(missing)}"
        )

    if plan["schemaVersion"] != 1:
        raise ContractError("Unsupported plan schemaVersion")
    if plan["risk"] not in RISK_LEVELS:
        raise ContractError(f"Invalid plan risk: {plan['risk']}")
    if not plan["checks"]:
        raise ContractError("Plan must contain at least one check")

    for check in plan["checks"]:
        if not check.get("id"):
            raise ContractError("Plan check has no id")
        if check.get("required") and not check.get("requiredBy"):
            raise ContractError(
                f"Required check has no reasons: {check['id']}"
            )


def create_markdown(plan: dict[str, Any]) -> str:
    head = plan["change"]["head"] or "WORKTREE"
    lines = [
        "# 1C test plan",
        "",
        f"- Run: `{plan['runId']}`",
        f"- Profile: `{plan['profile']}`",
        f"- Change: `{plan['change']['base']}..{head}`",
        f"- Risk: `{plan['risk']}`",
        f"- Coverage: `{plan['coverage']['status']}`",
        "",
        "## Changed files",
        "",
    ]
    lines.extend(
        f"- `{path}`" for path in plan["change"]["files"]
    )
    if not plan["change"]["files"]:
        lines.append("- No changed files")

    lines.extend(["", "## Required checks", ""])
    for check in plan["checks"]:
        sources = ", ".join(check["requiredBy"])
        lines.append(f"- `{check['id']}` — {sources}")

    lines.extend(["", "## AI advisor", ""])
    lines.append(f"- Status: `{plan['advisor']['status']}`")
    for reason in plan["advisor"]["reasons"]:
        lines.append(f"- {reason}")
    lines.append("")
    return "\n".join(lines)


def write_plan(
    plan: dict[str, Any],
    output_directory: Path,
) -> tuple[Path, Path]:
    output_directory.mkdir(parents=True, exist_ok=True)
    json_path = output_directory / "plan.json"
    markdown_path = output_directory / "plan.md"
    json_path.write_text(
        json.dumps(plan, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    markdown_path.write_text(
        create_markdown(plan),
        encoding="utf-8",
    )
    return json_path, markdown_path


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_utc(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def load_doctor_requirements(
    config_path: Path | None,
) -> dict[str, dict[str, Any]]:
    requirements = {
        key: dict(value)
        for key, value in DEFAULT_DOCTOR_REQUIREMENTS.items()
    }
    if config_path is None:
        return requirements

    config = read_json(config_path)
    if config.get("schemaVersion") != 1:
        raise InputError("doctor config schemaVersion must be 1")

    configured = config.get("requirements")
    if not isinstance(configured, dict):
        raise InputError("doctor config requirements must be an object")

    unknown = sorted(set(configured) - set(requirements))
    if unknown:
        raise InputError(
            "Unknown doctor requirements: " + ", ".join(unknown)
        )

    for name, override in configured.items():
        if not isinstance(override, dict):
            raise InputError(f"doctor requirement must be an object: {name}")
        requirements[name].update(override)

    return requirements


def resolve_configured_path(
    repository: Path,
    requirement: dict[str, Any],
) -> Path | None:
    configured = requirement.get("path")
    environment = requirement.get("environment")
    value = configured or (os.environ.get(str(environment)) if environment else None)
    if not value:
        return None

    path = Path(str(value)).expanduser()
    if not path.is_absolute():
        path = repository / path
    return path.resolve()


def discover_platform_1c() -> Path | None:
    for root_name in ("ProgramFiles", "ProgramFiles(x86)"):
        root = os.environ.get(root_name)
        if not root:
            continue
        base = Path(root) / "1cv8"
        candidates = sorted(
            base.glob("*/bin/1cv8.exe"),
            reverse=True,
        )
        if candidates:
            return candidates[0].resolve()
    return None


def resolve_requirement(
    repository: Path,
    name: str,
    requirement: dict[str, Any],
) -> Path | None:
    configured = resolve_configured_path(repository, requirement)
    if configured is not None:
        return configured

    if name == "platform_1c":
        discovered = discover_platform_1c()
        if discovered is not None:
            return discovered

    if requirement.get("kind") == "executable":
        for command in requirement.get("commands", []):
            found = shutil.which(str(command))
            if found:
                return Path(found).resolve()

    return None


def external_requirement_check(
    repository: Path,
    name: str,
    requirement: dict[str, Any],
) -> dict[str, Any]:
    required = bool(requirement.get("required", False))
    kind = requirement.get("kind")
    if kind not in {"path", "executable"}:
        raise InputError(f"Unknown doctor requirement kind for {name}: {kind}")

    resolved = resolve_requirement(repository, name, requirement)
    exists = resolved is not None and resolved.exists()
    if exists and kind == "executable" and not resolved.is_file():
        exists = False

    version = None
    version_command = requirement.get("versionCommand")
    if exists and version_command:
        if not isinstance(version_command, list) or not all(
            isinstance(item, str) and item for item in version_command
        ):
            raise InputError(
                f"versionCommand must be an array of strings: {name}"
            )
        command = [
            item.replace("{path}", str(resolved))
            for item in version_command
        ]
        try:
            process = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            process = None
            version_error = str(error)
        else:
            version_error = (
                process.stderr.strip() or process.stdout.strip()
                if process.returncode != 0
                else None
            )
            if process.returncode != 0 and not version_error:
                version_error = f"exit code {process.returncode}"
            if process.returncode == 0:
                version = (
                    process.stdout.strip() or process.stderr.strip() or None
                )

        if version is None:
            status = "fail" if required else "warn"
            qualifier = "Required" if required else "Optional"
            return {
                "id": name,
                "required": required,
                "status": status,
                "summary": (
                    f"{qualifier} component {name} exists, but its version "
                    f"probe failed: {version_error}"
                ),
                "resolvedPath": resolved.as_posix(),
                "version": None,
            }

    if exists:
        return {
            "id": name,
            "required": required,
            "status": "pass",
            "summary": f"{name} is available.",
            "resolvedPath": resolved.as_posix(),
            "version": version,
        }

    status = "fail" if required else "warn"
    qualifier = "Required" if required else "Optional"
    return {
        "id": name,
        "required": required,
        "status": status,
        "summary": f"{qualifier} component {name} was not found.",
        "resolvedPath": resolved.as_posix() if resolved else None,
        "version": None,
    }


def build_doctor_result(
    repository: Path,
    profile: str,
    requirements: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    started = utc_now()
    repository = repository.resolve()
    checks: list[dict[str, Any]] = []

    git_path = shutil.which("git")
    try:
        git_version = run_git(repository, ["--version"]).strip()
        run_git(repository, ["rev-parse", "--git-dir"])
        checks.append(
            {
                "id": "git",
                "required": True,
                "status": "pass",
                "summary": "Git repository is available.",
                "resolvedPath": (
                    Path(git_path).resolve().as_posix()
                    if git_path
                    else None
                ),
                "version": git_version,
            }
        )
    except (GitError, InputError) as error:
        checks.append(
            {
                "id": "git",
                "required": True,
                "status": "fail",
                "summary": str(error),
                "resolvedPath": None,
                "version": None,
            }
        )

    python_supported = sys.version_info >= (3, 10)
    checks.append(
        {
            "id": "python",
            "required": True,
            "status": "pass" if python_supported else "fail",
            "summary": (
                "Supported Python runtime is available."
                if python_supported
                else "Python 3.10 or newer is required."
            ),
            "resolvedPath": Path(sys.executable).resolve().as_posix(),
            "version": ".".join(str(item) for item in sys.version_info[:3]),
        }
    )

    for name, requirement in requirements.items():
        checks.append(
            external_requirement_check(
                repository,
                name,
                requirement,
            )
        )

    status = (
        "not_ready"
        if any(
            check["required"] and check["status"] != "pass"
            for check in checks
        )
        else "ready"
    )
    finished = utc_now()
    result = {
        "schemaVersion": 1,
        "runId": "doctor-" + started.strftime("%Y%m%dT%H%M%S%fZ"),
        "status": status,
        "profile": profile,
        "startedAtUtc": iso_utc(started),
        "finishedAtUtc": iso_utc(finished),
        "checks": checks,
    }
    validate_doctor_result(result)
    return result


def validate_doctor_result(result: dict[str, Any]) -> None:
    if result.get("schemaVersion") != 1:
        raise ContractError("Unsupported doctor schemaVersion")
    if result.get("status") not in {"ready", "not_ready"}:
        raise ContractError("Invalid doctor status")
    if len(result.get("checks", [])) < 2:
        raise ContractError("Doctor result must contain core checks")
    for check in result["checks"]:
        if check.get("status") not in {"pass", "fail", "warn"}:
            raise ContractError(f"Invalid doctor check status: {check}")
        if check.get("required") and check.get("status") == "warn":
            raise ContractError(
                f"Required doctor check cannot be a warning: {check['id']}"
            )


def create_doctor_markdown(result: dict[str, Any]) -> str:
    lines = [
        "# 1C test environment diagnostics",
        "",
        f"- Run: `{result['runId']}`",
        f"- Profile: `{result['profile']}`",
        f"- Status: `{result['status']}`",
        "",
        "## Checks",
        "",
    ]
    for check in result["checks"]:
        marker = {
            "pass": "PASS",
            "fail": "FAIL",
            "warn": "WARN",
        }[check["status"]]
        lines.append(
            f"- **{marker}** `{check['id']}` — {check['summary']}"
        )
    lines.append("")
    return "\n".join(lines)


def write_doctor_result(
    result: dict[str, Any],
    output_directory: Path,
) -> tuple[Path, Path]:
    output_directory.mkdir(parents=True, exist_ok=True)
    json_path = output_directory / "doctor.json"
    markdown_path = output_directory / "doctor.md"
    json_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    markdown_path.write_text(
        create_doctor_markdown(result),
        encoding="utf-8",
    )
    return json_path, markdown_path


def validate_verify_adapter(
    adapter: object, check_id: str
) -> dict[str, Any]:
    if not isinstance(adapter, dict):
        raise InputError(f"verify adapter is not configured: {check_id}")
    kind = adapter.get("kind")
    if kind not in {"yaxunit", "bsl", "command", "xml", "git"}:
        raise InputError(f"unsupported verify adapter kind: {check_id}")
    reuse_result_of = adapter.get("reuseResultOf")
    if reuse_result_of is not None and (
        not isinstance(reuse_result_of, str)
        or not reuse_result_of
        or reuse_result_of == check_id
    ):
        raise InputError(f"verify adapter reuseResultOf is invalid: {check_id}")
    if kind not in {"xml", "git"}:
        command = adapter.get("command")
        if not isinstance(command, list) or not all(
            isinstance(item, str) and item for item in command
        ):
            raise InputError(f"verify adapter command is invalid: {check_id}")
    if kind == "xml":
        files = adapter.get("files")
        if not isinstance(files, list) or not files or not all(
            isinstance(item, str) and item for item in files
        ):
            raise InputError(f"verify adapter files are invalid: {check_id}")
    if adapter.get("kind") == "yaxunit" and not isinstance(
        adapter.get("resultGlob"), str
    ):
        raise InputError(f"verify adapter resultGlob is required: {check_id}")
    if adapter.get("kind") == "bsl" and not isinstance(
        adapter.get("resultFile"), str
    ):
        raise InputError(f"verify adapter resultFile is required: {check_id}")
    failure_type = adapter.get("failureType", "infra_failure")
    if adapter.get("kind") == "command" and failure_type not in {
        "product_failure",
        "test_failure",
        "infra_failure",
    }:
        raise InputError(
            f"verify adapter failureType is invalid: {check_id}"
        )
    return adapter


def load_verify_adapter(config_path: Path, check_id: str) -> dict[str, Any]:
    config = read_json(config_path)
    if config.get("schemaVersion") != 1:
        raise InputError("verify config schemaVersion must be 1")
    adapters = config.get("adapters")
    if not isinstance(adapters, dict):
        raise InputError("verify config adapters must be an object")
    return validate_verify_adapter(adapters.get(check_id), check_id)


def run_git_diff_adapter(
    repository: Path,
    check_id: str,
    adapter: dict[str, Any],
    output_directory: Path,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    started = utc_now()
    check_directory = output_directory / check_id
    check_directory.mkdir(parents=True, exist_ok=True)
    base = str(adapter.get("base", "HEAD"))
    head = adapter.get("head")
    revisions = revision_arguments(base, str(head) if head else None)
    process = subprocess.run(
        ["git", "-C", str(repository), "diff", *revisions, "--check", "--"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    log_path = check_directory / "git-diff-check.log"
    log_path.write_text(process.stdout + process.stderr, encoding="utf-8")
    duration_ms = int((utc_now() - started).total_seconds() * 1000)
    evidence = [log_path.as_posix()]
    if process.returncode == 0:
        status = "pass"
        summary = "Git diff check passed."
        failure = None
    else:
        status = "fail"
        summary = "Git diff check found whitespace errors."
        failure = {
            "type": "product_failure",
            "checkId": check_id,
            "summary": summary,
            "probableLocation": None,
            "retryable": False,
            "evidence": evidence,
        }
    return {
        "id": check_id,
        "status": status,
        "durationMs": duration_ms,
        "summary": summary,
        "evidence": evidence,
    }, failure


def run_xml_adapter(
    repository: Path,
    check_id: str,
    adapter: dict[str, Any],
    output_directory: Path,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    started = utc_now()
    check_directory = output_directory / check_id
    check_directory.mkdir(parents=True, exist_ok=True)
    results = []
    for value in adapter["files"]:
        path = Path(value.replace("{repository}", str(repository)))
        if not path.is_absolute():
            path = repository / path
        try:
            element_tree.parse(path)
            results.append({"path": path.as_posix(), "valid": True, "error": None})
        except (OSError, element_tree.ParseError) as error:
            results.append(
                {"path": path.as_posix(), "valid": False, "error": str(error)}
            )

    report_path = check_directory / "xml-validation.json"
    report_path.write_text(
        json.dumps({"files": results}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    invalid = [item for item in results if not item["valid"]]
    duration_ms = int((utc_now() - started).total_seconds() * 1000)
    evidence = [report_path.as_posix()]
    if invalid:
        summary = f"XML validation failed: {len(invalid)}/{len(results)} files."
        failure = {
            "type": "product_failure",
            "checkId": check_id,
            "summary": summary,
            "probableLocation": invalid[0]["path"],
            "retryable": False,
            "evidence": evidence,
        }
        status = "fail"
    else:
        summary = f"XML validation passed: {len(results)} files."
        failure = None
        status = "pass"
    return {
        "id": check_id,
        "status": status,
        "durationMs": duration_ms,
        "summary": summary,
        "evidence": evidence,
    }, failure


def run_command_adapter(
    repository: Path,
    check_id: str,
    adapter: dict[str, Any],
    output_directory: Path,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    started = utc_now()
    check_directory = output_directory / check_id
    check_directory.mkdir(parents=True, exist_ok=True)
    replacements = {
        "{repository}": str(repository),
        "{output}": str(check_directory),
    }

    def replace(value: str) -> str:
        for marker, replacement in replacements.items():
            value = value.replace(marker, replacement)
        return value

    command = [replace(item) for item in adapter["command"]]
    timeout = int(adapter.get("timeoutSeconds", 600))
    try:
        process = subprocess.run(
            command,
            cwd=repository,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=timeout,
        )
        execution_error = None
    except (OSError, subprocess.TimeoutExpired) as error:
        process = None
        execution_error = str(error)

    log_path = check_directory / "command.log"
    log_path.write_text(
        "STDOUT\n"
        + (process.stdout if process else "")
        + "\nSTDERR\n"
        + (process.stderr if process else ""),
        encoding="utf-8",
    )
    duration_ms = int((utc_now() - started).total_seconds() * 1000)
    evidence = [log_path.as_posix()]
    failure = None
    if execution_error:
        status = "error"
        summary = f"Command adapter could not run: {execution_error}"
        failure_type = "infra_failure"
    elif process.returncode == 0:
        status = "pass"
        summary = adapter.get(
            "successSummary", f"Command check passed: {check_id}."
        )
        failure_type = None
    else:
        status = "fail"
        summary = adapter.get(
            "failureSummary",
            f"Command check failed with code {process.returncode}: {check_id}.",
        )
        failure_type = adapter.get("failureType", "infra_failure")

    if failure_type:
        failure = {
            "type": failure_type,
            "checkId": check_id,
            "summary": summary,
            "probableLocation": None,
            "retryable": failure_type != "product_failure",
            "evidence": evidence,
        }
    return {
        "id": check_id,
        "status": status,
        "durationMs": duration_ms,
        "summary": summary,
        "evidence": evidence,
    }, failure


def latest_result(repository: Path, pattern: str, started: datetime) -> Path | None:
    candidates = [
        path
        for path in repository.glob(pattern)
        if path.is_file()
        and datetime.fromtimestamp(path.stat().st_mtime, timezone.utc) >= started
    ]
    return max(candidates, key=lambda path: path.stat().st_mtime, default=None)


def run_yaxunit_adapter(
    repository: Path,
    check_id: str,
    adapter: dict[str, Any],
    output_directory: Path,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    started = utc_now()
    check_directory = output_directory / check_id
    check_directory.mkdir(parents=True, exist_ok=True)
    replacements = {
        "{repository}": str(repository),
        "{output}": str(check_directory),
    }
    command = []
    for item in adapter["command"]:
        value = item
        for marker, replacement in replacements.items():
            value = value.replace(marker, replacement)
        command.append(value)
    timeout = int(adapter.get("timeoutSeconds", 600))
    try:
        process = subprocess.run(
            command,
            cwd=repository,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=timeout,
        )
        stdout = process.stdout
        stderr = process.stderr
        return_code = process.returncode
        execution_error = None
    except (OSError, subprocess.TimeoutExpired) as error:
        stdout = ""
        stderr = ""
        return_code = None
        execution_error = str(error)

    log_path = check_directory / "command.log"
    log_path.write_text(
        "STDOUT\n" + stdout + "\nSTDERR\n" + stderr,
        encoding="utf-8",
    )
    raw_result_path = latest_result(
        repository,
        adapter["resultGlob"],
        started,
    )
    raw_result = read_json(raw_result_path) if raw_result_path else None
    duration_ms = int((utc_now() - started).total_seconds() * 1000)
    evidence = [log_path.as_posix()]
    if raw_result_path:
        evidence.append(raw_result_path.as_posix())

    failure = None
    if execution_error:
        status = "error"
        summary = f"YAxUnit adapter could not run: {execution_error}"
        failure_type = "infra_failure"
    elif raw_result is None:
        status = "error"
        summary = "YAxUnit adapter did not produce run-result.json."
        failure_type = "test_failure" if return_code == 0 else "infra_failure"
    elif raw_result.get("passed") is True and return_code == 0:
        status = "pass"
        summary = (
            f"YAxUnit passed: {raw_result.get('testCount', 0)} tests, "
            f"{raw_result.get('durationMilliseconds', duration_ms)} ms."
        )
        failure_type = None
    else:
        status = "fail"
        if int(raw_result.get("failureCount") or 0) > 0:
            failure_type = "product_failure"
        elif int(raw_result.get("errorCount") or 0) > 0:
            failure_type = "test_failure"
        else:
            failure_type = "infra_failure" if return_code else "test_failure"
        summary = raw_result.get("failureReason") or "YAxUnit run failed."

    measurements = {}
    if raw_result is not None:
        measurements = {
            "testCount": int(raw_result.get("testCount") or 0),
            "failureCount": int(raw_result.get("failureCount") or 0),
            "errorCount": int(raw_result.get("errorCount") or 0),
            "skippedCount": int(raw_result.get("skippedCount") or 0),
            "testDurationMs": int(
                raw_result.get("durationMilliseconds") or duration_ms
            ),
            "coverageStatus": "not_available",
            "codeCoveragePercent": None,
        }
    check = {
        "id": check_id,
        "status": status,
        "durationMs": duration_ms,
        "summary": summary,
        "evidence": evidence,
        "measurements": measurements,
    }
    if failure_type:
        failure = {
            "type": failure_type,
            "checkId": check_id,
            "summary": summary,
            "probableLocation": None,
            "retryable": failure_type != "product_failure",
            "evidence": evidence,
        }
    return check, failure


def diagnostic_fingerprint(file_path: str, diagnostic: dict[str, Any]) -> str:
    return "|".join(
        [
            file_path,
            str(diagnostic.get("severity")),
            str(diagnostic.get("code")),
            str(diagnostic.get("message")),
        ]
    )


def bsl_diagnostics(report: dict[str, Any]) -> list[dict[str, Any]]:
    result = []
    for file_info in report.get("fileinfos", []):
        file_path = str(file_info.get("path", ""))
        for diagnostic in file_info.get("diagnostics", []):
            result.append(
                {
                    "file": file_path,
                    "severity": diagnostic.get("severity"),
                    "code": diagnostic.get("code"),
                    "message": diagnostic.get("message"),
                    "fingerprint": diagnostic_fingerprint(
                        file_path, diagnostic
                    ),
                }
            )
    return result


def run_bsl_adapter(
    repository: Path,
    check_id: str,
    adapter: dict[str, Any],
    output_directory: Path,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    started = utc_now()
    check_directory = output_directory / check_id
    check_directory.mkdir(parents=True, exist_ok=True)
    replacements = {
        "{repository}": str(repository),
        "{output}": str(check_directory),
    }

    def replace(value: str) -> str:
        for marker, replacement in replacements.items():
            value = value.replace(marker, replacement)
        return value

    command = [replace(item) for item in adapter["command"]]
    report_path = Path(replace(adapter["resultFile"]))
    if not report_path.is_absolute():
        report_path = repository / report_path
    baseline_value = adapter.get("baselineFile")
    baseline_path = Path(replace(baseline_value)) if baseline_value else None
    if baseline_path and not baseline_path.is_absolute():
        baseline_path = repository / baseline_path
    timeout = int(adapter.get("timeoutSeconds", 600))
    try:
        process = subprocess.run(
            command,
            cwd=repository,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=timeout,
        )
        execution_error = None
    except (OSError, subprocess.TimeoutExpired) as error:
        process = None
        execution_error = str(error)

    log_path = check_directory / "command.log"
    log_path.write_text(
        "STDOUT\n"
        + (process.stdout if process else "")
        + "\nSTDERR\n"
        + (process.stderr if process else ""),
        encoding="utf-8",
    )
    duration_ms = int((utc_now() - started).total_seconds() * 1000)
    evidence = [log_path.as_posix()]
    measurements = {}
    failure = None
    if execution_error:
        summary = f"BSL adapter could not run: {execution_error}"
        status = "error"
        failure_type = "infra_failure"
    elif process.returncode != 0:
        summary = f"BSL analyzer exited with code {process.returncode}."
        status = "error"
        failure_type = "infra_failure"
    elif not report_path.is_file():
        summary = "BSL analyzer did not produce its JSON report."
        status = "error"
        failure_type = "test_failure"
    else:
        report = read_json(report_path)
        evidence.append(report_path.as_posix())
        diagnostics = bsl_diagnostics(report)
        baseline = (
            bsl_diagnostics(read_json(baseline_path))
            if baseline_path and baseline_path.is_file()
            else []
        )
        baseline_ids = Counter(item["fingerprint"] for item in baseline)
        severities = set(adapter.get("failureSeverities", ["Error"]))
        new_failures = []
        for item in diagnostics:
            if item["severity"] not in severities:
                continue
            fingerprint = item["fingerprint"]
            if baseline_ids[fingerprint] > 0:
                baseline_ids[fingerprint] -= 1
            else:
                new_failures.append(item)
        summary = (
            f"BSL diagnostics: {len(diagnostics)} total, "
            f"{len(new_failures)} new blocking."
        )
        status = "pass" if not new_failures else "fail"
        failure_type = None if not new_failures else "product_failure"
        severity_counts = Counter(str(item["severity"]) for item in diagnostics)
        measurements = {
            "diagnosticsTotal": len(diagnostics),
            "newBlockingDiagnostics": len(new_failures),
            "diagnosticsBySeverity": dict(sorted(severity_counts.items())),
        }

    if failure_type:
        failure = {
            "type": failure_type,
            "checkId": check_id,
            "summary": summary,
            "probableLocation": None,
            "retryable": failure_type != "product_failure",
            "evidence": evidence,
        }
    return {
        "id": check_id,
        "status": status,
        "durationMs": duration_ms,
        "summary": summary,
        "evidence": evidence,
        "measurements": measurements,
    }, failure


def build_verify_result(
    repository: Path,
    profile: str,
    check_id: str,
    adapter: dict[str, Any],
    output_directory: Path,
) -> dict[str, Any]:
    started = utc_now()
    runners = {
        "yaxunit": run_yaxunit_adapter,
        "bsl": run_bsl_adapter,
        "command": run_command_adapter,
        "xml": run_xml_adapter,
        "git": run_git_diff_adapter,
    }
    runner = runners[adapter["kind"]]
    check, failure = runner(
        repository.resolve(), check_id, adapter, output_directory
    )
    status = failure["type"] if failure else "pass"
    finished = utc_now()
    return {
        "schemaVersion": 1,
        "runId": "verify-" + started.strftime("%Y%m%dT%H%M%S%fZ"),
        "status": status,
        "profile": profile,
        "startedAtUtc": iso_utc(started),
        "finishedAtUtc": iso_utc(finished),
        "summary": check["summary"],
        "checks": [check],
        "failures": [failure] if failure else [],
        "uncoveredRisks": [],
        "recommendedAction": None if not failure else "Inspect check evidence.",
        "evidence": [],
    }


def build_verify_suite(
    repository: Path,
    profile: str,
    check_ids: Sequence[str],
    config_path: Path,
    output_directory: Path,
    adapters: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not check_ids:
        raise InputError("At least one verify check is required")
    started = utc_now()
    checks = []
    failures = []
    completed: dict[str, tuple[dict[str, Any], dict[str, Any] | None]] = {}
    for check_id in check_ids:
        adapter = (
            adapters[check_id]
            if adapters is not None and check_id in adapters
            else load_verify_adapter(config_path, check_id)
        )
        adapter = validate_verify_adapter(adapter, check_id)
        reuse_result_of = adapter.get("reuseResultOf")
        if reuse_result_of is not None:
            if reuse_result_of not in completed:
                raise InputError(
                    f"verify adapter reuseResultOf must reference an earlier "
                    f"check: {check_id} -> {reuse_result_of}"
                )
            source_check, source_failure = completed[reuse_result_of]
            check = copy.deepcopy(source_check)
            check["id"] = check_id
            check["durationMs"] = 0
            check["summary"] = (
                f"Reused equivalent result from {reuse_result_of}: "
                f"{source_check.get('summary') or source_check['status']}"
            )
            failure = copy.deepcopy(source_failure)
            if failure is not None:
                failure["checkId"] = check_id
            checks.append(check)
            if failure:
                failures.append(failure)
            completed[check_id] = (check, failure)
            continue
        runners = {
            "yaxunit": run_yaxunit_adapter,
            "bsl": run_bsl_adapter,
            "command": run_command_adapter,
            "xml": run_xml_adapter,
            "git": run_git_diff_adapter,
        }
        runner = runners[adapter["kind"]]
        check, failure = runner(
            repository.resolve(), check_id, adapter, output_directory
        )
        checks.append(check)
        if failure:
            failures.append(failure)
        completed[check_id] = (check, failure)

    priority = [
        "product_failure",
        "test_failure",
        "infra_failure",
        "insufficient_coverage",
    ]
    status = next(
        (
            candidate
            for candidate in priority
            if any(item["type"] == candidate for item in failures)
        ),
        "pass",
    )
    finished = utc_now()
    passed = sum(check["status"] == "pass" for check in checks)
    summary = f"Verification checks passed: {passed}/{len(checks)}."
    return {
        "schemaVersion": 1,
        "runId": "verify-" + started.strftime("%Y%m%dT%H%M%S%fZ"),
        "status": status,
        "profile": profile,
        "startedAtUtc": iso_utc(started),
        "finishedAtUtc": iso_utc(finished),
        "summary": summary,
        "checks": checks,
        "failures": failures,
        "uncoveredRisks": [],
        "recommendedAction": None if not failures else "Inspect check evidence.",
        "evidence": [],
    }


def write_verify_result(
    result: dict[str, Any], output_directory: Path
) -> tuple[Path, Path]:
    output_directory.mkdir(parents=True, exist_ok=True)
    json_path = output_directory / "result.json"
    markdown_path = output_directory / "report.md"
    json_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    markdown_path.write_text(
        "# 1C test result\n\n"
        f"- Status: `{result['status']}`\n"
        f"- Summary: {result['summary']}\n",
        encoding="utf-8",
    )
    result["evidence"] = [
        {"kind": "json", "path": json_path.as_posix(), "sha256": None},
        {"kind": "markdown", "path": markdown_path.as_posix(), "sha256": None},
    ]
    json_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return json_path, markdown_path


def plan_command(args: argparse.Namespace) -> int:
    repository = Path(args.repository).resolve()
    policy = read_json(Path(args.policy).resolve())
    advisor = load_advisor(
        Path(args.advisor_file).resolve()
        if args.advisor_file
        else None
    )
    change = collect_change(repository, args.base, args.head)
    plan = build_plan(args.profile, change, policy, advisor)
    json_path, markdown_path = write_plan(
        plan,
        Path(args.output).resolve(),
    )
    print(json.dumps(plan, ensure_ascii=False, indent=2))
    print(f"Plan JSON: {json_path}")
    print(f"Plan Markdown: {markdown_path}")
    return EXIT_SUCCESS


def doctor_command(args: argparse.Namespace) -> int:
    repository = Path(args.repository).resolve()
    config_path = Path(args.config).resolve() if args.config else None
    requirements = load_doctor_requirements(config_path)
    result = build_doctor_result(repository, args.profile, requirements)
    json_path, markdown_path = write_doctor_result(
        result,
        Path(args.output).resolve(),
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print(f"Doctor JSON: {json_path}")
    print(f"Doctor Markdown: {markdown_path}")
    return EXIT_SUCCESS if result["status"] == "ready" else EXIT_NOT_READY


def verify_command(args: argparse.Namespace) -> int:
    repository = Path(args.repository).resolve()
    output_directory = Path(args.output).resolve()
    requested_checks = list(args.check or [])
    required_checks = []
    if args.plan:
        plan = read_json(Path(args.plan).resolve())
        required_checks = [
            item["id"]
            for item in plan.get("checks", [])
            if item.get("required") is True
        ]
    if not requested_checks:
        raise InputError("At least one --check is required")
    result = build_verify_suite(
        repository,
        args.profile,
        requested_checks,
        Path(args.config).resolve(),
        output_directory,
    )
    add_uncovered_checks(result, required_checks, requested_checks)
    json_path, markdown_path = write_verify_result(result, output_directory)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print(f"Result JSON: {json_path}")
    print(f"Report Markdown: {markdown_path}")
    return EXIT_SUCCESS if result["status"] == "pass" else 1


def add_uncovered_checks(
    result: dict[str, Any], required_checks: Sequence[str], executed: Sequence[str]
) -> None:
    uncovered = [item for item in required_checks if item not in executed]
    if not uncovered:
        return
    result["uncoveredRisks"] = uncovered
    if result["status"] == "pass":
        result["status"] = "insufficient_coverage"
    result["summary"] += " Required checks not run: " + ", ".join(uncovered) + "."
    result["failures"].append(
        {
            "type": "insufficient_coverage",
            "checkId": None,
            "summary": "Required checks were not run: " + ", ".join(uncovered),
            "probableLocation": None,
            "retryable": True,
            "evidence": [],
        }
    )
    result["recommendedAction"] = "Configure and run all required checks."


def write_run_summary(summary: dict[str, Any], output: Path) -> tuple[Path, Path]:
    output.mkdir(parents=True, exist_ok=True)
    json_path = output / "run.json"
    markdown_path = output / "run.md"
    json_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    markdown_path.write_text(
        "# onec-test run\n\n"
        f"- Status: `{summary['status']}`\n"
        f"- Summary: {summary['summary']}\n",
        encoding="utf-8",
    )
    return json_path, markdown_path


def parse_utc(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def metrics_comparison_key(profile: str, check_ids: Sequence[str]) -> str:
    return hashlib.sha256(
        (profile + "\n" + "\n".join(sorted(check_ids))).encode("utf-8")
    ).hexdigest()


def record_run_metrics(
    summary: dict[str, Any],
    result: dict[str, Any] | None,
    output: Path,
    history_path: Path,
    metrics_policy: dict[str, Any] | None = None,
) -> Path:
    duration_ms = max(
        0,
        round(
            (
                parse_utc(summary["finishedAtUtc"])
                - parse_utc(summary["startedAtUtc"])
            ).total_seconds()
            * 1000
        ),
    )
    checks = result.get("checks", []) if result else []
    check_ids = sorted(item["id"] for item in checks)
    comparison_key = metrics_comparison_key(summary["profile"], check_ids)
    previous = None
    if history_path.is_file():
        for line in history_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            candidate = json.loads(line)
            candidate_key = candidate.get("comparisonKey") or metrics_comparison_key(
                str(candidate.get("profile", "")),
                list(candidate.get("checkDurationsMs", {}).keys()),
            )
            if (
                candidate.get("profile") == summary["profile"]
                and candidate_key == comparison_key
                and candidate.get("status") == "pass"
            ):
                previous = candidate

    comparison = None
    regressions: list[dict[str, Any]] = []
    executed_checks = [
        item
        for item in checks
        if not str(item.get("summary", "")).startswith(
            "Reused equivalent result"
        )
    ]
    bsl_measurements = next(
        (
            item.get("measurements", {})
            for item in executed_checks
            if item.get("id") == "bsl_syntax"
        ),
        {},
    )
    yaxunit_measurements = [
        item.get("measurements", {})
        for item in executed_checks
        if item.get("id") in {"target_yaxunit", "dependent_tests", "full_yaxunit"}
    ]
    quality = {
        "bslDiagnosticsTotal": bsl_measurements.get("diagnosticsTotal"),
        "newBlockingDiagnostics": bsl_measurements.get(
            "newBlockingDiagnostics"
        ),
        "testCount": sum(
            int(item.get("testCount", 0)) for item in yaxunit_measurements
        ),
        "testFailureCount": sum(
            int(item.get("failureCount", 0))
            + int(item.get("errorCount", 0))
            for item in yaxunit_measurements
        ),
        "coverageStatus": (
            "not_available" if yaxunit_measurements else "not_measured"
        ),
        "codeCoveragePercent": None,
    }
    if previous is not None:
        previous_duration = int(previous["durationMs"])
        delta = duration_ms - previous_duration
        comparison = {
            "previousRun": previous.get("run"),
            "previousDurationMs": previous_duration,
            "durationDeltaMs": delta,
            "durationChangePercent": (
                round(delta * 100 / previous_duration, 1)
                if previous_duration
                else None
            ),
            "checkDurationChangesPercent": {},
            "qualityChanges": {
                "bslDiagnosticsDelta": (
                    quality["bslDiagnosticsTotal"]
                    - previous.get("quality", {}).get("bslDiagnosticsTotal")
                    if quality["bslDiagnosticsTotal"] is not None
                    and previous.get("quality", {}).get("bslDiagnosticsTotal")
                    is not None
                    else None
                ),
                "testCountDelta": quality["testCount"]
                - int(previous.get("quality", {}).get("testCount", 0)),
            },
        }
        previous_checks = previous.get("checkDurationsMs", {})
        for item in checks:
            check_id = item["id"]
            current_check_duration = int(item.get("durationMs", 0))
            previous_check_duration = int(previous_checks.get(check_id, 0))
            comparison["checkDurationChangesPercent"][check_id] = (
                round(
                    (current_check_duration - previous_check_duration)
                    * 100
                    / previous_check_duration,
                    1,
                )
                if previous_check_duration
                else None
            )

        thresholds = (metrics_policy or {}).get("thresholds", {})
        minimum_delta = int(thresholds.get("minimumDurationIncreaseMs", 0))
        maximum_total = thresholds.get("maxDurationIncreasePercent")
        if (
            maximum_total is not None
            and comparison["durationChangePercent"] is not None
            and comparison["durationChangePercent"] > float(maximum_total)
            and delta >= minimum_delta
        ):
            regressions.append(
                {
                    "scope": "run",
                    "actualIncreasePercent": comparison["durationChangePercent"],
                    "thresholdPercent": float(maximum_total),
                    "durationDeltaMs": delta,
                }
            )
        maximum_check = thresholds.get("maxCheckDurationIncreasePercent")
        if maximum_check is not None:
            for check_id, change_percent in comparison[
                "checkDurationChangesPercent"
            ].items():
                check_delta = int(
                    metrics_check_duration(checks, check_id)
                    - int(previous_checks.get(check_id, 0))
                )
                if (
                    change_percent is not None
                    and change_percent > float(maximum_check)
                    and check_delta >= minimum_delta
                ):
                    regressions.append(
                        {
                            "scope": check_id,
                            "actualIncreasePercent": change_percent,
                            "thresholdPercent": float(maximum_check),
                            "durationDeltaMs": check_delta,
                        }
                    )

    if regressions and (metrics_policy or {}).get("failOnRegression") is True:
        summary["status"] = "test_failure"
        summary["summary"] += (
            f" Performance regressions detected: {len(regressions)}."
        )

    metrics = {
        "schemaVersion": 1,
        "profile": summary["profile"],
        "status": summary["status"],
        "comparisonKey": comparison_key,
        "recordedAtUtc": summary["finishedAtUtc"],
        "durationMs": duration_ms,
        "checkCount": len(checks),
        "passedCheckCount": sum(item.get("status") == "pass" for item in checks),
        "executedCheckCount": sum(int(item.get("durationMs", 0)) > 0 for item in checks),
        "reusedCheckCount": sum(
            int(item.get("durationMs", 0)) == 0
            and str(item.get("summary", "")).startswith("Reused equivalent result")
            for item in checks
        ),
        "checkDurationsMs": {
            item["id"]: int(item.get("durationMs", 0)) for item in checks
        },
        "quality": quality,
        "comparison": comparison,
        "regressionStatus": "regression" if regressions else "pass",
        "regressions": regressions,
        "run": (output / "run.json").as_posix(),
    }
    output.mkdir(parents=True, exist_ok=True)
    metrics_path = output / "metrics.json"
    metrics_path.write_text(
        json.dumps(metrics, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    history_path.parent.mkdir(parents=True, exist_ok=True)
    with history_path.open("a", encoding="utf-8", newline="\n") as history:
        history.write(json.dumps(metrics, ensure_ascii=False) + "\n")
    return metrics_path


def metrics_check_duration(checks: Sequence[dict[str, Any]], check_id: str) -> int:
    return next(
        (int(item.get("durationMs", 0)) for item in checks if item["id"] == check_id),
        0,
    )


def load_metrics_policy(path: str | None) -> dict[str, Any]:
    if path is None:
        return {"schemaVersion": 1, "failOnRegression": False, "thresholds": {}}
    policy = read_json(Path(path).resolve())
    if policy.get("schemaVersion") != 1:
        raise InputError("metrics policy schemaVersion must be 1")
    if not isinstance(policy.get("failOnRegression", False), bool):
        raise InputError("metrics policy failOnRegression must be boolean")
    thresholds = policy.get("thresholds", {})
    if not isinstance(thresholds, dict):
        raise InputError("metrics policy thresholds must be an object")
    for name in (
        "maxDurationIncreasePercent",
        "maxCheckDurationIncreasePercent",
        "minimumDurationIncreaseMs",
    ):
        value = thresholds.get(name)
        if value is not None and (
            not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0
        ):
            raise InputError(f"metrics policy {name} must be non-negative")
    return policy


def write_efficiency_report(metrics_path: Path, output: Path) -> tuple[Path, Path]:
    metrics = read_json(metrics_path)
    journal_files = list(output.rglob("journal-evidence.json"))
    registration_changes = 0
    technological_changes = 0
    for journal_file in journal_files:
        journal = read_json(journal_file)
        registration_changes += len(
            journal.get("registrationLog", {}).get("changedFiles", [])
        )
        technological_changes += len(
            journal.get("technologicalLog", {}).get("changedFiles", [])
        )
    comparison = metrics.get("comparison") or {}
    report = {
        "schemaVersion": 1,
        "status": metrics["status"],
        "profile": metrics["profile"],
        "durationMs": metrics["durationMs"],
        "durationChangePercent": comparison.get("durationChangePercent"),
        "checks": {
            "total": metrics["checkCount"],
            "passed": metrics["passedCheckCount"],
            "executed": metrics["executedCheckCount"],
            "reused": metrics["reusedCheckCount"],
        },
        "quality": metrics["quality"],
        "regressions": metrics["regressions"],
        "journals": {
            "evidenceFiles": len(journal_files),
            "registrationLogChanges": registration_changes,
            "technologicalLogChanges": technological_changes,
        },
        "metrics": metrics_path.as_posix(),
    }
    json_path = output / "report.json"
    markdown_path = output / "report.md"
    json_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    quality = report["quality"]
    markdown_path.write_text(
        "# onec-test efficiency report\n\n"
        f"- Status: `{report['status']}`\n"
        f"- Duration: `{report['durationMs']} ms`\n"
        f"- Duration change: `{report['durationChangePercent']}`\n"
        f"- Checks: `{report['checks']['passed']}/{report['checks']['total']}`\n"
        f"- Reused checks: `{report['checks']['reused']}`\n"
        f"- BSL diagnostics: `{quality['bslDiagnosticsTotal']}`\n"
        f"- New blocking diagnostics: `{quality['newBlockingDiagnostics']}`\n"
        f"- YAxUnit tests: `{quality['testCount']}`\n"
        f"- Code coverage: `{quality['coverageStatus']}`\n"
        f"- Registration log changes: `{registration_changes}`\n"
        f"- Technological log changes: `{technological_changes}`\n"
        f"- Regressions: `{len(report['regressions'])}`\n",
        encoding="utf-8",
    )
    return json_path, markdown_path


def analyze_history(
    history_path: Path, profile: str, limit: int = 20
) -> dict[str, Any]:
    records = []
    if history_path.is_file():
        for line in history_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                item = json.loads(line)
                if item.get("profile") == profile:
                    records.append(item)
    records = records[-limit:]
    duration_values = [int(item.get("durationMs", 0)) for item in records]
    check_samples: dict[str, list[int]] = defaultdict(list)
    for item in records:
        for check_id, duration in item.get("checkDurationsMs", {}).items():
            if int(duration) > 0:
                check_samples[check_id].append(int(duration))
    average_checks = {
        check_id: round(sum(values) / len(values))
        for check_id, values in check_samples.items()
    }
    slowest = sorted(
        average_checks.items(), key=lambda item: item[1], reverse=True
    )[:3]
    regression_count = sum(
        item.get("regressionStatus") == "regression" for item in records
    )
    recommendations = []
    if len(records) < 3:
        recommendations.append(
            {
                "id": "collect-more-samples",
                "priority": "medium",
                "action": "Collect at least three comparable runs before tuning thresholds.",
            }
        )
    if regression_count:
        recommendations.append(
            {
                "id": "investigate-regressions",
                "priority": "high",
                "action": "Inspect checks that exceeded the configured regression thresholds.",
            }
        )
    if slowest:
        recommendations.append(
            {
                "id": "optimize-slowest-check",
                "priority": "medium",
                "action": f"Optimize the slowest check: {slowest[0][0]} ({slowest[0][1]} ms average).",
            }
        )
    if any(
        item.get("quality", {}).get("coverageStatus") == "not_available"
        for item in records
    ):
        recommendations.append(
            {
                "id": "enable-code-coverage",
                "priority": "medium",
                "action": "Integrate a 1C code-coverage source; YAxUnit currently reports test counts only.",
            }
        )
    return {
        "schemaVersion": 1,
        "profile": profile,
        "sampleCount": len(records),
        "averageDurationMs": (
            round(sum(duration_values) / len(duration_values))
            if duration_values
            else None
        ),
        "regressionCount": regression_count,
        "slowestChecks": [
            {"id": check_id, "averageDurationMs": duration}
            for check_id, duration in slowest
        ],
        "recommendations": recommendations,
        "history": history_path.as_posix(),
    }


def analyze_command(args: argparse.Namespace) -> int:
    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    analysis = analyze_history(
        Path(args.history).resolve(), args.profile, int(args.limit)
    )
    json_path = output / "analysis.json"
    markdown_path = output / "analysis.md"
    json_path.write_text(
        json.dumps(analysis, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    lines = [
        "# onec-test improvement analysis",
        "",
        f"- Profile: `{analysis['profile']}`",
        f"- Samples: `{analysis['sampleCount']}`",
        f"- Average duration: `{analysis['averageDurationMs']}`",
        f"- Regressions: `{analysis['regressionCount']}`",
        "",
        "## Recommendations",
        "",
    ]
    lines.extend(
        f"- [{item['priority']}] {item['action']}"
        for item in analysis["recommendations"]
    )
    markdown_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps(analysis, ensure_ascii=False, indent=2))
    print(f"Analysis JSON: {json_path}")
    print(f"Analysis Markdown: {markdown_path}")
    return EXIT_SUCCESS


def run_command(args: argparse.Namespace) -> int:
    started = utc_now()
    repository = Path(args.repository).resolve()
    output = Path(args.output).resolve()
    history = Path(
        getattr(args, "history", None) or output.parent / "history.jsonl"
    ).resolve()
    metrics_policy = load_metrics_policy(getattr(args, "metrics_policy", None))
    policy = read_json(Path(args.policy).resolve())
    advisor = load_advisor(
        Path(args.advisor_file).resolve() if args.advisor_file else None
    )
    change = collect_change(repository, args.base, args.head)
    plan = build_plan(args.profile, change, policy, advisor)
    plan_json, _ = write_plan(plan, output / "plan")

    doctor_config = Path(args.doctor_config).resolve() if args.doctor_config else None
    requirements = load_doctor_requirements(doctor_config)
    doctor = build_doctor_result(repository, args.profile, requirements)
    doctor_json, _ = write_doctor_result(doctor, output / "doctor")
    if doctor["status"] != "ready":
        summary = {
            "schemaVersion": 1,
            "status": "infra_failure",
            "profile": args.profile,
            "startedAtUtc": iso_utc(started),
            "finishedAtUtc": iso_utc(utc_now()),
            "summary": "Environment is not ready; verification was not started.",
            "plan": plan_json.as_posix(),
            "doctor": doctor_json.as_posix(),
            "result": None,
        }
        metrics_path = record_run_metrics(
            summary, None, output, history, metrics_policy
        )
        summary["metrics"] = metrics_path.as_posix()
        report_path, _ = write_efficiency_report(metrics_path, output)
        summary["report"] = report_path.as_posix()
        json_path, markdown_path = write_run_summary(summary, output)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        print(f"Run JSON: {json_path}")
        print(f"Run Markdown: {markdown_path}")
        return EXIT_NOT_READY

    verify_config = Path(args.verify_config).resolve()
    configured = read_json(verify_config).get("adapters", {})
    if not isinstance(configured, dict):
        raise InputError("verify config adapters must be an object")
    required_checks = [
        item["id"] for item in plan.get("checks", []) if item.get("required") is True
    ]
    executable = [item for item in required_checks if item in configured]
    if "git_diff_check" in configured and isinstance(
        configured["git_diff_check"], dict
    ) and configured["git_diff_check"].get("kind") == "git":
        configured["git_diff_check"] = {
            **configured["git_diff_check"],
            "base": args.base,
            "head": args.head,
        }
    if executable:
        result = build_verify_suite(
            repository,
            args.profile,
            executable,
            verify_config,
            output / "verify",
            configured,
        )
    else:
        now = utc_now()
        result = {
            "schemaVersion": 1,
            "runId": "verify-" + now.strftime("%Y%m%dT%H%M%S%fZ"),
            "status": "pass",
            "profile": args.profile,
            "startedAtUtc": iso_utc(now),
            "finishedAtUtc": iso_utc(now),
            "summary": "Verification checks passed: 0/0.",
            "checks": [],
            "failures": [],
            "uncoveredRisks": [],
            "recommendedAction": None,
            "evidence": [],
        }
    add_uncovered_checks(result, required_checks, executable)
    result_json, _ = write_verify_result(result, output / "verify")
    summary = {
        "schemaVersion": 1,
        "status": result["status"],
        "profile": args.profile,
        "startedAtUtc": iso_utc(started),
        "finishedAtUtc": iso_utc(utc_now()),
        "summary": result["summary"],
        "plan": plan_json.as_posix(),
        "doctor": doctor_json.as_posix(),
        "result": result_json.as_posix(),
    }
    metrics_path = record_run_metrics(
        summary, result, output, history, metrics_policy
    )
    summary["metrics"] = metrics_path.as_posix()
    report_path, _ = write_efficiency_report(metrics_path, output)
    summary["report"] = report_path.as_posix()
    json_path, markdown_path = write_run_summary(summary, output)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"Run JSON: {json_path}")
    print(f"Run Markdown: {markdown_path}")
    return EXIT_SUCCESS if summary["status"] == "pass" else 1


def create_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="onec-test",
        description="Deterministic test orchestrator for 1C projects.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    plan_parser = subparsers.add_parser(
        "plan",
        help="Build a deterministic test plan from Git changes.",
    )
    plan_parser.add_argument("--repository", default=".")
    plan_parser.add_argument("--profile", required=True)
    plan_parser.add_argument("--policy", required=True)
    plan_parser.add_argument("--base", required=True)
    plan_parser.add_argument("--head", default=None)
    plan_parser.add_argument(
        "--output",
        default="artifacts/onec-test",
    )
    plan_parser.add_argument("--advisor-file", default=None)
    plan_parser.set_defaults(handler=plan_command)

    doctor_parser = subparsers.add_parser(
        "doctor",
        help="Check whether the local test environment is ready.",
    )
    doctor_parser.add_argument("--repository", default=".")
    doctor_parser.add_argument("--profile", required=True)
    doctor_parser.add_argument("--config", default=None)
    doctor_parser.add_argument(
        "--output",
        default="artifacts/onec-test",
    )
    doctor_parser.set_defaults(handler=doctor_command)
    verify_parser = subparsers.add_parser(
        "verify",
        help="Run one configured verification adapter.",
    )
    verify_parser.add_argument("--repository", default=".")
    verify_parser.add_argument("--profile", required=True)
    verify_parser.add_argument("--config", required=True)
    verify_parser.add_argument(
        "--plan",
        default=None,
        help="Optional plan.json used to enforce required-check coverage.",
    )
    verify_parser.add_argument(
        "--check",
        action="append",
        required=False,
        help="Configured check id; repeat the option to run a suite.",
    )
    verify_parser.add_argument("--output", default="artifacts/onec-test")
    verify_parser.set_defaults(handler=verify_command)
    run_parser = subparsers.add_parser(
        "run", help="Plan, diagnose and execute all required checks."
    )
    run_parser.add_argument("--repository", default=".")
    run_parser.add_argument("--profile", required=True)
    run_parser.add_argument("--policy", required=True)
    run_parser.add_argument("--doctor-config", default=None)
    run_parser.add_argument("--verify-config", required=True)
    run_parser.add_argument("--base", required=True)
    run_parser.add_argument("--head", default=None)
    run_parser.add_argument("--advisor-file", default=None)
    run_parser.add_argument("--output", default="artifacts/onec-test/run")
    run_parser.add_argument(
        "--history",
        default=None,
        help="Optional JSON Lines history; defaults to the output parent directory.",
    )
    run_parser.add_argument(
        "--metrics-policy",
        default=None,
        help="Optional thresholds for automated performance regression detection.",
    )
    run_parser.set_defaults(handler=run_command)
    analyze_parser = subparsers.add_parser(
        "analyze", help="Analyze verification history and propose improvements."
    )
    analyze_parser.add_argument("--history", required=True)
    analyze_parser.add_argument("--profile", required=True)
    analyze_parser.add_argument("--limit", type=int, default=20)
    analyze_parser.add_argument(
        "--output", default="artifacts/onec-test/analysis"
    )
    analyze_parser.set_defaults(handler=analyze_command)
    return parser


def configure_standard_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="replace")


def main(argv: Sequence[str] | None = None) -> int:
    configure_standard_streams()
    parser = create_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.handler(args))
    except InputError as error:
        print(f"INPUT_ERROR: {error}", file=sys.stderr)
        return EXIT_INPUT_ERROR
    except GitError as error:
        print(f"GIT_ERROR: {error}", file=sys.stderr)
        return EXIT_GIT_ERROR
    except ContractError as error:
        print(f"CONTRACT_ERROR: {error}", file=sys.stderr)
        return EXIT_CONTRACT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
