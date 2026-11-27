# Windows migration — legacy 0.5.x to 0.5.6 centralized architecture

Use the package-root `Install-Windows.ps1` from AIM OS 0.5.6. Do not launch a stale installer previously copied into the target project.

The Universal installer stages the shared core and patch files into the existing Vagrant project, starts the VMs when needed, provisions the coordinator first and then the worker.

The 0.5.6 worker migration intentionally changes ownership policy:

- worker Ollama is stopped/disabled if active;
- worker AIM app containers are stopped;
- legacy worker data is preserved rather than deleted;
- the coordinator becomes authoritative for future runtime/model/app operations;
- worker APIs/root helper block reinstallation of persistent AI/application state.

A migration report at `/var/lib/aim-os/worker-centralization-migration-v055.json` is used by rollback to restore captured legacy active state when possible.
