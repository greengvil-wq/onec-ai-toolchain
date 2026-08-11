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
import unicodedata
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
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
        password_optional = actor_config.get("passwordOptional", False)
        if not isinstance(password_optional, bool):
            raise ContractError(f"actors.{actor}.passwordOptional must be boolean")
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
            terminate_anonymous = cleanup.get(
                "terminateAnonymousNewWebSessions", False
            )
            if not isinstance(terminate_anonymous, bool):
                raise ContractError(
                    "clusterSessionCleanup.terminateAnonymousNewWebSessions must be boolean"
                )
            terminate_unique = cleanup.get(
                "terminateUniqueNewTargetWebSession", False
            )
            if not isinstance(terminate_unique, bool):
                raise ContractError(
                    "clusterSessionCleanup.terminateUniqueNewTargetWebSession must be boolean"
                )
    standalone = value.get("isolatedStandaloneServer")
    if standalone is not None:
        if not isinstance(standalone, dict):
            raise ContractError("isolatedStandaloneServer must be an object")
        if standalone.get("enabled") is True:
            for field in (
                "ibsrvExecutableEnv",
                "ibcmdExecutableEnv",
                "databasePathEnv",
                "httpPort",
            ):
                if field == "httpPort":
                    port = standalone.get(field)
                    if not isinstance(port, int) or not 1024 <= port <= 65535:
                        raise ContractError(
                            "isolatedStandaloneServer.httpPort must be an integer from 1024 to 65535"
                        )
                else:
                    require_string(
                        standalone.get(field), f"isolatedStandaloneServer.{field}"
                    )
            if isinstance(cleanup, dict) and cleanup.get("enabled") is True:
                raise ContractError(
                    "clusterSessionCleanup and isolatedStandaloneServer cannot both be enabled"
                )
            expected = f"http://localhost:{standalone['httpPort']}"
            if not value["baseUrl"].rstrip("/").startswith(expected):
                raise ContractError(
                    "baseUrl must use localhost and isolatedStandaloneServer.httpPort"
                )
    registration = value.get("serverRegistrationLog")
    if registration is not None:
        if not isinstance(registration, dict):
            raise ContractError("serverRegistrationLog must be an object")
        if registration.get("enabled") is True:
            for field in ("ibcmdExecutableEnv", "eventLogPathEnv"):
                require_string(
                    registration.get(field), f"serverRegistrationLog.{field}"
                )
            patterns = registration.get(
                "blockingEventPatterns", ["AuthenticationError"]
            )
            if not isinstance(patterns, list) or any(
                not isinstance(item, str) or not item for item in patterns
            ):
                raise ContractError(
                    "serverRegistrationLog.blockingEventPatterns must be an array of strings"
                )
            if isinstance(standalone, dict) and standalone.get("enabled") is True:
                raise ContractError(
                    "serverRegistrationLog is unnecessary with isolatedStandaloneServer"
                )
    technological = value.get("serverTechnologicalLog")
    if technological is not None:
        if not isinstance(technological, dict):
            raise ContractError("serverTechnologicalLog must be an object")
        if technological.get("enabled") is True:
            for field in ("configPathEnv", "infobase"):
                require_string(
                    technological.get(field), f"serverTechnologicalLog.{field}"
                )
            reload_seconds = technological.get("reloadSeconds", 65)
            if not isinstance(reload_seconds, (int, float)) or not 0 <= reload_seconds <= 120:
                raise ContractError(
                    "serverTechnologicalLog.reloadSeconds must be from 0 to 120"
                )
            ignored_patterns = technological.get("ignoredEventPatterns", [])
            if not isinstance(ignored_patterns, list) or any(
                not isinstance(item, str) or not item for item in ignored_patterns
            ):
                raise ContractError(
                    "serverTechnologicalLog.ignoredEventPatterns must be an array of strings"
                )
            if isinstance(standalone, dict) and standalone.get("enabled") is True:
                raise ContractError(
                    "serverTechnologicalLog is unnecessary with isolatedStandaloneServer"
                )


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


