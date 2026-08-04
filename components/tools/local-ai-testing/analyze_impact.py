#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


SCRIPT_DIR = Path(__file__).resolve().parent
REPOSITORY_ROOT = SCRIPT_DIR.parents[1]
ARTIFACTS_DIR = REPOSITORY_ROOT / "artifacts" / "local-ai-testing"

OLLAMA_URL = os.environ.get(
    "OLLAMA_URL",
    "http://127.0.0.1:11434/api/chat",
)
OLLAMA_MODEL = os.environ.get(
    "OLLAMA_TEST_MODEL",
    "qwen2.5-coder:7b",
)

MAX_DIFF_LENGTH = 6_000


CHECKS = [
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


IMPACT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "risk",
        "changed_areas",
        "required_checks",
        "test_search_queries",
        "ui_required",
        "notification_test_required",
        "confidence",
        "reasons",
    ],
    "properties": {
        "risk": {
            "type": "string",
            "enum": ["low", "medium", "high"],
        },
        "changed_areas": {
            "type": "array",
            "items": {"type": "string"},
        },
        "required_checks": {
            "type": "array",
            "items": {
                "type": "string",
                "enum": CHECKS,
            },
        },
        "test_search_queries": {
            "type": "array",
            "items": {"type": "string"},
        },
        "ui_required": {
            "type": "boolean",
        },
        "notification_test_required": {
            "type": "boolean",
        },
        "confidence": {
            "type": "number",
            "minimum": 0,
            "maximum": 1,
        },
        "reasons": {
            "type": "array",
            "items": {"type": "string"},
        },
    },
    "additionalProperties": False,
}


SYSTEM_PROMPT = """
Ты анализируешь изменения конфигурации 1С:Предприятие и определяешь
минимально достаточный набор проверок.

Ты не выполняешь тестирование и не утверждаешь, что функциональность работает.
Ты только анализируешь область влияния изменения.

Учитывай следующие правила:

1. Изменение формы или клиентской команды может требовать form_validate
   и target_ui_test.

2. Изменение серверной логики требует bsl_syntax и target_yaxunit.

3. Изменение метаданных требует xml_validate, partial_load и update_db_cfg.

4. Изменение статусов, этапов, ролей, прав, маршрутов, истории,
   проведения документа или текущего согласующего имеет высокий риск
   и обычно требует integration_test.

5. Проверка оповещений в двух сеансах нужна только при изменении механизма
   формирования, доставки, получения, открытия или закрытия оповещения.

6. Полный набор YAxUnit нужен только при изменении общего механизма,
   общего модуля с широкой зоной влияния или нескольких подсистем.

7. Не придумывай имена существующих тестов. Вместо этого формируй
   test_search_queries — поисковые выражения для поиска тестов.

8. Не отменяй обязательные проверки. При сомнении повышай уровень риска.

Верни только один JSON-объект без Markdown и пояснений.

Обязательные поля:

- risk: строка low, medium или high;
- changed_areas: массив строк;
- required_checks: массив строк только из разрешённого списка;
- test_search_queries: массив строк;
- ui_required: boolean;
- notification_test_required: boolean;
- confidence: число от 0 до 1;
- reasons: массив строк.

Не добавляй другие поля.
""".strip()


