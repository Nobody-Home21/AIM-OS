# r41 output publication hardening

r41 fixes Windows/WSL ISO rebuild failures where an existing output ISO is mounted, open, indexed, antivirus-held, ACL-protected, or otherwise not deletable through `/mnt/<drive>`.

## Behavior

- The Windows wrapper tests the requested ISO and its sidecars before starting the expensive build.
- Replaceable stale artifacts are removed from Windows, not by WSL.
- If the requested artifact is locked or cannot be removed, the wrapper automatically selects a unique `-rebuild-YYYYMMDD-HHmmss[-N].iso` path in the same directory and continues.
- The Linux builder retains a fail-closed publication guard and a directory write probe for direct Linux/WSL callers.
- Existing AIM OS v50 payload, OpenSSH policy, AIM-Mesh 0.15.2 synchronization, and boot/install behavior are unchanged.
