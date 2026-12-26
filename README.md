<div align="center">

# PS3Native

**PS3 games → native iOS. No emulator, no JIT.**

A desktop builder for Windows and Linux (macOS works too, never required) that recompiles a supported
PS3 game ahead of time into a native ARM64 guest module for iPhone —
then you sign and install it with your favourite external app.

[![Builder CI](https://github.com/BakAsta77/PS3Native/actions/workflows/builder.yml/badge.svg)](https://github.com/BakAsta77/PS3Native/actions/workflows/builder.yml)
![Platforms](https://img.shields.io/badge/builder-Windows%20%7C%20Linux%20%7C%20macOS-blue)
![iOS](https://img.shields.io/badge/iOS-17%2B-black)
![License](https://img.shields.io/badge/license-MIT-green)

</div>

---

## How it works

PS3Native is **not** an emulator and **not** a standalone iOS library app.
It is a builder that runs on your computer:

```text
Your PS3 dump (ISO)
        │
        ▼
┌─────────────────────────────────────────────────────────┐
│  PS3Native builder  (Windows / Linux / macOS)           │
│                                                         │
│  inspect ──► extract ──► verify ──► decrypt ──► lift    │
│      exact title + SHA-256 profile check, no guessing   │
│                                                         │
│  lift:  PPU PowerPC ──► C/C++     SPU programs ──► C/C++ │
│  compile: clang -target arm64-apple-ios + ld64.lld      │
│           (no Xcode, no iPhoneOS SDK on Windows/Linux)  │
└─────────────────────────────────────────────────────────┘
        │
        ▼
output/<TITLE_ID>/
├── guest.dylib          native ARM64 guest module (ad-hoc signed)
├── data/                game data folder for the iPhone
├── build-manifest.json
└── INSTALL.txt
        │
        ▼
Sign + install with an external app
(Impactor · Sideloadly · AltStore/SideStore · ESign)
        │
        ▼
iPhone shell app: cinematic launcher · Metal renderer ·
touch HUD · GameController · saves · logs
```

**No Mac needed, no signing tool inside PS3Native — by design.** The iOS shell is prebuilt once via macOS CI; your Windows/Linux machine only builds the guest package. External apps already do
that better. The builder never sees your Apple ID.

## Status

| Piece | State |
|---|---|
| Builder app (Windows/Linux GUI + CLI) | ✅ Working — cinematic UI, stage tracker, resumable pipeline |
| ISO inspect / extract / hash verify | ✅ Proven on Bakugan BLES00758 |
| SELF decryption | ✅ Bundled decryptor, exact-hash verified |
| PPU + SPU lift | ✅ 18,892 PPU + 2,526 SPU functions (Bakugan) |
| Guest compile → `guest.dylib` | 🔧 In progress — demo proven on Windows + Linux, full-game compile being wired |
| iOS shell (launcher, Metal, HUD) | 🔧 Template + A14-safe texture formats + guest loader; device proof pending |
| Game library | 🌱 Growing title by title, exact per-game profiles |

> **Honest scope:** PS3Native does not run arbitrary dumps one-click.
> Each supported title needs an exact profile (title ID, region, version,
> executable hashes), HLE coverage and device testing. Unknown hashes are
> rejected — patches are never guessed from another revision.

## Supported titles

| Title | ID | Region | Status |
|---|---|---|---|
| Bakugan: Battle Brawlers | `BLES00758` | Europe | 🔧 First proof — lift complete, guest compile in progress |

Bring your own dump. No game data, firmware, keys or lifted game code
is included in this repository — ever.

## Quick start (Windows / Linux)

Requirements: **Python 3.10+**, **LLVM clang + lld**, **Node.js** (decryptor).

```powershell
winget install LLVM.LLVM
winget install OpenJS.NodeJS.LTS
```

```bash
# Linux
sudo apt install python3 clang lld nodejs
```

Then launch the app:

- **Windows:** double-click `app/PS3Native.bat`
- **Linux/macOS:** `./app/PS3Native.sh`

Press **Build game from ISO…**, pick your dump, and watch the stage
tracker: Inspect → Extract → Verify → Decrypt → Lift → Compile → Package.
Interrupted builds resume — completed stages are skipped.

CLI equivalents:

```bash
python app/ps3native_app.py doctor          # check clang/lld
python app/ps3native_app.py build game.iso  # full pipeline
python builder/ps3native_builder.py --help  # inspect-iso / extract-iso / lift / plan
```

## Architecture notes

- **Static recompilation, no JIT** in the finished app — PPU/SPU code is
  lifted to C/C++ on desktop and compiled to native ARM64.
- **Exact profiles** (`profiles/<TITLE_ID>.json`): title, region, version
  and SHA-256 of every executable. Mismatch = stop, never guess.
- **Guest/shell split:** the builder produces `guest.dylib` + data; the
  prebuilt iOS shell provides launcher, Metal rendering, audio, input and
  saves behind a C ABI. Guest code touches no Apple frameworks directly.
- **A14-safe Metal:** RSX texture formats are mapped with device capability
  checks (e.g. DXT/BC formats CPU-decode on A14, which has no BC support)
  instead of crashing on invalid pixel formats.
- **Entitlements:** the shell requests extended virtual addressing +
  increased memory limit; your signing app must preserve them.
- **Baseline device:** iPhone 12 (A14, 4 GB), iOS 17+.

Design research: [`docs/S2ARM_MODEL.md`](docs/S2ARM_MODEL.md) ·
[`docs/S2ARM_RESEARCH2.md`](docs/S2ARM_RESEARCH2.md) ·
[`docs/BUILDER.md`](docs/BUILDER.md)

## Repository layout

```text
app/          Windows/Linux builder GUI + pipeline + guest compile
builder/      CLI builder (inspect / extract / lift / plan)
profiles/     exact per-game profiles + checklists
templates/    iOS shell app template (SwiftUI + Metal)
include/ src/ shared runtime core (synthetic Phase 0)
tests/        unit tests (python -m unittest discover -s tests)
docs/         builder + research notes
```

## Credits

- ps3recomp — PPU/SPU lifters and runtime (MIT); bundled tools keep
  their license and attribution.
- Bakugan iOS recomp research — SELF decryptor core (MIT).
- S2Arm — build-model inspiration (shell + per-game guest package);
  no code copied.
- LLVM clang/lld — Apache-2.0 with LLVM exceptions (user-installed).

## Legal

PS3Native contains no Sony firmware, keys, game data or lifted game code.
You must supply your own legally obtained game dump. This project is not
affiliated with Sony, Apple, or any game publisher.
