import AppKit
import SwiftUI

@MainActor final class AppDelegate: NSObject, NSApplicationDelegate {
    var openFiles: ((URL) -> Void)?
    var close: (() -> Void)?
    private var pending: [URL] = []

    func application(_ application: NSApplication, open urls: [URL]) {
        if let openFiles { urls.forEach(openFiles) } else { pending.append(contentsOf: urls) }
    }

    func connect(to model: DesktopModel) {
        openFiles = { [weak model] in model?.open($0) }

        close = { [weak model] in model?.close() }

        pending.forEach { model.open($0) }

        pending.removeAll()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func applicationWillTerminate(_ notification: Notification) { close?() }
}

@main struct ASterlingApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var delegate
    @StateObject private var model = DesktopModel()

    var body: some Scene {
        Window("ASterling Finance", id: "ledger") { LedgerView(model: model).onAppear { delegate.connect(to: model) } }
            .defaultSize(width: 1230, height: 800).defaultLaunchBehavior(.presented).commands {
                CommandMenu("File") { menu("File") }

                CommandMenu("Accounts") { menu("Accounts") }

                CommandMenu("Transactions") { menu("Transactions") }

                CommandMenu("Reports") { menu("Reports") }

                CommandMenu("Manage") { menu("Manage") }

                CommandGroup(replacing: .help) { menu("Help") }
            }
    }

    @ViewBuilder private func menu(_ title: String) -> some View {
        let details = title == "Transactions" ? model.selectedEntryDetails : []
        ForEach(model.menus[title] ?? []) { command in
            switch command.title {
            case "New Database…": menuButton(command).keyboardShortcut("n")
            case "Open…": menuButton(command).keyboardShortcut("o")
            case "New Transaction…":
                Button("New Transaction", action: model.focusNewTransaction).keyboardShortcut(
                    "n", modifiers: [.command, .shift]
                ).disabled(!model.canStartTransaction)
                Button("New Transaction in Form…", action: model.openTransactionForm)
                    .disabled(!model.canStartTransaction)
            case "Search All Transactions…": menuButton(command).keyboardShortcut("f")
            case "Undo Last Ordinary Change": menuButton(command).keyboardShortcut("z", modifiers: [.command, .option])
            case "Business Profit & Loss…" where model.businessDefault:
                menuButton(command).keyboardShortcut("r", modifiers: [.command, .shift])
            default:
                menuButton(
                    command,
                    title: command.action == "ledger.split" && details.count == 1 ? details[0].splitActionTitle : nil
                ).disabled(!model.commandAvailable(command, for: details))
            }
        }
    }

    private func menuButton(_ command: DesktopCommand, title: String? = nil) -> some View {
        Button(title ?? command.title) { model.invoke(command) }.disabled(
            model.busy || model.workflow != nil || model.inlineTransaction != nil)
    }
}
