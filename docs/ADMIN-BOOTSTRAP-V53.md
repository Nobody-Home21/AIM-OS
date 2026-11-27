# AIM OS v53 one-time administrator bootstrap

Universal ISO installations create a cryptographically random `aim-bootstrap-...` credential during Debian late-stage installation. The raw credential exists only while first-run administration is pending and is rendered on the local getty login screen. It is not baked into the ISO and is not used as the persistent `AIM_ADMIN_KEY`.

The Control Center detects pending bootstrap state before normal login. The temporary credential can authenticate only `/aim/v53/bootstrap/verify` and `/aim/v53/bootstrap/complete`. It is never stored in browser `sessionStorage` and cannot authorize ordinary AIM administrator APIs.

Successful completion validates the replacement key, rejects collisions with cluster/interface credentials, atomically updates `AIM_ADMIN_KEY` and AIM Mesh `security.json`, removes the temporary-key file and local-console issue, writes a completion marker containing no old-key hash/value, clears browser authentication state, and requires a fresh sign-in with the new administrator key.

After completion, `aim-os-root-welcome` displays no AIM credentials. The completion marker prevents repair or reboot from regenerating the temporary key.