def summarize_registration_events(
    events: Any, blocking_patterns: list[str] | None = None
) -> dict[str, int | str]:
    if not isinstance(events, list):
        raise TestFailure("Exported registration log has no EventLog array")
    levels = [str(item.get("Level", "")) for item in events if isinstance(item, dict)]
    errors = sum(level.casefold() == "error" for level in levels)
    warnings = sum(level.casefold() == "warning" for level in levels)
    patterns = blocking_patterns if blocking_patterns is not None else ["AuthenticationError"]
    successful_authentications = {
        (str(item.get("Connection", "")), str(item.get("Session", "")))
        for item in events
        if isinstance(item, dict)
        and str(item.get("Event", "")).casefold().endswith("authentication")
    }
    blocking = sum(
        any(
            pattern.casefold() in str(item.get("Event", "")).casefold()
            and not (
                pattern.casefold() == "authenticationerror"
                and (
                    str(item.get("Connection", "")),
                    str(item.get("Session", "")),
                )
                in successful_authentications
            )
            for pattern in patterns
        )
        for item in events
        if isinstance(item, dict)
    )
    return {
        "gate": "fail" if errors or blocking else "pass",
        "events": len(events),
        "warnings": warnings,
        "errors": errors,
        "blockingEvents": blocking,
    }


