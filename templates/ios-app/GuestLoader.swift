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
/// - `ps3native_guest_entry` : () -> Int32. Async dispatch: 0 means
///   "boot dispatched", NOT finished; nonzero = sync init failure.
/// - `ps3native_guest_state` : () -> Int32 (0 idle, 1 running,
///   2 exited), `ps3native_guest_flips` : () -> UInt32,
///   `ps3native_guest_last_hle` : () -> UnsafePointer<CChar>?,
///   `ps3native_guest_rc` : () -> Int32. Polled 1s after PLAY so
///   status stays .running until the guest really exits (entry
///   returning 0 used to drop to .entryRan, killing HUD/status,
///   and guest death was invisible). Older guests without the
///   state ABI fall back to .entryRan on entry return.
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
        case entryRan(Int32)          // sync failure / legacy guest
        case running                  // until guest state == exited
        case exited(Int32)            // guest rc, via state ABI poll
    }

    @Published private(set) var status: Status = .notLoaded
    @Published private(set) var logLines: [String] = []
    /// Boot diagnostics from the guest state ABI, refreshed by the
    /// 1s poll while running (and once on exit). `bootStatusText`
    /// is the ready-to-show line; the fields are for richer UI.
    @Published private(set) var bootStatusText = ""
    @Published private(set) var guestState: Int32 = 0  // 0/1/2 above
    @Published private(set) var guestFlips: UInt32 = 0
    @Published private(set) var guestLastHLE = ""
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
    private typealias GuestStateFn = @convention(c) () -> Int32
    private typealias GuestFlipsFn = @convention(c) () -> UInt32
    private typealias GuestLastHLEFn =
        @convention(c) () -> UnsafePointer<CChar>?
    private var entryFn: EntryFn?
    private var framePixelsFn: FramePixelsFn?
    private var frameWidthFn: FrameDimFn?
    private var frameHeightFn: FrameDimFn?
    private var frameCounterFn: FrameCounterFn?
    private var guestStateFn: GuestStateFn?
    private var guestFlipsFn: GuestFlipsFn?
    private var guestLastHLEFn: GuestLastHLEFn?
    private var guestRcFn: GuestStateFn?
    private var pollTimer: Timer?

    /// Latest published guest frame, or nil when the guest has no
    /// present backend / has not published yet. Pixels are BGRA8,
    /// row stride width*4, top row first; the pointer stays valid
    /// for the guest's lifetime (triple-buffered guest side).
    func guestFrame()
        -> (pixels: UnsafeRawPointer, width: Int, height: Int,
            counter: UInt64)? {
        guard let framePixelsFn, let frameWidthFn,
              let frameHeightFn, let frameCounterFn else { return nil }
        // Counter -> pixels -> counter: a publish mid-read must not
        // pair the old front buffer with the new counter (renderer
        // would upload black and never re-upload a static frame).
        let counter = frameCounterFn()
        guard let pixels = framePixelsFn(),
              frameCounterFn() == counter else { return nil }
        let width = Int(frameWidthFn())
        let height = Int(frameHeightFn())
        guard width > 0, height > 0, counter > 0,
              width <= 8192, height <= 8192,
              width * height <= 16 * 1024 * 1024 else { return nil }
        return (pixels, width, height, counter)
    }

    /// Published present-frame counter (0 without frame ABI);
    /// PerfStats derives FPS from its delta.
    func frameCounterValue() -> UInt64 { frameCounterFn?() ?? 0 }

    var statusText: String {
        switch status {
        case .notLoaded: return "Guest not loaded yet"
        case .missing: return "guest.dylib not found in bundle or Documents"
        case .failed(let why): return "Guest load failed: \(why)"
        case .loaded(let name): return "Guest loaded: \(name)"
        case .entryRan(let code): return "Guest entry returned \(code)"
        case .running:
            return bootStatusText.isEmpty
                ? "Game running\u{2026}"
                : "Game running\u{2026} \u{2014} \(bootStatusText)"
        case .exited(let code):
            return bootStatusText.isEmpty
                ? "Guest exited (rc \(code))"
                : "Guest exited (rc \(code)) \u{2014} \(bootStatusText)"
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
        if status == .running {
            // dlclose under a running guest would pull code out
            // from under its threads; refuse instead.
            appendLog("load ignored: guest is running")
            return
        }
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
            appendLog("dlsym ps3native_guest_entry failed: \(why)")
            unload()  // resets status, so set the failure after it
            status = .failed("ps3native_guest_entry missing: \(why)")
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
        attachStateABI(handle: opened)

        status = .loaded(name: name)
        appendLog("guest loaded: \(name)")
    }

    /// PLAY: load (if needed) + run entry, off the main thread so
    /// the launcher stays responsive when boot dispatch lands.
    func play() {
        if status == .running {
            appendLog("PLAY ignored: guest already running")
            return
        }
        if case .exited = status { load() }       // fresh guest
        if case .entryRan = status { load() }     // after sync failure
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
                self?.handleEntryReturn(code)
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
        handleEntryReturn(code)
    }

    /// Entry return is async dispatch, not completion: 0 = booting.
    /// With the state ABI, stay .running and poll 1s until exited;
    /// only a sync failure (nonzero, state idle) or a legacy guest
    /// without the ABI lands in .entryRan. Main thread only.
    private func handleEntryReturn(_ code: Int32) {
        guard let guestStateFn else {
            status = .entryRan(code)
            appendLog("ps3native_guest_entry returned \(code) "
                      + "(no guest state ABI; legacy status)")
            return
        }
        let state = guestStateFn()
        if state == 2 {
            finishExited(rc: guestRcFn?() ?? code)
        } else if state == 1 || code == 0 {
            status = .running
            appendLog("ps3native_guest_entry returned \(code) "
                      + "(async dispatch; guest running, polling state)")
            startPolling()
        } else {
            status = .entryRan(code)
            appendLog("ps3native_guest_entry returned \(code) "
                      + "(sync init failure, guest idle)")
        }
    }

    /// 1s state poll while running: publishes flips/lastHLE/state
    /// for the UI and flips status to .exited(rc) on guest death.
    /// Main thread only (Timer on the main run loop).
    private func startPolling() {
        stopPolling()
        refreshBootStatus()
        pollTimer = Timer.scheduledTimer(withTimeInterval: 1.0,
                                         repeats: true) { [weak self] _ in
            self?.pollGuestState()
        }
    }

    private func stopPolling() {
        pollTimer?.invalidate()
        pollTimer = nil
    }

    private func pollGuestState() {
        guard let guestStateFn else { stopPolling(); return }
        let state = guestStateFn()
        refreshBootStatus(state: state)
        if state == 2 {
            finishExited(rc: guestRcFn?() ?? 0)
        } else if state == 1, status != .running {
            status = .running
        }
    }

    private func finishExited(rc: Int32) {
        stopPolling()
        refreshBootStatus(state: 2)
        status = .exited(rc)
        appendLog("guest exited rc=\(rc) flips=\(guestFlips) "
                  + "lastHLE=\(guestLastHLE.isEmpty ? "-" : guestLastHLE)")
    }

    /// Read state/flips/lastHLE once and publish bootStatusText.
    private func refreshBootStatus(state: Int32? = nil) {
        let state = state ?? guestStateFn?() ?? 0
        guestState = state
        guestFlips = guestFlipsFn?() ?? 0
        if let cString = guestLastHLEFn?() {
            guestLastHLE = String(cString: cString)
        } else {
            guestLastHLE = ""
        }
        let stateText = state == 1 ? "running"
            : state == 2 ? "exited" : "idle"
        bootStatusText = "state \(stateText) \u{00B7} flips \(guestFlips)"
            + " \u{00B7} last HLE "
            + (guestLastHLE.isEmpty ? "-" : guestLastHLE)
    }

    /// Guest state ABI (entry shim): all four or none; an older
    /// guest keeps the legacy .entryRan behaviour.
    private func attachStateABI(handle: UnsafeMutableRawPointer) {
        guestStateFn = nil
        guestFlipsFn = nil
        guestLastHLEFn = nil
        guestRcFn = nil
        guard let stateSym = dlsym(handle, "ps3native_guest_state"),
              let flipsSym = dlsym(handle, "ps3native_guest_flips"),
              let hleSym = dlsym(handle, "ps3native_guest_last_hle"),
              let rcSym = dlsym(handle, "ps3native_guest_rc")
        else {
            appendLog("guest has no state ABI; entry return is final status")
            return
        }
        guestStateFn = unsafeBitCast(stateSym, to: GuestStateFn.self)
        guestFlipsFn = unsafeBitCast(flipsSym, to: GuestFlipsFn.self)
        guestLastHLEFn = unsafeBitCast(hleSym, to: GuestLastHLEFn.self)
        guestRcFn = unsafeBitCast(rcSym, to: GuestStateFn.self)
        appendLog("guest state ABI attached (running/exited polling on)")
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
        if status == .running {
            appendLog("unload ignored: guest is running")
            return
        }
        // Stop polling before dlclose: never call into unloaded code.
        stopPolling()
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
        guestStateFn = nil
        guestFlipsFn = nil
        guestLastHLEFn = nil
        guestRcFn = nil
        bootStatusText = ""
        guestState = 0
        guestFlips = 0
        guestLastHLE = ""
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
        // @Published state is main-thread only; bridge callbacks may
        // arrive off-main.
        if Thread.isMainThread {
            appendLogLine(line)
        } else {
            DispatchQueue.main.async { [weak self] in
                self?.appendLogLine(line)
            }
        }
    }

    private func appendLogLine(_ line: String) {
        logLines.append(line)
        if logLines.count > 60 {
            logLines.removeFirst(logLines.count - 60)
        }
    }
}
