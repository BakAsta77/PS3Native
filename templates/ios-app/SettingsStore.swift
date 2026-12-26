import Combine
import Foundation

/// Launcher settings, upstream-emulator style. Persisted two ways:
/// 1. UserDefaults (fast restore for the launcher UI itself), and
/// 2. `Documents/ps3native-settings.json` — the file the guest entry
///    reads at PLAY time. The JSON schema below is the contract; the
///    guest side logs any option it cannot apply yet instead of the
///    launcher pretending it took effect.
///
/// JSON schema (schemaVersion 1):
/// {
///   "schemaVersion": 1,
///   "controlMode": "touch" | "controller",
///   "internalResolution": "540p" | "720p" | "1080p" | "1440p" | "2160p",
///   "internalResolutionScale": 0.75 | 1 | 1.5 | 2 | 3,
///   "internalWidth": 960 | 1280 | 1920 | 2560 | 3840,
///   "internalHeight": 540 | 720 | 1080 | 1440 | 2160,
///   "upscaling": "off" | "bilinear" | "fsr",
///   "fxaa": Bool,
///   "sharpnessCAS": Int 0...100,
///   "anisotropicFiltering": 0 | 2 | 4 | 8 | 16   (0 = 1x, no AF),
///   "colorProfile": "standard" | "vivid" | "warm" | "cool",
///   "hdTextures": Bool,
///   "showPerfOverlay": Bool   (shell FPS/CPU/GPU pill, default on)
/// }
/// `internalResolutionScale/Width/Height` are derived from
/// `internalResolution` on encode and ignored on decode, so a guest
/// can consume plain numbers without knowing the preset table.

enum ControlMode: String, Codable, CaseIterable {
    case touch
    case controller

    var label: String {
        switch self {
        case .touch: return "Touch"
        case .controller: return "Controller"
        }
    }

    var systemImage: String {
        switch self {
        case .touch: return "hand.tap.fill"
        case .controller: return "gamecontroller.fill"
        }
    }
}

enum InternalResolution: String, Codable, CaseIterable {
    case p540 = "540p"
    case p720 = "720p"
    case p1080 = "1080p"
    case p1440 = "1440p"
    case p2160 = "2160p"

    /// Multiplier over the PS3's native 1280x720 framebuffer.
    var scale: Double {
        switch self {
        case .p540: return 0.75
        case .p720: return 1.0
        case .p1080: return 1.5
        case .p1440: return 2.0
        case .p2160: return 3.0
        }
    }

    var width: Int { Int((1280.0 * scale).rounded()) }
    var height: Int { Int((720.0 * scale).rounded()) }

    var label: String {
        switch self {
        case .p540: return "540p (0.75x)"
        case .p720: return "720p (1x)"
        case .p1080: return "1080p (1.5x)"
        case .p1440: return "1440p (2x)"
        case .p2160: return "2160p (3x)"
        }
    }

    var detail: String {
        switch self {
        case .p540: return "Fastest. Soft image, best battery."
        case .p720: return "Native PS3 resolution. Recommended."
        case .p1080: return "Sharper. Heavier on GPU and thermals."
        case .p1440: return "Very sharp. Expect heat on smaller phones."
        case .p2160: return "Maximum. For short sessions / big phones."
        }
    }
}

enum UpscalingMode: String, Codable, CaseIterable {
    case off
    case bilinear
    case fsr

    var label: String {
        switch self {
        case .off: return "Off"
        case .bilinear: return "Bilinear"
        case .fsr: return "FSR"
        }
    }
}

enum ColorProfile: String, Codable, CaseIterable {
    case standard
    case vivid
    case warm
    case cool

    var label: String {
        switch self {
        case .standard: return "Original"
        case .vivid: return "Vivid"
        case .warm: return "Warm"
        case .cool: return "Cool"
        }
    }
}

struct LauncherSettings: Codable, Equatable {
    var controlMode: ControlMode = .touch
    var internalResolution: InternalResolution = .p720
    var upscaling: UpscalingMode = .off
    var fxaa: Bool = false
    /// Contrast Adaptive Sharpening strength, 0...100.
    var sharpnessCAS: Int = 0
    /// 0 = 1x (no anisotropic filtering), otherwise 2 / 4 / 8 / 16.
    var anisotropicFiltering: Int = 0
    var colorProfile: ColorProfile = .standard
    var hdTextures: Bool = false
    /// FPS/CPU/GPU stats pill over the game (shell-only).
    var showPerfOverlay: Bool = true

    static let defaults = LauncherSettings()
    static let anisotropicOptions = [0, 2, 4, 8, 16]

    /// Launcher label for an AF value: 0 reads "1x" (the reference
    /// launcher never shows "Off" here), the rest "2x"..."16x".
    static func anisotropicLabel(_ value: Int) -> String {
        value == 0 ? "1x" : "\(value)x"
    }

    /// One-line summary for the launcher log at PLAY time, so a device
    /// log always shows exactly which settings the guest was handed.
    var summary: String {
        [
            "control=\(controlMode.rawValue)",
            "res=\(internalResolution.rawValue) (\(internalResolution.scale)×)",
            "upscale=\(upscaling.rawValue)",
            "fxaa=\(fxaa ? "on" : "off")",
            "cas=\(sharpnessCAS)",
            "af=\(Self.anisotropicLabel(anisotropicFiltering))",
            "color=\(colorProfile.rawValue)",
            "hdTextures=\(hdTextures ? "on" : "off")",
            "perfOverlay=\(showPerfOverlay ? "on" : "off")",
        ].joined(separator: " ")
    }

