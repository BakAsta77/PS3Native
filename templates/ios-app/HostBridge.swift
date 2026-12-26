import AVFoundation
import Combine
import Darwin
import Foundation
import GameController
import SwiftUI
import UIKit

/// Shell side of the guest host bridge (stage 3).
///
/// The guest dylib exports one struct, `ps3native_host_bridge`
/// (app/stubs/include/ps3native_host_bridge.h in the builder repo).
/// GuestLoader hands us the dlopen handle; we dlsym the struct,
/// verify magic/version, then:
///   - merge the first physical GameController with the touch HUD
///     into pad slot 0 (60 Hz timer; cellPad polls it via the SDL
///     shim as one virtual controller),
///   - drain the guest's 48 kHz stereo float32 audio ring with an
///     AVAudioSourceNode render block (cellAudio queues into it),
///   - apply guest rumble commands as phone haptics,
///   - create the writable save/cache directories and set the
///     PS3_*_ROOT env vars the runtime's save/VFS layers read,
///     before the guest entry runs.
/// If the symbol is missing or the version mismatches (old guest),
/// attach fails cleanly and the guest keeps its no-device behaviour.
final class HostBridge: ObservableObject {
    @Published private(set) var attached = false
    @Published private(set) var controllerName: String?
    @Published private(set) var audioRunning = false
    var log: ((String) -> Void)?

    // Byte offsets into Ps3NativeHostBridge (see the C header).
    // pad_offset / ring_offset / capacity are read from the struct
    // itself, so only the fixed header layout is mirrored here.
    private enum Off {
        static let magic = 0, version = 4, structSize = 8
        static let attached = 12, audioReady = 16, audioOpen = 20
        static let audioPaused = 24, audioFlushSeq = 28
        static let audioWrite = 32, audioRead = 36
        static let audioDropped = 40, audioUnderrun = 44
        static let rumbleSupported = 48, rumbleSeq = 52
        static let rumbleLo = 56, rumbleHi = 60, rumbleMs = 64
        static let ringCapacity = 68, padOffset = 72, ringOffset = 76
        // Pad slot fields (84-byte stride): connected, buttons,
        // axes[6] Int16, name[64].
        static let padStride = 84, padConnected = 0, padButtons = 4
        static let padAxes = 8, padName = 20
    }
    private static let magic: UInt32 = 0x5053_4E42 // "PSNB"
    private static let version: UInt32 = 1

    private var base: UnsafeMutableRawPointer?
    private var padOffset = 0
    private var ringOffset = 0
    private var ringCapacity: UInt32 = 0

    private var pollTimer: Timer?
    private var lastRumbleSeq: UInt32 = 0
    private let haptics = UIImpactFeedbackGenerator(style: .medium)

    // Touch HUD state, written by TouchHUDView on the main thread,
    // merged with the physical controller in pushPadState().
    var touchButtons: UInt32 = 0
    var touchLeftStick: (x: Float, y: Float) = (0, 0)   // y up-positive
    var touchRightStick: (x: Float, y: Float) = (0, 0)
    var touchTriggers: (l: Float, r: Float) = (0, 0)

    // SDL_GameControllerButton indexes (bridge contract).
    enum Btn: UInt32 {
        case a = 0, b, x, y, back, guide, start, leftStick, rightStick
        case leftShoulder, rightShoulder
        case dpadUp, dpadDown, dpadLeft, dpadRight
        var mask: UInt32 { 1 << rawValue }
    }

    // MARK: - Attach / detach

