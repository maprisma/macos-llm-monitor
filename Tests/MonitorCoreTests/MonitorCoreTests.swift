import Foundation
@testable import MonitorCore
import XCTest

final class MonitorCoreTests: XCTestCase {
    private let gib = 1_073_741_824.0

    func testLevelThresholds() {
        XCTAssertEqual(Level(fraction: 0), .green)
        XCTAssertEqual(Level(fraction: 0.499), .green)
        XCTAssertEqual(Level(fraction: 0.5), .yellow)
        XCTAssertEqual(Level(fraction: 0.749), .yellow)
        XCTAssertEqual(Level(fraction: 0.75), .orange)
        XCTAssertEqual(Level(fraction: 0.899), .orange)
        XCTAssertEqual(Level(fraction: 0.9), .red)
        XCTAssertEqual(Level(fraction: 1.0), .red)
    }

    func testFormats() {
        XCTAssertEqual(Format.gib(13.31 * gib), "13.3")
        XCTAssertEqual(Format.memory(512 * 1_048_576), "512 MiB")
        XCTAssertEqual(Format.memory(2 * gib), "2.0 GiB")
        XCTAssertEqual(Format.tokens(950), "950")
        XCTAssertEqual(Format.tokens(1500), "1.5k")
        XCTAssertEqual(Format.tokens(32768), "33k")
        XCTAssertEqual(Format.rate(42.26), "42.3")
        XCTAssertEqual(Format.rate(123.4), "123")
        XCTAssertEqual(Format.rate(nil), "—")
        XCTAssertEqual(Format.percent(37.6), "38%")
        XCTAssertEqual(Format.contextSize(8192), "8k")
    }

    func testLenientJSON() throws {
        let value = try XCTUnwrap(JSONValue.parse(#"{"a": 1, "b": true, "c": "x", "d": null, "e": [1, 2], "f": {"g": 2.5}}"#))
        XCTAssertEqual(value.num("a"), 1)
        XCTAssertNil(value.num("b"), "a boolean is not a number")
        XCTAssertEqual(value["b"].bool, true)
        XCTAssertNil(value["a"].bool, "a number is not a boolean")
        XCTAssertEqual(value.s("c"), "x")
        XCTAssertTrue(value["d"].isNull)
        XCTAssertTrue(value["missing"].isNull)
        XCTAssertEqual(value["e"].array.count, 2)
        XCTAssertEqual(value["f"].n("g"), 2.5)
        XCTAssertEqual(value["c"]["deeper"].n("x"), 0)
        XCTAssertNil(JSONValue.parse("not json"))
    }

    private func snapshot(_ json: String) throws -> JSONValue {
        try XCTUnwrap(JSONValue.parse(json))
    }

    func testStatusWhileIdle() throws {
        let summary = StatusSummary(try snapshot(#"{"active": false, "llm_vram": 0, "runtimes": []}"#))
        XCTAssertFalse(summary.active)
        XCTAssertNil(summary.text)
        XCTAssertNil(summary.level)
        XCTAssertEqual(summary.describe(noModel: "none"), "none")
    }

    func testStatusWithContext() throws {
        let summary = StatusSummary(try snapshot("""
        {"active": true, "busy": true, "llm_vram": \(12.4 * gib), "llm_spilled": 0,
         "primary": {"context": 8192, "context_used": 6553}, "gpu": {"gpu_limit": \(36 * gib)}}
        """))
        XCTAssertEqual(summary.text, "12.4G 80%")
        XCTAssertEqual(summary.level, .orange)
        XCTAssertTrue(summary.generating)
        XCTAssertFalse(summary.spilled)
    }

    func testStatusSpillAndMemoryColour() throws {
        let summary = StatusSummary(try snapshot("""
        {"active": true, "llm_vram": \(34 * gib), "llm_spilled": \(2 * gib),
         "primary": {"context": null}, "gpu": {"gpu_limit": \(36 * gib), "vram_total": \(48 * gib)}}
        """))
        XCTAssertEqual(summary.text, "34.0G!")
        XCTAssertTrue(summary.spilled)
        XCTAssertEqual(summary.level, .red, "34 of 36 GiB the GPU may use")
    }

    func testRuntimeStates() throws {
        XCTAssertEqual(Snapshot.runtimeState(try snapshot(#"{"running": false, "installed": false}"#)).key, "not installed")
        XCTAssertEqual(Snapshot.runtimeState(try snapshot(#"{"running": false, "installed": true}"#)).key, "stopped")
        XCTAssertEqual(Snapshot.runtimeState(try snapshot(#"{"running": true, "models": []}"#)).key, "running, no model")
        XCTAssertEqual(Snapshot.runtimeState(try snapshot(#"{"running": true, "models": [{"state": "sleeping"}]}"#)).key,
                       "model sleeping (GPU free)")
        XCTAssertEqual(Snapshot.runtimeState(try snapshot(#"{"running": true, "models": [{"state": "loaded"}]}"#)).key,
                       "1 model loaded")
        let two = Snapshot.runtimeState(try snapshot(#"{"running": true, "models": [{"state": "loaded"}, {"state": "loaded"}]}"#))
        XCTAssertEqual(two.key, "{0} models loaded")
        XCTAssertEqual(two.args, ["2"])
    }

    func testCatalogFormat() {
        XCTAssertEqual(Catalogs.format("{0} of {1} GiB", ["3.0", "48.0"]), "3.0 of 48.0 GiB")
        XCTAssertEqual(Catalogs.format("{1}{0}", ["{1}", "x"]), "x{1}")
        XCTAssertEqual(Catalogs.format("{2} {x}", ["a"]), "{2} {x}")
    }

    func testSystemLanguage() {
        XCTAssertEqual(Catalogs.systemLanguage(["de-DE", "en"]), "de")
        XCTAssertEqual(Catalogs.systemLanguage(["zh-Hans", "pt-BR"]), "pt")
        XCTAssertEqual(Catalogs.systemLanguage(["ja"]), "en")
        XCTAssertEqual(Catalogs.systemLanguage([]), "en")
    }

    /// The repository's catalogs load for all eight languages and translate the app's keys.
    func testRepositoryCatalogs() throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        let catalogs = Catalogs(directory: root.appendingPathComponent("translations"))
        XCTAssertEqual(catalogs.tables.count, 8)
        XCTAssertEqual(catalogs.lookup("Free Model Memory", language: "de"), "Modellspeicher freigeben")
        XCTAssertEqual(catalogs.lookup("No local model loaded", language: "fr"), catalogs.tables["fr"]?["No local model loaded"])
        XCTAssertEqual(catalogs.lookup("Open btop", language: "en"), "Open btop")
        XCTAssertEqual(catalogs.lookup("unknown key", language: "pl"), "unknown key")
    }
}
