#!/usr/bin/env bash
set -Eeuo pipefail

LOG=/var/log/aim-os-network-repair.log
STATE_DIR=/var/lib/aim-os
STATE_FILE="$STATE_DIR/network-dns.state"
RESOLVED_DROPIN=/etc/systemd/resolved.conf.d/60-aim-os.conf

mkdir -p "$STATE_DIR" /var/log /etc/systemd/resolved.conf.d

log() {
    local line="AIM-NET: $*"
    printf '%s\n' "$line" >>"$LOG" 2>/dev/null || true
    logger -t aim-os-network-repair -- "$*" 2>/dev/null || true
}

state() {
    printf '%s\n' "$1" >"$STATE_FILE.tmp" 2>/dev/null || true
    mv -f "$STATE_FILE.tmp" "$STATE_FILE" 2>/dev/null || true
    log "$1"
}

valid_dns_token() {
    [[ "$1" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ || "$1" =~ ^[0-9A-Fa-f:]+$ ]]
}

collect_dhcp_dns() {
    local f line item
    for f in /run/systemd/netif/leases/*; do
        [[ -r "$f" ]] || continue
        while IFS= read -r line; do
            line="${line#DNS=}"
            for item in $line; do
                valid_dns_token "$item" && printf '%s\n' "$item"
            done
        done < <(grep '^DNS=' "$f" 2>/dev/null || true)
    done | awk '!seen[$0]++'
}

default_iface() {
    ip -4 route show default 2>/dev/null | awk 'NR==1 {for(i=1;i<=NF;i++) if($i=="dev") {print $(i+1); exit}}'
}

default_gateway() {
    ip -4 route show default 2>/dev/null | awk 'NR==1 {for(i=1;i<=NF;i++) if($i=="via") {print $(i+1); exit}}'
}

has_ipv4() {
    command -v ip >/dev/null 2>&1 && ip -4 -o addr show scope global 2>/dev/null | grep -q ' inet '
}

dns_works() {
    if command -v timeout >/dev/null 2>&1; then
        timeout 7s getent ahostsv4 deb.debian.org >/dev/null 2>&1
    else
        getent ahostsv4 deb.debian.org >/dev/null 2>&1
    fi
}

ensure_nss_dns_fallback() {
    [[ -f /etc/nsswitch.conf ]] || return 0
    if grep -qE '^[[:space:]]*hosts:' /etc/nsswitch.conf; then
        if ! awk '/^[[:space:]]*hosts:/ {for(i=2;i<=NF;i++) if($i=="dns") found=1} END {exit found?0:1}' /etc/nsswitch.conf; then
            sed -i -E '/^[[:space:]]*hosts:/ s/[[:space:]]*$/ dns/' /etc/nsswitch.conf || true
        fi
    else
        printf 'hosts: files dns\n' >>/etc/nsswitch.conf
    fi
}

write_resolved_policy() {
    cat >"$RESOLVED_DROPIN" <<'CONF'
[Resolve]
FallbackDNS=1.1.1.1 8.8.8.8 9.9.9.9
DNSSEC=allow-downgrade
DNSStubListener=yes
LLMNR=no
MulticastDNS=no
CONF
}


working_servers() {
    local server out found=0 dhcp=() gw
    while IFS= read -r server; do [[ -n "$server" ]] && dhcp+=("$server"); done < <(collect_dhcp_dns)
    gw="$(default_gateway || true)"

    # Before DNS diagnostics are installed, trust DHCP first. Only fall back to
    # the gateway/public resolvers when the lease did not supply any DNS server.
    if ! command -v dig >/dev/null 2>&1; then
        if ((${#dhcp[@]} > 0)); then
            printf '%s\n' "${dhcp[@]}" | awk '!seen[$0]++'
        else
            [[ -n "$gw" ]] && printf '%s\n' "$gw"
            printf '%s\n' 1.1.1.1 8.8.8.8 9.9.9.9
        fi
        return 0
    fi

    # Prefer DHCP-provided DNS and keep it exclusive when it is reachable. This
    # preserves private split-DNS zones and avoids leaking queries to public DNS.
    for server in "${dhcp[@]}"; do
        out="$(dig +time=2 +tries=1 +short @"$server" deb.debian.org A 2>/dev/null | head -n1 || true)"
        if [[ "$out" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]]; then
            printf '%s\n' "$server"
            found=1
        fi
    done
    (( found == 1 )) && return 0

    # A local gateway resolver is the next-best appliance-safe fallback.
    if [[ -n "$gw" ]]; then
        out="$(dig +time=2 +tries=1 +short @"$gw" deb.debian.org A 2>/dev/null | head -n1 || true)"
        if [[ "$out" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]]; then
            printf '%s\n' "$gw"
            return 0
        fi
    fi

    # Public DNS is used only when neither DHCP DNS nor the gateway answers.
    for server in 1.1.1.1 8.8.8.8 9.9.9.9; do
        out="$(dig +time=2 +tries=1 +short @"$server" deb.debian.org A 2>/dev/null | head -n1 || true)"
        if [[ "$out" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]]; then
            printf '%s\n' "$server"
            found=1
        fi
    done
    (( found == 1 )) && return 0

    # Preserve a deterministic last-resort configuration even when outbound DNS
    # is currently blocked; subsequent boots/updates will retry convergence.
    if ((${#dhcp[@]} > 0)); then
        printf '%s\n' "${dhcp[@]}" | awk '!seen[$0]++'
    else
        [[ -n "$gw" ]] && printf '%s\n' "$gw"
        printf '%s\n' 1.1.1.1 8.8.8.8 9.9.9.9
    fi
}
wait_for_uplink() {
    local i
    for ((i=0; i<20; i++)); do
        has_ipv4 && return 0
        sleep 2
    done
    return 1
}

activate_networkd() {
    systemctl daemon-reload >/dev/null 2>&1 || true
    systemctl unmask systemd-networkd.service >/dev/null 2>&1 || true
    systemctl enable systemd-networkd.service >/dev/null 2>&1 || true
    systemctl start systemd-networkd.service >/dev/null 2>&1 || true
    if command -v networkctl >/dev/null 2>&1; then
        networkctl reload >/dev/null 2>&1 || true
    fi
}

configure_resolved() {
    local iface server_list=() server
    write_resolved_policy
    systemctl daemon-reload >/dev/null 2>&1 || true
    systemctl unmask systemd-resolved.service >/dev/null 2>&1 || true
    systemctl enable systemd-resolved.service >/dev/null 2>&1 || true
    systemctl restart systemd-resolved.service >/dev/null 2>&1 || true

    iface="$(default_iface || true)"
    while IFS= read -r server; do [[ -n "$server" ]] && server_list+=("$server"); done < <(working_servers)

    if command -v resolvectl >/dev/null 2>&1 && systemctl is-active --quiet systemd-resolved.service; then
        if [[ -n "$iface" && ${#server_list[@]} -gt 0 ]]; then
            resolvectl dns "$iface" "${server_list[@]}" >/dev/null 2>&1 || true
            resolvectl default-route "$iface" yes >/dev/null 2>&1 || true
        fi
        resolvectl flush-caches >/dev/null 2>&1 || true
    fi

    if systemctl is-active --quiet systemd-resolved.service && [[ -e /run/systemd/resolve/stub-resolv.conf ]]; then
        rm -f /etc/resolv.conf
        ln -s /run/systemd/resolve/stub-resolv.conf /etc/resolv.conf
        dns_works && return 0
    fi
    return 1
}

run_trust_repair() {
    if [[ -x /usr/local/sbin/aim-os-trust-repair ]]; then
        /usr/local/sbin/aim-os-trust-repair >/dev/null 2>&1 || true
    fi
}

configure_direct_resolv_conf() {
    local server servers=()
    while IFS= read -r server; do [[ -n "$server" ]] && servers+=("$server"); done < <(working_servers)
    ((${#servers[@]} > 0)) || servers=(1.1.1.1 8.8.8.8 9.9.9.9)
    rm -f /etc/resolv.conf
    : >/etc/resolv.conf
    for server in "${servers[@]}"; do
        printf 'nameserver %s\n' "$server" >>/etc/resolv.conf
    done
    printf 'options timeout:2 attempts:2\n' >>/etc/resolv.conf
    chmod 0644 /etc/resolv.conf
    dns_works
}

ensure_nss_dns_fallback
activate_networkd
if ! wait_for_uplink; then
    state waiting-network-address
    exit 0
fi

# Give networkd a short window to persist DHCP DNS into its lease file.
sleep 2

if systemctl cat systemd-resolved.service >/dev/null 2>&1; then
    if configure_resolved; then
        state resolved-ok
        run_trust_repair
        exit 0
    fi
    log 'systemd-resolved path did not resolve external names; switching to direct resolv.conf fallback'
else
    log 'systemd-resolved package/unit is unavailable; using direct resolv.conf fallback'
fi

if configure_direct_resolv_conf; then
    state direct-resolv-conf-ok
    run_trust_repair
    exit 0
fi

state dns-resolution-failed
exit 0
