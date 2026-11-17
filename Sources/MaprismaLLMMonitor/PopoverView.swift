import MonitorCore
import SwiftUI

/// The window under the menu bar item (~400 × 660 pt).
struct PopoverView: View {
    @EnvironmentObject private var model: MonitorModel
    @EnvironmentObject private var l10n: L10n

    var body: some View {
        VStack(spacing: 0) {
            HeaderView()
                .padding(.horizontal, 14)
                .padding(.vertical, 12)
            Divider()
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    StatusBanners()
                    MemoryCard()
                    if model.stats["primary"].isObject {
                        PrimaryModelCard()
                    }
                    RuntimesSection()
                }
                .padding(14)
            }
            Divider()
            FooterView()
                .padding(.horizontal, 14)
                .padding(.vertical, 10)
        }
        .frame(width: 400, height: 660)
        // Every text is looked up again when the language changes.
        .id(l10n.code)
    }
}

// MARK: - Header

private struct HeaderView: View {
    @EnvironmentObject private var model: MonitorModel

    var body: some View {
        let stats = model.stats
        let primary = stats["primary"]
        HStack(spacing: 12) {
            Image(systemName: "cpu")
                .font(.system(size: 26, weight: .regular))
                .foregroundStyle(model.summary.level?.color ?? (stats.flag("active") ? Color.accentColor : Color.secondary))
            VStack(alignment: .leading, spacing: 2) {
                Text(tr("Maprisma LLM Monitor")).font(.headline)
                Text(meta(primary))
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
            }
            Spacer(minLength: 8)
            if stats.flag("busy") {
                HStack(spacing: 5) {
                    GeneratingDot()
                    Text(tr("generating")).font(.caption.weight(.medium))
                }
                .padding(.horizontal, 9)
                .padding(.vertical, 3)
                .background(Capsule().fill(Color.primary.opacity(0.08)))
            } else if stats.flag("active") {
                Text(tr("idle"))
                    .font(.caption.weight(.medium))
                    .padding(.horizontal, 9)
                    .padding(.vertical, 3)
                    .background(Capsule().fill(Color.primary.opacity(0.08)))
            }
        }
    }

    private func meta(_ primary: JSONValue) -> String {
        guard primary.isObject else {
            return model.waiting ? tr("Waiting for the collector…") : tr("No local model loaded")
        }
        let name = primary.s("model")
        return name.isEmpty ? primary.s("runtime") : "\(primary.s("runtime")) · \(name)"
    }
}

// MARK: - Banners

private struct StatusBanners: View {
    @EnvironmentObject private var model: MonitorModel

    var body: some View {
        if let problem = model.problem {
            switch problem {
            case .noPython:
                Banner(text: tr("Python 3 was not found. Install the Xcode Command Line Tools (xcode-select --install) or Homebrew Python."),
                       color: Level.red.color)
            case .noScript:
                Banner(text: tr("The collector script was not found."), color: Level.red.color)
            case .restarting:
                Banner(text: tr("The collector stopped; restarting…"))
            }
        }
        if let result = model.freeResult {
            Banner(text: result.body.isEmpty ? result.title : "\(result.title). \(result.body)",
                   color: result.ok ? Level.green.color : Level.orange.color,
                   symbol: result.ok ? "checkmark.circle.fill" : "exclamationmark.triangle.fill")
        }
    }
}

// MARK: - Unified memory

private struct MemoryCard: View {
    @EnvironmentObject private var model: MonitorModel

