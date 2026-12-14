import CoreBluetooth
import SwiftUI

func zoneColor(_ z: Int) -> Color {
    switch z {
    case 1: return .gray
    case 2: return .blue
    case 3: return .green
    case 4: return .orange
    case 5: return .red
    default: return .primary
    }
}

func hms(_ seconds: TimeInterval) -> String {
    let s = max(0, Int(seconds))
    return s >= 3600 ? String(format: "%ld:%02ld:%02ld", s / 3600, (s % 3600) / 60, s % 60)
                     : String(format: "%ld:%02ld", s / 60, s % 60)
}

struct ContentView: View {
    @EnvironmentObject var settings: AppSettings
    @EnvironmentObject var monitor: HeartRateMonitor
    @EnvironmentObject var recorder: Recorder
    @EnvironmentObject var uploader: Uploader
    @Environment(\.scenePhase) private var scenePhase
    @State private var now = Date()
    @State private var confirmStop = false
    @State private var showSettings = false
    @State private var showMonitors = false
    private let tick = Timer.publish(every: 1, on: .main, in: .common).autoconnect()

    private var live: Bool {
        guard let seen = monitor.lastSeen else { return false }
        return now.timeIntervalSince(seen) < 5
    }

    var body: some View {
        NavigationStack {
            VStack(spacing: 20) {
                monitorRow
                Spacer(minLength: 0)
                heartRate
                if recorder.isRecording {
                    Text(hms(now.timeIntervalSince(recorder.startedAt ?? now)))
                        .font(.system(size: 44, weight: .semibold, design: .rounded))
                        .monospacedDigit()
                    zoneBars
                }
                Spacer(minLength: 0)
                mainButton
                uploadRow
            }
            .padding()
            .navigationTitle("Cardio")
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button { showSettings = true } label: { Image(systemName: "gearshape") }
                        .accessibilityLabel("Settings")
                }
            }
            .onReceive(tick) { now = $0 }
            .confirmationDialog("Stop recording?", isPresented: $confirmStop, titleVisibility: .visible) {
                Button("Stop and save") { recorder.stop() }
                Button("Keep recording", role: .cancel) {}
            }
            .sheet(item: $recorder.needsName) { r in
                NameSheet(recording: r)
            }
            .sheet(isPresented: $showSettings) {
                SettingsView()
            }
            .sheet(isPresented: $showMonitors, onDismiss: { monitor.stopScan() }) {
                MonitorsView()
            }
            .onAppear {
                if !settings.configured { showSettings = true }
                settings.syncFromForge()
                uploader.run(base: settings.base)
            }
            .onChange(of: scenePhase) { _, phase in
                if phase == .active {
                    settings.syncFromForge()
                    uploader.run(base: settings.base)
                }
            }
        }
    }

    private var monitorRow: some View {
        HStack(spacing: 12) {
            Image(systemName: live ? "heart.fill" : "heart")
                .font(.title2)
                .foregroundStyle(live ? Color.red : Color.secondary)
            VStack(alignment: .leading, spacing: 2) {
                Text(monitor.deviceName ?? "No monitor yet").font(.headline)
                Text(monitor.status + (monitor.battery.map { " · battery \($0)%" } ?? ""))
                    .font(.subheadline)
                    .foregroundStyle(.secondary)
            }
            Spacer()
            Button("Change") {
                monitor.scan()
                showMonitors = true
            }
            .disabled(recorder.isRecording)
        }
    }

    private var heartRate: some View {
        let z = monitor.bpm.map { Zones.zone(bpm: $0, maxHR: settings.maxHR) } ?? 0
        return VStack(spacing: 4) {
            Text(live ? (monitor.bpm.map { "\($0)" } ?? "—") : "—")
                .font(.system(size: 104, weight: .bold, design: .rounded))
                .monospacedDigit()
                .foregroundStyle(live ? zoneColor(z) : Color.secondary)
            Text(live && z > 0 ? "Zone \(z)" : "bpm")
                .font(.title3)
                .foregroundStyle(.secondary)
        }
    }

    private var zoneBars: some View {
        let total = max(recorder.zoneSeconds.reduce(0, +), 1)
        return VStack(spacing: 8) {
            ForEach(1...5, id: \.self) { z in
                HStack(spacing: 10) {
                    Text("Z\(z)").font(.subheadline.bold()).frame(width: 30, alignment: .leading)
                    GeometryReader { g in
                        ZStack(alignment: .leading) {
                            Capsule().fill(Color.secondary.opacity(0.15))
                            Capsule().fill(zoneColor(z))
                                .frame(width: g.size.width * CGFloat(recorder.zoneSeconds[z] / total))
                        }
                    }
                    .frame(height: 10)
                    Text(hms(recorder.zoneSeconds[z]))
                        .font(.subheadline)
                        .monospacedDigit()
                        .frame(width: 70, alignment: .trailing)
                }
            }
        }
    }

    @ViewBuilder private var mainButton: some View {
        if recorder.isRecording {
            Button { confirmStop = true } label: {
                Text("Stop").font(.title2.bold()).frame(maxWidth: .infinity, minHeight: 56)
            }
            .buttonStyle(.borderedProminent)
            .tint(.red)
        } else {
            VStack(spacing: 6) {
                Button {
                    recorder.start(device: monitor.deviceName,
                                   maxHR: (100...230).contains(settings.maxHR) ? settings.maxHR : nil)
                } label: {
                    Text("Start").font(.title2.bold()).frame(maxWidth: .infinity, minHeight: 56)
                }
                .buttonStyle(.borderedProminent)
                .tint(.green)
                .disabled(!live)
                if !live {
                    Text("Start works once heart rate is coming in.")
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                }
            }
        }
    }

    private var uploadRow: some View {
        HStack {
            Text(uploader.waiting > 0 ? "\(uploader.waiting) waiting to upload"
                 : (uploader.status.isEmpty ? "All recordings are on forge" : uploader.status))
            Spacer()
            if uploader.waiting > 0 {
                Button("Upload now") { uploader.run(base: settings.base) }
            }
        }
        .font(.footnote)
        .foregroundStyle(.secondary)
    }
}

