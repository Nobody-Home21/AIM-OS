# Open WebUI native recovery - AIM OS 0.5.10

0.5.10 fixes native Open WebUI installation when an unrelated `/root/.local/bin/python3.11` exists or when uv discovers the AIM Mesh virtualenv before its managed interpreter.

The installer now:

- installs uv-managed Python 3.11 with `--no-bin` into `/opt/aim-os/python`;
- forces `uv python find --managed-python`;
- disables ambient uv configuration/project discovery for this operation;
- creates the Open WebUI venv from the resolved AIM-owned interpreter path;
- verifies the interpreter and `open-webui` CLI while running as `aimwebui`;
- launches `open-webui serve --port 8080`; and
- requires HTTP readiness before the install job succeeds.

The existing `/root/.local/bin/python3.11` is left untouched because it is not owned by AIM OS.

## 0.8.1 privileged-broker permission recovery

The privileged helper broker uses `UMask=0077`. Native Open WebUI installation therefore explicitly resets the non-secret executable ancestors `/opt/aim-os`, `/opt/aim-os/interfaces`, `/opt/aim-os/python`, and `/opt/aim-os/interfaces/open-webui` to `0755` before validating the `aimwebui` service account. This prevents `runuser: ... Permission denied` and the corresponding `interfaces_agents` probe degradation.

If an earlier install failed at service-account validation, deploy the corrected package or run its repair flow, then retry the native Open WebUI install action; the installer repairs the ancestor modes before rebuilding/validating the environment.