    /// Returns true when the bridge is live. Safe to call again
    /// after detach (guest reload).
    @discardableResult
    func attach(handle: UnsafeMutableRawPointer) -> Bool {
        detach()
        guard let sym = dlsym(handle, "ps3native_host_bridge") else {
            log?("host bridge: guest has no ps3native_host_bridge "
                 + "(old guest; input/audio stay no-device)")
            return false
        }
        let p = UnsafeMutableRawPointer(sym)
        func u32(_ off: Int) -> UInt32 {
            p.load(fromByteOffset: off, as: UInt32.self)
        }
        guard u32(Off.magic) == Self.magic,
              u32(Off.version) == Self.version,
              u32(Off.structSize) > UInt32(Off.ringOffset),
              u32(Off.ringCapacity) > 0,
              u32(Off.ringCapacity) & (u32(Off.ringCapacity) - 1) == 0
        else {
            log?("host bridge: version/layout mismatch "
                 + "(magic \(String(u32(Off.magic), radix: 16)), "
                 + "version \(u32(Off.version))); not attaching")
            return false
        }
        base = p
        padOffset = Int(u32(Off.padOffset))
        ringOffset = Int(u32(Off.ringOffset))
        ringCapacity = u32(Off.ringCapacity)

        writePadName()
        store(Off.rumbleSupported, 1) // phone haptics
        store(padOffset + Off.padConnected, 1) // touch HUD always present
        pushPadState()
        startAudio()
        store(Off.attached, 1)
        attached = true
        lastRumbleSeq = load(Off.rumbleSeq)
        haptics.prepare()
        let timer = Timer(timeInterval: 1.0 / 60.0, repeats: true) {
            [weak self] _ in
            self?.pushPadState()
            self?.applyRumble()
        }
        RunLoop.main.add(timer, forMode: .common)
        pollTimer = timer
        log?("host bridge attached (pad slot 0 = touch"
             + (controllerName.map { " + \($0)" } ?? "")
             + ", audio \(audioRunning ? "running" : "unavailable"))")
        return true
    }

    func detach() {
        pollTimer?.invalidate()
        pollTimer = nil
        if base != nil {
            // Guest sees the pad vanish (cellPad closes the port)
            // and audio open start failing again.
            store(Off.attached, 0)
            store(padOffset + Off.padConnected, 0)
            store(Off.audioReady, 0)
        }
        stopAudio()
        base = nil
        attached = false
    }

    // MARK: - Raw field access

    private func load(_ off: Int) -> UInt32 {
        base?.load(fromByteOffset: off, as: UInt32.self) ?? 0
    }
    private func store(_ off: Int, _ value: UInt32) {
        base?.storeBytes(of: value, toByteOffset: off, as: UInt32.self)
    }

    private func writePadName() {
        guard let base else { return }
        let gc = GCController.controllers().first?.vendorName
        controllerName = gc
        let name = gc.map { "Touch + \($0)" } ?? "PS3Native Touch HUD"
        let bytes = Array(name.utf8.prefix(63)) + [0]
        bytes.withUnsafeBufferPointer { buf in
            base.advanced(by: padOffset + Off.padName)
                .copyMemory(from: buf.baseAddress!, byteCount: bytes.count)
        }
    }

    // MARK: - Input merge (physical controller + touch -> slot 0)

