// swift-tools-version:5.9
// Maprisma LLM Monitor for macOS (Apple Silicon): a menu bar app around
// scripts/llm-monitor.py. Build the .app with ./build-mac.sh.
import PackageDescription

let package = Package(
    name: "MaprismaLLMMonitor",
    platforms: [.macOS(.v13)],
    products: [
        .executable(name: "MaprismaLLMMonitor", targets: ["MaprismaLLMMonitor"]),
    ],
    targets: [
        // Snapshot parsing, formatting, colour levels and catalogs: no UI, unit tested.
        .target(name: "MonitorCore", path: "Sources/MonitorCore"),
        .executableTarget(
            name: "MaprismaLLMMonitor",
            dependencies: ["MonitorCore"],
            path: "Sources/MaprismaLLMMonitor"
        ),
        .testTarget(name: "MonitorCoreTests", dependencies: ["MonitorCore"], path: "Tests/MonitorCoreTests"),
    ]
)
