import Combine
import Darwin
import Foundation

/// Loads the per-game guest module (`guest.dylib`) produced by the
/// PS3Native desktop builder. One-Build IPAs carry it inside the app
/// bundle; Documents (Files -> On My iPhone -> PS3Native, optionally
/// a `guest/` subfolder) remains as a manual fallback.
/// Signing is external: the dylib must be re-signed with the
/// same team as the shell or dyld/library validation will refuse it,
/// which surfaces here as a dlopen error string, never a crash.
///
/// Expected guest ABI (all optional except entry):
/// - `ps3native_guest_entry` : () -> Int32, 0 = ok. Called on demand.
/// - `ps3native_guest_name`  : () -> UnsafePointer<CChar>? (demo guests)
/// - `ps3native_guest_add`   : (Int32, Int32) -> Int32 (demo guests)
/// - `ps3native_guest_frame_*` : stage-3 present framebuffer
///   (app/guest_present.h); GameScreenView blits it when present.
final class GuestLoader: ObservableObject {
    enum Status: Equatable {
        case notLoaded
        case missing(String)          // searched paths, for the UI
        case failed(String)           // dlerror / missing symbol text
        case loaded(name: String)
        case entryRan(Int32)
        case running
    }

    @Published private(set) var status: Status = .notLoaded
    @Published private(set) var logLines: [String] = []
    /// Input/audio/save bridge to the guest (stage 3). Attached on
    /// dlopen; the touch HUD in ContentView drives it.
    let bridge = HostBridge()

    /// True when the guest exports the stage-3 frame ABI; drives
    /// the game-screen panel in ContentView.
    @Published private(set) var hasGameScreen = false

    private var handle: UnsafeMutableRawPointer?
    private typealias EntryFn = @convention(c) () -> Int32
    private typealias NameFn = @convention(c) () -> UnsafePointer<CChar>?
    private typealias AddFn = @convention(c) (Int32, Int32) -> Int32
    private typealias FramePixelsFn =
        @convention(c) () -> UnsafeRawPointer?
    private typealias FrameDimFn = @convention(c) () -> UInt32
    private typealias FrameCounterFn = @convention(c) () -> UInt64
    private var entryFn: EntryFn?
    private var framePixelsFn: FramePixelsFn?
    private var frameWidthFn: FrameDimFn?
    private var frameHeightFn: FrameDimFn?
    private var frameCounterFn: FrameCounterFn?

    /// Latest published guest frame, or nil when the guest has no
    /// present backend / has not published yet. Pixels are BGRA8,
    /// row stride width*4, top row first; the pointer stays valid
    /// for the guest's lifetime (triple-buffered guest side).
    func guestFrame()
        -> (pixels: UnsafeRawPointer, width: Int, height: Int,
            counter: UInt64)? {
        guard let framePixelsFn, let frameWidthFn,
              let frameHeightFn, let frameCounterFn,
              let pixels = framePixelsFn() else { return nil }
        let width = Int(frameWidthFn())
        let height = Int(frameHeightFn())
        let counter = frameCounterFn()
        guard width > 0, height > 0, counter > 0 else { return nil }
        return (pixels, width, height, counter)
    }

    var statusText: String {
        switch status {
        case .notLoaded: return "Guest not loaded yet"
        case .missing: return "guest.dylib not found in bundle or Documents"
        case .failed(let why): return "Guest load failed: \(why)"
        case .loaded(let name): return "Guest loaded: \(name)"
        case .entryRan(let code): return "Guest entry returned \(code)"
        case .running: return "Game running\u{2026}"
        }
    }

