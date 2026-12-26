# Prebuilt shell IPA

`PS3Native-shell.ipa` (unsigned, built once in macOS CI from
`templates/ios-app/`) is bundled here in the app zip. One Build then
outputs `<TITLE>-PS3Native.ipa` (shell + guest.dylib inside) plus the
`data/` folder. The IPA binary itself is not committed to git
(`*.ipa` is gitignored); it ships in the app package only.

If the shell is missing, Build still outputs guest.dylib + data and
logs a clear warning; add the shell here and Build again (compile is
cached, only packaging re-runs).
