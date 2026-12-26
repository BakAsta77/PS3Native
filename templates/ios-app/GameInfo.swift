import Combine
import CoreImage
import ImageIO
import Foundation
import SwiftUI
import UIKit

/// Per-game identity for the launcher, read from the user's own data
/// folder — never hardcoded in the engine UI. Looks for the standard
/// PS3 disc layout (`PS3_GAME/PARAM.SFO` + `ICON0.PNG`, optional
/// `PIC1.PNG` hero art) in, in order:
///   Documents/game/PS3_GAME, Documents/data/PS3_GAME,
///   Documents/PS3_GAME, Documents/game, Documents/data, Documents
/// Title comes from PARAM.SFO `TITLE` (localized `TITLE_xx` fallback),
/// title ID from `TITLE_ID`, version from `APP_VER`. Anything missing
/// degrades to a generic placeholder; a malformed PARAM.SFO yields
/// nil fields, never a crash.
struct GameInfo: Equatable {
    var title: String?
    var titleID: String?
    /// PARAM.SFO `APP_VER`, shown verbatim (e.g. "01.00").
    var version: String?
    var icon: UIImage?
    var heroImage: UIImage?
    /// Accent computed once at load (see GameInfoLoader): the old
    /// computed property ran CoreImage + a fresh CIContext on every
    /// SwiftUI body evaluation that touched it.
    var accentRed: Double = 1
    var accentGreen: Double = 1
    var accentBlue: Double = 1
    /// Human-readable folder the data was found in, for the UI/log.
    var sourceDescription: String?

    static let empty = GameInfo(
        title: nil, titleID: nil, version: nil, icon: nil,
        heroImage: nil, sourceDescription: nil)

    var displayTitle: String { title ?? "PS3 Game" }
    /// Launcher line under the name: "Version 01.00", or an em dash
    /// when no PARAM.SFO/APP_VER was found — never a made-up number.
    var versionText: String {
        version.map { "Version \($0)" } ?? "Version \u{2014}"
    }
    var hasGameData: Bool { title != nil || icon != nil }

    /// Per-game theme accent: average colour of the game's own
    /// ICON0 (universal HUD/launcher, only name/icon/accent vary
    /// per title). Falls back to neutral white glass.
    var accentColor: Color {
        Color(red: accentRed, green: accentGreen, blue: accentBlue)
    }

    static func == (lhs: GameInfo, rhs: GameInfo) -> Bool {
        lhs.title == rhs.title && lhs.titleID == rhs.titleID
            && lhs.version == rhs.version
            && lhs.sourceDescription == rhs.sourceDescription
            && (lhs.icon == nil) == (rhs.icon == nil)
            && (lhs.heroImage == nil) == (rhs.heroImage == nil)
            && lhs.accentRed == rhs.accentRed
            && lhs.accentGreen == rhs.accentGreen
            && lhs.accentBlue == rhs.accentBlue
    }
}

final class GameInfoLoader: ObservableObject {
    @Published private(set) var info: GameInfo = .empty

    init() { refresh() }

    /// Re-scan the data folders (e.g. after the user copies files in
    /// via Files while the launcher is open).
    func refresh() {
        info = Self.load()
    }

    static func candidateDirectories() -> [URL] {
        guard let docs = FileManager.default.urls(
            for: .documentDirectory, in: .userDomainMask).first else {
            return []
        }
        return [
            docs.appendingPathComponent("game/PS3_GAME"),
            docs.appendingPathComponent("data/PS3_GAME"),
            docs.appendingPathComponent("PS3_GAME"),
            docs.appendingPathComponent("game"),
            docs.appendingPathComponent("data"),
            docs,
        ]
    }

    static func load() -> GameInfo {
        let fm = FileManager.default
        for dir in candidateDirectories() {
            let sfo = firstExisting(
                in: dir, names: ["PARAM.SFO", "param.sfo"], fm: fm)
            let icon = firstExisting(
                in: dir, names: ["ICON0.PNG", "icon0.png"], fm: fm)
            guard sfo != nil || icon != nil else { continue }

            var fields: [String: String] = [:]
            // PARAM.SFO is ~2 KiB; never load an unbounded file
            // that happens to carry the name into memory.
            if let sfo,
               let size = (try? fm.attributesOfItem(atPath: sfo.path))?[
                   .size] as? NSNumber,
               size.int64Value <= 16 * 1024 * 1024,
               let data = try? Data(contentsOf: sfo) {
                fields = ParamSFO.parse(data)
            }
            let hero = firstExisting(
                in: dir, names: ["PIC1.PNG", "pic1.png", "PIC1.JPG"], fm: fm)
            let iconImage = icon.flatMap {
                loadImage($0, maxBytes: 8 * 1024 * 1024, maxDimension: 512)
            }
            let accent = accentComponents(for: iconImage)
            return GameInfo(
                title: ParamSFO.title(from: fields).map {
                    String($0.prefix(128))
                },
                titleID: fields["TITLE_ID"].map { String($0.prefix(32)) },
                version: fields["APP_VER"].map { String($0.prefix(32)) },
                icon: iconImage,
                heroImage: hero.flatMap {
                    loadImage($0, maxBytes: 16 * 1024 * 1024,
                              maxDimension: 1920)
                },
                accentRed: accent.r, accentGreen: accent.g,
                accentBlue: accent.b,
                sourceDescription: dir.lastPathComponent)
        }
        return .empty
    }

