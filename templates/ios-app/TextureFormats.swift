import Foundation
import Metal

/// RSX (cellGcm) texture format -> MTLPixelFormat mapping.
///
/// Hard rule, learned from the upstream Bakugan shell crash on iPhone 12
/// (A14) / iOS 27: NEVER hand Metal a pixel format the device does not
/// support. Their texture upload passed raw MTLPixelFormat 134 (bc3RGBA,
/// i.e. DXT5) and 152 (bc7RGBAUnorm); A14 does not support BC formats, so
/// MTLTextureDescriptor validation aborted the whole app (signal 6).
///
/// A14 (Apple7 family) texture support, for reference:
/// - Supported: rgba8/bgra8, r8, rg8, r16/rg16/rgba16 float+unorm,
///   b5g6r5 / a1bgr5 / abgr4 packed 16-bit, depth32Float,
///   depth32Float_stencil8, ASTC, ETC2/EAC, PVRTC.
/// - NOT supported: BC1-BC7 (DXT1/3/5 and friends). BC arrived on iOS
///   with A17 Pro-class silicon (Apple9 family); it is long-standing on
///   macOS. On A14, DXT data must be CPU-decoded (or transcoded to ASTC)
///   into rgba8Unorm before upload.
///
/// This mapper therefore returns a *plan*: the Metal format to allocate
/// plus whether the guest bytes need CPU conversion first. Unknown or
/// unsupported formats fall back to .rgba8Unorm with a log line instead
/// of crashing.
enum RSXTextureFormat: UInt8 {
    // Base cellGcm format codes. The LN (0x20, linear) and SZ (0x40,
    // swizzled) layout bits are masked off before lookup; layout is the
    // caller's problem, format identity is ours.
    case b8 = 0x81            // CELL_GCM_TEXTURE_B8 (luminance-ish 8-bit)
    case a1r5g5b5 = 0x82      // CELL_GCM_TEXTURE_A1R5G5B5
    case a4r4g4b4 = 0x83      // CELL_GCM_TEXTURE_A4R4G4B4
    case r5g6b5 = 0x84        // CELL_GCM_TEXTURE_R5G6B5
    case a8r8g8b8 = 0x85      // CELL_GCM_TEXTURE_A8R8G8B8
    case dxt1 = 0x86          // CELL_GCM_TEXTURE_DXT1 (BC1)
    case dxt3 = 0x87          // CELL_GCM_TEXTURE_DXT3 (BC2)
    case dxt5 = 0x88          // CELL_GCM_TEXTURE_DXT5 (BC3)
    case g8b8 = 0x8B          // CELL_GCM_TEXTURE_G8B8 (RG 8-bit)
    case r6g5b5 = 0x8F        // CELL_GCM_TEXTURE_R6G5B5 (no exact Metal twin)
    case depth24D8 = 0x90     // CELL_GCM_TEXTURE_DEPTH24_D8
    case depth24D8Float = 0x91
    case depth16 = 0x92       // CELL_GCM_TEXTURE_DEPTH16
    case x16 = 0x94           // CELL_GCM_TEXTURE_X16 (R16)
    case y16x16 = 0x95        // CELL_GCM_TEXTURE_Y16_X16 (RG16)
    case r5g5b5a1 = 0x97      // CELL_GCM_TEXTURE_R5G5B5A1

    /// Strip CELL_GCM_TEXTURE_LN (0x20) / _SZ (0x40) layout bits.
    static func fromRaw(_ raw: UInt8) -> RSXTextureFormat? {
        RSXTextureFormat(rawValue: raw & ~0x60)
    }
}

/// How guest bytes become the planned Metal format.
enum TextureConversion {
    /// Guest bytes upload as-is.
    case none
    /// CPU-decode/expand to rgba8Unorm before upload. This is what
    /// the stage-3 software present backend does for DXT today
    /// (app/guest_present.c decode_bc) and the safe default.
    case cpuDecodeToRGBA8
    /// CPU-transcode DXT blocks to ASTC, then upload compressed.
    /// Needs an ASTC encoder in the guest/shell and a texture cache
    /// keyed by guest offset+checksum; planned, not yet implemented.
    /// Wins over RGBA8 on memory/bandwidth (4x4 ASTC = 8bpp vs
    /// 32bpp) at encode cost per unique texture.
    case astcTranscode(blockWidth: Int, blockHeight: Int)
    /// CPU-widen guest depth (+stencil) to depth32Float[_stencil8].
    /// Distinct from cpuDecodeToRGBA8: the output is NOT RGBA8, and
    /// uploading RGBA8 bytes into a depth texture corrupts sizes.
    case cpuWidenDepth
}

