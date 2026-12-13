import AppKit
import SwiftUI

struct LedgerAccount: Identifiable {
    let id: Int
    let name: String
    let type: String
    let balance: String
    let balanceCaption: String
    let displayBalance: String

    var archived: Bool { type.hasSuffix(" · Archived") }

    var groupType: String { archived ? String(type.dropLast(" · Archived".count)) : type }

    var debitLabel: String { groupType == "Loan" ? "Increase owed" : "Money out" }

    var creditLabel: String { groupType == "Loan" ? "Payment" : "Money in" }
}

struct EquityAccount: Equatable, Identifiable {
    let id: Int
    let name: String
    let balance: String
}

enum SidebarAccount: Hashable {
    case ledger(Int), equity(Int)
}

struct DesktopCommand: Identifiable {
    let title: String
    let action: String
    let context: Object
    let requiresDatabase: Bool
    let requiresBusiness: Bool
    let enabled: Bool
    var id: String { title }

    init(_ object: Object) {
        title = object["title"] as? String ?? ""
        action = object["action"] as? String ?? ""
        context = object["context"] as? Object ?? [:]
        requiresDatabase = object["requires_database"] as? Bool ?? true
        requiresBusiness = object["requires_business"] as? Bool ?? false
        enabled = object["enabled"] as? Bool ?? true
    }
}

struct TransactionSaveConfirmation {
    let id = UUID()
    let transactionID: Int
    var waitsForSheet: Bool
}

struct Workflow: Identifiable {
    let id = UUID()
    let object: Object
    var title: String { object["title"] as? String ?? "" }

    var detail: String { object["detail"] as? String ?? "" }

    var kind: String { object["kind"] as? String ?? "" }

    var equityRegisterID: Int? { object["equity_register_id"] as? Int }

    var postedBalance: String { object["posted_balance"] as? String ?? "" }

    var action: String { object["action"] as? String ?? "" }

    var fields: [Object] { object["fields"] as? [Object] ?? [] }

    var context: Object { object["context"] as? Object ?? [:] }

    var table: Object? { object["table"] as? Object }

    var buttons: [DesktopCommand] { (object["buttons"] as? [Object] ?? []).map(DesktopCommand.init) }
}

@MainActor final class DesktopModel: ObservableObject {
    @Published var accounts: [LedgerAccount] = []
    @Published private(set) var equityAccounts: [EquityAccount] = []
    @Published private(set) var equityRegister: Workflow?
    @Published var selectedAccount: Int?
    @Published var selectedTransactions: Set<Int> = []
    @Published var revealed: Int?
    @Published var ledger: Object = [:]
    @Published var olderLedgerCursor: [Any]?
    @Published var historicalLedger = false
    @Published var query = ""
    @Published var status = "All"
    @Published var statuses = ["All"]
    @Published var path = ""
    @Published var business = ""
    @Published var businessDefault = false
    @Published var totals: [(String, String)] = []
    @Published private(set) var menus = DesktopMenus()
    @Published var workflow: Workflow?
    @Published var error: String?
    @Published private var transactionSave: TransactionSaveConfirmation?
    @Published var busy = false
    @Published private(set) var inlineTransaction: Int?
    @Published private(set) var draftFocusRequest = 0
    @Published private(set) var ledgerNavigationRequest = 0
    let inlineDraft = TransactionDraft()
    private let emptyDraft = TransactionDraft()
    private var accountDrafts: [Int: TransactionDraft] = [:]

    var draft: TransactionDraft {
        guard let selectedAccount else { return emptyDraft }

        if let draft = accountDrafts[selectedAccount] { return draft }

        let draft = TransactionDraft()
        accountDrafts[selectedAccount] = draft
        return draft
    }

    private var client: CoreClient?
    private var pendingFilter: Task<Void, Never>?
    private var ledgerNeedsRefresh = false
    private var ledgerPageContext: Object = [:]
    private var pendingOpen: [URL] = []
    private var startupURLs: [URL] = []
    private var smoke = false
    private var inlineEditVersion: Int?

