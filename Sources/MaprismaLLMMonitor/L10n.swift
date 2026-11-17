import Combine
import Foundation
import MonitorCore

/// The interface language: "auto" follows macOS (System Settings › General ›
/// Language & Region), else one of the eight built-in languages. Stored in the
/// app's defaults (`defaults read io.github.ubruckhaus.MaprismaLLMMonitor language`).
final class L10n: ObservableObject {
    static let shared = L10n()
    private static let key = "language"

    private let catalogs = Catalogs(directory: Paths.translations)

    @Published var setting: String {
        didSet { UserDefaults.standard.set(setting, forKey: L10n.key) }
    }

    private init() {
        let stored = UserDefaults.standard.string(forKey: L10n.key) ?? "auto"
        setting = stored == "auto" || Catalogs.languages.contains { $0.code == stored } ? stored : "auto"
    }

    var systemCode: String {
        Catalogs.systemLanguage(Locale.preferredLanguages)
    }

    var code: String {
        setting == "auto" ? systemCode : setting
    }

    var systemName: String {
        Catalogs.languages.first { $0.code == systemCode }?.name ?? "English"
    }

    func tr(_ key: String) -> String {
        catalogs.lookup(key, language: code)
    }
}

func tr(_ key: String) -> String {
    L10n.shared.tr(key)
}

func trf(_ key: String, _ values: String...) -> String {
    Catalogs.format(L10n.shared.tr(key), values)
}
