# AIM OS 0.8.1 v65 HF27 — Cumulative Full Source

The HF27 release is based on the verified HF26-R2 cumulative source. It retains all HF19–HF26 runtime and deployment changes and adds opt-in public-web research and Playwright-backed browser capabilities. See `docs/HF27-WEB-RESEARCH.md` for the architecture, security boundaries, deployment requirements, known limitations, integration instructions, and future capabilities.

The complete package includes an in-tree guarded coordinator hotfix (`hotfixes/HF27-Web-Capabilities`), a low-privilege dedicated web-only MCP service, an AIM operator gateway integration, read-only agent research mode, the standard source and ISO builders, and tests. Web tools are disabled by default until an administrator provisions dependencies and search-provider credentials.

**Release status: source release candidate, not yet production qualified.** Playwright and Chromium binaries are downloaded during explicit provisioning, not bundled in the ZIP. Live appliance, browser, proxy, model-tool-use and safety qualification is required.
