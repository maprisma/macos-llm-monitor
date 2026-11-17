import AppKit
import SwiftUI

@main
struct MaprismaLLMMonitorApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var delegate

    var body: some Scene {
        MenuBarExtra {
            PopoverView()
                .environmentObject(delegate.model)
                .environmentObject(L10n.shared)
        } label: {
            StatusLabel(model: delegate.model)
        }
        .menuBarExtraStyle(.window)
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    let model = MonitorModel()

    func applicationDidFinishLaunching(_ notification: Notification) {
        // A menu bar app: no Dock icon even when run outside the bundle (swift run).
        NSApp.setActivationPolicy(.accessory)
    }

    func applicationWillTerminate(_ notification: Notification) {
        model.shutdown()
    }
}

struct StatusLabel: View {
    @ObservedObject var model: MonitorModel

    var body: some View {
        let summary = model.summary
        Image(nsImage: StatusImage.make(summary, pulseDim: model.pulseDim))
            .accessibilityLabel(summary.describe(noModel: tr("No local model loaded")))
    }
}
