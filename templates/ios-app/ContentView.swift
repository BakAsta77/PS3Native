import GameController
import SwiftUI
import UIKit

@_silgen_name("psnative_synthetic_proof_status")
private func psnativeSyntheticProofStatus() -> Int32

struct ContentView: View {
    @StateObject private var audio = AudioProof()
    @StateObject private var guest = GuestLoader()
    @StateObject private var settingsStore = SettingsStore()
    @StateObject private var gameInfo = GameInfoLoader()
    @State private var showingSettings = false
    @State private var proofStatus: Int32?
    @State private var controllerName = "No controller detected"
    @State private var pressedButton = "None"
    @State private var logLines: [String] = ["PS3Native Phase 0 shell launched"]
    @State private var didLogLaunch = false

    private let background = Color(red: 0.035, green: 0.045, blue: 0.06)
    private let panel = Color(red: 0.075, green: 0.09, blue: 0.115)
    private let accent = Color(red: 0.88, green: 0.06, blue: 0.16)
    private let amber = Color(red: 0.98, green: 0.72, blue: 0.18)

    var body: some View {
        ZStack {
            background.ignoresSafeArea()

            ScrollView {
                VStack(alignment: .leading, spacing: 20) {
                    header
                    playPanel
                    if guest.hasGameScreen {
                        GameScreenView(guest: guest)
                    }
                    logPanel
                    // Secondary/dev diagnostics below the fold.
                    proofPanel
                    metalPanel
                    inputPanel
                    devicePanel
                }
                .frame(maxWidth: 920)
                .padding(.horizontal, 20)
                .padding(.vertical, 24)
                .frame(maxWidth: .infinity)
            }
            // Above the launcher scroll view so touches land on
            // the pad, not the panels underneath.
            if guest.status == .running,
               settingsStore.settings.controlMode == .touch {
                TouchHUDView(bridge: guest.bridge)
                    .ignoresSafeArea()
            }
        }
        .preferredColorScheme(.dark)
        .onAppear {
            if !didLogLaunch {
                didLogLaunch = true
                // Creates Documents/ps3native.log (rotating a >5 MB
                // log from a previous/crashed session to .old) so
                // the file exists in Files even before PLAY.
                PersistentLog.shared.startSession()
                PersistentLog.shared.append(
                    "PS3Native Phase 0 shell launched")
            }
            refreshController()
            gameInfo.refresh()
        }
        .sheet(isPresented: $showingSettings) {
            SettingsView(store: settingsStore)
        }
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("PHASE 0 FOUNDATION")
                .font(.caption.weight(.bold))
                .tracking(2.4)
                .foregroundStyle(amber)

            Text("PS3NATIVE")
                .font(.system(size: 54, weight: .black, design: .rounded))
                .italic()
                .foregroundStyle(.white)

            Text("One shared PS3 engine. A library that grows game by game.")
                .font(.title3.weight(.medium))
                .foregroundStyle(.white.opacity(0.78))

            HStack(spacing: 8) {
                statusPill("NO JIT", systemImage: "bolt.slash.fill")
                statusPill("ARM64", systemImage: "cpu")
                statusPill("METAL", systemImage: "triangle.fill")
            }
            .padding(.top, 4)
        }
        .accessibilityElement(children: .combine)
    }

    private var proofPanel: some View {
        panelView(title: "Synthetic Cell proof", systemImage: "memorychip") {
            Text("Runs native PPU-style arithmetic, a 16 KB SPU local-store DMA copy, mailbox transfer, and big-endian guest-memory checks.")
                .foregroundStyle(.white.opacity(0.76))

            HStack(spacing: 12) {
                Button(action: runProof) {
                    Label("RUN PROOF", systemImage: "play.fill")
                        .font(.headline.weight(.black))
                        .frame(maxWidth: .infinity, minHeight: 52)
                }
                .buttonStyle(.borderedProminent)
                .tint(accent)

                Button(action: audio.playTone) {
                    Label(audio.isPlaying ? "PLAYING" : "AUDIO", systemImage: "speaker.wave.2.fill")
                        .font(.headline.weight(.bold))
                        .frame(maxWidth: .infinity, minHeight: 52)
                }
                .buttonStyle(.bordered)
                .tint(.white)
            }

            if let proofStatus {
                Label(
                    proofStatus == 0 ? "Synthetic PPU/SPU proof passed" : "Proof failed with status \(proofStatus)",
                    systemImage: proofStatus == 0 ? "checkmark.circle.fill" : "xmark.octagon.fill"
                )
                .font(.headline)
                .foregroundStyle(proofStatus == 0 ? .green : .red)
            }

            if let error = audio.lastError {
                Text("Audio error: \(error)")
                    .font(.footnote)
                    .foregroundStyle(.red)
            }
        }
    }

    /// Cinematic hero: the game's own ICON0/PIC1 art + PARAM.SFO
    /// title from the data folder (generic fallback, no game name
    /// hardcoded), one huge PLAY, control-mode selector, Settings.
    private var playPanel: some View {
        VStack(alignment: .leading, spacing: 16) {
            gameIdentity

            Button(action: play) {
                Label("PLAY", systemImage: "play.fill")
                    .font(.system(size: 34, weight: .black, design: .rounded))
                    .frame(maxWidth: .infinity, minHeight: 84)
            }
            .buttonStyle(.borderedProminent)
            .tint(accent)
            .accessibilityLabel("Play game")

            ViewThatFits(in: .horizontal) {
                HStack(spacing: 12) { controlRow }
                VStack(spacing: 12) { controlRow }
            }

            if settingsStore.settings.controlMode == .controller,
               controllerName == "No controller detected" {
                Label("No controller detected — pair one, or switch back to Touch.",
                      systemImage: "exclamationmark.triangle.fill")
                    .font(.footnote.weight(.semibold))
                    .foregroundStyle(amber)
            }

            Text(guest.statusText)
                .font(.headline)
                .foregroundStyle(.white.opacity(0.85))
            if !gameInfo.info.hasGameData {
                Text("Game files: Files \u{2192} On My iPhone \u{2192} PS3Native \u{2192} game/PS3_GAME (data/ or PS3_GAME at root also work).")
                    .font(.footnote)
                    .foregroundStyle(.white.opacity(0.68))
            }
        }
        .padding(20)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background { heroBackdrop }
        .glassPanel(cornerRadius: 28)
        .clipShape(RoundedRectangle(cornerRadius: 28, style: .continuous))
    }

    private var heroBackdrop: some View {
        ZStack {
            panel
            if let hero = gameInfo.info.heroImage {
                Image(uiImage: hero)
                    .resizable()
                    .aspectRatio(contentMode: .fill)
                // Scrim keeps PLAY/labels legible over bright art.
                LinearGradient(
                    colors: [.black.opacity(0.45), .black.opacity(0.78)],
                    startPoint: .top, endPoint: .bottom)
            } else {
                RadialGradient(
                    colors: [accent.opacity(0.32), .clear],
                    center: .topTrailing, startRadius: 20, endRadius: 460)
            }
        }
    }

    private var gameIdentity: some View {
        ViewThatFits(in: .horizontal) {
            HStack(alignment: .center, spacing: 16) {
                gameIcon
                gameTitleBlock
                Spacer(minLength: 0)
                rescanButton
            }
            VStack(alignment: .leading, spacing: 12) {
                HStack(spacing: 16) {
                    gameIcon
                    Spacer(minLength: 0)
                    rescanButton
                }
                gameTitleBlock
            }
        }
    }

    private var gameTitleBlock: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(gameInfo.info.displayTitle)
                .font(.system(size: 30, weight: .black, design: .rounded))
                .italic()
                .foregroundStyle(.white)
                .lineLimit(2)
                .minimumScaleFactor(0.7)
            HStack(spacing: 8) {
                if let titleID = gameInfo.info.titleID {
                    statusPill(titleID, systemImage: "number")
                }
                if let source = gameInfo.info.sourceDescription {
                    statusPill(source, systemImage: "folder.fill")
                }
            }
        }
    }

    private var rescanButton: some View {
        Button {
            gameInfo.refresh()
            appendLog(gameInfo.info.hasGameData
                ? "Game data: \(gameInfo.info.displayTitle)"
                : "Game data: none found in game/, data/ or PS3_GAME")
        } label: {
            Image(systemName: "arrow.clockwise")
                .font(.headline.weight(.bold))
                .frame(width: 44, height: 44)
        }
        .buttonStyle(.bordered)
        .tint(.white)
        .accessibilityLabel("Rescan game data folder")
    }

    @ViewBuilder
    private var gameIcon: some View {
        if let icon = gameInfo.info.icon {
            Image(uiImage: icon)
                .resizable()
                .aspectRatio(contentMode: .fill)
                .frame(width: 128, height: 72)
                .clipShape(RoundedRectangle(cornerRadius: 12,
                                            style: .continuous))
                .overlay {
                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                        .stroke(LauncherTheme.rimGradient, lineWidth: 1)
                }
                .accessibilityLabel("Game icon")
        } else {
            ZStack {
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .fill(Color.white.opacity(0.08))
                Image(systemName: "gamecontroller.fill")
                    .font(.largeTitle)
                    .foregroundStyle(.white.opacity(0.55))
            }
            .frame(width: 128, height: 72)
            .overlay {
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .stroke(LauncherTheme.rimGradient, lineWidth: 1)
            }
            .accessibilityLabel("No game icon found")
        }
    }

    @ViewBuilder
    private var controlRow: some View {
            GlassSegmented(
                options: ControlMode.allCases,
                selection: $settingsStore.settings.controlMode) { $0.label }
            Button {
                showingSettings = true
            } label: {
                Label("Settings", systemImage: "gearshape.fill")
                    .font(.headline.weight(.bold))
                    .padding(.horizontal, 16)
                    .frame(minHeight: 52)
            }
            .buttonStyle(.bordered)
            .tint(.white)
            .accessibilityLabel("Open settings")
    }

    private func play() {
        // Config file must be current before the guest entry reads it.
        settingsStore.persist()
        appendLog("Settings: \(settingsStore.settings.summary)")
        if let error = settingsStore.configWriteError {
            appendLog("Settings file write failed: \(error)")
        }
        guest.play()
        syncGuestLog()
    }

    private func syncGuestLog() {
        // Guest lines were already persisted by GuestLoader; mirror
        // into the UI only, or the file would get every line twice.
        for line in guest.logLines.suffix(4) where logLines.last != line {
            appendLog(line, persist: false)
        }
    }

    private var metalPanel: some View {
        panelView(title: "Metal proof", systemImage: "display") {
            MetalProofView()
                .frame(height: 260)
                .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
                .accessibilityLabel("Animated Metal triangle proof")

            Text("If the triangle is smooth, the iOS Metal surface and frame loop are alive.")
                .font(.footnote)
                .foregroundStyle(.white.opacity(0.68))
        }
    }

    private var inputPanel: some View {
        panelView(title: "Input proof", systemImage: "gamecontroller.fill") {
            HStack {
                Label(controllerName, systemImage: "gamecontroller")
                    .foregroundStyle(.white.opacity(0.82))
                Spacer()
                Button("Refresh", action: refreshController)
                    .frame(minHeight: 44)
            }

            HStack(spacing: 12) {
                touchButton("△", name: "Triangle")
                touchButton("○", name: "Circle")
                touchButton("×", name: "Cross")
                touchButton("□", name: "Square")
            }

            Text("Last touch button: \(pressedButton)")
                .font(.footnote.monospaced())
                .foregroundStyle(.white.opacity(0.68))
        }
    }

    private var devicePanel: some View {
        panelView(title: "Device", systemImage: "iphone") {
            infoRow("Physical memory", value: ByteCountFormatter.string(
                fromByteCount: Int64(ProcessInfo.processInfo.physicalMemory),
                countStyle: .memory
            ))
            infoRow("Thermal state", value: thermalStateName)
            infoRow("Engine ABI", value: "1")
            infoRow("Game profiles", value: "0 supported yet")
        }
    }

    private var logPanel: some View {
        panelView(title: "Foundation log", systemImage: "doc.text") {
            Text(logLines.joined(separator: "\n"))
                .font(.footnote.monospaced())
                .foregroundStyle(.white.opacity(0.76))
                .frame(maxWidth: .infinity, alignment: .leading)
                .textSelection(.enabled)

            HStack(spacing: 12) {
                // Share the persistent file itself (shell + guest
                // output, survives crashes), not just the UI tail.
                ShareLink(item: PersistentLog.shared.logURL) {
                    Label("Share Log", systemImage: "square.and.arrow.up")
                        .font(.headline.weight(.bold))
                        .frame(maxWidth: .infinity, minHeight: 44)
                }
                .buttonStyle(.bordered)
                .tint(.white)

                Button(role: .destructive) {
                    PersistentLog.shared.clear()
                    logLines = []
                    appendLog("Log cleared")
                } label: {
                    Label("Clear Log", systemImage: "trash")
                        .font(.headline.weight(.bold))
                        .frame(maxWidth: .infinity, minHeight: 44)
                }
                .buttonStyle(.bordered)
                .tint(.red)
            }
        }
    }

    private func panelView<Content: View>(
        title: String,
        systemImage: String,
        @ViewBuilder content: () -> Content
    ) -> some View {
        VStack(alignment: .leading, spacing: 16) {
            Label(title, systemImage: systemImage)
                .font(.headline.weight(.bold))
                .foregroundStyle(.white)
            content()
        }
        .padding(20)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(panel, in: RoundedRectangle(cornerRadius: 20, style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: 20, style: .continuous)
                .stroke(.white.opacity(0.09), lineWidth: 1)
        }
    }

    private func statusPill(_ title: String, systemImage: String) -> some View {
        Label(title, systemImage: systemImage)
            .font(.caption.weight(.bold))
            .padding(.horizontal, 12)
            .frame(minHeight: 44)
            .background(.white.opacity(0.09), in: Capsule())
            .foregroundStyle(.white)
    }

    private func touchButton(_ symbol: String, name: String) -> some View {
        Text(symbol)
            .font(.title2.weight(.bold))
            .foregroundStyle(pressedButton == name ? .black : .white)
            .frame(maxWidth: .infinity, minHeight: 64)
            .background(
                pressedButton == name ? amber : Color.white.opacity(0.09),
                in: RoundedRectangle(cornerRadius: 16, style: .continuous)
            )
            .contentShape(Rectangle())
            .gesture(
                DragGesture(minimumDistance: 0)
                    .onChanged { _ in
                        if pressedButton != name {
                            pressedButton = name
                            UIImpactFeedbackGenerator(style: .light).impactOccurred()
                            appendLog("Touch button pressed: \(name)")
                        }
                    }
                    .onEnded { _ in
                        if pressedButton == name { pressedButton = "None" }
                    }
            )
            .accessibilityLabel("\(name) touch button")
    }

    private func infoRow(_ title: String, value: String) -> some View {
        HStack {
            Text(title).foregroundStyle(.white.opacity(0.68))
            Spacer()
            Text(value).fontWeight(.semibold).foregroundStyle(.white)
        }
        .frame(minHeight: 32)
    }

    private var thermalStateName: String {
        switch ProcessInfo.processInfo.thermalState {
        case .nominal: return "Nominal"
        case .fair: return "Fair"
        case .serious: return "Serious"
        case .critical: return "Critical"
        @unknown default: return "Unknown"
        }
    }

    private func runProof() {
        let status = psnativeSyntheticProofStatus()
        proofStatus = status
        appendLog("Synthetic proof status: \(status)")
        UINotificationFeedbackGenerator().notificationOccurred(status == 0 ? .success : .error)
    }

    private func refreshController() {
        controllerName = GCController.controllers().first?.vendorName ?? "No controller detected"
        appendLog("Controller check: \(controllerName)")
    }

    private func appendLog(_ line: String, persist: Bool = true) {
        if persist {
            PersistentLog.shared.append(line)
        }
        logLines.append(line)
        if logLines.count > 40 {
            logLines.removeFirst(logLines.count - 40)
        }
    }
}
