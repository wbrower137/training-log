import SwiftUI

@main
struct CardioApp: App {
    @StateObject private var settings: AppSettings
    @StateObject private var monitor: HeartRateMonitor
    @StateObject private var recorder: Recorder
    @StateObject private var uploader: Uploader

    init() {
        let store = RecordingStore()
        let rec = Recorder(store: store)
        let mon = HeartRateMonitor()
        // Wired here, not in a view: when iOS relaunches the app in the background for Bluetooth
        // during a recording, no view appears, but samples still have to reach the recorder.
        mon.onMeasurement = { [weak rec] m, t in rec?.add(m, at: t) }
        _settings = StateObject(wrappedValue: AppSettings())
        _monitor = StateObject(wrappedValue: mon)
        _recorder = StateObject(wrappedValue: rec)
        _uploader = StateObject(wrappedValue: Uploader(store: store))
    }

    var body: some Scene {
        WindowGroup {
            ContentView()
                .environmentObject(settings)
                .environmentObject(monitor)
                .environmentObject(recorder)
                .environmentObject(uploader)
        }
    }
}