def run_git(arguments: list[str]) -> str:
    process = subprocess.run(
        ["git", "-C", str(REPOSITORY_ROOT), *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )

    if process.returncode != 0:
        raise RuntimeError(
            f"Ошибка Git ({process.returncode}):\n"
            f"{process.stderr.strip()}"
        )

    return process.stdout


def collect_change_context(
    base: str,
    target: str | None,
) -> dict[str, Any]:
    revision_args = (
        [base]
        if target is None
        else [base, target]
    )

    name_status = run_git(
        ["diff", *revision_args, "--name-status", "--"]
    ).strip()

    statistics = run_git(
        ["diff", *revision_args, "--stat", "--"]
    ).strip()

    diff_check = subprocess.run(
        [
            "git",
            "-C",
            str(REPOSITORY_ROOT),
            "diff",
            *revision_args,
            "--check",
            "--",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )

    full_diff = run_git(
        ["diff", *revision_args, "--unified=5", "--"]
    )

    truncated = len(full_diff) > MAX_DIFF_LENGTH
    diff_for_model = full_diff[:MAX_DIFF_LENGTH]

    changed_files: list[dict[str, str]] = []

    for line in name_status.splitlines():
        if not line.strip():
            continue

        parts = line.split("\t", maxsplit=1)

        if len(parts) == 2:
            changed_files.append(
                {
                    "status": parts[0],
                    "path": parts[1],
                }
            )

    return {
        "repository": REPOSITORY_ROOT.name,
        "base": base,
        "target": target or "WORKTREE",
        "changed_files": changed_files,
        "statistics": statistics,
        "git_diff_check": {
            "passed": diff_check.returncode == 0,
            "output": diff_check.stdout.strip()
            or diff_check.stderr.strip(),
        },
        "diff": diff_for_model,
        "diff_truncated": truncated,
        "original_diff_length": len(full_diff),
    }


def call_ollama(context: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    user_prompt = (
        "Проанализируй следующее изменение конфигурации 1С.\n\n"
        + json.dumps(
            context,
            ensure_ascii=False,
            indent=2,
        )
    )

    payload = {
        "model": OLLAMA_MODEL,
        "stream": False,
        "format": "json",
        "options": {
            "temperature": 0,
            "num_ctx": 4096,
            "num_predict": 800,
        },
        "messages": [
            {
                "role": "system",
                "content": SYSTEM_PROMPT,
            },
            {
                "role": "user",
                "content": user_prompt,
            },
        ],
    }

    request = urllib.request.Request(
        OLLAMA_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
        },
        method="POST",
    )

    try:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({})
        )

        with opener.open(request, timeout=300) as response:
            raw_response = json.loads(
                response.read().decode("utf-8")
            )
    except urllib.error.HTTPError as error:
        response_body = error.read().decode(
            "utf-8",
            errors="replace",
        )
        raise RuntimeError(
            f"Ollama вернула HTTP {error.code}: "
            f"{response_body or error.reason}"
        ) from error

    except urllib.error.URLError as error:
        raise RuntimeError(
            f"Не удалось подключиться к Ollama: {error.reason}"
        ) from error

    try:
        content = raw_response["message"]["content"]
        impact = json.loads(content)
    except (KeyError, TypeError, json.JSONDecodeError) as error:
        raise RuntimeError(
            "Ollama вернула ответ, который невозможно разобрать как JSON."
        ) from error

    return impact, raw_response


def validate_impact(impact: dict[str, Any]) -> None:
    if not isinstance(impact, dict):
        raise ValueError(
            "Ответ модели должен быть JSON-объектом, "
            f"получен тип: {type(impact).__name__}"
        )

    missing = [
        field
        for field in IMPACT_SCHEMA["required"]
        if field not in impact
    ]

    if missing:
        raise ValueError(
            "В ответе модели отсутствуют поля: "
            + ", ".join(missing)
        )

    if impact["risk"] not in {"low", "medium", "high"}:
        raise ValueError(
            f"Некорректный риск: {impact['risk']!r}"
        )

    required_checks = impact["required_checks"]

    if not isinstance(required_checks, list):
        raise ValueError(
            "Поле required_checks должно быть массивом строк, "
            f"но модель вернула {type(required_checks).__name__}: "
            f"{json.dumps(required_checks, ensure_ascii=False)}"
        )

    if not all(
        isinstance(check, str)
        for check in required_checks
    ):
        raise ValueError(
            "Поле required_checks должно содержать только строки."
        )

    unknown_checks = sorted(
        set(required_checks) - set(CHECKS)
    )

    if unknown_checks:
        raise ValueError(
            "Модель вернула неизвестные проверки: "
            + ", ".join(unknown_checks)
        )

    for field in (
        "changed_areas",
        "test_search_queries",
        "reasons",
    ):
        if not isinstance(impact[field], list):
            raise ValueError(
                f"Поле {field} должно быть массивом."
            )

    for field in (
        "ui_required",
        "notification_test_required",
    ):
        if not isinstance(impact[field], bool):
            raise ValueError(
                f"Поле {field} должно иметь тип boolean."
            )

    confidence = impact["confidence"]

    if (
        not isinstance(confidence, (int, float))
        or isinstance(confidence, bool)
        or not 0 <= confidence <= 1
    ):
        raise ValueError(
            "Поле confidence должно быть числом от 0 до 1."
        )

def create_markdown(
    context: dict[str, Any],
    impact: dict[str, Any],
) -> str:
    lines = [
        "# Local AI impact analysis",
        "",
        f"**Repository:** `{context['repository']}`",
        f"**Base:** `{context['base']}`",
        f"**Risk:** `{impact['risk']}`",
        f"**Confidence:** `{impact['confidence']}`",
        "",
        "## Changed files",
        "",
    ]

    for changed_file in context["changed_files"]:
        lines.append(
            f"- `{changed_file['status']}` "
            f"`{changed_file['path']}`"
        )

    lines.extend(
        [
            "",
            "## Changed areas",
            "",
        ]
    )

    for area in impact["changed_areas"]:
        lines.append(f"- {area}")

    lines.extend(
        [
            "",
            "## Proposed checks",
            "",
        ]
    )

    for check in impact["required_checks"]:
        lines.append(f"- `{check}`")

    lines.extend(
        [
            "",
            "## Test search queries",
            "",
        ]
    )

    for query in impact["test_search_queries"]:
        lines.append(f"- {query}")

    lines.extend(
        [
            "",
            "## Reasons",
            "",
        ]
    )

    for reason in impact["reasons"]:
        lines.append(f"- {reason}")

    lines.extend(
        [
            "",
            "## Additional flags",
            "",
            f"- UI required: `{impact['ui_required']}`",
            (
                "- Notification test required: "
                f"`{impact['notification_test_required']}`"
            ),
            "",
            "> Это анализ области влияния, а не подтверждение "
            "работоспособности функционала.",
            "",
        ]
    )

    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Локальный AI-анализ изменений конфигурации 1С."
    )
    parser.add_argument(
        "--base",
        default="HEAD",
        help=(
            "Базовая ревизия для git diff. "
            "По умолчанию HEAD."
        ),
    )
    parser.add_argument(
        "--target",
        default=None,
        help=(
            "Целевая ревизия. Если не указана, "
            "анализируется рабочее дерево."
        ),
    )
    args = parser.parse_args()

    ARTIFACTS_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    try:
        context = collect_change_context(
            args.base,
            args.target,
        )

        context_path = ARTIFACTS_DIR / "change-context.json"
        context_path.write_text(
            json.dumps(
                context,
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        if not context["changed_files"]:
            print(
                "Изменений относительно "
                f"{args.base} не найдено."
            )
            print(
                "Для проверки предыдущего коммита используйте:"
            )
            print(
                "python "
                "tools/local_ai_testing/analyze_impact.py "
                "--base HEAD~1"
            )
            return 0

        impact, raw_response = call_ollama(context)
        validate_impact(impact)

        (ARTIFACTS_DIR / "impact.raw.json").write_text(
            json.dumps(
                raw_response,
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        (ARTIFACTS_DIR / "impact.json").write_text(
            json.dumps(
                impact,
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        (ARTIFACTS_DIR / "impact.md").write_text(
            create_markdown(context, impact),
            encoding="utf-8-sig",
        )

        print(json.dumps(
            impact,
            ensure_ascii=False,
            indent=2,
        ))

        print()
        print("Результаты:")
        print(
            ARTIFACTS_DIR / "change-context.json"
        )
        print(
            ARTIFACTS_DIR / "impact.json"
        )
        print(
            ARTIFACTS_DIR / "impact.md"
        )

        return 0

    except Exception as error:
        print(
            f"ERROR: {error}",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())







