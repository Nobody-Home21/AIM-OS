#!/usr/bin/env bash
set -Eeuo pipefail

STATE_DIR=/var/lib/aim-os
STATE_FILE="$STATE_DIR/iso-bootstrap-v45.state"
LOCK=/run/aim-os-firstboot.lock
PAYLOAD=/opt/aim-os/bootstrap/AIM-OS.zip
WORK=/opt/aim-os/bootstrap/release
IMAGE_ROLE="$(cat /etc/aim-os-iso-role 2>/dev/null || echo auto)"
ROLE="$(cat /etc/aim-os/requested-role 2>/dev/null || true)"
# Once installed, the persisted profile wins over stale installation answers.
if [[ -f /etc/aim-os/node.json ]] && command -v python3 >/dev/null; then
    ROLE="$(python3 -c 'import json;print(json.load(open("/etc/aim-os/node.json"))["role"])')"
fi
case "$ROLE" in orchestrator) ROLE=coordinator;;collaborator) ROLE=worker;;coordinator|worker) ;;*) ROLE=unconfigured;;esac
PROFILE="$(cat /etc/aim-os-image-profile 2>/dev/null || echo slim)"
LOCAL_REPO=/opt/aim-os/bootstrap/repo
LOCAL_PACKAGES=/opt/aim-os/bootstrap/packages
LOCAL_SOURCE=/etc/apt/sources.list.d/aimos-slim-local.list
LOCAL_INSTALLER=/usr/local/sbin/aim-os-install-slim-base
NETWORK_REPAIR=/usr/local/sbin/aim-os-network-repair
TRUST_REPAIR=/usr/local/sbin/aim-os-trust-repair
LOCAL_COMPLETE="$STATE_DIR/slim-local-bootstrap.complete"
LOCAL_CRITICAL_COMPLETE="$STATE_DIR/slim-local-bootstrap.critical-complete"
WHEELHOUSE=/opt/aim-os/bootstrap/wheelhouse
WHEELHOUSE_SUMS="$WHEELHOUSE/SHA256SUMS"
AIM_PREFLIGHT=/opt/aim-os/bootstrap/AIM-OS.preflight.json
NETWORK_DRIVER_LIST=/opt/aim-os/bootstrap/packages/network-driver-modules-amd64.list
NETWORK_KERNEL_REBOOT_MARKER="$STATE_DIR/network-kernel-reboot-attempted"
DEBIAN_SUITE='@@DEBIAN_SUITE@@'
DEBIAN_MIRROR='@@DEBIAN_MIRROR@@'

mkdir -p "$STATE_DIR"
if command -v flock >/dev/null 2>&1; then
    exec 9>"$LOCK"
    flock -n 9 || exit 0
else
    mkdir "$LOCK.d" 2>/dev/null || exit 0
    trap 'rmdir "$LOCK.d" 2>/dev/null || true' EXIT
fi

PROGRESS_FILE="$STATE_DIR/iso-bootstrap-v45.progress"
PROGRESS_STARTED="$(date +%s)"
PROGRESS_PID=""
state() {
    local phase="$1" detail="${2:-Stage running; see aim-os-bootstrap-status --diagnose}"
    printf '%s\n' "$phase" > "$STATE_FILE.tmp"
    mv -f "$STATE_FILE.tmp" "$STATE_FILE"
    # This file carries only the public phase label, timestamp and fixed message.
    # Do not include installer command lines, environment variables or credentials.
    printf '%s|%s|%s\n' "$(date -Is)" "$phase" "$detail" > "$PROGRESS_FILE.tmp"
    mv -f "$PROGRESS_FILE.tmp" "$PROGRESS_FILE"
    logger -t aim-os-firstboot -- "$phase - $detail" 2>/dev/null || true
    printf '[AIM OS POST-INSTALL] %s: %s\n' "$phase" "$detail" >/dev/console 2>/dev/null || true
}
stop_progress_heartbeat() {
    if [[ -n "$PROGRESS_PID" ]]; then
        kill "$PROGRESS_PID" 2>/dev/null || true
        wait "$PROGRESS_PID" 2>/dev/null || true
    fi
}
# Long package, NIC, disk and Python phases can be silent for minutes.
# A heartbeat makes progress observable without claiming a percentage or success.
(
    trap - ERR INT TERM HUP EXIT
    while sleep 25; do
        phase="$(cat "$STATE_FILE" 2>/dev/null || echo starting)"
        elapsed=$(( $(date +%s) - PROGRESS_STARTED ))
        case "$phase" in complete|bootstrap-interrupted|bootstrap-unexpected-error) exit 0;; esac
        printf '[AIM OS POST-INSTALL] Still working: %s (%ss elapsed); check aim-os-bootstrap-status --diagnose\n' "$phase" "$elapsed" >/dev/console 2>/dev/null || true
        logger -t aim-os-firstboot-progress -- "still-running phase=$phase elapsed_seconds=$elapsed" 2>/dev/null || true
    done
) &
PROGRESS_PID=$!
trap stop_progress_heartbeat EXIT
state bootstrapping 'Preparing network and offline installation prerequisites'

