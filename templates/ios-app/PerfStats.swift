import Combine
import Darwin
import Foundation
import SwiftUI

/// Performance overlay stats (HUD A + FPS/CPU/GPU pill).
///
/// Honest metrics only — iOS exposes no public GPU-silicon
/// utilization counter, so nothing here invents one:
/// - FPS: guest present-counter delta per second (frames the
///   guest actually published), falling back to guest flip delta
///   when the present ABI is absent.
/// - CPU: this process's user+system CPU time (getrusage
///   RUSAGE_SELF) delta over wall time, as % of ONE core
///   (multithreaded guest can exceed 100%). NOT mach
///   task_info: mach_task_basic_info user/system times are
///   not maintained on iOS and read back zero, which pinned
///   the pill at CPU 0% while the guest was running.
/// - GPU: measured Metal command-buffer GPU time of the shell's
///   present/blit pass (gpuEndTime-gpuStartTime), in ms. The
///   guest renderer is CPU software today, so this is the blit
///   cost, NOT total GPU utilization; the pill labels it "GPU ms"
///   and the launcher toggle explains it.
final class PerfStats: ObservableObject {
    static let shared = PerfStats()

    @Published private(set) var fps: Double = 0
    @Published private(set) var cpuPercent: Double = 0
    @Published private(set) var gpuMilliseconds: Double = 0
    @Published private(set) var presentMilliseconds: Double = 0

    private var timer: Timer?
    private weak var guest: GuestLoader?
    private var lastSampleTime: TimeInterval = 0
    private var lastFrameCounter: UInt64 = 0
    private var lastFlips: UInt32 = 0
    private var lastCPUSeconds: Double = 0
    private var gpuEMA: Double = 0
    private var presentEMA: Double = 0
    // recordGPU/recordPresent arrive on arbitrary queues while
    // sample() reads on the main run loop.
    private let emaLock = NSLock()

    private init() {}

    /// Start 2 Hz sampling against the running guest. Idempotent.
    func start(guest: GuestLoader) {
        let changed = self.guest !== guest
        self.guest = guest
        if changed { resetBaseline() }
        guard timer == nil else { return }
        resetBaseline()
        let t = Timer(timeInterval: 0.5, repeats: true) { [weak self] _ in
            self?.sample()
        }
        RunLoop.main.add(t, forMode: .common)
        timer = t
    }

    func stop() {
        timer?.invalidate()
        timer = nil
        fps = 0
        cpuPercent = 0
        gpuMilliseconds = 0
        presentMilliseconds = 0
        emaLock.lock()
        gpuEMA = 0
        presentEMA = 0
        emaLock.unlock()
    }

    private func resetBaseline() {
        lastSampleTime = ProcessInfo.processInfo.systemUptime
        lastFrameCounter = guest?.frameCounterValue() ?? 0
        lastFlips = guest?.guestFlips ?? 0
        lastCPUSeconds = Self.processCPUSeconds() ?? 0
    }

    private func sample() {
        let now = ProcessInfo.processInfo.systemUptime
        let dt = now - lastSampleTime
        guard dt > 0.05 else { return }
        if dt > 2 {
            // Backgrounded/suspended: deltas span the gap and would
            // read as nonsense FPS/CPU. Re-baseline instead.
            resetBaseline()
            fps = 0
            cpuPercent = 0
            return
        }

        // FPS from published present frames; flips only as fallback
        // (flip clock ticks even when no new frame is published).
        let counter = guest?.frameCounterValue() ?? 0
        let flips = guest?.guestFlips ?? 0
        // A guest restart resets counters; the unsigned delta would
        // read as an astronomical FPS spike for one sample.
        if counter >= lastFrameCounter,
           counter - lastFrameCounter <= UInt64(dt * 1000) + 60 {
            fps = Double(counter - lastFrameCounter) / dt
        } else if counter == 0, flips >= lastFlips,
                  flips - lastFlips <= UInt32(dt * 1000) + 60 {
            fps = Double(flips - lastFlips) / dt
        } else {
            fps = 0
        }
        lastFrameCounter = counter
        lastFlips = flips

        if let cpu = Self.processCPUSeconds() {
            cpuPercent = min(1600, max(0,
                (cpu - lastCPUSeconds) / dt * 100))
            lastCPUSeconds = cpu
        }
        emaLock.lock()
        gpuMilliseconds = gpuEMA
        presentMilliseconds = presentEMA
        emaLock.unlock()
        lastSampleTime = now
    }

    /// Called from GameScreenView's command-buffer completion
    /// handler (arbitrary queue): EMA of real GPU blit time.
    func recordGPU(milliseconds: Double) {
        guard milliseconds.isFinite, milliseconds >= 0,
              milliseconds <= 1000 else { return }
        emaLock.lock()
        gpuEMA = gpuEMA == 0 ? milliseconds
            : gpuEMA * 0.85 + milliseconds * 0.15
        emaLock.unlock()
    }

    /// CPU-side present cost (upload + encode) measured in draw().
    func recordPresent(milliseconds: Double) {
        guard milliseconds.isFinite, milliseconds >= 0,
              milliseconds <= 1000 else { return }
        emaLock.lock()
        presentEMA = presentEMA == 0 ? milliseconds
            : presentEMA * 0.85 + milliseconds * 0.15
        emaLock.unlock()
    }

    /// Process user+system CPU seconds via getrusage.
    static func processCPUSeconds() -> Double? {
        var usage = rusage()
        guard getrusage(RUSAGE_SELF, &usage) == 0 else { return nil }
        func seconds(_ t: timeval) -> Double {
            Double(t.tv_sec) + Double(t.tv_usec) / 1_000_000
        }
        return seconds(usage.ru_utime) + seconds(usage.ru_stime)
    }
}

/// Top-centre glass stats pill: FPS · CPU % · GPU ms.
struct PerfOverlayView: View {
    @ObservedObject var stats: PerfStats = .shared

    var body: some View {
        HStack(spacing: 7) {
            stat("FPS", String(format: "%.0f", stats.fps))
            divider
            stat("CPU", String(format: "%.0f%%", stats.cpuPercent))
            divider
            // GPU = measured Metal present/blit ms (see PerfStats);
            // iOS has no public GPU utilization counter.
            stat("GPU", String(format: "%.1fms", stats.gpuMilliseconds))
        }
        .padding(.horizontal, 10)
        .frame(minHeight: 30)
        .background {
            Capsule().fill(Color.black.opacity(0.45))
            Capsule().stroke(
                LinearGradient(colors: [.white.opacity(0.55),
                                        .white.opacity(0.12)],
                               startPoint: .top, endPoint: .bottom),
                lineWidth: 1)
        }
        .shadow(color: .black.opacity(0.35), radius: 6, y: 2)
        .allowsHitTesting(false)
        .accessibilityLabel(
            "Performance: \(Int(min(9999, max(0, stats.fps)))) FPS, CPU "
            + "\(Int(min(9999, max(0, stats.cpuPercent)))) percent, GPU present "
            + String(format: "%.1f", stats.gpuMilliseconds)
            + " milliseconds")
    }

    private var divider: some View {
        Rectangle().fill(Color.white.opacity(0.25))
            .frame(width: 1, height: 16)
    }

    private func stat(_ label: String, _ value: String) -> some View {
        HStack(spacing: 4) {
            Text(label)
                .font(.caption2.weight(.bold))
                .foregroundStyle(.white.opacity(0.6))
            Text(value)
                .font(.caption.weight(.bold).monospacedDigit())
                .foregroundStyle(.white)
        }
    }
}
