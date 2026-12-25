# PS3Native

PS3Native is a **desktop engine/builder** for Windows, Linux, and macOS. It is not a standalone iOS library app.

The builder takes a user-supplied PS3 game and an exact supported profile, recompiles the game's PPU/SPU code ahead of time, links it with the shared PS3Native runtime and per-game iOS app template, and outputs:

```text
output/<TITLE_ID>/
├── <TITLE_ID>-PS3Native.ipa
├── data/
│   ├── dev_hdd0/
│   └── savedata/
├── build-manifest.json
└── INSTALL.txt
```

Install the generated IPA on the iPhone, copy the matching `data` folder into the app's Documents folder, and launch the game.

## Architecture

```text
Windows / Linux / macOS
└── PS3Native builder
    ├── identify game + verify exact hashes
    ├── extract EBOOT / PRX / SPU images
    ├── lift PPU PowerPC -> C/C++
    ├── lift SPU programs -> C/C++
    ├── apply exact game profile patches/settings
    ├── compile ARM64 guest + shared runtime
    ├── package per-game unsigned IPA
    └── prepare external data folder

iPhone
└── Generated per-game app
    ├── Cell runtime + LV2/PRX HLE
    ├── RSX -> Metal
    ├── touch HUD + controller + audio
    └── reads data/ from Documents
```

Supported games are added slowly through exact title/region/version/hash profiles. Unknown executable hashes are rejected instead of guessing patches from another revision.

First proof title: **Bakugan: Battle Brawlers BLES00758** (Europe). See `profiles/BLES00758.md`.

## Current state

- Desktop builder CLI skeleton: `doctor`, `inspect`, and `plan`
- Exact profile validation and executable SHA-256 verification
- IPA + data output layout and install manifest
- Native C core proof for big-endian guest memory and synthetic PPU/SPU DMA/mailbox behavior
- iOS app template kept under `templates/ios-app/` for generated per-game IPAs
- Desktop CI matrix for Windows, Linux, and macOS builder tests

Not implemented yet: real EBOOT/PRX extraction, PPU/SPU lifting integration, ARM64 guest compilation, and final IPA packaging. No retail PS3 game runs yet.

## Builder commands

```sh
python3 builder/ps3native_builder.py doctor
python3 builder/ps3native_builder.py inspect \
  --profile profiles/synthetic-phase0.json \
  --game-dir /path/to/game
python3 builder/ps3native_builder.py plan \
  --profile profiles/synthetic-phase0.json \
  --game-dir /path/to/game \
  --out output
```

## Boundaries

- No game dumps, game assets, firmware, keys, saves, or generated lifted game code in this repository.
- Finished generated apps do not use JIT.
- The builder runs only on desktop; the iPhone only installs the generated IPA and data folder.
- Signing must preserve extended-virtual-addressing and increased-memory-limit entitlements for real-game profiles.
