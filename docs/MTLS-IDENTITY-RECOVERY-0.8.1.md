# AIM OS 0.8.1 — mTLS Identity Recovery

0.8.0 validated the coordinator client private key with `curl` from the interactive Vagrant user. The key is intentionally mode 0600 and service-owned, so that test could fail with curl error 58 even while AIM Mesh itself had a valid identity. The probe also used the administrator credential against a cluster-authenticated worker endpoint.

0.8.1 runs the exact AIM Mesh mTLS client as `aimmesh`, reads `AIM_CLUSTER_KEY` locally from the root-controlled environment file, validates Ed25519 PKCS#8 syntax, certificate/key public-key equality and 0600 mode, then probes the worker. Malformed/mismatched coordinator client pairs are regenerated without rotating the cluster CA.

## Fabric status contract recovery

The 0.8.1 package also normalizes `/aim/v07/fabric/status` to the canonical release architecture identifier `commercial-symbiotic-secure-stack-fabric`. The release manifest, catalog, overview endpoint, Windows validator and Linux validator already used that identifier; the v07 producer alone retained the pre-commercial `symbiotic-secure-stack-fabric` value. Validation remains strict so future producer/contract drift fails closed.
## Control Center worker transport recovery

The Control Center worker inventory/control path previously created a plain `httpx.AsyncClient()` for an enrolled worker `https://` endpoint. That client used HTTPX's normal public CA trust rather than AIM Mesh's private cluster CA and coordinator client certificate, producing `CERTIFICATE_VERIFY_FAILED: self-signed certificate in certificate chain` even while the native fabric self-test succeeded. AIM OS 0.8.1 now routes every Control Center HTTPS worker request through AIM Mesh `coordinator_worker_client()`, preferring the enrolled `fabric_endpoint`. Release validation calls `/aim/v05/workers` and rejects any worker `compute_error`, preventing this transport split from recurring.

