#!/usr/bin/env python3
"""Check AIM release installer prerequisites against the ISO critical tier.

Only commands the release declares as hard requirements may enlarge the critical
package closure. Optional `command -v` feature probes are intentionally reported
but never promoted to mandatory packages.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

COMMAND_PACKAGES = {
    "bash": "bash",
    "tar": "tar",
    "hostname": "hostname",
    "sha256sum": "coreutils",
    "python3": "python3",
    "pip3": "python3-pip",
    "curl": "curl",
    "unzip": "unzip",
    "sudo": "sudo",
    "ip": "iproute2",
    "ss": "iproute2",
    "openssl": "openssl",
    "runuser": "util-linux",
    "setpriv": "util-linux",
    "flock": "util-linux",
}

# These are guaranteed by the Debian target platform rather than duplicated in
# the Slim critical transaction. They are still kept visible in preflight JSON.
BASE_PLATFORM_COMMANDS = {
    "apt-get": "apt",
    "dpkg-query": "dpkg",
    "systemctl": "systemd",
}


def manifest_packages(path: Path) -> set[str]:
    result: set[str] = set()
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            result.add(line.split()[0])
    return result


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("preflight")
    ap.add_argument("critical_manifest")
    args = ap.parse_args()

    info = json.loads(Path(args.preflight).read_text(encoding="utf-8"))
    critical = manifest_packages(Path(args.critical_manifest))
    missing: set[str] = set()

    for pkg in info.get("installer_debian_prerequisites", []):
        if pkg not in critical:
            missing.add(pkg)

    hard = set(info.get("installer_hard_required_commands", []))
    platform = set(info.get("installer_platform_commands", []))
    optional = set(info.get("installer_optional_command_probes", []))

    unknown_hard: set[str] = set()
    for cmd in hard:
        if cmd in BASE_PLATFORM_COMMANDS or cmd in platform:
            continue
        pkg = COMMAND_PACKAGES.get(cmd)
        if pkg is None:
            unknown_hard.add(cmd)
        elif pkg not in critical:
            missing.add(pkg)

    if missing:
        raise SystemExit(
            "AIM critical package tier is missing installer prerequisites: "
            + ", ".join(sorted(missing))
        )
    if unknown_hard:
        raise SystemExit(
            "AIM Linux installer introduced unreviewed hard command prerequisites: "
            + ", ".join(sorted(unknown_hard))
        )

    print(
        "AIM installer prerequisite classification OK: "
        f"{len(hard)} hard command(s), {len(platform)} platform command(s), "
        f"{len(optional)} optional feature probe(s)."
    )
    if optional:
        print("Optional feature probes (non-blocking): " + ", ".join(sorted(optional)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
