#!/usr/bin/env python3

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from collections import defaultdict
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

    name_status = run_git(
        repository,
        ["diff", *revisions, "--name-status", "--"],
    )
    diff = run_git(
        repository,
        ["diff", *revisions, "--unified=0", "--"],
    )

    files: list[str] = []
    for line in name_status.splitlines():
        if not line.strip():
            continue

        parts = line.split("\t")
        if len(parts) >= 2:
            files.append(parts[-1].replace("\\", "/"))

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
    return parser


def main(argv: Sequence[str] | None = None) -> int:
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
