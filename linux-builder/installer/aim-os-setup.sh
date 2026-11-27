#!/usr/bin/env bash
set -Eeuo pipefail
[[ ${EUID:-$(id -u)} == 0 ]] || { echo 'Run as root or with sudo.' >&2; exit 2; }
role='';seed=''
while (($#)); do
  case "$1" in
    --role) role="${2:?role required}";shift 2;;
    --seed) seed="${2:?seed file required}";shift 2;;
    -h|--help) echo 'aim-os-setup [--role orchestrator|collaborator] [--seed /root/setup.json]';exit 0;;
    *) echo "Unknown setup option: $1" >&2;exit 2;;
  esac
done
if [[ -n "$seed" ]]; then
  [[ -z "$role" ]] || { echo '--role and --seed are mutually exclusive.' >&2;exit 2; }
  role="$(python3 - "$seed" <<'PY'
import json,os,stat,sys
p=sys.argv[1];s=os.lstat(p)
if not stat.S_ISREG(s.st_mode) or s.st_uid!=0 or s.st_mode&0o077 or s.st_size>16384:raise SystemExit('Setup seed must be root-owned, regular, mode 0600, and at most 16 KiB')
d=json.load(open(p))
if d.get('schema')!='aim.setup.v59' or set(d)-{'schema','role','limits','scheduling'}:raise SystemExit('Invalid setup seed schema')
if d.get('role') not in {'orchestrator','collaborator'}:raise SystemExit('Invalid setup role')
limits=d.get('limits',{})
if not isinstance(limits,dict) or set(limits)-{'cache_gib','cpu_percent','memory_gib'}:raise SystemExit('Invalid setup limits')
for key,low,high in [('cache_gib',1,1048576),('cpu_percent',1,100),('memory_gib',0,1048576)]:
 if key in limits and (type(limits[key]) is not int or not low<=limits[key]<=high):raise SystemExit('Invalid '+key)
if d.get('scheduling','independent') not in {'independent','distributed'}:raise SystemExit('Invalid scheduling')
print(d['role'])
PY
)"
fi
if [[ -z "$role" ]]; then
  [[ -t 0 ]] || { echo 'Select a role with --role or supply --seed.' >&2;exit 2; }
  printf '\nAIM OS node setup\n1) Orchestrator — Web UI, data, models, apps and agents; no inference\n2) Collaborator — CLI only; AI inference and compute\n'
  read -r -p 'Choose 1 or 2: ' choice
  case "$choice" in 1) role=orchestrator;;2) role=collaborator;;*) echo 'No role selected.';exit 2;;esac
fi
case "$role" in orchestrator|master|coordinator) role=orchestrator;;collaborator|worker|slave) role=collaborator;;*) echo 'Choose orchestrator or collaborator.' >&2;exit 2;;esac
if [[ -f /etc/aim-os/node.json ]]; then
  actual="$(python3 -c 'import json;print(json.load(open("/etc/aim-os/node.json"))["role"])')"
  if [[ "$actual" != "$role" && "$actual" != unconfigured ]]; then
    echo 'For an installed node, drain work and use aim-os-role apply explicitly. Master conversion requires --data-migrated.' >&2;exit 2
  fi
fi
install -d -m 0755 /etc/aim-os
tmp="$(mktemp /etc/aim-os/.requested-role.XXXXXX)"
printf '%s\n' "$role" > "$tmp";chmod 0644 "$tmp";mv -f "$tmp" /etc/aim-os/requested-role
if [[ -n "$seed" ]]; then install -m 0600 "$seed" /etc/aim-os/setup-seed.json;fi
rm -f /etc/issue.d/89-aim-os-role.issue
systemctl start --no-block aim-os-firstboot.service
echo "Selected $role. Track installation with aim-os-bootstrap-status or journalctl -fu aim-os-firstboot."
