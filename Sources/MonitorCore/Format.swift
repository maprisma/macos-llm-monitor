import Foundation

/// Number formats shared with the COSMIC/KDE panels (src/main.rs).
public enum Format {
    public static let GiB = 1_073_741_824.0
    public static let MiB = 1_048_576.0
    /// Model memory out of fast memory worth a "!" in the menu bar and a warning.
    public static let spillShown = 268_435_456.0

    /// "12.4" (GiB, one decimal).
    public static func gib(_ bytes: Double) -> String {
        String(format: "%.1f", locale: Locale(identifier: "en_US_POSIX"), bytes / GiB)
    }

    /// "1.2 GiB" from one GiB on, else "512 MiB".
    public static func memory(_ bytes: Double) -> String {
        bytes >= GiB ? "\(gib(bytes)) GiB" : "\(Int((bytes / MiB).rounded())) MiB"
    }

    /// "37%", "—" when unknown.
    public static func percent(_ value: Double?) -> String {
        guard let value else { return "—" }
        return "\(Int(value.rounded()))%"
    }

    /// Tokens per second: "123", "45.6", "—".
    public static func rate(_ value: Double?) -> String {
        guard let value else { return "—" }
        let format = value >= 100 ? "%.0f" : "%.1f"
        return String(format: format, locale: Locale(identifier: "en_US_POSIX"), value)
    }

    /// Token counts: "950", "1.5k", "33k".
    public static func tokens(_ value: Double) -> String {
        if value >= 10_000 {
            return "\(Int((value / 1000).rounded()))k"
        }
        if value >= 1000 {
            return String(format: "%.1fk", locale: Locale(identifier: "en_US_POSIX"), value / 1000)
        }
        return "\(Int(value))"
    }

    /// A context size for the "{0} ctx" label: "8k" or "512".
    public static func contextSize(_ value: Double) -> String {
        if value <= 0 { return "" }
        return value >= 1024 ? "\(Int((value / 1024).rounded()))k" : "\(Int(value))"
    }
}

/// Fill level colours: green < 50 % ≤ yellow < 75 % ≤ orange < 90 % ≤ red.
public enum Level: Equatable, CaseIterable {
    case green, yellow, orange, red

    public init(fraction: Double) {
        if fraction >= 0.9 {
            self = .red
        } else if fraction >= 0.75 {
            self = .orange
        } else if fraction >= 0.5 {
            self = .yellow
        } else {
            self = .green
        }
    }

    /// sRGB components (0...1), the same colours as the Linux panels.
    public var rgb: (red: Double, green: Double, blue: Double) {
        switch self {
        case .green: return (0x33 / 255.0, 0xD1 / 255.0, 0x7A / 255.0)
        case .yellow: return (0xF6 / 255.0, 0xD3 / 255.0, 0x2D / 255.0)
        case .orange: return (0xFF / 255.0, 0x78 / 255.0, 0x00 / 255.0)
        case .red: return (0xE0 / 255.0, 0x1B / 255.0, 0x24 / 255.0)
        }
    }
}

/// What the menu bar item shows, derived from one snapshot.
public struct StatusSummary: Equatable {
    /// A model is resident in memory.
    public var active: Bool
    /// "12.4G 31%" (with "!" after the G on a memory spill), nil while idle.
    public var text: String?
    /// The fill that colours the item: context fill, else model memory against the GPU limit.
    public var fraction: Double?
    public var spilled: Bool
    public var generating: Bool

    public init(_ stats: JSONValue) {
        active = stats.flag("active")
        generating = stats.flag("busy")
        spilled = stats.n("llm_spilled") > Format.spillShown
        let context = Snapshot.contextFraction(stats)
        if active {
            var label = "\(Format.gib(stats.n("llm_vram")))G\(spilled ? "!" : "")"
            if let context {
                label += " \(Int((context * 100).rounded()))%"
            }
            text = label
            fraction = context ?? Snapshot.memoryFraction(stats)
        } else {
            text = nil
            fraction = nil
        }
    }

    public var level: Level? {
        fraction.map(Level.init(fraction:))
    }

    /// The tooltip / accessibility text.
    public func describe(noModel: String) -> String {
        text ?? noModel
    }
}

/// Derived figures of a snapshot, as computed by the Linux panels.
public enum Snapshot {
    /// Context fill of the primary model (0...1), nil when unknown or idle.
    public static func contextFraction(_ stats: JSONValue) -> Double? {
        guard stats.flag("active") else { return nil }
        let primary = stats["primary"]
        guard let context = primary.num("context"), context > 0, let used = primary.num("context_used") else {
            return nil
        }
        return min(1, max(0, used / context))
    }

    /// Model memory against what the GPU may use (macOS), else against total memory.
    public static func memoryFraction(_ stats: JSONValue) -> Double? {
        let gpu = stats["gpu"]
        let limit = gpu.num("gpu_limit").flatMap { $0 > 0 ? $0 : nil } ?? gpu.num("vram_total")
        guard let limit, limit > 0 else { return nil }
        return min(1, max(0, stats.n("llm_vram") / limit))
    }

    /// "1 model loaded", "stopped", ... as catalog keys with their arguments.
    public static func runtimeState(_ runtime: JSONValue) -> (key: String, args: [String]) {
        if !runtime.flag("running") {
            return (runtime["installed"].bool == false ? "not installed" : "stopped", [])
        }
        let models = runtime["models"].array
        let resident = models.filter { $0.s("state") != "sleeping" }.count
        switch resident {
        case 1: return ("1 model loaded", [])
        case 0 where !models.isEmpty: return ("model sleeping (GPU free)", [])
        case 0: return ("running, no model", [])
        default: return ("{0} models loaded", [String(resident)])
        }
    }

    /// Whether a runtime has a model resident.
    public static func hasModel(_ runtime: JSONValue) -> Bool {
        runtime["models"].array.contains { $0.s("state") != "sleeping" }
    }
}