    private func pushPadState() {
        guard let base else { return }
        var buttons = touchButtons
        var lx = touchLeftStick.x, ly = touchLeftStick.y
        var rx = touchRightStick.x, ry = touchRightStick.y
        var lt = touchTriggers.l, rt = touchTriggers.r

        if let pad = GCController.controllers().first?.extendedGamepad {
            // Face buttons are positional in the bridge contract:
            // A bottom (Cross), B right (Circle), X left (Square),
            // Y top (Triangle) -- GameController already reports
            // them positionally, matching cellPad's SDL mapping.
            if pad.buttonA.isPressed { buttons |= Btn.a.mask }
            if pad.buttonB.isPressed { buttons |= Btn.b.mask }
            if pad.buttonX.isPressed { buttons |= Btn.x.mask }
            if pad.buttonY.isPressed { buttons |= Btn.y.mask }
            if pad.leftShoulder.isPressed { buttons |= Btn.leftShoulder.mask }
            if pad.rightShoulder.isPressed { buttons |= Btn.rightShoulder.mask }
            if pad.dpad.up.isPressed { buttons |= Btn.dpadUp.mask }
            if pad.dpad.down.isPressed { buttons |= Btn.dpadDown.mask }
            if pad.dpad.left.isPressed { buttons |= Btn.dpadLeft.mask }
            if pad.dpad.right.isPressed { buttons |= Btn.dpadRight.mask }
            if pad.buttonMenu.isPressed { buttons |= Btn.start.mask }
            if pad.buttonOptions?.isPressed == true { buttons |= Btn.back.mask }
            if pad.leftThumbstickButton?.isPressed == true {
                buttons |= Btn.leftStick.mask
            }
            if pad.rightThumbstickButton?.isPressed == true {
                buttons |= Btn.rightStick.mask
            }
            // Touch wins per stick while deflected; otherwise the
            // physical stick drives. Triggers take the max.
            if lx == 0 && ly == 0 {
                lx = pad.leftThumbstick.xAxis.value
                ly = pad.leftThumbstick.yAxis.value
            }
            if rx == 0 && ry == 0 {
                rx = pad.rightThumbstick.xAxis.value
                ry = pad.rightThumbstick.yAxis.value
            }
            lt = max(lt, pad.leftTrigger.value)
            rt = max(rt, pad.rightTrigger.value)
        }

        store(padOffset + Off.padButtons, buttons)
        // SDL axis convention: +Y is DOWN; GameController/touch use
        // +Y up, so negate. Sticks -32768...32767, triggers 0...32767.
        let axes: [Int16] = [
            Self.axis(lx), Self.axis(-ly),
            Self.axis(rx), Self.axis(-ry),
            Self.trigger(lt), Self.trigger(rt),
        ]
        for (i, v) in axes.enumerated() {
            base.storeBytes(of: v,
                            toByteOffset: padOffset + Off.padAxes + i * 2,
                            as: Int16.self)
        }
    }

    private static func axis(_ v: Float) -> Int16 {
        let clamped = max(-1, min(1, v))
        return Int16(clamped * 32767)
    }
    private static func trigger(_ v: Float) -> Int16 {
        Int16(max(0, min(1, v)) * 32767)
    }

    // MARK: - Rumble (guest command -> phone haptics)

    private func applyRumble() {
        guard base != nil else { return }
        let seq = load(Off.rumbleSeq)
        guard seq != lastRumbleSeq else { return }
        lastRumbleSeq = seq
        let strength = max(load(Off.rumbleLo), load(Off.rumbleHi))
        guard strength > 0, load(Off.rumbleMs) > 0 else { return }
        // cellPad renews held rumble periodically, so one impact
        // per command reads as continuous buzz on device.
        haptics.impactOccurred(intensity: CGFloat(strength) / 65535)
        haptics.prepare()
    }

    // MARK: - Audio (guest ring -> AVAudioEngine)

    private var engine: AVAudioEngine?
    private var sourceNode: AVAudioSourceNode?
    private final class PullState { var flushSeen: UInt32 = 0 }
    private var pullState = PullState()

