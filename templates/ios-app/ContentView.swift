import SwiftUI
import UIKit

/// nxnative-style launcher: black, landscape. Left column is the
/// game (icon, name, version, Play pill, data instruction, control
/// toggle, log/reset actions); right column is the "Game & Graphics"
/// grouped list wired to the persisted SettingsStore. PLAY swaps the
/// whole screen for the fullscreen game view — the launcher is
/// hidden, not shrunk into a card. Portrait (rotation refused or
/// iPad split view) falls back to the same two columns stacked in
/// one scroll view.
struct ContentView: View {
    @StateObject private var guest = GuestLoader()
    @StateObject private var settingsStore = SettingsStore()
    @StateObject private var gameInfo = GameInfoLoader()
    @State private var showingGame = false
    @State private var confirmingReset = false
    @State private var didLogLaunch = false
    @Environment(\.scenePhase) private var scenePhase

    /// Grouped-list row fill (#1c1c1e) and secondary value grey,
    /// matching the reference launcher.
    private let rowBackground = Color(
        red: 28.0 / 255.0, green: 28.0 / 255.0, blue: 30.0 / 255.0)
    private let valueGrey = Color(
        red: 142.0 / 255.0, green: 142.0 / 255.0, blue: 147.0 / 255.0)

    var body: some View {
        ZStack {
            Color.black.ignoresSafeArea()
            if showingGame {
                gameView
            } else {
                launcherView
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
                appendLog("PS3Native launcher opened")
            }
            requestLandscape()
            gameInfo.refresh()
        }
        .onChange(of: showingGame) { _, showing in
            if showing {
                PerfStats.shared.start(guest: guest)
            } else {
                PerfStats.shared.stop()
            }
            // Both directions want landscape: fullscreen game, and
            // the two-column launcher it returns to.
            requestLandscape()
        }
        .onChange(of: scenePhase) { _, phase in
            // Pick up game data copied in via Files while we were
            // backgrounded; no manual rescan button needed.
            if phase == .active {
                gameInfo.refresh()
            }
        }
        .confirmationDialog(
            "Reset settings?",
            isPresented: $confirmingReset,
            titleVisibility: .visible
        ) {
            Button("Reset Settings", role: .destructive) {
                settingsStore.reset()
                appendLog("Settings reset to defaults")
            }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("Back to defaults: 720p (1x), Touch control, "
                 + "sharpness 0%, anisotropic filtering 1x, "
                 + "Original colors. Game files and saves are "
                 + "not touched.")
        }
    }

    // MARK: - Launcher layout

    private var launcherView: some View {
        GeometryReader { geo in
            if geo.size.width > geo.size.height {
                // Landscape: game left, settings right, each column
                // scrolls on its own if the phone is short.
                HStack(alignment: .top, spacing: 28) {
                    ScrollView(showsIndicators: false) {
                        leftColumn
                    }
                    .frame(width: min(340, max(260, geo.size.width * 0.36)))
                    ScrollView(showsIndicators: false) {
                        rightColumn
                    }
                    .frame(maxWidth: .infinity)
                }
                .padding(.horizontal, 24)
                .padding(.vertical, 16)
            } else {
                // Portrait fallback: same columns, stacked.
                ScrollView {
                    VStack(spacing: 28) {
                        leftColumn
                        rightColumn
                    }
                    .padding(.horizontal, 20)
                    .padding(.vertical, 24)
                }
            }
        }
    }

    // MARK: Left column — the game

    private var leftColumn: some View {
        VStack(alignment: .center, spacing: 12) {
            gameIconButton
            Text(gameInfo.info.displayTitle)
                .font(.title2.weight(.semibold))
                .foregroundStyle(.white)
                .multilineTextAlignment(.center)
                .lineLimit(2)
            Text(gameInfo.info.versionText)
                .font(.subheadline)
                .foregroundStyle(valueGrey)

            playButton
                .padding(.top, 4)

            Text("Copy game data to Files \u{2192} On My iPhone "
                 + "\u{2192} PS3Native \u{2192} game/PS3_GAME")
                .font(.footnote)
                .foregroundStyle(valueGrey)
                .multilineTextAlignment(.center)
                .frame(maxWidth: 320)

            controlToggleButton
            logActionRow

            if guest.status != .running, guest.status != .notLoaded {
                // Load failure / guest exit stays visible here; the
                // running case is covered by the in-game overlay.
                Text(guest.statusText)
                    .font(.footnote)
                    .foregroundStyle(valueGrey)
                    .multilineTextAlignment(.center)
                    .frame(maxWidth: 320)
            }
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 8)
    }

