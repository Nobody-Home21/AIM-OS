#!/usr/bin/env python3
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CHECK = ROOT / "check-aim-installer-prereqs.py"


def run(info, manifest):
    with tempfile.TemporaryDirectory(prefix="aim-prereq-check.") as td:
        td = Path(td)
        p = td / "preflight.json"
        m = td / "slim-core.txt"
        p.write_text(json.dumps(info), encoding="utf-8")
        m.write_text("\n".join(manifest) + "\n", encoding="utf-8")
        return subprocess.run(
            [sys.executable, str(CHECK), str(p), str(m)],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )


def main():
    core = [
        "coreutils", "tar", "python3", "python3-pip", "curl", "unzip",
        "sudo", "iproute2", "openssl", "util-linux", "ca-certificates",
        "python3-venv",
    ]
    good = {
        "installer_debian_prerequisites": [
            "python3", "python3-venv", "python3-pip", "curl",
            "ca-certificates", "unzip", "sudo", "iproute2", "openssl",
            "util-linux",
        ],
        "installer_hard_required_commands": [
            "sha256sum", "tar", "python3", "pip3", "curl", "unzip",
            "sudo", "ip", "openssl", "runuser", "setpriv",
        ],
        "installer_platform_commands": ["apt-get", "dpkg-query", "systemctl"],
        "installer_optional_command_probes": ["ollama", "ufw", "firewall-cmd", "dnf"],
    }
    r = run(good, core)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "ollama" in r.stdout and "non-blocking" in r.stdout

    bad_cmd = dict(good)
    bad_cmd["installer_hard_required_commands"] = good["installer_hard_required_commands"] + ["jq"]
    r = run(bad_cmd, core)
    assert r.returncode != 0 and "unreviewed hard command" in (r.stdout + r.stderr)

    bad_pkg = dict(good)
    bad_pkg["installer_debian_prerequisites"] = good["installer_debian_prerequisites"] + ["git"]
    r = run(bad_pkg, core)
    assert r.returncode != 0 and "missing installer prerequisites" in (r.stdout + r.stderr)
    print("AIM installer prerequisite checker regression tests passed")


if __name__ == "__main__":
    main()