    private func startAudio() {
        guard let base else { return }
        // Audio must never take the game down: every failure path
        // below logs and leaves audioReady = 0 (guest runs silent).
        // AVAudioEngine format mismatches raise ObjC exceptions
        // Swift cannot catch, so validate before connecting.
        store(Off.audioReady, 0)
        audioRunning = false
        do {
            let session = AVAudioSession.sharedInstance()
            try session.setCategory(.playback, mode: .default,
                                    options: [.mixWithOthers])
            try? session.setPreferredSampleRate(48_000)
            try session.setActive(true)

            // Guest ring is 48 kHz stereo float32 interleaved.
            // AVAudioEngine nodes require NON-interleaved formats:
            // connecting an interleaved format throws
            // NSOSStatusErrorDomain -10868 (format not supported)
            // inside setFormat, crashing PLAY. Use the standard
            // (non-interleaved float32) format; the main mixer
            // resamples 48 kHz to the hardware rate (44.1/48 kHz)
            // and channel count, so no manual ring resample.
            guard let format = AVAudioFormat(
                standardFormatWithSampleRate: 48_000, channels: 2),
                format.commonFormat == .pcmFormatFloat32,
                !format.isInterleaved,
                format.channelCount == 2,
                format.sampleRate == 48_000 else {
                log?("host bridge audio: could not create standard "
                     + "48 kHz stereo format (guest will run silent)")
                return
            }
            let engine = AVAudioEngine()
            let hw = engine.outputNode.outputFormat(forBus: 0)
            guard hw.sampleRate > 0, hw.channelCount > 0 else {
                log?("host bridge audio: no usable hardware output "
                     + "format (\(hw.sampleRate) Hz, "
                     + "\(hw.channelCount) ch; guest will run silent)")
                return
            }

            // Capture only values + the pull state box: the render
            // block runs on the audio thread and must not touch
            // SwiftUI/ObservableObject state or allocate.
            let state = pullState
            state.flushSeen = load(Off.audioFlushSeq)
            let ringOff = ringOffset
            let capacity = ringCapacity
            let node = AVAudioSourceNode(format: format) {
                _, _, frameCount, ablPtr -> OSStatus in
                let abl = UnsafeMutableAudioBufferListPointer(ablPtr)
                // Non-interleaved standard format: one buffer per
                // channel. Bail to silence if layout surprises.
                guard abl.count >= 2,
                      let leftData = abl[0].mData,
                      let rightData = abl[1].mData else {
                    for buf in abl {
                        if let data = buf.mData {
                            memset(data, 0, Int(buf.mDataByteSize))
                        }
                    }
                    return noErr
                }
                let outL = leftData.assumingMemoryBound(to: Float.self)
                let outR = rightData.assumingMemoryBound(to: Float.self)
                let frames = Int(frameCount)
                func field(_ off: Int) -> UInt32 {
                    base.load(fromByteOffset: off, as: UInt32.self)
                }
                // Discard queued audio on guest open/close flush.
                let flush = field(Off.audioFlushSeq)
                if flush != state.flushSeen {
                    state.flushSeen = flush
                    base.storeBytes(of: field(Off.audioWrite),
                                    toByteOffset: Off.audioRead,
                                    as: UInt32.self)
                }
                let open = field(Off.audioOpen) != 0
                let paused = field(Off.audioPaused) != 0
                var read = field(Off.audioRead)
                let write = field(Off.audioWrite)
                let available = open && !paused
                    ? min(UInt32(frames), write &- read) : 0
                let ring = base.advanced(by: ringOff)
                    .assumingMemoryBound(to: Float.self)
                for i in 0..<frames {
                    if UInt32(i) < available {
                        let at = Int((read &+ UInt32(i)) & (capacity - 1))
                        outL[i] = ring[at * 2]
                        outR[i] = ring[at * 2 + 1]
                    } else {
                        outL[i] = 0
                        outR[i] = 0
                    }
                }
                if available > 0 {
                    read &+= available
                    base.storeBytes(of: read, toByteOffset: Off.audioRead,
                                    as: UInt32.self)
                }
                if open && !paused && available < UInt32(frames) {
                    let under = field(Off.audioUnderrun)
                        &+ (UInt32(frames) - available)
                    base.storeBytes(of: under,
                                    toByteOffset: Off.audioUnderrun,
                                    as: UInt32.self)
                }
                return noErr
            }
            engine.attach(node)
            engine.connect(node, to: engine.mainMixerNode, format: format)
            engine.prepare()
            try engine.start()
            self.engine = engine
            sourceNode = node
            audioRunning = true
            store(Off.audioReady, 1)
            log?("host bridge audio: 48 kHz stereo -> hardware "
                 + "\(Int(hw.sampleRate)) Hz \(hw.channelCount) ch")
        } catch {
            // Honest fallback: audio_ready stays 0, guest
            // SDL_OpenAudioDevice fails, cellAudio paces silently.
            stopAudio()
            store(Off.audioReady, 0)
            audioRunning = false
            log?("host bridge audio failed: \(error.localizedDescription) "
                 + "(guest will run silent)")
        }
    }

    private func stopAudio() {
        engine?.stop()
        if let engine, let sourceNode {
            engine.detach(sourceNode)
        }
        engine = nil
        sourceNode = nil
        audioRunning = false
    }

