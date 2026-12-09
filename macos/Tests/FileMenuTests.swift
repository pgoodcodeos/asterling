import Testing

@testable import ASterling

@MainActor @Test func fileMenuMatchesWorkerCommands() async throws {
    let client = try CoreClient()
    defer { client.close(wait: true) }

    let response: Object = try await withCheckedThrowingContinuation { continuation in
        client.send(["action": "commands"]) { continuation.resume(with: $0) }
    }
    let menus = try #require(response["menus"] as? [String: [Object]])
    let commands = try #require(menus["File"]).map(DesktopCommand.init)
    #expect(FileMenu.titles == commands.map(\.title))
}
