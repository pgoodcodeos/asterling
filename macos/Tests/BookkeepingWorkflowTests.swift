import Foundation
import Testing

@testable import ASterling

@MainActor private func settled(_ model: DesktopModel) async throws {
    let clock = ContinuousClock()
    let deadline = clock.now.advanced(by: .seconds(5))
    while model.busy && clock.now < deadline { try await Task.sleep(for: .milliseconds(10)) }

    try #require(!model.busy)
    try #require(model.error == nil)
}

@MainActor private func submit(_ model: DesktopModel, changes: Object = [:]) async throws {
    let form = try #require(model.workflow)
    try #require(form.kind == "form")
    let draft = WorkflowDraft(form)
    draft.values.merge(changes) { _, value in value }
    model.request(form.action, values: draft.submission, context: form.context, submitted: true)
    try await settled(model)
}

@MainActor @Test func invoicePaymentRefreshesTheMacLedgerAfterViewingLines() async throws {
    let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: false)
    defer { try? FileManager.default.removeItem(at: directory) }

    let client = try CoreClient()
    defer { client.close(wait: true) }

    let model = DesktopModel(client: client)
    model.request("open", values: ["path": directory.appendingPathComponent("business.db").path, "create": true])
    try await settled(model)
    model.request("manage.business", values: ["name": "Studio", "seed": true, "default": false])
    try await settled(model)
    model.request("ledger.account", values: ["name": "Bank", "type": "Checking", "balance": "0"])
    try await settled(model)

    model.request("billing.new", context: ["kind": "invoice"])
    try await settled(model)
    #expect(model.workflow?.action == "billing.setup_account")
    try await submit(model)
    model.dismiss()
    try await settled(model)
    #expect(model.accounts.contains { $0.groupType == "Accounts Receivable" })

    model.request("billing.new", context: ["kind": "invoice"])
    try await settled(model)
    try await submit(model, changes: ["party": "Example Customer", "issue": "2026-03-01"])
    try await submit(model, changes: ["number": "INV-1", "due": "2026-03-31"])
    let draft = try #require(model.workflow)
    model.invoke(try #require(draft.buttons.first { $0.action == "billing.line" }))
    try await settled(model)
    let line = try #require(model.workflow?.fields.first { $0["key"] as? String == "destination" })
    let options = try #require(line["options"] as? [Object])
    let destination = try #require(options.compactMap { $0["value"] as? String }.first { $0.hasPrefix("category:") })
    try await submit(model, changes: ["description": "Design", "quantity": "2", "unit_rate": "50",
        "destination": destination])
    model.invoke(try #require(model.workflow?.buttons.first { $0.action == "billing.post_draft" }))
    try await settled(model)
    try await submit(model)
    #expect(model.workflow?.detail.contains("Open after all postings $100.00") == true)
    model.invoke(try #require(model.workflow?.buttons.first { $0.action == "documents.payment" }))
    try await settled(model)
    try await submit(model, changes: ["amount": "40", "date": "2026-04-01"])
    #expect(model.workflow?.detail.contains("Open after all postings $60.00") == true)

    model.invoke(try #require(model.workflow?.buttons.first { $0.action == "billing.lines" }))
    try await settled(model)
    #expect((model.workflow?.table?["rows"] as? [[String]])?.first?.last == "$100.00")
    model.dismiss()
    try await settled(model)
    #expect(model.accounts.first { $0.name == "Bank" }?.balance == "$40.00")
    #expect(model.accounts.first { $0.groupType == "Accounts Receivable" }?.balance == "$60.00")

    let payment = try #require((model.ledger["details"] as? [Object])?.first.map(LedgerDetails.init))
    #expect(payment.postingKind == .document)
    #expect(!payment.canDelete)
    #expect(!payment.canChangeState)
    #expect(!model.commandAvailable(DesktopCommand(["action": "ledger.delete_transactions"]), for: [payment]))

    model.request("reports.run", context: ["mode": "cash_profit"])
    try await settled(model)
    try await submit(model, changes: ["start": "2026-04-01", "end": "2026-04-30"])
    #expect(model.workflow?.title == "Studio · Cash-Basis Profit & Loss")
    let rows = try #require(model.workflow?.table?["rows"] as? [[String]])
    #expect(rows.contains { $0.contains("$40.00") })
    model.dismiss()
    model.request("settlements.list")
    try await settled(model)
    let paymentID = try #require(model.workflow?.actionableRows.first)
    model.request("settlements.reverse", context: ["transaction": paymentID])
    try await settled(model)
    try await submit(model, changes: ["date": "2026-04-02", "memo": "Returned"])
    #expect(model.workflow?.actionableRows.isEmpty == true)
    #expect((model.workflow?.table?["rows"] as? [[String]])?.first?.last == "Reversed")
    model.dismiss()
    try await settled(model)
    #expect(model.accounts.first { $0.name == "Bank" }?.balance == "$0.00")
}

@MainActor @Test func dismissingOpeningImportShowsTheAccountAndRestoreClearsArchivedSelection() async throws {
    let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: false)
    defer { try? FileManager.default.removeItem(at: directory) }

    let client = try CoreClient()
    defer { client.close(wait: true) }

    let model = DesktopModel(client: client)
    model.request("open", values: ["path": directory.appendingPathComponent("book.db").path, "create": true])
    try await settled(model)
    #expect(!model.canInvoke(DesktopCommand(["action": "ledger.delete_account"])))
    #expect(!model.canInvoke(DesktopCommand(["action": "reports.run", "context": ["mode": "balance"]])))
    #expect(model.canInvoke(DesktopCommand(["action": "reports.run", "context": ["mode": "balance", "all": true]])))
    model.request("ledger.account")
    try await settled(model)
    let accountForm = try #require(model.workflow)
    let balance = try #require(accountForm.fields.first { $0["key"] as? String == "balance" })
    let draft = WorkflowDraft(accountForm)
    #expect(draft.hint(for: balance) == nil)
    draft.values["type"] = "Credit Card"
    #expect(draft.hint(for: balance)?.contains("credit") == true)
    draft.values["type"] = "Loan"
    #expect(draft.hint(for: balance)?.contains("positive number") == true)
    draft.values["type"] = "Savings"
    #expect(draft.hint(for: balance) == nil)

    try await submit(model, changes: ["name": "Bank", "balance": "50"])
    let backup = directory.appendingPathComponent("backup.db").path
    model.request("files.copy", values: ["path": backup])
    try await settled(model)
    model.dismiss()

    model.request("ledger.account", values: ["name": "Loan", "type": "Loan", "balance": "30", "setup": "file"])
    try await settled(model)
    #expect(model.workflow?.action == "imports.file")
    model.dismiss()
    model.workflowDidDismiss()
    try await settled(model)
    #expect(model.account?.name == "Loan")
    #expect(model.account?.debitLabel == "Increase owed")

    model.request("ledger.new_transaction",
        values: ["date": "2026-04-01", "payee": "Lender", "category": "Interest", "debit": "5"])
    try await settled(model)
    let transaction = try #require((model.ledger["ids"] as? [Int])?.first)
    model.request("ledger.archive")
    try await settled(model)
    try await submit(model)
    model.request("ledger.reveal", context: ["transaction": transaction])
    try await settled(model)
    #expect(model.account?.archived == true)
    #expect(model.account?.displayBalance == "$35.00")
    #expect(model.account?.balanceCaption == "Amount owed")

    model.request("files.restore", values: ["path": backup])
    try await settled(model)
    model.dismiss()
    try await settled(model)
    #expect(model.account?.name == "Bank")
    #expect(model.accounts.map(\.name) == ["Bank"])
}

@MainActor @Test func personalBudgetReportReflectsLimitAndUndo() async throws {
    let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: false)
    defer { try? FileManager.default.removeItem(at: directory) }

    let client = try CoreClient()
    defer { client.close(wait: true) }

    let model = DesktopModel(client: client)
    model.request("open", values: ["path": directory.appendingPathComponent("personal.db").path, "create": true])
    try await settled(model)
    model.request("ledger.account", values: ["name": "Bank", "type": "Checking", "balance": "100"])
    try await settled(model)
    let categories = try #require(model.ledger["categories"] as? [String])
    #expect(categories.contains("Groceries"))
    #expect(!categories.contains("Owner Contributions") && !categories.contains("Owner Draws"))

    model.request("ledger.new_transaction",
        values: ["date": "2026-04-15", "payee": "Local Grocer", "category": "Groceries", "debit": "25"])
    try await settled(model)
    model.request("manage.monthly_budget", context: ["month": "2026-04"])
    try await settled(model)
    try await submit(model, changes: ["operation": "edit", "category": "Groceries"])
    try await submit(model, changes: ["amount": "20"])
    model.dismiss()

    model.request("reports.run", context: ["mode": "budget"])
    try await settled(model)
    try await submit(model, changes: ["month": "2026-04"])
    var rows = try #require(model.workflow?.table?["rows"] as? [[String]])
    #expect(rows.contains(["Groceries", "$20.00", "$25.00", "-$5.00", "Over budget"]))
    model.dismiss()
    model.request("files.undo")
    try await settled(model)

    model.request("reports.run", context: ["mode": "budget"])
    try await settled(model)
    try await submit(model, changes: ["month": "2026-04"])
    rows = try #require(model.workflow?.table?["rows"] as? [[String]])
    #expect(rows.contains(["Groceries", "—", "$25.00", "—", "Unbudgeted"]))
}