# Preserve the failing phase and OS-visible exit reason across service timeouts
# and unexpected script errors. No commands, arguments or credentials are logged.
bootstrap_unexpected_error() {
    local rc="$1" line="$2"
    trap - ERR
    printf 'exit=%s line=%s time=%s\n' "$rc" "$line" "$(date -Is)" > "$STATE_DIR/iso-bootstrap-v45.last-error"
    state bootstrap-unexpected-error
    printf 'First-boot bootstrap unexpected error (exit %s at line %s). See journalctl -u aim-os-firstboot and /var/log/aim-os-release-install.log.\n' "$rc" "$line" >&2
    exit "$rc"
}
bootstrap_interrupted() {
    local reason="$1" rc="$2"
    trap - ERR TERM INT HUP
    printf 'signal=%s exit=%s time=%s\n' "$reason" "$rc" "$(date -Is)" > "$STATE_DIR/iso-bootstrap-v45.last-error"
    state bootstrap-interrupted
    exit "$rc"
}
trap 'bootstrap_unexpected_error "$?" "$LINENO"' ERR
trap 'bootstrap_interrupted TERM 143' TERM
trap 'bootstrap_interrupted INT 130' INT
trap 'bootstrap_interrupted HUP 129' HUP



ensure_apt_sources() {
    local bootstrap_mirror="$DEBIAN_MIRROR"
    case "$bootstrap_mirror" in https://*) bootstrap_mirror="http://${bootstrap_mirror#https://}" ;; esac
    mkdir -p /etc/apt/sources.list.d
    cat > /etc/apt/sources.list <<APTNET
# AIM OS managed Debian repositories. The first-boot baseline deliberately uses
# HTTP transport with Debian archive signature verification so CA/clock problems
# cannot deadlock package recovery. aim-os-trust-repair promotes this to HTTPS
# only after certificate validation succeeds.
deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] $bootstrap_mirror $DEBIAN_SUITE main contrib non-free non-free-firmware
deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] $bootstrap_mirror $DEBIAN_SUITE-updates main contrib non-free non-free-firmware
deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] http://deb.debian.org/debian-security $DEBIAN_SUITE-security main contrib non-free non-free-firmware
APTNET
    rm -f /etc/apt/sources.list.d/debian.sources 2>/dev/null || true
}

have_aim_prereqs() {
    local p
    for p in bash coreutils findutils grep sed mawk passwd hostname tar python3 python3-venv python3-pip curl ca-certificates unzip sudo iproute2 openssl util-linux openssh-server; do
        dpkg-query -W -f='${db:Status-Abbrev}' "$p" 2>/dev/null | grep -qx 'ii ' || return 1
    done
    local c
    for c in bash python3 pip3 curl unzip sudo ip tar openssl runuser setpriv; do
        command -v "$c" >/dev/null 2>&1 || return 1
    done
    [[ -s /etc/ssl/certs/ca-certificates.crt ]]
}

