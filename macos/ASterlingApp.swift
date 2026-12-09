import AppKit
import SwiftUI

@MainActor final class AppDelegate: NSObject, NSApplicationDelegate {
    private weak var model: DesktopModel?
    private var pending: [URL] = []

    func application(_ application: NSApplication, open urls: [URL]) {
        if let model { urls.forEach(model.open) } else { pending.append(contentsOf: urls) }
    }

    func connect(to model: DesktopModel) {
        self.model = model
        pending.forEach(model.open)
        pending.removeAll()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func applicationWillTerminate(_ notification: Notification) { model?.close() }
}

@main struct ASterlingApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var delegate
    @StateObject private var model = DesktopModel()

    var body: some Scene {
        Window("ASterling Finance", id: "ledger") { LedgerView(model: model).onAppear { delegate.connect(to: model) } }
            .defaultSize(width: 1230, height: 800).defaultLaunchBehavior(.presented).commands {
                CommandGroup(replacing: .appInfo) { aboutButton }

                CommandGroup(replacing: .newItem) { FileMenu(model: model) }

                CommandMenu("Accounts") { DesktopMenu(title: "Accounts", model: model) }

                CommandMenu("Transactions") { DesktopMenu(title: "Transactions", model: model) }

                CommandMenu("Reports") { DesktopMenu(title: "Reports", model: model) }

                CommandMenu("Manage") { DesktopMenu(title: "Manage", model: model) }

                CommandGroup(replacing: .help) {
                    aboutButton
                    DesktopMenu(title: "Help", model: model)
                }
            }
    }

    private var aboutButton: some View {
        Button("About ASterling Finance") {
            var options: [NSApplication.AboutPanelOptionKey: Any] = [
                .credits: NSAttributedString(string: "Licensed under the Apache License 2.0.")
            ]
            let bundle = Bundle.main
            let releaseVersion = bundle.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String
            if let buildVersion = bundle.object(forInfoDictionaryKey: "CFBundleVersion") as? String,
                buildVersion == releaseVersion
            {
                options[.version] = ""
            }

            NSApplication.shared.orderFrontStandardAboutPanel(options: options)
        }
    }
}

struct FileMenu: View {
    // SwiftUI installs the File menu before the worker returns its commands.
    static let titles = [
        "New Database…", "New Business Database…", "Open…", "Save As…", "Back Up Database…", "Restore Database…",
        "Check & Repair Database…", "Import File…", "Undo Last Import…", "Undo Last Ordinary Change",
        "Export Current Account to CSV…", "Export All Accounts to CSV…", "Export Current Account to QFX…"
    ]
    private static let shortcuts: [String: KeyboardShortcut] = [
        "New Database…": KeyboardShortcut("n"), "Open…": KeyboardShortcut("o"),
        "Undo Last Ordinary Change": KeyboardShortcut("z", modifiers: [.command, .option])
    ]

    @ObservedObject var model: DesktopModel

    var body: some View {
        let commands = model.menus["File", default: []]
        ForEach(Self.titles, id: \.self) { title in
            let command = commands.first { $0.title == title }
            Button(title) {
                if let command { model.invoke(command) }
            }.keyboardShortcut(Self.shortcuts[title]).disabled(command == nil || !model.canInvokeMenuCommand)
        }
    }
}

private struct DesktopMenu: View {
    let title: String
    @ObservedObject var model: DesktopModel

    var body: some View {
        let details = title == "Transactions" ? model.selectedEntryDetails : []
        ForEach(model.menus[title, default: []]) { command in
            switch command.action {
            case "ledger.new_transaction":
                Button("New Transaction", action: model.focusNewTransaction).keyboardShortcut(
                    "n", modifiers: [.command, .shift]
                ).disabled(!model.canStartTransaction)
                Button("New Transaction in Form…", action: model.openTransactionForm)
                    .disabled(!model.canStartTransaction)
            case "ledger.search": menuButton(command).keyboardShortcut("f")
            case "reports.run" where model.businessDefault && command.context["mode"] as? String == "profit":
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
        Button(title ?? command.title) { model.invoke(command) }.disabled(!model.canInvokeMenuCommand)
    }
}
