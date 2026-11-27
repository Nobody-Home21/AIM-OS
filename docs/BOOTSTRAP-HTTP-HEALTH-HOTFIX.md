# First-boot and HTTP health diagnostic patch (2026-11-13)

## What the screenshot establishes

`installing-aim-os-offline-wheelhouse` is a phase label written immediately **before** the AIM OS installer runs. An active coordinator service and a listening TCP 7800 do not prove that the `/control` HTTP endpoint returns 200. A pending optional local baseline is not itself a first-boot blocker. Evidence from the target VM's logs and HTTP response is required to identify the precise remaining installation fault.

## Source changes

- `linux-builder/installer/aim-os-bootstrap-status.sh`: bypasses proxies for local readiness probes and reports both HTTP code and curl exit code. `--diagnose` adds read-only unit status, phase age, socket listener, error marker and locations of diagnostic logs. Does not echo bearer keys or application logs.
- `linux-builder/installer/aim-os-firstboot.sh`: persists unexpected exit-code/line/signal evidence; clears the prior unexpected-error marker only after bootstrap completion. Existing firstboot retries, role enforcement, identity and credentials are unchanged.
- `installers/linux/Install-AIMOS-0.8-Linux.sh`: explicitly restarts the coordinator after deploying new Python code/unit (rather than using `enable --now`, which leaves an already-running older process alive); on HTTP readiness timeout emits curl return and HTTP status to installer log rather than only a generic failure. It never logs response bodies.

Source fixes are in the **repackaged future ISO builder/application bundle**. They do not retroactively patch an existing installed ISO. The diagnostic status script is portable and can be installed on existing nodes without replacing the rendered first-boot script. Do not copy the raw `aim-os-firstboot.sh` into `/usr/local/sbin`: it contains build-time placeholder fields (`@@DEBIAN_SUITE@@`, `@@DEBIAN_MIRROR@@`) and must be rendered by the ISO builder.

## On the affected VM: safe, read-only triage

```bash
sudo aim-os-bootstrap-status --diagnose
sudo systemctl status aim-os-firstboot.service --no-pager -l
sudo systemctl status aim-mesh-coordinator.service --no-pager -l
sudo journalctl -u aim-os-firstboot.service -b -n 100 --no-pager
sudo journalctl -u aim-mesh-coordinator.service -b -n 100 --no-pager
sudo tail -n 100 /var/log/aim-os-release-install.log
curl --noproxy '*' --silent --show-error --output /dev/null --write-out 'HTTP %{http_code}\n' --connect-timeout 2 --max-time 6 http://127.0.0.1:7800/control
```

Review/redact generated output before sharing: legacy logs can contain sensitive service details. Never post `/etc/aim-mesh/aim.env`, bootstrap admin keys, or bearer credentials.

A currently running firstboot service should be allowed to finish; do not launch the installer concurrently or remove lock files. Once the service has genuinely failed or stopped, inspect the logs and retry with `sudo systemctl start --no-block aim-os-firstboot.service` **only after resolving the reported cause**. The systemd timer may already be retrying. A raw `curl` result of HTTP `500` suggests an application error; exit `7`/HTTP `000` suggests connection refusal; `52`/`000` suggests empty reply or reset; an HTTP 200 after forcing `--noproxy` points toward a misleading original status probe. If local HTTP 200 works but a remote browser fails, diagnose host firewall and route restrictions separately.

## Validation scope

Source-level bash checks, regression cases and builder/inventory validation can run off-target. Only a live VM with logs can identify and prove the target's specific bootstrap failure. Do not mark the VM recovered until `/control` returns HTTP 200 locally, first-boot completion and role verification markers are present, and remote administrative access works.