class ClusterSessionCleaner:
    def __init__(self, config: dict[str, Any], scenario: dict[str, Any]) -> None:
        self.config = config
        self.scenario = scenario
        self.process: subprocess.Popen[bytes] | None = None
        self.cluster = ""
        self.infobase = ""
        self.before: set[str] = set()
        self.actor_users = {
            self.normalize_user(
                os.environ.get(config["actors"][actor]["usernameEnv"], "")
            )
            for actor in scenario["actors"]
            if actor in config.get("actors", {})
        }
        self.actor_users.discard("")

    @staticmethod
    def normalize_user(value: str) -> str:
        return unicodedata.normalize("NFKC", value).strip().casefold()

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
            sessions = self.sessions()
            new_target_web_sessions = [
                session
                for session in sessions
                if session.get("session", "")
                and session.get("session", "") not in self.before
                and session.get("infobase") == self.infobase
                and session.get("app-id") == "WebClient"
            ]
            terminate_unique = (
                self.settings.get("terminateUniqueNewTargetWebSession", False) is True
                and len(new_target_web_sessions) == 1
            )
            for session in sessions:
                session_id = session.get("session", "")
                is_new = session_id and session_id not in self.before
                is_target_web_session = (
                    is_new
                    and session.get("infobase") == self.infobase
                    and session.get("app-id") == "WebClient"
                )
                belongs_to_run = (
                    is_target_web_session
                    and (
                        self.normalize_user(session.get("user-name", ""))
                        in self.actor_users
                        or (
                            not session.get("user-name")
                            and self.settings.get(
                                "terminateAnonymousNewWebSessions", False
                            )
                            is True
                        )
                        or terminate_unique
                    )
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


class IsolatedStandaloneServer:
    """Owns one standalone server process and its isolated journal configuration."""

    DEFAULT_TECH_EVENTS = ("EXCP", "QERR", "CONN", "CALL")

    def __init__(
        self, config: dict[str, Any], output: Path, correlation_id: str
    ) -> None:
        self.config = config
        self.output = output
        self.correlation_id = correlation_id
        self.process: subprocess.Popen[bytes] | None = None
        self.stdout_stream: Any = None
        self.stderr_stream: Any = None
        self.runtime = output / "isolated-server" / correlation_id
        self.journals = output / "journals"
        self.tech_log = self.journals / "technological"
        self.registration_log = self.journals / "registration.json"

    @property
    def settings(self) -> dict[str, Any]:
        return self.config["isolatedStandaloneServer"]

    def env_path(self, field: str, *, directory: bool = False) -> Path:
        env_name = self.settings[field]
        value = os.environ.get(env_name)
        path = Path(value).resolve() if value else None
        valid = path and (path.is_dir() if directory else path.is_file())
        if not valid:
            kind = "directory" if directory else "file"
            raise TestFailure(
                f"{field} environment variable does not reference a {kind}"
            )
        return path

    def write_logcfg(self, local_app_data: Path) -> Path:
        config_dir = local_app_data / "1C" / "1cv8" / "conf"
        config_dir.mkdir(parents=True, exist_ok=False)
        self.tech_log.mkdir(parents=True, exist_ok=False)
        root = ET.Element("config", xmlns="http://v8.1c.ru/v8/tech-log")
        log = ET.SubElement(
            root,
            "log",
            location=str(self.tech_log),
            history="1",
            placement="folders",
        )
        for event_name in self.DEFAULT_TECH_EVENTS:
            event = ET.SubElement(log, "event")
            ET.SubElement(event, "eq", property="name", value=event_name)
        path = config_dir / "logcfg.xml"
        ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)
        return path

    def start(self) -> None:
        if self.runtime.exists():
            raise TestFailure(f"Isolated server runtime already exists: {self.runtime}")
        self.runtime.mkdir(parents=True)
        self.journals.mkdir(parents=True, exist_ok=True)
        local_app_data = self.runtime / "local-app-data"
        logcfg = self.write_logcfg(local_app_data)
        data = self.runtime / "server-data"
        data.mkdir()
        stdout_path = self.runtime / "server-stdout.log"
        stderr_path = self.runtime / "server-stderr.log"
        self.stdout_stream = stdout_path.open("wb")
        self.stderr_stream = stderr_path.open("wb")
        child_environment = os.environ.copy()
        child_environment["LOCALAPPDATA"] = str(local_app_data)
        arguments = [
            str(self.env_path("ibsrvExecutableEnv")),
            f"--data={data}",
            f"--db-path={self.env_path('databasePathEnv', directory=True)}",
            "--http-address=localhost",
            f"--http-port={self.settings['httpPort']}",
            "--http-base=/",
            "--disable-direct-gate",
            "--disable-ssh-gate",
            "--schedule-jobs=deny",
        ]
        self.process = subprocess.Popen(
            arguments,
            stdout=self.stdout_stream,
            stderr=self.stderr_stream,
            env=child_environment,
        )
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise TestFailure(
                    f"Standalone server exited with code {self.process.returncode}; "
                    f"see {stderr_path}"
                )
            try:
                urllib.request.urlopen(self.config["baseUrl"], timeout=1).close()
                return
            except urllib.error.HTTPError:
                return
            except (urllib.error.URLError, TimeoutError):
                time.sleep(0.25)
        raise TestFailure(
            f"Standalone server did not become ready; log configuration: {logcfg}"
        )

    def export_registration_log(self) -> dict[str, Any]:
        if self.process is None or self.process.poll() is not None:
            return {"status": "fail", "message": "Standalone server is not running"}
        command = [
            str(self.env_path("ibcmdExecutableEnv")),
            f"--pid={self.process.pid}",
            "eventlog",
            "export",
            "--format=json",
            f"--out={self.registration_log}",
        ]
        completed = subprocess.run(command, capture_output=True, timeout=60)
        if completed.returncode != 0:
            message = completed.stderr.decode("utf-8", errors="replace").strip()
            return {"status": "fail", "message": message or "ibcmd eventlog export failed"}
        return {
            "status": "pass",
            "path": str(self.registration_log.relative_to(self.output)).replace("\\", "/"),
            "bytes": self.registration_log.stat().st_size if self.registration_log.exists() else 0,
        }

    def summarize_technological_log(self) -> dict[str, Any]:
        files = sorted(self.tech_log.rglob("*.log")) if self.tech_log.exists() else []
        lines = 0
        error_events = 0
        for path in files:
            for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
                lines += 1
                upper = line.upper()
                if ",EXCP," in upper or ",QERR," in upper or "LEVEL=ERROR" in upper:
                    error_events += 1
        return {
            "status": "pass" if files else "fail",
            "path": str(self.tech_log.relative_to(self.output)).replace("\\", "/"),
            "files": len(files),
            "events": lines,
            "errorEvents": error_events,
        }

    def stop_and_collect(self) -> dict[str, Any]:
        registration = self.export_registration_log()
        self.stop()
        technological = self.summarize_technological_log()
        return {
            "status": (
                "pass"
                if registration.get("status") == "pass"
                and technological.get("status") == "pass"
                else "fail"
            ),
            "mode": "isolated-standalone-server",
            "registrationLog": registration,
            "technologicalLog": technological,
        }

    def stop(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=10)
        for stream in (self.stdout_stream, self.stderr_stream):
            if stream is not None and not stream.closed:
                stream.close()


