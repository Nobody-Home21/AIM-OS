# r45 one-time administrator bootstrap

The universal ISO creates a unique temporary administrator credential per installation during Debian late-stage setup. The key is never baked into the reusable ISO. It is shown on the local getty screen together with a dynamically rendered IPv4 Control Center URL. AIM OS first boot preserves that exact credential and exposes it only to the v53 first-run bootstrap flow.

Control Center requires replacement before normal UI admission. Successful replacement atomically changes the persistent administrator key, retires and deletes the temporary credential and issue file, clears browser authentication state, and requires a fresh login. The completion marker contains no old-key value or hash and prevents repair/reboot regeneration.
