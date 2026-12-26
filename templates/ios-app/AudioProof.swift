import Combine
import AVFoundation
import Foundation

final class AudioProof: ObservableObject {
    @Published private(set) var isPlaying = false
    @Published private(set) var lastError: String?

    private var generation = 0
    private let engine = AVAudioEngine()
    private let player = AVAudioPlayerNode()

    init() {
        engine.attach(player)
        engine.connect(player, to: engine.mainMixerNode, format: nil)
    }

    func playTone() {
        // No overlapping tones; a stale completion must not clear
        // isPlaying for a newer tone.
        generation += 1
        let gen = generation
        player.stop()
        do {
            let session = AVAudioSession.sharedInstance()
            try session.setCategory(.playback, mode: .default)
            try session.setActive(true)

            if !engine.isRunning {
                try engine.start()
            }

            let sampleRate = 48_000.0
            let duration = 0.35
            let frameCount = AVAudioFrameCount(max(1, sampleRate * duration))
            guard let format = AVAudioFormat(standardFormatWithSampleRate: sampleRate, channels: 1),
                  let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: frameCount),
                  let samples = buffer.floatChannelData?[0] else {
                lastError = "Could not create audio buffer"
                return
            }

            buffer.frameLength = frameCount
            for frame in 0..<Int(frameCount) {
                let time = Double(frame) / sampleRate
                let envelope = sin(.pi * Double(frame) / Double(frameCount))
                samples[frame] = Float(sin(2 * .pi * 440 * time) * envelope * 0.18)
            }

            isPlaying = true
            lastError = nil
            player.scheduleBuffer(buffer, at: nil, options: []) { [weak self] in
                DispatchQueue.main.async {
                    guard let self, self.generation == gen else { return }
                    self.isPlaying = false
                }
            }
            player.play()
        } catch {
            isPlaying = false
            lastError = error.localizedDescription
        }
    }
}
