import Accessibility
import SwiftUI

struct LedgerView: View {
    private static let saveMessage = String(localized: "Transaction saved")

    @ObservedObject var model: DesktopModel

    private var editing: Bool { model.inlineTransaction != nil }

    private var actionsDisabled: Bool { model.busy || editing }

    private var accountGroups: [(type: String, accounts: [LedgerAccount])] {
        let order = ["Checking", "Savings", "Cash", "Credit Card", "Loan", "Other"]
        let groups = Dictionary(grouping: model.accounts, by: \.groupType)
        let types = order + Set(groups.keys).subtracting(order).sorted()
        return types.compactMap { type in groups[type].map { (type, $0) } }
    }

    var body: some View {
        Group {
            if model.path.isEmpty {
                welcome
            } else {
                ledgerView
            }
        }.frame(minWidth: 960, minHeight: 575).sheet(item: $model.workflow, onDismiss: model.workflowDidDismiss) {
            workflow in WorkflowView(model: model, workflow: workflow).id(workflow.id)
        }.alert(
            "ASterling Finance",
            isPresented: Binding(
                get: { model.error != nil && model.workflow == nil }, set: { if !$0 { model.dismissError() } })
        ) {
            Button("OK", action: model.dismissError)
        } message: {
            Text(model.error ?? "")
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
        NavigationSplitView {
            VStack(alignment: .leading, spacing: 0) {
                HStack {
                    Text("Accounts").font(.system(size: 15, weight: .semibold))
                    Spacer()
                    Button {
                        model.request("ledger.account")
                    } label: {
                        Image(systemName: "plus")
                    }.buttonStyle(.borderless).accessibilityLabel("New Account").help("New Account").disabled(
                        actionsDisabled)
                }.padding(14)
                List(selection: Binding(get: { model.selectedAccount }, set: model.selectAccount)) {
                    ForEach(accountGroups, id: \.type) { group in
                        Section(group.type) {
                            ForEach(group.accounts) { account in
                                VStack(alignment: .leading, spacing: 4) {
                                    Text(account.archived ? "\(account.name) · Archived" : account.name).font(
                                        .system(size: 14, weight: .medium)
                                    ).lineLimit(1)
                                    Text(account.balance).font(.system(size: 13)).monospacedDigit().frame(
                                        maxWidth: .infinity, alignment: .trailing)
                                }.padding(.vertical, 4).tag(account.id).contextMenu {
                                    Button("Edit Account…") {
                                        model.request(
                                            "ledger.account", context: ["editing": true, "account": account.id])
                                    }

                                    Button("Archive Account…") {
                                        model.request("ledger.archive", context: ["account": account.id])
                                    }
                                }
                            }
                        }
                    }
                }.disabled(actionsDisabled)
                Divider()
                VStack(alignment: .leading, spacing: 7) {
                    ForEach(model.totals, id: \.0) { title, value in
                        HStack {
                            Text(title)
                            Spacer()
                            Text(value).monospacedDigit().minimumScaleFactor(0.8)
                        }.font(title == "Net worth" ? .system(size: 18, weight: .semibold) : .system(size: 16))
                            .lineLimit(1)
                    }
                }.padding(14)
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
        }
    }

    private var detail: some View {
        Group {
            if let account = model.account {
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
        HStack(alignment: .firstTextBaseline) {
            Text(account.name).font(.largeTitle.weight(.semibold)).lineLimit(1).truncationMode(.tail)
                .help(account.name)
            Spacer()
            HStack(spacing: 8) {
                Text(account.balanceCaption).foregroundStyle(.secondary)
                Text(account.displayBalance).font(.title3.weight(.semibold)).monospacedDigit()
            }.fixedSize().help("Pending entries count toward the balance. Voided entries have no effect on it.")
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
                    savedTransactionID: model.saveConfirmation?.transactionID, fitLedgerColumns: true,
                    draftModel: model, navigateToDraft: !model.historicalLedger && !model.isFiltering,
                    select: { model.selectedTransactions = $0 }, activate: model.edit)
            }

            ledgerFooter {
                if !rows.isEmpty { transactionActions }
            }
        }.toolbar {
            ToolbarItemGroup(placement: .primaryAction) {
                Button("Transfer", systemImage: "arrow.left.arrow.right") { model.request("ledger.transfer") }
                    .disabled(actionsDisabled || !model.canTransfer).help("Transfer money between accounts")
                Button("New Transaction", systemImage: "plus", action: model.focusNewTransaction)
                    .disabled(!model.canStartTransaction).help("Focus the transaction entry row (⇧⌘N)")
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
        let isLinkedTransfer = entry?.transfer == true
        let isSplitAllocation = entry?.splitAllocation == true
        return Group {
            Button(isSplitAllocation ? "Edit Original Split…" : "Edit") {
                if let id = model.selectedTransactions.first { model.edit(id) }
            }.disabled(entry == nil || isLinkedTransfer).help(
                isLinkedTransfer
                    ? "To change a linked transfer, delete it and record it again."
                    : isSplitAllocation
                        ? "Open the split that created this allocation." : "Edit the selected transaction.")
            moreActions(for: selection)
            Button("Delete", role: .destructive) { model.request("ledger.delete_transactions") }
                .disabled(selection.isEmpty || selection.contains(where: \.splitAllocation))
        }.disabled(actionsDisabled)
    }

    private var newTransactionForm: some View {
        Button("New Transaction in Form…", action: model.openTransactionForm)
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
                if !filtering {
                    Text("Fill in the entry row and press Return.")
                }
            } actions: {
                HStack(spacing: 10) {
                    if filtering {
                        Button("Clear Filters", action: model.clearFilters)
                            .buttonStyle(.borderedProminent).disabled(actionsDisabled)
                    }

                    newTransactionForm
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

    private func moreActions(for details: [LedgerDetails]) -> some View {
        let groups = model.menus.groups(for: .transactions, details: details).map { commands in
            commands.filter { ["ledger.split", "ledger.attachment", "ledger.flags", "ledger.bulk"].contains($0.action) }
        }.filter { !$0.isEmpty }

        return Menu("More Actions") {
            MenuGroups(groups: groups, id: \.id) { command in
                Button(command.displayTitle(for: details)) { model.invoke(command) }
                    .disabled(!model.commandAvailable(command, for: details))
            }
        }.menuOrder(.fixed).fixedSize().disabled(details.isEmpty)
    }
}
