import SwiftUI

struct LedgerView: View {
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
            model.path.isEmpty ? "" : URL(fileURLWithPath: model.path).lastPathComponent
        ).frame(minWidth: 960, minHeight: 575).toolbarBackgroundVisibility(.hidden, for: .windowToolbar).toolbar {
            ToolbarItemGroup(placement: .primaryAction) {
                Button("Import", systemImage: "square.and.arrow.down") { model.request("imports.file") }.disabled(
                    actionsDisabled)
                Button("Transfer", systemImage: "arrow.left.arrow.right") { model.request("ledger.transfer") }.disabled(
                    actionsDisabled || !model.canTransfer)
                Button("New Transaction", systemImage: "plus", action: model.focusNewTransaction).disabled(
                    actionsDisabled || model.account == nil
                ).help("Focus the new transaction row (⇧⌘N)")
            }
        }.sheet(item: $model.workflow, onDismiss: model.workflowDidDismiss) { workflow in
            WorkflowView(model: model, workflow: workflow).id(workflow.id)
        }.alert(
            "ASterling Finance",
            isPresented: Binding(
                get: { model.error != nil && model.workflow == nil }, set: { if !$0 { model.error = nil } })
        ) {
            Button("OK") { model.error = nil }
        } message: {
            Text(model.error ?? "")
        }.task { model.start() }
    }

    private var detail: some View {
        let selection = model.selectedEntryDetails
        let isLinkedTransfer = selection.count == 1 && selection[0].transfer
        let isSplitAllocation = selection.count == 1 && selection[0].splitAllocation
        return VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .firstTextBaseline) {
                Text(model.account?.name ?? "Transactions").font(.largeTitle.weight(.semibold)).lineLimit(1)
                    .truncationMode(.tail).help(model.account?.name ?? "Transactions")
                Spacer()
                if let account = model.account {
                    HStack(spacing: 8) {
                        Text(account.balanceCaption).foregroundStyle(.secondary)
                        Text(account.displayBalance).font(.title3.weight(.semibold)).monospacedDigit()
                    }.fixedSize().help("Pending entries count toward the balance. Voided entries have no effect on it.")
                    Button("Reconcile…") { model.request("ledger.reconcile") }.fixedSize().disabled(
                        actionsDisabled || account.archived)
                }
            }

            if model.account != nil { filters }

            ledgerContent

            HStack {
                if model.historicalLedger {
                    Button("Newest Transactions") { model.request("ledger") }.disabled(actionsDisabled)
                }

                if model.olderLedgerCursor != nil {
                    Button("Older Transactions", action: model.showOlderTransactions).disabled(actionsDisabled)
                }

                Spacer()
                if model.busy { ProgressView().controlSize(.small) }

                Button(isSplitAllocation ? "Edit Original Split…" : "Edit") {
                    if let id = model.selectedTransactions.first { model.edit(id) }
                }.disabled(actionsDisabled || selection.count != 1 || isLinkedTransfer).help(
                    isLinkedTransfer
                        ? "To change a linked transfer, delete it and record it again."
                        : isSplitAllocation
                            ? "Open the split that created this allocation." : "Edit the selected transaction.")
                moreActions(for: selection)
                Button("Delete", role: .destructive) { model.request("ledger.delete_transactions") }.disabled(
                    actionsDisabled || selection.isEmpty || selection.contains(where: \.splitAllocation))
            }
        }.padding(16)
    }

    private var ledgerContent: some View {
        let emptyLedger = !model.ledger.isEmpty && (model.ledger["rows"] as? [[String]] ?? []).isEmpty
        return VStack(spacing: 0) {
            if model.account == nil && !model.busy {
                ContentUnavailableView {
                    Label("No Accounts", systemImage: "wallet.bifold")
                } description: {
                    Text("Create an account or import a statement.")
                } actions: {
                    Button("New Account") { model.request("ledger.account") }
                }
            } else if emptyLedger, let account = model.account {
                QuickEntry(model: model, draft: model.draft, standalone: true).id(account.id)
                Group {
                    if model.isFiltering {
                        ContentUnavailableView {
                            Label("No Matching Transactions", systemImage: "magnifyingglass")
                        } actions: {
                            Button("Clear Filters", action: model.clearFilters)
                        }.disabled(model.busy)
                    } else {
                        ContentUnavailableView(
                            "No Transactions", systemImage: "list.bullet.rectangle",
                            description: Text("Complete the entry row and press Return to add one."))
                    }
                }.frame(maxHeight: .infinity)
            } else {
                NativeTable(
                    data: model.ledger, selected: model.selectedTransactions, focus: model.revealed,
                    fitLedgerColumns: true, draftModel: model,
                    navigateToDraft: !model.historicalLedger && !model.isFiltering,
                    select: { model.selectedTransactions = $0 }, activate: model.edit)
            }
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
        let commands = model.menus["Transactions"] ?? []
        let transactionActions = commands.filter {
            ["ledger.split", "ledger.attachment", "ledger.flags", "ledger.bulk"].contains($0.action)
        }

        return Menu("More Actions") {
            ForEach(transactionActions) { command in
                Button(
                    command.action == "ledger.split" && details.count == 1 ? details[0].splitActionTitle : command.title
                ) { model.invoke(command) }.disabled(!model.commandAvailable(command, for: details))
            }

            Divider()
            Button("New Transaction in Form…") { model.request("ledger.new_transaction") }.disabled(
                model.account == nil)
        }.fixedSize().disabled(actionsDisabled || model.account == nil)
    }
}
