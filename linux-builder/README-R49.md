# HF10 storage repair

ISO staging and package resolution now use capacity-checked Linux disk workspaces. The slim repository uses isolated signed APT download-only resolution without extracting package payloads. Set `AIM_BUILD_WORK_BASE` to a larger Linux disk if needed; `/tmp` is not a default workspace. Older release notes below are historical.

# AIM OS Debian Master Builder — r49 RC1

Extract this entire package. On Windows, double-click **Build-Image.cmd**. On Linux:

```bash
sudo ./linux-builder/build-image.sh
```

Choose your Debian 12/13 amd64 minimal/netinst ISO and enter settings once. The builder prepares the selected dependency bundle, pinned source/runtime, Python wheelhouse, unattended installer and image integrity checks. Internet access is required during preparation. Windows requires administrator rights and WSL2; initial virtualization setup may require a reboot.

**The generated installer erases the selected disk.** `auto-single` refuses ambiguous multi-disk systems; select a stable `/dev/disk/by-id/...` target when needed. Protect generated installation media and replace the temporary web administrator key after first boot.

The included runtime is `AIM-OS-0.8.1-v56-RC1-Adaptive-Fabric-MCP-KV.zip`. It contains the implementation and regression suite. Optional apps and third-party MCP packages remain on-demand downloads. This master package contains source/build inputs; an actual ISO was not built in this session.

Read [RELEASE-R49-RC1.txt](RELEASE-R49-RC1.txt) for the architecture, cache limits, tested features, hardware support boundaries and production qualification sequence. This is a release candidate until boot, GPU, real inference and failure tests pass on your equipment.