struct TextureFormatPlan {
    /// Format that is safe to put in an MTLTextureDescriptor on this device.
    let metalFormat: MTLPixelFormat
    /// True when guest bytes must be converted/decoded on CPU before upload
    /// (DXT on non-BC hardware, packed formats without a Metal twin, ...).
    let needsCPUConversion: Bool
    /// Conversion route; .none exactly when needsCPUConversion is false.
    let conversion: TextureConversion
    /// Human-readable note for the log; empty when the mapping is exact.
    let note: String
}

enum TextureFormats {
    /// The only fallback we ever use. Universally supported for sampling
    /// and rendering on every Metal device.
    static let fallback: MTLPixelFormat = .rgba8Unorm

    /// BC (DXT) sampling: macOS always; iOS only on A17 Pro-class
    /// (Apple9) and later. A14 is Apple7 -> false, which is exactly the
    /// case that crashed upstream. When in doubt, answer false: CPU
    /// decode is slower, crashing is worse.
    static func deviceSupportsBC(_ device: MTLDevice) -> Bool {
        #if os(macOS)
        return true
        #else
        return device.supportsFamily(.apple9)
        #endif
    }

    /// ASTC LDR sampling: every iOS GPU since A8 (Apple2 family),
    /// so A14 (Apple7) qualifies -- this is the compressed format
    /// DXT data can become on hardware with no BC. macOS Intel GPUs
    /// have BC instead and no ASTC; Apple-silicon Macs have both.
    static func deviceSupportsASTC(_ device: MTLDevice) -> Bool {
        #if os(macOS)
        return device.supportsFamily(.apple1)
        #else
        return device.supportsFamily(.apple2)
        #endif
    }

    /// DXT -> ASTC transcode plan for non-BC hardware, or nil when
    /// the format is not DXT, BC is available (upload as-is), or
    /// ASTC is not. Block size 4x4 (8bpp): at or above DXT1/3/5
    /// quality with full alpha, 4x smaller than the RGBA8 decode.
    /// 6x6 (3.56bpp) is the memory-parity alternative if texture
    /// memory ever dominates. The encoder itself is future work;
    /// plan() above keeps returning the CPU-decode route that the
    /// software present backend implements today.
    static func astcPlan(
        for format: RSXTextureFormat?,
        device: MTLDevice,
        log: (String) -> Void = { _ in }
    ) -> TextureFormatPlan? {
        guard let format,
              format == .dxt1 || format == .dxt3 || format == .dxt5
        else { return nil }
        if deviceSupportsBC(device) {
            log("[tex] \(format) BC supported; no ASTC transcode needed")
            return nil
        }
        guard deviceSupportsASTC(device) else {
            log("[tex] \(format) no BC and no ASTC; CPU decode only")
            return nil
        }
        log("[tex] \(format) -> ASTC 4x4 transcode plan "
            + "(encoder pending; CPU decode until then)")
        guard let astc = MTLPixelFormat(rawValue: 186) else { // astc_4x4_LDR
            // Falling back to rgba8 while claiming ASTC transcode
            // would upload ASTC bytes as RGBA8.
            log("[tex] ASTC pixel format unavailable in SDK; CPU decode")
            return nil
        }
        return TextureFormatPlan(
            metalFormat: astc,
            needsCPUConversion: true,
            conversion: .astcTranscode(blockWidth: 4, blockHeight: 4),
            note: "DXT transcoded to ASTC 4x4; BC unsupported here"
        )
    }