    init(client: CoreClient? = nil) { self.client = client }

    var account: LedgerAccount? { accounts.first { $0.id == selectedAccount } }

    var sidebarAccount: SidebarAccount? {
        if let id = equityRegister?.equityRegisterID { return .equity(id) }

        return selectedAccount.map(SidebarAccount.ledger)
    }

    var saveConfirmation: TransactionSaveConfirmation? {
        guard let transactionSave, !transactionSave.waitsForSheet else { return nil }

        return transactionSave
    }

    func canInvoke(_ command: DesktopCommand) -> Bool {
        if equityRegister != nil, command.context["account"] == nil {
            switch command.action {
            case "ledger.delete_account", "ledger.reconcile", "ledger.undo_reconciliation": return false
            case "ledger.archive" where command.context["restore"] as? Bool != true: return false
            case "ledger.account" where command.context["editing"] as? Bool == true: return false
            case "files.export" where command.context["mode"] as? String == "qfx": return false
            default: break
            }
        }

        return command.enabled && !busy && workflow == nil && inlineTransaction == nil
            && (!command.requiresDatabase || !path.isEmpty)
            && (!command.requiresBusiness || !business.isEmpty)
    }

    var canStartTransaction: Bool {
        !busy && inlineTransaction == nil && workflow == nil && equityRegister == nil && !ledger.isEmpty
            && account?.archived == false
    }

    var isLoadingLedger: Bool { busy || ledgerNeedsRefresh }

    var effectiveQuery: String {
        let trimmed = query.trimmingCharacters(in: .whitespacesAndNewlines)
        let parts = trimmed.split(separator: ":", maxSplits: 1, omittingEmptySubsequences: false)
        let scoped = parts.count == 2 && ["category", "label", "payee", "memo"].contains(parts[0].lowercased())
        let term = scoped ? parts[1].trimmingCharacters(in: .whitespacesAndNewlines) : trimmed
        return term.count >= 3 ? trimmed : ""
    }

    var context: Object {
        var result: Object = ["query": effectiveQuery, "status": status, "selected": selectedTransactions.sorted()]
        if let selectedAccount {
            result["account"] = selectedAccount
            if account?.archived == true { result["show_archived"] = selectedAccount }
        }

        return result
    }

    func start() {
        guard client == nil else { return }

        let arguments = Array(ProcessInfo.processInfo.arguments.dropFirst())
        smoke = arguments.first == "--smoke-test"
        do { client = try CoreClient() } catch {
            fail(error.localizedDescription)
            return
        }

        let paths = smoke ? Array(arguments.dropFirst().prefix(1)) : arguments.filter { !$0.hasPrefix("-") }
        startupURLs = paths.map { URL(fileURLWithPath: $0) }

        request("commands")
    }

    private func openInitialDatabase() {
        if smoke {
            guard let startupURL = startupURLs.first else {
                fail("The smoke test requires a new database path.")
                return
            }

            request("open", values: ["path": startupURL.path, "create": true])
            return
        }

        for url in startupURLs where !pendingOpen.contains(url) {
            pendingOpen.append(url)
        }

        if let databaseURL = takePendingFile(databaseOnly: true) {
            request("startup", values: ["path": databaseURL.path])
        } else {
            request("startup")
        }
    }

    func open(_ url: URL) {
        if client == nil || busy || workflow != nil || error != nil || inlineTransaction != nil
            || (path.isEmpty && isTransactionFile(url))
        {
            pendingOpen.append(url)
        } else if isTransactionFile(url) {
            request("imports.file", values: ["path": url.path])
        } else {
            request("files.open", values: ["path": url.path])
        }
    }

    private func isTransactionFile(_ url: URL) -> Bool {
        ["qfx", "ofx", "qbo", "csv"].contains(url.pathExtension.lowercased())
    }

