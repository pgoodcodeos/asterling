import Accessibility
import SwiftUI

struct LedgerView: View {
    private static let saveMessage = String(localized: "Transaction saved")
    private static let assetAccountTypes = ["Tangible Asset", "Intangible Asset"]

    @ObservedObject var model: DesktopModel
    @State private var accountsExpanded = true
    @State private var assetsExpanded = false

    private var editing: Bool { model.inlineTransaction != nil }

    private var actionsDisabled: Bool { model.busy || editing }

    private func accountGroups(_ groups: [String: [LedgerAccount]]) -> [(type: String, accounts: [LedgerAccount])] {
        let order = ["Checking", "Savings", "Cash", "Credit Card", "Loan", "Other"]
        let types = order + Set(groups.keys).subtracting(order).subtracting(Self.assetAccountTypes).sorted()
        return types.compactMap { type in groups[type].map { (type, $0) } }
    }

    var body: some View {
        Group {
            if model.path.isEmpty {
                welcome
            } else {
                ledgerView
            }
        }.frame(minWidth: 960, minHeight: 575).sheet(
            isPresented: Binding(get: { model.workflow != nil }, set: { if !$0 { model.dismiss() } }),
            onDismiss: model.workflowDidDismiss
        ) {
            WorkflowSheet(model: model)
        }.alert(
            "ASterling Finance",
            isPresented: Binding(
                get: { model.error != nil && model.workflow == nil }, set: { if !$0 { model.dismissError() } })
        ) {
            Button("OK", action: model.dismissError)
        } message: {
            Text(model.error ?? "")
        }.alert("Save changes to this transaction?", isPresented: $model.showInlineEditConfirmation) {
            Button("Save", action: model.saveInlineEdit)
            Button("Discard Changes", role: .destructive, action: model.cancelInlineEdit)
            Button("Keep Editing", role: .cancel) {}
        }.task { model.start() }.task(id: model.saveConfirmation?.id) { [confirmation = model.saveConfirmation] in
            guard let confirmation, !Task.isCancelled else { return }

            AccessibilityNotification.Announcement(Self.saveMessage).post()
            try? await Task.sleep(for: .seconds(2))
            if !Task.isCancelled { model.clearSaveConfirmation(confirmation.id) }
        }
    }

