#!/usr/bin/env python3
"""Validate an AIM OS release ZIP before embedding it in an installer ISO.

The validator is intentionally dependency-free and compatible with Python 3.8+.
It verifies ZIP path safety, duplicate entries, optional release checksums, the
Linux installer contract, and the exact nested AIM Mesh release identity, manifest, checksums, and
capability contract required by the Control Center.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import stat
import sys
import tarfile
import zipfile
from pathlib import PurePosixPath

HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")
DEP_BLOCK = re.compile(r"(?ms)^\s*dependencies\s*=\s*\[(.*?)^\s*\]\s*$")
QUOTED = re.compile(r"['\"]([^'\"]+)['\"]")


def file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


class ValidationError(RuntimeError):
    pass


def normalize_name(name: str) -> str:
    if "\x00" in name:
        raise ValidationError("ZIP entry contains NUL byte")
    name = name.replace("\\", "/")
    while name.startswith("./"):
        name = name[2:]
    if not name:
        raise ValidationError("ZIP contains an empty entry name")
    if name.startswith("/") or re.match(r"^[A-Za-z]:/", name):
        raise ValidationError(f"absolute ZIP path is not allowed: {name}")
    parts = PurePosixPath(name).parts
    if any(part in ("..", "") for part in parts):
        raise ValidationError(f"unsafe ZIP path is not allowed: {name}")
    return "/".join(parts)


def zip_member_mode(info: zipfile.ZipInfo) -> int:
    return (info.external_attr >> 16) & 0xFFFF


def index_zip(zf: zipfile.ZipFile, label: str) -> dict[str, zipfile.ZipInfo]:
    result: dict[str, zipfile.ZipInfo] = {}
    total = 0
    for info in zf.infolist():
        name = normalize_name(info.filename)
        if name in result:
            raise ValidationError(f"{label}: duplicate ZIP entry: {name}")
        mode = zip_member_mode(info)
        if mode and stat.S_ISLNK(mode):
            raise ValidationError(f"{label}: symbolic-link ZIP entry is not allowed: {name}")
        if not info.is_dir():
            total += info.file_size
            if total > 4 * 1024 * 1024 * 1024:
                raise ValidationError(f"{label}: expanded payload exceeds 4 GiB safety limit")
        result[name] = info
    if not result:
        raise ValidationError(f"{label}: ZIP is empty")
    return result


def common_release_root(names: list[str]) -> str:
    first_parts = {PurePosixPath(n).parts[0] for n in names if n}
    if len(first_parts) == 1:
        only = next(iter(first_parts))
        if any(n.startswith(only + "/") for n in names):
            return only
    return ""


def join_root(root: str, rel: str) -> str:
    return f"{root}/{rel}" if root else rel


def read_text(zf: zipfile.ZipFile, members: dict[str, zipfile.ZipInfo], name: str, limit: int = 8 * 1024 * 1024) -> str:
    info = members.get(name)
    if info is None or info.is_dir():
        raise ValidationError(f"required file is missing: {name}")
    if info.file_size > limit:
        raise ValidationError(f"required text file is unexpectedly large: {name}")
    return zf.read(info).decode("utf-8", errors="strict")


def verify_checksums(zf: zipfile.ZipFile, members: dict[str, zipfile.ZipInfo], root: str) -> tuple[bool, int, list[str]]:
    checksum_name = join_root(root, "CHECKSUMS.sha256")
    if checksum_name not in members:
        return False, 0, []
    text = read_text(zf, members, checksum_name)
    listed: set[str] = set()
    verified = 0
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^([0-9A-Fa-f]{64})\s+\*?(.+)$", line)
        if not m:
            raise ValidationError(f"invalid CHECKSUMS.sha256 line {lineno}")
        expected, rel = m.groups()
        rel = normalize_name(rel)
        full = join_root(root, rel)
        info = members.get(full)
        if info is None or info.is_dir():
            raise ValidationError(f"checksum manifest references missing file: {rel}")
        actual = hashlib.sha256(zf.read(info)).hexdigest()
        if actual.lower() != expected.lower():
            raise ValidationError(f"checksum mismatch inside AIM release: {rel}")
        listed.add(full)
        verified += 1
    unlisted = []
    for name, info in members.items():
        if info.is_dir() or name == checksum_name:
            continue
        if name not in listed:
            unlisted.append(name[len(root) + 1 :] if root and name.startswith(root + "/") else name)
    return True, verified, sorted(unlisted)


def validate_sealed_shared_cores(zf: zipfile.ZipFile, members: dict[str, zipfile.ZipInfo], root: str) -> dict[str, object]:
    """Validate the installer-consumed root layout of sealed AIM OS shared cores.

    v52 exposed a latent packaging regression where the Linux tarball contained
    core/aim-os-v05 instead of the aim-os-v05 root expected by the installer.
    Validate the actual nested archive namespaces before ISO composition.
    """
    required = {
        "aim-os-v05/bin/aim-os-node-helper-v05",
        "aim-os-v05/patch-aim-mesh-v05.py",
        "patches/patch-enrollment-http-v8.py",
    }
    manifest_name=join_root(root,"manifest.json")
    if manifest_name in members:
        revision=str(json.loads(zf.read(members[manifest_name])).get("packaging_revision","0")).removeprefix("v")
        if revision.isdigit() and int(revision)>=62:
            required.add("aim-os-v05/py/runtime_policy_v62.py")
        if revision.isdigit() and int(revision)>=63:
            required.update({"aim-os-v05/py/librechat_v63.py","aim-os-v05/py/system_power_v63.py"})
        if revision.isdigit() and int(revision)>=64:
            required.add("aim-os-v05/py/bootstrap_guard_v64.py")
    result: dict[str, object] = {}
    linux_files = None
    linux_name = join_root(root, "installers/linux/payload/aim-os-shared-core-v08.tar.gz")
    if linux_name in members and not members[linux_name].is_dir():
        raw = zf.read(members[linux_name])
        try:
            with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tf:
                names: set[str] = set()
                linux_files = {}
                total = 0
                for member in tf.getmembers():
                    name = normalize_name(member.name.rstrip("/") or member.name)
                    if name in names:
                        raise ValidationError(f"sealed Linux shared core has a duplicate path: {name}")
                    if name.startswith("core/"):
                        raise ValidationError("sealed Linux shared core uses obsolete core/ archive prefix")
                    if member.issym() or member.islnk() or member.isdev():
                        raise ValidationError(f"sealed Linux shared core contains unsupported special entry: {name}")
                    if member.isfile():
                        total += member.size
                        if total > 512 * 1024 * 1024:
                            raise ValidationError("sealed Linux shared core expanded size exceeds 512 MiB")
                        content = tf.extractfile(member).read()
                        linux_files[name] = hashlib.sha256(content).hexdigest()
                        source = join_root(root, "core/" + name)
                        if source in members and zf.read(members[source]) != content:
                            raise ValidationError(f"sealed Linux shared core differs from source: {name}")
                    names.add(name)
        except (tarfile.TarError, OSError) as exc:
            raise ValidationError(f"sealed Linux shared core is invalid: {exc}") from exc
        missing = sorted(required - names)
        if missing:
            raise ValidationError("sealed Linux shared core has invalid root layout; missing: " + ", ".join(missing))
        result["linux"] = {"path": linux_name, "sha256": hashlib.sha256(raw).hexdigest(), "layout": "aim-os-v05+patches", "entries": len(names)}

    windows_name = join_root(root, "installers/windows-vm/payload/aim-os-shared-core-v08.zip")
    if windows_name in members and not members[windows_name].is_dir():
        raw = zf.read(members[windows_name])
        try:
            with zipfile.ZipFile(io.BytesIO(raw), "r") as inner:
                inner_members = index_zip(inner, "sealed Windows shared core")
                names = set(inner_members)
                windows_files = {}
                for name, info in inner_members.items():
                    if info.is_dir():
                        continue
                    content = inner.read(info)
                    windows_files[name] = hashlib.sha256(content).hexdigest()
                    source = join_root(root, "core/" + name)
                    if source in members and zf.read(members[source]) != content:
                        raise ValidationError(f"sealed Windows shared core differs from source: {name}")
                if linux_files is not None and linux_files != windows_files:
                    raise ValidationError("sealed Linux and Windows shared core contents differ")
        except zipfile.BadZipFile as exc:
            raise ValidationError(f"sealed Windows shared core is invalid: {exc}") from exc
        if any(name.startswith("core/") for name in names):
            raise ValidationError("sealed Windows shared core uses obsolete duplicate core/ archive prefix")
        missing = sorted(required - names)
        if missing:
            raise ValidationError("sealed Windows shared core has invalid root layout; missing: " + ", ".join(missing))
        result["windows"] = {"path": windows_name, "sha256": hashlib.sha256(raw).hexdigest(), "layout": "aim-os-v05+patches", "entries": len(names)}
    return result


def find_installer(members: dict[str, zipfile.ZipInfo], root: str) -> tuple[str, list[str]]:
    modern = join_root(root, "installers/linux/Install-AIMOS-0.8-Linux.sh")
    legacy = join_root(root, "Install-Linux.sh")
    candidates = [p for p in (modern, legacy) if p in members and not members[p].is_dir()]
    if not candidates:
        raise ValidationError(
            "AIM release has no supported Linux installer. Expected Install-Linux.sh "
            "or installers/linux/Install-AIMOS-0.8-Linux.sh"
        )
    preferred = modern if modern in candidates else legacy
    return preferred, candidates


def validate_installer_contract(text: str, path: str) -> None:
    required_tokens = ("--role", "--advertise-host", "aim-mesh-coordinator.service")
    missing = [token for token in required_tokens if token not in text]
    # A legacy root wrapper may delegate to the modern installer and therefore
    # legitimately omit the service token. The preferred installer is modern
    # whenever it exists, so only enforce the service contract for that script.
    if path.endswith("installers/linux/Install-AIMOS-0.8-Linux.sh"):
        if missing:
            raise ValidationError(f"Linux installer contract missing {', '.join(missing)}: {path}")
        if not re.search(r"\bPORT\s*=\s*7800\b", text):
            raise ValidationError("Linux installer no longer declares Control Center port 7800")
    else:
        if "installers/linux/Install-AIMOS-0.8-Linux.sh" not in text and "exec" not in text:
            raise ValidationError("legacy Install-Linux.sh is not a recognizable delegating installer")



def _function_body(text: str, name: str) -> str:
    """Return the compact shell-function body used by current AIM installers.

    The release installer deliberately keeps prerequisite helpers on one line.
    We still use a brace-depth scanner so future formatting changes do not turn
    every optional `command -v` feature probe into a hard OS prerequisite.
    """
    m = re.search(r"(?m)^\s*" + re.escape(name) + r"\s*\(\)\s*\{", text)
    if not m:
        return ""
    start = m.end()
    depth = 1
    i = start
    quote = None
    escaped = False
    while i < len(text):
        ch = text[i]
        if escaped:
            escaped = False
        elif ch == "\\" and quote != "'":
            escaped = True
        elif quote:
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:i]
        i += 1
    return text[start:]


def inspect_installer_requirements(text: str) -> tuple[list[str], list[str], list[str], list[str]]:
    """Classify package prerequisites and shell command probes.

    A `command -v` occurrence is *not* automatically a prerequisite.  AIM uses
    feature probes for optional runtimes/frontends such as Ollama, UFW and
    firewalld.  Treating those probes as mandatory caused r34 to reject a valid
    release before the ISO build started.

    Hard commands are limited to explicit fail-closed guards plus the commands
    in the installer's `prereqs_ready` closure.  Everything else is reported as
    an optional/platform probe for auditability but does not enlarge the
    control-plane critical package tier.
    """
    all_commands = sorted(set(re.findall(r"\bcommand\s+-v\s+([A-Za-z0-9_.+-]+)", text)))
    packages: list[str] = []
    m = re.search(r"(?s)debian_prereqs_ready\s*\(\)\s*\{.*?for\s+p\s+in\s+([^;]+);\s*do", text)
    if m:
        for token in re.findall(r"[A-Za-z0-9][A-Za-z0-9+.-]*", m.group(1)):
            if token not in packages:
                packages.append(token)

    hard: set[str] = set()
    # Explicit fail-closed guards that are themselves the statement (or the
    # first statement of a compact shell function).  Do not scan past other
    # statements on the same line: optional probes such as `if command -v
    # ollama` may share a compact line with unrelated `exit`/`|| true` tokens.
    for line in text.splitlines():
        probes = list(re.finditer(r"\bcommand\s+-v\s+([A-Za-z0-9_.+-]+)", line))
        for probe in probes:
            cmd = probe.group(1)
            prefix = line[:probe.start()].strip()
            tail = line[probe.end():]
            statement_lead = (not prefix) or bool(re.search(r"[A-Za-z0-9_.+-]+\s*\(\)\s*\{\s*$", prefix))
            if statement_lead and re.search(r"\|\|\s*(?:\{[^}]*\b(?:exit|return)\b|\b(?:exit|return)\b)", tail):
                hard.add(cmd)
            if re.search(r"(?:^|[;{])\s*if\s+!\s*$", prefix) and re.search(r"\b(?:exit|return)\b", tail):
                hard.add(cmd)

    # Current certified installers expose their actual executable closure in
    # prereqs_ready().  Only the unconditional && chain before package-manager
    # selection is mandatory; package-manager and feature-detection branches are
    # platform/optional probes.
    body = _function_body(text, "prereqs_ready")
    if body:
        prefix = body.split("if command -v apt-get", 1)[0]
        hard.update(re.findall(r"\bcommand\s+-v\s+([A-Za-z0-9_.+-]+)", prefix))

    # Debian's package query plus the service manager/package manager are base-OS
    # contracts, not packages that need to be duplicated in the Slim critical
    # tier.  Keep them separately visible so a future non-Debian target cannot
    # accidentally inherit this assumption.
    platform = {cmd for cmd in all_commands if cmd in {"apt-get", "dpkg-query", "systemctl"}}
    hard.difference_update(platform)
    optional = set(all_commands) - hard - platform
    return packages, all_commands, sorted(hard), sorted(optional | ({"dnf"} & set(all_commands)))

def find_mesh_payloads(members: dict[str, zipfile.ZipInfo], root: str) -> list[str]:
    candidates = []
    for name, info in members.items():
        if info.is_dir():
            continue
        base = PurePosixPath(name).name
        if base.startswith("AIM-Mesh") and base.endswith(".zip"):
            candidates.append(name)
    if not candidates:
        raise ValidationError("AIM release is missing an AIM-Mesh*.zip payload")
    return sorted(candidates)


def read_outer_release_manifest(zf: zipfile.ZipFile, members: dict[str, zipfile.ZipInfo], root: str) -> dict:
    name = join_root(root, "manifest.json")
    try:
        doc = json.loads(read_text(zf, members, name))
    except json.JSONDecodeError as exc:
        raise ValidationError(f"invalid AIM OS manifest.json: {exc}") from exc
    compat = doc.get("aim_mesh_compatibility")
    if not isinstance(compat, dict):
        raise ValidationError("AIM OS manifest is missing aim_mesh_compatibility")
    required = {
        "schema", "required_version", "paired_aim_os", "architecture", "api_contract",
        "canonical_sha256", "canonical_filename", "required_capabilities",
    }
    missing = sorted(required - set(compat))
    if missing:
        raise ValidationError("AIM OS Mesh compatibility contract is incomplete: " + ", ".join(missing))
    if compat.get("schema") != "aim-os-mesh-compat-v1":
        raise ValidationError("unsupported AIM OS Mesh compatibility schema")
    if not HEX64.match(str(compat.get("canonical_sha256", ""))):
        raise ValidationError("AIM OS Mesh compatibility canonical_sha256 is invalid")
    if doc.get("version") != compat.get("paired_aim_os"):
        raise ValidationError("AIM OS manifest version does not match Mesh paired_aim_os contract")
    return doc


def inspect_mesh(data: bytes, label: str, compat: dict) -> tuple[str, list[str], str, dict, int]:
    try:
        with zipfile.ZipFile(io.BytesIO(data), "r") as inner:
            members = index_zip(inner, label)
            file_names = [n for n, i in members.items() if not i.is_dir()]
            root = common_release_root(file_names)
            checksum_present, checksum_count, unlisted = verify_checksums(inner, members, root)
            if not checksum_present:
                raise ValidationError(f"{label}: CHECKSUMS.sha256 is required")
            if unlisted:
                raise ValidationError(f"{label}: files not covered by CHECKSUMS.sha256: " + ", ".join(unlisted[:12]))
            pyproject = join_root(root, "pyproject.toml")
            text = read_text(inner, members, pyproject)
            if "name = \"aim-mesh\"" not in text and "name='aim-mesh'" not in text.replace(" ", ""):
                raise ValidationError(f"{label}: nested Python project is not AIM Mesh")
            m = DEP_BLOCK.search(text)
            if not m:
                raise ValidationError(f"{label}: AIM Mesh pyproject.toml has no project dependency list")
            dependencies = QUOTED.findall(m.group(1))
            if not dependencies:
                raise ValidationError(f"{label}: AIM Mesh dependency list is empty")
            version_match = re.search(r"(?m)^\s*version\s*=\s*['\"]([^'\"]+)['\"]", text)
            version = version_match.group(1) if version_match else "unknown"

            manifest_name = join_root(root, "RELEASE-MANIFEST.json")
            try:
                manifest = json.loads(read_text(inner, members, manifest_name))
            except json.JSONDecodeError as exc:
                raise ValidationError(f"{label}: invalid RELEASE-MANIFEST.json: {exc}") from exc
            if manifest.get("schema") != "aim-mesh-release-v2":
                raise ValidationError(f"{label}: Mesh release schema must be aim-mesh-release-v2")
            checks = {
                "version": compat.get("required_version"),
                "paired_aim_os": compat.get("paired_aim_os"),
                "architecture": compat.get("architecture"),
                "api_contract": compat.get("api_contract"),
            }
            for key, expected in checks.items():
                if manifest.get(key) != expected:
                    raise ValidationError(f"{label}: {key}={manifest.get(key)!r}, required={expected!r}")
            if version != compat.get("required_version"):
                raise ValidationError(f"{label}: pyproject version={version!r}, required={compat.get('required_version')!r}")
            build_id = str(manifest.get("build_id") or "")
            if not build_id:
                raise ValidationError(f"{label}: Mesh build_id is missing")
            caps = manifest.get("capabilities") or {}
            missing_caps = [c for c in compat.get("required_capabilities", []) if caps.get(c) is not True]
            if missing_caps:
                raise ValidationError(f"{label}: required Mesh capabilities missing/false: " + ", ".join(sorted(missing_caps)))
            if caps.get("raw_rpc_network_exposure") is not False:
                raise ValidationError(f"{label}: raw_rpc_network_exposure must be false")

            # Validate the release manifest's file inventory as a second independent integrity view.
            declared = manifest.get("files")
            if not isinstance(declared, list) or not declared:
                raise ValidationError(f"{label}: release manifest files inventory is missing")
            declared_paths = set()
            for item in declared:
                if not isinstance(item, dict):
                    raise ValidationError(f"{label}: invalid release manifest file entry")
                rel = normalize_name(str(item.get("path") or ""))
                declared_paths.add(rel)
                full = join_root(root, rel)
                info = members.get(full)
                if info is None or info.is_dir():
                    raise ValidationError(f"{label}: release manifest references missing file: {rel}")
                raw = inner.read(info)
                if len(raw) != int(item.get("bytes", -1)):
                    raise ValidationError(f"{label}: release manifest size mismatch: {rel}")
                if hashlib.sha256(raw).hexdigest() != str(item.get("sha256", "")).lower():
                    raise ValidationError(f"{label}: release manifest SHA-256 mismatch: {rel}")
            expected_declared = {
                n[len(root)+1:] if root else n
                for n, info in members.items()
                if not info.is_dir() and n not in {join_root(root, "CHECKSUMS.sha256"), manifest_name}
            }
            if declared_paths != expected_declared:
                missing = sorted(expected_declared - declared_paths)
                extra = sorted(declared_paths - expected_declared)
                raise ValidationError(f"{label}: release manifest inventory mismatch missing={missing[:6]} extra={extra[:6]}")
            return pyproject, dependencies, version, manifest, checksum_count
    except zipfile.BadZipFile as exc:
        raise ValidationError(f"{label}: nested AIM Mesh payload is not a valid ZIP: {exc}") from exc

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--zip", required=True, dest="zip_path")
    ap.add_argument("--json", dest="json_path")
    args = ap.parse_args()

    if not os.path.isfile(args.zip_path):
        raise ValidationError(f"AIM release ZIP not found: {args.zip_path}")
    try:
        with zipfile.ZipFile(args.zip_path, "r") as zf:
            bad = zf.testzip()
            if bad:
                raise ValidationError(f"ZIP CRC failure: {bad}")
            members = index_zip(zf, "AIM release")
            file_names = [n for n, i in members.items() if not i.is_dir()]
            root = common_release_root(file_names)
            preferred, candidates = find_installer(members, root)
            installer_text = read_text(zf, members, preferred)
            if preferred.endswith("/Install-Linux.sh") or preferred == "Install-Linux.sh":
                modern = join_root(root, "installers/linux/Install-AIMOS-0.8-Linux.sh")
                if "installers/linux/Install-AIMOS-0.8-Linux.sh" in installer_text and modern not in members:
                    raise ValidationError("legacy Install-Linux.sh delegates to a missing modern Linux installer")
            validate_installer_contract(installer_text, preferred)
            installer_packages, installer_commands, installer_hard_commands, installer_optional_commands = inspect_installer_requirements(installer_text)
            checksum_present, checksum_count, unlisted = verify_checksums(zf, members, root)
            if checksum_present and unlisted:
                raise ValidationError(
                    "AIM release contains files not covered by CHECKSUMS.sha256: " + ", ".join(unlisted[:12])
                )
            os_manifest = read_outer_release_manifest(zf, members, root)
            sealed_shared_cores = validate_sealed_shared_cores(zf, members, root)
            compat = os_manifest["aim_mesh_compatibility"]
            mesh_paths = find_mesh_payloads(members, root)
            required_copies = int(compat.get("required_embedded_copies", 1))
            if len(mesh_paths) != required_copies:
                raise ValidationError(f"AIM release contains {len(mesh_paths)} AIM Mesh payload copies; compatibility contract requires {required_copies}")
            expected_name = compat.get("canonical_filename")
            expected_sha = str(compat.get("canonical_sha256")).lower()
            mesh_details = []
            first = None
            for mesh_path in mesh_paths:
                if PurePosixPath(mesh_path).name != expected_name:
                    raise ValidationError(f"unexpected AIM Mesh payload filename: {mesh_path}; required basename={expected_name}")
                data = zf.read(members[mesh_path])
                digest = hashlib.sha256(data).hexdigest()
                if digest != expected_sha:
                    raise ValidationError(f"AIM Mesh payload SHA-256 mismatch: {mesh_path}; expected={expected_sha} actual={digest}")
                inspected = inspect_mesh(data, f"nested AIM Mesh ({mesh_path})", compat)
                if first is None:
                    first = inspected
                elif inspected[2] != first[2] or inspected[3].get("build_id") != first[3].get("build_id"):
                    raise ValidationError("embedded AIM Mesh copies do not share the same release identity")
                mesh_details.append({"path": mesh_path, "sha256": digest, "build_id": inspected[3].get("build_id")})
            mesh_path = mesh_paths[0]
            mesh_pyproject, dependencies, mesh_version, mesh_manifest, mesh_checksum_count = first
            result = {
                "schema": "aim-os-release-preflight-v3",
                "zip": os.path.abspath(args.zip_path),
                "sha256": file_sha256(args.zip_path),
                "release_root": root,
                "preferred_installer": preferred,
                "supported_installers": candidates,
                "control_center_port": 7800,
                "installer_debian_prerequisites": installer_packages,
                "installer_required_commands": installer_commands,
                "installer_hard_required_commands": installer_hard_commands,
                "installer_optional_command_probes": installer_optional_commands,
                "installer_platform_commands": sorted(set(installer_commands) & {"apt-get", "dpkg-query", "systemctl"}),
                "coordinator_conversion_supported": "unit convert coordinator" in installer_text,
                "explicit_role_profiles_supported": bool(os_manifest.get("role_profiles",{}).get("explicit_selection")) and all(join_root(root,p) in members for p in ("core/aim-os-v05/py/role_policy_v59.py","core/aim-os-v05/bin/aim-os-role","core/aim-os-v05/py/enrollment_v59.py")),
                "coordinator_eager_llama_runtime": "runtime ensure llama_cpp" in installer_text,
                "checksums_present": checksum_present,
                "checksums_verified": checksum_count,
                "file_count": len(file_names),
                "sealed_shared_cores": sealed_shared_cores,
                "mesh_payload": mesh_path,
                "mesh_payloads": mesh_details,
                "mesh_pyproject": mesh_pyproject,
                "mesh_version": mesh_version,
                "mesh_sha256": expected_sha,
                "mesh_build_id": mesh_manifest.get("build_id"),
                "mesh_paired_aim_os": mesh_manifest.get("paired_aim_os"),
                "mesh_architecture": mesh_manifest.get("architecture"),
                "mesh_api_contract": mesh_manifest.get("api_contract"),
                "mesh_capabilities": mesh_manifest.get("capabilities"),
                "mesh_nested_checksums_verified": mesh_checksum_count,
                "mesh_dependencies": dependencies,
            }
    except zipfile.BadZipFile as exc:
        raise ValidationError(f"AIM release is not a valid ZIP: {exc}") from exc

    out = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if args.json_path:
        with open(args.json_path, "w", encoding="utf-8") as fh:
            fh.write(out)
    else:
        sys.stdout.write(out)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ValidationError as exc:
        print(f"AIM payload validation failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
