# PS3Native

Working name for Banana's shared PS3-to-iOS native engine.

PS3Native is an engine-first project: one shared Cell runtime, LV2/PRX HLE layer, RSX-to-Metal graphics path, cinematic library/launcher, touch HUD, audio, input, saves, and diagnostics. Supported games are added slowly through exact per-title profiles and precompiled guest modules.

Phase 0 currently proves only the foundation:

- Native C core with explicit big-endian guest-memory helpers
- Synthetic PPU-style arithmetic
- Synthetic SPU local-store DMA and mailbox transfer
- SwiftUI iOS shell
- Metal triangle/frame loop
- Audio tone proof
- Touch/controller input proof
- Device, thermal, memory, and exportable log display
- Game-profile schema and validator
- Linux host tests and macOS unsigned-IPA CI

Phase 0 does **not** run a retail PS3 game yet.

## Boundaries

- No game dumps, game assets, firmware, keys, saves, or generated lifted game code in this repository.
- Exact title ID, region, version, and executable hashes are required for every supported profile.
- Finished native builds do not use JIT.
- New native guest modules arrive through updated signed IPAs or a builder-produced IPA; unsigned native code is not downloaded into the app.

## Local host test

```sh
cmake -S . -B build-host -DCMAKE_BUILD_TYPE=Release
cmake --build build-host --parallel
ctest --test-dir build-host --output-on-failure
python3 tools/validate_profile.py profiles/synthetic-phase0.json
```

## iOS build

CI builds an unsigned arm64 IPA on macOS. Signing must preserve the entitlements in `ios/PS3Native.entitlements` for later real-game profiles.
