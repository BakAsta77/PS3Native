<div align="center">

# PS3Native

**PS3 games → native iOS. No emulator, no JIT.**

A desktop builder for **Windows, Linux and macOS** that recompiles a
supported PS3 game ahead of time into a finished per-game iPhone app —
one **Build** produces the IPA + data folder, then you sign and install
it with your favourite external app.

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
Your PS3 dump (ISO / extracted folder)
        │
        ▼
┌─────────────────────────────────────────────────────────┐
│  PS3Native builder  (Windows / Linux / macOS)           │
│                                                         │
│  inspect ──► extract ──► verify ──► decrypt ──► lift    │
│      exact title + SHA-256 profile check, no guessing   │
│                                                         │
│  lift:    PPU PowerPC ──► C/C++   SPU programs ──► C    │
│  compile: clang -target arm64-apple-ios + ld64.lld      │
│           guest + runtime/HLE, no Xcode on Win/Linux    │
│  package: guest.dylib inside the prebuilt iOS shell     │
└─────────────────────────────────────────────────────────┘
        │
        ▼
output/<TITLE_ID>/
├── <Game-Name>.ipa      finished per-game app (sign this)
├── guest.dylib          same module, kept for debugging
├── data/                game data folder for the iPhone
├── build-manifest.json
└── INSTALL.txt
        │
        ▼
Sign + install with an external app
(Impactor · Sideloadly · AltStore/SideStore · ESign · LiveContainer)
        │
        ▼
iPhone: tap the game's own icon ──► landscape launcher ──► Play
        fullscreen game + universal touch HUD
