# AIM OS 0.8.1 v65 HF19 — Enrollment, worker portal, and Control Center audit

**Release:** AIM OS 0.8.1 v65 HF19, using the supplied AIM Mesh 0.15.2 base  
**Audit date:** November 25, 2026  
**Baseline:** `AIM-OS-0.8.1-v65-HF18-ISO-App-Sanity-Fixed.zip`  
**Qualification:** Source, isolated integration, browser, and builder validation; live appliance deployment was not executed.

## 1. Outcome and scope

HF19 repairs the reported enrollment failure, adds a dedicated worker enrollment portal, implements discovery followed by administrator-approved automatic first enrollment, and corrects Control Center navigation clipping. It also closes related failures found while tracing installation, identity recovery, approval transport, service activation, concurrent requests, and release packaging.

The central operational rule is persistent: **an existing, partial, or historical enrollment prevents automatic adoption by another coordinator.** Loss of contact with the old coordinator does not erase that rule. Recovery and deliberate replacement remain available through the worker portal and root administration commands.

AIM terminology matters here. An **Orchestrator** is the coordinator that owns control, storage, applications, and membership administration. A **Collaborator** is a worker. Discovery finds an Orchestrator; it does not promote a worker or make one worker the authority for another.

The changes retain the HF18 application and builder baseline. They do not introduce a new inference engine, replace the supplied AIM Mesh version, or claim additional hardware qualification. The implementation and regression evidence are available in the [enrollment engine](../core/aim-os-v05/py/enrollment_v59.py), [discovery implementation](../core/aim-os-v05/py/enrollment_discovery_hf19.py), [worker portal](../core/aim-os-v05/py/worker_portal_hf19.py), and [release qualification record](../audit/hf19/qualification.json).

## 2. Exact cause of the reported failure

The original command returned `"enrolled": true` and then failed while applying the Collaborator role with “Collaborator awaits enrollment.” These messages came from two parts of the installation using different identity locations.

AIM Mesh's `default_state_dir()` uses `AIM_MESH_STATE_DIR` when that variable is present. Otherwise it uses the calling user's home directory plus `.aim-mesh`. The installed service environment selected `/var/lib/aim-mesh`, while an interactive root invocation of the HF18 helper did not inherit systemd's environment file. Its enrollment subprocess could therefore create the node identity, device key, certificates, and credentials under `/root/.aim-mesh`.

HF18's role gate inspected `/var/lib/aim-mesh/fabric`. Consequently, remote enrollment could succeed, the CLI could print success, and the subsequent role activation could still report that no enrollment existed. Retrying with the same package was particularly problematic because the remote single-use token might already have been consumed.

A second issue concerned service ownership. Credentials written by an interactive root operation must also be readable by the installed worker service account. Correct placement alone is insufficient if private files remain inaccessible to `aimmesh`.

HF19 addresses both defects. The installed environment determines the canonical state directory; the validated `AIM_MESH_STATE_DIR` is passed explicitly through helper execution. The enrollment engine, role checks, worker unit paths, recovery, and credential store use that same location. Private key and credential permissions are normalized for the service account without making them publicly readable. Success now distinguishes saved credentials from completed activation, and activation failures retain a recoverable identity. See the [role policy](../core/aim-os-v05/py/role_policy_v59.py), [helper dispatch](../core/aim-os-v05/bin/aim-os-node-helper-v05), and [enrollment regression tests](../tests/test_enrollment_hf19.py).

## 3. Delivered capabilities

| Area | HF19 behavior |
| --- | --- |
| CLI enrollment | Uses the installed identity location, validates the response, and reports activation separately from credential commitment. |
| Original HF18 recovery | Detects the root-home identity mismatch and can recover the original enrollment instead of requesting another identity. |
| Worker web administration | Dedicated authenticated HTTPS portal on TCP 7846, with JSON upload, status, recovery, and explicit replacement. |
| Automatic first enrollment | Fresh workers discover compatible coordinators, request approval, receive an authenticated encrypted package, and enroll automatically after approval. |
| Existing membership | Current credentials, partial artifacts, retained trust, historical membership, and legacy evidence block automatic replacement. |
| Coordinator approval | Control Center displays enrollment requests and validates the worker pairing code over HTTPS or a loopback tunnel. |
| Compute admission | Existing approval of the enrolled Collaborator remains a separate authorization step. |
| Navigation | All 14 Control Center navigation entries remain reachable at short desktop heights and narrow viewports. |
| Installation and repair | New services are role-gated; the supplied repair preserves membership and backs up affected installed files. |
| Legacy Windows VM path | A preflight blocks automatic enrollment over existing or historical identity; fresh legacy provisioning is not newly certified as an end-to-end Windows deployment. |