    private var welcome: some View {
        ContentUnavailableView {
            Label("Welcome to ASterling Finance", systemImage: "wallet.bifold")
        } actions: {
            HStack(spacing: 10) {
                Button("New Database…") { model.request("files.new") }.buttonStyle(.borderedProminent)
                Button("Open Existing Database…") { model.request("files.open") }
            }.disabled(actionsDisabled)
        }.frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private var ledgerView: some View {
        let accountsByType = Dictionary(grouping: model.accounts, by: \.groupType)
        return NavigationSplitView {
            VStack(alignment: .leading, spacing: 0) {
                List(selection: Binding(get: { model.sidebarAccount }, set: model.selectSidebarAccount)) {
                    sidebarHeading("Accounts", expanded: $accountsExpanded) {
                        Button("New Account", systemImage: "plus") { model.request("ledger.account") }
                            .labelStyle(.titleAndIcon).buttonStyle(.bordered)
                    }
                    if accountsExpanded {
                        ForEach(accountGroups(accountsByType), id: \.type) { group in
                            sidebarGroupLabel(group.type)
                            ForEach(group.accounts, id: \.sidebarID) { accountRow($0) }
                        }

                        if !model.equityAccounts.isEmpty {
                            sidebarGroupLabel("Equity")
                            ForEach(model.equityAccounts, id: \.sidebarID) { account in
                                SidebarAccountRow(name: account.name, balance: account.balance,
                                    selected: model.sidebarAccount == account.sidebarID).tag(account.sidebarID)
                            }
                        }
                    }

                    sidebarHeading("Assets", expanded: $assetsExpanded) {
                        Menu {
                            Button("New Asset…") { model.request("property.acquire") }
                            Button("New Asset Account…") {
                                model.request("ledger.account", context: ["asset_account_only": true])
                            }
                        } label: {
                            Label("Add", systemImage: "plus")
                        }.menuStyle(.borderedButton).menuOrder(.fixed).accessibilityLabel("Add to Assets")
                            .help("Add a tracked asset or an asset account")
                    }
                    if assetsExpanded {
                        ForEach(Self.assetAccountTypes, id: \.self) { type in
                            if let accounts = accountsByType[type] {
                                sidebarGroupLabel(type)
                                ForEach(accounts, id: \.sidebarID) { accountRow($0) }
                            }
                        }
                    }
                }.listStyle(.sidebar).disabled(actionsDisabled)
                    .onChange(of: model.sidebarAccount, initial: true) { revealSelectedAccount() }
                    .onChange(of: model.account?.isAssetAccount) { revealSelectedAccount() }
                Divider()
                Button(action: openAssetRegister) {
                    Label("Asset Register", systemImage: "archivebox").frame(maxWidth: .infinity, alignment: .leading)
                }.font(.callout).buttonStyle(.bordered).disabled(actionsDisabled)
                    .help("Browse tracked assets across all accounts")
                    .padding(.horizontal, 14).padding(.vertical, 8)
                Divider()
                VStack(alignment: .leading, spacing: 6) {
                    ForEach(model.totals, id: \.0) { title, value in
                        HStack(alignment: .firstTextBaseline, spacing: 8) {
                            Text(title)
                            Spacer(minLength: 0)
                            Text(value).monospacedDigit().minimumScaleFactor(0.8)
                        }.fontWeight(title == "Net worth" ? .semibold : .regular)
                            .lineLimit(1)
                    }
                }.font(.callout).padding(.horizontal, 14).padding(.vertical, 10)
            }.navigationSplitViewColumnWidth(min: 220, ideal: 254, max: 340)
        } detail: {
            detail
        }.navigationTitle(model.business.isEmpty ? "ASterling Finance" : model.business).navigationSubtitle(
            URL(fileURLWithPath: model.path).lastPathComponent
        ).toolbarBackgroundVisibility(.hidden, for: .windowToolbar).toolbar {
            ToolbarItem(placement: .primaryAction) {
                Button("Import", systemImage: "square.and.arrow.down") { model.request("imports.file") }
                    .disabled(actionsDisabled).help("Import transactions from a statement file")
            }
            ToolbarItemGroup(placement: .primaryAction) {
                Button("Asset Register", systemImage: "archivebox", action: openAssetRegister)
                    .labelStyle(.titleAndIcon).help("Browse tracked assets across all accounts").disabled(actionsDisabled)
                Button("New Asset…", systemImage: "plus.rectangle") {
                    model.request("property.acquire")
                }.labelStyle(.titleAndIcon).help("Add a tracked asset").disabled(actionsDisabled)
            }
        }
    }

    private func sidebarHeading<Action: View>(_ title: String, expanded: Binding<Bool>,
        @ViewBuilder action: () -> Action) -> some View {
        let disclosure = Button {
            expanded.wrappedValue.toggle()
        } label: {
            Label(title, systemImage: expanded.wrappedValue ? "chevron.down" : "chevron.right")
                .font(.body.weight(.bold)).imageScale(.small)
        }.buttonStyle(.borderless).accessibilityValue(expanded.wrappedValue ? "Expanded" : "Collapsed")
        let control = action()

        return ViewThatFits(in: .horizontal) {
            HStack(spacing: 8) {
                disclosure.fixedSize()
                Spacer(minLength: 0)
                control.fixedSize()
            }
            VStack(alignment: .leading, spacing: 4) {
                disclosure
                control
            }
        }.font(.callout).controlSize(.small)
    }

    private func revealSelectedAccount() {
        switch model.sidebarAccount {
        case .ledger where model.account?.isAssetAccount == true: assetsExpanded = true
        case .some: accountsExpanded = true
        case nil: break
        }
    }

    private func sidebarGroupLabel(_ title: String) -> some View {
        Text(title).font(.body.weight(.semibold))
            .accessibilityAddTraits(.isHeader)
    }

    private func accountRow(_ account: LedgerAccount) -> some View {
        SidebarAccountRow(name: account.name, balance: account.balance,
            selected: model.sidebarAccount == account.sidebarID, archived: account.archived)
            .tag(account.sidebarID).contextMenu {
                if account.tracksProperty {
                    Button("View Assets…") {
                        model.request("property.account", context: ["account": account.id])
                    }
                }
                Button("Edit Account…") {
                    model.request("ledger.account", context: ["editing": true, "account": account.id])
                }
                Button(account.archived ? "Restore Account…" : "Archive Account…") {
                    model.request("ledger.archive", context: ["account": account.id, "restore": account.archived])
                }
            }
    }

    private func openAssetRegister() {
        model.request("property.register", context: ["global_register": true])
    }

    private var detail: some View {
        Group {
            if let register = model.equityRegister, let id = register.equityRegisterID {
                EquityLedgerView(model: model, register: register).id(id)
            } else if let account = model.account {
                if model.ledger.isEmpty {
                    VStack(alignment: .leading, spacing: 12) {
                        accountHeader(account) {}
                        unavailableLedger
                    }
                } else {
                    accountLedger(account)
                }
            } else {
                ContentUnavailableView {
                    Label("No Accounts", systemImage: "wallet.bifold")
                } actions: {
                    HStack(spacing: 10) {
                        Button("New Account") { model.request("ledger.account") }.buttonStyle(.borderedProminent)
                        Button("Import Statement…") { model.request("imports.file") }
                    }.disabled(actionsDisabled)
                }.frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }.padding(16)
    }

    private func accountHeader<Actions: View>(
        _ account: LedgerAccount, @ViewBuilder actions: () -> Actions
    ) -> some View {
        ledgerHeader(
            name: account.name, balanceCaption: account.balanceCaption, balance: account.displayBalance,
            balanceHelp: "Pending entries count toward the balance. Voided entries have no effect on it."
        ) {
            if account.tracksProperty {
                Button("View Tracked Assets") {
                    model.request("property.account", context: ["account": account.id])
                }.fixedSize().disabled(actionsDisabled)
                    .help("Browse assets tracked in this account")
            }
            actions()
        }
    }

    private var unavailableLedger: some View {
        Group {
            if model.isLoadingLedger {
                ProgressView("Loading transactions…")
            } else {
                ContentUnavailableView {
                    Label("Transactions Unavailable", systemImage: "list.bullet.rectangle")
                } actions: {
                    Button("Try Again") { model.request("ledger") }
                }
            }
        }.frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private func accountLedger(_ account: LedgerAccount) -> some View {
        let rows = model.ledger["rows"] as? [Any] ?? []
        return VStack(alignment: .leading, spacing: 12) {
            accountHeader(account) {
                Button("Reconcile…") { model.request("ledger.reconcile") }
                    .fixedSize().disabled(actionsDisabled || account.archived)
            }

            filters

            if rows.isEmpty {
                emptyLedger(for: account)
            } else {
                NativeTable(
                    data: model.ledger, selected: model.selectedTransactions, focus: model.revealed,
                    savedTransactionID: model.saveConfirmation?.transactionID, ledgerStyle: true,
                    draftModel: model, navigateToDraft: !model.historicalLedger && !model.isFiltering,
                    select: { model.selectedTransactions = $0 }, activate: model.edit)
            }

            ledgerFooter {
                if !rows.isEmpty { transactionActions }
            }
        }.toolbar {
            ToolbarItem(placement: .primaryAction) {
                Button("Transfer", systemImage: "arrow.left.arrow.right") { model.request("ledger.transfer") }
                    .disabled(actionsDisabled || !model.canTransfer).help("Transfer money between accounts")
            }
        }
    }

    private func ledgerFooter<Actions: View>(@ViewBuilder actions: () -> Actions) -> some View {
        HStack {
            if model.historicalLedger {
                Button("Newest Transactions") { model.request("ledger") }.disabled(actionsDisabled)
            }

            if model.olderLedgerCursor != nil {
                Button("Older Transactions", action: model.showOlderTransactions).disabled(actionsDisabled)
            }

            Spacer()
            if model.saveConfirmation != nil { Text(Self.saveMessage).foregroundStyle(.secondary) }

            if model.busy { ProgressView().controlSize(.small) }

            actions()
        }.frame(minHeight: 20)
    }

    private var transactionActions: some View {
        let selection = model.selectedEntryDetails
        let entry = selection.count == 1 ? selection.first : nil
        let isSplitAllocation = entry?.splitAllocation == true
        return Group {
            Button(isSplitAllocation ? "Edit Original Split…" : "Edit") {
                if let id = model.selectedTransactions.first { model.edit(id) }
            }.disabled(entry?.canEdit != true).help(entry?.editHelp ?? "Select one transaction to edit.")
            moreActions(for: selection, splitTitle: entry?.splitActionTitle)
            Button("Delete", role: .destructive) { model.request("ledger.delete_transactions") }
                .disabled(selection.isEmpty || !selection.allSatisfy(\.canDelete))
        }.disabled(actionsDisabled)
    }

    private var newTransactionForm: some View {
        Button("New Transaction…", action: model.openTransactionForm)
            .disabled(!model.canStartTransaction)
    }

    private func emptyLedger(for account: LedgerAccount) -> some View {
        let filtering = model.isFiltering
        return VStack(spacing: 0) {
            QuickEntry(model: model, draft: model.draft, standalone: true).id(account.id)
            ContentUnavailableView {
                if filtering {
                    Label("No Matching Transactions", systemImage: "magnifyingglass")
                } else {
                    Label("No Transactions", systemImage: "list.bullet.rectangle")
                }
            } description: {
                if !filtering && !account.archived {
                    Text("Fill in the entry row and press Return.")
                }
            } actions: {
                HStack(spacing: 10) {
                    if filtering {
                        Button("Clear Filters", action: model.clearFilters)
                            .buttonStyle(.borderedProminent).disabled(actionsDisabled)
                    }

                    if !account.archived { newTransactionForm }
                }
            }.frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }

    private var filters: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack {
                HStack(spacing: 7) {
                    Image(systemName: "magnifyingglass").foregroundStyle(.secondary).accessibilityHidden(true)
                    TextField("Filter this account", text: Binding(get: { model.query }, set: model.changeQuery))
                        .textFieldStyle(.plain)
                    if !model.query.isEmpty {
                        Button {
                            model.changeQuery("")
                        } label: {
                            Image(systemName: "xmark.circle.fill").foregroundStyle(.secondary)
                        }.buttonStyle(.plain).accessibilityLabel("Clear filter text")
                    }
                }.padding(.horizontal, 8).padding(.vertical, 5).background(
                    .quaternary, in: RoundedRectangle(cornerRadius: 6))
                Picker(
                    "Transaction status",
                    selection: Binding(
                        get: { model.status },
                        set: {
                            model.status = $0
                            model.filter()
                        })
                ) {
                    ForEach(model.statuses, id: \.self) { status in
                        Text(status == "All" ? "All statuses" : status).tag(status)
                    }
                }.labelsHidden().fixedSize()
            }

            if !model.query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && model.effectiveQuery.isEmpty {
                Text("Enter at least 3 characters to filter this account.").font(.caption).foregroundStyle(.secondary)
            }
        }.disabled(editing)
    }

    private func moreActions(for details: [LedgerDetails], splitTitle: String?) -> some View {
        let groups = model.menus.moreActions(business: !model.business.isEmpty, splitTitle: splitTitle)

        return Menu("More Actions") {
            MenuSections(groups: groups) { command in
                desktopCommandButton(command, model: model, details: details, splitTitle: splitTitle)
            }
        }.menuOrder(.fixed).fixedSize().disabled(details.isEmpty)
    }
}

private func ledgerHeader<Actions: View>(
    name: String, balanceCaption: String, balance: String, balanceHelp: String, @ViewBuilder actions: () -> Actions
) -> some View {
    HStack(alignment: .firstTextBaseline) {
        Text(name).font(.largeTitle.weight(.semibold)).lineLimit(1).truncationMode(.tail).help(name)
        Spacer()
        HStack(spacing: 8) {
            Text(balanceCaption).foregroundStyle(.secondary)
            Text(balance).font(.title3.weight(.semibold)).monospacedDigit()
        }.fixedSize().help(balanceHelp)
        actions()
    }
}

struct SidebarAccountRow: View {
    let name: String
    let balance: String
    let selected: Bool
    var archived = false

    @ScaledMetric(relativeTo: .callout) private var minimumNameWidth = 65.0

    var body: some View {
        let displayName = archived ? "\(name) · Archived" : name
        let nameLabel = HStack(spacing: 5) {
            if archived {
                Image(systemName: "archivebox").imageScale(.small).accessibilityHidden(true)
            }

            Text(name).fontWeight(.medium)
        }.accessibilityLabel(displayName)
        let balanceLabel = Text(balance).monospacedDigit().foregroundStyle(selected ? .primary : .secondary)
        ViewThatFits(in: .horizontal) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                nameLabel.lineLimit(1)
                    .frame(minWidth: minimumNameWidth, idealWidth: minimumNameWidth, maxWidth: .infinity,
                        alignment: .leading)
                balanceLabel.fixedSize(horizontal: true, vertical: false)
            }
            VStack(alignment: .leading, spacing: 2) {
                nameLabel.lineLimit(2)
                balanceLabel.lineLimit(1).minimumScaleFactor(0.8).frame(maxWidth: .infinity, alignment: .trailing)
            }
        }.font(.callout).padding(.vertical, 2).contentShape(Rectangle())
            .accessibilityElement(children: .combine).help("\(displayName) · \(balance)")
    }
}

