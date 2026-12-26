import Metal
import MetalKit
import SwiftUI

struct MetalProofView: UIViewRepresentable {
    func makeCoordinator() -> Renderer {
        Renderer()
    }

    func makeUIView(context: Context) -> MTKView {
        let view = MTKView()
        view.device = MTLCreateSystemDefaultDevice()
        view.delegate = context.coordinator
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

    static func dismantleUIView(_ uiView: MTKView,
                                coordinator: Renderer) {
        uiView.isPaused = true
        uiView.delegate = nil
    }

    final class Renderer: NSObject, MTKViewDelegate {
        private var commandQueue: MTLCommandQueue?
        private var pipeline: MTLRenderPipelineState?
        private var frame: Float = 0
        private var startTime: TimeInterval?

        func configure(device: MTLDevice?) {
            guard let device else {
                PersistentLog.shared.append("[metal] no MTLDevice; proof view disabled")
                return
            }
            commandQueue = device.makeCommandQueue()

            let source = """
            #include <metal_stdlib>
            using namespace metal;

            struct VertexOut {
                float4 position [[position]];
                float3 color;
            };

            vertex VertexOut psnative_vertex(uint vertexID [[vertex_id]],
                                            constant float &time [[buffer(0)]]) {
                float2 positions[3] = {
                    float2(0.0, 0.62),
                    float2(-0.72, -0.52),
                    float2(0.72, -0.52)
                };
                float3 colors[3] = {
                    float3(0.92, 0.08, 0.18),
                    float3(0.98, 0.72, 0.18),
                    float3(0.12, 0.78, 0.72)
                };
                float scale = 0.94 + 0.06 * sin(time);
                VertexOut out;
                out.position = float4(positions[vertexID] * scale, 0.0, 1.0);
                out.color = colors[vertexID];
                return out;
            }

            fragment float4 psnative_fragment(VertexOut in [[stage_in]]) {
                return float4(in.color, 1.0);
            }
            """

            do {
                let library = try device.makeLibrary(source: source, options: nil)
                let descriptor = MTLRenderPipelineDescriptor()
                guard let vertexFn = library.makeFunction(name: "psnative_vertex"),
                      let fragmentFn = library.makeFunction(name: "psnative_fragment") else {
                    PersistentLog.shared.append("[metal] proof shader functions missing")
                    return
                }
                descriptor.vertexFunction = vertexFn
                descriptor.fragmentFunction = fragmentFn
                // bgra8Unorm: universally supported drawable format (see TextureFormats)
                descriptor.colorAttachments[0].pixelFormat = .bgra8Unorm
                pipeline = try device.makeRenderPipelineState(descriptor: descriptor)
            } catch {
                PersistentLog.shared.append(
                    "[metal] pipeline creation failed: \(error)")
                pipeline = nil
            }
        }

        func mtkView(_ view: MTKView, drawableSizeWillChange size: CGSize) {}

        func draw(in view: MTKView) {
            guard let commandQueue,
                  let pipeline,
                  let descriptor = view.currentRenderPassDescriptor,
                  let drawable = view.currentDrawable,
                  let commandBuffer = commandQueue.makeCommandBuffer() else {
                return
            }

            // Real elapsed time, not an assumed 60 Hz tick.
            let now = ProcessInfo.processInfo.systemUptime
            if startTime == nil { startTime = now }
            frame = Float(now - (startTime ?? now))
            descriptor.colorAttachments[0].clearColor = MTLClearColor(
                red: 0.025, green: 0.03, blue: 0.04, alpha: 1
            )

            guard let encoder = commandBuffer.makeRenderCommandEncoder(descriptor: descriptor) else {
                commandBuffer.commit()
                return
            }
            encoder.setRenderPipelineState(pipeline)
            encoder.setVertexBytes(&frame, length: MemoryLayout<Float>.size, index: 0)
            encoder.drawPrimitives(type: .triangle, vertexStart: 0, vertexCount: 3)
            encoder.endEncoding()
            commandBuffer.present(drawable)
            commandBuffer.commit()
        }
    }
}
