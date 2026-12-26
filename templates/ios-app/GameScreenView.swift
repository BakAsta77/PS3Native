import Metal
import MetalKit
import SwiftUI

/// Stage-3 game screen: blits the guest's BGRA8 framebuffer
/// (app/guest_present.h, via GuestLoader.guestFrame()) into a Metal
/// view, letterboxed to the guest aspect. The guest renders on the
/// CPU today; a future Metal backend fills the same surface on the
/// GPU and this view does not change.
///
/// Upload path: one shared MTLTexture, replaceRegion only when the
/// guest frame counter moves (1280x720x4 = 3.7 MB per published
/// frame, shared memory on Apple silicon -- no staging copy). The
/// guest triple-buffers, so the copy races at most with a frame two
/// publishes later: worst case a torn frame, never a crash.
struct GameScreenView: View {
    @ObservedObject var guest: GuestLoader

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Image(systemName: "display")
                    .foregroundStyle(.white.opacity(0.85))
                Text("Game screen")
                    .font(.headline.weight(.bold))
                    .foregroundStyle(.white)
                Spacer()
                Text(guest.hasGameScreen ? "guest framebuffer"
                                         : "no guest frame yet")
                    .font(.footnote)
                    .foregroundStyle(.white.opacity(0.6))
            }
            GameMetalView(guest: guest)
                .aspectRatio(16.0 / 9.0, contentMode: .fit)
                .clipShape(RoundedRectangle(cornerRadius: 16,
                                            style: .continuous))
                .accessibilityLabel("Game screen")
            Text("Software RSX present: clear colour + fixed-function "
                 + "textured geometry, DXT decoded on CPU. "
                 + "Guest shaders land with the Metal backend.")
                .font(.footnote)
                .foregroundStyle(.white.opacity(0.68))
        }
        .padding(20)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color(red: 0.075, green: 0.09, blue: 0.115),
                    in: RoundedRectangle(cornerRadius: 20,
                                         style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: 20, style: .continuous)
                .stroke(.white.opacity(0.09), lineWidth: 1)
        }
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
        context.coordinator.configure(device: view.device)
        return view
    }

    func updateUIView(_ uiView: MTKView, context: Context) {}

    final class Renderer: NSObject, MTKViewDelegate {
        private let guest: GuestLoader
        private var device: MTLDevice?
        private var commandQueue: MTLCommandQueue?
        private var pipeline: MTLRenderPipelineState?
        private var sampler: MTLSamplerState?
        private var frameTexture: MTLTexture?
        private var uploadedCounter: UInt64 = 0
        private var loggedFirstFrame = false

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
                return frame.sample(frameSampler, in.uv);
            }
            """

            do {
                let library = try device.makeLibrary(source: source,
                                                     options: nil)
                let descriptor = MTLRenderPipelineDescriptor()
                descriptor.vertexFunction =
                    library.makeFunction(name: "psnative_screen_vertex")
                descriptor.fragmentFunction =
                    library.makeFunction(name: "psnative_screen_fragment")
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
        /// Returns true when a texture is ready to draw.
        private func uploadGuestFrameIfNeeded() -> Bool {
            guard let device, let frame = guest.guestFrame() else {
                return frameTexture != nil
            }
            if frameTexture == nil
                || frameTexture!.width != frame.width
                || frameTexture!.height != frame.height {
                let descriptor = MTLTextureDescriptor
                    .texture2DDescriptor(pixelFormat: .bgra8Unorm,
                                         width: frame.width,
                                         height: frame.height,
                                         mipmapped: false)
                descriptor.usage = [.shaderRead]
                descriptor.storageMode = .shared
                guard TextureFormats.validate(descriptor,
                                              device: device,
                                              log: { PersistentLog.shared.append("[present] \($0)") }),
                      let texture = device.makeTexture(
                        descriptor: descriptor) else {
                    PersistentLog.shared.append(
                        "[present] frame texture allocation failed "
                        + "\(frame.width)x\(frame.height)")
                    return false
                }
                frameTexture = texture
                uploadedCounter = 0
                PersistentLog.shared.append(
                    "[present] game screen texture "
                    + "\(frame.width)x\(frame.height) bgra8")
            }
            if frame.counter != uploadedCounter, let texture = frameTexture {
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
            return frameTexture != nil
        }

        func draw(in view: MTKView) {
            guard let commandQueue, let pipeline, let sampler,
                  let descriptor = view.currentRenderPassDescriptor,
                  let drawable = view.currentDrawable,
                  let commandBuffer = commandQueue.makeCommandBuffer()
            else { return }
            descriptor.colorAttachments[0].clearColor =
                MTLClearColor(red: 0, green: 0, blue: 0, alpha: 1)

            let haveFrame = uploadGuestFrameIfNeeded()
            guard let encoder = commandBuffer
                .makeRenderCommandEncoder(descriptor: descriptor)
            else { return }
            if haveFrame, let texture = frameTexture {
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
            commandBuffer.commit()
        }
    }
}
