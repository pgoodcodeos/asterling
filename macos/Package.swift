// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "ASterling", platforms: [.macOS(.v15)],
    targets: [
        .executableTarget(
            name: "ASterling", path: ".", exclude: ["Package.swift", "Tests", "worker.py"],
            swiftSettings: [.swiftLanguageMode(.v5)]),
        .testTarget(
            name: "ASterlingTests", dependencies: ["ASterling"], path: "Tests", swiftSettings: [.swiftLanguageMode(.v5)]
        )
    ])
