import Foundation

/// One Heart Rate Measurement notification (Bluetooth Heart Rate Service 1.0, characteristic 0x2A37).
struct HRMeasurement: Equatable {
    var bpm: Int
    var contact: Bool?      // nil when the strap doesn't report skin contact
    var energyKJ: Int?
    var rrMs: [Double]      // beat-to-beat intervals in milliseconds, often one or two per notification
}

enum HRParser {
    /// Byte 0 is flags: bit 0 heart rate is 16-bit; bits 1-2 skin contact (bit 2 means supported,
    /// bit 1 means detected); bit 3 energy expended present; bit 4 RR intervals present, in 1/1024 s.
    /// The same decoding as experiments/hr-probe/hr_probe.py.
    static func parse(_ data: Data) -> HRMeasurement? {
        let b = [UInt8](data)
        guard b.count >= 2 else { return nil }
        let flags = b[0]
        var i: Int
        let bpm: Int
        if flags & 0x01 != 0 {
            guard b.count >= 3 else { return nil }
            bpm = Int(b[1]) | (Int(b[2]) << 8)
            i = 3
        } else {
            bpm = Int(b[1])
            i = 2
        }
        let contact: Bool? = (flags & 0x04 != 0) ? (flags & 0x02 != 0) : nil
        var energy: Int? = nil
        if flags & 0x08 != 0 {
            guard b.count >= i + 2 else { return nil }
            energy = Int(b[i]) | (Int(b[i + 1]) << 8)
            i += 2
        }
        var rr: [Double] = []
        if flags & 0x10 != 0 {
            while i + 1 < b.count {
                let ticks = Int(b[i]) | (Int(b[i + 1]) << 8)
                rr.append((Double(ticks) * 1000.0 / 1024.0 * 10).rounded() / 10)
                i += 2
            }
        }
        return HRMeasurement(bpm: bpm, contact: contact, energyKJ: energy, rrMs: rr)
    }
}

/// Peloton's five heart rate zones as fractions of max heart rate. forge/hr.py and the gym log use the same edges.
enum Zones {
    static let tops: [Double] = [0.65, 0.75, 0.85, 0.95]   // upper edges of zones 1-4

    /// 1-5, or 0 when max heart rate isn't set.
    static func zone(bpm: Int, maxHR: Int) -> Int {
        guard maxHR > 0 else { return 0 }
        let f = Double(bpm) / Double(maxHR)
        for (i, top) in tops.enumerated() where f < top {
            return i + 1
        }
        return 5
    }

    /// The lowest bpm in each of zones 2-5.
    static func lowerBounds(maxHR: Int) -> [Int] {
        tops.map { Int(($0 * Double(maxHR)).rounded(.up)) }
    }
}
