import Darwin
import Foundation

typealias Object = [String: Any]

struct CoreError: LocalizedError { let errorDescription: String? }

final class CoreClient {
    private let process = Process()
    private let input = Pipe()
    private let output = Pipe()
    private let queue = DispatchQueue(label: "org.asterling.finance.core", qos: .userInitiated)
    private var buffer = Data()

    init() throws {
        signal(SIGPIPE, SIG_IGN)
        let environment = ProcessInfo.processInfo.environment
        let resources = Bundle.main.resourceURL
        let bundled = Bundle.main.bundleURL.appendingPathComponent(
            "Contents/Helpers/asterling-core.app/Contents/MacOS/asterling-core")
        if FileManager.default.isExecutableFile(atPath: bundled.path) {
            process.executableURL = bundled
        } else {
            let fileManager = FileManager.default
            let current = URL(fileURLWithPath: fileManager.currentDirectoryPath, isDirectory: true)
            let roots = [resources, current, current.deletingLastPathComponent()].compactMap { $0 }

            let locations = roots.map { $0.appendingPathComponent("core", isDirectory: true) }

            let sourceRoot =
                environment["ASTERLING_CORE"]
                ?? locations.first {
                    fileManager.fileExists(atPath: $0.appendingPathComponent("asterling_finance/schema.sql").path)
                }?.path
            guard let sourceRoot else {
                throw CoreError(errorDescription: "Could not locate the ASterling Finance core.")
            }

            let sourceParent = URL(fileURLWithPath: sourceRoot, isDirectory: true).deletingLastPathComponent()
            let workerLocations = ([sourceParent] + roots).map { $0.appendingPathComponent("macos/worker.py") }

            guard let worker = workerLocations.first(where: { fileManager.fileExists(atPath: $0.path) }) else {
                throw CoreError(errorDescription: "Could not locate the ASterling Finance macOS worker.")
            }

            process.executableURL = URL(fileURLWithPath: "/usr/bin/env")
            process.arguments = [environment["ASTERLING_PYTHON"] ?? "python3", worker.path]
            var workerEnvironment = environment
            workerEnvironment["PYTHONPATH"] = sourceRoot
            process.environment = workerEnvironment
        }

        process.standardInput = input
        process.standardOutput = output
        process.standardError = FileHandle.standardError
        try process.run()
        try input.fileHandleForReading.close()
        try output.fileHandleForWriting.close()
    }

    func send(_ request: Object, completion: @escaping (Result<Object, Error>) -> Void) {
        queue.async {
            let result = Result { try self.exchange(request) }

            DispatchQueue.main.async { completion(result) }
        }
    }

    func close(wait: Bool = false) {
        let stop: @Sendable () -> Void = {
            try? self.input.fileHandleForWriting.close()
            self.process.waitUntilExit()
        }

        if wait { queue.sync(execute: stop) } else { queue.async(execute: stop) }
    }

    private func exchange(_ request: Object) throws -> Object {
        var data = try JSONSerialization.data(withJSONObject: request)
        data.append(10)
        try input.fileHandleForWriting.write(contentsOf: data)
        let reader = output.fileHandleForReading
        var newline = buffer.firstIndex(of: 10)
        while newline == nil {
            let chunk = reader.availableData
            guard !chunk.isEmpty else {
                throw CoreError(errorDescription: "The finance process closed before returning a response.")
            }

            let start = buffer.endIndex
            buffer.append(chunk)
            newline = buffer[start...].firstIndex(of: 10)
        }

        guard let end = newline else {
            throw CoreError(errorDescription: "The finance process returned an incomplete response.")
        }

        let line = Data(buffer[..<end])
        buffer.removeSubrange(...end)
        guard let object = try JSONSerialization.jsonObject(with: line) as? Object else {
            throw CoreError(errorDescription: "The finance process returned an invalid response.")
        }

        return object
    }
}
