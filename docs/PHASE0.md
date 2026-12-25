# Phase 0 checklist

## Build proof

- [x] Linux host core builds
- [x] Synthetic PPU/SPU proof test passes
- [x] Synthetic profile validates
- [ ] macOS CI builds iOS arm64 app
- [ ] Unsigned IPA artifact is produced
- [ ] IPA SHA-256 is recorded

## Device proof — iPhone 12

- [ ] Signed app installs and launches
- [ ] Entitlements survive signing
- [ ] RUN PROOF reports pass
- [ ] Metal triangle animates smoothly
- [ ] AUDIO tone plays
- [ ] Touch buttons respond with haptics
- [ ] Controller is detected when connected
- [ ] Portrait layout is not cropped
- [ ] Landscape layout is not cropped
- [ ] Log export works
- [ ] 10-minute idle/proof run shows no serious thermal state

## Not Phase 0

- Retail game boot
- EBOOT/PRX loading
- Real PPU/SPU lifted guest module
- RSX game rendering
- Game saves or library import

Those begin only after the foundation proof passes on device.
