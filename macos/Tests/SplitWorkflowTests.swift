import AppKit
import Foundation
import SwiftUI
import Testing

@testable import ASterling

@Test func splitDraftPreservesEquityCategoryWhenChangingDestinations() {
    let allocation = SplitAllocation([
        "account": "equity:2", "amount": "600", "equity_category": "Member Funding", "equity_direction": "credit"
    ])
    allocation.account = "equity:3"
    #expect(allocation.values["account"] == "equity:3")
    #expect(allocation.values["equity_category"] == "Member Funding")
    #expect(allocation.values["equity_direction"] == "credit")
}

@MainActor @Test func equityRegistersOpenInTheLedgerAndRefreshAfterPosting() async throws {
    let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: false)
    defer { try? FileManager.default.removeItem(at: directory) }

    let client = try CoreClient()
    defer { client.close(wait: true) }

    let model = DesktopModel(client: client)
    func settled(expectingError: Bool = false) async throws {
        let clock = ContinuousClock()
        let deadline = clock.now.advanced(by: .seconds(5))
        while model.busy && clock.now < deadline { try await Task.sleep(for: .milliseconds(10)) }

        try #require(!model.busy)
        try #require((model.error != nil) == expectingError)
    }

    model.request("open", values: ["path": directory.appendingPathComponent("business.db").path, "create": true])
    try await settled()
    model.request("manage.business", values: ["name": "Studio", "seed": true, "default": true])
    try await settled()
    #expect(model.sidebarAccount == .equity(1))
    model.request("equity.account", values: ["name": "Temporary Capital"])
    try await settled()
    #expect(model.sidebarAccount == .equity(2))
    model.request("files.undo")
    try await settled()
    #expect(model.sidebarAccount == .equity(1))
    #expect(model.equityAccounts.map(\.name) == ["Owner Capital"])
    #expect(model.equityAccounts.map(\.balance) == ["$0.00"])
    model.request("ledger.account", values: ["name": "Bank", "type": "Checking", "balance": "0"])
    try await settled()
    #expect(model.sidebarAccount == .ledger(1))

    let bank = try #require(model.accounts.first)
    let ownerCapital = try #require(model.equityAccounts.first)
    #expect(bank.id == ownerCapital.id)
    #expect(bank.sidebarID != ownerCapital.sidebarID)
    #expect(bank.name == "Bank")

    model.selectSidebarAccount(ownerCapital.sidebarID)
    #expect(model.busy)
    #expect(model.equityRegister == nil)
    #expect(model.sidebarAccount == ownerCapital.sidebarID)
    model.selectSidebarAccount(bank.sidebarID)
    #expect(model.sidebarAccount == ownerCapital.sidebarID)
    try await settled()
    #expect(model.sidebarAccount == .equity(1))
    #expect(model.equityRegister?.title == "Owner Capital")
    #expect(model.workflow == nil)
    #expect(!model.canInvoke(DesktopCommand(["action": "files.export", "context": ["mode": "qfx"]])))
    let export = DesktopCommand(["action": "files.export", "context": ["mode": "current"]])
    #expect(model.canInvoke(export))
    model.invoke(export)
    try await settled()
    #expect(model.workflow?.action == "equity.export")
    model.dismiss()
    #expect(model.canInvoke(DesktopCommand(["action": "files.export", "context": ["mode": "all"]])))
    #expect(model.canInvoke(DesktopCommand(["action": "ledger.archive", "context": ["restore": true]])))

    model.selectSidebarAccount(bank.sidebarID)
    #expect(model.sidebarAccount == .ledger(1))
    try await settled()
    model.selectSidebarAccount(ownerCapital.sidebarID)
    #expect(model.sidebarAccount == ownerCapital.sidebarID)
    try await settled()
    model.request("equity.cash", context: ["equity": 1])
    try await settled()
    let form = try #require(model.workflow)
    #expect(form.kind == "form")
    let draft = WorkflowDraft(form)
    draft.values["amount"] = "25.00"
    model.request(form.action, values: draft.submission, context: form.context, submitted: true)
    try await settled()
    #expect(model.workflow == nil)
    #expect(model.equityRegister?.detail == "Posted balance $25.00")
    #expect(model.equityRegister?.postedBalance == "$25.00")
    #expect(model.equityAccounts.map(\.balance) == ["$25.00"])

    let entry = try #require((model.equityRegister?.table?["ids"] as? [Int])?.first)
    model.request("equity.entry", context: ["transaction": entry])
    try await settled()
    #expect(model.equityRegister == nil)
    #expect(model.sidebarAccount == .ledger(1))
    #expect(model.revealed == entry)

    model.request("ledger.archive", context: ["account": 1], submitted: true)
    try await settled()
    model.request("ledger.reveal", context: ["transaction": entry])
    try await settled()
    #expect(model.account?.archived == true)
    #expect(!model.canStartTransaction)
    model.request("ledger.archive", values: ["account": "1"], context: ["restore": true], submitted: true)
    try await settled()
    #expect(model.canStartTransaction)

    model.request("ledger.account")
    try await settled()
    let accountForm = try #require(model.workflow)
    let type = try #require(accountForm.fields.first { $0["key"] as? String == "type" })
    #expect((type["options"] as? [Object])?.contains { $0["value"] as? String == "Equity" } == true)
    model.request(accountForm.action, values: ["name": "Partner Capital", "type": "Equity"],
        context: accountForm.context)
    try await settled()
    #expect(model.sidebarAccount == .equity(2))
    model.request("assets.owner_contribution")
    try await settled()
    let contribution = try #require(model.workflow)
    model.request(contribution.action, values: ["treatment": "cash"], context: contribution.context)
    try await settled()
    let contributionForm = try #require(model.workflow)
    let target = contributionForm.fields.first { $0["key"] as? String == "equity" }
    #expect(target?["value"] as? String == "2")

    model.dismiss()
    model.request("ledger.account", values: ["name": "Equipment", "type": "Tangible Asset", "balance": "0"])
    try await settled()
    let equipment = try #require(model.selectedAccount)
    model.selectSidebarAccount(.equity(2))
    try await settled()
    model.request("property.register", context: ["account": equipment])
    try await settled()
    let register = try #require(model.workflow)
    let transactions = try #require(register.buttons.first { $0.action == "property.transactions" })
    model.invoke(transactions)
    try await settled()
    #expect(model.workflow == nil)
    #expect(model.sidebarAccount == .ledger(equipment))

    model.selectSidebarAccount(.equity(Int.max))
    #expect(!model.busy)
    #expect(model.sidebarAccount == .ledger(equipment))

    let invalidCursor: [Any] = ["invalid", false, 1]
    model.request("equity.register", context: ["equity": ownerCapital.id, "equity_before": invalidCursor])
    #expect(model.sidebarAccount == ownerCapital.sidebarID)
    try await settled(expectingError: true)
    #expect(model.equityRegister == nil)
    #expect(model.sidebarAccount == .ledger(equipment))
}