    /// Candidate locations, in order: app bundle first (one-Build IPA
    /// carries guest.dylib inside Payload/<App>.app, signed together
    /// with the shell), then Documents root (where Files drops
    /// things), then a guest/ subfolder for tidy manual installs.
    static func candidateURLs() -> [URL] {
        var urls = [Bundle.main.bundleURL
            .appendingPathComponent("guest.dylib")]
        let docs = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)
        if let root = docs.first {
            urls.append(root.appendingPathComponent("guest.dylib"))
            urls.append(root.appendingPathComponent("guest/guest.dylib"))
        }
        return urls
    }

    /// Attempt to load the guest. Safe to call repeatedly; a previous
    /// handle is closed first. All failures land in `status` + log.
    func load() {
        unload()
        let candidates = Self.candidateURLs()
        guard let url = candidates.first(where: {
            FileManager.default.fileExists(atPath: $0.path)
        }) else {
            let searched = candidates.map(\.path).joined(separator: ", ")
            status = .missing(searched)
            appendLog("guest.dylib missing; searched: \(searched)")
            return
        }

        appendLog("dlopen \(url.lastPathComponent) ...")
        // RTLD_LAZY: guest imports runtime symbols (vm_*, cell*, HLE)
        // resolved by dynamic_lookup from the shell runtime. RTLD_NOW
        // would refuse to load until every runtime symbol exists in
        // the shell; LAZY loads now and only fails if an unresolved
        // symbol is actually called. RTLD_LOCAL keeps guest symbols
        // out of the shell's global namespace.
        guard let opened = dlopen(url.path, RTLD_LAZY | RTLD_LOCAL) else {
            let why = Self.lastDlError()
            status = .failed(why)
            appendLog("dlopen failed: \(why)")
            appendLog("Hint: guest must be signed with the same team as the shell.")
            return
        }
        handle = opened

        guard let entrySym = dlsym(opened, "ps3native_guest_entry") else {
            let why = Self.lastDlError()
            status = .failed("ps3native_guest_entry missing: \(why)")
            appendLog("dlsym ps3native_guest_entry failed: \(why)")
            unload()
            return
        }
        entryFn = unsafeBitCast(entrySym, to: EntryFn.self)

        var name = url.lastPathComponent
        if let nameSym = dlsym(opened, "ps3native_guest_name") {
            let nameFn = unsafeBitCast(nameSym, to: NameFn.self)
            if let cString = nameFn() {
                name = String(cString: cString)
            }
        }
        // Demo-guest sanity check when present; harmless for real guests.
        if let addSym = dlsym(opened, "ps3native_guest_add") {
            let addFn = unsafeBitCast(addSym, to: AddFn.self)
            appendLog("guest_add(20, 22) = \(addFn(20, 22))")
        }

        bridge.log = { [weak self] line in self?.appendLog(line) }
        bridge.attach(handle: opened)
        attachFrameABI(handle: opened)

        status = .loaded(name: name)
        appendLog("guest loaded: \(name)")
    }

    /// PLAY: load (if needed) + run entry, off the main thread so
    /// the launcher stays responsive when boot dispatch lands.
    func play() {
        if entryFn == nil { load() }
        guard entryFn != nil else { return }
        // Save/cache dirs + PS3_*_ROOT env must exist before the
        // guest entry (runtime reads them once, lazily).
        HostBridge.prepareEnvironmentAndDirectories { [weak self] line in
            self?.appendLog(line)
        }
        status = .running
        appendLog("PLAY: calling ps3native_guest_entry ...")
        // Guest printf/HLE/heartbeat output must survive a crash:
        // point stdout/stderr at Documents/ps3native.log (same file
        // shell lines append to) before the entry runs.
        PersistentLog.shared.redirectStandardStreams()
        let fn = entryFn!
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let code = fn()
            DispatchQueue.main.async {
                self?.status = .entryRan(code)
                self?.appendLog("ps3native_guest_entry returned \(code)")
            }
        }
    }

    /// Call the guest entry point. The guest runs on the calling thread;
    /// real guests will hand off to their own threads inside entry.
    func runEntry() {
        guard let entryFn else {
            appendLog("runEntry ignored: no guest loaded")
            return
        }
        appendLog("calling ps3native_guest_entry ...")
        PersistentLog.shared.redirectStandardStreams()
        let code = entryFn()
        status = .entryRan(code)
        appendLog("ps3native_guest_entry returned \(code)")
    }

    /// Stage-3 present frame ABI (app/guest_present.h). All four
    /// symbols or none; an older guest simply has no game screen.
    private func attachFrameABI(handle: UnsafeMutableRawPointer) {
        framePixelsFn = nil
        frameWidthFn = nil
        frameHeightFn = nil
        frameCounterFn = nil
        hasGameScreen = false
        guard let pixelsSym = dlsym(handle, "ps3native_guest_frame_pixels"),
              let widthSym = dlsym(handle, "ps3native_guest_frame_width"),
              let heightSym = dlsym(handle, "ps3native_guest_frame_height"),
              let counterSym = dlsym(handle, "ps3native_guest_frame_counter")
        else {
            appendLog("guest has no present frame ABI; no game screen")
            return
        }
        framePixelsFn = unsafeBitCast(pixelsSym, to: FramePixelsFn.self)
        frameWidthFn = unsafeBitCast(widthSym, to: FrameDimFn.self)
        frameHeightFn = unsafeBitCast(heightSym, to: FrameDimFn.self)
        frameCounterFn = unsafeBitCast(counterSym, to: FrameCounterFn.self)
        hasGameScreen = true
        appendLog("guest present frame ABI attached (game screen on)")
    }

    func unload() {
        bridge.detach()
        if let handle {
            dlclose(handle)
        }
        handle = nil
        entryFn = nil
        framePixelsFn = nil
        frameWidthFn = nil
        frameHeightFn = nil
        frameCounterFn = nil
        hasGameScreen = false
        if status != .notLoaded {
            status = .notLoaded
        }
    }

    private static func lastDlError() -> String {
        guard let err = dlerror() else { return "unknown dlerror" }
        return String(cString: err)
    }

    private func appendLog(_ line: String) {
        // Persist first (append+fsync): if the next thing the guest
        // does is crash, this line is already on disk.
        PersistentLog.shared.append(line)
        logLines.append(line)
        if logLines.count > 60 {
            logLines.removeFirst(logLines.count - 60)
        }
    }
}
