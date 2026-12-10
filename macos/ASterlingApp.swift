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

                CommandGroup(replacing: .newItem) { FileMenu(groups: [FileMenu.opening], model: model) }

                CommandGroup(after: .saveItem) { FileMenu(groups: FileMenu.documentGroups, model: model) }

                CommandGroup(after: .undoRedo) { BookkeepingUndo(model: model) }

                CommandMenu("Accounts") { DesktopMenu(layout: .accounts, model: model) }

                CommandMenu("Transactions") { DesktopMenu(layout: .transactions, model: model) }

                CommandMenu("Reports") { DesktopMenu(layout: .reports, model: model) }

                CommandMenu("Manage") { DesktopMenu(layout: .manage, model: model) }

                CommandGroup(replacing: .help) {
                    aboutButton
                    DesktopMenu(layout: .help, model: model)
                }
            }
    }

    private var aboutButton: some View {
        Button("About ASterling Finance") {
            let paragraph = NSMutableParagraphStyle()
            paragraph.alignment = .center
            var options: [NSApplication.AboutPanelOptionKey: Any] = [
                .credits: NSAttributedString(string: """
                    Licensed under the Apache License 2.0.

                    This program is provided “as is,”
                    without any warranty.
                    """, attributes: [.paragraphStyle: paragraph])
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