@MainActor @Test(arguments: [true, false]) func tableOpensTheSingleSelectedEntryWithReturn(ledgerStyle: Bool) throws {
    _ = NSApplication.shared
    var opened: Int?
    let target = ledgerStyle ? 20 : -20
    let ids = Array(1...19) + [target]
    let rowIDs = [NSNull() as Any] + ids.map { $0 as Any }
    let host = NSHostingView(rootView: NativeTable(
        data: ["headers": ["Date"], "rows": rowIDs.map { _ in ["2026-01-01"] }, "ids": rowIDs], focus: ids.last,
        ledgerStyle: ledgerStyle, singleEntrySelection: true, activate: { opened = $0 }))
    host.frame = NSRect(x: 0, y: 0, width: 360, height: 180)

    func nativeTable(_ view: NSView) -> NSTableView? {
        if let table = view as? NSTableView { return table }

        return view.subviews.lazy.compactMap(nativeTable).first
    }

    host.layoutSubtreeIfNeeded()
    let table = try #require(nativeTable(host))
    #expect(!table.allowsMultipleSelection)
    #expect(NSLocationInRange(20, table.rows(in: table.visibleRect)))
    #expect(table.delegate?.tableView?(table, shouldSelectRow: 0) == false)
    table.selectRowIndexes(IndexSet(integer: 20), byExtendingSelection: false)
    let enter = try #require(NSEvent.keyEvent(with: .keyDown, location: .zero, modifierFlags: [], timestamp: 0,
        windowNumber: 0, context: nil, characters: "\r", charactersIgnoringModifiers: "\r", isARepeat: false,
        keyCode: 36))
    table.keyDown(with: enter)
    #expect(opened == target)
}

