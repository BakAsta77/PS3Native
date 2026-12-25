# PS3Native desktop builder

## Correct product shape

PS3Native is an nxnative-like desktop engine/builder. It runs on Windows, Linux, and macOS, compiles a supported PS3 game ahead of time, and produces a per-game iOS IPA plus an external data folder.

It is **not** a standalone iOS engine/library IPA that the user installs first.

## Pipeline

1. User supplies a legally obtained PS3 dump/folder on desktop.
2. Builder identifies title ID, region, version, and executable hashes.
3. Builder rejects unknown revisions.
4. Builder extracts EBOOT, PRX modules, and SPU images.
5. PPU PowerPC and SPU programs are lifted to C/C++.
6. Exact profile patches and settings are applied.
7. Guest code and shared runtime are compiled for ARM64.
8. Builder packages `<TITLE_ID>-PS3Native.ipa`.
9. Builder prepares `data/` with game data, `dev_hdd0`, saves, shader cache, and logs layout.
10. User signs/installs the IPA and copies `data/` to the app Documents folder.

## Host packaging routes

- **macOS:** Xcode/iPhoneOS SDK is the primary IPA packaging route.
- **Linux:** cross Clang/LLD with an iPhoneOS SDK/toolchain; Bakugan's downstream work proves this shape is possible, but it is experimental.
- **Windows:** builder/recompiler runs natively; final IPA packaging needs a cross toolchain or a prebuilt iOS runtime template that the builder links/packages without Xcode.

The builder must report which packaging route is available instead of silently producing a broken IPA.

## Phase 0 exit proof

- Builder CLI runs on Windows, Linux, and macOS CI.
- Synthetic profile/game inspection verifies exact hashes.
- Output layout contains manifest, install instructions, and data folder.
- Synthetic PPU/SPU core test passes.
- No standalone iOS engine IPA is presented as the product.

## Next phases

1. Integrate ps3recomp PPU/SPU lifters behind builder stages.
2. Add EBOOT/PRX/SPU extraction and unresolved-call reporting.
3. Compile a synthetic guest module into the iOS app template.
4. Package a generated test IPA + data folder from desktop.
5. Choose first real proof title and exact dump.