    // MARK: - Save data directories + runtime env
    //
    // Runtime path audit (ps3recomp):
    //   cellSaveData: $PS3_GAMEDATA_ROOT/dev_hdd0/home/00000001/
    //     savedata/<dirName>/ (ensure_dirs creates parents; without
    //     the env it defaults to ./gamedata/... -- cwd, unwritable
    //     on iOS, so saves would silently fail).
    //   /dev_hdd0/game/<id>: $PS3_HDD0_ROOT/game/<id> in ppu_fs,
    //     sys_fs and cellGame alike.
    //   /dev_hdd1 (cache): $PS3_HDD1_ROOT/...; /dev_bdvd: cellFs
    //     uses $PS3_VFS_ROOT, ppu_fs uses ppu_vfs_root (entry sets
    //     it to the same data root).
    // Root detection mirrors the guest entry: Documents/game,
    // Documents/data, or Documents itself, whichever holds
    // PS3_GAME/USRDIR/EBOOT.elf. The entry should eventually own
    // this (it knows the root authoritatively); setting it here
    // keeps one candidate working without an entry change, and the
    // values agree because both mirror the same search order.
    @discardableResult
    static func prepareEnvironmentAndDirectories(
        log: ((String) -> Void)? = nil
    ) -> URL? {
        let fm = FileManager.default
        guard let docs = fm.urls(for: .documentDirectory,
                                 in: .userDomainMask).first else {
            return nil
        }
        let candidates = [docs.appendingPathComponent("game"),
                          docs.appendingPathComponent("data"),
                          docs]
        let root = candidates.first {
            fm.fileExists(atPath: $0.appendingPathComponent(
                "PS3_GAME/USRDIR/EBOOT.elf").path)
        } ?? candidates[0]

        for sub in ["dev_hdd0/home/00000001/savedata",
                    "dev_hdd0/game",
                    "dev_hdd1",
                    "savedata"] {
            try? fm.createDirectory(
                at: root.appendingPathComponent(sub),
                withIntermediateDirectories: true)
        }
        setenv("PS3_GAMEDATA_ROOT", root.path, 1)
        setenv("PS3_HDD0_ROOT",
               root.appendingPathComponent("dev_hdd0").path, 1)
        setenv("PS3_HDD1_ROOT",
               root.appendingPathComponent("dev_hdd1").path, 1)
        setenv("PS3_VFS_ROOT", root.path, 1)
        log?("save data: \(root.path)/dev_hdd0/home/00000001/savedata")
        return root
    }
}

// MARK: - Touch HUD overlay
//
// Always-present virtual pad (slot 0 merges with any physical
// controller): left/right joysticks, face diamond, L1/L2/R1/R2,
// d-pad, Start/Select. L3/R3 are physical-controller only for now.
// Buttons use minimumDistance-0 drag gestures so multi-touch
// (stick + button) works; state lands in HostBridge.touch*.

struct TouchHUDView: View {
    enum TriggerSide { case left, right }
    @ObservedObject var bridge: HostBridge

    var body: some View {
        GeometryReader { geo in
            ZStack {
                // Shoulders + start/select along the top.
                HStack(alignment: .top) {
                    VStack(spacing: 8) {
                        hudButton("L2", .a, trigger: .left)
                        hudButton("L1", .leftShoulder)
                    }
                    Spacer()
                    VStack(spacing: 8) {
                        hudButton("SELECT", .back, small: true)
                        hudButton("START", .start, small: true)
                    }
                    Spacer()
                    VStack(spacing: 8) {
                        hudButton("R2", .a, trigger: .right)
                        hudButton("R1", .rightShoulder)
                    }
                }
                .padding(.horizontal, 16)
                .frame(maxHeight: .infinity, alignment: .top)

                // D-pad above the left stick.
                VStack(spacing: 4) {
                    hudButton("▲", .dpadUp, small: true)
                    HStack(spacing: 4) {
                        hudButton("◀", .dpadLeft, small: true)
                        hudButton("▶", .dpadRight, small: true)
                    }
                    hudButton("▼", .dpadDown, small: true)
                }
                .position(x: 84, y: geo.size.height - 300)

                JoystickView(label: "L") { x, y in
                    bridge.touchLeftStick = (x, y)
                }
                .position(x: 96, y: geo.size.height - 120)

                JoystickView(label: "R", diameter: 96) { x, y in
                    bridge.touchRightStick = (x, y)
                }
                .position(x: geo.size.width - 216,
                          y: geo.size.height - 104)

                // Face diamond, positional: △ top, ○ right,
                // × bottom, □ left.
                ZStack {
                    hudButton("△", .y).offset(y: -56)
                    hudButton("○", .b).offset(x: 56)
                    hudButton("×", .a).offset(y: 56)
                    hudButton("□", .x).offset(x: -56)
                }
                .position(x: geo.size.width - 96,
                          y: geo.size.height - 150)
            }
        }
        .allowsHitTesting(true)
    }

