#!/usr/bin/env python3

from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any


SCRIPT_DIR = Path(__file__).resolve().parent
REPOSITORY_ROOT = SCRIPT_DIR.parents[1]

ARTIFACTS_DIR = (
    REPOSITORY_ROOT
    / "artifacts"
    / "local-ai-testing"
)

POLICY_PATH = (
    REPOSITORY_ROOT
    / "config"
    / "test-policy.json"
)

CONTEXT_PATH = ARTIFACTS_DIR / "change-context.json"
IMPACT_PATH = ARTIFACTS_DIR / "impact.json"
PLAN_JSON_PATH = ARTIFACTS_DIR / "test-plan.json"
PLAN_MD_PATH = ARTIFACTS_DIR / "test-plan.md"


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
}


def read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(
            f"Не найден обязательный файл: {path}"
        )

    return json.loads(
        path.read_text(encoding="utf-8-sig")
    )


def normalize_path(value: str) -> str:
    return value.replace("\\", "/").lower()


def path_matches(
    path: str,
    rule: dict[str, Any],
) -> bool:
    normalized = normalize_path(path)

    suffixes = [
        suffix.lower()
        for suffix in rule.get("suffixes", [])
    ]

    contains = [
        fragment.lower()
        for fragment in rule.get("contains", [])
    ]

    suffix_match = any(
        normalized.endswith(suffix)
        for suffix in suffixes
    )

    contains_match = any(
        fragment in normalized
        for fragment in contains
    )

    return suffix_match or contains_match


def raise_risk(
    current: str,
    proposed: str | None,
) -> str:
    if proposed is None:
        return current

    if proposed not in RISK_LEVELS:
        raise ValueError(
            f"Неизвестный уровень риска: {proposed}"
        )

    if RISK_LEVELS[proposed] > RISK_LEVELS[current]:
        return proposed

    return current


def add_checks(
    checks: set[str],
    sources: dict[str, set[str]],
    new_checks: list[str],
    source: str,
) -> None:
    unknown = set(new_checks) - set(CHECK_ORDER)

    if unknown:
        raise ValueError(
            "Политика содержит неизвестные проверки: "
            + ", ".join(sorted(unknown))
        )

    for check in new_checks:
        checks.add(check)
        sources[check].add(source)


def build_plan(
    context: dict[str, Any],
    impact: dict[str, Any],
    policy: dict[str, Any],
) -> dict[str, Any]:
    final_checks: set[str] = set()
    check_sources: dict[str, set[str]] = defaultdict(set)

    changed_files = [
        item["path"]
        for item in context.get("changed_files", [])
    ]

    diff_text = context.get("diff", "")
    diff_lower = diff_text.lower()

    risk = impact["risk"]
    triggered_rules: list[dict[str, Any]] = []

    add_checks(
        final_checks,
        check_sources,
        policy.get("always", []),
        "policy:always",
    )

    for rule in policy.get("path_rules", []):
        matched_files = [
            path
            for path in changed_files
            if path_matches(path, rule)
        ]

        if not matched_files:
            continue

        add_checks(
            final_checks,
            check_sources,
            rule.get("checks", []),
            f"policy:path:{rule['id']}",
        )

        triggered_rules.append(
            {
                "type": "path",
                "id": rule["id"],
                "matched_files": matched_files,
            }
        )

    for rule in policy.get("content_rules", []):
        matched_terms = [
            term
            for term in rule.get("terms", [])
            if term.lower() in diff_lower
        ]

        if not matched_terms:
            continue

        add_checks(
            final_checks,
            check_sources,
            rule.get("checks", []),
            f"policy:content:{rule['id']}",
        )

        risk = raise_risk(
            risk,
            rule.get("minimum_risk"),
        )

        triggered_rules.append(
            {
                "type": "content",
                "id": rule["id"],
                "matched_terms": matched_terms,
            }
        )

    ai_checks = impact.get("required_checks", [])

    add_checks(
        final_checks,
        check_sources,
        ai_checks,
        "local-ai",
    )

    risk_checks = (
        policy
        .get("risk_rules", {})
        .get(risk, [])
    )

    add_checks(
        final_checks,
        check_sources,
        risk_checks,
        f"policy:risk:{risk}",
    )

    if impact.get("ui_required"):
        add_checks(
            final_checks,
            check_sources,
            ["target_ui_test"],
            "local-ai:ui_required",
        )

    if impact.get("notification_test_required"):
        add_checks(
            final_checks,
            check_sources,
            ["two_session_notification_test"],
            "local-ai:notification_required",
        )

    ordered_checks = [
        check
        for check in CHECK_ORDER
        if check in final_checks
    ]

    return {
        "version": 1,
        "repository": context.get("repository"),
        "base": context.get("base"),
        "risk": risk,
        "ai_risk": impact.get("risk"),
        "ai_confidence": impact.get("confidence"),
        "changed_files": changed_files,
        "changed_areas": impact.get(
            "changed_areas",
            [],
        ),
        "checks": [
            {
                "id": check,
                "sources": sorted(check_sources[check]),
            }
            for check in ordered_checks
        ],
        "test_search_queries": impact.get(
            "test_search_queries",
            [],
        ),
        "triggered_rules": triggered_rules,
        "reasons": impact.get("reasons", []),
        "diff_check_passed": (
            context
            .get("git_diff_check", {})
            .get("passed")
        ),
        "diff_truncated": context.get(
            "diff_truncated",
            False,
        ),
    }


