# AIM OS HF28 — Scoped Capabilities Hotfix

This is an **additive coordinator-only** update for an installed, exact HF27 web MCP baseline. It stages an optional, separate, identity-aware service with **no automatic enablement or AIM OS service restart**. The installer refuses unrecognized source changes or modified payloads.

## Install (coordinator only)

```bash
sudo bash Apply-HF28-Capabilities.sh --check --coordinator
sudo bash Apply-HF28-Capabilities.sh --apply --coordinator
sudo bash Apply-HF28-Capabilities.sh --provision --coordinator
```

Provisioning installs pinned Python dependencies from an administrator-approved package source and creates `aimcap`, `/etc/aim-os/capabilities`, and `/var/lib/aim-os/capabilities`. It does not enable the service. The pinned MCP SDK and supporting packages are not bundled. Use an internally mirrored, vetted wheelhouse if internet access is restricted.

Configure `/etc/aim-os/capabilities/config.json` (root-managed), issue individual tokens with `capability_admin_v28.py issue-token`, then set `"enabled": true` and run:

```bash
sudo bash Apply-HF28-Capabilities.sh --enable --coordinator
```

The private MCP server listens on `127.0.0.1:18092/mcp`. **Never attach it to Open WebUI with a global token as if it represented distinct human users.** Use per-user token forwarding or limit access to an explicitly approved single service identity.

For rollback, pass the exact backup path printed by `--apply`:

```bash
sudo bash Apply-HF28-Capabilities.sh --rollback /var/lib/aim-os/hf28-capability-backups/EXACT-BACKUP --coordinator
```

Rollback stops the HF28 service, restores prior staged files, and retains the document index and credential vault to prevent data loss. Manual destruction of state is a separate authorized operation.

Full configuration and security requirements are documented in the full project under `docs/HF28-SCOPED-CAPABILITIES.md`. Do not enable code execution or action-writing OAuth routes without live sandbox, callback and approval validation.
