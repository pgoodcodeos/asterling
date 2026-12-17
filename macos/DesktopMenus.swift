import SwiftUI

func menuTitlePrecedes(_ lhs: String, _ rhs: String) -> Bool {
    let ellipsis = CharacterSet(charactersIn: "…")
    return lhs.trimmingCharacters(in: ellipsis)
        .localizedStandardCompare(rhs.trimmingCharacters(in: ellipsis)) == .orderedAscending
}

enum DesktopMenuLayout: String, CaseIterable {
    case accounts = "Accounts", transactions = "Transactions", reports = "Reports", manage = "Manage", help = "Help"
}

struct DesktopMenus {
    let fileCommands: [String: DesktopCommand]
    let bookkeepingUndo: DesktopCommand?
    private let grouped: [DesktopMenuLayout: [[DesktopCommand]]]

    init(_ response: [String: [Object]] = [:]) {
        let files = response["File", default: []].map(DesktopCommand.init)
        fileCommands = Dictionary(files.map { ($0.title, $0) }, uniquingKeysWith: { first, _ in first })
        bookkeepingUndo = files.first { $0.action == "files.undo" }
        grouped = Dictionary(uniqueKeysWithValues: DesktopMenuLayout.allCases.map { layout in
            let commands = response[layout.rawValue, default: []].map(DesktopCommand.init)
                .filter { $0.action != "manage.about" }
            let sections = Dictionary(grouping: commands, by: \.section)
            let groups = sections.keys.sorted().map { index in
                sections[index, default: []].sorted { menuTitlePrecedes($0.title, $1.title) }
            }
            return (layout, groups)
        })
    }

    func groups(for layout: DesktopMenuLayout, details: [LedgerDetails] = [],
                business: Bool = true, moreActionsOnly: Bool = false) -> [[DesktopCommand]] {
        var groups = grouped[layout, default: []]
        if !business || moreActionsOnly {
            groups = groups.map { commands in
                commands.filter { (business || !$0.requiresBusiness) && (!moreActionsOnly || $0.moreActions) }
            }.filter { !$0.isEmpty }
        }

        if layout == .transactions, details.count == 1,
            let index = groups.firstIndex(where: { $0.contains { $0.action == "ledger.split" } })
        {
            groups[index].sort { menuTitlePrecedes($0.displayTitle(for: details), $1.displayTitle(for: details)) }
        }

        return groups
    }
}

struct MenuGroups<Item, ID: Hashable, Content: View>: View {
    let groups: [[Item]]
    let id: KeyPath<Item, ID>
    var submenu: KeyPath<Item, String?>? = nil
    @ViewBuilder let item: (Item) -> Content

    var body: some View {
        ForEach(groups.indices, id: \.self) { index in
            if index > groups.startIndex { Divider() }

            let group = groups[index]
            if let submenu, let title = group.first?[keyPath: submenu] {
                Menu(title) {
                    ForEach(group, id: id, content: item)
                }.menuOrder(.fixed)
            } else {
                ForEach(group, id: id, content: item)
            }
        }
    }
}

struct FileMenu: View {
    // SwiftUI installs the File menu before the worker returns its commands.
    static let opening = ["New Database…", "Open…", "Startup Database…"]
    static let documentGroups = [
        ["Save As…"],
        ["Import File…", "Undo Last Import…"],
        ["Export All Non-Equity Accounts to CSV…", "Export Current Account to CSV…", "Export Current Account to QFX…"],
        ["Back Up Database…", "Check & Repair Database…", "Restore Database…"]
    ]
    private static let shortcuts = ["New Database…": KeyboardShortcut("n"), "Open…": KeyboardShortcut("o")]

    let groups: [[String]]
    @ObservedObject var model: DesktopModel

    var body: some View {
        MenuGroups(groups: groups, id: \.self) { title in
            let command = model.menus.fileCommands[title]
            Button(title) {
                if let command { model.invoke(command) }
            }.keyboardShortcut(Self.shortcuts[title]).disabled(command.map(model.canInvoke) != true)
        }
    }
}

struct BookkeepingUndo: View {
    @ObservedObject var model: DesktopModel

    var body: some View {
        let command = model.menus.bookkeepingUndo
        Button(command?.title ?? "Undo Last Ordinary Change") {
            if let command { model.invoke(command) }
        }.keyboardShortcut("z", modifiers: [.command, .option])
            .disabled(command.map(model.canInvoke) != true)
    }
}

struct DesktopMenu: View {
    let layout: DesktopMenuLayout
    @ObservedObject var model: DesktopModel

    var body: some View {
        let details = layout == .transactions ? model.selectedEntryDetails : []
        let groups = model.menus.groups(for: layout, details: details, business: !model.business.isEmpty)
        if layout == .help && !groups.isEmpty { Divider() }

        MenuGroups(groups: groups, id: \.id, submenu: \.submenu) { command in
            switch command.action {
            case "ledger.new_transaction":
                Button("Focus Transaction Entry Row", action: model.focusNewTransaction).keyboardShortcut(
                    "n", modifiers: [.command, .shift]
                ).disabled(!model.canStartTransaction)
                Button("New Transaction…", action: model.openTransactionForm)
                    .disabled(!model.canStartTransaction)
            case "ledger.search": menuButton(command).keyboardShortcut("f")
            case "equity.register": menuButton(command, title: "Equity Accounts")
            case "reports.run" where model.businessDefault && command.context["mode"] as? String == "profit":
                menuButton(command).keyboardShortcut("r", modifiers: [.command, .shift])
            default:
                menuButton(command, title: command.displayTitle(for: details))
                    .disabled(!model.commandAvailable(command, for: details))
            }
        }
    }

    private func menuButton(_ command: DesktopCommand, title: String? = nil) -> some View {
        Button(title ?? command.title) { model.invoke(command) }.disabled(!model.canInvoke(command))
    }
}

extension DesktopCommand {
    func displayTitle(for details: [LedgerDetails]) -> String {
        action == "ledger.split" && details.count == 1 ? details[0].splitActionTitle : title
    }
}