class ServerRegistrationLog:
    """Exports the target server infobase event log for the exact scenario interval."""

    def __init__(self, config: dict[str, Any], output: Path) -> None:
        self.config = config
        self.output = output
        self.started_at = datetime.now()

    @property
    def settings(self) -> dict[str, Any]:
        return self.config["serverRegistrationLog"]

    def env_path(self, field: str, *, directory: bool = False) -> Path:
        env_name = self.settings[field]
        value = os.environ.get(env_name)
        path = Path(value).resolve() if value else None
        valid = path and (path.is_dir() if directory else path.is_file())
        if not valid:
            kind = "directory" if directory else "file"
            raise TestFailure(
                f"{field} environment variable does not reference a {kind}"
            )
        return path

    def collect(self) -> dict[str, Any]:
        output_path = self.output / "journals" / "registration.json"
        output_path.parent.mkdir(parents=True, exist_ok=True)
        finished_at = datetime.now()
        command = [
            str(self.env_path("ibcmdExecutableEnv")),
            "eventlog",
            "export",
            "--format=json",
            f"--from={self.started_at:%Y-%m-%dT%H:%M:%S}",
            f"--to={finished_at:%Y-%m-%dT%H:%M:%S}",
            f"--out={output_path}",
            str(self.env_path("eventLogPathEnv", directory=True)),
        ]
        completed = subprocess.run(command, capture_output=True, timeout=60)
        if completed.returncode != 0:
            message = completed.stderr.decode("utf-8", errors="replace").strip()
            return {
                "status": "fail",
                "gate": "unknown",
                "message": message or "ibcmd eventlog export failed",
            }
        payload = read_json(output_path)
        patterns = self.settings.get("blockingEventPatterns")
        summary = summarize_registration_events(payload.get("EventLog", []), patterns)
        return {
            "status": "pass",
            "path": str(output_path.relative_to(self.output)).replace("\\", "/"),
            "from": self.started_at.isoformat(),
            "to": finished_at.isoformat(),
            **summary,
        }


