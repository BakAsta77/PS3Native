# S2Arm deeper research — Windows/Linux builder (2026-12-26)

Banana: research more first, do not risk the repo. Nothing here changes
builder code; prototype decision pending.

## Verified in S2Arm source (Apache-2.0, commit 12932fd, cloned read-only)

- Signing/install: Windows bundles Impactor + plumesign (own build of
  claration/impactor v2.7.3 + patches, MIT + apple-codesign MPL-2.0);
  Linux uses plumesign CLI only (Apple ID login, sign, install), no
  Impactor window. Their device test: Impactor default signing preserved
  increased-memory-limit (8177 MB usable), incl. Wi-Fi auto-refresh.
- Apple software from Apple's site: on Linux they download Apple's
  MetalToolchain MobileAsset from updates.cdn-apple.com (pinned build,
  SHA-256 verified, key from Apple's catalog), extract metal/air-lld,
  and run them through Darling. Apple binaries are NOT redistributed.
  This is only for offline Metal shader compilation.
- Guest dylib (`ios/macho_dylib.py`, 114 lines): pure-Python Mach-O
  arm64 dylib, no imports/symbols, reserved signature area + ad-hoc
  linker signature replaced in place by signing tools. Shell mmaps it
  (MAP_FIXED) rather than dyld-loading. Device-proven by them.
- Launchers: separate windows/linux/macos launcher trees with bundling
  scripts; job layer is Python (`pack/jobs/*`).

## Proven locally on Linux (2026-12-26, /tmp only)

- Their writer produced a valid arm64 iOS dylib here.
- `clang -target arm64-apple-ios17.0` + `lld -flavor darwin` linked a
  real guest.dylib with imports against a hand-written `.tbd` stub.
  No iPhoneOS SDK / Xcode needed. Same LLVM ships for Windows.

## PS3Native adaptation

1. Builder app (Windows/Linux): Python job layer like theirs + bundled
   LLVM clang/lld + libc/libc++ headers + generated .tbd stubs +
   plumesign-style signing. No Apple compiler exists for Win/Linux;
   Xcode stays macOS-only (shell build on macOS CI).
2. Guest loading choice: (a) real dylib with imports, dlopen after
   team re-sign; or (b) their mmap model with a shell function table,
   guest compiled freestanding. (a) is simpler for C++ guest code;
   device-prove library validation + entitlements first.
3. Metal shaders: compile RSX->MSL on device, or optionally fetch
   Apple's MetalToolchain the same way for offline precompile.
4. Repo safety: prototype on `win-linux-builder` branch only; main
   untouched until audit + tests + device proof pass.

## Open risks

- Free Apple ID entitlement preservation (their test says preserved;
  re-prove with our shell on iPhone 12).
- Guest C++ compile time/memory on user PCs (Bakugan ~660 MB source).
- .tbd stub completeness for guest imports (malloc/memcpy/libc++ etc).
- plumesign/Impactor bundling licenses + anisette login reliability.

## Update (Banana, 2026-12-26): no signing tool in our app

External signing apps already do this better (Impactor, Sideloadly,
AltStore/SideStore, ESign). PS3Native builder only outputs the unsigned
shell IPA / guest dylib + data folder; user signs with their preferred
external app. This removes anisette login, Apple ID handling, and
Impactor/plumesign bundling licenses from our scope entirely.
