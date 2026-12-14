import Foundation

/// The recording in progress. Samples arrive from the monitor about once a second, including
/// with the phone locked (the app declares background Bluetooth). Every 30 samples it saves to
/// "In progress.json", so a crash or iOS closing the app loses at most half a minute; on the next
/// launch the recording picks up where it was.
final class Recorder: ObservableObject {
    @Published private(set) var isRecording = false
    @Published private(set) var startedAt: Date?
    @Published private(set) var sampleCount = 0
    @Published private(set) var zoneSeconds: [Double] = Array(repeating: 0, count: 6)   // index 0: no contact or no max HR
    @Published var needsName: Recording?    // stopped; waiting for "what was it?"

    let store: RecordingStore
    private var rec: Recording?
    private var lastAt: Date?
    private var lastZone = 0

    init(store: RecordingStore) {
        self.store = store
        restore()
    }

    func start(device: String?, maxHR: Int?) {
        let now = Date()
        rec = Recording(id: UUID().uuidString.lowercased(), startedAt: now, endedAt: nil, localDate: Self.day(now),
                        activity: nil, device: device, note: nil, maxHr: maxHR, samples: [])
        zoneSeconds = Array(repeating: 0, count: 6)
        sampleCount = 0
        lastAt = nil
        lastZone = 0
        startedAt = now
        isRecording = true
        if let r = rec { store.saveCurrent(r) }
    }

    func add(_ m: HRMeasurement, at date: Date) {
        guard isRecording, let started = rec?.startedAt else { return }
        let t = max(0, Int(date.timeIntervalSince(started) * 1000))
        if let last = rec?.samples.last, t <= last.t { return }
        if let prev = lastAt {
            zoneSeconds[lastZone] += min(date.timeIntervalSince(prev), 5)   // a gap counts 5 s at most, as on forge
        }
        rec?.samples.append(Sample(t: t, bpm: m.bpm, rr: m.rrMs, contact: m.contact))
        lastAt = date
        lastZone = m.contact == false ? 0 : Zones.zone(bpm: m.bpm, maxHR: rec?.maxHr ?? 0)
        sampleCount = rec?.samples.count ?? 0
        if sampleCount % 30 == 0, let r = rec { store.saveCurrent(r) }
    }

    func stop() {
        guard var r = rec else { return }
        r.endedAt = Date()
        store.saveCurrent(r)
        rec = nil
        isRecording = false
        needsName = r
    }

    func save(_ r: Recording, activity: String, note: String?) {
        var done = r
        done.activity = activity
        done.note = note
        store.finish(done)
        needsName = nil
        startedAt = nil
    }

    func discard() {
        store.clearCurrent()
        rec = nil
        needsName = nil
        isRecording = false
        startedAt = nil
    }

    private func restore() {
        guard let r = store.loadCurrent() else { return }
        if r.endedAt != nil {
            needsName = r
            return
        }
        rec = r
        isRecording = true
        startedAt = r.startedAt
        sampleCount = r.samples.count
        var z = Array(repeating: 0.0, count: 6)
        for (i, s) in r.samples.enumerated() where i + 1 < r.samples.count {
            let zone = s.contact == false ? 0 : Zones.zone(bpm: s.bpm, maxHR: r.maxHr ?? 0)
            z[zone] += min(Double(r.samples[i + 1].t - s.t) / 1000, 5)
        }
        zoneSeconds = z
        if let last = r.samples.last {
            lastAt = r.startedAt.addingTimeInterval(Double(last.t) / 1000)
            lastZone = last.contact == false ? 0 : Zones.zone(bpm: last.bpm, maxHR: r.maxHr ?? 0)
        }
    }

    static func day(_ d: Date) -> String {
        let f = DateFormatter()
        f.calendar = Calendar(identifier: .gregorian)
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = .current
        f.dateFormat = "yyyy-MM-dd"
        return f.string(from: d)
    }
}
