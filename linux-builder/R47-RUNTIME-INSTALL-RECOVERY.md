# r47 Runtime Install Recovery

r47 bundles AIM OS 0.8.1 v54. It retains the r46 late-stage verifier synchronization and the universal one-time administrator bootstrap flow.

The AIM payload corrects runtime-job diagnostics and convergence resilience. Failed runtime actions now preserve actionable helper output, privileged source builds have an aligned four-hour bounded timeout, llama.cpp fetches retry transient failures, build parallelism is CPU/RAM-aware, only AIM-supported targets are compiled, duplicate operations are rejected, and refreshed runtime readiness is required before success.

The ISO builder continues to preflight the nested AIM OS manifest, checksums, canonical AIM Mesh payloads, installer prerequisite classification, and sealed shared-core layout before it modifies the Debian installer image.
