#!/usr/bin/env bash
set -Eeuo pipefail

LOG=/var/log/aim-os-trust-repair.log
STATE_DIR=/var/lib/aim-os
STATE_FILE="$STATE_DIR/tls-trust.state"
APT_TLS_STATE="$STATE_DIR/apt-transport.state"
CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt
APT_CA_CONF=/etc/apt/apt.conf.d/95aim-os-https-ca
SUITE="$(cat /etc/aim-os-debian-suite 2>/dev/null || echo trixie)"
PREFERRED_MIRROR="$(cat /etc/aim-os-debian-mirror 2>/dev/null || echo https://deb.debian.org/debian)"

mkdir -p "$STATE_DIR" /var/log /etc/apt/apt.conf.d /etc/apt/sources.list.d

log() {
    local line="AIM-TRUST: $*"
    printf '%s\n' "$line" >>"$LOG" 2>/dev/null || true
    logger -t aim-os-trust-repair -- "$*" 2>/dev/null || true
}

state() {
    printf '%s\n' "$1" >"$STATE_FILE.tmp" 2>/dev/null || true
    mv -f "$STATE_FILE.tmp" "$STATE_FILE" 2>/dev/null || true
    log "$1"
}

transport_state() {
    printf '%s\n' "$1" >"$APT_TLS_STATE.tmp" 2>/dev/null || true
    mv -f "$APT_TLS_STATE.tmp" "$APT_TLS_STATE" 2>/dev/null || true
    log "APT transport: $1"
}

package_installed() {
    dpkg-query -W -f='${db:Status-Abbrev}' "$1" 2>/dev/null | grep -qx 'ii '
}

trust_packages_ready() {
    local p
    for p in ca-certificates openssl libssl3t64 libgnutls30t64 gnutls-bin p11-kit p11-kit-modules libp11-kit0 debian-archive-keyring gpgv systemd-timesyncd tzdata; do
        package_installed "$p" || return 1
    done
    return 0
}

http_url() {
    case "$1" in
        https://*) printf 'http://%s\n' "${1#https://}" ;;
        *) printf '%s\n' "$1" ;;
    esac
}

https_url() {
    case "$1" in
        http://*) printf 'https://%s\n' "${1#http://}" ;;
        *) printf '%s\n' "$1" ;;
    esac
}

write_apt_ca_policy() {
    cat >"$APT_CA_CONF" <<APTCA
// AIM OS: force APT's HTTPS method to the generated Debian system CA bundle.
Acquire::https::CAInfo "$CA_BUNDLE";
Acquire::https::Verify-Peer "true";
Acquire::https::Verify-Host "true";
APTCA
    chmod 0644 "$APT_CA_CONF" 2>/dev/null || true
}

write_sources() {
    local scheme="$1" mirror security
    if [[ "$scheme" == https ]]; then
        mirror="$(https_url "$PREFERRED_MIRROR")"
        security="https://deb.debian.org/debian-security"
    else
        mirror="$(http_url "$PREFERRED_MIRROR")"
        security="http://deb.debian.org/debian-security"
    fi

    cat >/etc/apt/sources.list <<APTNET
# AIM OS managed Debian repositories.
# Network archive authentication is enforced by Debian's signed Release metadata.
deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] $mirror $SUITE main contrib non-free non-free-firmware
deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] $mirror $SUITE-updates main contrib non-free non-free-firmware
deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] $security $SUITE-security main contrib non-free non-free-firmware
APTNET
    rm -f /etc/apt/sources.list.d/debian.sources 2>/dev/null || true
}

refresh_ca_store() {
    if ! command -v update-ca-certificates >/dev/null 2>&1; then
        log 'update-ca-certificates is unavailable'
        return 1
    fi

    update-ca-certificates --fresh >>"$LOG" 2>&1 || {
        log 'update-ca-certificates --fresh failed'
        return 1
    }

    [[ -s "$CA_BUNDLE" ]] || {
        log "CA bundle is missing or empty: $CA_BUNDLE"
        return 1
    }

    local cert_count
    cert_count="$(grep -c '^-----BEGIN CERTIFICATE-----$' "$CA_BUNDLE" 2>/dev/null || true)"
    [[ "$cert_count" =~ ^[0-9]+$ ]] || cert_count=0
    if (( cert_count < 50 )); then
        log "CA bundle contains too few certificates: $cert_count"
        return 1
    fi
    log "CA bundle rebuilt successfully ($cert_count certificates)"
    return 0
}

start_time_sync() {
    mkdir -p /etc/systemd/timesyncd.conf.d
    cat >/etc/systemd/timesyncd.conf.d/60-aim-os.conf <<'TIMECONF'
[Time]
FallbackNTP=0.debian.pool.ntp.org 1.debian.pool.ntp.org 2.debian.pool.ntp.org 3.debian.pool.ntp.org
TIMECONF

    if ! systemctl cat systemd-timesyncd.service >/dev/null 2>&1; then
        log 'systemd-timesyncd service is unavailable'
        return 1
    fi

    systemctl unmask systemd-timesyncd.service >/dev/null 2>&1 || true
    systemctl enable systemd-timesyncd.service >/dev/null 2>&1 || true
    systemctl restart systemd-timesyncd.service >/dev/null 2>&1 || true
    command -v timedatectl >/dev/null 2>&1 && timedatectl set-ntp true >/dev/null 2>&1 || true

    local i synced
    for ((i=0; i<30; i++)); do
        synced="$(timedatectl show -p NTPSynchronized --value 2>/dev/null || true)"
        [[ "$synced" == yes ]] && { log 'system clock synchronized by NTP'; return 0; }
        sleep 1
    done

    log "NTP synchronization not confirmed; current UTC time: $(date -u '+%Y-%m-%dT%H:%M:%SZ' 2>/dev/null || echo unknown)"
    return 1
}

openssl_probe() {
    command -v openssl >/dev/null 2>&1 || return 1
    timeout 15s openssl s_client \
        -connect deb.debian.org:443 \
        -servername deb.debian.org \
        -verify_hostname deb.debian.org \
        -verify_return_error \
        -CAfile "$CA_BUNDLE" \
        </dev/null >>"$LOG" 2>&1
}

curl_probe() {
    command -v curl >/dev/null 2>&1 || return 1
    timeout 15s curl --fail --silent --show-error --head \
        --cacert "$CA_BUNDLE" https://deb.debian.org/debian/ >/dev/null 2>>"$LOG"
}

tls_probe() {
    [[ -s "$CA_BUNDLE" ]] || return 1
    openssl_probe && curl_probe
}

# Keep an authenticated APT path available even before TLS is usable. APT still
# verifies Debian Release signatures and package hashes with debian-archive-keyring.
write_sources http
transport_state apt-secure-http-bootstrap

if ! trust_packages_ready; then
    state waiting-trust-packages
    exit 0
fi

write_apt_ca_policy
ca_ok=0
clock_ok=0
refresh_ca_store && ca_ok=1 || true
start_time_sync && clock_ok=1 || true

if (( ca_ok == 0 )); then
    state ca-store-rebuild-failed-http-apt-retained
    exit 0
fi

if tls_probe; then
    write_sources https
    transport_state https-verified
    if (( clock_ok == 1 )); then
        state tls-trust-and-time-ok
    else
        state tls-trust-ok-time-not-confirmed
    fi
    exit 0
fi

# Do not disable certificate verification. Keep the signed HTTP Debian archive path
# so APT can update/reinstall trust packages while TLS diagnostics remain visible.
transport_state apt-secure-http-fallback
state tls-probe-failed-http-apt-fallback-active
exit 0
