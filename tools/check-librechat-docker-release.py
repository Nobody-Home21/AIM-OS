#!/usr/bin/env python3
"""Release check: start Docker LibreChat and verify scheduler, config version, MongoDB image and logs.

The check runs the real librechat_v63 Docker install action against an isolated
temporary project, fixture aim.env and dummy Ollama runtime. It removes its
containers, volumes, network and temporary files on a normal exit.
Exit codes: 0 pass, 1 check failed, 2 Docker/Compose environment error.
"""
from __future__ import annotations

import argparse
import json
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "core/aim-os-v05/py"
EXPECTED_SCHEDULER = "true"
OUTDATED_MARKER = "outdated config"


def verify_runtime_values(scheduler, config_version, expected_version, logs):
    failures = []
    if scheduler != EXPECTED_SCHEDULER:
        failures.append(
            "SCHEDULES_SINGLE_PROCESS is " + repr(scheduler) + ', expected "true"'
        )
    if config_version != expected_version:
        failures.append(
            "container config version "
            + repr(config_version)
            + " differs from CONFIG_VERSION "
            + repr(expected_version)
        )
    matches = [
        line.strip()
        for line in (logs or "").splitlines()
        if OUTDATED_MARKER in line.lower()
    ]
    if matches:
        failures.append("Outdated Config appears in logs: " + matches[0][:300])
    return failures


def verify_pinned_image(service, observed, expected, variable):
    failures = []
    if not isinstance(expected, str) or "@sha256:" not in expected:
        failures.append(variable + " is not digest-pinned: " + repr(expected))
    if observed != expected:
        failures.append(
            "container "
            + service
            + " image "
            + repr(observed)
            + " differs from "
            + variable
            + " "
            + repr(expected)
        )
    return failures


def free_port():
    with socket.socket() as sock:
        sock.bind(("", 0))
        return sock.getsockname()[1]


def _capture(libre, runner, *args):
    proc = runner(libre.command(*args), capture_output=True, text=True)
    ok = getattr(proc, "returncode", 1) == 0
    stdout = getattr(proc, "stdout", "") or ""
    error = (getattr(proc, "stderr", "") or "").strip() or (
        "docker compose " + args[0] + " failed"
    )
    return ok, stdout, error


def _read_scheduler(libre, runner):
    ok, stdout, error = _capture(
        libre, runner, "exec", "-T", "api", "printenv", "SCHEDULES_SINGLE_PROCESS"
    )
    return stdout.strip() if ok else "unreadable (" + error + ")"


def _read_config_version(libre, runner):
    ok, stdout, error = _capture(
        libre, runner, "exec", "-T", "api", "cat", "/app/librechat.yaml"
    )
    if not ok:
        return "unreadable (" + error + ")"
    try:
        parsed = json.loads(stdout)
        if not isinstance(parsed, dict):
            raise ValueError("top level is not an object")
        return parsed.get("version")
    except ValueError as exc:
        return "unreadable (" + str(exc) + ")"


def _read_service_image(libre, runner, service):
    ok, stdout, error = _capture(libre, runner, "ps", "-q", service)
    if not ok:
        return "unreadable (" + error + ")"
    container_id = stdout.strip().splitlines()
    if not container_id:
        return "unreadable (" + service + " container not found)"
    proc = runner(
        ["docker", "inspect", "--format", "{{.Config.Image}}", container_id[0]],
        capture_output=True,
        text=True,
    )
    if getattr(proc, "returncode", 1) != 0:
        detail = (getattr(proc, "stderr", "") or "").strip() or (
            "docker inspect failed"
        )
        return "unreadable (" + detail + ")"
    return (getattr(proc, "stdout", "") or "").strip()


def _isolate_compose(original, project):
    suffix = project.rsplit("-", 1)[-1]

    def isolated_compose():
        stack = original()
        stack["services"]["api"]["container_name"] = f"aimapp-librechat-rc-{suffix}"
        stack["services"]["mongodb"]["container_name"] = (
            f"aimapp-librechat-rc-{suffix}-mongodb"
        )
        return stack

    return isolated_compose


