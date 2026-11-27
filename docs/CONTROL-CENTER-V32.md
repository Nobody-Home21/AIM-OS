# AIM OS 0.8.1 Control Center v32

## Product contract

The v32 Control Center is the coordinator-hosted administration surface for the AIM OS appliance. It intentionally keeps the visual and interaction model close to the approved dark dashboard concept: left navigation, top-level health summary, composable dark cards, status chips, launch tiles, configuration tables, model-fit intelligence and cluster topology.

The Control Center must remain useful in both Solo and Cluster modes. In Cluster mode, persistent state remains coordinator-owned and inference remains worker-only. UI convenience features do not bypass mTLS worker control, signed workload leases, or raw RPC exposure policy.

## Dynamic app launchers

`GET /aim/v32/launchers` reports Open WebUI, Open Claw and Hermes launcher state. The UI renders only entries whose `available` value is true.

A launcher becomes available only when all of the following are true:

1. The interface/agent is installed.
2. Required first-run configuration is complete.
3. The launcher-facing service is running.
4. Its readiness/HTTP probe passes.
5. The coordinator has a non-loopback private IPv4 address suitable for browser access.

The returned URL is constructed from the coordinator private address plus the service port. The UI always opens it with `target=_blank` and `rel=noopener noreferrer`. A stopped, removed, reinstalling, degraded or setup-required component is not launchable and therefore disappears from the Overview launcher group.

Launcher services:

- Open WebUI: port 8080; readiness `/health`.
- Open Claw: gateway/dashboard port 18789; AIM OS starts the gateway with LAN binding, while OpenClaw remains responsible for dashboard authentication.
- Hermes: dashboard port 9119. AIM OS creates/enables the LAN dashboard unit only after a supported Hermes dashboard auth provider is detectable. The underlying Hermes agent gateway is managed separately.

## Network configuration

`GET /aim/v32/network` aggregates local coordinator network state and worker network state. Worker reads/writes use the existing coordinator-to-worker authenticated fabric endpoint.

Write surfaces:

- DHCP IPv4
- Static IPv4/prefix
- Default gateway
- DNS servers
- VLAN ID
- Hostname
- Optional AIM advertise/bind update after either static addressing or a new DHCP lease

Writable managers are NetworkManager, netplan, systemd-networkd and classic Debian ifupdown. Other managers remain visible but read-only until a purpose-built backend is added.

### Transaction safety

Every apply operation:

1. validates interface/address/DNS/VLAN/hostname input;
2. snapshots the prior manager-specific configuration and AIM advertise/coordinator state;
3. reserves a 16-hex transaction identifier and arms a transient systemd rollback for 90 seconds **before** the first disruptive address change;
4. applies the new state, including explicit DHCP DNS overrides when requested;
5. re-converges AIM advertise/bind state and the role-specific unit against the assigned address;
6. exposes the pending transaction in network status so a Control Center reopened at a new coordinator address can recover the commit/rollback controls;
7. requires explicit commit after the operator verifies the node is reachable.

If a node becomes unreachable, the rollback timer restores the prior network configuration, hostname, AIM advertise/bind values and coordinator self URL. The Control Center creates the transaction ID before sending the change so the identifier is known even if the HTTP response is interrupted by re-addressing. Pending transactions are returned by `GET /aim/v32/network`; reopening Control Center after a coordinator re-address therefore restores the commit/rollback controls. For static coordinator changes, the UI also offers a direct link to the new private address when it can derive one safely.

## GGUF discovery and fit intelligence

`GET /aim/v32/models/discover` queries Hugging Face's model API with the GGUF filter, then inspects repository blob metadata for `.gguf` files. Projector/tokenizer/vocabulary GGUFs are excluded from model-weight fit calculations.

The discovery response is filtered by category and by AIM OS hardware-fit policy. Categories derive from model/repository naming, pipeline metadata and catalog tags and include chat, coding, vision, reasoning, roleplay, agentic, embeddings, **pentest** and **unrestricted**. Pentest recognizes explicit offensive-security/infosec terminology; Unrestricted recognizes explicit reduced-refusal/safety-tuning terminology. `uncensored` remains accepted as a compatibility category alias. Separator variants such as `red_team`, `red-team`, `no_guardrails` and `no-guardrails` normalize to the same category match.

Fit logic is deliberately conservative:

- model file bytes receive runtime/headroom overhead;
- a single-worker fit uses only workers whose effective current RAM/VRAM capacity can hold the model;
- a combined fit is offered only when at least two healthy workers expose AIM secure RPC tunnel capability on stack/fabric/high-speed links;
- per-model throughput is a hardware-fit heuristic, not a benchmark result;
- candidates below `AIM_MODEL_RECOMMEND_MIN_TPS` (default 2 tok/s estimated) are omitted;
- llama.cpp load-time fitting and measured inference telemetry remain authoritative.

Compatibility states are `fits`, `recommended`, and `optimal`. Recommended quantization chooses the highest-quality fit that preserves practical memory headroom where possible.

## Smart Optimization

`GET /aim/v32/optimization` reports the active optimization policy:

- hardware-fit quantization;
- runtime-authoritative context fitting with no AIM OS token ceiling;
- token-aware fair scheduling;
- capacity/load-aware worker selection;
- load/thermal-pressure-aware placement;
- secure multi-worker sharding only when the fabric qualifies.

`POST /aim/v32/models/optimize` can return a plan without changing state or, when `apply=true`, select a compatible quant, add the source to the desired llama.cpp model set and queue the coordinator-owned GGUF pull.

## Visual design guardrails

Future Control Center work should preserve these v32 design tokens unless a deliberate redesign is approved:

- dark navy/black shell;
- approximately 252 px left navigation on desktop;
- blue/teal/green operational accents, purple coordinator accents and amber warning states;
- compact 8–14 px corner radii;
- thin blue-gray card borders;
- top metric-card row;
- `Launch Apps`, `Network Configuration`, `Hugging Face GGUF Browser`, `Smart Optimization` and `Cluster Topology` as the Overview's primary composition;
- no CDN or third-party JavaScript/CSS requirement for the Control Center itself.
