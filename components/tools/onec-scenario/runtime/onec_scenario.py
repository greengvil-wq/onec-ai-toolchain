#!/usr/bin/env python3
"""Deterministic semantic scenario runner for the 1C web client."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


SCHEMA_VERSION = 1
SUPPORTED_ACTIONS = {
    "page.open",
    "session.login",
    "element.click",
    "element.fill",
    "element.assert_visible",
    "element.assert_text",
    "text.assert_visible",
    "page.assert_url",
}


class ContractError(ValueError):
    pass


class ProductFailure(AssertionError):
    pass


class TestFailure(RuntimeError):
    pass


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def read_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8-sig") as stream:
        value = json.load(stream)
    if not isinstance(value, dict):
        raise ContractError(f"JSON root must be an object: {path}")
    return value


def write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def require_string(value: Any, context: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContractError(f"{context} must be a non-empty string")
    return value


def validate_scenario(value: dict[str, Any]) -> dict[str, Any]:
    if value.get("schemaVersion") != SCHEMA_VERSION:
        raise ContractError(f"schemaVersion must be {SCHEMA_VERSION}")
    require_string(value.get("id"), "id")
    actors = value.get("actors")
    if not isinstance(actors, dict) or not actors:
        raise ContractError("actors must be a non-empty object")
    for actor_id, actor in actors.items():
        require_string(actor_id, "actor id")
        if not isinstance(actor, dict):
            raise ContractError(f"actor '{actor_id}' must be an object")
        require_string(actor.get("role"), f"actor '{actor_id}'.role")

    steps = value.get("steps")
    if not isinstance(steps, list) or not steps:
        raise ContractError("steps must be a non-empty array")
    emitted: set[str] = set()
    for index, step in enumerate(steps, start=1):
        context = f"step {index}"
        if not isinstance(step, dict):
            raise ContractError(f"{context} must be an object")
        actor = require_string(step.get("actor"), f"{context}.actor")
        if actor not in actors:
            raise ContractError(f"{context} references unknown actor '{actor}'")
        action = require_string(step.get("action"), f"{context}.action")
        if action not in SUPPORTED_ACTIONS:
            raise ContractError(f"{context} uses unsupported action '{action}'")
        params = step.get("params", {})
        if not isinstance(params, dict):
            raise ContractError(f"{context}.params must be an object")
        if action.startswith("element.") and action != "element.fill":
            require_string(params.get("element"), f"{context}.params.element")
        if action == "element.fill":
            require_string(params.get("element"), f"{context}.params.element")
            if "value" not in params:
                raise ContractError(f"{context}.params.value is required")
        if action == "element.assert_text":
            require_string(params.get("equals"), f"{context}.params.equals")
        if action == "text.assert_visible":
            require_string(params.get("text"), f"{context}.params.text")
        if action == "page.assert_url":
            require_string(params.get("contains"), f"{context}.params.contains")
        wait_for = step.get("waitFor")
        if wait_for is not None and wait_for not in emitted:
            raise ContractError(
                f"{context} waits for event '{wait_for}' before it is emitted"
            )
        event = step.get("emit")
        if event is not None:
            emitted.add(require_string(event, f"{context}.emit"))
        timeout = step.get("timeoutSeconds", 30)
        if not isinstance(timeout, (int, float)) or timeout <= 0:
            raise ContractError(f"{context}.timeoutSeconds must be positive")
    return {
        "schemaVersion": SCHEMA_VERSION,
        "scenarioId": value["id"],
        "actors": len(actors),
        "steps": len(steps),
        "actions": sorted({step["action"] for step in steps}),
    }


def validate_config(value: dict[str, Any], scenario: dict[str, Any]) -> None:
    if value.get("schemaVersion") != SCHEMA_VERSION:
        raise ContractError(f"runner config schemaVersion must be {SCHEMA_VERSION}")
    require_string(value.get("baseUrl"), "baseUrl")
    environment = value.get("environment")
    if not isinstance(environment, dict):
        raise ContractError("environment must be an object")
    require_string(environment.get("id"), "environment.id")
    kind = environment.get("kind")
    if kind not in {"test", "development-copy"}:
        raise ContractError("environment.kind must be 'test' or 'development-copy'")
    actor_configs = value.get("actors")
    if not isinstance(actor_configs, dict):
        raise ContractError("actors must be an object in runner config")
    actors_requiring_login = {
        step["actor"] for step in scenario["steps"] if step["action"] == "session.login"
    }
    for actor in actors_requiring_login:
        actor_config = actor_configs.get(actor)
        if not isinstance(actor_config, dict):
            raise ContractError(f"runner config is missing actor '{actor}'")
        prohibited = {"username", "password"}.intersection(actor_config)
        if prohibited:
            raise ContractError(
                f"actor '{actor}' contains literal credentials: {', '.join(sorted(prohibited))}"
            )
        require_string(actor_config.get("usernameEnv"), f"actors.{actor}.usernameEnv")
        require_string(actor_config.get("passwordEnv"), f"actors.{actor}.passwordEnv")
    elements = value.get("elements")
    if not isinstance(elements, dict):
        raise ContractError("elements must be an object in runner config")
    for required_element in ("login.username", "login.password", "login.submit"):
        if actors_requiring_login and required_element not in elements:
            raise ContractError(f"runner config is missing element '{required_element}'")
    cleanup = value.get("clusterSessionCleanup")
    if cleanup is not None:
        if not isinstance(cleanup, dict):
            raise ContractError("clusterSessionCleanup must be an object")
        if cleanup.get("enabled") is True:
            for field in (
                "rasExecutableEnv",
                "racExecutableEnv",
                "agentEndpoint",
                "adminEndpoint",
                "infobase",
            ):
                require_string(cleanup.get(field), f"clusterSessionCleanup.{field}")


def parse_rac_blocks(text: str) -> list[dict[str, str]]:
    blocks: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for line in text.splitlines() + [""]:
        if not line.strip():
            if current:
                blocks.append(current)
                current = {}
            continue
        if ":" in line:
            key, value = line.split(":", 1)
            current[key.strip()] = value.strip().strip("'").strip('"')
    return blocks


class ClusterSessionCleaner:
    def __init__(self, config: dict[str, Any], scenario: dict[str, Any]) -> None:
        self.config = config
        self.scenario = scenario
        self.process: subprocess.Popen[bytes] | None = None
        self.cluster = ""
        self.infobase = ""
        self.before: set[str] = set()
        self.actor_users = {
            os.environ.get(config["actors"][actor]["usernameEnv"], "")
            for actor in scenario["actors"]
            if actor in config.get("actors", {})
        }
        self.actor_users.discard("")

    @property
    def settings(self) -> dict[str, Any]:
        return self.config["clusterSessionCleanup"]

    def executable(self, field: str) -> str:
        env_name = self.settings[field]
        value = os.environ.get(env_name)
        if not value or not Path(value).is_file():
            raise TestFailure(f"{field} environment variable does not reference a file")
        return value

    def run_rac(self, arguments: list[str]) -> str:
        completed = subprocess.run(
            [self.executable("racExecutableEnv"), *arguments],
            capture_output=True,
            timeout=30,
        )
        encoding = "utf-8"
        stdout = completed.stdout.decode(encoding, errors="replace")
        stderr = completed.stderr.decode(encoding, errors="replace")
        if completed.returncode != 0:
            raise TestFailure(f"rac failed with exit code {completed.returncode}: {stderr.strip()}")
        return stdout

    def sessions(self) -> list[dict[str, str]]:
        return parse_rac_blocks(
            self.run_rac(
                [
                    "session",
                    "list",
                    f"--cluster={self.cluster}",
                    self.settings["adminEndpoint"],
                ]
            )
        )

    def start(self) -> None:
        admin_endpoint = self.settings["adminEndpoint"]
        if ":" not in admin_endpoint:
            raise TestFailure("adminEndpoint must include a port")
        admin_port = admin_endpoint.rsplit(":", 1)[1]
        self.process = subprocess.Popen(
            [
                self.executable("rasExecutableEnv"),
                "cluster",
                f"--port={admin_port}",
                self.settings["agentEndpoint"],
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        cluster_blocks: list[dict[str, str]] = []
        for _ in range(20):
            if self.process.poll() is not None:
                break
            try:
                cluster_blocks = parse_rac_blocks(
                    self.run_rac(["cluster", "list", admin_endpoint])
                )
                if cluster_blocks:
                    break
            except (TestFailure, subprocess.TimeoutExpired):
                pass
            time.sleep(0.25)
        if len(cluster_blocks) != 1 or not cluster_blocks[0].get("cluster"):
            raise TestFailure("Unable to resolve exactly one 1C cluster")
        self.cluster = cluster_blocks[0]["cluster"]
        infobases = parse_rac_blocks(
            self.run_rac(
                [
                    "infobase",
                    "summary",
                    "list",
                    f"--cluster={self.cluster}",
                    admin_endpoint,
                ]
            )
        )
        matches = [item for item in infobases if item.get("name") == self.settings["infobase"]]
        if len(matches) != 1:
            raise TestFailure("Unable to resolve exactly one target infobase")
        self.infobase = matches[0]["infobase"]
        self.before = {item.get("session", "") for item in self.sessions()}

    def cleanup(self) -> dict[str, Any]:
        terminated: list[str] = []
        preserved: list[str] = []
        ignored: list[str] = []
        try:
            for session in self.sessions():
                session_id = session.get("session", "")
                is_new = session_id and session_id not in self.before
                is_target_web_session = (
                    is_new
                    and session.get("infobase") == self.infobase
                    and session.get("app-id") == "WebClient"
                )
                belongs_to_run = (
                    is_target_web_session
                    and session.get("user-name") in self.actor_users
                )
                if belongs_to_run:
                    self.run_rac(
                        [
                            "session",
                            "terminate",
                            f"--cluster={self.cluster}",
                            f"--session={session_id}",
                            self.settings["adminEndpoint"],
                        ]
                    )
                    terminated.append(session_id)
                elif is_target_web_session:
                    preserved.append(session_id)
                elif is_new:
                    ignored.append(session_id)
            return {
                "status": "pass" if not preserved else "warn",
                "terminatedSessions": terminated,
                "preservedNewSessions": preserved,
                "ignoredNewSessions": ignored,
            }
        finally:
            self.stop()

    def stop(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=10)


class PlaywrightRunner:
    def __init__(
        self,
        scenario: dict[str, Any],
        config: dict[str, Any],
        output: Path,
        correlation_id: str,
    ) -> None:
        self.scenario = scenario
        self.config = config
        self.output = output
        self.correlation_id = correlation_id
        self.browser: Any = None
        self.playwright: Any = None
        self.sessions: dict[str, dict[str, Any]] = {}
        self.events: set[str] = set()

    def start(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as error:
            raise RuntimeError(
                "Playwright is not installed. Run 'python -m pip install playwright' "
                "and 'playwright install chromium'."
            ) from error
        self.playwright = sync_playwright().start()
        browser_name = self.config.get("browser", "chromium")
        browser_type = getattr(self.playwright, browser_name, None)
        if browser_type is None:
            raise TestFailure(f"Unsupported browser '{browser_name}'")
        self.browser = browser_type.launch(headless=bool(self.config.get("headless", True)))
        actors_with_login = {
            step["actor"]
            for step in self.scenario["steps"]
            if step["action"] == "session.login"
        }
        for actor_id in self.scenario["actors"]:
            actor_dir = self.output / "actors" / actor_id
            actor_dir.mkdir(parents=True, exist_ok=True)
            context = self.browser.new_context()
            tracing_started = actor_id not in actors_with_login
            if tracing_started:
                context.tracing.start(screenshots=True, snapshots=True, sources=False)
            self.sessions[actor_id] = {
                "context": context,
                "page": context.new_page(),
                "directory": actor_dir,
                "tracingStarted": tracing_started,
            }

    def stop(self) -> None:
        for actor_id, session in self.sessions.items():
            trace = session["directory"] / "trace.zip"
            if session["tracingStarted"]:
                try:
                    session["context"].tracing.stop(path=str(trace))
                except Exception:
                    pass
            session["context"].close()
        if self.browser is not None:
            self.browser.close()
        if self.playwright is not None:
            self.playwright.stop()

    def actor_config(self, actor: str) -> dict[str, Any]:
        actors = self.config.get("actors", {})
        value = actors.get(actor, {}) if isinstance(actors, dict) else {}
        if not isinstance(value, dict):
            raise TestFailure(f"Runner config for actor '{actor}' must be an object")
        return value

    def locator(self, page: Any, element: str) -> Any:
        registry = self.config.get("elements", {})
        descriptor = registry.get(element) if isinstance(registry, dict) else None
        if not isinstance(descriptor, dict):
            raise TestFailure(f"Element '{element}' is absent from runner config")
        kind = descriptor.get("by")
        value = require_string(descriptor.get("value"), f"element '{element}'.value")
        exact = bool(descriptor.get("exact", True))
        if kind == "role":
            name = require_string(descriptor.get("name"), f"element '{element}'.name")
            return page.get_by_role(value, name=name, exact=exact)
        if kind == "label":
            return page.get_by_label(value, exact=exact)
        if kind == "placeholder":
            return page.get_by_placeholder(value, exact=exact)
        if kind == "text":
            return page.get_by_text(value, exact=exact)
        if kind == "title":
            return page.get_by_title(value, exact=exact)
        if kind == "testId":
            return page.get_by_test_id(value)
        if kind == "css":
            return page.locator(value)
        raise TestFailure(f"Element '{element}' uses unsupported locator kind '{kind}'")

    def env_secret(self, actor: str, field: str) -> str:
        env_name = self.actor_config(actor).get(field)
        env_name = require_string(env_name, f"actors.{actor}.{field}")
        value = os.environ.get(env_name)
        if value is None:
            raise TestFailure(f"Required environment variable '{env_name}' is not set")
        return value

    def execute(self, actor: str, action: str, params: dict[str, Any], timeout: float) -> None:
        page = self.sessions[actor]["page"]
        page.set_default_timeout(timeout * 1000)
        if action == "page.open":
            path = str(params.get("path", ""))
            base_url = require_string(self.config.get("baseUrl"), "baseUrl")
            page.goto(base_url.rstrip("/") + "/" + path.lstrip("/"))
        elif action == "session.login":
            self.locator(page, "login.username").fill(self.env_secret(actor, "usernameEnv"))
            self.locator(page, "login.password").fill(self.env_secret(actor, "passwordEnv"))
            self.locator(page, "login.submit").click()
            session = self.sessions[actor]
            if not session["tracingStarted"]:
                session["context"].tracing.start(
                    screenshots=True, snapshots=True, sources=False
                )
                session["tracingStarted"] = True
        elif action == "element.click":
            self.locator(page, params["element"]).click()
        elif action == "element.fill":
            self.locator(page, params["element"]).fill(str(params["value"]))
        elif action == "element.assert_visible":
            try:
                self.locator(page, params["element"]).wait_for(state="visible")
            except Exception as error:
                raise ProductFailure(
                    f"Element is not visible: {params['element']}"
                ) from error
        elif action == "element.assert_text":
            actual = self.locator(page, params["element"]).inner_text()
            expected = require_string(params.get("equals"), "params.equals")
            if actual.strip() != expected:
                raise ProductFailure(f"Expected text '{expected}', got '{actual.strip()}'")
        elif action == "text.assert_visible":
            try:
                page.get_by_text(
                    params["text"], exact=bool(params.get("exact", True))
                ).wait_for(state="visible")
            except Exception as error:
                raise ProductFailure(f"Text is not visible: {params['text']}") from error
            if not page.get_by_text(params["text"], exact=bool(params.get("exact", True))).is_visible():
                raise ProductFailure(f"Text is not visible: {params['text']}")
        elif action == "page.assert_url":
            if params["contains"] not in page.url:
                raise ProductFailure(f"URL does not contain '{params['contains']}'")
        else:
            raise TestFailure(f"Unsupported action '{action}'")

    def failure_evidence(self, actor: str, step_number: int) -> dict[str, str]:
        session = self.sessions[actor]
        page = session["page"]
        prefix = f"step-{step_number:03d}"
        screenshot = session["directory"] / f"{prefix}.png"
        visible_text = session["directory"] / f"{prefix}-visible-text.txt"
        try:
            page.screenshot(path=str(screenshot), full_page=True)
            visible_text.write_text(page.locator("body").inner_text(), encoding="utf-8")
        except Exception:
            pass
        return {
            "screenshot": str(screenshot.relative_to(self.output)).replace("\\", "/"),
            "visibleText": str(visible_text.relative_to(self.output)).replace("\\", "/"),
            "url": page.url,
        }

    def run(self) -> dict[str, Any]:
        started = utc_now()
        start_clock = time.perf_counter()
        steps_result: list[dict[str, Any]] = []
        status = "pass"
        failure: dict[str, Any] | None = None
        self.start()
        try:
            for number, step in enumerate(self.scenario["steps"], start=1):
                actor = step["actor"]
                action = step["action"]
                step_clock = time.perf_counter()
                item: dict[str, Any] = {
                    "number": number,
                    "actor": actor,
                    "action": action,
                    "startedAtUtc": utc_now(),
                }
                try:
                    wait_for = step.get("waitFor")
                    if wait_for and wait_for not in self.events:
                        raise TestFailure(f"Event '{wait_for}' was not emitted")
                    self.execute(actor, action, step.get("params", {}), step.get("timeoutSeconds", 30))
                    if step.get("emit"):
                        self.events.add(step["emit"])
                    item["status"] = "pass"
                except ProductFailure as error:
                    status = "product_failure"
                    item["status"] = status
                    item["evidence"] = self.failure_evidence(actor, number)
                    failure = {"step": number, "type": status, "message": str(error)}
                except (ContractError, TestFailure) as error:
                    status = "test_failure"
                    item["status"] = status
                    item["evidence"] = self.failure_evidence(actor, number)
                    failure = {"step": number, "type": status, "message": str(error)}
                except Exception as error:
                    status = "infra_failure"
                    item["status"] = status
                    item["evidence"] = self.failure_evidence(actor, number)
                    failure = {"step": number, "type": status, "message": f"{type(error).__name__}: {error}"}
                item["durationMs"] = round((time.perf_counter() - step_clock) * 1000)
                steps_result.append(item)
                if failure:
                    break
        finally:
            self.stop()
        result: dict[str, Any] = {
            "schemaVersion": SCHEMA_VERSION,
            "scenarioId": self.scenario["id"],
            "correlationId": self.correlation_id,
            "runner": "playwright",
            "status": status,
            "startedAtUtc": started,
            "finishedAtUtc": utc_now(),
            "durationMs": round((time.perf_counter() - start_clock) * 1000),
            "steps": steps_result,
            "events": sorted(self.events),
            "artifacts": {
                actor: {"trace": f"actors/{actor}/trace.zip"}
                for actor, session in self.sessions.items()
                if session["tracingStarted"]
            },
        }
        if failure:
            result["failure"] = failure
        return result


def command_validate(args: argparse.Namespace) -> int:
    scenario = read_json(Path(args.scenario))
    summary = validate_scenario(scenario)
    if args.output:
        write_json(Path(args.output), summary)
    print(json.dumps(summary, ensure_ascii=False))
    return 0


def command_run(args: argparse.Namespace) -> int:
    scenario = read_json(Path(args.scenario))
    validate_scenario(scenario)
    config = read_json(Path(args.config))
    validate_config(config, scenario)
    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    correlation_id = args.correlation_id or f"SCN-{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:8]}"
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", correlation_id):
        raise ContractError("correlation ID contains unsupported characters")
    cleaner: ClusterSessionCleaner | None = None
    cleanup_result: dict[str, Any] = {"status": "not_configured"}
    try:
        cleanup_config = config.get("clusterSessionCleanup", {})
        if isinstance(cleanup_config, dict) and cleanup_config.get("enabled") is True:
            cleaner = ClusterSessionCleaner(config, scenario)
            cleaner.start()
        result = PlaywrightRunner(scenario, config, output, correlation_id).run()
        if cleaner is not None:
            cleanup_result = cleaner.cleanup()
            cleaner = None
            if cleanup_result["status"] != "pass" and result["status"] == "pass":
                result["status"] = "infra_failure"
                result["failure"] = {
                    "step": 0,
                    "type": "infra_failure",
                    "message": "New target WebClient sessions could not be safely identified for cleanup",
                }
    except Exception as error:
        if cleaner is not None:
            try:
                cleanup_result = cleaner.cleanup()
            except Exception as cleanup_error:
                cleanup_result = {
                    "status": "fail",
                    "terminatedSessions": [],
                    "preservedNewSessions": [],
                    "ignoredNewSessions": [],
                    "message": str(cleanup_error),
                }
            cleaner = None
        result = {
            "schemaVersion": SCHEMA_VERSION,
            "scenarioId": scenario["id"],
            "correlationId": correlation_id,
            "runner": "playwright",
            "status": "infra_failure",
            "startedAtUtc": utc_now(),
            "finishedAtUtc": utc_now(),
            "durationMs": 0,
            "steps": [],
            "events": [],
            "artifacts": {},
            "failure": {"step": 0, "type": "infra_failure", "message": str(error)},
        }
    finally:
        if cleaner is not None:
            cleaner.stop()
    result["sessionCleanup"] = cleanup_result
    write_json(output / "result.json", result)
    print(json.dumps({"status": result["status"], "result": str(output / "result.json")}, ensure_ascii=False))
    return 0 if result["status"] == "pass" else 6


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="onec-scenario")
    commands = parser.add_subparsers(dest="command", required=True)
    validate = commands.add_parser("validate", help="validate ScenarioSpec without a browser")
    validate.add_argument("--scenario", required=True)
    validate.add_argument("--output")
    validate.set_defaults(handler=command_validate)
    run = commands.add_parser("run", help="execute ScenarioSpec through Playwright")
    run.add_argument("--scenario", required=True)
    run.add_argument("--config", required=True)
    run.add_argument("--output", required=True)
    run.add_argument("--correlation-id")
    run.set_defaults(handler=command_run)
    return parser


def main() -> int:
    try:
        arguments = build_parser().parse_args()
        return arguments.handler(arguments)
    except (ContractError, json.JSONDecodeError, OSError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
