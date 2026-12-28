from __future__ import annotations

import importlib.util
import json
import subprocess
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "librechat_docker_release_check",
    ROOT / "tools/check-librechat-docker-release.py",
)
RELEASE_CHECK = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RELEASE_CHECK)
EXPECTED_VERSION = "1.3.20"
EXPECTED_IMAGE = (
    "registry.librechat.ai/librechat-ai/librechat:v0.9.0-rc1@sha256:" + "a" * 64
)
EXPECTED_MONGO_IMAGE = "mongo:8.0.20@sha256:" + "b" * 64


def fake_libre(tmp_path, observed):
    libre = types.SimpleNamespace(
        ROOT=tmp_path / "docker",
        NATIVE_ROOT=tmp_path / "native",
        AIM_ENV=tmp_path / "aim.env",
        SYSTEMD_DIR=tmp_path / "systemd",
        KEYRING_DIR=tmp_path / "keyrings",
        APT_SOURCES=tmp_path / "apt-sources",
        OS_RELEASE=tmp_path / "os-release",
        IMAGE=EXPECTED_IMAGE,
        MONGO_IMAGE=EXPECTED_MONGO_IMAGE,
        CONFIG_VERSION=EXPECTED_VERSION,
        PROJECT="aim-librechat",
        PORT=3080,
        compose=lambda: {
            "services": {
                "api": {"container_name": "aimapp-librechat"},
                "mongodb": {"container_name": "aimapp-librechat-mongodb"},
            }
        },
        command=lambda *args: ["docker", "compose", *args],
    )

    def install(verb, run, method="docker"):
        assert verb == "install"
        assert method == "docker"
        observed["compose"] = libre.compose()
        observed["project"] = libre.PROJECT
        observed["port"] = libre.PORT
        observed["aim_env"] = libre.AIM_ENV.read_text()
        libre.ROOT.mkdir(parents=True, exist_ok=True)
        (libre.ROOT / "compose.json").write_text("{}")
        return {
            "installed": True,
            "running": True,
            "healthy": True,
            "method": "docker",
            "port": libre.PORT,
            "data_preserved": True,
        }

    libre.action = install
    return libre


def fake_runtime(tmp_path):
    return types.SimpleNamespace(
        OLLAMA_ROOT=tmp_path / "ollama",
        LLAMA_ROOT=tmp_path / "llama",
        BIN_DIRS=(tmp_path / "bin",),
        installed=lambda: {"llama_cpp": False, "ollama": True, "docker": True},
    )


def make_runner(
    *,
    scheduler="true",
    config_version=EXPECTED_VERSION,
    logs="",
    cleanup_code=0,
    mongo_image=EXPECTED_MONGO_IMAGE,
    api_image=EXPECTED_IMAGE,
):
    calls = []

    def runner(args, **kwargs):
        calls.append(list(args))
        if args[:2] == ["docker", "inspect"]:
            container_id = args[-1]
            image = api_image if container_id.startswith("api-") else mongo_image
            return subprocess.CompletedProcess(args, 0, stdout=image + "\n", stderr="")
        if "ps" in args and "-q" in args:
            service = args[args.index("-q") + 1]
            return subprocess.CompletedProcess(
                args, 0, stdout=service + "-container-id\n", stderr=""
            )
        if "printenv" in args:
            return subprocess.CompletedProcess(
                args, 0, stdout=scheduler + "\n", stderr=""
            )
        if "cat" in args:
            return subprocess.CompletedProcess(
                args,
                0,
                stdout=json.dumps(
                    {"version": config_version, "endpoints": {"custom": []}}
                ),
                stderr="",
            )
        if "logs" in args:
            return subprocess.CompletedProcess(args, 0, stdout=logs, stderr="")
        if "down" in args:
            return subprocess.CompletedProcess(
                args, cleanup_code, stdout="", stderr="cleanup failed"
            )
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    return runner, calls


def run_check(tmp_path, runner):
    observed = {}
    libre = fake_libre(tmp_path, observed)
    runtime = fake_runtime(tmp_path)
    failures = RELEASE_CHECK.run_release_check(
        libre,
        runtime,
        runner=runner,
        port=18080,
    )
    observed["bin_dirs"] = runtime.BIN_DIRS
    return failures, observed


def test_release_check_passes_and_uses_isolated_stack(tmp_path):
    runner, calls = make_runner(
        logs="Connected to MongoDB\nServer listening on all interfaces at port 3080\n"
    )
    failures, observed = run_check(tmp_path, runner)
    assert failures == []
    suffix = observed["project"].rsplit("-", 1)[-1]
    assert observed["project"].startswith("aim-librechat-rc-")
    assert len(suffix) == 8
    assert observed["port"] == 18080
    assert observed["aim_env"].startswith("AIM_INTERFACE_KEY=")
    assert all(isinstance(path, Path) for path in observed["bin_dirs"])
    assert Path("/usr/bin") in observed["bin_dirs"]
    assert (
        observed["compose"]["services"]["api"]["container_name"]
        == "aimapp-librechat-rc-" + suffix
    )
    assert (
        observed["compose"]["services"]["mongodb"]["container_name"]
        == "aimapp-librechat-rc-" + suffix + "-mongodb"
    )
    assert any("down" in call and "--remove-orphans" in call for call in calls)
    assert any(call[:2] == ["docker", "inspect"] for call in calls)


