import Foundation

/// A read-only view of one collector snapshot (a JSON line).
///
/// Lenient like the Rust panels' serde `Value`: a missing key, `null` or a
/// value of another type reads as nil, so one odd field never drops the whole
/// snapshot. Booleans are never read as numbers and NaN/infinity never appear.
public struct JSONValue {
    public let raw: Any?

    public init(_ raw: Any?) {
        self.raw = raw
    }

    /// Parses one line; nil when it is not JSON.
    public static func parse(_ data: Data) -> JSONValue? {
        guard let object = try? JSONSerialization.jsonObject(with: data, options: [.fragmentsAllowed]) else {
            return nil
        }
        return JSONValue(object)
    }

    public static func parse(_ text: String) -> JSONValue? {
        parse(Data(text.utf8))
    }

    public subscript(key: String) -> JSONValue {
        JSONValue((raw as? [String: Any])?[key])
    }

    public var isNull: Bool {
        raw == nil || raw is NSNull
    }

    public var isObject: Bool {
        raw is [String: Any]
    }

    public var double: Double? {
        guard let number = raw as? NSNumber, !JSONValue.isBoolean(number) else { return nil }
        let value = number.doubleValue
        return value.isFinite ? value : nil
    }

    public var bool: Bool? {
        guard let number = raw as? NSNumber, JSONValue.isBoolean(number) else { return nil }
        return number.boolValue
    }

    public var string: String? {
        raw as? String
    }

    public var array: [JSONValue] {
        (raw as? [Any])?.map(JSONValue.init) ?? []
    }

    /// `self[key]` as a finite number, else nil.
    public func num(_ key: String) -> Double? {
        self[key].double
    }

    /// `self[key]` as a finite number, else 0.
    public func n(_ key: String) -> Double {
        self[key].double ?? 0
    }

    /// `self[key]` as text, else "".
    public func s(_ key: String) -> String {
        self[key].string ?? ""
    }

    /// `self[key] == true`.
    public func flag(_ key: String) -> Bool {
        self[key].bool == true
    }

    private static func isBoolean(_ number: NSNumber) -> Bool {
        CFGetTypeID(number) == CFBooleanGetTypeID()
    }
}
