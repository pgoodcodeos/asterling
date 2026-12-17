import SwiftUI

func menuTitlePrecedes(_ lhs: String, _ rhs: String) -> Bool {
    let ellipsis = CharacterSet(charactersIn: "…")
    return lhs.trimmingCharacters(in: ellipsis)
        .localizedStandardCompare(rhs.trimmingCharacters(in: ellipsis)) == .orderedAscending
}

enum DesktopMenuLayout: String, CaseIterable {
    case accounts = "Accounts", transactions = "Transactions", reports = "Reports", manage = "Manage", help = "Help"
}

struct DesktopMenuSection: Identifiable {
    let id: Int
    var commands: [DesktopCommand]
    var submenu: String? { commands.first?.submenu }
}

struct DesktopMenus {
    let fileOpeningCommands: [String: DesktopCommand]
    let fileDocumentGroups: [DesktopMenuSection]
    let bookkeepingUndo: DesktopCommand?
    private let allGroups: [DesktopMenuLayout: [DesktopMenuSection]]
    private let personalGroups: [DesktopMenuLayout: [DesktopMenuSection]]
    private let allMoreActions: [DesktopMenuSection]
    private let personalMoreActions: [DesktopMenuSection]

    init(_ response: [String: [Object]] = [:]) {
        let files = response["File", default: []].map(DesktopCommand.init)
        let opening = files.filter { !$0.requiresDatabase }
        fileOpeningCommands = Dictionary(opening.map { ($0.action, $0) }, uniquingKeysWith: { first, _ in first })
        bookkeepingUndo = files.first { $0.action == "files.undo" }
        fileDocumentGroups = Self.sections(files.filter { $0.requiresDatabase && $0.action != "files.undo" })

        let groups = Dictionary(uniqueKeysWithValues: DesktopMenuLayout.allCases.map { layout in
            let commands = response[layout.rawValue, default: []].map(DesktopCommand.init)
                .filter { $0.action != "manage.about" }
            return (layout, Self.sections(commands))
        })
        allGroups = groups
        personalGroups = groups.mapValues { Self.filter($0) { !$0.requiresBusiness } }

        let more = Self.filter(groups[.transactions, default: []]) { $0.moreActions }
        allMoreActions = more
        personalMoreActions = Self.filter(more) { !$0.requiresBusiness }
    }

    private static func sections(_ commands: [DesktopCommand]) -> [DesktopMenuSection] {
        let sections = Dictionary(grouping: commands, by: \.section)
        return sections.sorted { $0.key < $1.key }.map { section, commands in
            DesktopMenuSection(id: section, commands: commands.sorted { menuTitlePrecedes($0.title, $1.title) })
        }
    }

    private static func filter(_ groups: [DesktopMenuSection],
                               including matches: (DesktopCommand) -> Bool) -> [DesktopMenuSection] {
        groups.compactMap { group in
            let commands = group.commands.filter(matches)
            return commands.isEmpty ? nil : DesktopMenuSection(id: group.id, commands: commands)
        }
    }

    func groups(for layout: DesktopMenuLayout, business: Bool = true,
                splitTitle: String? = nil) -> [DesktopMenuSection] {
        let groups = business ? allGroups[layout, default: []] : personalGroups[layout, default: []]
        return Self.withSplitTitle(splitTitle, in: groups)
    }

    func moreActions(business: Bool, splitTitle: String?) -> [DesktopMenuSection] {
        Self.withSplitTitle(splitTitle, in: business ? allMoreActions : personalMoreActions)
    }

    private static func withSplitTitle(_ splitTitle: String?, in groups: [DesktopMenuSection]) -> [DesktopMenuSection] {
        guard let splitTitle,
            let index = groups.firstIndex(where: { $0.commands.contains { $0.action == "ledger.split" } })
        else { return groups }

        var groups = groups
        groups[index].commands.sort {
            menuTitlePrecedes($0.displayTitle(splitTitle: splitTitle), $1.displayTitle(splitTitle: splitTitle))
        }
        return groups
    }
}

struct MenuSections<Content: View>: View {
    let groups: [DesktopMenuSection]
    @ViewBuilder let item: (DesktopCommand) -> Content

    var body: some View {
        ForEach(groups) { group in
            if group.id != groups.first?.id { Divider() }

            if let title = group.submenu {
                Menu(title) {
                    ForEach(group.commands, content: item)
                }.menuOrder(.fixed)
            } else {
                ForEach(group.commands, content: item)
            }
        }
    }
}

struct FileOpeningMenu: View {
    struct OpeningCommand: Identifiable {
        let id: String
        let title: String
        var shortcut: KeyboardShortcut? = nil
    }

    // SwiftUI installs the File menu before the worker returns its commands.
    static let opening = [
        OpeningCommand(id: "files.new", title: "New Database…", shortcut: KeyboardShortcut("n")),
        OpeningCommand(id: "files.open", title: "Open…", shortcut: KeyboardShortcut("o")),
        OpeningCommand(id: "files.startup", title: "Startup Database…"),
    ]

    @ObservedObject var model: DesktopModel

    var body: some View {
        ForEach(Self.opening) { item in
            let command = model.menus.fileOpeningCommands[item.id]
            Button(command?.title ?? item.title) {
                if let command { model.invoke(command) }
            }.keyboardShortcut(item.shortcut).disabled(command.map(model.canInvoke) != true)
        }
    }
}

struct FileDocumentMenu: View {
    @ObservedObject var model: DesktopModel

    var body: some View {
        MenuSections(groups: model.menus.fileDocumentGroups) { command in
            desktopCommandButton(command, model: model)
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
        let splitTitle = details.count == 1 ? details[0].splitActionTitle : nil
        let groups = model.menus.groups(for: layout, business: !model.business.isEmpty, splitTitle: splitTitle)
        MenuSections(groups: groups) { command in
            if command.action == "ledger.new_transaction" {
                Button(command.title, action: model.focusNewTransaction)
                    .keyboardShortcut("n", modifiers: [.command, .shift]).disabled(!model.canStartTransaction)
                Button("New Transaction…", action: model.openTransactionForm)
                    .disabled(!model.canStartTransaction)
            } else {
                desktopCommandButton(command, model: model, details: details, splitTitle: splitTitle)
                    .keyboardShortcut(shortcut(for: command))
            }
        }
    }

    private func shortcut(for command: DesktopCommand) -> KeyboardShortcut? {
        if command.action == "ledger.search" { return KeyboardShortcut("f") }
        if model.businessDefault && command.action == "reports.run" && command.context["mode"] as? String == "profit" {
            return KeyboardShortcut("r", modifiers: [.command, .shift])
        }
        return nil
    }
}

@MainActor func desktopCommandButton(_ command: DesktopCommand, model: DesktopModel, details: [LedgerDetails] = [],
                                     splitTitle: String? = nil) -> some View {
    Button(command.displayTitle(splitTitle: splitTitle)) { model.invoke(command) }
        .disabled(!model.canInvoke(command, for: details))
}

extension DesktopCommand {
    func displayTitle(splitTitle: String?) -> String {
        action == "ledger.split" ? splitTitle ?? title : title
    }
}
