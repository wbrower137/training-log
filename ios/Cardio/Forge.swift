import Foundation

/// The app's settings, kept on the phone. Max heart rate follows the gym log's setting
/// (More › Settings) whenever forge is reachable.
final class AppSettings: ObservableObject {
    @Published var forgeURL: String { didSet { UserDefaults.standard.set(forgeURL, forKey: "forgeURL") } }
    @Published var maxHR: Int { didSet { UserDefaults.standard.set(maxHR, forKey: "maxHR") } }
    @Published var activities: [String] { didSet { UserDefaults.standard.set(activities, forKey: "activities") } }

    init() {
        let d = UserDefaults.standard
        forgeURL = d.string(forKey: "forgeURL") ?? ""
        maxHR = d.integer(forKey: "maxHR")
        activities = d.stringArray(forKey: "activities") ?? []
    }

    var configured: Bool { base != nil && (100...230).contains(maxHR) }

    var base: URL? {
        let s = forgeURL.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let u = URL(string: s), u.scheme == "https" || u.scheme == "http", u.host != nil else { return nil }
        return u
    }

    /// Most recent first, no duplicates.
    func remember(_ activity: String) {
        var a = activities.filter { $0.caseInsensitiveCompare(activity) != .orderedSame }
        a.insert(activity, at: 0)
        activities = Array(a.prefix(20))
    }

    /// Max HR from the gym log's setting, and activity names used on other phones or before a reinstall.
    func syncFromForge() {
        guard let base = base else { return }
        getJSON(base.appendingPathComponent("api/settings/maxhr")) { json in
            if let obj = json as? [String: Any], let v = obj["value"] as? Int, (100...230).contains(v) {
                self.maxHR = v
            }
        }
        getJSON(base.appendingPathComponent("api/hr/activities")) { json in
            guard let names = json as? [String] else { return }
            var merged = self.activities
            for n in names where !merged.contains(where: { $0.caseInsensitiveCompare(n) == .orderedSame }) {
                merged.append(n)
            }
            if merged != self.activities { self.activities = Array(merged.prefix(20)) }
        }
    }

    private func getJSON(_ url: URL, _ done: @escaping (Any) -> Void) {
        var req = URLRequest(url: url)
        req.timeoutInterval = 10
        req.cachePolicy = .reloadIgnoringLocalCacheData
        URLSession.shared.dataTask(with: req) { data, resp, _ in
            guard (resp as? HTTPURLResponse)?.statusCode == 200, let data = data,
                  let json = try? JSONSerialization.jsonObject(with: data) else { return }
            DispatchQueue.main.async { done(json) }
        }.resume()
    }
}

/// Sends finished recordings to forge (PUT /api/hr/sessions/ID), oldest first. A recording that
/// doesn't make it stays in "Waiting to upload" and goes on the next try: when the app comes to the
/// front, after each save, or from "Upload now". Uploaded files move to "Uploaded" and stay on the phone.
final class Uploader: ObservableObject {
    @Published private(set) var waiting = 0
    @Published private(set) var status = ""
    private var busy = false
    let store: RecordingStore

    init(store: RecordingStore) {
        self.store = store
        waiting = store.waiting().count
    }

    func run(base: URL?) {
        waiting = store.waiting().count
        guard !busy, waiting > 0 else { return }
        guard let base = base else {
            status = "Set forge’s address in Settings to upload"
            return
        }
        busy = true
        status = "Uploading…"
        upload(store.waiting(), base: base, sent: 0)
    }

    private func upload(_ files: [URL], base: URL, sent: Int) {
        guard let file = files.first else {
            finish(sent > 0 ? "Uploaded \(sent) to forge ✓" : "")
            return
        }
        let rest = Array(files.dropFirst())
        guard let data = try? Data(contentsOf: file),
              let r = try? RecordingStore.decoder.decode(Recording.self, from: data) else {
            upload(rest, base: base, sent: sent)
            return
        }
        var req = URLRequest(url: base.appendingPathComponent("api/hr/sessions/\(r.id)"))
        req.httpMethod = "PUT"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = data
        req.timeoutInterval = 60
        URLSession.shared.dataTask(with: req) { body, resp, err in
            DispatchQueue.main.async {
                let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
                if code == 200 {
                    self.store.markSent(file)
                    self.waiting = self.store.waiting().count
                    self.upload(rest, base: base, sent: sent + 1)
                } else if let err = err {
                    self.finish("Not uploaded yet (\(err.localizedDescription)). It will try again.")
                } else {
                    let msg = body.flatMap { String(data: $0, encoding: .utf8) } ?? ""
                    self.finish("Forge refused a recording (HTTP \(code)): \(msg.prefix(160))")
                }
            }
        }.resume()
    }

    private func finish(_ message: String) {
        busy = false
        status = message
        waiting = store.waiting().count
    }
}
