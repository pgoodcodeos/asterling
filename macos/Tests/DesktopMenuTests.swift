import Testing

@testable import ASterling

@Test func menuTitlesSortWithoutTrailingEllipses() {
    let titles = ["Edit Transaction Split…", "Edit Transaction…", "Edit Selected Transactions…"]
    #expect(titles.sorted(by: menuTitlePrecedes) == [
        "Edit Selected Transactions…", "Edit Transaction…", "Edit Transaction Split…"
    ])
}

@MainActor @Test func groupedMenusIncludeWorkerCommands() async throws {
    let client = try CoreClient()
    defer { client.close(wait: true) }

    let response: Object = try await withCheckedThrowingContinuation { continuation in
        client.send(["action": "commands"]) { continuation.resume(with: $0) }
    }
    let menus = try #require(response["menus"] as? [String: [Object]])
    let grouped = DesktopMenus(menus)
    let fileCommands = try #require(menus["File"]).map(DesktopCommand.init)
    #expect(grouped.bookkeepingUndo?.action == "files.undo")
    let fileTitles = fileCommands.filter { $0.action != "files.undo" }.map(\.title)
    #expect((FileMenu.opening + FileMenu.documentGroups.flatMap { $0 }).sorted() == fileTitles.sorted())
    #expect(Set(fileCommands.filter { !$0.requiresDatabase }.map(\.title)) == Set(FileMenu.opening))
    for group in FileMenu.documentGroups {
        #expect(group == group.sorted(by: menuTitlePrecedes))
    }

    let groupSizes: [DesktopMenuLayout: [Int]] = [
        .accounts: [4, 3, 3], .transactions: [5, 6, 3, 7, 2, 8, 5, 2], .reports: [6, 6, 4, 2, 5, 8, 1],
        .manage: [6, 6, 2, 2, 2, 2], .help: [1]
    ]
    for layout in DesktopMenuLayout.allCases {
        let commands = try #require(menus[layout.rawValue]).map(DesktopCommand.init)
            .filter { $0.action != "manage.about" }
        let groups = grouped.groups(for: layout)
        #expect(groups.map(\.count) == groupSizes[layout])
        #expect(groups.flatMap { $0 }.map(\.title).sorted() == commands.map(\.title).sorted())
    }

    let ownerEquity = try #require(grouped.groups(for: .reports).first?.first { $0.title == "Owner Equity…" })
    let position = try #require(grouped.groups(for: .reports).joined().first { $0.title == "Financial Position…" })
    let personalReports = grouped.groups(for: .reports, business: false).joined().map(\.title)
    #expect(personalReports.contains("General Journal…"))
    #expect(!personalReports.contains("Owner Equity…"))
    #expect(personalReports.contains("Budget vs. Actual…"))
    let personalManageCommands = grouped.groups(for: .manage, business: false).joined()
    #expect(personalManageCommands.contains { $0.action == "manage.monthly_budget" })
    let transactionGroups = grouped.groups(for: .transactions)
    let marking = try #require(transactionGroups.first { $0.first?.submenu == "Mark Selected Transactions" })
    #expect(marking.map(\.title) == ["Cleared", "Not Cleared", "Pending", "Posted", "Reviewed", "Tax-related"])
    let transactionAssets = try #require(transactionGroups.first { $0.first?.submenu == "Assets" })
    #expect(transactionAssets.contains { $0.action == "property.related" })
    let moreActions = grouped.groups(for: .transactions, moreActionsOnly: true).joined()
    #expect(moreActions.contains { $0.action == "property.related" })
    #expect(!moreActions.contains { $0.action == "assets.record" })
    let assetReports = try #require(grouped.groups(for: .reports, business: false)
        .first { $0.first?.submenu == "Asset Reports" })
    #expect(assetReports.map(\.title) == ["Asset Register Report…", "Fixed Asset Rollforward…"])
    let transactionCommands = transactionGroups.joined()
    #expect(transactionCommands.first { $0.title == "Void Selected…" }?.submenu == nil)
    let assetActivity = try #require(transactionCommands.first { $0.action == "assets.record" })
    let contribution = try #require(transactionCommands.first { $0.action == "assets.owner_contribution" })
    let model = DesktopModel()
    model.path = "/tmp/finance.db"
    #expect(!model.canInvoke(ownerEquity))
    #expect(!model.canInvoke(contribution))
    #expect(model.canInvoke(assetActivity))
    #expect(model.canInvoke(position))
    model.business = "Sample Business"
    #expect(model.canInvoke(ownerEquity))
    #expect(model.canInvoke(contribution))

    let details = [LedgerDetails([:])]
    let editGroup = try #require(grouped.groups(for: .transactions, details: details)
        .first { $0.contains { $0.action == "ledger.split" } })
    #expect(editGroup.last?.displayTitle(for: details) == "Split Transaction…")
}

@MainActor @Test func propertyLinkCommandsRequireEligibleLedgerSelection() {
    let model = DesktopModel()
    let newAsset = DesktopCommand(["action": "property.acquire", "title": "New Asset"])
    let recordAsset = DesktopCommand(["action": "property.acquire", "title": "Record as Asset", "context": ["link": true]])
    let bulk = DesktopCommand(["action": "property.bulk", "title": "Link Multiple Assets"])
    let activity = DesktopCommand(["action": "property.link_activity", "title": "Link Activity"])
    let related = DesktopCommand(["action": "property.related", "title": "Related Assets"])
    let posted = LedgerDetails(["state": "posted"])
    let allocation = LedgerDetails(["state": "posted", "split_allocation": true])
    let pending = LedgerDetails(["state": "pending", "split": true])

    #expect(model.commandAvailable(newAsset, for: []))
    #expect(!model.commandAvailable(recordAsset, for: []))
    #expect(!model.commandAvailable(recordAsset, for: [pending]))
    #expect(model.commandAvailable(recordAsset, for: [posted]))
    #expect(!model.commandAvailable(bulk, for: [posted]))
    #expect(model.commandAvailable(bulk, for: [allocation]))
    #expect(!model.commandAvailable(activity, for: [pending]))
    #expect(!model.commandAvailable(activity, for: [posted, allocation]))
    #expect(model.commandAvailable(related, for: [pending]))
}
