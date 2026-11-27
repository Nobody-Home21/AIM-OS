#!/usr/bin/env bash
# HF25: context-verified, atomic in-place helper upgrade. No Open WebUI restart.
set -euo pipefail
umask 077
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
PATCH="$ROOT/patches/aim-os-node-helper-v05.patch"
NEW_DIAG="$ROOT/bin/aim-os-openwebui-diagnose"
TARGET=/usr/local/sbin/aim-os-node-helper-v05
DIAG=/usr/local/sbin/aim-os-openwebui-diagnose
BACKUP_ROOT=/var/lib/aim-os/hf25-openwebui-backups
usage(){ echo "Usage: sudo bash $0 {--check|--apply|--diagnose} --coordinator | --rollback BACKUP_DIRECTORY"; }
fail(){ printf 'FAIL: %s\n' "$*" >&2; exit 1; }
[[ ${EUID:-$(id -u)} -eq 0 ]] || fail 'Run as root.'
[[ $# -gt 0 ]] || { usage; exit 2; }
ACTION=$1;shift
if [[ "$ACTION" == '--rollback' ]]; then
    [[ $# -eq 1 ]] || { usage; exit 2; }
    DIR="$1"
    [[ -d "$DIR" && ! -L "$DIR" ]] || fail 'Backup directory missing or unsafe.'
    BASE="$(realpath -- "$DIR")"
    case "$BASE" in "$BACKUP_ROOT"/*) ;; *) fail 'Rollback path must be inside managed HF25 backup root.';; esac
    [[ -f "$BASE/aim-os-node-helper-v05" && -f "$BASE/post.sha256" ]] || fail 'Backup is incomplete.'
    POST="$(cat "$BASE/post.sha256")"
    NOW="$(sha256sum "$TARGET" | cut -d ' ' -f 1)"
    [[ "$NOW" == "$POST" ]] || fail 'Installed helper changed since HF25; refusing unsafe rollback.'
    TMP="$(mktemp -p /usr/local/sbin .aim-hf25-rollback.XXXXXXXX)"
    trap 'rm -f "$TMP"' EXIT
    cp -p "$BASE/aim-os-node-helper-v05" "$TMP"
    mv -f "$TMP" "$TARGET"
    if [[ -f "$BASE/diagnostic.preexisting" ]]; then
        install -o root -g root -m 0750 "$BASE/diagnostic.preexisting" "$DIAG"
    else
        rm -f "$DIAG"
    fi
    echo 'PASS: HF25 rolled back atomically. Existing Open WebUI was not restarted.'
    exit 0
fi
case "$ACTION" in --check|--apply|--diagnose) ;; *) usage;exit 2;; esac
[[ $# -eq 1 && "$1" == '--coordinator' ]] || { usage;exit 2; }
[[ -f "$PATCH" && -f "$NEW_DIAG" ]] || fail 'The hotfix archive is incomplete.'
if [[ "$ACTION" == '--diagnose' ]]; then
    exec python3 "$NEW_DIAG"
fi
[[ -f "$TARGET" && ! -L "$TARGET" ]] || fail 'Installed AIM helper is absent or symlinked; no changes made.'
command -v patch >/dev/null || fail 'GNU patch is required; no changes made.'
command -v python3 >/dev/null || fail 'Python 3 is required; no changes made.'
WORK="$(mktemp -d /tmp/aim-hf25-check.XXXXXXXX)"
trap 'rm -rf "$WORK"' EXIT
cp -p "$TARGET" "$WORK/aim-os-node-helper-v05"
if patch --batch --forward --fuzz=0 --silent -d "$WORK" -i "$PATCH"; then
    STATE='patchable'
elif { cp -p "$TARGET" "$WORK/aim-os-node-helper-v05"; patch --batch --reverse --dry-run --fuzz=0 --silent -d "$WORK" -i "$PATCH" >/dev/null 2>&1; }; then
    STATE='already-applied'
else
    fail 'Installed helper differs from context-verified HF24 baseline; leave it unchanged and request a tailored patch.'
fi
if [[ "$STATE" == patchable ]]; then
    python3 - "$WORK/aim-os-node-helper-v05" <<'PY'
import ast, pathlib, sys
p=pathlib.Path(sys.argv[1]);src=p.read_text();ast.parse(src)
assert 'broker-on-demand-no-cache' in src
assert '_openwebui_convergence_lock' in src
PY
else
    python3 - "$TARGET" <<'PY'
import ast, pathlib,sys
p=pathlib.Path(sys.argv[1]);src=p.read_text();ast.parse(src)
assert 'broker-on-demand-no-cache' in src
PY
fi
python3 - "$NEW_DIAG" <<'PY'
import ast,pathlib,sys
ast.parse(pathlib.Path(sys.argv[1]).read_text())
PY
if [[ "$ACTION" == '--check' ]]; then
    echo "PASS: HF25 compatibility and syntax checks passed (state=$STATE); no changes made."
    exit 0
fi
if [[ "$STATE" == already-applied ]]; then
    echo 'PASS: HF25 helper already applied; no service restart.'
    exit 0
fi
mkdir -p "$BACKUP_ROOT"
chmod 0700 "$BACKUP_ROOT"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)-$$"
BACKUP="$BACKUP_ROOT/$STAMP"
mkdir -m 0700 "$BACKUP"
cp -p "$TARGET" "$BACKUP/aim-os-node-helper-v05"
if [[ -f "$DIAG" ]]; then cp -p "$DIAG" "$BACKUP/diagnostic.preexisting"; fi
TMP="$(mktemp -p /usr/local/sbin .aim-hf25-stage.XXXXXXXX)"
trap 'rm -rf "$WORK"; rm -f "$TMP"' EXIT
install -o root -g root -m 0755 "$WORK/aim-os-node-helper-v05" "$TMP"
mv -f "$TMP" "$TARGET"
install -o root -g root -m 0750 "$NEW_DIAG" "$DIAG"
sha256sum "$TARGET" | cut -d ' ' -f 1 > "$BACKUP/post.sha256"
chmod 0600 "$BACKUP/post.sha256"
echo "PASS: HF25 helper updated with no Open WebUI or coordinator restart. Rollback: $BACKUP"
echo 'Read-only diagnostics: sudo /usr/local/sbin/aim-os-openwebui-diagnose'
