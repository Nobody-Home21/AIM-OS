# HA, OTA and Hardware Trust Operations

## High availability

Use Control Center → **Trust & HA**. Automatic HA is deliberately conservative:

- one voting unit: standalone only;
- two voting units without an independent witness: automatic failover is rejected;
- two voting units plus an HTTPS witness: automatic failover is allowed;
- three or more voting units: majority quorum is allowed.

Before automatic HA can be enabled, AIM OS performs and verifies a committed standby metadata/model synchronization. Policy is then pushed to eligible workers over mTLS before the coordinator restarts into the new quorum policy.

Relevant environment values include:

- `AIM_HA_ENABLED`
- `AIM_HA_AUTO_FAILOVER`
- `AIM_HA_WITNESS_URL`
- `AIM_HA_WITNESS_TOKEN`
- `AIM_HA_REPLICA_COUNT`
- `AIM_HA_REPLICA_INTERVAL`
- `AIM_HA_FAILOVER_GRACE_SECONDS`
- `AIM_HA_REQUIRE_REPLICA`

### Two-unit witness

AIM Mesh 0.15 includes an independent HTTPS quorum-witness service. Install it on a third failure domain, not on either of the two voting AIM-Nanos:

```bash
sudo ./Install-AIMMesh-Witness-Linux.sh \
  --cert /path/to/witness.crt \
  --key /path/to/witness.key
```

By default the installer generates a 256-bit token and stores it at `/etc/aim-mesh-witness/token` with restricted permissions. Use `--token-file` when provisioning a pre-created secret; `--token` remains available but is discouraged because command-line secrets can enter shell history/process listings.

The default witness port is `7846`. Configure AIM OS with an HTTPS URL such as `https://witness.example:7846` and the generated witness token from `/etc/aim-mesh-witness/token` (or the token supplied through `--token-file`). The witness persists term/vote watermarks, votes at most once per term and rejects candidates whose replicated commit index is behind its watermark.

The witness is a quorum participant only; it does not store models or execute workloads.

## Hardware trust

`/aim/v15/trust/status` reports TPM2, Secure Boot, IMA and manufacturing-identity policy. Attestation evidence can be baselined and compared, and TPM-backed quotes are supported when the required TPM tooling/context is present.

Production policies may require:

```text
AIM_REQUIRE_TPM2=1
AIM_REQUIRE_MANUFACTURING_IDENTITY=1
```

**Hardware boundary:** development device signing keys may still be file-backed. Production AIM-Nano manufacturing should provision/bind the device signing identity to the selected TPM 2.0 or secure-element implementation and define certificate rotation/revocation procedures.

## OTA release trust

Production appliances should carry only the release-verification public key:

```text
AIM_OTA_RELEASE_PUBLIC_KEY=/etc/aim-mesh/ota-release-public.pem
```

The release private key should remain in the offline/release-signing environment and should not be copied onto AIM-Nano devices. Device-side release signing is disabled by default.

For engineering-only development, local device signing/staging can be explicitly enabled with development flags. Those flags are not the commercial deployment policy.

`/aim/v15/ota/status` reports release-key trust and A/B capability. AIM Mesh verifies the signed manifest before staging. If RAUC is available and the production image exposes valid A/B slots/bootloader integration, a staged `.raucb` can be handed to RAUC. Generic Linux/Vagrant installations are not reported as A/B-capable simply because the OTA API exists.

## Operational rule

HA, OTA and hardware trust are independent safety layers:

- quorum prevents two coordinators from becoming authoritative simultaneously;
- standby replication makes an elected replacement recoverable;
- hardware identity/attestation establishes device trust;
- release signatures establish software provenance;
- A/B image integration supplies atomic boot rollback on production hardware.