    /// Map an RSX format to a device-safe plan. Never returns an invalid
    /// or unsupported MTLPixelFormat; logs every fallback/conversion.
    static func plan(
        for format: RSXTextureFormat?,
        device: MTLDevice,
        log: (String) -> Void = { _ in }
    ) -> TextureFormatPlan {
        guard let format else {
            log("[tex] unknown RSX format -> fallback rgba8Unorm (CPU convert)")
            return TextureFormatPlan(
                metalFormat: fallback, needsCPUConversion: true,
                conversion: .cpuDecodeToRGBA8,
                note: "unknown RSX format"
            )
        }

        switch format {
        case .a8r8g8b8:
            // Guest bytes are A,R,G,B big-endian words; as little-endian
            // memory that is B,G,R,A, which is exactly bgra8Unorm.
            return exact(.bgra8Unorm)
        case .b8, .g8b8, .x16, .y16x16, .r5g6b5, .a1r5g5b5,
             .r5g5b5a1, .a4r4g4b4:
            // Not exact: luminance/RG channel order, big-endian
            // 16-bit words, and packed channel rotation (upstream
            // texture layout unpacks these to RGBA8 on CPU for the
            // same reason) all make direct upload sample wrong
            // channels. A1R5G5B5 and R5G5B5A1 cannot both be the
            // same a1bgr5Unorm. CPU-expand until a mapping is
            // device-proven per format.
            log("[tex] \(format) packed/endian-sensitive -> rgba8Unorm (CPU convert)")
            return TextureFormatPlan(
                metalFormat: fallback, needsCPUConversion: true,
                conversion: .cpuDecodeToRGBA8,
                note: "packed format expanded on CPU")
        case .r6g5b5:
            log("[tex] R6G5B5 has no Metal twin -> rgba8Unorm (CPU convert)")
            return TextureFormatPlan(
                metalFormat: fallback, needsCPUConversion: true,
                conversion: .cpuDecodeToRGBA8,
                note: "R6G5B5 expanded on CPU"
            )
        case .dxt1, .dxt3, .dxt5:
            if deviceSupportsBC(device) {
                // BC cases are macOS-availability in Swift SDK; raw
                // values 130/132/134, only reached when GPU reports
                // BC support. If the raw value is unknown to this
                // SDK, CPU-decode -- never claim DXT bytes are
                // uploadable as rgba8.
                let raw: UInt = format == .dxt1 ? 130
                    : format == .dxt3 ? 132 : 134
                if let bc = MTLPixelFormat(rawValue: raw) {
                    return exact(bc)
                }
                log("[tex] \(format) BC format missing in SDK -> CPU decode")
            }
            log("[tex] \(format) BC unsupported on this GPU -> rgba8Unorm (CPU DXT decode)")
            return TextureFormatPlan(
                metalFormat: fallback, needsCPUConversion: true,
                conversion: .cpuDecodeToRGBA8,
                note: "DXT CPU-decoded; BC unsupported on this device"
            )
        case .depth16:
            // No 16-bit depth sampling format guarantee across iOS GPUs;
            // depth32Float is the safe common denominator.
            log("[tex] DEPTH16 -> depth32Float")
            return TextureFormatPlan(
                metalFormat: .depth32Float, needsCPUConversion: true,
                conversion: .cpuDecodeToRGBA8,
                note: "depth widened to 32-bit float"
            )
        case .depth24D8, .depth24D8Float:
            // depth24Unorm_stencil8 does not exist on iOS GPUs (macOS
            // only); passing it is another validation-abort trap.
            log("[tex] DEPTH24_D8 -> depth32Float_stencil8")
            return TextureFormatPlan(
                metalFormat: .depth32Float_stencil8, needsCPUConversion: true,
                conversion: .cpuDecodeToRGBA8,
                note: "depth24+stencil widened"
            )
        }
    }

