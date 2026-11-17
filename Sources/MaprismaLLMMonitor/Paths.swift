import Foundation

/// Where the app finds the collector, the catalogs and command-line tools.
enum Paths {
    /// PATH for the collector and lookups: Homebrew (Apple Silicon, then Intel) first.
    static let searchPath = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"

    /// A file or folder shipped with the app: inside the .app's Resources, or in
    /// the repository during development (`swift run` from the checkout, or the
    /// binary in .build/<config>/ a few folders below it).
    static func resource(_ relative: String) -> URL? {
        let files = FileManager.default
        var candidates: [URL] = []
        if let resources = Bundle.main.resourceURL {
            candidates.append(resources.appendingPathComponent(relative))
        }
        candidates.append(URL(fileURLWithPath: files.currentDirectoryPath).appendingPathComponent(relative))
        if let executable = Bundle.main.executableURL?.resolvingSymlinksInPath() {
            var folder = executable.deletingLastPathComponent()
            for _ in 0..<6 {
                candidates.append(folder.appendingPathComponent(relative))
                folder.deleteLastPathComponent()
            }
        }
        return candidates.first { files.fileExists(atPath: $0.path) }
    }

    /// scripts/llm-monitor.py ($MAPRISMA_LLM_MONITOR_SCRIPT overrides it).
    static var collectorScript: URL? {
        if let path = ProcessInfo.processInfo.environment["MAPRISMA_LLM_MONITOR_SCRIPT"], !path.isEmpty,
           FileManager.default.isReadableFile(atPath: path) {
            return URL(fileURLWithPath: path)
        }
        return resource("scripts/llm-monitor.py")
    }

    static var translations: URL? {
        resource("translations")
    }

    /// The first executable `name` on `searchPath`.
    static func executable(named name: String) -> String? {
        for folder in searchPath.split(separator: ":") {
            let path = "\(folder)/\(name)"
            if FileManager.default.isExecutableFile(atPath: path) {
                return path
            }
        }
        return nil
    }

    /// A Python 3 that runs without asking to install anything: Homebrew's, else
    /// Apple's /usr/bin/python3, but only when the Command Line Tools or Xcode are
    /// there (without them it is a stub that opens an installer dialog).
    static func python() -> String? {
        for path in ["/opt/homebrew/bin/python3", "/usr/local/bin/python3"]
        where FileManager.default.isExecutableFile(atPath: path) {
            return path
        }
        let apple = "/usr/bin/python3"
        guard FileManager.default.isExecutableFile(atPath: apple), developerToolsInstalled() else { return nil }
        return apple
    }

    private static func developerToolsInstalled() -> Bool {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/xcode-select")
        process.arguments = ["-p"]
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        do {
            try process.run()
        } catch {
            return false
        }
        process.waitUntilExit()
        return process.terminationStatus == 0
    }

    /// The environment for the collector: ours with the fixed PATH, the app's pid
    /// (the collector ends when it is orphaned) and unbuffered output.
    static func collectorEnvironment() -> [String: String] {
        var environment = ProcessInfo.processInfo.environment
        environment["PATH"] = searchPath
        environment["LLM_MONITOR_PARENT"] = String(getpid())
        environment["PYTHONUNBUFFERED"] = "1"
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        return environment
    }
}
