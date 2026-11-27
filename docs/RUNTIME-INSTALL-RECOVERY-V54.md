# AIM OS 0.8.1 v54 Runtime Install Recovery

## Failure addressed

The coordinator job store previously replaced every background exception with the literal message `Failed`. The privileged streaming wrapper also discarded the helper output when it raised on a non-zero exit. As a result, Control Center could show only `runtime.install / failed / coordinator / Failed` even when the helper had already produced a precise compiler, package, network, storage, or readiness error.

v54 preserves that diagnostic chain. Recent Jobs identifies the runtime target, shows live helper progress, persists the bounded error, and exposes recent output. The Runtimes page places the latest failed operation on the affected runtime card so the administrator can correct the cause and retry without searching the job-state file directly.

## Runtime convergence changes

- Privileged helper streaming is bounded at four hours end-to-end. Broker timeout termination emits an explicit diagnostic.
- llama.cpp clone and release-tag fetch retry transient failures three times. The source remains pinned to release `b10434`, commit `7e4c0a96880dae4fc4268ad441f8a6446bd5460a`; mutable `master` is never followed.
- Debian-family builds install Ninja and use it when available.
- Compile parallelism is capped by CPU count, total memory, and backend-specific limits instead of the historical one/two-job ceiling.
- Coordinator/Solo management builds target `llama-app`, `llama-cli`, `llama-server`, and `llama-bench`. Worker builds target `llama-server` and `ggml-rpc-server`.
- The staged build, required binaries, HTTPS support, and shared-library closure are validated before the live build is replaced.
- Runtime install completion is fail-closed: refreshed inventory must prove the runtime installed and ready.

## Recovery on an existing installation

Extract the v54 AIM OS package on the affected Linux guest or node and run:

```bash
sudo bash installers/linux/Repair-AIMOS-0.8-Linux.sh
```

After repair completes, refresh Control Center, open **Runtimes**, and select **Install / Update** again. If convergence still fails, expand **Diagnostic details** on the runtime card or under **Settings -> Recent Jobs**; v54 will display the actual failing helper output.
