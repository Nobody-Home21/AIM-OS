#!/usr/bin/env python3
from __future__ import annotations

import os
import re
import shutil
import tempfile
import sys
import time
from pathlib import Path

ENROLL_MARKER = "AIM_OS_ENROLLMENT_HTTP_V9"
LEGACY_ENROLL_MARKER = "AIM_OS_ENROLLMENT_HTTP_V8"
APT_MARKER = "AIM_OS_PACKAGE_BOOTSTRAP_GUARD_V10"
APT_GUARD = Path("/usr/local/sbin/aim-os-apt-get-guard-v10")

APT_GUARD_TEXT = r'''#!/bin/sh
# AIM_OS_PACKAGE_BOOTSTRAP_GUARD_V10
set -u
REAL_APT="${AIM_OS_REAL_APT_GET:-/usr/bin/apt-get}"
DPKG_QUERY="${AIM_OS_DPKG_QUERY:-/usr/bin/dpkg-query}"
STATE_FILE="${AIM_OS_APT_GUARD_STATE:-/run/aim-os-apt-get-guard-v10.update-skipped}"

known_package(){
  case "$1" in
    python3|python3-venv|python3-pip|unzip|curl|ca-certificates|openssl|git|iproute2|sudo) return 0 ;;
    *) return 1 ;;
  esac
}
installed_package(){
  status="$($DPKG_QUERY -W -f='${db:Status-Abbrev}' "$1" 2>/dev/null || true)"
  [ "$status" = "ii " ]
}
bootstrap_ready(){
  for pkg in python3 python3-venv python3-pip unzip curl ca-certificates openssl git iproute2 sudo; do
    installed_package "$pkg" || return 1
  done
  return 0
}
find_action(){
  for arg in "$@"; do
    case "$arg" in update|install) printf '%s\n' "$arg"; return 0 ;; esac
  done
  return 1
}
normalize_package(){
  pkg="$1"
  pkg="${pkg%%=*}"
  pkg="${pkg%%/*}"
  pkg="${pkg%%:*}"
  printf '%s\n' "$pkg"
}

ACTION="$(find_action "$@" || true)"
if [ "$ACTION" = update ] && bootstrap_ready; then
  echo 'AIM_OS_APT_GUARD_V10_SKIP_UPDATE prerequisites-already-installed' >&2
  : > "$STATE_FILE" 2>/dev/null || true
  exit 0
fi

if [ "$ACTION" = install ]; then
  after=0
  seen=0
  safe=1
  skip_next=0
  for arg in "$@"; do
    if [ "$skip_next" -eq 1 ]; then skip_next=0; continue; fi
    if [ "$after" -eq 0 ]; then
      case "$arg" in
        -o|--option|-c|--config-file|-t|--target-release) skip_next=1 ;;
        install) after=1 ;;
      esac
      continue
    fi
    case "$arg" in
      -o|--option|-c|--config-file|-t|--target-release) skip_next=1; continue ;;
      -*) continue ;;
    esac
    pkg="$(normalize_package "$arg")"
    [ -n "$pkg" ] || continue
    seen=1
    if ! known_package "$pkg" || ! installed_package "$pkg"; then safe=0; fi
  done
  if [ "$seen" -eq 1 ] && [ "$safe" -eq 1 ]; then
    echo 'AIM_OS_APT_GUARD_V10_SKIP_INSTALL prerequisites-already-installed' >&2
    exit 0
  fi
  if [ -f "$STATE_FILE" ]; then
    echo 'AIM_OS_APT_GUARD_V10_REAL_APT_REFRESH additional-or-missing-package-requested' >&2
    "$REAL_APT" -o Acquire::Retries=3 update || exit $?
    rm -f "$STATE_FILE"
  fi
fi

exec "$REAL_APT" "$@"
'''


