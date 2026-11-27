#!/usr/bin/env bash
# AIM OS HF26-R2: verified HF24/HF25 to HF26 upgrade for coordinator helper.
# Installs the same HF26 runtime payload as HF26-R1; no model/key/data changes.
set -euo pipefail
umask 077
MODE=''; ACTION=''; BACKUP=''
usage() {
  echo 'Usage: sudo bash Apply-HF26-Sanity.sh --check|--apply --coordinator|--worker' >&2
  echo '       sudo bash Apply-HF26-Sanity.sh --rollback BACKUP_DIRECTORY --coordinator|--worker' >&2
  exit 2
}
while [ "$#" -gt 0 ]; do
  case "$1" in
    --check|--apply) [ -z "$ACTION" ] || usage; ACTION="$1" ;;
    --rollback) [ -z "$ACTION" ] && [ "$#" -ge 2 ] || usage; ACTION='--rollback'; BACKUP="$2"; shift ;;
    --coordinator|--worker) [ -z "$MODE" ] || usage; MODE="${1#--}" ;;
    *) usage ;;
  esac
  shift
done
[ "$(id -u)" -eq 0 ] || { echo 'ERROR: root required' >&2; exit 1; }
[ -n "$ACTION" ] && [ -n "$MODE" ] || usage
HERE=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)
SITE=$(/opt/aim-mesh/.venv/bin/python - <<'PYCODE'
import pathlib,aim_mesh
print(pathlib.Path(aim_mesh.__file__).resolve().parent)
PYCODE
)
[ -d "$SITE" ] || { echo 'ERROR: AIM Mesh site unavailable' >&2; exit 1; }
BACKUPS=/var/lib/aim-os/hf26-sanity-backups
STREAM_TARGET="$SITE/streaming_v56.py"
HELPER_TARGET=/usr/local/sbin/aim-os-node-helper-v05
HF24_HELPER='375d292045b1436b0260c9f9922c88e785e54eb8f06772e2e64e13b0465051f5'
HF25_HELPER='1dab01393dec1fcbbbaa0a64a1b754a874704afc3a32bf5907db9edc09d6366c'
HF26_HELPER='e502b09a32bdfa4ec732f277b234a5d32c3ec5095094a6148a43999e8cb3c5a6'
HF25_STREAM='903e5570fae70e219d23ade82a3beab2de415deeffcd666fed360ce89dbd1aab'
HF26_STREAM='5fe9174f0f4b8f9da6dc01bfe2063aff19559448770abfa285eec52a14859760'
HF25_PATCH='a4ffdb4022e230e123c9e1a7139f8582158ca41570cf54551add37e8fd50b96f'
sha() { sha256sum -- "$1" | cut -d' ' -f1; }
fail() { echo "FAIL: $*; no live changes made" >&2; exit 1; }
syntax() {
  /opt/aim-mesh/.venv/bin/python - "$1" <<'PYCODE'
import ast, pathlib, sys
p=pathlib.Path(sys.argv[1]); ast.parse(p.read_text(encoding='utf-8'),filename=str(p))
PYCODE
}
regular_file() { [ -f "$1" ] && [ ! -L "$1" ]; }
known_stream() { [ "$1" = "$HF25_STREAM" ] || [ "$1" = "$HF26_STREAM" ]; }
known_helper() { [ "$1" = "$HF24_HELPER" ] || [ "$1" = "$HF25_HELPER" ] || [ "$1" = "$HF26_HELPER" ]; }
verify_hf24_path() {
  # Reconstruct HF25 from the exact verified HF24 file, never just trust a hash allowlist.
  local work result
  command -v patch >/dev/null 2>&1 || { echo 'FAIL: GNU patch is required for HF24 transition' >&2; return 1; }
  work=$(mktemp -d /tmp/aim-hf26r2-check.XXXXXXXX) || return 1
  cp -p -- "$HELPER_TARGET" "$work/aim-os-node-helper-v05" || { rm -rf -- "$work"; return 1; }
  if ! patch --batch --forward --fuzz=0 --silent -d "$work" -i "$HERE/patches/hf24-to-hf25-helper.patch"; then
    rm -rf -- "$work"; echo 'FAIL: HF24 to HF25 context patch failed' >&2; return 1
  fi
  result=$(sha "$work/aim-os-node-helper-v05")
  if [ "$result" != "$HF25_HELPER" ]; then
    rm -rf -- "$work"; echo 'FAIL: HF24 to HF25 transition does not match known HF25 helper' >&2; return 1
  fi
  syntax "$work/aim-os-node-helper-v05" || { rm -rf -- "$work"; return 1; }
  rm -rf -- "$work"
  echo 'PASS: exact HF24 helper safely transitions to verified HF25 baseline'
}
check_payload() {
  regular_file "$HERE/py/streaming_v56.py" || fail 'HF26 streaming payload missing or symlinked'
  [ "$(sha "$HERE/py/streaming_v56.py")" = "$HF26_STREAM" ] || fail 'HF26 streaming payload checksum mismatch'
  syntax "$HERE/py/streaming_v56.py"
  if [ "$MODE" = coordinator ]; then
    regular_file "$HERE/bin/aim-os-node-helper-v05" || fail 'HF26 privileged helper payload missing or symlinked'
    [ "$(sha "$HERE/bin/aim-os-node-helper-v05")" = "$HF26_HELPER" ] || fail 'HF26 helper payload checksum mismatch'
    syntax "$HERE/bin/aim-os-node-helper-v05"
    regular_file "$HERE/patches/hf24-to-hf25-helper.patch" || fail 'HF25 transition patch missing'
    [ "$(sha "$HERE/patches/hf24-to-hf25-helper.patch")" = "$HF25_PATCH" ] || fail 'HF25 transition patch checksum mismatch'
  fi
}
INSTALLED_STREAM=''; INSTALLED_HELPER=''
check_installed() {
  regular_file "$STREAM_TARGET" || fail 'installed streaming_v56.py missing or symlinked'
  INSTALLED_STREAM=$(sha "$STREAM_TARGET")
  known_stream "$INSTALLED_STREAM" || fail "streaming_v56.py unexpected checksum $INSTALLED_STREAM"
  echo "PASS: streaming_v56.py is known ($([ "$INSTALLED_STREAM" = "$HF26_STREAM" ] && echo HF26 || echo HF25))"
  if [ "$MODE" = coordinator ]; then
    regular_file "$HELPER_TARGET" || fail 'installed privileged helper missing or symlinked'
    INSTALLED_HELPER=$(sha "$HELPER_TARGET")
    known_helper "$INSTALLED_HELPER" || fail "aim-os-node-helper-v05 unexpected checksum $INSTALLED_HELPER"
    if [ "$INSTALLED_HELPER" = "$HF24_HELPER" ]; then
      verify_hf24_path || fail 'HF24 helper could not be validated against HF25 patch'
    fi
    echo "PASS: privileged helper is recognized ($([ "$INSTALLED_HELPER" = "$HF24_HELPER" ] && echo HF24 || { [ "$INSTALLED_HELPER" = "$HF25_HELPER" ] && echo HF25 || echo HF26; }))"
  fi
}
copy_atomic() {
  local src="$1" dst="$2" perms="$3" tmp
  tmp=$(mktemp "${dst}.hf26r2.XXXXXXXX") || return 1
  if ! install -o root -g root -m "$perms" -- "$src" "$tmp"; then rm -f -- "$tmp"; return 1; fi
  if ! mv -f -- "$tmp" "$dst"; then rm -f -- "$tmp"; return 1; fi
}
unit() { if [ "$MODE" = coordinator ]; then echo 'aim-mesh-coordinator.service'; else echo 'aim-mesh-agent.service'; fi; }
restart_if_active() {
  if systemctl is-active --quiet "$(unit)"; then
    systemctl restart "$(unit)"
    systemctl is-active --quiet "$(unit)"
  fi
}
lock_install() {
  mkdir -p /run/lock
  exec 9>/run/lock/aim-os-hf26-sanity.lock
  flock -x 9
}
check_payload
if [ "$ACTION" = '--rollback' ]; then
  lock_install
  [ -n "$BACKUP" ] || usage
  resolved=$(realpath -e -- "$BACKUP")
  case "$resolved" in "$BACKUPS"/*) ;; *) fail 'rollback path outside HF26 backup directory' ;; esac
  regular_file "$resolved/role" || fail 'rollback role metadata missing'
  [ "$(cat "$resolved/role")" = "$MODE" ] || fail 'rollback role mismatch'
  regular_file "$resolved/streaming_v56.py" || fail 'rollback streaming backup missing'
  regular_file "$resolved/stream.pre.sha256" || fail 'rollback streaming checksum missing'
  regular_file "$resolved/stream.post.sha256" || fail 'rollback streaming post-checksum missing'
  stream_pre=$(cat "$resolved/stream.pre.sha256")
  stream_post=$(cat "$resolved/stream.post.sha256")
  known_stream "$stream_pre" || fail 'unknown rollback streaming baseline'
  [ "$stream_post" = "$HF26_STREAM" ] || fail 'rollback post-stream checksum invalid'
  [ "$(sha "$resolved/streaming_v56.py")" = "$stream_pre" ] || fail 'rollback streaming backup corrupted'
  [ "$(sha "$STREAM_TARGET")" = "$stream_post" ] || fail 'installed stream differs from expected post-update version'
  if [ "$MODE" = coordinator ]; then
    for n in aim-os-node-helper-v05 helper.pre.sha256 helper.post.sha256; do regular_file "$resolved/$n" || fail "rollback $n missing"; done
    helper_pre=$(cat "$resolved/helper.pre.sha256")
    helper_post=$(cat "$resolved/helper.post.sha256")
    known_helper "$helper_pre" || fail 'unknown helper rollback baseline'
    [ "$helper_post" = "$HF26_HELPER" ] || fail 'rollback post-helper checksum invalid'
    [ "$(sha "$resolved/aim-os-node-helper-v05")" = "$helper_pre" ] || fail 'rollback helper backup corrupted'
    [ "$(sha "$HELPER_TARGET")" = "$helper_post" ] || fail 'installed helper differs from expected post-update version'
    syntax "$resolved/aim-os-node-helper-v05"
  fi
  syntax "$resolved/streaming_v56.py"
  copy_atomic "$resolved/streaming_v56.py" "$STREAM_TARGET" 0644
  if [ "$MODE" = coordinator ]; then copy_atomic "$resolved/aim-os-node-helper-v05" "$HELPER_TARGET" 0755; fi
  restart_if_active
  echo "PASS: restored verified original $MODE modules from $resolved"
  exit 0
fi
check_installed
if [ "$ACTION" = '--check' ]; then echo 'PASS: HF26-R2 compatibility, transition and syntax verified; no live modules changed'; exit 0; fi
lock_install
check_installed
if [ "$INSTALLED_STREAM" = "$HF26_STREAM" ] && { [ "$MODE" = worker ] || [ "$INSTALLED_HELPER" = "$HF26_HELPER" ]; }; then
  echo 'PASS: HF26 already installed; no files modified'
  exit 0
fi
mkdir -p "$BACKUPS"
chmod 0700 "$BACKUPS"
B="$BACKUPS/$(date -u +%Y%m%dT%H%M%SZ)-$$"
mkdir -m 0700 -- "$B"
cp -p -- "$STREAM_TARGET" "$B/streaming_v56.py"
printf '%s\n' "$MODE" > "$B/role"
printf '%s\n' "$INSTALLED_STREAM" > "$B/stream.pre.sha256"
printf '%s\n' "$HF26_STREAM" > "$B/stream.post.sha256"
if [ "$MODE" = coordinator ]; then
  cp -p -- "$HELPER_TARGET" "$B/aim-os-node-helper-v05"
  printf '%s\n' "$INSTALLED_HELPER" > "$B/helper.pre.sha256"
  printf '%s\n' "$HF26_HELPER" > "$B/helper.post.sha256"
fi
chmod 0600 "$B"/*
rollback_on_error() {
  local status=$?
  trap - EXIT
  if [ "$status" -ne 0 ]; then
    echo "ERROR: HF26-R2 update failed; restoring previous modules from $B" >&2
    copy_atomic "$B/streaming_v56.py" "$STREAM_TARGET" 0644 || :
    if [ "$MODE" = coordinator ]; then copy_atomic "$B/aim-os-node-helper-v05" "$HELPER_TARGET" 0755 || :; fi
    restart_if_active || :
  fi
  exit "$status"
}
trap rollback_on_error EXIT
if [ "$INSTALLED_STREAM" != "$HF26_STREAM" ]; then copy_atomic "$HERE/py/streaming_v56.py" "$STREAM_TARGET" 0644; fi
if [ "$MODE" = coordinator ] && [ "$INSTALLED_HELPER" != "$HF26_HELPER" ]; then copy_atomic "$HERE/bin/aim-os-node-helper-v05" "$HELPER_TARGET" 0755; fi
[ "$(sha "$STREAM_TARGET")" = "$HF26_STREAM" ] || { echo 'ERROR: stream post-copy checksum mismatch' >&2; exit 1; }
syntax "$STREAM_TARGET"
if [ "$MODE" = coordinator ]; then
  [ "$(sha "$HELPER_TARGET")" = "$HF26_HELPER" ] || { echo 'ERROR: helper post-copy checksum mismatch' >&2; exit 1; }
  syntax "$HELPER_TARGET"
fi
restart_if_active
trap - EXIT
printf 'PASS: HF26-R2 installed for %s; previous version preserved at: %s\n' "$MODE" "$B"