The worker portal is an enrollment administration surface. It does not provide a general command shell, arbitrary filesystem operations, application installation, or a worker-hosted copy of the coordinator's full Control Center. Service setup is defined in [enrollment setup](../core/aim-os-v05/py/enrollment_setup_hf19.py).

## 4. Upgrade and recover the reported appliance

Apply HF19 to the coordinator first, then the workers. This makes the request APIs, secure Control Center, and compatible discovery advertisement available before fresh workers start seeking approval. Schedule the repair when workloads have drained; the repair checks for active workload or agent ownership before modifying installed files.

From the extracted HF19 package, run as root:

```bash
bash Repair-HF19-Enrollment.sh
```

The [repair script](../Repair-HF19-Enrollment.sh) verifies the sealed core and component hashes before installation, checks the required AIM Mesh version and explicit role, and creates a private backup under `/var/lib/aim-os/hf19-repair-*`. Its backup includes affected installed code, configuration, identity material, service definitions, and relevant role guard files. The backup contains sensitive credentials and is protected by root-only filesystem access; it is not described as an encrypted archive.

For a worker affected by the original traceback, inspect and recover with:

```bash
aim-os-enroll status
aim-os-enroll resume
aim-os-enroll status
```

The repair already attempts recovery for a complete existing or recoverable legacy identity. Running `resume` explicitly is useful if activation still needs attention afterward. The recovery path checks the saved identity rather than silently generating a replacement key. When recovering `/root/.aim-mesh`, it retains a restricted recovery copy and validates the saved certificate and coordinator binding before committing the canonical files.

Do not treat the earlier `enrolled: true` response as proof that the original token remains usable. If a reply was lost after token consumption, or only an incomplete identity remains, use the portal's recovery/replacement workflow. Repeatedly issuing the old join command cannot reconstruct an unavailable remote response.

The repair does not automatically restore its entire backup if a later validation step fails. It reports the backup location and leaves recovery available. Restoring selected code or identity files is an administrator-directed operation; restoring obsolete membership over newer valid state would itself risk inconsistency.

## 5. Open and verify the worker portal

Open:

```text
https://WORKER-IP:7846/
```

Obtain the per-node access key and certificate fingerprint from that worker's trusted root console or an already trusted administrative session:

```bash
aim-os-enroll portal-key
aim-os-enroll portal-fingerprint
```

The portal creates a local TLS certificate when none exists. For initial access, compare the browser's SHA-256 certificate fingerprint with the value obtained through that independent trusted session. A browser certificate warning alone does not authenticate an appliance. After matching the intended certificate, enter the portal key in the portal's password field.

The portal key is distinct from the coordinator administrator key and from the temporary worker pairing code. The UI keeps the entered key in tab memory; it does not put it in URLs, cookies, local storage, or session storage. Locking the portal clears its in-memory access state. Authenticated requests are restricted to the same origin, and responses are marked noncacheable.

The status view shows the node identity, coordinator binding, worker service state, automatic-enrollment eligibility, recovery requirements, and discovery status. A failed or unavailable service-status query is reported as unavailable rather than allowing that query to hold the portal indefinitely. Discovery errors do not disable manual upload and recovery. See the [portal server tests](../tests/test_worker_portal_hf19.py) and [portal browser tests](../tests/test_worker_portal_ui_hf19.py).

## 6. Preferred workflow: discover, approve, and enroll

A newly installed Collaborator starts its enrollment portal and discovery service. The worker listens to the existing AIM OS IPv4 discovery broadcasts on **UDP 7819**, normally within the same broadcast domain. It creates a durable enrollment request and a locally generated 26-character base32 pairing code containing 128 bits of randomness.

If exactly one compatible coordinator is discovered, the worker submits the request and waits. If multiple coordinators are present, the portal requires an explicit selection. Initial discovery collects for at least 12 seconds because coordinator announcements normally repeat every 10 seconds. A short scan must not automatically select whichever announcement happens to arrive first.

