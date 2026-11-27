# AIM OS v51 — Control Center Runtimes

AIM OS v50 contained the coordinator runtime APIs and recovery logic but omitted the Runtimes page from the Control Center navigation. This made the existing recovery message `Runtimes -> llama.cpp -> Install / Update` impossible to follow.

v51 adds a first-class **Runtimes** page backed by `/aim/v05/runtimes` and `/aim/v05/runtimes/{runtime}/{action}`. The page exposes llama.cpp, Ollama and Docker status, version, ownership, health and relevant runtime actions.

For llama.cpp on a Cluster Coordinator, **Install / Update** converges the release-pinned HTTPS-enabled unified management/downloader toolchain. It does not enable local Coordinator inference. Cluster execution continues only on approved workers through the AIM secure compute fabric.

The llama.cpp status surface reports:

- management-tooling readiness;
- HTTPS downloader support;
- runtime-loader contract readiness;
- execution scope/state;
- queued/running runtime jobs.

The Models page also presents a direct **Open Runtimes** recovery action when the llama.cpp management toolchain is not ready.
