import Darwin
import Foundation

/// Persistent, crash-safe log at Documents/ps3native.log
/// (Files -> On My iPhone -> PS3Native -> ps3native.log; file
/// sharing is enabled in Info.plist).
///
/// Why: the launcher log used to live only in @State/@Published
/// arrays, so a crash (e.g. the audio -10868 PLAY crash) left
/// nothing on disk to send. Now every shell log line is appended
/// and flushed synchronously, and at PLAY the guest's stdout/
/// stderr are dup2'd onto the same file, so guest printf/HLE/
/// heartbeat lines survive a crash too.
///
/// Crash-safety details:
/// - The file is opened O_APPEND, so every write (shell FileHandle
///   or guest fd 1/2, which share the same open file description
///   after dup2) lands atomically at the current end of file;
///   shell and guest lines cannot overwrite each other.
/// - Shell lines write-loop + fsync before append() returns
///   (O_APPEND makes a seek unnecessary).
/// - Guest stdio is set unbuffered (_IONBF) at redirect time, so
///   each guest printf is a write syscall, not a buffer that a
///   crash would lose. (App crash does not lose page cache; only
///   device power loss could, and per-write O_DSYNC would make
///   printf-heavy guest code crawl.)
/// - Rotation: at launch, at PLAY, and on shell appends, a log
///   at/over the 5 MB cap is moved to ps3native.log.old (previous
///   .old replaced) and a fresh log started. If stdout/stderr
///   were already redirected, they are re-dup2'd to the new file.
/// - All failures are silent no-ops: logging must never crash or
///   block the shell/guest it is trying to diagnose.
final class PersistentLog {
    static let shared = PersistentLog()

    /// 5 MB cap; previous generation kept as ps3native.log.old.
    static let maxBytes: Int64 = 5 * 1024 * 1024

    let logURL: URL
    let oldLogURL: URL

    private let lock = NSLock()
    private var fd: Int32 = -1
    private var handle: FileHandle?
    private var redirected = false
    private var sessionStarted = false
    private var lastRotateFailure: Date?
    private var sizeWatchTimer: DispatchSourceTimer?

    private static let stampFormatter: DateFormatter = {
        let formatter = DateFormatter()
        formatter.dateFormat = "yyyy-MM-dd HH:mm:ss"
        formatter.locale = Locale(identifier: "en_US_POSIX")
        return formatter
    }()

    private init() {
        let docs = FileManager.default.urls(
            for: .documentDirectory, in: .userDomainMask).first
            ?? FileManager.default.temporaryDirectory
        logURL = docs.appendingPathComponent("ps3native.log")
        oldLogURL = docs.appendingPathComponent("ps3native.log.old")
        openLocked()
    }

    /// Call once at launch: rotate an oversized log from a previous
    /// (possibly crashed) session and mark the new session, so the
    /// file exists in Files even before PLAY.
    func startSession() {
        lock.lock()
        defer { lock.unlock() }
        guard !sessionStarted else { return }
        sessionStarted = true
        rotateIfNeededLocked()
        appendLocked("=== PS3Native session "
            + "\(Self.stampFormatter.string(from: Date())) ===")
    }

    /// Append one shell log line, timestamped, flushed to disk
    /// before returning.
    func append(_ line: String) {
        // One unbounded shell line must not blow the cap by itself.
        let bounded = line.count > 8192
            ? String(line.prefix(8192)) + " [truncated]" : line
        lock.lock()
        defer { lock.unlock() }
        rotateIfNeededLocked()
        appendLocked("[\(Self.stampFormatter.string(from: Date()))] \(bounded)")
        rotateIfNeededLocked() // line may have crossed the cap
    }