On the intended coordinator, open:

```text
https://COORDINATOR-IP:7845/control
```

For its first self-signed certificate, obtain the coordinator fingerprint independently:

```bash
openssl x509 -in /etc/aim-os/tls/server.crt -noout -fingerprint -sha256
```

Sign in to the secure Control Center and open **Cluster**. In **Worker enrollment requests**, compare the node name, source address, enrollment request node ID, and request fingerprint with the intended worker. Enter the pairing code shown in that worker's authenticated portal, then choose **Approve enrollment**.

The coordinator checks the code before generating a package. It encrypts the expiring package for that request. The worker retrieves it, authenticates and decrypts it, validates the package's pinned HTTPS endpoint, obtains its fabric credentials, and starts the worker service. The bootstrap request identity comes from the role manifest; the native Mesh node ID created or retained during enrollment is separately reported. They need not have identical formatting.

**Two approvals are intentional.** Enrollment approval authorizes delivery of credentials to the intended fresh worker. The existing **Enrolled workers awaiting compute approval** action authorizes that enrolled Collaborator to execute workloads. The first approval does not silently bypass the second. A worker with valid credentials and a running agent can therefore still be awaiting compute admission.

Rejecting a request prevents that request from enrolling. Creating another request is a deliberate worker-portal action. Ordinary pending polling is bounded; communication errors delay retries. The implementation does not automatically switch a pending request to a different coordinator.

## 7. Manual enrollment and state handling

Manual upload remains available when broadcast discovery is blocked, the nodes are on different subnets, the old coordinator is unavailable, or the administrator prefers a direct package transfer. In the intended coordinator's Control Center, select **Download Enrollment Package**. The default exported package expires after 15 minutes and uses a single-use token.

Upload that JSON file through the authenticated worker portal. HF19 validates the package before changing membership: size, schema, expiry, HTTPS URL, trust checksum, certificate parsing, and credential shape. Uploaded bytes are placed in a private temporary file and removed afterward. The equivalent fresh-worker CLI operation remains:

```bash
chmod 600 /root/aim-enrollment.json
aim-os-enroll join /root/aim-enrollment.json
```

A file supplied to the root CLI must be a root-owned regular file with mode 0600. Manual enrollment still requires the existing compute approval afterward.

| Observed worker state | Automatic enrollment | Intended next action |
| --- | --- | --- |
| `new`, with no membership evidence | Permitted | Discovery/approval or manual package upload. |
| `legacy_recovery_required` | Blocked | Resume the original HF18 root-home identity after applying HF19. |
| `enrollment_incomplete` | Blocked | Resume a saved valid response if available; otherwise explicitly replace through the portal. |
| `enrolled`, activation incomplete | Blocked | Recover/start existing enrollment; retain the saved credentials. |
| `enrolled`, coordinator offline | Blocked | Keep current membership; investigate connectivity or deliberately replace it. |
| `detached`, with historical membership | Blocked | Use deliberate manual enrollment/replacement; discovery cannot adopt it. |
| Ambiguous/corrupt historical state | Blocked | Inspect local diagnostics and use explicit recovery; do not assume it is a fresh worker. |

Discovery additionally displays request states such as discovering, selection required, pending, approved, rejected, expired, completed, or blocked. These describe the enrollment request, not current workload eligibility. The [discovery tests](../tests/test_discovery_enrollment_hf19.py) exercise history protection and concurrent manual/automatic attempts.

## 8. Deliberate replacement when the old coordinator is unavailable

The portal exposes replacement controls whenever automatic enrollment is blocked, including partial or historical states. Supply a fresh package from the intended new coordinator, choose whether the previous membership has been revoked or its coordinator is unreachable, and type the displayed `REPLACE <node-id>` confirmation.

Before moving old credentials, the shared engine validates the incoming package and local prerequisites, refuses active owned work, stops the worker services, and writes persistent historical evidence. The old identity and configuration are retained in a root-only recovery directory. This order prevents a power interruption halfway through replacement from making the worker appear eligible for automatic adoption.

