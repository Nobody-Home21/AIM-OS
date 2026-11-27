#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PAYLOAD="$ROOT/payload/AIM-Mesh-v0.15.2-fabric-identity-recovery.zip"
EXPECTED_MESH_PAYLOAD_SHA256="f17726bd7d07d93f812c228b9e429e0bc7e265aa9cec14b8330465ab8efced4a"
[[ -f "$PAYLOAD" ]] || { echo "Bundled AIM Mesh 0.15.2 payload not found: $PAYLOAD" >&2; exit 1; }
command -v sha256sum >/dev/null 2>&1 || { echo "sha256sum is required to verify the AIM HA witness payload." >&2; exit 1; }
actual="$(sha256sum "$PAYLOAD" | awk '{print $1}')"
[[ "$actual" == "$EXPECTED_MESH_PAYLOAD_SHA256" ]] || { echo "Bundled AIM Mesh witness payload integrity mismatch: expected=$EXPECTED_MESH_PAYLOAD_SHA256 actual=$actual" >&2; exit 1; }
command -v unzip >/dev/null 2>&1 || { echo "unzip is required to install the AIM HA witness." >&2; exit 1; }
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
unzip -q "$PAYLOAD" -d "$TMP"
INSTALLER="$(find "$TMP" -maxdepth 4 -type f -name Install-AIMMesh-Witness-Linux.sh -print -quit)"
[[ -n "$INSTALLER" ]] || { echo "AIM Mesh witness installer missing from bundled payload." >&2; exit 1; }
chmod +x "$INSTALLER"
"$INSTALLER" "$@"
