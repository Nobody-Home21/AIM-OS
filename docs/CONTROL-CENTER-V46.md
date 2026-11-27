# Control Center v46: Full Topology and Network Action Contract

## Cluster topology

The Overview page intentionally keeps a bounded topology preview: coordinator plus at most three workers. **View Full Topology** is an actionable button. It switches to the Cluster page, waits for that page to render, then scrolls to `cluster-full-topology`. The full surface contains the coordinator and every worker returned by the current authenticated cluster snapshot. It is not limited to the dashboard preview count.

## Network Configuration tags

The Network Configuration tags are controls, not labels. They are rendered as `button` elements with `aria-pressed` state and share one persisted session selection.

- **DHCP** selects DHCP mode and focuses the Mode field. If a static configuration was selected, this marks the form dirty but does not apply it.
- **Static IP** selects static mode and focuses the IPv4/prefix field.
- **DNS** focuses the DNS server field without changing the addressing mode.
- **Gateway** selects static mode when necessary and focuses the gateway field.
- **VLAN** focuses the VLAN field; backend capability still controls whether the field is writable.
- **Hostname** focuses the hostname field.
- **Cluster Sync** reloads current cluster network inventory. If the form contains unsaved edits, the user must explicitly confirm their discard first.

Selecting a tag never bypasses AIM OS network safety. **Apply Staged Change** creates the existing transactional network change with automatic rollback. Commit/Rollback remain explicit post-apply operations. Static-only controls are disabled while DHCP is selected, but their displayed values are retained so changing the mode back to Static does not erase user input.

## Refresh and navigation safety

The five-second background refresh continues to skip Network page rerendering while `networkDirty` is true. Manual Refresh State, Cluster Sync, and node switching also refuse to discard dirty values without confirmation.

## Model filter interaction hardening

Category, runtime, compute, and GGUF-only state remain user-selectable as before. v46 persists category/runtime/compute selections in session storage so page repaint/navigation cannot reset the active browser filters.
