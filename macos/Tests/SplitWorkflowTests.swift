import Foundation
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
