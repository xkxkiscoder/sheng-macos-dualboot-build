# sheng-macos-dualboot-build

Automated macOS-runner build pipeline for Xiaomi Pad 6S Pro (`sheng`) HyperOS + macOS 27.3 (`26C5035r`) dual-boot images.

## License

Build scripts and patch helpers in this repository are provided under `BSD-2-Clause-Patent`.
Upstream projects (`UniXNU/UniXNU`, `UniXNU/UniXNU-sheng`, `UniXNU/NativeMetal`, `UniXNU/uefi-sheng`, `zus12873/SharkyWoA-UEFI-sheng`) remain under their respective licenses.

## Contents

- `.github/workflows/build-macos-hyperos-dualboot.yml`: `workflow_dispatch` build on `macos-26` using pinned upstream commits, delivering outputs to a private draft release.
- `patches/apply_macos_part_patch.py`: Patches `ShengUfs/RootLayout.h` and `UniXNU-sheng/package/SourceStorage.cpp` to prefer a GPT partition named `"macos"` over `"userdata"`, and compiles + runs host C++ regression tests including a dual-partition test (`userdata` + `macos`).
- `scripts/build_esp_and_root.py`: Builds a 512 MiB 4K-sector FAT32 `esp.img` with `EFI/` and `sharky-boot.cfg`, generates block-hash `.vroot` tables verified against `manifest.header.bin`, and builds `userdata-root.img` (`macos-root.img`).

No credentials, device identifiers, or Apple binaries are committed to this repository.