/// After Stop: what was it? Picks from earlier names, or a new one.
struct NameSheet: View {
    @EnvironmentObject var settings: AppSettings
    @EnvironmentObject var recorder: Recorder
    @EnvironmentObject var uploader: Uploader
    let recording: Recording
    @State private var custom = ""
    @State private var note = ""
    @State private var confirmDiscard = false

    private var summary: String {
        var parts = [hms(recording.duration), "\(recording.samples.count) readings"]
        if let avg = recording.averageBPM { parts.append("avg \(avg) bpm") }
        return parts.joined(separator: " · ")
    }

    private var typed: String { custom.trimmingCharacters(in: .whitespacesAndNewlines) }

    var body: some View {
        NavigationStack {
            Form {
                Section { Text(summary) }
                if !settings.activities.isEmpty {
                    Section("What was it?") {
                        ForEach(settings.activities, id: \.self) { a in
                            Button(a) { save(a) }
                        }
                    }
                }
                Section(settings.activities.isEmpty ? "What was it?" : "Something else") {
                    TextField("Yard work, a walk…", text: $custom)
                        .textInputAutocapitalization(.sentences)
                        .submitLabel(.done)
                        .onSubmit { save(typed) }
                    Button("Save") { save(typed) }.disabled(typed.isEmpty)
                }
                Section("Note (optional)") {
                    TextField("", text: $note, axis: .vertical)
                }
                Section {
                    Button("Discard this recording", role: .destructive) { confirmDiscard = true }
                }
            }
            .navigationTitle("Save recording")
            .confirmationDialog("Discard this recording? It can’t be undone.", isPresented: $confirmDiscard,
                                titleVisibility: .visible) {
                Button("Discard", role: .destructive) { recorder.discard() }
            }
        }
        .interactiveDismissDisabled()
    }

    private func save(_ activity: String) {
        guard !activity.isEmpty else { return }
        let name = String(activity.prefix(60))
        settings.remember(name)
        let n = note.trimmingCharacters(in: .whitespacesAndNewlines)
        recorder.save(recording, activity: name, note: n.isEmpty ? nil : n)
        uploader.run(base: settings.base)
    }
}

struct SettingsView: View {
    @EnvironmentObject var settings: AppSettings
    @Environment(\.dismiss) private var dismiss
    @State private var url = ""
    @State private var maxText = ""

    private var zoneText: String {
        guard let m = Int(maxText), (100...230).contains(m) else {
            return "Sets your zones (Peloton’s five). When the gym log has a max heart rate (More › Settings), the app uses that one."
        }
        let b = Zones.lowerBounds(maxHR: m)
        return "Zone 2 is \(b[0])–\(b[1] - 1) bpm; zone 3 \(b[1])–\(b[2] - 1); zone 4 \(b[2])–\(b[3] - 1); zone 5 \(b[3]) and up. When the gym log has a max heart rate (More › Settings), the app uses that one."
    }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("https://forge.your-tailnet.ts.net", text: $url)
                        .keyboardType(.URL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                } header: {
                    Text("Forge")
                } footer: {
                    Text("Forge’s address on Tailscale. Recordings upload there; Tailscale has to be on for that.")
                }
                Section {
                    TextField("bpm", text: $maxText).keyboardType(.numberPad)
                } header: {
                    Text("Max heart rate")
                } footer: {
                    Text(zoneText)
                }
                Section {
                    Text("Every recording is also kept on this phone: Files › On My iPhone › Cardio › Recordings.")
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                }
            }
            .navigationTitle("Settings")
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") {
                        settings.forgeURL = url.trimmingCharacters(in: .whitespacesAndNewlines)
                        if let v = Int(maxText), (100...230).contains(v) { settings.maxHR = v }
                        settings.syncFromForge()
                        dismiss()
                    }
                }
            }
            .onAppear {
                url = settings.forgeURL
                maxText = settings.maxHR > 0 ? "\(settings.maxHR)" : ""
            }
        }
    }
}

struct MonitorsView: View {
    @EnvironmentObject var monitor: HeartRateMonitor
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            List {
                Section {
                    if monitor.found.isEmpty {
                        HStack(spacing: 10) {
                            ProgressView()
                            Text("Searching… wear the strap so it wakes up.")
                        }
                    }
                    ForEach(monitor.found, id: \.identifier) { p in
                        Button(p.name ?? "Unnamed monitor") {
                            monitor.choose(p)
                            dismiss()
                        }
                    }
                } footer: {
                    Text("A strap connected to another app or the Peloton usually stops showing up here; close that first.")
                }
            }
            .navigationTitle("Heart rate monitors")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
            }
        }
    }
}
