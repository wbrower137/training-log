import Foundation

/// One heart rate reading. Encoded as [t, bpm, [rr...], contact] to keep hours of samples small;
/// this is the shape forge's PUT /api/hr/sessions/ID expects (see forge/hr.py).
struct Sample: Codable, Equatable {
    var t: Int            // milliseconds since the recording started
    var bpm: Int
    var rr: [Double]
    var contact: Bool?

    init(t: Int, bpm: Int, rr: [Double], contact: Bool?) {
        self.t = t
        self.bpm = bpm
        self.rr = rr
        self.contact = contact
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.unkeyedContainer()
        try c.encode(t)
        try c.encode(bpm)
        try c.encode(rr)
        if let k = contact {
            try c.encode(k ? 1 : 0)
        } else {
            try c.encodeNil()
        }
    }

    init(from decoder: Decoder) throws {
        var c = try decoder.unkeyedContainer()
        t = try c.decode(Int.self)
        bpm = try c.decode(Int.self)
        if c.isAtEnd {
            rr = []
        } else {
            rr = try c.decode([Double].self)
        }
        if c.isAtEnd {
            contact = nil
        } else if try c.decodeNil() {
            contact = nil
        } else {
            contact = try c.decode(Int.self) == 1
        }
    }
}

struct Recording: Codable, Identifiable {
    var id: String
    var startedAt: Date
    var endedAt: Date?
    var localDate: String        // yyyy-MM-dd on the phone when it started
    var activity: String?
    var device: String?
    var note: String?
    var maxHr: Int?
    var samples: [Sample]

    var duration: TimeInterval { (endedAt ?? Date()).timeIntervalSince(startedAt) }
    var averageBPM: Int? { samples.isEmpty ? nil : samples.map(\.bpm).reduce(0, +) / samples.count }
}

/// Recordings live in the app's Documents folder, which the Files app shows under
/// On My iPhone › Cardio, so every recording can be copied off the phone by hand too.
final class RecordingStore {
    let root: URL
    var waitingDir: URL { root.appendingPathComponent("Waiting to upload", isDirectory: true) }
    var sentDir: URL { root.appendingPathComponent("Uploaded", isDirectory: true) }
    var currentURL: URL { root.appendingPathComponent("In progress.json") }

    static let encoder: JSONEncoder = {
        let e = JSONEncoder()
        e.dateEncodingStrategy = .iso8601
        return e
    }()
    static let decoder: JSONDecoder = {
        let d = JSONDecoder()
        d.dateDecodingStrategy = .iso8601
        return d
    }()

    init() {
        let docs = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
        root = docs.appendingPathComponent("Recordings", isDirectory: true)
        for dir in [root, waitingDir, sentDir] {
            try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        }
    }

    func saveCurrent(_ r: Recording) {
        guard let data = try? Self.encoder.encode(r) else { return }
        try? data.write(to: currentURL, options: .atomic)
    }

    func loadCurrent() -> Recording? {
        guard let data = try? Data(contentsOf: currentURL) else { return nil }
        return try? Self.decoder.decode(Recording.self, from: data)
    }

    func clearCurrent() {
        try? FileManager.default.removeItem(at: currentURL)
    }

    /// A finished, named recording: into the upload queue, out of "in progress".
    func finish(_ r: Recording) {
        guard let data = try? Self.encoder.encode(r) else { return }
        let bad = CharacterSet(charactersIn: "/\\:?*\"<>|")
        let name = (r.activity ?? "Recording").components(separatedBy: bad).joined(separator: "-")
        let url = waitingDir.appendingPathComponent("\(r.localDate) \(name) \(r.id.prefix(8)).json")
        if (try? data.write(to: url, options: .atomic)) != nil {
            clearCurrent()
        }
    }

    func waiting() -> [URL] {
        let files = (try? FileManager.default.contentsOfDirectory(at: waitingDir, includingPropertiesForKeys: nil)) ?? []
        return files.filter { $0.pathExtension == "json" }.sorted { $0.lastPathComponent < $1.lastPathComponent }
    }

    func markSent(_ url: URL) {
        let dest = sentDir.appendingPathComponent(url.lastPathComponent)
        try? FileManager.default.removeItem(at: dest)
        try? FileManager.default.moveItem(at: url, to: dest)
    }
}