```

**One Build = IPA + data.** There is no separate shell step: the shell is
prebuilt once via macOS CI and bundled with the builder, and the guest
module is inserted into it during packaging.

**No Mac needed, no signing tool inside PS3Native — by design.** External
apps sign better; the builder never sees your Apple ID. The output IPA is
unsigned and must be signed with your own profile, preserving the shell's
entitlements (extended virtual addressing + increased memory limit).

## Per-game identity

Like nxnative-style per-game IPAs, each generated app carries the
**game's** identity, not the engine's:

- Output file is named after the game, e.g. `Bakugan-Battle-Brawlers.ipa`
- Home-screen / signer name is the game title from `PARAM.SFO`
- App icon is the game's own `ICON0.PNG`, expanded to all required
  sizes (120/152/167/180/1024, no alpha) inside the bundle
- The engine name and engine icon appear only in the desktop builder
  (and as a shell fallback before a game identity is injected)

## The iPhone app

- **Landscape launcher** (nxnative-style, black): left column — game
  icon, name, version, **Play**, data instructions, Control: Touch /
  Controller, Share Log, Clear Log / Reset; right column —
  **Game & Graphics** settings.
- **Settings, persisted and wired to the runtime:** Internal Resolution
  (720p 1× default), Upscaling, Anti-Aliasing (FXAA), Sharpness (CAS),
  Anisotropic Filtering, Color Profile, HD Textures, Performance
  Overlay. Settings the backend cannot honour yet log `NOT APPLIED`
  honestly instead of pretending.
- **Play goes fullscreen:** landscape, edge-to-edge, launcher hidden,
  touch HUD overlaid, gear button to exit/resume (guest keeps running).
- **Universal HUD for every ported game:** glassy spread layout — d-pad,
  both sticks, coloured △ ○ × □ face buttons, L1/L2/R1/R2 pills,
  SELECT/START, touch feedback + haptics, GameController support merged
  into slot 0. Only the name, icon and accent colour (derived from the
  game's icon) change per game.
- **Performance overlay pill:** FPS (published guest frames), CPU %
  (process, % of one core) and GPU ms (measured Metal present/blit
  time — iOS exposes no GPU-utilisation counter, so no fake %).
  Toggleable in settings, on by default.
- **Persistent log:** `Documents/ps3native.log` in Files, crash-safe
  (guest stdout/stderr unbuffered, fsync, 5 MB rotation to `.old`).
  Share Log shares the file itself — even after a crash.
- **Data layout:** game files live in `Documents/game/PS3_GAME`
  (also searched: `data/PS3_GAME`, `PS3_GAME` at the root) — no file
  moving needed if your folder is already set up.
- **Saves** under `dev_hdd0/home/00000001/savedata`, audio via a
  48 kHz stereo ring to AVAudioEngine (silent fallback, never crashes).

## Status

| Piece | State |
|---|---|
| Builder app (Windows/Linux/macOS GUI + CLI) | ✅ Working — Liquid Glass UI, stage tracker, parallel compile, cancel, resumable pipeline, one Build = IPA + data |
| ISO inspect / extract / hash verify | ✅ Proven on Bakugan BLES00758 (exact hashes, laptop + VM match) |
| SELF decryption | ✅ Bundled decryptor, exact-hash verified |
| PPU + SPU lift | ✅ 18,892 PPU + 2,526 SPU functions (Bakugan) |
| Guest + runtime/HLE compile → `guest.dylib` | ✅ Proven on Windows; runtime 159 TUs compile-checked for arm64 iOS |
| iOS shell (launcher, HUD, settings, log) | ✅ CI-built, installs and opens on iPhone 12 (iOS 27) |
| Guest boot | ✅ Guest loads, arena maps, ELF loads, HLE/SPU register, entry runs — heartbeat shows state running, flips advancing, HLE calls active |
| Rendering | 🔧 Present/scanout fix implemented (blit frames, black vertex colour, surface mirror) — **not device-proven yet**; last device frame was black despite flips |
| Gameplay | ❌ Not yet — no recognisable frame on device so far |
| Game library | 🌱 Growing title by title, exact per-game profiles |

> **Honest scope:** PS3Native does not run arbitrary dumps one-click.
> Each supported title needs an exact profile (title ID, region, version,
> executable hashes), HLE coverage and device testing. Unknown hashes are
> rejected — patches are never guessed from another revision. Guest
> vertex/fragment shader translation is not implemented yet; the current
> renderer is a fixed-function software RSX backend (DXT CPU-decoded,
> because A14 has no BC texture support).

## Supported titles

| Title | ID | Region | Status |
|---|---|---|---|
| Bakugan: Battle Brawlers | `BLES00758` | Europe | 🔧 First proof — guest runs and flips on device, rendering fix awaiting device proof |

**Bring your own dump.** No game data, firmware, keys, saves or lifted
game code is included in this repository — ever. Accepted input: a
decrypted-sector PS3 ISO with `PS3_GAME/PARAM.SFO`, an extracted folder
containing `PS3_GAME/`, or `PS3_GAME/` itself.

## Quick start (Windows / Linux / macOS)

Requirements: **Python 3.10+**, **LLVM clang + lld**, **Node.js**
(decryptor).

```powershell
winget install LLVM.LLVM
winget install OpenJS.NodeJS.LTS
```

```bash
# Linux
sudo apt install python3 clang lld nodejs
# macOS: brew install llvm node python3 (Xcode CLT clang also works)
```

Then launch the app:

- **Windows:** double-click `app/PS3Native.bat`
- **Linux/macOS:** `./app/PS3Native.sh`

Press **Build game from ISO…**, pick your dump, and watch the stage
tracker: Inspect → Extract → Verify → Decrypt → Lift → Compile →
Package. Interrupted builds resume — completed stages and compiled
objects are cached and skipped. When it finishes you get
`output/<TITLE_ID>/<Game-Name>.ipa` + `data/` + `INSTALL.txt`.

CLI equivalents:

```bash
python app/ps3native_app.py doctor          # check clang/lld/node
python app/ps3native_app.py build game.iso  # full pipeline, IPA + data
python builder/ps3native_builder.py --help  # inspect-iso / extract-iso / lift / plan
```

Then: sign the IPA with your external app (preserve entitlements),
install it, copy the `data/` contents into the app's Files folder
(`game/PS3_GAME` layout), open the game and tap **Play**. If anything
goes wrong, **Share Log** sends the persistent `ps3native.log`.

## Architecture notes

- **Static recompilation, no JIT** in the finished app — PPU/SPU code is
  lifted to C/C++ on desktop and compiled to native ARM64.
- **Exact profiles** (`profiles/<TITLE_ID>.json`): title, region, version
  and SHA-256 of every executable. Mismatch = stop, never guess.
- **Guest/shell split:** the builder produces the per-game IPA (shell +
  `guest.dylib` inside) and the data folder; the shell provides
  launcher, present, audio, input and saves behind a C ABI. Guest code
  touches no Apple frameworks directly.
- **Runtime/HLE** is compiled into the guest module: Cell PPU context,
  big-endian guest memory (4 GB-aligned arena), six virtual SPUs with
  256 KB local stores, LV2 dispatch, PRX/HLE registry, frame clock
  (60 Hz vblank/flip + FIFO drain) and a watchdog heartbeat
  (flips / last HLE / draws / clears / blits / nonzero pixels).
- **A14-safe textures:** RSX formats are mapped with device capability
  checks — DXT/BC CPU-decodes on A14 (no BC support; handing BC formats
  to Metal there aborts), ASTC transcode planned for the texture path.
- **Entitlements:** extended virtual addressing + increased memory
  limit; your signing app must preserve them.
- **Baseline device:** iPhone 12 (A14, 4 GB), iOS 17+.

Design research: [`docs/S2ARM_MODEL.md`](docs/S2ARM_MODEL.md) ·
[`docs/S2ARM_RESEARCH2.md`](docs/S2ARM_RESEARCH2.md) ·
[`docs/BUILDER.md`](docs/BUILDER.md)

## Repository layout

```text
app/          desktop builder GUI + pipeline + guest/runtime compile
builder/      CLI builder (inspect / extract / lift / plan)
profiles/     exact per-game profiles + checklists
templates/    iOS shell app template (SwiftUI launcher/HUD/settings)
include/ src/ shared runtime core (synthetic Phase 0)
tests/        unit tests (python -m unittest discover -s tests)
docs/         builder + research notes
```

## Recent changelog

- **Rendering present fix:** scanout/blit frames now presented, textured
  draws no longer multiplied by black vertex colour, draws mirrored to
  the guest surface, draw/clear/blit/nonzero diagnostics in the
  heartbeat. *(Implemented + harness-proven; device proof pending.)*
- **Universal HUD A + performance overlay:** glassy spread HUD for every
  game, FPS/CPU/GPU-ms pill, per-game accent from the game's icon.
- **Per-game identity:** IPA filename, app name and icon from the game
  (`PARAM.SFO` + `ICON0.PNG`); white-icon and engine-name issues fixed.
- **nxnative-style launcher:** old launcher removed; black landscape
  layout, Play fullscreen with HUD overlay and gear exit/resume.
- **Boot visibility:** guest state ABI + shell polling, boot pill with
  flips/last HLE, waiting slate, 256 MB guest stack, proven SPU/GCM env.
- **Persistent log:** crash-safe `ps3native.log`, Share Log shares the
  file; audio format crash (-10868) fixed with silent fallback.
- **One Build = IPA + data**, PLAY auto-loads the guest (no dev load
  buttons), runtime/HLE linked into the guest, halt stubs for
  declared-but-unlifted functions, engine icon for the builder.

## Credits & licenses

- **ps3recomp** — PPU/SPU lifters, runtime and HLE (MIT); bundled tools
  keep their license and attribution. ATRAC standalone components are
  LGPL-2.1 (see `third_party/at3_standalone/COPYING.LGPLv2.1` in the
  bundled tools).
- **Bakugan iOS recomp research** — SELF decryptor core (MIT, see
  `app/tools/LICENSE-bakugan-self.txt`).
- **S2Arm** — build-model inspiration (prebuilt shell + per-game guest
  package, external signing); Apache-2.0, no code copied.
- **LLVM clang/lld** — Apache-2.0 with LLVM exceptions (user-installed).
- Liquid Glass UI design adapted from MIT-licensed community skills,
  credited in the design skill notes.

## Legal

PS3Native contains no Sony firmware, keys, game data or lifted game code.
You must supply your own legally obtained game dump. This project is not
affiliated with Sony, Apple, or any game publisher.
