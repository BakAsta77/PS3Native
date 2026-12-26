import Metal
import MetalKit
import SwiftUI

/// Fullscreen game screen: blits the guest's BGRA8 framebuffer
/// (app/guest_present.h, via GuestLoader.guestFrame()) into a Metal
/// view that fills the whole screen edge to edge — no card, no
/// padding, no header. The guest image is letterboxed to its own
/// aspect inside the drawable (renderer viewport below), so the
/// only black bars are aspect bars. The guest renders on the CPU
/// today; a future Metal backend fills the same surface on the GPU
/// and this view does not change.
///
/// Upload path: three rotating shared MTLTextures, replaceRegion
/// only when the guest frame counter moves (1280x720x4 = 3.7 MB per
/// published frame, shared memory on Apple silicon -- no staging
/// copy). Rotation matters: with one texture the CPU overwrote the
/// texture an in-flight command buffer was still sampling. The
/// guest also triple-buffers, so the source copy races at most with
/// a frame two publishes later: worst case a torn frame.
struct GameScreenView: View {
    @ObservedObject var guest: GuestLoader

    var body: some View {
        GameMetalView(guest: guest)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(Color.black)
            .ignoresSafeArea()
            .accessibilityLabel("Game screen")
    }
}

private struct GameMetalView: UIViewRepresentable {
    let guest: GuestLoader

    func makeCoordinator() -> Renderer {
        Renderer(guest: guest)
    }

    func makeUIView(context: Context) -> MTKView {
        let view = MTKView()
        view.device = MTLCreateSystemDefaultDevice()
        view.delegate = context.coordinator
        // bgra8Unorm matches the guest framebuffer byte order and
        // is a universally supported drawable format (A14 included;
        // never BC -- see TextureFormats).
        view.colorPixelFormat = .bgra8Unorm
        view.framebufferOnly = true
        view.preferredFramesPerSecond = 60
        view.enableSetNeedsDisplay = false
        view.isPaused = false
        view.backgroundColor = .black
        view.isOpaque = true
        context.coordinator.configure(device: view.device)
        return view
    }

    func updateUIView(_ uiView: MTKView, context: Context) {}

    static func dismantleUIView(_ uiView: MTKView,
                                coordinator: Renderer) {
        uiView.isPaused = true
        uiView.delegate = nil
        coordinator.resetFrameState()
    }

    final class Renderer: NSObject, MTKViewDelegate {
        private let guest: GuestLoader
        private var device: MTLDevice?
        private var commandQueue: MTLCommandQueue?
        private var pipeline: MTLRenderPipelineState?
        private var sampler: MTLSamplerState?
        private var frameTextures: [MTLTexture] = []
        private var textureIndex = 0
        private var uploadedCounter: UInt64 = 0
        private var loggedFirstFrame = false
        private var allocFailKey = ""

        func resetFrameState() {
            frameTextures = []
            textureIndex = 0
            uploadedCounter = 0
            loggedFirstFrame = false
            allocFailKey = ""
        }

        init(guest: GuestLoader) {
            self.guest = guest
        }

        func configure(device: MTLDevice?) {
            guard let device else {
                PersistentLog.shared.append(
                    "[present] no MTLDevice; game screen disabled")
                return
            }
            self.device = device
            commandQueue = device.makeCommandQueue()

            let source = """
            #include <metal_stdlib>
            using namespace metal;

            struct VertexOut {
                float4 position [[position]];
                float2 uv;
            };

            vertex VertexOut psnative_screen_vertex(
                    uint vertexID [[vertex_id]]) {
                float2 positions[3] = {
                    float2(-1.0, -1.0),
                    float2(3.0, -1.0),
                    float2(-1.0, 3.0)
                };
                VertexOut out;
                out.position = float4(positions[vertexID], 0.0, 1.0);
                out.uv = positions[vertexID] * 0.5 + 0.5;
                out.uv.y = 1.0 - out.uv.y;
                return out;
            }

            fragment float4 psnative_screen_fragment(
                    VertexOut in [[stage_in]],
                    texture2d<float> frame [[texture(0)]],
                    sampler frameSampler [[sampler(0)]]) {
                return float4(frame.sample(frameSampler, in.uv).rgb, 1.0);
            }
            """

            do {
                let library = try device.makeLibrary(source: source,
                                                     options: nil)
                let descriptor = MTLRenderPipelineDescriptor()
                guard let vertexFn = library.makeFunction(
                        name: "psnative_screen_vertex"),
                      let fragmentFn = library.makeFunction(
                        name: "psnative_screen_fragment") else {
                    PersistentLog.shared.append(
                        "[present] screen shader functions missing")
                    return
                }
                descriptor.vertexFunction = vertexFn
                descriptor.fragmentFunction = fragmentFn
                descriptor.colorAttachments[0].pixelFormat = .bgra8Unorm
                pipeline = try device.makeRenderPipelineState(
                    descriptor: descriptor)
            } catch {
                PersistentLog.shared.append(
                    "[present] pipeline creation failed: \(error)")
                pipeline = nil
            }

            let samplerDescriptor = MTLSamplerDescriptor()
            samplerDescriptor.minFilter = .linear
            samplerDescriptor.magFilter = .linear
            samplerDescriptor.sAddressMode = .clampToEdge
            samplerDescriptor.tAddressMode = .clampToEdge
            sampler = device.makeSamplerState(
                descriptor: samplerDescriptor)
        }

        func mtkView(_ view: MTKView, drawableSizeWillChange size: CGSize) {}

