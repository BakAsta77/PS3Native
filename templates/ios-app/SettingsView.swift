import SwiftUI

/// Shared launcher design tokens (cinematic Liquid Glass, dark).
/// Glass here is a solid translucent wash + specular rim (bright top,
/// faint counter-rim bottom) rather than a live blur material: it
/// reads as glass over the hero art without the scroll/ghosting cost
/// blur has shown on device in this launcher family. Deployment
/// target is iOS 17, so native `glassEffect` (iOS 26) is not used.
enum LauncherTheme {
    static let background = Color(red: 0.035, green: 0.045, blue: 0.06)
    static let accent = Color(red: 0.88, green: 0.06, blue: 0.16)
    static let amber = Color(red: 0.98, green: 0.72, blue: 0.18)
    static let glassWash = Color.white.opacity(0.08)
    static let glassWashRaised = Color.white.opacity(0.13)

    /// Specular rim: one light direction (top) across the screen.
    static var rimGradient: LinearGradient {
        LinearGradient(
            colors: [.white.opacity(0.38), .white.opacity(0.10),
                     .white.opacity(0.04)],
            startPoint: .top, endPoint: .bottom)
    }
}

struct GlassPanel: ViewModifier {
    var cornerRadius: CGFloat = 24

    func body(content: Content) -> some View {
        content
            .background(
                LauncherTheme.glassWash,
                in: RoundedRectangle(cornerRadius: cornerRadius,
                                     style: .continuous))
            .overlay {
                RoundedRectangle(cornerRadius: cornerRadius,
                                 style: .continuous)
                    .stroke(LauncherTheme.rimGradient, lineWidth: 1)
            }
            .shadow(color: .black.opacity(0.35), radius: 16, y: 8)
    }
}

extension View {
    func glassPanel(cornerRadius: CGFloat = 24) -> some View {
        modifier(GlassPanel(cornerRadius: cornerRadius))
    }
}

/// Segmented glass selector. Every segment is a >=44pt target with a
/// selected trait for VoiceOver; used for control mode, upscaling,
/// anisotropic filtering and color profile.
struct GlassSegmented<Value: Hashable>: View {
    let options: [Value]
    @Binding var selection: Value
    let label: (Value) -> String

    var body: some View {
        HStack(spacing: 4) {
            ForEach(options, id: \.self) { option in
                let selected = option == selection
                Button {
                    selection = option
                } label: {
                    Text(label(option))
                        .font(.subheadline.weight(selected ? .bold : .medium))
                        .foregroundStyle(selected ? .white : .white.opacity(0.72))
                        .frame(maxWidth: .infinity, minHeight: 44)
                        .background(
                            selected
                                ? LauncherTheme.accent
                                : Color.white.opacity(0.06),
                            in: RoundedRectangle(cornerRadius: 12,
                                                 style: .continuous))
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityAddTraits(selected ? [.isSelected] : [])
            }
        }
        .padding(4)
        .background(Color.black.opacity(0.28),
                    in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .stroke(LauncherTheme.rimGradient, lineWidth: 1)
        }
    }
}

/// Upstream-style launcher settings. Every change persists instantly
/// (UserDefaults + Documents/ps3native-settings.json via the store);
/// the guest reads the JSON at PLAY time and logs anything it cannot
/// apply yet, so this screen never claims an option is live in-game.
struct SettingsView: View {
    @ObservedObject var store: SettingsStore
    @Environment(\.dismiss) private var dismiss
    @State private var confirmingReset = false

    var body: some View {
        ZStack {
            LauncherTheme.background.ignoresSafeArea()
            // Warm glow behind the glass — the after-dark signature.
            RadialGradient(
                colors: [LauncherTheme.accent.opacity(0.28), .clear],
                center: .topTrailing, startRadius: 40, endRadius: 520)
                .ignoresSafeArea()

            ScrollView {
                VStack(alignment: .leading, spacing: 20) {
                    header
                    controlsSection
                    graphicsSection
                    resetSection
                    footnote
                }
                .frame(maxWidth: 720)
                .padding(.horizontal, 20)
                .padding(.vertical, 24)
                .frame(maxWidth: .infinity)
            }
        }
        .preferredColorScheme(.dark)
        .confirmationDialog(
            "Reset all settings?",
            isPresented: $confirmingReset,
            titleVisibility: .visible
        ) {
            Button("Reset Settings", role: .destructive) {
                store.reset()
            }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("Graphics and controls go back to defaults (720p 1×, touch). Game files and saves are not touched.")
        }
    }

    private var header: some View {
        HStack(alignment: .center, spacing: 12) {
            VStack(alignment: .leading, spacing: 4) {
                Text("SETTINGS")
                    .font(.caption.weight(.bold))
                    .tracking(2.4)
                    .foregroundStyle(LauncherTheme.amber)
                Text("Make it yours")
                    .font(.system(size: 34, weight: .black, design: .rounded))
                    .italic()
                    .foregroundStyle(.white)
            }
            Spacer()
            Button {
                dismiss()
            } label: {
                Label("Done", systemImage: "checkmark")
                    .font(.headline.weight(.bold))
                    .padding(.horizontal, 16)
                    .frame(minHeight: 44)
            }
            .buttonStyle(.borderedProminent)
            .tint(LauncherTheme.accent)
        }
    }

    // MARK: Sections