private struct EquityLedgerView: View {
    @ObservedObject var model: DesktopModel
    let register: Workflow
    @State private var selection: Set<Int> = []

    var body: some View {
        let table = register.table ?? [:]
        let ids = table["ids"] as? [Int] ?? []
        let selected = selection.count == 1 ? selection.first.flatMap { ids.contains($0) ? $0 : nil } : nil
        let pageActions = register.buttons.filter { $0.action == "equity.register" && $0.context["equity"] != nil }
        VStack(alignment: .leading, spacing: 12) {
            ledgerHeader(
                name: register.title, balanceCaption: "Posted balance", balance: register.postedBalance,
                balanceHelp: "Includes posted entries."
            ) {
                Menu("Equity Actions") {
                    ForEach(register.buttons.filter { $0.action != "equity.register" }) { command in
                        Button(command.title) { model.invoke(command) }.disabled(!command.enabled)
                    }
                }.fixedSize()
            }

            if ids.isEmpty {
                ContentUnavailableView {
                    Label("No Posted Entries", systemImage: "list.bullet.rectangle")
                } actions: {
                    Button("Record Contribution…", action: recordContribution).buttonStyle(.borderedProminent)
                }.frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                NativeTable(
                    data: table, selected: selection, focus: ids.last, ledgerStyle: true, singleEntrySelection: true,
                    select: { selection = $0 }, activate: openEntry)
            }

            if !pageActions.isEmpty || !ids.isEmpty {
                HStack {
                    ForEach(pageActions) { command in Button(command.title) { model.invoke(command) } }

                    Spacer()
                    if !ids.isEmpty {
                        Button(selected.map { $0 > 0 } == true ? "Show in Ledger" : "Open Entry") {
                            if let selected { openEntry(selected) }
                        }.disabled(selected == nil)
                    }
                }
            }
        }.disabled(model.busy).toolbar {
            if !ids.isEmpty {
                ToolbarItem(placement: .primaryAction) {
                    Button("Record Contribution…", action: recordContribution)
                        .disabled(model.busy).help("Record a cash, asset, or expensed contribution")
                }
            }
        }
    }

    private func recordContribution() {
        guard let equity = register.equityRegisterID else { return }

        model.request("assets.owner_contribution", context: ["equity": equity])
    }

    private func openEntry(_ id: Int) {
        guard let equity = register.equityRegisterID else { return }

        model.request("equity.entry", context: ["transaction": id, "equity": equity])
    }
}