has_network_interface() {
    local n
    for n in /sys/class/net/*; do
        [[ -e "$n" ]] || continue
        [[ "$(basename "$n")" == lo ]] && continue
        [[ -e "$n/device" || -d "$n/wireless" ]] || continue
        return 0
    done
    return 1
}

has_ipv4() { command -v ip >/dev/null 2>&1 && ip -4 -o addr show scope global 2>/dev/null | grep -q ' inet '; }

probe_known_network_drivers() {
    [[ -r "$NETWORK_DRIVER_LIST" ]] || return 0
    command -v modprobe >/dev/null 2>&1 || return 0
    local raw module
    while IFS= read -r raw || [[ -n "$raw" ]]; do
        module="${raw%%#*}"
        module="$(printf '%s' "$module" | awk '{$1=$1; print}')"
        [[ -n "$module" ]] || continue
        modprobe "$module" >/dev/null 2>&1 || true
    done < "$NETWORK_DRIVER_LIST"
}

recover_network_hardware() {
    # r27: use PCI/USB modaliases first, then a broad in-kernel fallback module
    # contract covering Intel, Realtek, Broadcom, NVIDIA/Mellanox, common OEM
    # chipsets, VMware, VirtualBox, Hyper-V, Xen, and virtio networking.
    if command -v modprobe >/dev/null 2>&1; then
        local d class alias iface_class
        for d in /sys/bus/pci/devices/*; do
            [[ -d "$d" ]] || continue
            class="$(cat "$d/class" 2>/dev/null || true)"
            case "$class" in 0x02*) ;; *) continue ;; esac
            alias="$(cat "$d/modalias" 2>/dev/null || true)"
            [[ -n "$alias" ]] && modprobe "$alias" >/dev/null 2>&1 || true
        done
        for d in /sys/bus/usb/devices/*:*; do
            [[ -d "$d" ]] || continue
            iface_class="$(cat "$d/bInterfaceClass" 2>/dev/null || true)"
            case "$iface_class" in 02|0a|e0|ff) ;; *) continue ;; esac
            alias="$(cat "$d/modalias" 2>/dev/null || true)"
            [[ -n "$alias" ]] && modprobe "$alias" >/dev/null 2>&1 || true
        done
        probe_known_network_drivers
    fi
    if command -v udevadm >/dev/null 2>&1; then
        udevadm trigger --subsystem-match=pci --action=add >/dev/null 2>&1 || true
        udevadm trigger --subsystem-match=usb --action=add >/dev/null 2>&1 || true
        udevadm trigger --subsystem-match=net --action=add >/dev/null 2>&1 || true
        udevadm settle --timeout=8 >/dev/null 2>&1 || true
    fi
}

maybe_reboot_for_network_kernel() {
    [[ -f "$NETWORK_KERNEL_REBOOT_MARKER" ]] && return 1
    [[ -d /lib/modules ]] || return 1
    local current newest
    current="$(uname -r)"
    newest="$(find /lib/modules -mindepth 1 -maxdepth 1 -type d -printf '%f\n' 2>/dev/null | sort -V | tail -n1 || true)"
    [[ -n "$newest" && "$newest" != "$current" ]] || return 1
    : > "$NETWORK_KERNEL_REBOOT_MARKER"
    state "rebooting-for-network-kernel-$newest"
    systemctl reboot >/dev/null 2>&1 || return 1
    return 0
}

activate_base_network() {
    # Networking must not depend on the local package transaction succeeding.
    # r27 also re-probes network hardware so newly installed firmware can make a
    # previously invisible adapter appear without requiring another reboot.
    if ! has_network_interface; then recover_network_hardware; fi
    systemctl daemon-reload >/dev/null 2>&1 || true
    systemctl unmask systemd-networkd.service >/dev/null 2>&1 || true
    systemctl enable systemd-networkd.service >/dev/null 2>&1 || true
    systemctl start systemd-networkd.service >/dev/null 2>&1 || true

    if command -v ip >/dev/null 2>&1; then
        local n iface
        for n in /sys/class/net/*; do
            [[ -e "$n" ]] || continue
            iface="$(basename "$n")"
            [[ "$iface" == lo ]] && continue
            ip link set dev "$iface" up >/dev/null 2>&1 || true
        done
    fi

    if ! has_ipv4 && command -v networkctl >/dev/null 2>&1; then
        networkctl reload >/dev/null 2>&1 || true
        local n iface
        for n in /sys/class/net/*; do
            [[ -e "$n" ]] || continue
            iface="$(basename "$n")"
            [[ "$iface" == lo ]] && continue
            networkctl reconfigure "$iface" >/dev/null 2>&1 || true
        done
    fi
}

collect_dhcp_dns() {
    local f dns item
    for f in /run/systemd/netif/leases/*; do
        [[ -r "$f" ]] || continue
        while IFS= read -r dns; do
            dns="${dns#DNS=}"
            for item in $dns; do
                [[ "$item" =~ ^[0-9A-Fa-f:.]+$ ]] && printf '%s\n' "$item"
            done
        done < <(grep '^DNS=' "$f" 2>/dev/null || true)
    done | awk '!seen[$0]++'
}

dns_works() {
    timeout 6s getent ahostsv4 deb.debian.org >/dev/null 2>&1
}

repair_dns() {
    if [[ -x "$NETWORK_REPAIR" ]]; then
        "$NETWORK_REPAIR" >/dev/null 2>&1 || true
        return 0
    fi

    # Prefer DHCP-provided DNS through systemd-resolved. If the resolver daemon or
    # stub path is unavailable, retain a conventional resolv.conf built from the
    # networkd lease. Public resolvers are a last-resort fallback only when DHCP
    # supplied no DNS servers at all.
    systemctl daemon-reload >/dev/null 2>&1 || true
    if systemctl cat systemd-resolved.service >/dev/null 2>&1; then
        systemctl unmask systemd-resolved.service >/dev/null 2>&1 || true
        systemctl enable systemd-resolved.service >/dev/null 2>&1 || true
        systemctl restart systemd-resolved.service >/dev/null 2>&1 || true
        # Restart networkd after resolved so existing DHCP lease DNS is republished.
        systemctl restart systemd-networkd.service >/dev/null 2>&1 || true
        sleep 1
        if systemctl is-active --quiet systemd-resolved.service && [[ -e /run/systemd/resolve/stub-resolv.conf ]]; then
            rm -f /etc/resolv.conf
            ln -s /run/systemd/resolve/stub-resolv.conf /etc/resolv.conf
            dns_works && return 0
        fi
        if [[ -s /run/systemd/resolve/resolv.conf ]]; then
            rm -f /etc/resolv.conf
            ln -s /run/systemd/resolve/resolv.conf /etc/resolv.conf
            dns_works && return 0
        fi
    fi

    local dns_servers=() d
    while IFS= read -r d; do [[ -n "$d" ]] && dns_servers+=("$d"); done < <(collect_dhcp_dns)
    if ((${#dns_servers[@]} == 0)); then
        dns_servers=(1.1.1.1 8.8.8.8 9.9.9.9)
    fi
    rm -f /etc/resolv.conf
    : > /etc/resolv.conf
    for d in "${dns_servers[@]}"; do printf 'nameserver %s\n' "$d" >> /etc/resolv.conf; done
    chmod 0644 /etc/resolv.conf
}

apt_online() {
    if [[ -x "$TRUST_REPAIR" ]]; then "$TRUST_REPAIR" >/dev/null 2>&1 || true; fi
    timeout 45s apt-get -o Acquire::Retries=0 -o Acquire::http::Timeout=12 -o Acquire::https::Timeout=12 update >/var/log/aim-os-apt-update.log 2>&1
}

install_local_runtime() {
    [[ -x "$LOCAL_INSTALLER" ]] || return 1
    [[ -s "$LOCAL_REPO/Packages.gz" && -s "$LOCAL_REPO/SHA256SUMS" ]] || return 1
    [[ -s "$LOCAL_PACKAGES/slim-core.txt" ]] || return 1
    "$LOCAL_INSTALLER" / /opt/aim-os/bootstrap --critical-only
}

activate_local_services() {
    activate_base_network
    systemctl daemon-reload >/dev/null 2>&1 || true

    # Offline control setup must not wait for external DNS/TLS probes.
    systemctl enable --now ssh.service >/dev/null 2>&1 || true
    if systemctl cat open-vm-tools.service >/dev/null 2>&1; then
        systemctl enable --now open-vm-tools.service >/dev/null 2>&1 || true
    fi
    systemctl enable --now aim-os-wifi-autostart.service >/dev/null 2>&1 || true
    systemctl enable --now aim-os-zram.service >/dev/null 2>&1 || true
}

install_prereqs_online() {
    export DEBIAN_FRONTEND=noninteractive
    timeout 15m apt-get -y -o DPkg::Lock::Timeout=120 -o APT::Install-Recommends=false -o APT::Install-Suggests=false -o Dpkg::Options::=--force-confold install \
        bash coreutils findutils grep sed mawk passwd hostname tar \
        python3 python3-venv python3-pip curl ca-certificates unzip sudo iproute2 openssl util-linux openssh-server \
        >/var/log/aim-os-prereqs.log 2>&1
}

if [[ -f /etc/machine-id ]] && [[ ! -s /etc/machine-id ]]; then systemd-machine-id-setup >/dev/null 2>&1 || true; fi

if [[ -s /opt/aim-os/bootstrap/runtime/SHA256SUMS ]]; then
    (cd /opt/aim-os/bootstrap/runtime && sha256sum -c SHA256SUMS >/dev/null) || { state offline-runtime-integrity-failed; exit 1; }
fi

if [[ -f "$STATE_DIR/iso-bootstrap-v45.complete" ]]; then state complete; exit 0; fi

verify_wheelhouse() {
    [[ -d "$WHEELHOUSE" && -s "$WHEELHOUSE_SUMS" && -s "$WHEELHOUSE/wheelhouse-info.json" ]] || return 1
    (cd "$WHEELHOUSE" && sha256sum -c SHA256SUMS >/dev/null 2>&1) || return 1
    local n payload_sha
    n="$(find "$WHEELHOUSE" -maxdepth 1 -type f -name '*.whl' | wc -l | tr -d ' ')"
    [[ "$n" =~ ^[0-9]+$ && "$n" -ge 10 ]] || return 1
    [[ -s "$PAYLOAD" ]] || return 1
    payload_sha="$(sha256sum "$PAYLOAD" | awk '{print $1}')"
    python3 - "$WHEELHOUSE/wheelhouse-info.json" "$payload_sha" <<'PY' >/dev/null 2>&1
import json,sys
info=json.load(open(sys.argv[1],encoding='utf-8'))
assert info.get('offline_install_validated') is True
assert info.get('aim_payload_sha256') == sys.argv[2]
assert int(info.get('wheel_count') or 0) >= 10
PY
}

prepare_aim_release() {
    rm -rf "$WORK"
    mkdir -p "$WORK"
    unzip -q "$PAYLOAD" -d "$WORK" || return 1
    local preferred="" candidate=""
    AIM_INSTALLER=""
    if [[ -s "$AIM_PREFLIGHT" ]]; then
        preferred="$(python3 - "$AIM_PREFLIGHT" <<'PY' 2>/dev/null || true
import json,sys
try:
    print(json.load(open(sys.argv[1],encoding='utf-8')).get('preferred_installer',''))
except Exception:
    pass
PY
)"
        if [[ -n "$preferred" && -f "$WORK/$preferred" ]]; then
            AIM_INSTALLER="$WORK/$preferred"
        fi
    fi
    if [[ -z "$AIM_INSTALLER" ]]; then
        candidate="$(find "$WORK" -type f -path '*/installers/linux/Install-AIMOS-0.8-Linux.sh' -print -quit 2>/dev/null || true)"
        [[ -n "$candidate" ]] || candidate="$(find "$WORK" -type f -name 'Install-Linux.sh' -print -quit 2>/dev/null || true)"
        AIM_INSTALLER="$candidate"
    fi
    [[ -n "$AIM_INSTALLER" && -f "$AIM_INSTALLER" ]] || return 1
    chmod 0755 "$AIM_INSTALLER" 2>/dev/null || true
    return 0
}