    private var controlsSection: some View {
        section(title: "Controls", systemImage: "gamecontroller.fill") {
            rowLabel("Input", detail: "Touch HUD or a paired controller.")
            GlassSegmented(
                options: ControlMode.allCases,
                selection: $store.settings.controlMode) { $0.label }
        }
    }

    private var graphicsSection: some View {
        section(title: "Graphics", systemImage: "display") {
            rowLabel("Internal Resolution",
                     detail: store.settings.internalResolution.detail)
            VStack(spacing: 8) {
                ForEach(InternalResolution.allCases, id: \.self) { res in
                    resolutionRow(res)
                }
            }

            divider
            rowLabel("Upscaling",
                     detail: "How the frame is scaled to your screen.")
            GlassSegmented(
                options: UpscalingMode.allCases,
                selection: $store.settings.upscaling) { $0.label }

            divider
            toggleRow(
                "FXAA",
                detail: "Fast anti-aliasing. Slightly softer edges.",
                isOn: $store.settings.fxaa)

            divider
            HStack(alignment: .firstTextBaseline) {
                rowLabel("Sharpness (CAS)",
                         detail: "Contrast adaptive sharpening.")
                Spacer()
                Text("\(store.settings.sharpnessCAS)%")
                    .font(.headline.monospacedDigit())
                    .foregroundStyle(LauncherTheme.amber)
            }
            Slider(
                value: Binding(
                    get: { Double(store.settings.sharpnessCAS) },
                    set: { store.settings.sharpnessCAS = Int($0.rounded()) }),
                in: 0...100, step: 1)
                .tint(LauncherTheme.accent)
                .frame(minHeight: 44)
                .accessibilityLabel("Sharpness")
                .accessibilityValue("\(store.settings.sharpnessCAS) percent")

            divider
            rowLabel("Anisotropic Filtering",
                     detail: "Texture sharpness at grazing angles.")
            GlassSegmented(
                options: LauncherSettings.anisotropicOptions,
                selection: $store.settings.anisotropicFiltering) {
                    $0 == 0 ? "Off" : "\($0)×"
                }

            divider
            rowLabel("Color Profile", detail: nil)
            GlassSegmented(
                options: ColorProfile.allCases,
                selection: $store.settings.colorProfile) { $0.label }

            divider
            toggleRow(
                "HD Textures",
                detail: "Use replacement textures from the data folder when present.",
                isOn: $store.settings.hdTextures)
        }
    }

    private var resetSection: some View {
        section(title: "Reset", systemImage: "arrow.counterclockwise") {
            Button(role: .destructive) {
                confirmingReset = true
            } label: {
                Label("Reset Settings to Defaults",
                      systemImage: "arrow.counterclockwise")
                    .font(.headline.weight(.bold))
                    .frame(maxWidth: .infinity, minHeight: 52)
            }
            .buttonStyle(.bordered)
            .tint(.red)
        }
    }

    private var footnote: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("Saved instantly to ps3native-settings.json in the app's Documents folder. Settings are handed to the game when you press PLAY; if an option isn't supported by the guest yet, the launcher log says so instead of pretending.")
                .font(.footnote)
                .foregroundStyle(.white.opacity(0.62))
            if let error = store.configWriteError {
                Label("Could not write settings file: \(error)",
                      systemImage: "exclamationmark.triangle.fill")
                    .font(.footnote.weight(.semibold))
                    .foregroundStyle(.red)
            }
        }
    }

    // MARK: Pieces

    private func section<Content: View>(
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
        .glassPanel()
    }

    private func rowLabel(_ title: String, detail: String?) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title)
                .font(.body.weight(.semibold))
                .foregroundStyle(.white)
            if let detail {
                Text(detail)
                    .font(.footnote)
                    .foregroundStyle(.white.opacity(0.62))
            }
        }
    }

    private var divider: some View {
        Rectangle()
            .fill(Color.white.opacity(0.08))
            .frame(height: 1)
    }

    private func resolutionRow(_ res: InternalResolution) -> some View {
        let selected = store.settings.internalResolution == res
        return Button {
            store.settings.internalResolution = res
        } label: {
            HStack(spacing: 12) {
                Image(systemName: selected
                      ? "checkmark.circle.fill" : "circle")
                    .font(.title3)
                    .foregroundStyle(selected
                                     ? LauncherTheme.amber
                                     : .white.opacity(0.4))
                Text(res.label)
                    .font(.body.weight(selected ? .bold : .medium))
                    .foregroundStyle(.white)
                Spacer()
                Text("\(res.width)×\(res.height)")
                    .font(.footnote.monospacedDigit())
                    .foregroundStyle(.white.opacity(0.55))
            }
            .padding(.horizontal, 14)
            .frame(maxWidth: .infinity, minHeight: 52)
            .background(
                selected
                    ? LauncherTheme.glassWashRaised
                    : Color.white.opacity(0.04),
                in: RoundedRectangle(cornerRadius: 14, style: .continuous))
            .overlay {
                RoundedRectangle(cornerRadius: 14, style: .continuous)
                    .stroke(selected
                            ? LauncherTheme.amber.opacity(0.55)
                            : Color.white.opacity(0.06),
                            lineWidth: 1)
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(selected ? [.isSelected] : [])
        .accessibilityLabel("Internal resolution \(res.label)")
    }

    private func toggleRow(
        _ title: String, detail: String, isOn: Binding<Bool>
    ) -> some View {
        Toggle(isOn: isOn) {
            rowLabel(title, detail: detail)
        }
        .tint(LauncherTheme.accent)
        .frame(minHeight: 44)
    }
}