        /// Upload the newest guest frame if the counter moved.
        /// Returns the texture to draw, or nil for black. A guest
        /// that is no longer running/loaded clears the frame (no
        /// stale image forever); a transient nil frame while
        /// running (counter race in guestFrame()) keeps the last.
        private func uploadGuestFrameIfNeeded() -> MTLTexture? {
            let running: Bool
            switch guest.status {
            case .running, .loaded: running = true
            default: running = false
            }
            if !running {
                if !frameTextures.isEmpty { resetFrameState() }
                return nil
            }
            guard let device, let frame = guest.guestFrame() else {
                return frameTextures.isEmpty
                    ? nil : frameTextures[textureIndex]
            }
            // Counter went backwards = new guest/session: the old
            // uploadedCounter would suppress the new frame forever
            // if it happened to match.
            if frame.counter < uploadedCounter {
                resetFrameState()
            }
            if frameTextures.isEmpty
                || frameTextures[0].width != frame.width
                || frameTextures[0].height != frame.height {
                let descriptor = MTLTextureDescriptor
                    .texture2DDescriptor(pixelFormat: .bgra8Unorm,
                                         width: frame.width,
                                         height: frame.height,
                                         mipmapped: false)
                descriptor.usage = [.shaderRead]
                descriptor.storageMode = .shared
                var made: [MTLTexture] = []
                let valid = TextureFormats.validate(
                    descriptor, device: device,
                    log: { PersistentLog.shared.append("[present] \($0)") })
                if valid {
                    for _ in 0..<3 {
                        guard let texture = device.makeTexture(
                            descriptor: descriptor) else { break }
                        made.append(texture)
                    }
                }
                guard made.count == 3 else {
                    // Log once per size, not every display tick.
                    let key = "\(frame.width)x\(frame.height)"
                    if allocFailKey != key {
                        allocFailKey = key
                        PersistentLog.shared.append(
                            "[present] frame texture allocation failed "
                            + key)
                    }
                    return nil
                }
                allocFailKey = ""
                frameTextures = made
                textureIndex = 0
                uploadedCounter = 0
                PersistentLog.shared.append(
                    "[present] game screen textures "
                    + "\(frame.width)x\(frame.height) bgra8 x3")
            }
            if frame.counter != uploadedCounter {
                textureIndex = (textureIndex + 1) % frameTextures.count
                let texture = frameTextures[textureIndex]
                texture.replace(
                    region: MTLRegionMake2D(0, 0, frame.width,
                                            frame.height),
                    mipmapLevel: 0,
                    withBytes: frame.pixels,
                    bytesPerRow: frame.width * 4)
                uploadedCounter = frame.counter
                if !loggedFirstFrame || frame.counter % 300 == 0 {
                    loggedFirstFrame = true
                    PersistentLog.shared.append(
                        "[present] guest frame \(frame.counter) "
                        + "uploaded \(frame.width)x\(frame.height)")
                }
            }
            return frameTextures[textureIndex]
        }

        func draw(in view: MTKView) {
            let presentStart = ProcessInfo.processInfo.systemUptime
            guard let commandQueue, let pipeline, let sampler,
                  view.drawableSize.width > 0,
                  view.drawableSize.height > 0,
                  view.drawableSize.width.isFinite,
                  view.drawableSize.height.isFinite,
                  let descriptor = view.currentRenderPassDescriptor,
                  let drawable = view.currentDrawable,
                  let commandBuffer = commandQueue.makeCommandBuffer()
            else { return }
            descriptor.colorAttachments[0].clearColor =
                MTLClearColor(red: 0, green: 0, blue: 0, alpha: 1)

            let frameTexture = uploadGuestFrameIfNeeded()
            guard let encoder = commandBuffer
                .makeRenderCommandEncoder(descriptor: descriptor)
            else {
                commandBuffer.commit()
                return
            }
            if let texture = frameTexture {
                // Letterbox: fit the guest aspect into the drawable.
                let drawableSize = view.drawableSize
                let guestAspect = Double(texture.width)
                    / Double(texture.height)
                let drawableAspect = Double(drawableSize.width)
                    / max(1.0, Double(drawableSize.height))
                var viewportWidth = Double(drawableSize.width)
                var viewportHeight = Double(drawableSize.height)
                if drawableAspect > guestAspect {
                    viewportWidth = viewportHeight * guestAspect
                } else {
                    viewportHeight = viewportWidth / guestAspect
                }
                encoder.setViewport(MTLViewport(
                    originX: (Double(drawableSize.width)
                              - viewportWidth) / 2.0,
                    originY: (Double(drawableSize.height)
                              - viewportHeight) / 2.0,
                    width: viewportWidth,
                    height: viewportHeight,
                    znear: 0.0, zfar: 1.0))
                encoder.setRenderPipelineState(pipeline)
                encoder.setFragmentTexture(texture, index: 0)
                encoder.setFragmentSamplerState(sampler, index: 0)
                encoder.drawPrimitives(type: .triangle,
                                       vertexStart: 0, vertexCount: 3)
            }
            encoder.endEncoding()
            commandBuffer.present(drawable)
            // Real GPU time of this present/blit pass for the
            // overlay's GPU ms (not silicon utilization).
            commandBuffer.addCompletedHandler { buffer in
                let ms = (buffer.gpuEndTime - buffer.gpuStartTime) * 1000
                if ms > 0 {
                    PerfStats.shared.recordGPU(milliseconds: ms)
                }
            }
            commandBuffer.commit()
            // Only count presents that actually presented.
            PerfStats.shared.recordPresent(
                milliseconds: (ProcessInfo.processInfo.systemUptime
                               - presentStart) * 1000)
        }
    }
}
