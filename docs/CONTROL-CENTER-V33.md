# AIM OS Control Center v33 — Dual model catalogs, storage visibility and client API-key rotation

AIM OS 0.8.1 v33 extends the v32 Control Center without changing its approved visual design language. The model browser is runtime-neutral, storage capacity is surfaced where data actually lives, and the client-facing AIM OpenAI-compatible API credential can be rotated transactionally from the Control Center.

## Runtime-neutral model discovery

The Models surface exposes the same category/search/fit workflow for both supported coordinator model catalogs:

- **llama.cpp / Hugging Face GGUF** — public Hugging Face GGUF repositories, exact repository identity, fitting quantization selection and coordinator-owned GGUF downloads.
- **Ollama Library** — the public catalog is browseable whether or not the optional local runtime is installed; local inventory is added when the loopback API is healthy, and selecting a model auto-installs/starts Ollama before the coordinator-owned pull when needed.

Both catalogs use the same AIM OS fit policy. A candidate is displayed only when its known artifact size can fit a healthy participating execution target with runtime headroom and the advisory throughput estimate meets the configured recommendation floor. A single-worker recommendation uses only that worker's RAM/VRAM/CPU. Combined capacity is considered only when at least two workers qualify for AIM OS secure high-speed sharding. Idle or non-participating hardware never inflates the displayed fit or estimated performance.

Unknown-size Ollama variants are deliberately omitted instead of being guessed. Cloud/MLX variants are also excluded from local GGUF fit recommendations.

### Ollama in Cluster mode

Ollama remains a **loopback coordinator catalog/model-store service** in Cluster mode. AIM OS does not claim that the native Ollama daemon provides multi-host inference. After an Ollama model is pulled, AIM OS resolves the locally stored Ollama manifest to its GGUF model blob and validates that blob before the download job succeeds. The existing signed-workload/mTLS compute fabric securely stages that GGUF artifact to approved workers, where the worker-only llama.cpp execution backend runs it. Eligible multi-worker secure sharding therefore remains an AIM OS fabric capability, not raw Ollama RPC exposure.

In Solo mode, an installed Ollama runtime may execute locally through its native loopback API.

## Coordinator and worker storage visibility

The coordinator is the authoritative persistent data plane, so its storage card is prominent:

- total filesystem capacity backing `/var/lib/aim-os`
- used bytes
- available bytes
- percentage used

The Overview and Cluster pages label this as coordinator data storage. Worker cards expose only a minimal free-disk indicator from their root filesystem because worker storage is execution/cache capacity rather than the authoritative persistent model/application store.

## Client API-key rotation

Settings includes **Client API Key** management for `AIM_INTERFACE_KEY`, the credential accepted by the AIM OpenAI-compatible client/broker path. This deliberately does not rotate the independent administrator or cluster/mTLS trust credentials.

Rotation properties:

1. Administrator authorization is required.
2. The new secret is sent to the privileged helper through the existing root-owned broker and bounded stdin, never as a helper command-line argument.
3. `/etc/aim-mesh/aim.env` is updated atomically (`root:aimmesh`, mode `0640`). That file is the persistent authority, so the chosen key survives reboot and repair/convergence runs until the administrator changes it again.
4. The broker reads the persistent interface key dynamically, so a coordinator process restart is not required for the API credential itself.
5. AIM-managed Open WebUI is reconfigured to the AIM OpenAI-compatible broker and restarted if it was active.
6. AIM-managed OpenClaw and Hermes receive the same new key in `/etc/aim-os/agents.env`; active managed agents are restarted to apply it.
7. If an AIM-managed consumer fails to converge, the helper restores the previous interface key and re-converges the prior consumer configuration before reporting failure.
8. External clients cannot be rewritten by AIM OS and must be updated manually after a successful rotation.

The Control Center never returns the current key. It reports only whether it is configured, its length and a short SHA-256 fingerprint for operator confirmation.

## Persistence during repair

Windows VM provisioning/repair now initializes the historical `${JOIN_KEY}-interface` value only when no `AIM_INTERFACE_KEY` is already present. A custom key selected in the Control Center is therefore not silently replaced by a later repair. Linux repair already preserves the installed `aim.env` rather than recreating it.

## Runtime selection during provisioning

If a Cluster Coordinator already has Ollama installed, Windows and Linux provisioning converge that existing Ollama installation as the loopback catalog/storage runtime instead of automatically adding coordinator llama.cpp management tooling. If Ollama is absent, the existing HTTPS-enabled llama.cpp management/downloader path remains the default. Worker execution remains the AIM OS worker-only llama.cpp engine in either case.

## Security invariants retained

- raw llama.cpp RPC network exposure remains disabled by production policy
- worker control/staging remains mutual TLS
- signed workload leases remain mandatory
- Ollama binds to `127.0.0.1:11434` on Cluster Coordinators
- client API-key rotation does not modify `AIM_ADMIN_KEY` or `AIM_CLUSTER_KEY`
- model fit remains advisory until the real runtime performs authoritative load/context fitting


## v40 live worker token statistics

The Cluster page now includes a per-worker live inference ledger. During a request it displays the model/request identifier, execution stage, prompt tokens consumed, output tokens generated, total request tokens, prompt-evaluation throughput, generation throughput, and elapsed time. Idle workers retain their last request plus cumulative worker totals. The token panel is refreshed through the narrow v40 telemetry endpoint once per second only while the Cluster page is visible.

For secure multi-worker sharding, only the execution leader owns token counts. Peer workers display `SHARD ASSIST` for the request instead of duplicating leader token totals.