def _atomic_write_text(path: Path, text: str, *, mode: int | None = None, preserve_from: Path | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, raw = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    tmp = Path(raw)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        if preserve_from is not None and preserve_from.exists():
            st = preserve_from.stat()
            os.chmod(tmp, st.st_mode & 0o7777)
            try:
                os.chown(tmp, st.st_uid, st.st_gid)
            except PermissionError:
                pass
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        tmp.unlink(missing_ok=True)
        raise


def install_apt_guard() -> None:
    _atomic_write_text(APT_GUARD, APT_GUARD_TEXT, mode=0o755)


def patch_enrollment(text: str) -> tuple[str, str]:
    if ENROLL_MARKER in text:
        return text, "SAFE_ENROLLMENT_HTTP_ALREADY_PRESENT"

    # Migrate the v8 safe-HTTP block in place. v8 fixed HTTP error handling but
    # still placed JOIN_KEY in curl's process arguments; v9 feeds the header
    # through a private file instead. The variable names are unique to this
    # injected block, so the migration is deliberately narrow and idempotent.
    if LEGACY_ENROLL_MARKER in text:
        raw_header = '-H "Authorization: Bearer $JOIN_KEY"'
        if raw_header not in text or 'TOKEN_RESPONSE="$(mktemp)"' not in text:
            raise SystemExit("legacy AIM_OS_ENROLLMENT_HTTP_V8 marker found but its known block shape is missing")
        text = text.replace(LEGACY_ENROLL_MARKER, ENROLL_MARKER, 1)
        text = text.replace(
            'TOKEN_RESPONSE="$(mktemp)"',
            'TOKEN_RESPONSE="$(mktemp)"\nTOKEN_AUTH_HEADER="$(mktemp)"\nchmod 0600 "$TOKEN_AUTH_HEADER"\nprintf \'%s\\n\' "Authorization: Bearer $JOIN_KEY" >"$TOKEN_AUTH_HEADER"',
            1,
        )
        text = text.replace(raw_header, '-H "@$TOKEN_AUTH_HEADER"', 1)
        text = text.replace('rm -f "$TOKEN_RESPONSE"', 'rm -f "$TOKEN_RESPONSE" "$TOKEN_AUTH_HEADER"')
        return text, "SAFE_ENROLLMENT_HTTP_V9_MIGRATED_FROM_V8"

    if re.search(r"AIM_OS_ENROLLMENT_HTTP_V(?:4|5|6|7)", text):
        raise SystemExit("unsupported pre-v8 enrollment patch marker found; restore the base provisioner before repair")

    needle = 'TOKEN=$(curl -fsS -X POST "$COORDINATOR/aim/v1/enrollment-tokens"'
    lines = text.splitlines()
    idx = next((i for i, line in enumerate(lines) if needle in line), None)
    if idx is None:
        raise SystemExit(
            "neither a known safe enrollment block nor the legacy AIM Mesh 0.13.0 token line was found"
        )
    indent = lines[idx][: len(lines[idx]) - len(lines[idx].lstrip())]
    replacement = [
        f"{indent}# {ENROLL_MARKER}",
        f'{indent}TOKEN_RESPONSE="$(mktemp)"',
        f'{indent}TOKEN_AUTH_HEADER="$(mktemp)"',
        f'{indent}chmod 0600 "$TOKEN_AUTH_HEADER"',
        f'{indent}printf \'%s\\n\' "Authorization: Bearer $JOIN_KEY" >"$TOKEN_AUTH_HEADER"',
        f'{indent}TOKEN_HTTP_CODE="$(',
        f'{indent}    curl -sS \\',
        f'{indent}        -o "$TOKEN_RESPONSE" \\',
        f"{indent}        -w '%{{http_code}}' \\",
        f'{indent}        -X POST "$COORDINATOR/aim/v1/enrollment-tokens" \\',
        f'{indent}        -H "@$TOKEN_AUTH_HEADER" \\',
        f"{indent}        -H 'Content-Type: application/json' \\",
        f"{indent}        -d '{{\"ttl_seconds\":1800}}' || true",
        f'{indent})"',
        "",
        f'{indent}if [[ ! "$TOKEN_HTTP_CODE" =~ ^2[0-9][0-9]$ ]]; then',
        f'{indent}    echo "Worker enrollment-token request failed." >&2',
        f'{indent}    echo "Coordinator : $COORDINATOR" >&2',
        f'{indent}    echo "HTTP status : ${{TOKEN_HTTP_CODE:-<none>}}" >&2',
        f'{indent}    echo "Response:" >&2',
        f'{indent}    if [[ -s "$TOKEN_RESPONSE" ]]; then cat "$TOKEN_RESPONSE" >&2; echo >&2; else echo "<empty response body>" >&2; fi',
        f'{indent}    rm -f "$TOKEN_RESPONSE" "$TOKEN_AUTH_HEADER"',
        f'{indent}    exit 1',
        f'{indent}fi',
        "",
        f'{indent}TOKEN="$(',
        f'{indent}    python3 - "$TOKEN_RESPONSE" <<\'PY\'',
        "import json",
        "import sys",
        'with open(sys.argv[1], "r", encoding="utf-8") as f:',
        "    payload = json.load(f)",
        'token = payload.get("token")',
        "if not isinstance(token, str) or not token.strip():",
        '    raise SystemExit("Enrollment-token response did not contain a non-empty token.")',
        "print(token)",
        "PY",
        f'{indent})"',
        f'{indent}rm -f "$TOKEN_RESPONSE" "$TOKEN_AUTH_HEADER"',
    ]
    new_lines = lines[:idx] + replacement + lines[idx + 1 :]
    return "\n".join(new_lines) + "\n", f"{ENROLL_MARKER}_OK"


def patch_apt_calls(text: str) -> tuple[str, int]:
    if APT_MARKER in text:
        return text, 0

    # The Developer Preview provisioner predates the idempotent package bootstrap
    # and may invoke apt-get through sudo's secure_path or an absolute path. Rewrite
    # only the apt-get executable token to the scoped AIM OS guard. The real system
    # APT binary is never replaced or diverted.
    token = re.compile(r"(?<![A-Za-z0-9_./-])(?:(?:/usr/bin|/bin)/)?apt-get(?=(?:\s|[\"';&|()<>]|$))")
    patched, count = token.subn(str(APT_GUARD), text)
    if count == 0:
        # A provisioner without an apt-get token is already package-manager-neutral.
        # Still mark it so repeated repair does not need to guess its state.
        pass
    lines = patched.splitlines()
    marker_line = f"# {APT_MARKER}"
    insert_at = 1 if lines and lines[0].startswith("#!") else 0
    lines.insert(insert_at, marker_line)
    return "\n".join(lines) + "\n", count


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("usage: patch-enrollment-http-v8.py /path/to/aim-os-provision")

    path = Path(sys.argv[1])
    if path.is_symlink():
        raise SystemExit(f"refusing to patch a symlinked provisioner: {path}")
    if not path.is_file():
        raise SystemExit(f"provisioner not found: {path}")

    install_apt_guard()
    original = path.read_text(encoding="utf-8")
    text, enrollment_status = patch_enrollment(original)
    text, apt_replacements = patch_apt_calls(text)

    backup = None
    if text != original:
        backup = path.with_name(path.name + f".v10-{int(time.time())}.bak")
        shutil.copy2(path, backup)
        mode = (path.stat().st_mode & 0o7777) | 0o111
        _atomic_write_text(path, text, mode=mode, preserve_from=path)

    print(enrollment_status)
    print(f"{APT_MARKER}_OK replacements={apt_replacements} helper={APT_GUARD}")
    if backup is not None:
        print(f"backup={backup}")


if __name__ == "__main__":
    main()
