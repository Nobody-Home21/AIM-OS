# HF21 cumulative verification report

Built from complete HF19 source with HF20 and HF21 patch sets integrated.

- Integrated HF20/HF21 regression: **13 passed, 0 failed**.
- Linux/Windows/nested source parity regressions: **5 passed, 0 failed**.
- Wider environment-supported application regression: **315 passed, 31 skipped,
  0 failed, 2 subtests passed**. Excluded tests depend on the MCP SDK
  unavailable in this runtime or on an existing HF19 fixture whose
  monkeypatched `os.chown` lacks Python 3.13 `dir_fd` support.
- Original comprehensive HF19 qualification reports are retained as **historical**
  artifacts, not re-labelled as post-merge test results.
- Live ISO boot, target Linux systemd, real audio.cpp runtime, audio model load,
  GPU/CPU capability, and production HA: **not executed**.

- ISO Builder r49 self-test: **PASS**.

The Linux/Windows installer core archives and the AIM OS nested release archive
were rebuilt and are checked by `tests/test_cumulative_package_hf21.py`.
Run `python3 tools/rebuild-release.py` after editing source to reseal hashes.