validate_control_center() {
    systemctl daemon-reload >/dev/null 2>&1 || true
    systemctl cat aim-mesh-coordinator.service >/dev/null 2>&1 || return 1
    systemctl enable aim-mesh-coordinator.service >/dev/null 2>&1 || true
    systemctl start aim-mesh-coordinator.service >/dev/null 2>&1 || true
    local deadline=$((SECONDS+90))
    while ((SECONDS<deadline)); do
        if ss -ltn 2>/dev/null | grep -Eq ':7800[[:space:]]' && curl --noproxy '*' -fsS --connect-timeout 1 --max-time 2 http://127.0.0.1:7800/control >/dev/null 2>&1; then
            return 0
        fi
        sleep 1
    done
    systemctl status aim-mesh-coordinator.service --no-pager -l >>/var/log/aim-os-release-install.log 2>&1 || true
    journalctl -u aim-mesh-coordinator.service -n 150 --no-pager >>/var/log/aim-os-release-install.log 2>&1 || true
    return 1
}

ensure_apt_sources
activate_base_network

# Only the control-plane critical tier is a hard gate. Hardware, diagnostics,
# Wi-Fi, extended trust, firmware and microcode are independently convergent.
if [[ "$PROFILE" == slim && ! -f "$LOCAL_CRITICAL_COMPLETE" ]]; then
    state installing-local-slim-critical-runtime 'Installing verified critical Debian packages; this may take several minutes' 
    if install_local_runtime && [[ -f "$LOCAL_CRITICAL_COMPLETE" ]]; then
        if [[ -f "$LOCAL_COMPLETE" ]]; then state local-slim-baseline-complete; else state local-slim-critical-ready-baseline-pending; fi
    else
        activate_base_network
        ensure_apt_sources
        state local-slim-critical-install-failed-online-recovery
    fi