@MainActor @Test func sidebarAccountRowsFitLongNamesAndMakeRoomForLargeBalances() {
    _ = NSApplication.shared

    func height(_ name: String, _ balance: String, width: CGFloat, archived: Bool = false) -> CGFloat {
        let row = SidebarAccountRow(name: name, balance: balance, selected: false, archived: archived)
        return NSHostingView(rootView: row.frame(width: width)).fittingSize.height
    }

    let ordinary = height("Checking", "$130.00", width: 200)
    let longName = "Computer Equipment and Office Displays"
    #expect(height(longName, "$1,234,567.89", width: 200) == ordinary)
    #expect(height(longName, "$1,234,567.89", width: 200, archived: true) == ordinary)
    #expect(height(longName, "-$92,233,720,368,547,758.08", width: 160) > ordinary)
}

@MainActor @Test(arguments: [false, true], [false, true]) func assetTableDisclosureActivatesItsRow(
    expanded: Bool, hasSummary: Bool
) throws {
    _ = NSApplication.shared
    var opened: Int?
    let details = "Fujifilm X-T5 · Checked out to the photography department for several months"
    let summaries = hasSummary ? ["5": details] : [:]
    let data: Object = ["action": "property.toggle", "asset_summaries": summaries]
    let coordinator = NativeTable(data: data, expandedAsset: expanded ? 5 : nil,
        activate: { opened = $0 }).makeCoordinator()
    coordinator.headers = ["Asset / Event", "Account"]
    let asset = ["Camera", "A long account name for equipment in the photography department"]
    coordinator.rows = expanded ? [asset, ["    Acquisition", ""]] : [asset]
    coordinator.ids = expanded ? [5, -9] : [5]
    let column = NSTableColumn(identifier: NSUserInterfaceItemIdentifier("0"))
    let table = NSTableView()
    table.addTableColumn(column)
    let accountColumn = NSTableColumn(identifier: NSUserInterfaceItemIdentifier("1"))
    table.addTableColumn(accountColumn)

    let height = coordinator.tableView(table, heightOfRow: 0)
    #expect(height == (hasSummary ? NativeTable.assetSummaryRowHeight : table.rowHeight))
    let view = try #require(coordinator.tableView(table, viewFor: column, row: 0))
    func layout(_ cell: NSView, width: CGFloat) {
        cell.frame = NSRect(x: 0, y: 0, width: width, height: height)
        cell.widthAnchor.constraint(equalToConstant: width).isActive = true
        cell.heightAnchor.constraint(equalToConstant: height).isActive = true
        cell.layoutSubtreeIfNeeded()
    }

    layout(view, width: 190)
    let labels = view.subviews.compactMap { $0 as? NSTextField }
    #expect(labels.count == (hasSummary ? 2 : 1))
    for label in labels {
        let frame = label.convert(label.bounds, to: view)
        #expect(frame.width > 0)
        #expect(frame.maxX <= view.bounds.maxX + 1)
        #expect(frame.minY >= view.bounds.minY - 1)
        #expect(frame.maxY <= view.bounds.maxY + 1)
    }

    if hasSummary {
        let subtitle = try #require(labels.last)
        #expect(subtitle.stringValue == details)
        let accountCell = try #require(coordinator.tableView(table, viewFor: accountColumn, row: 0))
        layout(accountCell, width: 120)
        let account = try #require(accountCell.subviews.first as? NSTextField)
        #expect(account.frame.minX >= accountCell.bounds.minX)
        #expect(account.frame.maxX <= accountCell.bounds.maxX)
    }

    let arrow = try #require(view.subviews.compactMap { $0 as? NSButton }.first)
    #expect(arrow.toolTip == (expanded ? "Collapse Camera history" : "Expand Camera history"))
    if expanded {
        #expect(coordinator.tableView(table, viewFor: column, row: 1) is NSTextField)
        #expect(coordinator.tableView(table, heightOfRow: 1) == table.rowHeight)
    }

    arrow.performClick(nil)
    #expect(opened == 5)
}