    /// Point stdout+stderr at the log file (guest printf, runtime
    /// HLE/heartbeat lines, fprintf(stderr) crash breadcrumbs).
    /// Idempotent; called at PLAY before the guest entry runs.
    func redirectStandardStreams() {
        lock.lock()
        defer { lock.unlock() }
        rotateIfNeededLocked()
        guard fd >= 0 else { return }
        // Flush anything stdio buffered before the swap, then make
        // both streams unbuffered so guest prints hit the file
        // immediately instead of dying in a stdio buffer on crash.
        fflush(stdout)
        fflush(stderr)
        dup2(fd, STDOUT_FILENO)
        dup2(fd, STDERR_FILENO)
        setvbuf(stdout, nil, _IONBF, 0)
        setvbuf(stderr, nil, _IONBF, 0)
        redirected = true
        startSizeWatchLocked()
    }

    /// Guest stdout/stderr bypass append(), so a printf-spamming
    /// guest could grow the log without bound until the next shell
    /// line. Watch size while redirected and rotate (re-dup2 under
    /// the same lock; writes racing rotation land in old or new
    /// file, never lost).
    private func startSizeWatchLocked() {
        guard sizeWatchTimer == nil else { return }
        let timer = DispatchSource.makeTimerSource(
            queue: DispatchQueue.global(qos: .utility))
        timer.schedule(deadline: .now() + 2, repeating: 2)
        timer.setEventHandler { [weak self] in
            guard let self else { return }
            self.lock.lock()
            self.rotateIfNeededLocked()
            self.lock.unlock()
        }
        timer.resume()
        sizeWatchTimer = timer
    }

    /// Clear Log: truncate the current log and drop the rotated
    /// generation, so "cleared" means cleared. Guest writes after
    /// this (O_APPEND) simply continue into the empty file.
    func clear() {
        lock.lock()
        defer { lock.unlock() }
        if fd >= 0 {
            ftruncate(fd, 0)
            lseek(fd, 0, SEEK_SET)
            fsync(fd)
        }
        try? FileManager.default.removeItem(at: oldLogURL)
        lastRotateFailure = nil
    }

    // MARK: - Internals (call with lock held)

    private func openLocked() {
        let opened = Darwin.open(logURL.path,
                                 O_WRONLY | O_CREAT | O_APPEND, 0o644)
        guard opened >= 0 else {
            fd = -1
            handle = nil
            return
        }
        fd = opened
        handle = FileHandle(fileDescriptor: opened, closeOnDealloc: false)
    }

    private func currentSizeLocked() -> Int64 {
        guard fd >= 0 else { return 0 }
        var info = stat()
        guard fstat(fd, &info) == 0 else { return 0 }
        return Int64(info.st_size)
    }

    private func rotateIfNeededLocked() {
        if fd < 0 { openLocked() }
        guard fd >= 0, currentSizeLocked() >= Self.maxBytes else { return }
        // If rotation keeps failing (permissions), retry at most
        // once a minute instead of close/rename/reopen per line.
        if let last = lastRotateFailure,
           Date().timeIntervalSince(last) < 60 { return }
        // Close our handle/fd first so the rename is clean; guest
        // fd 1/2 still point at the old inode until re-dup2 below,
        // so no guest output is lost in between.
        handle = nil
        Darwin.close(fd)
        fd = -1
        let fm = FileManager.default
        try? fm.removeItem(at: oldLogURL)
        do {
            try fm.moveItem(at: logURL, to: oldLogURL)
            lastRotateFailure = nil
        } catch {
            lastRotateFailure = Date()
        }
        openLocked()
        if redirected, fd >= 0 {
            dup2(fd, STDOUT_FILENO)
            dup2(fd, STDERR_FILENO)
        }
    }

    private func appendLocked(_ line: String) {
        if fd < 0 { openLocked() }
        guard fd >= 0 else { return }
        // Direct write loop: FileHandle.write can short-write and
        // the old try? hid it, silently losing the crash breadcrumb
        // this file exists for. O_APPEND lands every write at EOF.
        let bytes = Array((line + "\n").utf8)
        bytes.withUnsafeBufferPointer { buf in
            var offset = 0
            while offset < buf.count {
                let n = Darwin.write(fd, buf.baseAddress! + offset,
                                     buf.count - offset)
                if n < 0 && errno == EINTR { continue }
                if n <= 0 { break }
                offset += n
            }
        }
        fsync(fd)
    }
}