fi

# If firmware/Wi-Fi is needed for the first address, finish the full local
# baseline now. Otherwise optional hardware/tools converge after portal readiness.
if ! has_ipv4 && [[ "$PROFILE" == slim && -x "$LOCAL_INSTALLER" && ! -f "$LOCAL_COMPLETE" ]]; then
    state installing-local-network-recovery-baseline 'Detecting NICs and installing optional firmware required for networking' 
    "$LOCAL_INSTALLER" / /opt/aim-os/bootstrap || true
fi
activate_local_services
ensure_apt_sources

if ! have_aim_prereqs; then
    if ! has_network_interface; then maybe_reboot_for_network_kernel && exit 0; state waiting-network-no-interface; exit 0; fi
    if ! has_ipv4; then state waiting-network-dhcp; exit 0; fi
    repair_dns
    state checking-repository-for-critical-runtime
    if ! apt_online; then state waiting-repository-for-critical-runtime; exit 0; fi
    state installing-critical-prerequisites-online
    install_prereqs_online || { state critical-prerequisite-install-failed; exit 0; }
    have_aim_prereqs || { state critical-prerequisite-verification-failed; exit 0; }
    activate_local_services
    ensure_apt_sources
fi

if [[ "$ROLE" == unconfigured ]]; then
    mkdir -p /etc/issue.d
    printf '\nAIM OS role is not selected. Log in as root and run aim-os-setup.\nNo Web UI or inference service is active.\n' > /etc/issue.d/89-aim-os-role.issue
    state waiting-for-explicit-node-role
    exit 0