    /// `trigger` buttons (L2/R2) drive the analog trigger instead
    /// of a button bit; cellPad derives L2/R2 buttons from the
    /// trigger axis threshold, exactly like a physical pad.
    private func hudButton(
        _ label: String, _ button: HostBridge.Btn,
        small: Bool = false,
        trigger: TriggerSide? = nil
    ) -> some View {
        HUDButton(label: label, small: small) { pressed in
            if let trigger {
                if trigger == .left {
                    bridge.touchTriggers.l = pressed ? 1 : 0
                } else {
                    bridge.touchTriggers.r = pressed ? 1 : 0
                }
            } else if pressed {
                bridge.touchButtons |= button.mask
            } else {
                bridge.touchButtons &= ~button.mask
            }
        }
    }
}

private struct HUDButton: View {
    let label: String
    var small = false
    let onPress: (Bool) -> Void
    @State private var pressed = false

    var body: some View {
        Text(label)
            .font(.system(size: small ? 13 : 17, weight: .bold,
                          design: .rounded))
            .foregroundStyle(pressed ? .black : .white)
            .frame(width: small ? 52 : 60, height: small ? 40 : 60)
            .background(pressed ? Color.white.opacity(0.85)
                                : Color.white.opacity(0.14),
                        in: RoundedRectangle(cornerRadius: 14,
                                             style: .continuous))
            .overlay {
                RoundedRectangle(cornerRadius: 14, style: .continuous)
                    .stroke(.white.opacity(0.25), lineWidth: 1)
            }
            .contentShape(Rectangle())
            .gesture(
                DragGesture(minimumDistance: 0)
                    .onChanged { _ in
                        if !pressed {
                            pressed = true
                            onPress(true)
                            UIImpactFeedbackGenerator(style: .light)
                                .impactOccurred()
                        }
                    }
                    .onEnded { _ in
                        pressed = false
                        onPress(false)
                    }
            )
            .accessibilityLabel("\(label) button")
    }
}

private struct JoystickView: View {
    let label: String
    var diameter: CGFloat = 128
    let onChange: (Float, Float) -> Void // x right+, y up+, -1...1
    @State private var knob: CGSize = .zero

    var body: some View {
        ZStack {
            Circle()
                .fill(Color.white.opacity(0.08))
                .overlay { Circle().stroke(.white.opacity(0.25)) }
            Text(label)
                .font(.caption.weight(.bold))
                .foregroundStyle(.white.opacity(0.5))
            Circle()
                .fill(Color.white.opacity(0.28))
                .frame(width: diameter * 0.44, height: diameter * 0.44)
                .offset(knob)
        }
        .frame(width: diameter, height: diameter)
        .contentShape(Circle())
        .gesture(
            DragGesture(minimumDistance: 0)
                .onChanged { value in
                    let radius = diameter / 2
                    var dx = value.translation.width
                    var dy = value.translation.height
                    let len = hypot(dx, dy)
                    if len > radius {
                        dx *= radius / len
                        dy *= radius / len
                    }
                    knob = CGSize(width: dx, height: dy)
                    onChange(Float(dx / radius), Float(-dy / radius))
                }
                .onEnded { _ in
                    knob = .zero
                    onChange(0, 0)
                }
        )
        .accessibilityLabel("\(label) joystick")
    }
}
