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

    private var handle: UnsafeMutableRawPointer?
    private typealias EntryFn = @convention(c) () -> Int32
    private typealias NameFn = @convention(c) () -> UnsafePointer<CChar>?
    private typealias AddFn = @convention(c) (Int32, Int32) -> Int32
    private var entryFn: EntryFn?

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

        status = .loaded(name: name)
        appendLog("guest loaded: \(name)")
    }

    /// PLAY: load (if needed) + run entry, off the main thread so
    /// the launcher stays responsive when boot dispatch lands.
    func play() {
        if entryFn == nil { load() }
        guard entryFn != nil else { return }
        status = .running
        appendLog("PLAY: calling ps3native_guest_entry ...")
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
        let code = entryFn()
        status = .entryRan(code)
        appendLog("ps3native_guest_entry returned \(code)")
    }

    func unload() {
        if let handle {
            dlclose(handle)
        }
        handle = nil
        entryFn = nil
        if status != .notLoaded {
            status = .notLoaded
        }
    }

    private static func lastDlError() -> String {
        guard let err = dlerror() else { return "unknown dlerror" }
        return String(cString: err)
    }

    private func appendLog(_ line: String) {
        logLines.append(line)
        if logLines.count > 60 {
            logLines.removeFirst(logLines.count - 60)
        }
    }
}