    func invoke(_ command: DesktopCommand) {
        guard command.enabled else { return }

        if command.action == "files.export", command.context["mode"] as? String == "current",
            command.context["account"] == nil, let id = equityRegister?.equityRegisterID
        {
            request("equity.export", context: ["equity": id])
            return
        }

        if command.action == "equity.register", command.context["equity"] == nil {
            if let id = equityRegister?.equityRegisterID ?? equityAccounts.first?.id {
                selectSidebarAccount(.equity(id))
            }

            return
        }

        if command.action == "ledger.edit_transaction",
            let id = command.context["transaction"] as? Int
                ?? (selectedTransactions.count == 1 ? selectedTransactions.first : nil)
        {
            edit(id)
            return
        }

        request(command.action, context: command.context)
    }

    func changeQuery(_ value: String) {
        let previous = effectiveQuery
        query = value
        if effectiveQuery != previous { filter() }
    }

    func filter() {
        pendingFilter?.cancel()
        ledgerNeedsRefresh = true
        pendingFilter = Task {
            try? await Task.sleep(for: .milliseconds(180))
            guard !Task.isCancelled else { return }

            pendingFilter = nil
            reloadLedgerIfNeeded()
        }
    }

    private func reloadLedgerIfNeeded() {
        guard ledgerNeedsRefresh, pendingFilter == nil, !busy, workflow == nil, inlineTransaction == nil, !path.isEmpty
        else { return }

        ledgerNeedsRefresh = false
        request("ledger")
    }

    private func resetLedgerFilter() {
        pendingFilter?.cancel()
        pendingFilter = nil
        ledgerNeedsRefresh = false
        query = ""
        status = "All"
    }

    func selectSidebarAccount(_ selection: SidebarAccount?) {
        guard !busy, workflow == nil, inlineTransaction == nil, let selection, selection != sidebarAccount else { return }

        switch selection {
        case .ledger(let id):
            guard accounts.contains(where: { $0.id == id }) else { return }

            equityRegister = nil
            if id != selectedAccount { selectAccount(id) }
        case .equity(let id):
            request("equity.register", context: ["equity": id])
        }
    }

    private func selectAccount(_ id: Int) {
        draft.showCalendar = false
        resetSaveConfirmation()
        selectedAccount = id
        selectedTransactions = []
        ledger = [:]
        olderLedgerCursor = nil
        historicalLedger = false
        ledgerPageContext = [:]
        filter()
    }

    var isFiltering: Bool { !effectiveQuery.isEmpty || status != "All" }

    var selectedEntryDetails: [LedgerDetails] {
        guard !selectedTransactions.isEmpty else { return [] }

        let ids = ledger["ids"] as? [Int] ?? []
        let details = ledger["details"] as? [Object] ?? []
        return zip(ids, details).compactMap { id, detail in
            selectedTransactions.contains(id) ? LedgerDetails(detail) : nil
        }
    }

    var canTransfer: Bool { accounts.lazy.filter { !$0.archived }.prefix(2).count == 2 }

    func commandAvailable(_ command: DesktopCommand, for details: [LedgerDetails]) -> Bool {
        let single = details.count == 1
        switch command.action {
        case "ledger.edit_transaction": return single && details[0].transfer == false
        case "ledger.split": return single && details[0].canSplit
        case "ledger.delete_transactions": return !details.isEmpty && details.allSatisfy { !$0.splitAllocation }

        case "ledger.bulk": return !details.isEmpty
        case "assets.details": return single && details[0].assetTransaction
        case "equity.assign": return single
        case "ledger.attachment":
            return single && (command.context["mode"] as? String == "add" || details[0].attachments > 0)
        case "ledger.flags":
            let flags = command.context["flags"] as? Object ?? [:]
            return !details.isEmpty
                && details.allSatisfy {
                    (flags["clearance"] == nil || $0.clearance != "reconciled")
                        && (flags["state"] == nil || $0.canChangeState)
                }

        case "ledger.transfer": return canTransfer
        case "ledger.reconcile": return account?.archived == false
        default: return true
        }
    }

