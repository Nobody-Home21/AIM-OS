# AIM OS 0.8.1 - bootstrap guard import packaging fix

Root cause: `control_plane_v05.py` imports `aim_mesh.bootstrap_guard_v64`, but
`patch-aim-mesh-v05.py` omitted the module copy. The coordinator exits with code 1.

This package adds the missing `copy_file()` step and explicit import validation.
The embedded Linux and Windows shared-core transport archives and all package
integrity metadata were regenerated. No privilege or bootstrap access check has
been removed or bypassed. The offline AIM Mesh payload itself is unchanged.

Module SHA256: `0644938cf13cb4adb068003f1f9f185845bfb3ec9e97b8b11a669bd51dc29486`
Patcher SHA256: `e8a00b7f2185c6a24f1a6405c1b59d07825395b720b1e24ef9cc6ef481abc20d`
Linux seal SHA256: `ac1a210dc35a82587dc8fe5fb276f735e8d8600b4dc19436b0fe6fff2044669b`
Windows seal SHA256: `f0201e07eb6717688efbaf2a7bf45c8a8419cb6eaa1825c12e94853b4aea25f8`

Use the accompanying one-time VM repair kit for an already deployed VM.
Validate actual coordinator readiness and completed first-boot state; package
integrity verification by itself is not proof of runtime readiness.