@MainActor @Test func mortgageSplitCanBeSavedAndReopenedFromItsDestinations() async throws {
    let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: false)
    defer { try? FileManager.default.removeItem(at: directory) }

    let client = try CoreClient()
    defer { client.close(wait: true) }

    func request(_ action: String, values: Object = [:], context: Object = [:]) async throws -> Object {
        let result: Object = try await withCheckedThrowingContinuation { continuation in
            client.send(["action": action, "values": values, "context": context]) { continuation.resume(with: $0) }
        }

        if result["kind"] as? String == "error" { throw CoreError(errorDescription: result["detail"] as? String) }

        return result
    }

    func addAccount(_ name: String, _ type: String, _ opening: String) async throws -> Int {
        let response = try await request("ledger.account", values: ["name": name, "type": type, "balance": opening])
        return try #require(response["account"] as? Int)
    }

    _ = try await request("open", values: ["path": directory.appendingPathComponent("books.db").path, "create": true])
    let checking = try await addAccount("Checking", "Checking", "10000")
    let mortgage = try await addAccount("Mortgage", "Loan", "250000")
    let escrow = try await addAccount("Escrow", "Savings", "0")
    let response = try await request(
        "ledger.new_transaction",
        values: ["date": "2026-01-05", "payee": "Lender", "category": "Mortgage Payment", "debit": "2500"],
        context: ["account": checking])
    let ledger = try #require(response["ledger"] as? Object)
    let payment = try #require((ledger["ids"] as? [Int])?.first)

    let workflow = Workflow(object: try await request("ledger.split", context: ["transaction": payment]))
    let field = try #require(workflow.fields.first)
    let destinations = try #require(field["accounts"] as? [Object])
    #expect(destinations.first?["value"] as? String == "")
    #expect(Set(destinations.compactMap { $0["value"] as? String }) == ["", String(mortgage), String(escrow)])

    let draft = WorkflowDraft(workflow)
    draft.allocations = [
        SplitAllocation(["amount": "-700", "category": "Principal"]),
        SplitAllocation(["amount": "-1500", "category": "Mortgage Interest"]), SplitAllocation(["amount": "-300"])
    ]
    draft.allocations[0].account = String(mortgage)
    draft.allocations[2].account = String(escrow)
    #expect(draft.allocations[0].category.isEmpty)
    _ = try await request(workflow.action, values: draft.submission, context: workflow.context)

    for (account, balance) in [(mortgage, "-$249,300.00"), (escrow, "$300.00")] {
        let dashboard = try await request("dashboard", context: ["account": account])
        let accounts = try #require(dashboard["accounts"] as? [Object])
        #expect(accounts.first { $0["id"] as? Int == account }?["balance"] as? String == balance)
        let ledger = try #require(dashboard["ledger"] as? Object)
        let id = try #require((ledger["ids"] as? [Int])?.first)
        let detail = try #require((ledger["details"] as? [Object])?.first)
        let allocation = LedgerDetails(detail)
        #expect(allocation.splitActionTitle == "Edit Original Split…")
        #expect(allocation.canSplit)
        #expect(!allocation.canChangeState)

        let opened = Workflow(
            object: try await request("ledger.edit_transaction", context: ["transaction": id, "inline": true]))
        #expect(opened.context["transaction"] as? Int == payment)
        let reopened = WorkflowDraft(opened)
        #expect(reopened.allocations.map(\.account) == [String(mortgage), "", String(escrow)])
        let destination = try #require(reopened.allocations.first { $0.account == String(account) })
        #expect(destination.counterpart == String(id))
        let removed = reopened.allocations[0]
        let interest = reopened.allocations[1]
        let retainedIDs = reopened.allocations.dropFirst().map(\.id)
        reopened.allocations.removeFirst()
        removed.amount = "-42"
        interest.category = "Loan Interest"
        #expect(reopened.allocations.map(\.id) == retainedIDs)
        #expect(reopened.allocations[0].category == "Loan Interest")
        #expect(reopened.allocations[0].amount == "-$1,500.00")
        #expect(reopened.allocations[1].account == String(escrow))
    }

    let withEscrow = Workflow(object: try await request("ledger.split", context: ["transaction": payment]))
    let withoutEscrow = WorkflowDraft(withEscrow)
    withoutEscrow.allocations.removeLast()
    withoutEscrow.allocations[1].amount = "-1800"
    _ = try await request(withEscrow.action, values: withoutEscrow.submission, context: withEscrow.context)
    let escrowLedger = try await request("ledger", context: ["account": escrow])
    #expect(((escrowLedger["ledger"] as? Object)?["ids"] as? [Int]) == [])
}