def create_markdown(
    plan: dict[str, Any],
) -> str:
    lines = [
        "# Test plan",
        "",
        f"**Repository:** `{plan['repository']}`",
        f"**Base:** `{plan['base']}`",
        f"**Final risk:** `{plan['risk']}`",
        f"**AI risk:** `{plan['ai_risk']}`",
        f"**AI confidence:** `{plan['ai_confidence']}`",
        "",
        "## Changed files",
        "",
    ]

    for path in plan["changed_files"]:
        lines.append(f"- `{path}`")

    lines.extend(
        [
            "",
            "## Required checks",
            "",
        ]
    )

    if not plan["checks"]:
        lines.append("- No checks selected")

    for item in plan["checks"]:
        sources = ", ".join(item["sources"])
        lines.append(
            f"- `{item['id']}` — {sources}"
        )

    lines.extend(
        [
            "",
            "## Triggered deterministic rules",
            "",
        ]
    )

    if not plan["triggered_rules"]:
        lines.append("- No path or content rules triggered")

    for rule in plan["triggered_rules"]:
        if rule["type"] == "path":
            matched = ", ".join(
                f"`{path}`"
                for path in rule["matched_files"]
            )
            lines.append(
                f"- `{rule['id']}`: {matched}"
            )
        else:
            matched = ", ".join(
                f"`{term}`"
                for term in rule["matched_terms"]
            )
            lines.append(
                f"- `{rule['id']}`: {matched}"
            )

    lines.extend(
        [
            "",
            "## Test search queries",
            "",
        ]
    )

    if not plan["test_search_queries"]:
        lines.append("- No target test search required")

    for query in plan["test_search_queries"]:
        lines.append(f"- {query}")

    lines.extend(
        [
            "",
            "## AI reasons",
            "",
        ]
    )

    for reason in plan["reasons"]:
        lines.append(f"- {reason}")

    lines.extend(
        [
            "",
            "## Safety information",
            "",
            (
                f"- `git diff --check`: "
                f"`{plan['diff_check_passed']}`"
            ),
            (
                f"- Diff truncated before AI analysis: "
                f"`{plan['diff_truncated']}`"
            ),
            "",
            (
                "> Итоговый набор является объединением "
                "детерминированных правил и рекомендаций "
                "локальной модели."
            ),
            "",
        ]
    )

    return "\n".join(lines)


def main() -> int:
    try:
        context = read_json(CONTEXT_PATH)
        impact = read_json(IMPACT_PATH)
        policy = read_json(POLICY_PATH)

        plan = build_plan(
            context,
            impact,
            policy,
        )

        PLAN_JSON_PATH.write_text(
            json.dumps(
                plan,
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        PLAN_MD_PATH.write_text(
            create_markdown(plan),
            encoding="utf-8-sig",
        )

        print(
            json.dumps(
                plan,
                ensure_ascii=False,
                indent=2,
            )
        )

        print()
        print("Результаты:")
        print(PLAN_JSON_PATH)
        print(PLAN_MD_PATH)

        return 0

    except Exception as error:
        print(
            f"ERROR: {error}",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

