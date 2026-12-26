# PS3Native app (Windows / Linux / macOS)

Desktop builder: supported PS3 dump -> finished IPA + data folder for iPhone
(one Build; prebuilt shell bundled at `app/shell/PS3Native-shell.ipa`).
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

## Build game from ISO
"Build game from ISO…" (or `python ps3native_app.py build <game.iso>`)
runs inspect → extract → profile-hash verify → SELF decrypt → lift →
parallel guest compile → package into `app/output/<TITLE_ID>/`
{<TITLE>-PS3Native.ipa, guest.dylib, data/, build-manifest.json,
INSTALL.txt}. Sign the IPA externally, install, copy data/ contents
into the app's Files folder. Resumable:
completed stages are skipped on re-run; your ISO is never modified.

Still needed on the build machine (not bundled yet):
- pinned ps3recomp checkout at `app/tools/ps3recomp`
  (or env `PS3NATIVE_PS3RECOMP`)
- SELF decryptor at `app/tools/self.mjs` + Node.js
  (or env `PS3NATIVE_SELF_DECRYPTOR`), unless a decrypted
  `EBOOT.elf` is placed next to `EBOOT.BIN`