Acknowledging an unreachable coordinator does not revoke anything on that unavailable system. Its old membership remains an administrative follow-up: revoke or remove it when that coordinator becomes reachable again. A backup also preserves the old private identity, so it must stay private and must not be copied to another active node.

Replacement can still fail after the old identity has been backed up—for example, if the new coordinator consumes a token and the response is interrupted. HF19 retains partial state and requires recovery instead of cycling through identities automatically. An explicit replacement is not an assurance of uninterrupted execution, and it is not an automatic cluster failover mechanism.

## 9. Security boundaries and resource limits

Discovery packets are untrusted hints. They supply no accepted trust anchor. Bootstrap HTTP carries request metadata and encrypted approval material; it does not carry the plaintext pairing code, administrator key, or plaintext enrollment bundle. The client connects only to the observed datagram peer, discards advertised DNS names, rejects conflicting literal addresses, and does not follow redirects or use environment-configured HTTP proxies.

Approval uses AES-256-GCM with a fresh 96-bit nonce and binds the ciphertext to the request ID, request node ID, and request fingerprint. The local 128-bit pairing code authenticates the approved handoff. The AES key is 256 bits; the code contributes 128 bits of random secret material. A spoofed discovery beacon cannot create a valid approval without that code. An attacker on the discovery network can still interfere with availability; this mechanism does not make broadcast transport reliable against deliberate disruption.

The coordinator approval API requires administrator authorization and a loopback backend peer supplied by the HTTPS proxy or local tunnel. The proxy strips client forwarding headers before contacting the backend. The UI also refuses pairing-code entry over remote cleartext HTTP. Initial certificate verification remains necessary to establish that the browser is connected to the intended coordinator.

| Boundary | Implemented limit or behavior |
| --- | --- |
| Enrollment JSON | Maximum 64 KiB; expiry and pinned HTTPS trust checked. |
| Portal request body | Maximum 80 KiB; one Content-Length; transfer encoding rejected. |
| Discovery request body | Maximum 8 KiB, including a bounded streaming read. |
| Discovery response | Maximum 96 KiB; redirects rejected. |
| Coordinator request store | Maximum 256 requests, eight per source address, and 8 MiB aggregate serialized state. |
| Request lifetime | 24 hours; approved packages retain their shorter token lifetime. |
| Portal concurrency | Sixteen connection slots and one mutating portal action at a time. |
| Enrollment mutation | Shared process lock; historical state rechecked inside the join operation. |
| Private state | Restricted directories, private files, atomic writes, and symlink/file-type checks at relevant entry points. |
| Activation failure | Credentials retained; Resume required; no automatic second join. |

Large-store regression tests cover many encrypted packages exceeding the former 1 MiB read threshold. Capacity checks occur before replacement of the durable store, and routine polls do not rewrite the entire store. Enrollment response validation checks the issued device key, certificate chain, validity interval, node identity, and required mutual-TLS usages before commitment.

## 10. Control Center navigation and usability repairs

The clipping defect was addressed in the navigation container and responsive layout. Desktop navigation now owns its vertical scrolling, so lower entries remain reachable when the viewport is short or browser zoom reduces available space. Selecting an offscreen item brings it into the visible navigation area. Content scrolling does not displace the desktop sidebar.

At compact widths the menu has an explicit toggle and a bounded vertical list. Selecting a page closes the menu; Escape returns focus to the toggle. Active entries expose `aria-current`, keyboard focus is visible, and long labels and fingerprints wrap rather than extending beyond the screen.

Enrollment request cards refresh without discarding an operator's pairing-code draft when the request has not changed state. Successful actions clear the code. The worker portal similarly preserves correction inputs after failed uploads and refreshes status after operations that may have saved credentials but failed activation.

The [Control Center browser tests](../tests/test_ui_layout_hf19.py) visit all 14 navigation entries across desktop, short-height, and mobile-sized viewports. The [enrollment DOM tests](../tests/test_enrollment_ui_hf19.cjs) exercise approval actions, transport restrictions, rendering, and draft preservation. These tests use isolated responses and test credentials, not production connections.

## 11. Extended validation results and evidence

