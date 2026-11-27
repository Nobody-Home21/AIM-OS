#!/usr/bin/env bash
set -Eeuo pipefail
URL=""; SHA256=""; OUT=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --url) URL="$2"; shift 2 ;;
    --sha256) SHA256="$2"; shift 2 ;;
    --output) OUT="$2"; shift 2 ;;
    -h|--help) echo "Usage: $0 --url OFFICIAL_DEBIAN_ISO_URL --sha256 EXPECTED_SHA256 --output FILE"; exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done
[[ "$URL" == https://* ]] || { echo 'Only HTTPS URLs are accepted.' >&2; exit 2; }
[[ "$SHA256" =~ ^[0-9a-fA-F]{64}$ ]] || { echo 'A 64-hex SHA256 is required.' >&2; exit 2; }
[[ -n "$OUT" ]] || { echo '--output is required.' >&2; exit 2; }
command -v curl >/dev/null || { echo 'curl is required.' >&2; exit 1; }
curl --fail --location --proto '=https' --tlsv1.2 --output "$OUT.part" "$URL"
actual="$(sha256sum "$OUT.part" | awk '{print $1}')"
[[ "${actual,,}" == "${SHA256,,}" ]] || { rm -f "$OUT.part"; echo "SHA256 mismatch: expected=$SHA256 actual=$actual" >&2; exit 1; }
mv "$OUT.part" "$OUT"
echo "Downloaded and verified: $OUT"
