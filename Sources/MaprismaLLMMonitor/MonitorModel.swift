import AppKit
import Combine
import MonitorCore
import ServiceManagement
import UserNotifications

/// The app's state: the latest snapshot, the collector's health and the actions.
final class MonitorModel: ObservableObject {
    @Published private(set) var stats = JSONValue(nil)
    @Published private(set) var problem: CollectorSupervisor.Problem?
    @Published private(set) var freeing = false
    @Published var freeResult: FreeResult?
    /// Toggles while the GPU generates: the menu bar text pulses.
    @Published private(set) var pulseDim = false
    @Published private(set) var launchAtLogin = false

    private let collector = CollectorSupervisor()
    private var pulseTimer: Timer?
    private var resultTimer: Timer?

    init() {
        collector.onSnapshot = { [weak self] value in self?.receive(value) }
        collector.onProblem = { [weak self] problem in self?.problem = problem }
        collector.start()
        launchAtLogin = MonitorModel.loginItemEnabled
    }

    func shutdown() {
        pulseTimer?.invalidate()
        collector.stop()
    }

    private func receive(_ value: JSONValue) {
        // An {"error": ...} line keeps the last good figures on screen.
        if value["runtimes"].raw == nil && stats["runtimes"].raw != nil {
            return
        }
        stats = value
        updatePulse()
    }

    var summary: StatusSummary {
        StatusSummary(stats)
    }

    var waiting: Bool {
        stats["runtimes"].raw == nil
    }

    private func updatePulse() {
        if summary.generating {
            guard pulseTimer == nil else { return }
            let timer = Timer(timeInterval: 0.65, repeats: true) { [weak self] _ in self?.pulseDim.toggle() }
            RunLoop.main.add(timer, forMode: .common)
            pulseTimer = timer
        } else {
            pulseTimer?.invalidate()
            pulseTimer = nil
            pulseDim = false
        }
    }

    // MARK: Free model memory

    struct FreeResult: Equatable {
        var title: String
        var body: String
        var ok: Bool
    }

    func freeMemory() {
        guard !freeing else { return }
        freeing = true
        freeResult = nil
        CollectorSupervisor.freeModels { [weak self] reply in
            guard let self else { return }
            self.freeing = false
            let result = MonitorModel.describe(reply)
            self.freeResult = result
            self.notify(result)
            self.resultTimer?.invalidate()
            self.resultTimer = Timer.scheduledTimer(withTimeInterval: 12, repeats: false) { [weak self] _ in
                self?.freeResult = nil
            }
        }
    }

    static func describe(_ reply: JSONValue?) -> FreeResult {
        guard let reply, reply.isObject else {
            return FreeResult(title: tr("Model memory not fully freed"), body: "", ok: false)
        }
        func list(_ key: String) -> String {
            reply[key].array.compactMap(\.string).joined(separator: ", ")
        }
        var parts: [String] = []
        if !list("freed").isEmpty { parts.append(trf("Unloaded: {0}.", list("freed"))) }
        if !list("failed").isEmpty { parts.append(trf("Could not unload: {0}.", list("failed"))) }
        if !list("manual").isEmpty { parts.append(trf("Stop by hand where it runs: {0}.", list("manual"))) }
        if parts.isEmpty { parts.append(tr("Nothing is loaded in Ollama, llama.cpp, LM Studio or Strata.")) }
        let title = reply.s("title").isEmpty ? "Model memory not fully freed" : reply.s("title")
        return FreeResult(title: tr(title), body: parts.joined(separator: " "), ok: list("failed").isEmpty)
    }

    /// A notification as well, should the popover have closed meanwhile (only
    /// from the .app bundle: notifications need a bundle identifier).
    private func notify(_ result: FreeResult) {
        guard Bundle.main.bundleURL.pathExtension == "app", Bundle.main.bundleIdentifier != nil else { return }
        let center = UNUserNotificationCenter.current()
        center.requestAuthorization(options: [.alert]) { granted, _ in
            guard granted else { return }
            let content = UNMutableNotificationContent()
            content.title = result.title
            content.body = result.body
            center.add(UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil))
        }
    }

    // MARK: Other actions

    /// btop in Terminal when it is installed (Terminal runs an executable it
    /// opens), else Activity Monitor.
    func openMonitor() {
        if let btop = Paths.executable(named: "btop") {
            let terminal = URL(fileURLWithPath: "/System/Applications/Utilities/Terminal.app")
            NSWorkspace.shared.open([URL(fileURLWithPath: btop)], withApplicationAt: terminal,
                                    configuration: NSWorkspace.OpenConfiguration(), completionHandler: nil)
        } else {
            NSWorkspace.shared.open(URL(fileURLWithPath: "/System/Applications/Utilities/Activity Monitor.app"))
        }
    }

    var monitorLabel: String {
        Paths.executable(named: "btop") != nil ? tr("Open btop") : tr("Open Activity Monitor")
    }

    /// Login items need the app bundle (SMAppService.mainApp).
    var canLaunchAtLogin: Bool {
        Bundle.main.bundleURL.pathExtension == "app"
    }

    private static var loginItemEnabled: Bool {
        SMAppService.mainApp.status == .enabled
    }

    func setLaunchAtLogin(_ enabled: Bool) {
        do {
            if enabled {
                try SMAppService.mainApp.register()
            } else {
                try SMAppService.mainApp.unregister()
            }
        } catch {
            NSSound.beep()
        }
        launchAtLogin = MonitorModel.loginItemEnabled
    }

    func quit() {
        NSApp.terminate(nil)
    }
}
