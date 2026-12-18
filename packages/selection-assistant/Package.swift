// swift-tools-version:5.9
import PackageDescription

let package = Package(
    name: "SelectionDaemon",
    platforms: [.macOS(.v13)],
    targets: [
        .executableTarget(name: "SelectionDaemon", path: "Sources/SelectionDaemon")
    ]
)