    // MARK: Codable (tolerant decode, derived fields on encode)

    private enum CodingKeys: String, CodingKey {
        case schemaVersion
        case controlMode
        case internalResolution
        case internalResolutionScale
        case internalWidth
        case internalHeight
        case upscaling
        case fxaa
        case sharpnessCAS
        case anisotropicFiltering
        case colorProfile
        case hdTextures
        case showPerfOverlay
    }

    init() {}

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        // Every key optional AND individually tolerant: an unknown
        // enum value from a newer build falls back for that field
        // only, instead of discarding every setting.
        controlMode = (try? c.decodeIfPresent(ControlMode.self, forKey: .controlMode)) ?? nil ?? .touch
        internalResolution = (try? c.decodeIfPresent(
            InternalResolution.self, forKey: .internalResolution))
            ?? nil ?? .p720
        upscaling = (try? c.decodeIfPresent(UpscalingMode.self, forKey: .upscaling)) ?? nil ?? .off
        fxaa = (try? c.decodeIfPresent(Bool.self, forKey: .fxaa)) ?? nil ?? false
        sharpnessCAS = min(100, max(0,
            (try? c.decodeIfPresent(Int.self, forKey: .sharpnessCAS)) ?? nil ?? 0))
        let af = (try? c.decodeIfPresent(Int.self, forKey: .anisotropicFiltering)) ?? nil ?? 0
        anisotropicFiltering = Self.anisotropicOptions.contains(af) ? af : 0
        colorProfile = (try? c.decodeIfPresent(ColorProfile.self, forKey: .colorProfile)) ?? nil ?? .standard
        hdTextures = (try? c.decodeIfPresent(Bool.self, forKey: .hdTextures)) ?? nil ?? false
        showPerfOverlay = (try? c.decodeIfPresent(Bool.self, forKey: .showPerfOverlay)) ?? nil ?? true
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(1, forKey: .schemaVersion)
        try c.encode(controlMode, forKey: .controlMode)
        try c.encode(internalResolution, forKey: .internalResolution)
        try c.encode(internalResolution.scale, forKey: .internalResolutionScale)
        try c.encode(internalResolution.width, forKey: .internalWidth)
        try c.encode(internalResolution.height, forKey: .internalHeight)
        try c.encode(upscaling, forKey: .upscaling)
        try c.encode(fxaa, forKey: .fxaa)
        try c.encode(min(100, max(0, sharpnessCAS)), forKey: .sharpnessCAS)
        try c.encode(anisotropicFiltering, forKey: .anisotropicFiltering)
        try c.encode(colorProfile, forKey: .colorProfile)
        try c.encode(hdTextures, forKey: .hdTextures)
        try c.encode(showPerfOverlay, forKey: .showPerfOverlay)
    }
}

final class SettingsStore: ObservableObject {
    @Published var settings: LauncherSettings {
        didSet {
            guard settings != oldValue else { return }
            schedulePersist()
        }
    }
    /// Set when the JSON config could not be written, so the UI can
    /// say so instead of silently losing the guest-side settings.
    @Published private(set) var configWriteError: String?

    private let defaults: UserDefaults
    private var persistWork: DispatchWorkItem?
    private static let defaultsKey = "ps3native.launcherSettings.v1"

    /// `Documents/ps3native-settings.json` — guest entry reads this.
    static var configURL: URL? {
        FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)
            .first?.appendingPathComponent("ps3native-settings.json")
    }

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        if let data = defaults.data(forKey: Self.defaultsKey),
           let decoded = try? JSONDecoder().decode(LauncherSettings.self, from: data) {
            settings = decoded
        } else {
            settings = .defaults
        }
        // Always (re)write the JSON on launch: covers first run, a
        // deleted config file, and UserDefaults/config drift.
        persist()
    }

    func reset() {
        settings = .defaults
        // didSet skips persist when already at defaults; write anyway
        // so Reset also repairs a missing/corrupt config file.
        persist()
    }

    /// Debounced persist for UI changes: a slider drag fires didSet
    /// per tick, and each persist is a UserDefaults write + atomic
    /// JSON file write.
    private func schedulePersist() {
        persistWork?.cancel()
        let work = DispatchWorkItem { [weak self] in self?.persist() }
        persistWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.3,
                                      execute: work)
    }

    /// Write both stores immediately. Safe to call right before
    /// PLAY (cancels any pending debounced write).
    func persist() {
        persistWork?.cancel()
        persistWork = nil
        if !Thread.isMainThread {
            DispatchQueue.main.async { [weak self] in self?.persist() }
            return
        }
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        guard let data = try? encoder.encode(settings) else { return }
        defaults.set(data, forKey: Self.defaultsKey)
        guard let url = Self.configURL else {
            configWriteError = "Documents folder unavailable"
            return
        }
        do {
            try data.write(to: url, options: [.atomic])
            configWriteError = nil
        } catch {
            configWriteError = error.localizedDescription
        }
    }
}