class ServerTechnologicalLog:
    """Temporarily installs a database-filtered server logcfg and restores it exactly."""

    DEFAULT_EVENTS = ("EXCP", "QERR", "CONN", "CALL")

    def __init__(
        self, config: dict[str, Any], output: Path, correlation_id: str
    ) -> None:
        self.config = config
        self.output = output
        self.correlation_id = correlation_id
        self.path: Path | None = None
        self.original: bytes | None = None
        self.installed: bytes | None = None
        self.tech_log = output / "journals" / "technological"

    @property
    def settings(self) -> dict[str, Any]:
        return self.config["serverTechnologicalLog"]

    def config_path(self) -> Path:
        env_name = self.settings["configPathEnv"]
        value = os.environ.get(env_name)
        if not value:
            raise TestFailure("configPathEnv environment variable is not set")
        path = Path(value).resolve()
        if path.name.casefold() != "logcfg.xml":
            raise TestFailure("serverTechnologicalLog config path must end with logcfg.xml")
        if not path.parent.is_dir():
            raise TestFailure("serverTechnologicalLog config parent directory does not exist")
        return path

    def build_config(self) -> bytes:
        root = ET.Element("config", xmlns="http://v8.1c.ru/v8/tech-log")
        log = ET.SubElement(
            root,
            "log",
            location=str(self.tech_log),
            history="1",
            placement="folders",
        )
        infobase = self.settings["infobase"]
        for event_name in self.DEFAULT_EVENTS:
            event = ET.SubElement(log, "event")
            ET.SubElement(event, "eq", property="name", value=event_name)
            ET.SubElement(event, "eq", property="p:processName", value=infobase)
        ET.SubElement(log, "property", name="all")
        return ET.tostring(root, encoding="utf-8", xml_declaration=True)

    @staticmethod
    def replace_file(path: Path, content: bytes | None) -> None:
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        if content is None:
            path.unlink(missing_ok=True)
            return
        temporary.write_bytes(content)
        os.replace(temporary, path)

    def start(self) -> None:
        self.path = self.config_path()
        self.original = self.path.read_bytes() if self.path.exists() else None
        backup = self.output / "journals" / "logcfg.backup.xml"
        backup.parent.mkdir(parents=True, exist_ok=True)
        if self.original is not None:
            backup.write_bytes(self.original)
        self.tech_log.mkdir(parents=True, exist_ok=False)
        self.installed = self.build_config()
        self.replace_file(self.path, self.installed)
        time.sleep(float(self.settings.get("reloadSeconds", 65)))

    def summarize(self) -> dict[str, Any]:
        files = sorted(self.tech_log.rglob("*.log")) if self.tech_log.exists() else []
        events = 0
        warnings = 0
        exceptions = 0
        query_errors = 0
        ignored = 0
        blocking = 0
        ignored_patterns = [
            item.casefold() for item in self.settings.get("ignoredEventPatterns", [])
        ]
        for path in files:
            records: list[str] = []
            current: list[str] = []
            for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
                if re.match(r"^\d{2}:\d{2}\.\d+-\d+,", line):
                    if current:
                        records.append("\n".join(current))
                    current = [line]
                elif current:
                    current.append(line)
            if current:
                records.append("\n".join(current))
            for record in records:
                events += 1
                upper = record.upper()
                folded = record.casefold()
                is_warning = "LEVEL=WARNING" in upper
                is_exception = ",EXCP," in upper
                is_query_error = ",QERR," in upper
                is_error = "LEVEL=ERROR" in upper
                warnings += int(is_warning)
                exceptions += int(is_exception)
                query_errors += int(is_query_error)
                is_candidate = is_exception or is_query_error or is_error
                is_ignored = is_candidate and any(
                    pattern in folded for pattern in ignored_patterns
                )
                ignored += int(is_ignored)
                blocking += int(is_candidate and not is_ignored)
        return {
            "status": "pass" if files else "fail",
            "gate": "fail" if blocking else "pass",
            "path": str(self.tech_log.relative_to(self.output)).replace("\\", "/"),
            "files": len(files),
            "events": events,
            "warnings": warnings,
            "exceptions": exceptions,
            "queryErrors": query_errors,
            "ignoredEvents": ignored,
            "blockingEvents": blocking,
            "errors": blocking,
        }

    def stop_and_collect(self) -> dict[str, Any]:
        summary = self.summarize()
        self.restore()
        return summary

    def restore(self) -> None:
        if self.path is None or self.installed is None:
            return
        current = self.path.read_bytes() if self.path.exists() else None
        if current != self.installed:
            raise TestFailure(
                "logcfg.xml changed outside the scenario; refusing to overwrite it"
            )
        self.replace_file(self.path, self.original)
        time.sleep(float(self.settings.get("reloadSeconds", 65)))
        self.path = None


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
            if field == "passwordEnv" and self.actor_config(actor).get(
                "passwordOptional"
            ) is True:
                return ""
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
    standalone_server: IsolatedStandaloneServer | None = None
    registration_log: ServerRegistrationLog | None = None
    technological_log: ServerTechnologicalLog | None = None
    cleanup_result: dict[str, Any] = {"status": "not_configured"}
    journal_result: dict[str, Any] = {"status": "not_configured"}
    try:
        standalone_config = config.get("isolatedStandaloneServer", {})
        if (
            isinstance(standalone_config, dict)
            and standalone_config.get("enabled") is True
        ):
            standalone_server = IsolatedStandaloneServer(
                config, output, correlation_id
            )
            standalone_server.start()
        technological_config = config.get("serverTechnologicalLog", {})
        if (
            isinstance(technological_config, dict)
            and technological_config.get("enabled") is True
        ):
            technological_log = ServerTechnologicalLog(
                config, output, correlation_id
            )
            technological_log.start()
        cleanup_config = config.get("clusterSessionCleanup", {})
        if isinstance(cleanup_config, dict) and cleanup_config.get("enabled") is True:
            cleaner = ClusterSessionCleaner(config, scenario)
            cleaner.start()
        registration_config = config.get("serverRegistrationLog", {})
        if (
            isinstance(registration_config, dict)
            and registration_config.get("enabled") is True
        ):
            registration_log = ServerRegistrationLog(config, output)
        result = PlaywrightRunner(scenario, config, output, correlation_id).run()
        if standalone_server is not None:
            journal_result = standalone_server.stop_and_collect()
            standalone_server = None
            if journal_result["status"] != "pass" and result["status"] == "pass":
                result["status"] = "infra_failure"
                result["failure"] = {
                    "step": 0,
                    "type": "infra_failure",
                    "message": "Required isolated registration or technological log evidence is missing",
                }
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
        if registration_log is not None:
            registration_result = registration_log.collect()
            journal_result = {
                "status": registration_result["status"],
                "mode": "server-infobase",
                "registrationLog": registration_result,
                "technologicalLog": {"status": "not_configured"},
            }
            registration_log = None
            if registration_result["status"] != "pass" and result["status"] == "pass":
                result["status"] = "infra_failure"
                result["failure"] = {
                    "step": 0,
                    "type": "infra_failure",
                    "message": "Registration log evidence could not be collected",
                }
            elif registration_result.get("gate") == "fail" and result["status"] == "pass":
                result["status"] = "product_failure"
                result["failure"] = {
                    "step": 0,
                    "type": "product_failure",
                    "message": "Registration log contains Error events for the scenario interval",
                }
        if technological_log is not None:
            technological_result = technological_log.stop_and_collect()
            technological_log = None
            if journal_result.get("mode") != "server-infobase":
                journal_result = {
                    "status": technological_result["status"],
                    "mode": "server-infobase",
                    "registrationLog": {"status": "not_configured"},
                    "technologicalLog": technological_result,
                }
            else:
                journal_result["technologicalLog"] = technological_result
                if technological_result["status"] != "pass":
                    journal_result["status"] = "fail"
            if technological_result["status"] != "pass" and result["status"] == "pass":
                result["status"] = "infra_failure"
                result["failure"] = {
                    "step": 0,
                    "type": "infra_failure",
                    "message": "Technological log evidence could not be collected",
                }
            elif technological_result.get("gate") == "fail" and result["status"] == "pass":
                result["status"] = "product_failure"
                result["failure"] = {
                    "step": 0,
                    "type": "product_failure",
                    "message": "Technological log contains exception or query error events",
                }
    except Exception as error:
        if standalone_server is not None:
            try:
                journal_result = standalone_server.stop_and_collect()
            except Exception as journal_error:
                journal_result = {
                    "status": "fail",
                    "mode": "isolated-standalone-server",
                    "message": str(journal_error),
                }
            standalone_server = None
        if registration_log is not None:
            try:
                registration_result = registration_log.collect()
                journal_result = {
                    "status": registration_result["status"],
                    "mode": "server-infobase",
                    "registrationLog": registration_result,
                    "technologicalLog": {"status": "not_configured"},
                }
            except Exception as journal_error:
                journal_result = {
                    "status": "fail",
                    "mode": "server-infobase",
                    "message": str(journal_error),
                }
            registration_log = None
        if technological_log is not None:
            try:
                technological_result = technological_log.stop_and_collect()
                journal_result = {
                    "status": technological_result["status"],
                    "mode": "server-infobase",
                    "registrationLog": journal_result.get(
                        "registrationLog", {"status": "not_configured"}
                    ),
                    "technologicalLog": technological_result,
                }
            except Exception as journal_error:
                journal_result = {
                    "status": "fail",
                    "mode": "server-infobase",
                    "message": str(journal_error),
                }
            technological_log = None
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
        if technological_log is not None:
            technological_log.restore()
        if standalone_server is not None:
            standalone_server.stop()
        if cleaner is not None:
            cleaner.stop()
    result["sessionCleanup"] = cleanup_result
    result["journalEvidence"] = journal_result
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
