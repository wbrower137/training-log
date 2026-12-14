import XCTest
@testable import Cardio

final class HeartRateTests: XCTestCase {
    func testParsesARealM7Notification() throws {
        // flags 0x16: 8-bit rate, skin contact detected, RR present. From the hr-probe run.
        let m = try XCTUnwrap(HRParser.parse(Data([0x16, 0x45, 0x6c, 0x03])))
        XCTAssertEqual(m.bpm, 69)
        XCTAssertEqual(m.contact, true)
        XCTAssertEqual(m.rrMs, [855.5])
    }

    func testBufferedIntervalsInOnePacket() throws {
        let m = try XCTUnwrap(HRParser.parse(Data([0x16, 0x44, 0x84, 0x03, 0x6c, 0x03, 0x78, 0x03, 0x82, 0x03, 0x69, 0x03])))
        XCTAssertEqual(m.bpm, 68)
        XCTAssertEqual(m.rrMs, [878.9, 855.5, 867.2, 877.0, 852.5])
    }

    func testSixteenBitRateEnergyAndNoContact() throws {
        let m = try XCTUnwrap(HRParser.parse(Data([0x0D, 0x2C, 0x01, 0x10, 0x00])))
        XCTAssertEqual(m.bpm, 300)
        XCTAssertEqual(m.contact, false)
        XCTAssertEqual(m.energyKJ, 16)
        XCTAssertEqual(m.rrMs, [])
    }

    func testShortPacketsAreRejected() {
        XCTAssertNil(HRParser.parse(Data([0x16])))
        XCTAssertNil(HRParser.parse(Data([0x01, 0x2C])))
    }

    func testZonesMatchForge() {
        let z = [100, 109, 110, 125, 126, 142, 143, 159, 160].map { Zones.zone(bpm: $0, maxHR: 168) }
        XCTAssertEqual(z, [1, 1, 2, 2, 3, 3, 4, 4, 5])
        XCTAssertEqual(Zones.lowerBounds(maxHR: 168), [110, 126, 143, 160])
        XCTAssertEqual(Zones.zone(bpm: 120, maxHR: 0), 0)
    }

    func testSamplesEncodeCompactlyAndRoundTrip() throws {
        let s = Sample(t: 1000, bpm: 69, rr: [855.5], contact: true)
        let data = try JSONEncoder().encode(s)
        XCTAssertEqual(String(data: data, encoding: .utf8), "[1000,69,[855.5],1]")
        XCTAssertEqual(try JSONDecoder().decode(Sample.self, from: data), s)
        let unknown = try JSONDecoder().decode(Sample.self, from: Data("[2000,70,[],null]".utf8))
        XCTAssertNil(unknown.contact)
    }
}