def test_release_check_fails_when_scheduler_is_not_true(tmp_path):
    runner, calls = make_runner(scheduler="false")
    failures, _ = run_check(tmp_path, runner)
    assert any(
        "SCHEDULES_SINGLE_PROCESS" in failure and "false" in failure
        for failure in failures
    )
    assert any("down" in call for call in calls)


def test_release_check_fails_when_config_version_differs(tmp_path):
    runner, _ = make_runner(config_version="1.3.19")
    failures, _ = run_check(tmp_path, runner)
    assert any(
        "config version" in failure
        and "1.3.19" in failure
        and EXPECTED_VERSION in failure
        for failure in failures
    )


def test_release_check_fails_when_outdated_config_appears_in_logs(tmp_path):
    runner, _ = make_runner(
        logs="Connected to MongoDB\n2026-12-28 warn: Outdated Config version: 1.3.20\n"
    )
    failures, _ = run_check(tmp_path, runner)
    assert any(
        "Outdated Config" in failure and "Connected to MongoDB" not in failure
        for failure in failures
    )


def test_release_check_reports_all_failures_and_still_removes_stack(tmp_path):
    runner, calls = make_runner(
        scheduler="TRUE",
        config_version="1.3.19",
        logs="outdated config version: 1.3.21\n",
    )
    failures, _ = run_check(tmp_path, runner)
    assert any("SCHEDULES_SINGLE_PROCESS" in failure for failure in failures)
    assert any("config version" in failure for failure in failures)
    assert any("Outdated Config" in failure for failure in failures)
    assert any("down" in call for call in calls)


def test_release_check_fails_when_mongodb_image_differs(tmp_path):
    runner, calls = make_runner(mongo_image="mongo:8.0.20")
    failures, _ = run_check(tmp_path, runner)
    assert any(
        "mongodb image" in failure
        and "MONGO_IMAGE" in failure
        and "mongo:8.0.20" in failure
        and EXPECTED_MONGO_IMAGE in failure
        for failure in failures
    )
    assert any("down" in call for call in calls)


def test_release_check_fails_when_api_image_differs(tmp_path):
    runner, calls = make_runner(
        api_image="registry.librechat.ai/librechat-ai/librechat:latest"
    )
    failures, _ = run_check(tmp_path, runner)
    assert any(
        "container api image" in failure and "differs from IMAGE" in failure
        for failure in failures
    )
    assert any("down" in call for call in calls)


def test_release_check_fails_when_mongo_pin_is_not_digest_pinned(tmp_path):
    observed = {}
    libre = fake_libre(tmp_path, observed)
    libre.MONGO_IMAGE = "mongo:8.0.20"
    runner, calls = make_runner(mongo_image="mongo:8.0.20")
    failures = RELEASE_CHECK.run_release_check(
        libre, fake_runtime(tmp_path), runner=runner, port=18080
    )
    assert any("MONGO_IMAGE is not digest-pinned" in failure for failure in failures)
    assert any("down" in call for call in calls)


def test_main_returns_failure_exit_code_when_checks_fail(monkeypatch):
    monkeypatch.setattr(RELEASE_CHECK.shutil, "which", lambda name: "/usr/bin/docker")
    monkeypatch.setattr(
        RELEASE_CHECK.subprocess,
        "run",
        lambda args, **kwargs: subprocess.CompletedProcess(
            args, 0, stdout="", stderr=""
        ),
    )
    monkeypatch.setattr(
        RELEASE_CHECK,
        "load_modules",
        lambda: (
            types.SimpleNamespace(
                CONFIG_VERSION=EXPECTED_VERSION, MONGO_IMAGE=EXPECTED_MONGO_IMAGE
            ),
            types.SimpleNamespace(),
        ),
    )
    monkeypatch.setattr(
        RELEASE_CHECK,
        "run_release_check",
        lambda libre, runtime: ["SCHEDULES_SINGLE_PROCESS is 'false', expected true"],
    )
    assert RELEASE_CHECK.main([]) == 1


def test_main_returns_environment_error_without_docker(monkeypatch):
    monkeypatch.setattr(RELEASE_CHECK.shutil, "which", lambda name: None)
    assert RELEASE_CHECK.main([]) == 2


def test_release_check_reports_install_failure_and_cleans_existing_stack(tmp_path):
    observed = {}
    libre = fake_libre(tmp_path, observed)
    runtime = fake_runtime(tmp_path)

    def fail_install(verb, run, method="docker"):
        libre.ROOT.mkdir(parents=True, exist_ok=True)
        (libre.ROOT / "compose.json").write_text("{}")
        raise RuntimeError("pull failed")

    libre.action = fail_install
    runner, calls = make_runner()
    failures = RELEASE_CHECK.run_release_check(
        libre, runtime, runner=runner, port=18080
    )
    assert any(
        "Docker LibreChat install failed" in failure and "pull failed" in failure
        for failure in failures
    )
    assert any("down" in call for call in calls)


def test_release_check_reports_cleanup_failure(tmp_path):
    runner, _ = make_runner(cleanup_code=1)
    failures, _ = run_check(tmp_path, runner)
    assert any(
        "could not remove release-check stack" in failure
        and "cleanup failed" in failure
        for failure in failures
    )
