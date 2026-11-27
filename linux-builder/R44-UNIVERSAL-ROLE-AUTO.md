# r44 - Universal Single-ISO Role Automation

r44 removes build-time role selection. The generated media always carries `aim_role=auto`.

At first boot the appliance enters Solo bootstrap. Runtime fabric state then determines the role through the existing authenticated transactions:

- standalone remains Solo;
- admitting the first approved worker promotes the local unit to Coordinator;
- pairing/admission by an existing Coordinator converts the target unit to Worker.

No unauthenticated LAN election is introduced. Pairing codes, operator approval, enrollment tokens, cluster credentials and mTLS identity continue to protect cluster admission.

SSH follows runtime role: Solo and Coordinator default to root password + public key, Worker defaults key-only. Control Center can persistently disable password access on Solo/Coordinator or explicitly enable it on a Worker for troubleshooting. Public-key authentication remains enabled in every state.

Because fresh universal media intentionally exposes root/password SSH in Solo bootstrap, the historical appliance default password is rejected and a unique root password is required.