fi

[[ -f "$PAYLOAD" ]] || { state missing-embedded-aim-payload; exit 0; }
sha256sum -c /opt/aim-os/bootstrap/AIM-OS.zip.sha256 >/dev/null 2>&1 || { state embedded-payload-integrity-failed; exit 0; }
prepare_aim_release || { state invalid-aim-payload-layout; exit 0; }

if ! has_network_interface; then maybe_reboot_for_network_kernel && exit 0; state waiting-network-no-interface; exit 0; fi
if ! has_ipv4; then state waiting-network-address-for-aim; exit 0; fi

advertise="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src"){print $(i+1); exit}}' || true)"
if [[ -z "$advertise" ]]; then advertise="$(ip -4 -o addr show scope global 2>/dev/null | awk 'NR==1{split($4,a,"/"); print a[1]}' || true)"; fi
[[ -n "$advertise" ]] || { state waiting-network-address-for-aim; exit 0; }

# Prefer the builder-proven wheelhouse. This removes PyPI/DNS/TLS from the
# critical first-boot path while preserving an online recovery path if media
# corruption is detected after installation.
if verify_wheelhouse; then
    export PIP_NO_INDEX=1
    export PIP_FIND_LINKS="$WHEELHOUSE"
    export PIP_DISABLE_PIP_VERSION_CHECK=1
    export PIP_NO_CACHE_DIR=1
    export PIP_DEFAULT_TIMEOUT=15 PIP_RETRIES=1
    state installing-aim-os-offline-wheelhouse 'Installing AIM Mesh and Control Center from offline wheels; logs: /var/log/aim-os-release-install.log' 
else
    unset PIP_NO_INDEX PIP_FIND_LINKS || true
    export PIP_DISABLE_PIP_VERSION_CHECK=1
    repair_dns
    state aim-wheelhouse-invalid-checking-online-recovery
    if ! apt_online; then state waiting-online-recovery-for-aim-wheelhouse; exit 0; fi
    state installing-aim-os-online-recovery 'Offline Python bundle unavailable; attempting validated online installation' 
fi

