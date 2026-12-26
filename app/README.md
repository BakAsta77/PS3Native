# PS3Native app (Windows / Linux / macOS)

Desktop builder: supported PS3 dump -> guest.dylib + data folder for iPhone.
Signing/installing: use an external app (Impactor, Sideloadly,
AltStore/SideStore, ESign). This app never handles Apple IDs.

## Run
- Windows: double-click `PS3Native.bat` (needs Python 3.10+ from python.org,
  tick "Add to PATH"; and LLVM clang+lld from releases.llvm.org)
- Linux/macOS: `./PS3Native.sh` (python3 + clang + lld from your package manager)

No Apple software / Xcode / iPhoneOS SDK needed on Windows or Linux.

## CLI
- `python ps3native_app.py doctor` — check clang/lld
- `python ps3native_app.py demo` — build demo guest.dylib (proof)
- Full builder: `python ../builder/ps3native_builder.py --help`
  (inspect-iso, extract-iso, lift, plan)

## Status
Prototype on branch `win-linux-builder`. Proof title: Bakugan BLES00758.
Guest compile proven; shell app + device dlopen proof pending.
