# S2Arm build model — research for PS3Native (2026-12-26)

Question from Banana: S2Arm (Switch -> iPhone) compiles games from a
Windows/Mac launcher without each user owning a Mac build setup. Can
PS3Native do the same?

## What S2Arm actually does (verified in its public repo, Apache-2.0)

- One prebuilt library/shell app holds every game; users sign it once with
  their own Apple ID (Impactor / apple-codesign on Windows, Xcode on Mac).
- Per game, the launcher produces a package whose native code is a Mach-O
  arm64 dylib written by pure Python (`ios/macho_dylib.py`): no Apple
  linker, no iPhoneOS SDK on the user's machine. The file carries a
  reserved signature area plus a linker-style ad-hoc signature, so
  zsign/rcodesign/Impactor can replace it in place with the user's team
  signature; library validation then passes because shell and guest share
  the team.
- This works because Switch guest code is already ARM64: S2Arm rewrites
  the binary, it does not compile C++ against iOS libc/libc++.
- The shell/runtime itself is still built by the maintainers with Xcode
  (their toolchain code locates the user's Xcode on Mac; the Windows line
  never invokes Apple tools).
- Requirements: iOS 18+, A14+, bring your own games/keys, free or paid
  Apple ID signing, one app slot for the whole library.

## What transfers to PS3Native

1. **One signed shell app** (runtime + cinematic launcher + library),
   prebuilt unsigned on macOS CI per release, signed by the user.
   Adding a game never spends another signing slot.
2. **Per-game guest dylib + data folder**: builder on Windows/Linux/macOS
   lifts PPU/SPU, compiles guest code, packages `guest.dylib` +
   `data/`; signing replaces the ad-hoc signature with the user's team.
3. **No Xcode/SDK for end users.** The builder bundles clang + ld64.lld.
   Unlike S2Arm we must compile C++, so we additionally ship the small
   header/stub set guest code needs (libc/libc++ headers are open source;
   `.tbd` stubs for libSystem/libc++/libm symbols the guest imports).
   Guest code must avoid frameworks; all Metal/UIKit/audio stays in the
   shell behind a C ABI.
4. **Entitlements** (extended virtual addressing, increased memory) live
   on the shell app; whether a free Apple ID profile preserves them is a
   device test, same open question as Bakugan's release IPA.

## Differences / risks

- PS3 guest is PowerPC+SPU lifted to C++ (~660 MB source for Bakugan):
  compile time/memory on user machines is real; smaller chunks and
  serial/low-parallel builds are required (observed OOM at 4 jobs/6 GB).
- Per-title profiles/patches remain; S2Arm's near-generic import is
  possible because Switch titles share Horizon services. PS3 HLE coverage
  grows title by title.
- dlopen of a user-signed guest dylib + library validation must be
  device-proven with our entitlements before promising the model.

## Decision

Adopt the model as PS3Native's target shape: prebuilt signed-once shell,
builder-produced guest dylib + data folder per game, Impactor/zsign-style
signing on Windows/Linux, Xcode optional on Mac. Bakugan release-IPA test
first; then shell + guest-dylib proof.
