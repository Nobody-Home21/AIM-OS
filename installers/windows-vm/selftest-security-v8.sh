#!/usr/bin/env bash
set -Eeuo pipefail

EXPECTED_KEY_B64="${1:-}"
[[ -n "${EXPECTED_KEY_B64}" ]] || { echo "Missing expected admin key." >&2; exit 2; }

EXPECTED_KEY="$(printf '%s' "${EXPECTED_KEY_B64}" | base64 -d)"
ENV_FILE="/etc/aim-mesh/aim.env"

[[ -f "${ENV_FILE}" ]] || { echo "Missing ${ENV_FILE}" >&2; exit 1; }

CONFIGURED_ADMIN_KEY="$(
python3 - "${ENV_FILE}" <<'PY'
import sys
from pathlib import Path

for raw in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines():
    line = raw.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    key, value = line.split("=", 1)
    if key.strip() == "AIM_ADMIN_KEY":
        print(value.strip())
        break
PY
)"

if [[ "${CONFIGURED_ADMIN_KEY}" != "${EXPECTED_KEY}" ]]; then
    echo "AIM_ADMIN_KEY does not match the configured lab key." >&2
    exit 1
fi
echo "ADMIN_ENV_KEY_MATCH"

STATE_DIR="$(
python3 - "${ENV_FILE}" <<'PY'
import sys
from pathlib import Path

for raw in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines():
    line = raw.strip()
    if line.startswith("AIM_MESH_STATE_DIR="):
        print(line.split("=", 1)[1].strip())
        break
PY
)"

if [[ -n "${STATE_DIR}" ]]; then
    SECURITY_PATH="${STATE_DIR}/security.json"
else
    SECURITY_PATH="$(
        sudo -u aimmesh /opt/aim-mesh/.venv/bin/python - <<'PY'
from aim_mesh.identity import default_state_dir
print(default_state_dir() / "security.json")
PY
    )"
fi

[[ -f "${SECURITY_PATH}" ]] || {
    echo "security.json not found at ${SECURITY_PATH}" >&2
    exit 1
}

EXPECTED_HASH="$(printf '%s' "${EXPECTED_KEY}" | sha256sum | awk '{print $1}')"
PERSISTED_HASH="$(
sudo python3 - "${SECURITY_PATH}" <<'PY'
import json, sys
with open(sys.argv[1], encoding="utf-8") as f:
    print(json.load(f).get("admin_key_hash") or "")
PY
)"

if [[ "${EXPECTED_HASH}" != "${PERSISTED_HASH}" ]]; then
    echo "Persisted admin hash does not match configured AIM_ADMIN_KEY." >&2
    exit 1
fi
echo "ADMIN_SECURITY_HASH_MATCH"

systemctl is-active --quiet aim-mesh-coordinator.service || {
    echo "aim-mesh-coordinator.service is not active." >&2
    systemctl status aim-mesh-coordinator.service --no-pager >&2 || true
    exit 1
}

BODY="$(mktemp)"
AUTH_HEADER="$(mktemp)"
chmod 0600 "$AUTH_HEADER"
printf 'Authorization: Bearer %s\n' "$EXPECTED_KEY" >"$AUTH_HEADER"
cleanup(){ rm -f -- "$BODY" "$AUTH_HEADER"; }
trap cleanup EXIT

CODE="$(
curl -sS \
    -o "${BODY}" \
    -w '%{http_code}' \
    -X POST 'http://127.0.0.1:7800/aim/v1/enrollment-tokens' \
    -H "@${AUTH_HEADER}" \
    -H 'Content-Type: application/json' \
    -d '{"ttl_seconds":60}'
)"

if [[ ! "${CODE}" =~ ^2[0-9][0-9]$ ]]; then
    echo "Coordinator enrollment authorization self-test FAILED." >&2
    echo "HTTP status: ${CODE}" >&2
    echo "Response:" >&2
    cat "${BODY}" >&2 || true
    echo >&2
    exit 1
fi

python3 - "${BODY}" <<'PY'
import json, sys
with open(sys.argv[1], encoding="utf-8") as f:
    data = json.load(f)
token = data.get("token")
if not isinstance(token, str) or not token.strip():
    raise SystemExit("2xx response did not contain a usable enrollment token")
print("COORDINATOR_ENROLLMENT_AUTH_OK")
PY
