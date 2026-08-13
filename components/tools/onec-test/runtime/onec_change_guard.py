#!/usr/bin/env python3

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Sequence


SCHEMA_VERSION = 1
SOURCE_SUFFIXES = {".bsl", ".xml"}
TEST_PATTERN = re.compile(r'ДобавитьТест\s*\(\s*"([^"]+)"', re.IGNORECASE)


class GuardError(RuntimeError):
    pass


def write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as error:
        raise GuardError(f"Cannot read JSON {path}: {error}") from error
    if not isinstance(value, dict):
        raise GuardError(f"JSON root must be an object: {path}")
    return value


def source_files(repository: Path) -> list[Path]:
    files: list[Path] = []
    for root_name in ("src/cf", "src/tests"):
        root = repository / root_name
        if not root.is_dir():
            continue
        files.extend(
            path
            for path in root.rglob("*")
            if path.is_file() and path.suffix.casefold() in SOURCE_SUFFIXES
        )
    return sorted(files)


def git_output(repository: Path, *arguments: str) -> bytes:
    process = subprocess.run(
        ["git", "-C", str(repository), *arguments],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if process.returncode:
        raise GuardError(process.stderr.decode("utf-8", errors="replace").strip())
    return process.stdout


def git_fingerprints(repository: Path) -> dict[str, str]:
    tracked = git_output(
        repository, "ls-files", "-s", "-z", "--", "src/cf", "src/tests"
    )
    values: dict[str, str] = {}
    for record in tracked.split(b"\0"):
        if not record:
            continue
        metadata, raw_path = record.split(b"\t", 1)
        blob = metadata.split()[1].decode("ascii")
        path = raw_path.decode("utf-8", errors="surrogateescape").replace("\\", "/")
        if Path(path).suffix.casefold() in SOURCE_SUFFIXES:
            values[path] = f"git:{blob}"

    dirty: set[str] = set()
    for arguments in (
        ("diff", "--name-only", "-z", "--", "src/cf", "src/tests"),
        ("diff", "--cached", "--name-only", "-z", "--", "src/cf", "src/tests"),
        ("ls-files", "--others", "--exclude-standard", "-z", "--", "src/cf", "src/tests"),
    ):
        output = git_output(repository, *arguments)
        dirty.update(
            item.decode("utf-8", errors="surrogateescape").replace("\\", "/")
            for item in output.split(b"\0")
            if item
        )
    for relative in dirty:
        if Path(relative).suffix.casefold() not in SOURCE_SUFFIXES:
            continue
        path = repository / relative
        if path.is_file():
            values[relative] = f"sha256:{sha256(path)}"
        else:
            values.pop(relative, None)
    return values


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def registered_tests(files: Sequence[Path]) -> list[str]:
    names: set[str] = set()
    for path in files:
        if path.suffix.casefold() != ".bsl" or "src/tests" not in path.as_posix().lower():
            continue
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        names.update(match.group(1) for match in TEST_PATTERN.finditer(text))
    return sorted(names)


def snapshot(repository: Path) -> dict[str, Any]:
    repository = repository.resolve()
    if not repository.is_dir():
        raise GuardError(f"Repository not found: {repository}")
    try:
        fingerprints = git_fingerprints(repository)
    except GuardError:
        files = source_files(repository)
        fingerprints = {
            path.relative_to(repository).as_posix(): f"sha256:{sha256(path)}"
            for path in files
        }
    test_root = repository / "src/tests"
    test_files = list(test_root.rglob("*.bsl")) if test_root.is_dir() else []
    return {
        "schemaVersion": SCHEMA_VERSION,
        "repository": str(repository),
        "files": fingerprints,
        "registeredTests": registered_tests(test_files),
    }


def evaluate(
    baseline: dict[str, Any],
    repository: Path,
    explicit_tests: Sequence[str],
    justification: str | None,
) -> dict[str, Any]:
    current = snapshot(repository)
    before_files = baseline.get("files")
    if baseline.get("schemaVersion") != SCHEMA_VERSION or not isinstance(before_files, dict):
        raise GuardError("Unsupported or invalid baseline manifest")
    after_files = current["files"]
    changed = sorted(
        path
        for path in set(before_files) | set(after_files)
        if before_files.get(path) != after_files.get(path)
    )
    application = [path for path in changed if path.casefold().startswith("src/cf/")]
    tests = [path for path in changed if path.casefold().startswith("src/tests/")]
    before_tests = set(str(item) for item in baseline.get("registeredTests", []))
    after_tests = set(current["registeredTests"])
    expected = sorted((after_tests - before_tests) | {item for item in explicit_tests if item})
    coverage = "sufficient"
    reasons: list[str] = []
    if application and not expected and not justification:
        coverage = "insufficient_coverage"
        reasons.append(
            "Application sources changed, but no new/explicit test or coverage justification was supplied."
        )
    if application and not tests and not justification:
        coverage = "insufficient_coverage"
        reasons.append("Application sources changed, but test sources did not change.")
    return {
        "schemaVersion": SCHEMA_VERSION,
        "repository": str(repository.resolve()),
        "changedFiles": changed,
        "applicationFiles": application,
        "testFiles": tests,
        "baselineTestCount": len(before_tests),
        "currentTestCount": len(after_tests),
        "expectedTests": expected,
        "coverageStatus": coverage,
        "coverageJustification": justification,
        "reasons": reasons,
    }


def junit_cases(path: Path) -> tuple[list[str], int, int, int]:
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError) as error:
        raise GuardError(f"Cannot read JUnit XML {path}: {error}") from error
    cases = [str(item.get("name", "")) for item in root.findall(".//testcase")]
    errors = sum(int(item.get("errors", "0")) for item in root.findall(".//testsuite"))
    failures = sum(int(item.get("failures", "0")) for item in root.findall(".//testsuite"))
    skipped = sum(int(item.get("skipped", "0")) for item in root.findall(".//testsuite"))
    return cases, errors, failures, skipped


