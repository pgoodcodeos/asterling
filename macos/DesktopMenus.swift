import SwiftUI

func menuTitlePrecedes(_ lhs: String, _ rhs: String) -> Bool {
    let ellipsis = CharacterSet(charactersIn: "…")
    return lhs.trimmingCharacters(in: ellipsis)
        .localizedStandardCompare(rhs.trimmingCharacters(in: ellipsis)) == .orderedAscending
}

enum DesktopMenuLayout: String, CaseIterable {
    case accounts = "Accounts", transactions = "Transactions", reports = "Reports", manage = "Manage", help = "Help"

    private var sections: [[String]] {
        switch self {
        case .accounts:
            return [
                ["ledger.account", "ledger.transfer", "equity.register"],
                ["property.register", "property.account", "property.acquire"],
                ["ledger.archive", "ledger.delete_account"]
            ]
        case .transactions:
            return [
                ["ledger.new_transaction", "manage.owner_expense", "assets.owner_contribution", "assets.record",
                    "equity.assign"],
                ["documents.list", "documents.new", "billing.new", "billing.drafts", "settlements.list"],
                ["adjustments.post", "adjustments.reverse"],
                ["ledger.search", "ledger.edit_transaction", "ledger.bulk", "ledger.split", "ledger.delete_transactions"],
                ["ledger.reconcile", "ledger.undo_reconciliation"], ["ledger.flags"],
                ["assets.details", "ledger.attachment"],
                ["property.acquire", "property.bulk", "property.link_activity", "property.link_disposal", "property.related"]
            ]
        case .reports:
            return [
                ["profit", "cash_profit", "month_end", "owner_equity"],
                ["profit_trend", "financial_position", "business_cash", "marketplace_settlement", "tax_review", "journal"],
                ["trial_balance", "general_ledger", "handoff.asset_rollforward",
                    "handoff.marketplace_comparison", "handoff.accountant_package"],
                ["register", "rollforward", "tax"], ["balance"], ["cash", "trend", "budget"], ["breakdown"], ["custom"]
            ]
        case .manage:
            return [
                ["manage.business", "manage.roles", "manage.marketplace", "parties.list", "billing.taxes"],
                ["manage.classifications", "manage.new_classification", "manage.payees", "manage.forget_payee",
                    "manage.monthly_budget"],
                ["controls.periods", "controls.history"],
                ["manage.rule"], ["manage.duplicates", "manage.verify_transfers"],
                ["manage.local_data", "manage.log_retention"]
            ]
        case .help:
            return [["manage.manual"]]
        }
    }

    func groups(_ commands: [DesktopCommand]) -> [[DesktopCommand]] {
        let sections = sections
        let grouped = Dictionary(grouping: commands) { command in
            let key = self == .reports ? command.context["mode"] as? String ?? command.action : command.action
            return sections.firstIndex { $0.contains(key) } ?? sections.count
        }
        return grouped.keys.sorted().map { index in
            grouped[index, default: []].sorted { menuTitlePrecedes($0.title, $1.title) }
        }
    }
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
            return (layout, layout.groups(commands))
        })
    }

    func groups(for layout: DesktopMenuLayout, details: [LedgerDetails] = [],
                business: Bool = true) -> [[DesktopCommand]] {
        var groups = grouped[layout, default: []]
        if !business {
            groups = groups.map { $0.filter { !$0.requiresBusiness } }.filter { !$0.isEmpty }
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
    @ViewBuilder let item: (Item) -> Content

    var body: some View {
        ForEach(groups.indices, id: \.self) { index in
            if index > groups.startIndex { Divider() }

            ForEach(groups[index], id: id, content: item)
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

        MenuGroups(groups: groups, id: \.id) { command in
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
