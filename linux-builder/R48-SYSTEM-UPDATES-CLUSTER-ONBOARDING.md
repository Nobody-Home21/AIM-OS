# r48 System Updates and Cluster Onboarding

r48 bundles AIM OS 0.8.1 v55 while retaining the universal-image, first-run administrator-bootstrap, late-stage verification, and runtime-install recovery behavior from r44-r47.

The payload adds read-only automatic package checks, cluster-wide pending/security/reboot visibility, explicit per-node package installation, and the guided one-sided Solo-to-Coordinator/Worker pairing flow. The ISO remains role-neutral: every fresh installation boots as Solo and runtime admission determines its final role.

The builder continues to validate the nested release manifest, checksums, canonical AIM Mesh payload, sealed shared-core layout, and installer prerequisite contract before modifying Debian installation media.
