# AIM OS v45 Control Center interaction fixes

## Root login banner

Interactive root login shells execute `/usr/local/sbin/aim-os-root-welcome` through `/etc/profile.d/90-aim-os-root-welcome.sh`. The helper is installed root-only (`0700`) and exits immediately for any non-root UID. It reads current network/hostname state at login time and reads AIM Admin, Cluster and Interface keys from `/etc/aim-mesh/aim.env`.

## Model browser

- Pentest and Unrestricted are first-class shared categories for Hugging Face and Ollama. `uncensored` is accepted as a backward-compatible API alias; `unhinged` participates in Unrestricted classification.
- Ollama Library browsing is independent of local Ollama installation. Selecting/installing an Ollama model automatically installs or repairs/starts the loopback runtime before pull.
- GGUF only is a real Hugging Face selector. On requires the repository `gguf` tag. Off scans a broader repository result window, but the deployable result set still requires actual `.gguf` artifacts and all normal hardware/storage/performance gates.

## Network editor

The 5-second overview heartbeat still updates global health chrome, but it does not re-render the Network page while its form is dirty. Manual Refresh State intentionally discards the dirty form and reloads live state. Successful staged apply/commit clears the dirty flag.

## Canonical portal path

`/control` remains canonical. `/ControlAIM`, `/controlaim`, `/Control`, `/aim/ControlAIM` and `/aim/Control` return HTTP 308 redirects to `/control`.