# HF7 installs the selected profile directly; there is no temporary Solo service.
INSTALL_ROLE="$ROLE"
printf '\n--- AIM install attempt %s ---\n' "$(date -Is)" >>/var/log/aim-os-release-install.log
if (cd "$(dirname "$AIM_INSTALLER")" && bash "$AIM_INSTALLER" --role "$INSTALL_ROLE" --name "$(hostname -s)" --advertise-host "$advertise") >>/var/log/aim-os-release-install.log 2>&1; then
    if [[ "$ROLE" == coordinator ]]; then
        state ensuring-first-run-admin-bootstrap 'Configuring initial administrator access; not yet complete' 
        /usr/local/sbin/aim-os-node-helper-v05 security admin-bootstrap-ensure >>/var/log/aim-os-release-install.log 2>&1 || { state aim-admin-bootstrap-staging-failed;exit 0; }
        state converging-aim-coordinator-ssh-policy
        /usr/local/sbin/aim-os-node-helper-v05 security ssh-role-default >>/var/log/aim-os-release-install.log 2>&1 || { state aim-coordinator-ssh-policy-failed;exit 0; }
        /usr/local/sbin/aim-os-node-helper-v05 security ssh-status 2>/dev/null | python3 -c 'import json,sys;x=json.load(sys.stdin);assert x.get("valid") and x.get("root_password_login_enabled") and x.get("password_login_usable") and x.get("root_key_login_enabled") and x.get("password_method_offered") and x.get("authentication_methods")=="any" and x.get("global_password_authentication") is False' || { state aim-coordinator-ssh-policy-verification-failed;exit 0; }
        state checking-control-center-readiness 'Waiting for HTTP 200 from the local coordinator on TCP 7800'
        if ! validate_control_center; then state aim-control-plane-validation-failed;exit 0;fi
        printf 'http://%s:7800/control\n' "$advertise" > "$STATE_DIR/control-center.ready"
    fi
    if [[ -f /etc/aim-os/setup-seed.json ]]; then
        mapfile -t role_options < <(python3 - <<'PYSEED'
import json
s=json.load(open('/etc/aim-os/setup-seed.json'))
for k,v in (s.get('limits') or {}).items():print('--'+k.replace('_','-'));print(v)
if s.get('scheduling'):print('--scheduling');print(s['scheduling'])
PYSEED
)
        /usr/local/sbin/aim-os-role apply "$([[ "$ROLE" == worker ]] && echo collaborator || echo orchestrator)" --no-start "${role_options[@]}" >>/var/log/aim-os-release-install.log 2>&1 || { state role-seed-application-failed;exit 0; }
    fi
    state verifying-node-role 'Checking service role and deployment invariants before finalizing'
    /usr/local/sbin/aim-os-role verify >>/var/log/aim-os-release-install.log 2>&1 || { state role-verification-failed;exit 0; }
    touch "$STATE_DIR/iso-bootstrap-v45.complete"
    # The temporary ISO-only message must not remain after core readiness.
    rm -f /etc/issue.d/88-aim-os-install-progress.issue 2>/dev/null || true
    rm -f "$STATE_DIR/iso-bootstrap-v45.last-error"
    if [[ -f "$LOCAL_COMPLETE" ]]; then
        state complete 'Core ready; full local baseline complete'
    else
        state complete 'Core ready; optional hardware/baseline installation continues under aim-os-update.timer'
    fi
    if [[ -f "$LOCAL_COMPLETE" ]]; then
        rm -f "$LOCAL_SOURCE" >/dev/null 2>&1 || true
        rm -rf "$LOCAL_REPO" "$LOCAL_PACKAGES" >/dev/null 2>&1 || true
    fi
    rm -rf "$WORK" >/dev/null 2>&1 || true
    apt-get clean >/dev/null 2>&1 || true
    rm -rf /var/lib/apt/lists/* >/dev/null 2>&1 || true
    ensure_apt_sources
    if [[ -x "$TRUST_REPAIR" ]]; then "$TRUST_REPAIR" >/dev/null 2>&1 || true;fi
    systemctl enable --now aim-os-update.timer >/dev/null 2>&1 || true
    systemctl disable --now aim-os-firstboot.timer >/dev/null 2>&1 || true
    systemctl disable aim-os-firstboot.service >/dev/null 2>&1 || true
    exit 0
fi
state aim-install-retryable-failure
logger -t aim-os-firstboot -- "Installer failed; see /var/log/aim-os-release-install.log" 2>/dev/null || true
exit 0