    /// Validate a descriptor before allocation. Returns false (and logs)
    /// instead of letting Metal abort the process on an invalid format,
    /// zero size, or unsupported sample count.
    static func validate(
        _ descriptor: MTLTextureDescriptor,
        device: MTLDevice,
        log: (String) -> Void = { _ in }
    ) -> Bool {
        guard descriptor.pixelFormat != .invalid else {
            log("[tex] descriptor pixelFormat invalid; refusing allocation")
            return false
        }
        guard descriptor.width > 0, descriptor.height > 0,
              descriptor.width <= 16384, descriptor.height <= 16384,
              descriptor.depth >= 1, descriptor.depth <= 2048,
              descriptor.arrayLength >= 1,
              descriptor.arrayLength <= 2048,
              descriptor.mipmapLevelCount >= 1,
              descriptor.mipmapLevelCount <= 16 else {
            log("[tex] descriptor size \(descriptor.width)x\(descriptor.height); refusing")
            return false
        }
        // Device support for the format itself: a BC descriptor on
        // A14 must be refused HERE, not abort inside Metal. Raw
        // values: BC 130...152, ASTC 186...211.
        let raw = Int(descriptor.pixelFormat.rawValue)
        if (130...152).contains(raw), !deviceSupportsBC(device) {
            log("[tex] BC format \(raw) unsupported on this GPU; refusing")
            return false
        }
        if (186...211).contains(raw), !deviceSupportsASTC(device) {
            log("[tex] ASTC format \(raw) unsupported on this GPU; refusing")
            return false
        }
        // Compressed formats can never be render targets.
        if (130...152).contains(raw) || (186...211).contains(raw),
           descriptor.usage.contains(.renderTarget) {
            log("[tex] compressed format with renderTarget usage; refusing")
            return false
        }
        // Type consistency: cube faces square, mips fit dimensions,
        // multisample only where supported.
        if descriptor.textureType == .typeCube
            || descriptor.textureType == .typeCubeArray {
            guard descriptor.width == descriptor.height else {
                log("[tex] cube texture not square; refusing")
                return false
            }
        }
        let maxMips = 32 - max(descriptor.width, descriptor.height)
            .leadingZeroBitCount
        guard descriptor.mipmapLevelCount <= max(1, maxMips) else {
            log("[tex] mip count \(descriptor.mipmapLevelCount) exceeds size; refusing")
            return false
        }
        if descriptor.textureType == .type2DMultisample
            || descriptor.textureType == .type2DMultisampleArray {
            guard device.supportsTextureSampleCount(
                descriptor.sampleCount) else {
                log("[tex] sampleCount \(descriptor.sampleCount) unsupported; refusing")
                return false
            }
        } else if descriptor.sampleCount != 1 {
            log("[tex] sampleCount on non-multisample texture; refusing")
            return false
        }
        // Total size cap (overflow-checked): 16384x16384 RGBA8 alone
        // is ~1 GiB before depth/array/mips.
        let bytesPerPixel: UInt64 = (130...152).contains(raw)
            || (186...211).contains(raw) ? 1 : 8
        let (pixels, overflow) = UInt64(descriptor.width)
            .multipliedReportingOverflow(by: UInt64(descriptor.height))
        let total = pixels.multipliedReportingOverflow(
            by: UInt64(descriptor.depth) * UInt64(descriptor.arrayLength)
                * bytesPerPixel * 2) // mips headroom
        guard !overflow, !total.overflow,
              total.partialValue <= 512 * 1024 * 1024 else {
            log("[tex] descriptor estimated size too large; refusing")
            return false
        }
        return true
    }

    /// Allocate a texture for an RSX format, or nil with a log line.
    /// This is the only texture-creation entry point the shell should use.
    static func makeTexture(
        format: RSXTextureFormat?,
        width: Int,
        height: Int,
        device: MTLDevice,
        log: (String) -> Void = { _ in }
    ) -> (texture: MTLTexture, plan: TextureFormatPlan)? {
        let plan = plan(for: format, device: device, log: log)
        guard width >= 1, height >= 1,
              width <= 16384, height <= 16384 else {
            log("[tex] makeTexture size \(width)x\(height) refused")
            return nil
        }
        let descriptor = MTLTextureDescriptor.texture2DDescriptor(
            pixelFormat: plan.metalFormat,
            width: width,
            height: height,
            mipmapped: false
        )
        // Compressed (BC/ASTC) and depth plans are sample-only;
        // renderTarget on compressed formats aborts validation.
        let raw = Int(plan.metalFormat.rawValue)
        let compressed = (130...152).contains(raw)
            || (186...211).contains(raw)
        let depth = plan.metalFormat == .depth32Float
            || plan.metalFormat == .depth32Float_stencil8
        descriptor.usage = compressed || depth
            ? [.shaderRead] : [.shaderRead, .renderTarget]
        descriptor.storageMode = depth ? .private : .shared
        guard validate(descriptor, device: device, log: log),
              let texture = device.makeTexture(descriptor: descriptor) else {
            log("[tex] makeTexture failed for \(plan.metalFormat); returning nil")
            return nil
        }
        return (texture, plan)
    }

    private static func exact(_ format: MTLPixelFormat) -> TextureFormatPlan {
        TextureFormatPlan(metalFormat: format, needsCPUConversion: false,
                          conversion: .none, note: "")
    }
}