    var body: some View {
        let stats = model.stats
        let gpu = stats["gpu"]
        let pressure = stats["memory_pressure"]
        let total = gpu.n("vram_total")
        let whole = total > 0 ? total : 1
        let used = gpu.n("vram_used")
        let free = max(0, total - used)
        let llm = stats.n("llm_vram")
        Card {
            SectionTitle(text: tr("Unified memory"), trailing: chipLine(gpu))
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Text("\(Format.gib(llm)) GiB")
                    .font(.system(size: 24, weight: .semibold, design: .rounded).monospacedDigit())
                    .foregroundStyle(stats.flag("active") ? (model.summary.level?.color ?? Color.primary) : Color.secondary)
                Text(trf("of {0} GiB unified memory", Format.gib(total)))
                    .font(.callout)
                    .foregroundStyle(.secondary)
                Spacer(minLength: 0)
            }
            StackedBar(segments: [(llm / whole, Color.accentColor),
                                  (stats.n("other_vram") / whole, Color.primary.opacity(0.35))])
            VStack(alignment: .leading, spacing: 6) {
                LegendRow(color: .accentColor, label: tr("LLM models"), value: "\(Format.gib(llm)) GiB",
                          caption: tr("↑ this number is shown in the bar"))
                LegendRow(color: Color.primary.opacity(0.35), label: tr("Desktop & apps"),
                          value: "\(Format.gib(stats.n("other_vram"))) GiB", caption: otherApps(stats))
                LegendRow(color: Color.primary.opacity(0.1), label: tr("Free"), value: "\(Format.gib(free)) GiB",
                          caption: trf("{0} of {1} GiB in use", Format.gib(used), Format.gib(total)))
            }
            Divider()
            VStack(alignment: .leading, spacing: 8) {
                gpuRow(gpu)
                pressureRow(pressure)
                spillBanner(stats, gpu: gpu)
            }
        }
    }

    private func chipLine(_ gpu: JSONValue) -> String {
        var parts: [String] = []
        if !gpu.s("name").isEmpty { parts.append(gpu.s("name")) }
        if let cores = gpu.num("cores"), cores > 0 { parts.append(trf("{0}-core GPU", String(Int(cores)))) }
        return parts.joined(separator: " · ")
    }

    private func otherApps(_ stats: JSONValue) -> String {
        stats["other_apps"].array.prefix(4)
            .map { "\($0.s("name")) \(Format.gib($0.n("vram")))" }
            .joined(separator: " · ")
    }

    @ViewBuilder
    private func gpuRow(_ gpu: JSONValue) -> some View {
        let busy = gpu.num("busy")
        VStack(alignment: .leading, spacing: 4) {
            HStack {
                Text(tr("GPU")).font(.callout)
                Spacer()
                Text(Format.percent(busy)).font(.callout.monospacedDigit()).foregroundStyle(.secondary)
            }
            MeterBar(fraction: (busy ?? 0) / 100, color: .accentColor)
            let details = gpuDetails(gpu)
            if !details.isEmpty {
                Text(details).font(.caption).foregroundStyle(.secondary)
            }
        }
    }

    private func gpuDetails(_ gpu: JSONValue) -> String {
        var parts: [String] = []
        if let renderer = gpu.num("renderer"), let tiler = gpu.num("tiler") {
            parts.append(trf("Renderer {0}% · Tiler {1}%", String(Int(renderer.rounded())), String(Int(tiler.rounded()))))
        }
        if let limit = gpu.num("gpu_limit"), limit > 0 {
            parts.append(trf("GPU may use up to {0} GiB", Format.gib(limit)))
        }
        return parts.joined(separator: "  ·  ")
    }

    @ViewBuilder
    private func pressureRow(_ pressure: JSONValue) -> some View {
        let level = pressure.s("level")
        if !level.isEmpty {
            HStack {
                Text(tr("Memory pressure")).font(.callout)
                Spacer()
                Circle().fill(pressureColor(level)).frame(width: 7, height: 7)
                Text(pressureLabel(level)).font(.callout).foregroundStyle(.secondary)
                if pressure.n("swap_used") > 0 {
                    Text("·  " + trf("Swap {0} GiB", Format.gib(pressure.n("swap_used"))))
                        .font(.callout.monospacedDigit())
                        .foregroundStyle(.secondary)
                }
            }
        }
    }

    private func pressureLabel(_ level: String) -> String {
        switch level {
        case "critical": return tr("Critical")
        case "warn": return tr("Warning")
        default: return tr("Normal")
        }
    }

    private func pressureColor(_ level: String) -> Color {
        switch level {
        case "critical": return Level.red.color
        case "warn": return Level.orange.color
        default: return Level.green.color
        }
    }

    @ViewBuilder
    private func spillBanner(_ stats: JSONValue, gpu: JSONValue) -> some View {
        let spilled = stats.n("llm_spilled")
        if spilled > Format.spillShown {
            if stats["spill"].s("reason") == "gpu_limit" {
                Banner(text: trf("⚠ The loaded models need {0} GiB more than the GPU may use. Generation is much slower; unload a model or pick a smaller quantization.", Format.gib(spilled)),
                       color: Level.red.color)
            } else {
                Banner(text: trf("⚠ macOS is swapping: up to {0} GiB of model memory may be on the SSD. Generation is much slower; unload other models or quit apps.", Format.gib(spilled)))
            }
        }
    }
}

// MARK: - The model shown in the bar

private struct PrimaryModelCard: View {
    @EnvironmentObject private var model: MonitorModel

