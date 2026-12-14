import CoreBluetooth
import Foundation

/// Finds a Bluetooth heart rate monitor (the standard Heart Rate service), remembers it, keeps it
/// connected, and passes on each measurement. Reconnects by itself when the strap drops out, and
/// iOS can relaunch the app for Bluetooth events (state restoration) during a long recording.
final class HeartRateMonitor: NSObject, ObservableObject {
    static let hrService = CBUUID(string: "180D")
    static let hrMeasurement = CBUUID(string: "2A37")
    static let batteryService = CBUUID(string: "180F")
    static let batteryLevel = CBUUID(string: "2A19")

    @Published private(set) var status = "Starting Bluetooth…"
    @Published private(set) var deviceName: String?
    @Published private(set) var battery: Int?
    @Published private(set) var bpm: Int?
    @Published private(set) var lastSeen: Date?
    @Published private(set) var found: [CBPeripheral] = []

    var onMeasurement: ((HRMeasurement, Date) -> Void)?

    private var central: CBCentralManager!
    private var peripheral: CBPeripheral?
    private let savedKey = "monitorID"

    override init() {
        super.init()
        central = CBCentralManager(delegate: self, queue: nil,
                                   options: [CBCentralManagerOptionRestoreIdentifierKey: "cardio-central"])
    }

    /// Look for monitors to choose from (the list in "Change").
    func scan() {
        guard central.state == .poweredOn else { return }
        found = []
        central.scanForPeripherals(withServices: [Self.hrService], options: nil)
        if peripheral == nil { status = "Searching for a heart rate monitor…" }
    }

    func stopScan() {
        if central.isScanning { central.stopScan() }
    }

    func choose(_ p: CBPeripheral) {
        stopScan()
        if let old = peripheral, old.identifier != p.identifier {
            peripheral = nil
            central.cancelPeripheralConnection(old)
        }
        UserDefaults.standard.set(p.identifier.uuidString, forKey: savedKey)
        attach(p)
        central.connect(p, options: nil)
        status = "Connecting…"
    }

    private func attach(_ p: CBPeripheral) {
        peripheral = p
        p.delegate = self
        deviceName = p.name
    }

    private func reconnect() {
        if let p = peripheral {
            if p.state == .connected {
                p.discoverServices([Self.hrService, Self.batteryService])
            } else if p.state != .connecting {
                central.connect(p, options: nil)
            }
            return
        }
        if let s = UserDefaults.standard.string(forKey: savedKey), let id = UUID(uuidString: s),
           let p = central.retrievePeripherals(withIdentifiers: [id]).first {
            attach(p)
            central.connect(p, options: nil)
            status = "Looking for \(p.name ?? "your monitor"); wear it to wake it"
            return
        }
        scan()
    }
}

extension HeartRateMonitor: CBCentralManagerDelegate {
    func centralManagerDidUpdateState(_ central: CBCentralManager) {
        switch central.state {
        case .poweredOn: reconnect()
        case .poweredOff: status = "Bluetooth is off"
        case .unauthorized: status = "Bluetooth isn’t allowed: Settings › Cardio › Bluetooth"
        case .unsupported: status = "This phone has no Bluetooth LE"
        default: status = "Waiting for Bluetooth…"
        }
    }

    func centralManager(_ central: CBCentralManager, willRestoreState dict: [String: Any]) {
        if let ps = dict[CBCentralManagerRestoredStatePeripheralsKey] as? [CBPeripheral], let p = ps.first {
            attach(p)
        }
    }

    func centralManager(_ central: CBCentralManager, didDiscover p: CBPeripheral,
                        advertisementData: [String: Any], rssi RSSI: NSNumber) {
        if !found.contains(where: { $0.identifier == p.identifier }) { found.append(p) }
        // First run: nothing remembered yet, so take the first strap found. "Change" picks another.
        if peripheral == nil && UserDefaults.standard.string(forKey: savedKey) == nil { choose(p) }
    }

    func centralManager(_ central: CBCentralManager, didConnect p: CBPeripheral) {
        status = "Connected"
        deviceName = p.name
        p.discoverServices([Self.hrService, Self.batteryService])
    }

    func centralManager(_ central: CBCentralManager, didFailToConnect p: CBPeripheral, error: Error?) {
        status = "Couldn’t connect; trying again"
        if p.identifier == peripheral?.identifier { central.connect(p, options: nil) }
    }

    func centralManager(_ central: CBCentralManager, didDisconnectPeripheral p: CBPeripheral, error: Error?) {
        bpm = nil
        guard p.identifier == peripheral?.identifier else { return }
        status = "Lost the monitor; reconnecting…"
        // A pending connection never times out: it completes whenever the strap is back in range.
        central.connect(p, options: nil)
    }
}

extension HeartRateMonitor: CBPeripheralDelegate {
    func peripheral(_ p: CBPeripheral, didDiscoverServices error: Error?) {
        for s in p.services ?? [] {
            if s.uuid == Self.hrService {
                p.discoverCharacteristics([Self.hrMeasurement], for: s)
            } else if s.uuid == Self.batteryService {
                p.discoverCharacteristics([Self.batteryLevel], for: s)
            }
        }
    }

    func peripheral(_ p: CBPeripheral, didDiscoverCharacteristicsFor s: CBService, error: Error?) {
        for c in s.characteristics ?? [] {
            if c.uuid == Self.hrMeasurement {
                p.setNotifyValue(true, for: c)
            } else if c.uuid == Self.batteryLevel {
                p.readValue(for: c)
                p.setNotifyValue(true, for: c)
            }
        }
    }

    func peripheral(_ p: CBPeripheral, didUpdateValueFor c: CBCharacteristic, error: Error?) {
        guard let data = c.value else { return }
        if c.uuid == Self.hrMeasurement, let m = HRParser.parse(data) {
            let now = Date()
            bpm = m.bpm
            lastSeen = now
            if status != "Connected" { status = "Connected" }
            onMeasurement?(m, now)
        } else if c.uuid == Self.batteryLevel, let b = data.first {
            battery = Int(b)
        }
    }
}
