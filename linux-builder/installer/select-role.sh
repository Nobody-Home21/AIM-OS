#!/bin/sh
set -eu
mkdir -p /var/lib/aimos-installer
role=''
for arg in $(cat /proc/cmdline); do
    case "$arg" in aim_node_role=orchestrator) role=orchestrator;;aim_node_role=collaborator) role=collaborator;;esac
done
if [ -z "$role" ] && [ -f /usr/share/debconf/confmodule ] && command -v debconf-loadtemplate >/dev/null 2>&1; then
    debconf-loadtemplate aim-os /cdrom/aimos/installer/role.templates
    . /usr/share/debconf/confmodule
    db_input critical aim-os/node-role || true
    db_go || true
    db_get aim-os/node-role || true
    case "${RET:-}" in Orchestrator*) role=orchestrator;;Collaborator*) role=collaborator;;esac
fi
case "$role" in orchestrator|collaborator) printf '%s\n' "$role" >/var/lib/aimos-installer/node-role;;
    *) printf '%s\n' unconfigured >/var/lib/aimos-installer/node-role;;esac
