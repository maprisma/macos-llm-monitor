import Foundation
import MonitorCore

/// Runs `python3 -I llm-monitor.py`, reads its JSON lines off the main thread and
/// restarts it when it ends. `stop()` ends it (SIGTERM, then SIGKILL) when the app
/// quits; should the app die instead, the collector notices that it lost its
/// parent (LLM_MONITOR_PARENT) or its pipe and ends by itself.
final class CollectorSupervisor {
    enum Problem: Equatable {
        case noPython, noScript, restarting
    }

    /// Called on the main thread.
    var onSnapshot: ((JSONValue) -> Void)?
    var onProblem: ((Problem?) -> Void)?

    private let queue = DispatchQueue(label: "io.github.ubruckhaus.MaprismaLLMMonitor.collector")
    private var process: Process?
    private var buffer = Data()
    private var stopping = false
    private var failures = 0
    private static let lineLimit = 8 * 1024 * 1024

    func start() {
        queue.async { self.launch() }
    }

    private func launch() {
        guard !stopping, process == nil else { return }
        guard let python = Paths.python() else {
            report(.noPython)
            retry()
            return
        }
        guard let script = Paths.collectorScript else {
            report(.noScript)
            retry()
            return
        }
        let child = Process()
        child.executableURL = URL(fileURLWithPath: python)
        // -I: no user site-packages, no PYTHON* variables, no script folder on sys.path.
        child.arguments = ["-I", script.path]
        child.environment = Paths.collectorEnvironment()
        child.standardInput = FileHandle.nullDevice
        child.standardError = FileHandle.nullDevice
        let pipe = Pipe()
        child.standardOutput = pipe
        pipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            if data.isEmpty {
                handle.readabilityHandler = nil
                return
            }
            self?.queue.async { self?.consume(data) }
        }
        child.terminationHandler = { [weak self] ended in
            pipe.fileHandleForReading.readabilityHandler = nil
            self?.queue.async {
                guard let self, self.process === ended else { return }
                self.process = nil
                self.buffer.removeAll()
                if !self.stopping {
                    self.report(.restarting)
                    self.retry()
                }
            }
        }
        buffer.removeAll()
        do {
            try child.run()
            process = child
        } catch {
            report(.noPython)
            retry()
        }
    }

    /// Restart after 5 s, backing off to a minute while it keeps failing.
    private func retry() {
        failures += 1
        let delay = min(60.0, 5.0 * Double(min(failures, 12)))
        queue.asyncAfter(deadline: .now() + delay) { self.launch() }
    }

    private func consume(_ data: Data) {
        buffer.append(data)
        while let newline = buffer.firstIndex(of: 0x0A) {
            let line = buffer[buffer.startIndex..<newline]
            buffer.removeSubrange(buffer.startIndex...newline)
            guard !line.isEmpty, let value = JSONValue.parse(Data(line)), value.isObject else { continue }
            if value["runtimes"].raw != nil {
                failures = 0
                report(nil)
            }
            DispatchQueue.main.async { self.onSnapshot?(value) }
        }
        if buffer.count > CollectorSupervisor.lineLimit {
            buffer.removeAll()  // no newline in 8 MiB: not a snapshot
        }
    }

    private func report(_ problem: Problem?) {
        DispatchQueue.main.async { self.onProblem?(problem) }
    }

    /// Ends the collector and waits up to a second for it; used on quit.
    func stop() {
        queue.sync {
            stopping = true
            guard let child = process, child.isRunning else { return }
            child.terminate()
            let deadline = Date().addingTimeInterval(1.0)
            while child.isRunning && Date() < deadline {
                usleep(20_000)
            }
            if child.isRunning {
                kill(child.processIdentifier, SIGKILL)
            }
            process = nil
        }
    }

    /// Runs `llm-monitor.py --free` once (unload models through the runtimes'
    /// APIs) and hands its JSON result, or nil, to `completion` on the main thread.
    static func freeModels(completion: @escaping (JSONValue?) -> Void) {
        DispatchQueue.global(qos: .userInitiated).async {
            var result: JSONValue?
            if let python = Paths.python(), let script = Paths.collectorScript {
                let child = Process()
                child.executableURL = URL(fileURLWithPath: python)
                child.arguments = ["-I", script.path, "--free"]
                child.environment = Paths.collectorEnvironment()
                child.standardInput = FileHandle.nullDevice
                child.standardError = FileHandle.nullDevice
                let pipe = Pipe()
                child.standardOutput = pipe
                do {
                    try child.run()
                    let watchdog = DispatchWorkItem { if child.isRunning { child.terminate() } }
                    DispatchQueue.global().asyncAfter(deadline: .now() + 120, execute: watchdog)
                    let data = pipe.fileHandleForReading.readDataToEndOfFile()
                    child.waitUntilExit()
                    watchdog.cancel()
                    let lines = String(decoding: data, as: UTF8.self).split(separator: "\n")
                    result = lines.last.flatMap { JSONValue.parse(String($0)) }
                } catch {
                    result = nil
                }
            }
            DispatchQueue.main.async { completion(result) }
        }
    }
}