    func clearFilters() {
        resetLedgerFilter()
        ledgerNeedsRefresh = true
        reloadLedgerIfNeeded()
    }

    func focusNewTransaction() {
        guard canStartTransaction else { return }

        draft.focusPayee = true
        draftFocusRequest += 1
    }

    func openTransactionForm() {
        guard canStartTransaction else { return }

        request("ledger.new_transaction")
    }

    func showOlderTransactions() {
        guard let olderLedgerCursor else { return }

        request("ledger", context: ["ledger_before": olderLedgerCursor])
    }

    func edit(_ id: Int) {
        guard id != inlineTransaction else { return }

        request("ledger.edit_transaction", context: ["transaction": id, "inline": true])
    }

    func cancelInlineEdit() {
        guard !busy else { return }

        inlineTransaction = nil
        error = nil
        resumeAfterEdit()
        reloadLedgerIfNeeded()
    }

    func saveInlineEdit() {
        guard !busy, let inlineTransaction else { return }

        var editContext: Object = ["transaction": inlineTransaction, "inline": true]
        editContext["edit_version"] = inlineEditVersion
        request("ledger.edit_transaction", values: inlineDraft.values, context: editContext)
    }

    func lookupDraftClassification(_ draft: TransactionDraft, editing: Int?) {
        guard let client, account != nil, !path.isEmpty, isCurrentClassificationDraft(draft, editing: editing) else {
            return
        }

        let lookup = draft.classificationInput
        let account = selectedAccount
        let database = path
        client.send(["action": "ledger.draft_classification", "values": lookup]) { [weak self, weak draft] result in
            guard let self, let draft, selectedAccount == account, path == database,
                isCurrentClassificationDraft(draft, editing: editing), draft.classificationInput == lookup,
                case .success(let response) = result, response["kind"] as? String == "draft_classification"
            else { return }

            let labels = response["labels"] as? String ?? ""
            if editing == nil {
                draft.suggest(category: response["category"] as? String ?? "", labels: labels)
            } else if response["has_direction"] as? Bool == true {
                draft.offerRememberedLabels(labels)
            }
        }
    }

    private func isCurrentClassificationDraft(_ draft: TransactionDraft, editing: Int?) -> Bool {
        guard let editing else { return self.draft === draft }

        return draft === inlineDraft && inlineTransaction == editing && draft.changedPayeeOrDirection
    }

    func request(_ action: String, values: Object = [:], context extra: Object = [:], submitted: Bool = false) {
        guard !busy, let client else { return }

        let inlineSave =
            action == "ledger.edit_transaction" && extra["inline"] as? Bool == true && values["date"] != nil
        guard inlineTransaction == nil || workflow != nil || inlineSave else { return }

        var values = values
        if submitted { values["_confirmed"] = true }

        error = nil
        busy = true
        var requestedContext = context.merging(extra) { _, new in new }
        if ["assets.owner_contribution", "assets.record", "manage.owner_expense"].contains(action),
            requestedContext["equity"] == nil, let equity = equityRegister?.equityRegisterID
        {
            requestedContext["equity"] = equity
        }

        if ["dashboard", "ledger.edit_transaction", "ledger.payee_match", "ledger.transfer_draft"].contains(action),
            requestedContext["account"] as? Int == selectedAccount
        {
            requestedContext = ledgerPageContext.merging(requestedContext) { _, new in new }
        }

        client.send(["action": action, "values": values, "context": requestedContext]) { [weak self] result in
            guard let self else { return }

            busy = false
            defer { reloadLedgerIfNeeded() }

            switch result {
            case .failure(let failure): fail(failure.localizedDescription)
            case .success(let response): receive(response, action: action, requestedContext: requestedContext)
            }
        }
    }