| Validation area | Result and interpretation |
| --- | --- |
| HF18 application baseline | 392 passed, one skipped; see [baseline log](../audit/hf19/baseline.log) and [baseline XML](../audit/hf19/baseline.xml). |
| Final application suite | 526 passed, one PowerShell-dependent case skipped, zero failed; two additional subtests passed. Thirty dependency/lifecycle deprecation warnings. Real-browser cases are included in this total. |
| Browser checks | 30 tests passed across Control Center and worker portal behavior/layout. |
| JavaScript DOM checks | 101 checks passed across the applicable suites. |
| Builder validation | 14 suites completed successfully; 56 unittest cases passed and seven root/host-dependent cases skipped, plus two script-style suites passed. Builder self-test passed. No bootable ISO was built here. |
| Source syntax | 94 Python sources and 40 shell scripts passed syntax checks. |
| Core static analysis | No new pyflakes diagnostics and no undefined names. Ten pre-existing unused-import/variable/redefinition warnings remain, down from twelve in the baseline. |
| Release packaging gate | 15 tests and two subtests passed after rebuilding; covers shared-core parity, installer seals, checksum inventory, Windows dependency mapping, and web startup. |
| Live appliance qualification | Not executed in this workspace. |

Tests cover the original identity-location defect, service-account access, preserved recovery identity, invalid and expired bundles, response validation, approval authentication, old-coordinator protection, portal authorization, malformed uploads, concurrent actions, activation failure, large request stores, navigation reachability, and Windows guest enrollment preflight behavior. The [Windows preflight tests](../tests/test_windows_enrollment_hf19.py) execute the extracted shell guard against private fixtures, including partial identities, custom state locations, broken symlinks, historical backups, and hostile environment text treated as data.

The [complete enrollment integration test](../tests/test_hf19_enrollment_integration.py) connects the real canonical coordinator token/enroll handlers, discovery request store, administrator approval, real encrypted handoff, shared join/activation logic, and native credential readers. It verifies the issued node key, a signed workload lease, single-use token rejection on replay, and the final prohibition on another automatic enrollment. Network routing and operating-system operations use fixtures in that test; the separate local HTTPS tests exercise real TCP/TLS and invalid-CA rejection.

The final [qualification record](../audit/hf19/qualification.json) is the release-level evidence index. Historical audit directories remain historical evidence; their earlier counts are not substituted for the HF19 results. Source and test links in this report refer to the files delivered in this release.

## 12. Practical qualification boundaries

The workspace tests did not boot a rebuilt ISO, install a live Windows VM, run the complete appliance services under the target systemd installation, qualify GPU drivers, or measure real inference throughput. Browser tests establish rendering and UI behavior against controlled APIs; they do not establish availability of a particular site's network path.

Automatic discovery uses the existing IPv4 broadcast channel. Routers, VLAN boundaries, SD-WAN links, and host firewalls can prevent those announcements from reaching a worker. The HTTPS upload workflow remains the supported fallback across those boundaries. Existing firewall policy is retained unless firewall configuration is explicitly requested by the installer.

A complete or conflicting identity cannot always be repaired without local judgment. When the saved evidence is insufficient or inconsistent, HF19 blocks automatic replacement and makes the portal available. Fresh legacy Windows VM provisioning retains its established transport workflow and was not newly certified end to end; its preflight now prevents automatic replacement of existing worker enrollment.

After applying the release to the actual environment, verify the secure coordinator page, worker portal, recovered node identity, worker service, enrollment request approval, and separate compute approval on a representative worker before expanding deployment. Those observations complete the appliance-specific validation that source, isolated network tests, and browser tests cannot provide.

## 13. Reproduce the validation

Use a disposable development environment, not the appliance service environment. Install `tests/requirements-hf19.txt`, then run `python tests/run-regressions.py`. Set `AIM_TEST_BROWSER` to an installed Chromium executable to include the real-browser suites; otherwise those tests explicitly skip. The optional UI test dependency pins are in `tests/requirements-ui-hf19.json`. Set `NODE_PATH` to that isolated dependency directory before running the seven `.cjs` suites. Run `bash linux-builder/selftest-builder.sh` for the builder gate.

The release rebuild command is `python tools/rebuild-release.py`. It regenerates the Linux and Windows shared cores, application payload, embedded builder, manifests and checksums from the supplied source. Run packaging validation after rebuilding. The final delivery contains the same original AIM Mesh archive in all three original locations; `audit/hf19/canonical-mesh-preserved.json` records their hashes.