def run_release_check(libre, runtime_policy, *, runner=subprocess.run, port=None):
    failures = []
    port = port or free_port()
    project = "aim-librechat-rc-" + secrets.token_hex(4)
    with tempfile.TemporaryDirectory(prefix="aim-librechat-release-check-") as temporary:
        work = Path(temporary)
        for name, value in {
            "ROOT": work / "docker",
            "NATIVE_ROOT": work / "native",
            "AIM_ENV": work / "aim.env",
            "SYSTEMD_DIR": work / "systemd",
            "KEYRING_DIR": work / "keyrings",
            "APT_SOURCES": work / "apt-sources",
            "OS_RELEASE": work / "os-release",
            "PROJECT": project,
            "PORT": port,
        }.items():
            setattr(libre, name, value)
        libre.compose = _isolate_compose(libre.compose, project)
        runtime_policy.OLLAMA_ROOT = work / "ollama"
        runtime_policy.LLAMA_ROOT = work / "llama"
        runtime_policy.BIN_DIRS = (
            work / "bin",
            Path("/usr/local/bin"),
            Path("/usr/bin"),
            Path("/bin"),
        )
        runtime_policy.installed = lambda: {
            "llama_cpp": False,
            "ollama": True,
            "docker": True,
        }
        ollama = runtime_policy.OLLAMA_ROOT / "bin/ollama"
        ollama.parent.mkdir(parents=True, exist_ok=True)
        ollama.write_text("#!/bin/sh\nexit 0\n", encoding="utf8")
        ollama.chmod(0o755)
        libre.AIM_ENV.parent.mkdir(parents=True, exist_ok=True)
        libre.AIM_ENV.write_text(
            "AIM_INTERFACE_KEY=aim-release-check-fixture-key\n"
            "AIM_COORDINATOR_PORT=17800\n",
            encoding="utf8",
        )

        def stream(args):
            print("+ " + " ".join(args), flush=True)
            if getattr(runner(args, text=True), "returncode", 0) != 0:
                raise RuntimeError("Command failed: " + " ".join(args))

        result = None
        print(
            f"Starting Docker LibreChat release check: project={project} port={port} "
            f"image={libre.IMAGE} mongo_image={libre.MONGO_IMAGE} "
            f"expected_config={libre.CONFIG_VERSION}",
            flush=True,
        )
        try:
            try:
                result = libre.action("install", stream, method="docker")
            except Exception as exc:
                failures.append("Docker LibreChat install failed: " + str(exc))
            if result is not None:
                if not result.get("healthy"):
                    failures.append("LibreChat install did not report healthy")
                scheduler = _read_scheduler(libre, runner)
                config_version = _read_config_version(libre, runner)
                api_image = _read_service_image(libre, runner, "api")
                mongo_image = _read_service_image(libre, runner, "mongodb")
                logs_ok, logs, logs_error = _capture(
                    libre, runner, "logs", "--no-color"
                )
                if not logs_ok:
                    failures.append("could not read container logs: " + logs_error)
                failures.extend(
                    verify_runtime_values(
                        scheduler, config_version, libre.CONFIG_VERSION, logs
                    )
                )
                failures.extend(
                    verify_pinned_image("api", api_image, libre.IMAGE, "IMAGE")
                )
                failures.extend(
                    verify_pinned_image(
                        "mongodb", mongo_image, libre.MONGO_IMAGE, "MONGO_IMAGE"
                    )
                )
        finally:
            if (Path(libre.ROOT) / "compose.json").is_file():
                try:
                    cleanup = runner(
                        libre.command("down", "-v", "--remove-orphans"),
                        capture_output=True,
                        text=True,
                    )
                    if getattr(cleanup, "returncode", 0) != 0:
                        failures.append(
                            "could not remove release-check stack: "
                            + (
                                (getattr(cleanup, "stderr", "") or "").strip()
                                or "docker compose down failed"
                            )
                        )
                except Exception as exc:
                    failures.append("could not remove release-check stack: " + str(exc))
    return failures


def load_modules():
    if str(CORE) not in sys.path:
        sys.path.insert(0, str(CORE))
    import librechat_v63 as libre
    import runtime_policy_v62 as runtime_policy

    return libre, runtime_policy


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Start Docker LibreChat and verify scheduler, config version, MongoDB image and logs."
    )
    parser.parse_args(argv)
    if not shutil.which("docker"):
        print("ERROR: docker command not found", file=sys.stderr)
        return 2
    for command, message in (
        (["docker", "info"], "Docker daemon is not reachable"),
        (["docker", "compose", "version"], "Docker Compose v2 is not available"),
    ):
        try:
            proc = subprocess.run(command, capture_output=True, text=True, check=False)
        except OSError as exc:
            print("ERROR: " + message + ": " + str(exc), file=sys.stderr)
            return 2
        if proc.returncode:
            detail = (proc.stderr or proc.stdout or "").strip().splitlines()
            print(
                "ERROR: "
                + message
                + ((": " + detail[0][:300]) if detail else ""),
                file=sys.stderr,
            )
            return 2
    libre, runtime_policy = load_modules()
    try:
        failures = run_release_check(libre, runtime_policy)
    except Exception as exc:
        print("FAIL: release check error: " + str(exc), file=sys.stderr)
        return 1
    if failures:
        for failure in failures:
            print("FAIL: " + failure, file=sys.stderr)
        return 1
    print(
        f"PASS: Docker LibreChat scheduler, config version {libre.CONFIG_VERSION}, MongoDB image and logs are valid."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