    private func receive(_ response: Object, action: String, requestedContext: Object) {
        if let accounts = response["equity_accounts"] as? [Object] {
            let updatedAccounts: [EquityAccount] = accounts.compactMap {
                guard let id = $0["id"] as? Int, let name = $0["name"] as? String else { return nil }

                return EquityAccount(id: id, name: name, balance: $0["balance"] as? String ?? "")
            }

            if updatedAccounts != equityAccounts { equityAccounts = updatedAccounts }
        }

        let next = Workflow(object: response)
        switch next.kind {
        case "commands":
            menus = DesktopMenus(response["menus"] as? [String: [Object]] ?? [:])
            openInitialDatabase()
        case "welcome": resumeAfterEdit()
        case "error": fail(next.detail)
        case "inline_edit":
            guard let id = response["id"] as? Int else { return }

            inlineDraft.load(
                fields: response["fields"] as? [String: String] ?? [:], date: response["date"] as? String ?? "")
            inlineTransaction = id
            selectedTransactions = [id]
            inlineEditVersion = response["edit_version"] as? Int
            workflow = nil
        case "dashboard":
            if action == "ledger"
                && (requestedContext["account"] as? Int != selectedAccount
                    || requestedContext["query"] as? String != effectiveQuery
                    || requestedContext["status"] as? String != status)
            {
                filter()
                return
            }

            let hadWorkflow = workflow != nil
            if requestedContext["after_undo"] as? Bool == true, let visible = response["accounts"] as? [Object] {
                let remaining = Set(visible.compactMap { $0["id"] as? Int })
                for account in accounts where !account.archived && !remaining.contains(account.id) {
                    accountDrafts.removeValue(forKey: account.id)
                }
            }

            let previousPath = path
            applyDashboard(response)
            let restoredAccount = action == "ledger.archive" && requestedContext["restore"] as? Bool == true
            if previousPath != path || response["reveal"] != nil || action == "ledger.account" || restoredAccount {
                equityRegister = nil
            }

            if action == "ledger" || response["reveal"] != nil || previousPath != path
                || response["transaction_saved"] as? Bool == true
            {
                ledgerNavigationRequest += 1
            }

            if smoke {
                client?.close(wait: true)
                NSApplication.shared.terminate(nil)
                return
            }

            if response["transaction_saved"] as? Bool == true, requestedContext["quick"] as? Bool == true {
                draft.clear(focus: true)
            }

            if action != "ledger" { workflow = nil }

            if let followup = response["followup"] as? Object { present(Workflow(object: followup)) }

            if let id = (response["saved_transaction_id"] ?? requestedContext["saved_transaction_id"]) as? Int {
                transactionSave = TransactionSaveConfirmation(
                    transactionID: id, waitsForSheet: hadWorkflow || workflow != nil)
            }

            if let edited = response["transaction_edited"] as? Int, edited == inlineTransaction {
                inlineTransaction = nil
            }

            if response["accounts"] != nil, response["followup"] == nil, workflow == nil {
                refreshEquityRegister()
            }

            if !hadWorkflow { resumeAfterEdit() }

        case "refresh":
            if action == "ledger.delete_account", let id = requestedContext["account"] as? Int {
                accountDrafts.removeValue(forKey: id)
            }

            if action == "files.undo" { resetSaveConfirmation() }

            workflow = nil
            var context: Object = ["after_undo": action == "files.undo"]
            context["saved_transaction_id"] = response["saved_transaction_id"]
            request("dashboard", context: context)
        default:
            if action == "files.restore", next.kind == "notice" {
                resetSaveConfirmation()
                equityRegister = nil
                accountDrafts.removeAll()
                selectedTransactions = []
                resetLedgerFilter()
            }

            present(next)
            if next.equityRegisterID != nil { resumeAfterEdit() }
        }
    }

    private func present(_ result: Workflow) {
        guard result.equityRegisterID != nil else {
            workflow = result
            return
        }

        if let selectedAccount { accountDrafts[selectedAccount]?.showCalendar = false }

        if !selectedTransactions.isEmpty { selectedTransactions = [] }

        resetSaveConfirmation()
        equityRegister = result
        if workflow != nil { workflow = nil }
    }