    var body: some View {
        let p = model.stats["primary"]
        let context = p.n("context")
        let limit = p.n("output_limit")
        let speed = p["speed"]
        if (p.num("context_used") != nil && context > 0) || limit > 0 || speed.isObject {
            Card {
                SectionTitle(text: tr("Context"), trailing: p.s("model"))
                if let used = p.num("context_used"), context > 0 {
                    let filled = min(1, used / context)
                    buffer(label: tr("Context buffer"),
                           value: trf("{0} / {1} tokens ({2}%)", Format.tokens(used), Format.tokens(context), percent(filled)),
                           fraction: filled)
                }
                if limit > 0 {
                    let used = p.n("output_used")
                    let filled = min(1, used / limit)
                    let key = p.flag("generating") ? "generating {0} / {1} tokens ({2}%)" : "last reply {0} / {1} tokens ({2}%)"
                    buffer(label: tr("Output buffer"),
                           value: trf(key, Format.tokens(used), Format.tokens(limit), percent(filled)),
                           fraction: filled)
                }
                if speed.isObject {
                    SpeedRow(speed: speed)
                }
            }
        }
    }

    private func percent(_ fraction: Double) -> String {
        String(Int((fraction * 100).rounded()))
    }

    private func buffer(label: String, value: String, fraction: Double) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(alignment: .firstTextBaseline) {
                Text(label).font(.callout)
                Spacer(minLength: 8)
                Text(value)
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(fraction >= 0.9 ? Level.red.color : Color.secondary)
            }
            MeterBar(fraction: fraction, color: Level(fraction: fraction).color)
        }
    }
}

/// "Speed · min avg max" with the current rate.
private struct SpeedRow: View {
    let speed: JSONValue

    var body: some View {
        let now = speed.num("now")
        let avg = speed.num("avg")
        let max = speed.num("max")
        HStack(alignment: .firstTextBaseline) {
            Text(title(avg: avg)).font(.callout)
            Spacer(minLength: 8)
            Text(value(now: now, avg: avg)).font(.callout.monospacedDigit()).foregroundStyle(.secondary)
        }
        if let now, now > 0 {
            MeterBar(fraction: now / Swift.max(now, max ?? 0), color: .accentColor, height: 4)
        }
    }

    private func title(avg: Double?) -> String {
        if speed.n("count") > 0 {
            return "\(tr("Speed"))  ·  " + trf("min {0}  avg {1}  max {2}",
                                               Format.rate(speed.num("min")), Format.rate(avg), Format.rate(speed.num("max")))
        }
        if let avg, avg > 0 {
            return "\(tr("Speed"))  ·  " + trf("avg {0} since load", Format.rate(avg))
        }
        return tr("Speed")
    }

    private func value(now: Double?, avg: Double?) -> String {
        if let now {
            return trf("{0} tok/s", Format.rate(now))
        }
        return (avg ?? 0) > 0 ? tr("idle") : ""
    }
}

// MARK: - Runtimes

private struct RuntimesSection: View {
    @EnvironmentObject private var model: MonitorModel

    var body: some View {
        let runtimes = model.stats["runtimes"].array
        let shown = runtimes.filter { $0.flag("running") || !$0["models"].array.isEmpty }
        let others = runtimes.filter { !($0.flag("running") || !$0["models"].array.isEmpty) }
        VStack(alignment: .leading, spacing: 8) {
            SectionTitle(text: tr("Runtimes"))
            if runtimes.isEmpty {
                Text(tr("Waiting for the collector…")).font(.callout).foregroundStyle(.secondary)
            }
            ForEach(Array(shown.enumerated()), id: \.offset) { _, runtime in
                RuntimeCard(runtime: runtime)
            }
            if !others.isEmpty {
                VStack(alignment: .leading, spacing: 4) {
                    ForEach(Array(others.enumerated()), id: \.offset) { _, runtime in
                        HStack {
                            Circle().fill(Color.primary.opacity(0.18)).frame(width: 7, height: 7)
                            Text(runtime.s("name")).font(.callout)
                            Spacer()
                            Text(state(runtime)).font(.caption).foregroundStyle(.secondary)
                        }
                    }
                }
                .padding(.horizontal, 4)
            }
        }
    }
}

private func state(_ runtime: JSONValue) -> String {
    let (key, args) = Snapshot.runtimeState(runtime)
    return Catalogs.format(tr(key), args)
}

private struct RuntimeCard: View {
    let runtime: JSONValue