def verify_junit(plan: dict[str, Any], junit: Path) -> dict[str, Any]:
    cases, errors, failures, skipped = junit_cases(junit)
    expected = [str(item) for item in plan.get("expectedTests", [])]
    missing = [name for name in expected if not any(name in case for case in cases)]
    minimum = int(plan.get("currentTestCount", 0))
    passed = not missing and not errors and not failures and not skipped and len(cases) >= minimum
    return {
        "schemaVersion": SCHEMA_VERSION,
        "status": "pass" if passed else "fail",
        "testCount": len(cases),
        "minimumTestCount": minimum,
        "expectedTests": expected,
        "missingExpectedTests": missing,
        "errors": errors,
        "failures": failures,
        "skipped": skipped,
    }


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="Guard new 1C code with task-local tests.")
    commands = result.add_subparsers(dest="command", required=True)
    snap = commands.add_parser("snapshot")
    snap.add_argument("--repository", required=True)
    snap.add_argument("--output", required=True)
    plan = commands.add_parser("evaluate")
    plan.add_argument("--baseline", required=True)
    plan.add_argument("--repository", required=True)
    plan.add_argument("--output", required=True)
    plan.add_argument("--expected-test", action="append", default=[])
    plan.add_argument("--coverage-justification")
    verify = commands.add_parser("verify-junit")
    verify.add_argument("--plan", required=True)
    verify.add_argument("--junit", required=True)
    verify.add_argument("--output", required=True)
    return result


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "snapshot":
            value = snapshot(Path(args.repository))
        elif args.command == "evaluate":
            value = evaluate(
                read_json(Path(args.baseline)),
                Path(args.repository),
                args.expected_test,
                args.coverage_justification,
            )
        else:
            value = verify_junit(read_json(Path(args.plan)), Path(args.junit))
        write_json(Path(args.output), value)
        if args.command == "snapshot":
            print(
                f"Snapshot created: files={len(value['files'])} "
                f"registered_tests={len(value['registeredTests'])}"
            )
        else:
            print(json.dumps(value, ensure_ascii=False, indent=2))
        if value.get("coverageStatus") == "insufficient_coverage" or value.get("status") == "fail":
            return 5
        return 0
    except GuardError as error:
        print(str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
