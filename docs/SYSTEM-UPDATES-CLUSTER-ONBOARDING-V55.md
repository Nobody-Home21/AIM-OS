# AIM OS 0.8.1 v55 System Updates and Cluster Onboarding

## System Updates

Every Solo, Coordinator, and Worker has a local `aim-os-system-update-check.timer`. It runs about five minutes after boot and every six hours after the prior check, with up to 30 minutes of randomized delay. The oneshot runs at low CPU/I/O priority and records `/var/lib/aim-os/system-updates-v55.json`.

The automatic task is read-only: it refreshes repository metadata and simulates/resolves available upgrades. It records the package manager, OS identity, pending package count, security count, held packages, a bounded package list, last check/install times, errors, and whether the distribution reports that a reboot is required. It never installs packages and never reboots.

Control Center -> **System Updates** aggregates the local unit and every approved Worker through the existing mTLS management fabric. Administrators may:

- select **Check All Nodes Now** or **Check Now** for one node;
- inspect pending, security, held, and reboot-required counts;
- inspect installed/candidate versions and repository sources;
- select **Install Updates** for one node after explicit confirmation;
- follow check/install work through the existing persistent Jobs feed.

The helper supports `apt` and `dnf`. Apt refuses to operate while `dpkg --audit` reports pending configuration and installs with `upgrade --with-new-pkgs`, which permits required new dependencies without authorizing removals. DNF installs with `upgrade --refresh` and does not enable erasing. Operations are serialized on each host so the timer and administrator cannot run competing update actions.

## What happens when two fresh VMs meet?

Both installations start as **Solo**. Neither is permanently a Coordinator just because it has the Control Center. LAN discovery is symmetric, so VM-A may list VM-B as Pending while VM-B lists VM-A as Pending.

Choose one VM to lead the cluster:

1. Open the other VM's Control Center -> **Cluster** and reveal its one-time pairing code.
2. In the chosen leader's Control Center -> **Cluster**, find that Pending unit.
3. Enter the remote code and select **Make Worker & Add to Cluster**.
4. AIM OS encrypts the pairing payload, enrolls and converts the remote Solo to Worker, waits for its authenticated mTLS Worker endpoint, converts the chosen local Solo to Coordinator, and commits membership.

Do not approve each VM from both sides at the same time. The explicit administrator choice is the election mechanism; AIM OS does not guess which machine should own authoritative storage. If pairing or role convergence fails, the existing transaction journal and rollback paths remain authoritative.

An already configured Coordinator is not eligible for this one-click conversion. It may own authoritative models, applications, policy, and cluster state, so the API and Control Center require an intentional reset back to Solo before that unit can be admitted as a Worker.

After success, only the chosen Coordinator presents the cluster-wide Control Center. The Worker is compute-only, keeps a disposable model cache, and remains independently visible under System Updates, Hardware, Network, SSH, Jobs, and live fabric telemetry through authenticated Coordinator-to-Worker APIs.