    /// Bounded image load: file-size cap + ImageIO thumbnail, so a
    /// huge/corrupt ICON0 cannot decode gigabytes on the main
    /// thread during refresh.
    private static func loadImage(_ url: URL, maxBytes: Int64,
                                  maxDimension: Int) -> UIImage? {
        let fm = FileManager.default
        guard let size = (try? fm.attributesOfItem(atPath: url.path))?[
                .size] as? NSNumber,
              size.int64Value <= maxBytes,
              let source = CGImageSourceCreateWithURL(url as CFURL, nil)
        else { return nil }
        let options: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceThumbnailMaxPixelSize: maxDimension,
            kCGImageSourceCreateThumbnailWithTransform: true,
        ]
        guard let cg = CGImageSourceCreateThumbnailAtIndex(
            source, 0, options as CFDictionary) else { return nil }
        return UIImage(cgImage: cg)
    }

    private static let ciContext = CIContext()
    private static func accentComponents(
        for icon: UIImage?
    ) -> (r: Double, g: Double, b: Double) {
        guard let icon, let ci = CIImage(image: icon) else {
            return (1, 1, 1)
        }
        let filter = CIFilter(name: "CIAreaAverage",
                              parameters: [kCIInputImageKey: ci,
                                           kCIInputExtentKey:
                                            CIVector(cgRect: ci.extent)])
        guard let out = filter?.outputImage else { return (1, 1, 1) }
        var pixel = [UInt8](repeating: 0, count: 4)
        ciContext.render(out, toBitmap: &pixel, rowBytes: 4,
                         bounds: CGRect(x: 0, y: 0, width: 1, height: 1),
                         format: .RGBA8,
                         colorSpace: CGColorSpaceCreateDeviceRGB())
        // Brighten dark averages so the accent reads on black.
        func lift(_ v: UInt8) -> Double {
            min(1.0, Double(v) / 255.0 * 1.6 + 0.25)
        }
        return (lift(pixel[0]), lift(pixel[1]), lift(pixel[2]))
    }

    private static func firstExisting(
        in dir: URL, names: [String], fm: FileManager
    ) -> URL? {
        for name in names {
            let url = dir.appendingPathComponent(name)
            if fm.fileExists(atPath: url.path) { return url }
        }
        return nil
    }
}

/// Minimal, bounds-checked PARAM.SFO (PSF) reader. Only string entries
/// are surfaced; integers/binary are skipped. Format: 20-byte header
/// (magic "\0PSF", version, key-table offset, data-table offset,
/// entry count — all little-endian u32 after the magic), then 16-byte
/// index entries (key offset u16, format u16, length u32, max length
/// u32, data offset u32). String formats are 0x0200/0x0204 (UTF-8).
enum ParamSFO {
    static func parse(_ data: Data) -> [String: String] {
        let bytes = [UInt8](data)
        func u16(_ offset: Int) -> Int? {
            guard offset >= 0, offset + 2 <= bytes.count else { return nil }
            return Int(bytes[offset]) | (Int(bytes[offset + 1]) << 8)
        }
        func u32(_ offset: Int) -> Int? {
            guard offset >= 0, offset + 4 <= bytes.count else { return nil }
            return Int(bytes[offset])
                | (Int(bytes[offset + 1]) << 8)
                | (Int(bytes[offset + 2]) << 16)
                | (Int(bytes[offset + 3]) << 24)
        }
        guard bytes.count >= 20,
              bytes[0] == 0x00, bytes[1] == 0x50,  // \0 P
              bytes[2] == 0x53, bytes[3] == 0x46,  // S F
              let keyTable = u32(8),
              let dataTable = u32(12),
              let count = u32(16),
              count >= 0, count <= 512,
              keyTable >= 20, keyTable <= bytes.count,
              dataTable >= 20, dataTable <= bytes.count,
              20 + count * 16 <= bytes.count else {
            return [:]
        }

        var fields: [String: String] = [:]
        for i in 0..<count {
            let entry = 20 + i * 16
            guard let keyOffset = u16(entry),
                  let format = u16(entry + 2),
                  let length = u32(entry + 4),
                  let maxLength = u32(entry + 8),
                  let dataOffset = u32(entry + 12),
                  length <= maxLength, length <= 4096 else { continue }
            // 0x0204 = UTF-8 string, 0x0200 = UTF-8 (special).
            guard format == 0x0204 || format == 0x0200 else { continue }

            // Key: NUL-terminated ASCII in the key table.
            var keyBytes: [UInt8] = []
            var k = keyTable + keyOffset
            guard k < dataTable || dataTable < keyTable else { continue }
            while k < bytes.count, bytes[k] != 0, keyBytes.count < 64 {
                keyBytes.append(bytes[k])
                k += 1
            }
            // Key must actually terminate, not run into the cap.
            guard k < bytes.count, bytes[k] == 0, !keyBytes.isEmpty,
                  let key = String(bytes: keyBytes, encoding: .ascii)
            else { continue }

            // Value: `length` bytes in the data table, usually
            // NUL-terminated; trim at the first NUL either way.
            let start = dataTable + dataOffset
            guard start >= 0, length >= 0, start + length <= bytes.count
            else { continue }
            var valueBytes = Array(bytes[start..<(start + length)])
            if let nul = valueBytes.firstIndex(of: 0) {
                valueBytes = Array(valueBytes[..<nul])
            }
            if let value = String(bytes: valueBytes, encoding: .utf8),
               !value.isEmpty, fields[key] == nil {
                fields[key] = value // first wins: deterministic
            }
        }
        return fields
    }

    /// `TITLE`, else the first localized `TITLE_xx` present.
    static func title(from fields: [String: String]) -> String? {
        if let title = fields["TITLE"] { return title }
        for key in fields.keys.sorted() where key.hasPrefix("TITLE_")
            && key != "TITLE_ID" {
            return fields[key]
        }
        return nil
    }
}