    private var gameIconButton: some View {
        Button {
            gameInfo.refresh()
        } label: {
            Group {
                if let icon = gameInfo.info.icon {
                    Image(uiImage: icon)
                        .resizable()
                        .aspectRatio(contentMode: .fill)
                } else {
                    ZStack {
                        rowBackground
                        Image(systemName: "gamecontroller.fill")
                            .font(.largeTitle)
                            .foregroundStyle(valueGrey)
                    }
                }
            }
            .frame(width: 112, height: 112)
            .clipShape(RoundedRectangle(cornerRadius: 24,
                                        style: .continuous))
            .overlay {
                RoundedRectangle(cornerRadius: 24, style: .continuous)
                    .stroke(.white.opacity(0.12), lineWidth: 1)
            }
        }
        .buttonStyle(.plain)
        .accessibilityLabel(gameInfo.info.icon == nil
            ? "No game icon found. Double tap to rescan game data"
            : "Game icon. Double tap to rescan game data")
    }

    private var playButton: some View {
        Button(action: play) {
            Label(guest.status == .running ? "Resume" : "Play",
                  systemImage: "play.fill")
                .font(.headline.weight(.bold))
                .foregroundStyle(.black)
                .frame(width: 220)
                .frame(minHeight: 52)
                .background(Color.white, in: Capsule())
                .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(guest.status == .running
            ? "Resume game" : "Play game")
    }

    private var controlToggleButton: some View {
        Button {
            settingsStore.settings.controlMode =
                settingsStore.settings.controlMode == .touch
                ? .controller : .touch
        } label: {
            HStack(spacing: 6) {
                Text("Control: \(settingsStore.settings.controlMode.label)")
                    .font(.subheadline.weight(.medium))
                    .foregroundStyle(.white)
                Image(systemName: "chevron.up.chevron.down")
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(valueGrey)
            }
            .padding(.horizontal, 18)
            .frame(minHeight: 44)
            .background(rowBackground, in: Capsule())
            .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(
            "Control: \(settingsStore.settings.controlMode.label)")
        .accessibilityHint("Double tap to switch control mode")
    }

    private var logActionRow: some View {
        HStack(spacing: 22) {
            // Share the persistent file itself (shell + guest
            // output, survives crashes), not a UI copy.
            ShareLink(item: PersistentLog.shared.logURL) {
                Text("Share Log")
                    .frame(minHeight: 44)
                    .contentShape(Rectangle())
            }
            Button {
                PersistentLog.shared.clear()
                appendLog("Log cleared")
            } label: {
                Text("Clear Log")
                    .frame(minHeight: 44)
                    .contentShape(Rectangle())
            }
            Button {
                confirmingReset = true
            } label: {
                Text("Reset")
                    .frame(minHeight: 44)
                    .contentShape(Rectangle())
            }
        }
        .font(.subheadline.weight(.medium))
        .foregroundStyle(.white)
        .buttonStyle(.plain)
    }

    // MARK: Right column — Game & Graphics

    private var rightColumn: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Game & Graphics")
                .font(.headline.weight(.semibold))
                .foregroundStyle(.white)

            VStack(spacing: 0) {
                pickerRow(
                    title: "Internal Resolution",
                    selection: $settingsStore.settings.internalResolution,
                    options: InternalResolution.allCases) { $0.label }
                separator
                pickerRow(
                    title: "Upscaling",
                    selection: $settingsStore.settings.upscaling,
                    options: UpscalingMode.allCases) { $0.label }
                separator
                toggleRow(
                    title: "Anti-Aliasing (FXAA)",
                    isOn: $settingsStore.settings.fxaa)
                separator
                sharpnessRow
                separator
                pickerRow(
                    title: "Anisotropic Filtering",
                    selection: $settingsStore.settings.anisotropicFiltering,
                    options: LauncherSettings.anisotropicOptions) {
                        LauncherSettings.anisotropicLabel($0)
                    }
                separator
                pickerRow(
                    title: "Color Profile",
                    selection: $settingsStore.settings.colorProfile,
                    options: ColorProfile.allCases) { $0.label }
                separator
                toggleRow(
                    title: "HD Textures",
                    isOn: $settingsStore.settings.hdTextures)
                separator
                toggleRow(
                    title: "Performance Overlay",
                    isOn: $settingsStore.settings.showPerfOverlay)
            }
            .background(rowBackground,
                        in: RoundedRectangle(cornerRadius: 12,
                                             style: .continuous))
            .clipShape(RoundedRectangle(cornerRadius: 12,
                                        style: .continuous))

            Text("Overlay shows FPS, CPU % (of one core) and GPU "
                 + "present time in ms. iOS exposes no GPU "
                 + "utilization counter, so GPU ms is the measured "
                 + "Metal blit time, not silicon load.")
                .font(.footnote)
                .foregroundStyle(valueGrey)

            if let error = settingsStore.configWriteError {
                Label("Could not write settings file: \(error)",
                      systemImage: "exclamationmark.triangle.fill")
                    .font(.footnote.weight(.semibold))
                    .foregroundStyle(.red)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.vertical, 8)
    }

    private var separator: some View {
        Rectangle()
            .fill(Color.white.opacity(0.12))
            .frame(height: 1)
            .padding(.leading, 16)
    }

    private func rowChrome<Trailing: View>(
        title: String,
        @ViewBuilder trailing: () -> Trailing
    ) -> some View {
        HStack(spacing: 8) {
            Text(title)
                .font(.body)
                .foregroundStyle(.white)
                .lineLimit(1)
                .minimumScaleFactor(0.85)
            Spacer(minLength: 8)
            trailing()
        }
        .padding(.horizontal, 16)
        .frame(minHeight: 52)
        .contentShape(Rectangle())
    }

    /// Value + up/down chevron; tapping opens a checkmarked menu.
    /// Every change persists instantly via the store's didSet.
    private func pickerRow<Value: Hashable>(
        title: String,
        selection: Binding<Value>,
        options: [Value],
        label: @escaping (Value) -> String
    ) -> some View {
        Menu {
            Picker(title, selection: selection) {
                ForEach(options, id: \.self) { option in
                    Text(label(option)).tag(option)
                }
            }
        } label: {
            rowChrome(title: title) {
                Text(label(selection.wrappedValue))
                    .font(.body)
                    .foregroundStyle(valueGrey)
                Image(systemName: "chevron.up.chevron.down")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(valueGrey)
            }
        }
        .buttonStyle(.plain)
        .accessibilityLabel(title)
        .accessibilityValue(label(selection.wrappedValue))
    }

    private func toggleRow(
        title: String, isOn: Binding<Bool>
    ) -> some View {
        // labelsHidden hides the duplicate visual label only; the
        // Toggle keeps `title` as its VoiceOver label + switch trait.
        rowChrome(title: title) {
            Toggle(title, isOn: isOn)
                .labelsHidden()
                .tint(.green)
        }
    }

    private var sharpnessRow: some View {
        rowChrome(title: "Sharpness (CAS)") {
            Slider(
                value: Binding(
                    get: { Double(settingsStore.settings.sharpnessCAS) },
                    set: {
                        settingsStore.settings.sharpnessCAS =
                            min(100, max(0, Int($0.rounded())))
                    }),
                in: 0...100, step: 1)
                .tint(.white)
                .frame(minWidth: 90, maxWidth: 150)
                .accessibilityLabel("Sharpness (CAS)")
                .accessibilityValue(
                    "\(settingsStore.settings.sharpnessCAS) percent")
            Text("\(settingsStore.settings.sharpnessCAS)%")
                .font(.body.monospacedDigit())
                .foregroundStyle(valueGrey)
                .frame(width: 48, alignment: .trailing)
        }
    }

    // MARK: - Fullscreen game

    private var gameView: some View {
        ZStack {
            // True fullscreen: fills the screen edge to edge, the
            // launcher is gone (branch swap above), no card/padding.
            GameScreenView(guest: guest)
                .ignoresSafeArea()

            if guest.status == .running,
               settingsStore.settings.controlMode == .touch {
                // HUD stays inside the safe area (notch/home
                // indicator); only the game frame is edge-to-edge.
                TouchHUDView(bridge: guest.bridge,
                             accent: gameInfo.info.accentColor)
            }

            // FPS/CPU/GPU pill alone top centre (HUD A spread:
            // shoulders in corners, SELECT/START bottom centre).
            if guest.status == .running,
               settingsStore.settings.showPerfOverlay {
                VStack {
                    PerfOverlayView()
                        .padding(.top, 8)
                    Spacer()
                }
            }

            // Exit/settings, top corner, above the HUD. Returning
            // to the launcher does NOT stop the guest: it keeps
            // running and Play becomes Resume.
            // Gear below the right shoulder pills, clear of the
            // stats pill and the face diamond.
            VStack {
                HStack {
                    Spacer()
                    Button {
                        showingGame = false
                        if guest.status == .running {
                            appendLog("Returned to launcher; "
                                      + "guest keeps running")
                        }
                    } label: {
                        Image(systemName: "gearshape.fill")
                            .font(.system(size: 19, weight: .semibold))
                            .foregroundStyle(.white)
                            .frame(width: 44, height: 44)
                            .background {
                                Circle().fill(Color.white.opacity(0.10))
                                Circle().stroke(
                                    LinearGradient(
                                        colors: [.white.opacity(0.55),
                                                 .white.opacity(0.12)],
                                        startPoint: .top,
                                        endPoint: .bottom),
                                    lineWidth: 1)
                            }
                            .shadow(color: .black.opacity(0.35),
                                    radius: 6, y: 2)
                            .contentShape(Circle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel(
                        "Back to launcher, game keeps running")
                }
                Spacer()
            }
            .padding(.top, 62)
            .padding(.trailing, 18)

            // Async failure/exit while fullscreen: entry return and
            // the state poll land after PLAY already swapped to the
            // game view, so without this the user is left on a
            // black screen with HUD hidden and no explanation.
            if guest.status != .running {
                VStack(spacing: 14) {
                    Image(systemName: "exclamationmark.triangle.fill")
                        .font(.title)
                        .foregroundStyle(.yellow)
                    Text(guest.statusText)
                        .font(.headline)
                        .foregroundStyle(.white)
                        .multilineTextAlignment(.center)
                    if !guest.logLines.isEmpty {
                        Text(guest.logLines.suffix(3)
                            .joined(separator: "\n"))
                            .font(.footnote.monospaced())
                            .foregroundStyle(.white.opacity(0.75))
                            .multilineTextAlignment(.center)
                            .lineLimit(6)
                    }
                    Button {
                        showingGame = false
                    } label: {
                        Text("Back to Launcher")
                            .font(.headline.weight(.bold))
                            .foregroundStyle(.black)
                            .padding(.horizontal, 22)
                            .frame(minHeight: 48)
                            .background(Color.white, in: Capsule())
                    }
                    .buttonStyle(.plain)
                }
                .padding(24)
                .frame(maxWidth: 560)
                .background(Color.black.opacity(0.82),
                            in: RoundedRectangle(cornerRadius: 20,
                                                 style: .continuous))
                .padding(20)
            }

            // Small boot-status pill, bottom centre, clear of the
            // sticks. GuestLoader publishes bootStatusText while
            // the guest boots/runs.
            if !guest.bootStatusText.isEmpty {
                VStack {
                    Spacer()
                    Text(guest.bootStatusText)
                        .font(.footnote.weight(.semibold))
                        .foregroundStyle(.white)
                        .lineLimit(1)
                        .padding(.horizontal, 12)
                        .frame(minHeight: 28)
                        .background(Color.black.opacity(0.55),
                                    in: Capsule())
                        .padding(.bottom, 58)
                }
                .allowsHitTesting(false)
            }
        }
    }

    // MARK: - Actions

    private func play() {
        requestLandscape()
        if guest.status == .running {
            // Already booted: Resume only re-enters fullscreen,
            // never calls the guest entry a second time.
            showingGame = true
            return
        }
        // Config file must be current before the guest entry reads it.
        settingsStore.persist()
        appendLog("Settings: \(settingsStore.settings.summary)")
        if let error = settingsStore.configWriteError {
            appendLog("Settings file write failed: \(error)")
        }
        guest.play()
        // Load failure stays on the launcher with the error shown;
        // only a running guest takes over the screen.
        if guest.status == .running {
            showingGame = true
        }
    }

    /// Ask for landscape on open / PLAY / return. iOS 16+ geometry
    /// update; older systems get the legacy orientation poke. If
    /// the system refuses (rotation lock, split view), the portrait
    /// stacked layout above is the fallback — never a broken screen.
    private func requestLandscape() {
        guard let scene = UIApplication.shared.connectedScenes
            .compactMap({ $0 as? UIWindowScene }).first else {
            return
        }
        if #available(iOS 16.0, *) {
            scene.requestGeometryUpdate(
                .iOS(interfaceOrientations: .landscape)) { error in
                PersistentLog.shared.append(
                    "Landscape request failed: "
                    + error.localizedDescription)
            }
            scene.keyWindow?.rootViewController?
                .setNeedsUpdateOfSupportedInterfaceOrientations()
        } else {
            UIDevice.current.setValue(
                UIInterfaceOrientation.landscapeRight.rawValue,
                forKey: "orientation")
            UIViewController.attemptRotationToDeviceOrientation()
        }
    }

    private func appendLog(_ line: String) {
        PersistentLog.shared.append(line)
    }
}
