#!/usr/bin/env bash
set -Eeuo pipefail
[[ ${EUID:-$(id -u)} -eq 0 ]] || { echo "Run with sudo." >&2; exit 1; }
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends \
  xorriso cpio gzip xz-utils coreutils unzip openssl python3 sed grep gawk findutils tar \
  bash util-linux git mmdebstrap dpkg-dev debian-archive-keyring curl
