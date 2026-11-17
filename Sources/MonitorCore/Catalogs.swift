import Foundation

/// The eight built-in interface languages, from the repository's catalogs:
/// translations/<code>.json (shared with Omarchy and COSMIC), translations/extra
/// (the Linux ports) and translations/mac (this app). English keys; a missing
/// entry shows the key itself.
public final class Catalogs {
    public static let languages: [(code: String, name: String)] = [
        ("en", "English"), ("de", "Deutsch"), ("fr", "Français"), ("es", "Español"),
        ("it", "Italiano"), ("pt", "Português"), ("nl", "Nederlands"), ("pl", "Polski"),
    ]

    public private(set) var tables: [String: [String: String]] = [:]

    public init(directory: URL?) {
        guard let directory else { return }
        for (code, _) in Catalogs.languages {
            var table: [String: String] = [:]
            for part in ["\(code).json", "extra/\(code).json", "mac/\(code).json"] {
                let url = directory.appendingPathComponent(part)
                guard let data = try? Data(contentsOf: url),
                      let entries = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { continue }
                for (key, value) in entries {
                    if let text = value as? String {
                        table[key] = text
                    }
                }
            }
            tables[code] = table
        }
    }

    public init(tables: [String: [String: String]]) {
        self.tables = tables
    }

    public func lookup(_ key: String, language: String) -> String {
        tables[language]?[key] ?? key
    }

    /// The first preferred language the app knows ("de-DE" → "de"), else English.
    public static func systemLanguage(_ preferred: [String]) -> String {
        for identifier in preferred {
            let code = identifier.split(whereSeparator: { "-_.@".contains($0) }).first.map { String($0).lowercased() } ?? ""
            if languages.contains(where: { $0.code == code }) {
                return code
            }
        }
        return "en"
    }

    /// Fills "{0}", "{1}" ... in one pass (a value that contains "{1}" stays as it is).
    public static func format(_ template: String, _ values: [String]) -> String {
        var result = ""
        var rest = Substring(template)
        while let open = rest.firstIndex(of: "{") {
            result.append(contentsOf: rest[..<open])
            let after = rest[rest.index(after: open)...]
            if let close = after.firstIndex(of: "}"), let index = Int(after[..<close]), values.indices.contains(index) {
                result.append(values[index])
                rest = after[after.index(after: close)...]
            } else {
                result.append("{")
                rest = after
            }
        }
        result.append(contentsOf: rest)
        return result
    }
}