    var body: some View {
        let loaded = Snapshot.hasModel(runtime)
        Card {
            HStack {
                RuntimeBadge(name: runtime.s("name"), loaded: loaded)
                Spacer(minLength: 8)
                Text(state(runtime))
                    .font(.caption)
                    .foregroundStyle(loaded ? Color.accentColor : Color.secondary)
            }
            ForEach(Array(runtime["models"].array.enumerated()), id: \.offset) { _, model in
                ModelRow(model: model)
            }
            Text(details)
                .font(.caption)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private var details: String {
        var parts: [String] = []
        var memory = trf("{0} GiB unified", Format.gib(runtime.n("vram")))
        if runtime.n("spilled") > Format.spillShown {
            memory += " " + trf("(+{0} GiB in RAM)", Format.gib(runtime.n("spilled")))
        }
        parts.append(memory)
        parts.append("\(tr("CPU")) \(Format.percent(runtime.num("cpu")))")
        if let port = runtime.num("port") {
            parts.append(trf("Port {0}", String(Int(port))))
        }
        let clients = runtime["clients"].array.compactMap(\.string)
        if !clients.isEmpty {
            parts.append(trf("used by {0}", clients.joined(separator: ", ")))
        }
        return parts.joined(separator: "  ·  ")
    }
}

private struct ModelRow: View {
    let model: JSONValue

    var body: some View {
        let context = model.n("context")
        let used = model.num("context_used")
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 6) {
                if model.flag("generating") {
                    GeneratingDot()
                }
                Text(model.s("name").isEmpty ? "—" : model.s("name"))
                    .font(.callout.weight(.medium))
                    .lineLimit(1)
                    .truncationMode(.middle)
                Spacer(minLength: 8)
                Text(trailing(context: context, used: used))
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(.secondary)
            }
            if let used, context > 0 {
                let fraction = min(1, used / context)
                HStack {
                    Text(tr("Context")).font(.caption).foregroundStyle(.secondary)
                    Spacer()
                    Text(trf("{0} / {1} tokens ({2}%)", Format.tokens(used), Format.tokens(context),
                             String(Int((fraction * 100).rounded()))))
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(fraction >= 0.9 ? Level.red.color : Color.secondary)
                }
                MeterBar(fraction: fraction, color: Level(fraction: fraction).color, height: 5)
            }
        }
        .padding(.leading, 2)
    }

    private func trailing(context: Double, used: Double?) -> String {
        var parts: [String] = []
        let state = model.s("state")
        switch state {
        case "sleeping", "loading", "unloaded": parts.append(tr(state))
        default: break
        }
        if let rate = model["speed"].num("now") {
            parts.append(trf("{0} tok/s", Format.rate(rate)))
        } else if let vram = model.num("vram"), vram > 0 {
            parts.append("\(Format.gib(vram)) GiB")
        }
        if context > 0 && used == nil {
            parts.append(trf("{0} ctx", Format.contextSize(context)))
        }
        return parts.joined(separator: " · ")
    }
}

// MARK: - Footer

private struct FooterView: View {
    @EnvironmentObject private var model: MonitorModel
    @EnvironmentObject private var l10n: L10n

    var body: some View {
        VStack(spacing: 8) {
            HStack(spacing: 8) {
                Button {
                    model.freeMemory()
                } label: {
                    HStack(spacing: 6) {
                        if model.freeing {
                            ProgressView().controlSize(.small)
                        } else {
                            Image(systemName: "eject")
                        }
                        Text(model.freeing ? tr("Freeing…") : tr("Free Model Memory"))
                    }
                    .frame(maxWidth: .infinity)
                }
                .disabled(model.freeing)
                .help(tr("Free Model Memory"))
                Button {
                    model.openMonitor()
                } label: {
                    Label(model.monitorLabel, systemImage: "gauge.with.dots.needle.33percent")
                        .frame(maxWidth: .infinity)
                }
            }
            .controlSize(.large)
            HStack(spacing: 10) {
                Picker(selection: $l10n.setting) {
                    Text(trf("System ({0})", l10n.systemName)).tag("auto")
                    ForEach(Catalogs.languages.indices, id: \.self) { index in
                        Text(Catalogs.languages[index].name).tag(Catalogs.languages[index].code)
                    }
                } label: {
                    Image(systemName: "globe")
                }
                .pickerStyle(.menu)
                .fixedSize()
                .help(tr("Language"))
                if model.canLaunchAtLogin {
                    Toggle(tr("Launch at login"), isOn: Binding(get: { model.launchAtLogin },
                                                               set: { model.setLaunchAtLogin($0) }))
                        .toggleStyle(.checkbox)
                        .font(.caption)
                }
                Spacer()
                Button(tr("Quit")) {
                    model.quit()
                }
                .keyboardShortcut("q")
            }
        }
    }
}