    private func refreshEquityRegister() {
        if let id = equityRegister?.equityRegisterID, !equityAccounts.contains(where: { $0.id == id }) {
            equityRegister = nil
        }

        if let id = equityRegister?.equityRegisterID ?? (selectedAccount == nil ? equityAccounts.first?.id : nil) {
            request("equity.register", context: ["equity": id])
        }
    }

    private func applyDashboard(_ response: Object) {
        if let revealed = response["reveal"] as? Int {
            self.revealed = revealed
            resetLedgerFilter()
            selectedTransactions = [revealed]
        } else {
            self.revealed = nil
        }

        if let visible = response["accounts"] as? [Object] {
            accounts = visible.compactMap {
                guard let id = $0["id"] as? Int, let name = $0["name"] as? String else { return nil }

                return LedgerAccount(
                    id: id, name: name, type: $0["type"] as? String ?? "", balance: $0["balance"] as? String ?? "",
                    balanceCaption: $0["balance_caption"] as? String ?? "Current balance",
                    displayBalance: $0["display_balance"] as? String ?? "")
            }

            totals = [
                ("Assets", response["assets"] as? String ?? ""),
                ("Liabilities", response["liabilities"] as? String ?? ""),
                ("Net worth", response["net"] as? String ?? "")
            ]
            let nextPath = response["path"] as? String ?? ""
            if nextPath != path {
                resetSaveConfirmation()
                accountDrafts.removeAll()
                inlineTransaction = nil
                selectedTransactions = []
                resetLedgerFilter()
            }

            path = nextPath
            business = response["business"] as? String ?? ""
            businessDefault = response["business_default"] as? Bool ?? false
        }

        let nextAccount = response["account"] as? Int
        if nextAccount != selectedAccount {
            resetSaveConfirmation()
            inlineTransaction = nil
        }

        selectedAccount = nextAccount
        statuses = response["statuses"] as? [String] ?? ["All"]
        ledger = response["ledger"] as? Object ?? [:]
        olderLedgerCursor = response["ledger_older"] as? [Any]
        ledgerPageContext = response.filter { $0.key == "ledger_before" || $0.key == "ledger_through" }

        historicalLedger = !ledgerPageContext.isEmpty
        let available = ledger["ids"] as? [Int] ?? []
        selectedTransactions.formIntersection(available)
    }

    private func fail(_ message: String) {
        if smoke {
            fputs(message + "\n", stderr)
            exit(1)
        }

        error = message
    }

    func clearSaveConfirmation(_ id: UUID) {
        if transactionSave?.id == id { transactionSave = nil }
    }

    private func resetSaveConfirmation() {
        if transactionSave != nil { transactionSave = nil }
    }

    func dismiss() {
        guard !busy, let workflow else { return }

        self.workflow = nil
        if workflow.object["refresh"] as? Bool == true {
            var extra: Object = [:]
            extra["account"] = workflow.object["account"]
            request("dashboard", context: extra)
        }
    }

    func workflowDidDismiss() {
        if workflow == nil {
            error = nil
            if transactionSave?.waitsForSheet == true { transactionSave?.waitsForSheet = false }
        }

        resumeAfterEdit()
        reloadLedgerIfNeeded()
    }

    func dismissError() {
        guard error != nil else { return }

        error = nil
        resumeAfterEdit()
    }

    private func resumeAfterEdit() {
        guard !busy, workflow == nil, error == nil, inlineTransaction == nil else { return }

        if let url = takePendingFile(databaseOnly: path.isEmpty) { open(url) }
    }

    private func takePendingFile(databaseOnly: Bool) -> URL? {
        guard let index = pendingOpen.firstIndex(where: { !databaseOnly || !isTransactionFile($0) }) else { return nil }

        return pendingOpen.remove(at: index)
    }

    func close() { client?.close() }
}
