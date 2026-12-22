import AppKit
import SwiftUI

struct NativeTable: NSViewRepresentable {
    static let rowHeight: CGFloat = 26
    static let assetSummaryRowHeight: CGFloat = 42

    let data: Object
    var assetSummaries: [Int: String] {
        guard let summaries = data["asset_summaries"] as? [String: String] else { return [:] }

        var indexed: [Int: String] = [:]
        for (key, summary) in summaries {
            if let id = Int(key), id > 0, !summary.isEmpty { indexed[id] = summary }
        }

        return indexed
    }

    var assetRegisterHeight: CGFloat {
        let rows = (data["rows"] as? [Any])?.count ?? 0
        let summaries = (data["asset_summaries"] as? [String: String])?.count ?? 0
        let extraHeight = Self.assetSummaryRowHeight - Self.rowHeight
        let height = CGFloat(rows) * (Self.rowHeight + 1) + CGFloat(summaries) * extraHeight + 38
        return min(350, max(100, height))
    }

    var selected: Set<Int> = []
    var focus: Int?
    var savedTransactionID: Int?
    var ledgerStyle = false
    var singleEntrySelection = false
    var expandedAsset: Int?
    var draftModel: DesktopModel?
    var navigateToDraft = false
    var select: (Set<Int>) -> Void = { _ in }

    var activate: (Int) -> Void = { _ in }

    func makeCoordinator() -> Coordinator { Coordinator(self) }

    func makeNSView(context: Context) -> NSScrollView {
        let scroll = NSScrollView()
        let table = MenuTable()
        table.style = ledgerStyle ? .plain : .inset
        table.usesAlternatingRowBackgroundColors = !ledgerStyle
        table.allowsColumnReordering = !ledgerStyle
        table.columnAutoresizingStyle =
            ledgerStyle ? .uniformColumnAutoresizingStyle : .lastColumnOnlyAutoresizingStyle
        table.rowHeight = Self.rowHeight
        table.dataSource = context.coordinator
        table.delegate = context.coordinator
        table.target = context.coordinator
        table.doubleAction = #selector(Coordinator.doubleClick(_:))
        if draftModel != nil {
            table.postsFrameChangedNotifications = true
            NotificationCenter.default.addObserver(
                context.coordinator, selector: #selector(Coordinator.tableFrameChanged),
                name: NSView.frameDidChangeNotification, object: table)
        }

        scroll.hasVerticalScroller = true
        scroll.hasHorizontalScroller = true
        scroll.autohidesScrollers = true
        scroll.documentView = table
        return scroll
    }

    static func dismantleNSView(_ scroll: NSScrollView, coordinator: Coordinator) {
        coordinator.stopMonitoringLedgerClicks()
    }

    func updateNSView(_ scroll: NSScrollView, context: Context) {
        guard let table = scroll.documentView as? MenuTable else { return }

        let coordinator = context.coordinator
        let previousSavedID = coordinator.parent.savedTransactionID
        let disclosureChanged = coordinator.parent.expandedAsset != expandedAsset
        coordinator.parent = self
        coordinator.updating = true
        defer { coordinator.updating = false }

        if table.allowsMultipleSelection == singleEntrySelection {
            table.allowsMultipleSelection = !singleEntrySelection
        }

        let headers = data["headers"] as? [String] ?? []
        let rows = data["rows"] as? [[String]] ?? []
        let ids = (data["ids"] as? [Any] ?? []).map { $0 as? Int }
        let summaries = assetSummaries

        let details = draftModel?.ledgerDetails ?? (data["details"] as? [Object] ?? []).map(LedgerDetails.init)
        let account = draftModel?.account
        let draftAccount = headers.isEmpty ? nil : account?.id
        let editing = draftModel?.inlineTransaction
        if draftModel != nil {
            coordinator.monitorLedgerClicks(in: table)
        } else {
            coordinator.stopMonitoringLedgerClicks()
        }

        let liability = account?.liability
        let headersChanged = coordinator.headers != headers || coordinator.liability != liability
        coordinator.liability = liability
        if headersChanged {
            for column in table.tableColumns { table.removeTableColumn(column) }

            for (index, title) in headers.prefix(draftModel != nil ? 6 : headers.count).enumerated() {
                table.addTableColumn(makeColumn(title, at: index, account: account))
            }

            coordinator.headers = headers
            if ledgerStyle && !headers.isEmpty { table.sizeToFit() }
        }

        if draftAccount != nil, coordinator.draftAccount == nil { coordinator.draftLayout.update(from: table) }

        let editingChanged = coordinator.editing != editing
        let rowsChanged = coordinator.rows != rows
        let reload =
            headersChanged || rowsChanged || coordinator.ids != ids || coordinator.draftAccount != draftAccount
            || coordinator.details != details || coordinator.assetSummaries != summaries || editingChanged
            || disclosureChanged
        if reload {
            let origin = scroll.contentView.bounds.origin
            coordinator.rows = rows
            coordinator.ids = ids
            coordinator.details = details
            coordinator.assetSummaries = summaries
            coordinator.draftAccount = draftAccount
            coordinator.editing = editing
            table.reloadData()
            scroll.contentView.scroll(to: origin)
            scroll.reflectScrolledClipView(scroll.contentView)
            if editingChanged, let editing, let index = ids.firstIndex(of: editing) { table.scrollRowToVisible(index) }

            let measureRows = headersChanged || rowsChanged
            coordinator.scheduleDraftLayout(table, measureRows: measureRows, fitAmounts: measureRows || editingChanged)
        } else if previousSavedID != savedTransactionID {
            for id in [previousSavedID, savedTransactionID].compactMap({ $0 }) {
                if let row = ids.firstIndex(of: id),
                    let view = table.rowView(atRow: row, makeIfNecessary: false) as? HostedRow<SavedLedgerEntry>
                {
                    view.host.rootView.showsSaveConfirmation = id == savedTransactionID
                }
            }
        }

        var indexes = IndexSet()
        if !selected.isEmpty {
            for (index, id) in ids.enumerated() where id.map(selected.contains) == true {
                indexes.insert(index)
                if !table.allowsMultipleSelection { break }
            }
        }

        if table.selectedRowIndexes != indexes { table.selectRowIndexes(indexes, byExtendingSelection: false) }

        let draftFocusRequest = draftModel?.draftFocusRequest ?? 0
        let revealDraft = draftFocusRequest != coordinator.draftFocusRequest
        let navigation = draftModel?.ledgerNavigationRequest ?? 0
        let changedPage = navigation != coordinator.navigation
        let changedFocus = focus != coordinator.focus
        coordinator.draftFocusRequest = draftFocusRequest
        coordinator.navigation = navigation
        coordinator.focus = focus
        if editing == nil, !revealDraft, let focus, changedFocus || changedPage || reload,
            let index = ids.firstIndex(of: focus)
        {
            table.scrollRowToVisible(index)
        } else if draftAccount != nil, editing == nil, revealDraft || (focus == nil && changedPage) {
            Task { @MainActor in
                guard coordinator.draftAccount == draftAccount, coordinator.editing == nil,
                    coordinator.navigation == navigation, coordinator.draftFocusRequest == draftFocusRequest,
                    coordinator.focus == focus
                else { return }

                scroll.tile()
                scroll.layoutSubtreeIfNeeded()
                table.scrollRowToVisible(revealDraft || navigateToDraft ? coordinator.rows.count : 0)
            }
        }
    }

    private func makeColumn(_ title: String, at index: Int, account: LedgerAccount?) -> NSTableColumn {
        let identifier = NSUserInterfaceItemIdentifier(draftModel != nil ? title : String(index))
        let column = NSTableColumn(identifier: identifier)
        column.title = title
        column.minWidth = 70
        if !ledgerStyle {
            if Self.moneyHeaders.contains(title) { column.headerCell.alignment = .right }

            switch title {
            case "Date", "Issued", "Due": column.width = 108
            case "Payee", "Category / Labels", "Customer / Vendor", "Description": column.width = 180
            case "Memo": column.width = 220
            case "Asset / Event": column.width = 190
            case "Status / Memo": column.width = 170
            case "Date / Latest activity": column.width = 140
            case "Book Value", "Cost / Amount": column.width = 100
            default: column.width = Self.moneyHeaders.contains(title) ? 108 : 132
            }

            return column
        }

        column.resizingMask = [.autoresizingMask, .userResizingMask]
        switch title {
        case "Date":
            column.minWidth = 108
            column.width = 108
        case "Debit", "Credit", "Change":
            column.width = 94
            column.headerCell.alignment = .right
            if title == "Debit" { column.title = account?.debitLabel ?? title }

            if title == "Credit" { column.title = account?.creditLabel ?? title }
        case "Balance":
            column.minWidth = 91
            column.width = 100
            column.headerCell.alignment = .right
        case "Payee": column.width = 138
        case "Description": column.width = 180
        case "Category / Labels": column.width = 132
        case "Memo": column.width = 140
        default: column.width = 90
        }

        if draftModel == nil, ["Date", "Change", "Balance"].contains(title) {
            column.resizingMask = .userResizingMask
        }

        return column
    }

    private static let moneyHeaders: Set<String> = [
        "Debit", "Credit", "Balance", "Amount", "Income", "Spending", "Net", "Running Balance",
        "Limit", "Spent", "Remaining", "Total", "Open balance", "Outstanding",
        "Book Value", "Cost / Amount", "Depreciation", "Proceeds", "Fees", "Book Gain / Loss",
        "Unit rate", "Discount", "Subtotal", "Tax",
    ]

    final class Coordinator: NSObject, NSTableViewDelegate, NSTableViewDataSource {
        private static let assetRowTopInset: CGFloat = 5
        private static let assetRowTextInset: CGFloat = 3

        var parent: NativeTable
        var headers: [String] = []
        var rows: [[String]] = []
        var ids: [Int?] = []
        var details: [LedgerDetails] = []
        var assetSummaries: [Int: String]
        var updating = false
        var focus: Int?
        var draftAccount: Int?
        var liability: Bool?
        var editing: Int?
        let draftLayout = QuickEntryLayout()
        private var layoutScheduled = false
        private var needsMeasurement = false
        private var needsAmountFit = false
        private var ledgerClickMonitor: Any?
        private var ledgerClickSequence = 0
        var draftFocusRequest: Int
        var navigation: Int?

        @MainActor init(_ parent: NativeTable) {
            self.parent = parent
            assetSummaries = parent.assetSummaries
            draftFocusRequest = parent.draftModel?.draftFocusRequest ?? 0
        }

        @MainActor fileprivate func monitorLedgerClicks(in table: MenuTable) {
            guard ledgerClickMonitor == nil else { return }

            ledgerClickMonitor = NSEvent.addLocalMonitorForEvents(matching: .leftMouseDown) {
                [weak self, weak table] event in
                guard let self, let table, let window = table.window, event.window === window,
                    window.attachedSheet == nil, let content = window.contentView,
                    content.bounds.contains(content.convert(event.locationInWindow, from: nil))
                else { return event }

                ledgerClickSequence += 1
                let point = table.convert(event.locationInWindow, from: nil)
                return handleLedgerClick(at: point, count: event.clickCount, in: table) ? nil : event
            }
        }

        @MainActor func stopMonitoringLedgerClicks() {
            guard let ledgerClickMonitor else { return }

            NSEvent.removeMonitor(ledgerClickMonitor)
            self.ledgerClickMonitor = nil
            ledgerClickSequence += 1
        }

        @MainActor private func handleLedgerClick(at point: NSPoint, count: Int, in table: MenuTable) -> Bool {
            guard let model = parent.draftModel else { return false }

            if model.inlineTransaction != nil { return handleInlineClick(at: point, in: table) }

            guard !model.busy, model.workflow == nil, model.error == nil, !model.draft.showCalendar,
                table.visibleRect.contains(point), !clicksScroller(at: point, in: table) else { return false }

            let row = table.row(at: point)
            if row == rows.count, draftAccount != nil, model.canStartTransaction {
                table.deselectAll(nil)
                if table.focusTextField(at: point, inRow: row) {
                    model.draft.focusPayee = false
                    return true
                }

                let column = table.column(at: point)
                if !table.tableColumns.indices.contains(column)
                    || table.tableColumns[column].identifier.rawValue == "Balance"
                {
                    if table.editorRow(owning: table.window?.firstResponder) == nil { model.focusNewTransaction() }

                    return true
                }

                focusDraftAfterClick(at: row, model: model, table: table)
                return false
            }

            return count == 2 && activateRow(row)
        }

        @MainActor private func focusDraftAfterClick(at row: Int, model: DesktopModel, table: MenuTable) {
            let sequence = ledgerClickSequence
            let account = model.selectedAccount
            // Let the clicked control take focus before using Payee as a fallback for blank space.
            Task { @MainActor [weak self, weak model, weak table] in
                guard let self, let model, let table, let window = table.window, sequence == ledgerClickSequence,
                    account == model.selectedAccount, model.canStartTransaction, !model.draft.showCalendar,
                    model.selectedTransactions.isEmpty else { return }

                if let focused = table.editorRow(owning: window.firstResponder),
                    focused === table.rowView(atRow: row, makeIfNecessary: false) { return }

                model.focusNewTransaction()
            }
        }

        @MainActor func handleInlineClick(at point: NSPoint, in table: NSTableView) -> Bool {
            guard let model = parent.draftModel, let transaction = model.inlineTransaction,
                !clicksScroller(at: point, in: table) else { return false }

            let row = table.row(at: point)
            if table.visibleRect.contains(point), ids.indices.contains(row), ids[row] == transaction {
                if let table = table as? MenuTable, !model.busy, model.workflow == nil, model.error == nil,
                    !model.inlineDraft.showCalendar, !model.showInlineEditConfirmation,
                    table.focusTextField(at: point, inRow: row)
                {
                    model.inlineDraft.focusPayee = false
                    return true
                }

                return false
            }

            return model.leaveInlineEdit()
        }

        private func clicksScroller(at point: NSPoint, in table: NSTableView) -> Bool {
            guard let scroll = table.enclosingScrollView else { return false }

            return [scroll.verticalScroller, scroll.horizontalScroller].compactMap { $0 }.contains { scroller in
                !scroller.isHiddenOrHasHiddenAncestor && scroller.alphaValue > 0
                    && scroller.bounds.contains(scroller.convert(point, from: table))
            }
        }

        func numberOfRows(in tableView: NSTableView) -> Int { rows.count + (draftAccount == nil ? 0 : 1) }

        func tableView(_ tableView: NSTableView, heightOfRow row: Int) -> CGFloat {
            if draftAccount != nil { return QuickEntry.lineHeight * 2 }

            return assetSummary(at: row) == nil ? tableView.rowHeight : NativeTable.assetSummaryRowHeight
        }

        private func assetSummary(at row: Int) -> String? {
            guard !assetSummaries.isEmpty, ids.indices.contains(row), let id = ids[row] else { return nil }

            return assetSummaries[id]
        }

        func tableView(_ tableView: NSTableView, shouldSelectRow row: Int) -> Bool {
            guard rows.indices.contains(row) else { return false }

            if parent.singleEntrySelection || editing != nil {
                return ids.indices.contains(row) && ids[row] != nil && (editing == nil || ids[row] == editing)
            }

            return true
        }

        func tableView(_ tableView: NSTableView, rowViewForRow row: Int) -> NSTableRowView? {
            guard let model = parent.draftModel else { return nil }

            if row == rows.count { return HostedRow(QuickEntry(model: model, draft: model.draft, layout: draftLayout)) }

            guard rows.indices.contains(row), rows[row].count == 8, details.indices.contains(row) else { return nil }

            if let editing, ids.indices.contains(row), ids[row] == editing {
                return HostedRow(
                    QuickEntry(
                        model: model, draft: model.inlineDraft, layout: draftLayout, transaction: editing,
                        balance: rows[row][5]))
            }

            let savedID = parent.savedTransactionID
            let showsSaveConfirmation = savedID != nil && ids.indices.contains(row) && ids[row] == savedID
            let saved = HostedRow(SavedLedgerEntry(
                values: rows[row], details: details[row], account: model.account, layout: draftLayout,
                showsSaveConfirmation: showsSaveConfirmation
            ), interactive: false)
            saved.toolTip = details[row].summary(memo: rows[row][7])
            return saved
        }

        @objc func tableFrameChanged(_ notification: Notification) {
            if let table = notification.object as? NSTableView { scheduleDraftLayout(table) }
        }

        func tableViewColumnDidResize(_ notification: Notification) { tableFrameChanged(notification) }

        func tableViewColumnDidMove(_ notification: Notification) { tableFrameChanged(notification) }

        func scheduleDraftLayout(_ table: NSTableView, measureRows: Bool = false, fitAmounts: Bool = false) {
            guard draftAccount != nil else { return }

            needsMeasurement = needsMeasurement || measureRows
            needsAmountFit = needsAmountFit || fitAmounts
            guard !layoutScheduled else { return }

            layoutScheduled = true

            Task { @MainActor in
                let measure = needsMeasurement
                let fit = needsAmountFit
                needsMeasurement = false
                needsAmountFit = false
                layoutScheduled = false
                guard draftAccount != nil else { return }

                draftLayout.update(from: table)
                if measure { draftLayout.measureAmounts(in: rows) }

                if fit, let model = parent.draftModel {
                    let draft = editing == nil ? model.draft : model.inlineDraft
                    draftLayout.fitAmounts(draft.classificationInput)
                }
            }
        }

        func tableView(_ tableView: NSTableView, viewFor tableColumn: NSTableColumn?, row: Int) -> NSView? {
            guard parent.draftModel == nil, let tableColumn, let column = Int(tableColumn.identifier.rawValue),
                rows.indices.contains(row), rows[row].indices.contains(column)
            else { return nil }

            let id = tableColumn.identifier
            let text = rows[row][column]
            let summary = assetSummary(at: row)
            if column == 0, parent.data["action"] as? String == "property.toggle",
                ids.indices.contains(row), let asset = ids[row], asset > 0
            {
                return assetCell(text, asset: asset, summary: summary)
            }

            let label =
                tableView.makeView(withIdentifier: id, owner: nil) as? NSTextField ?? NSTextField(labelWithString: "")
            label.identifier = id
            label.stringValue = text
            label.toolTip = text
            label.lineBreakMode = .byTruncatingTail
            let header = headers[column]
            let isMoney = NativeTable.moneyHeaders.contains(header) || (parent.ledgerStyle && header == "Change")
            label.alignment = isMoney ? .right : .left
            label.font = isMoney ? .monospacedDigitSystemFont(ofSize: 12, weight: .regular) : .systemFont(ofSize: 12)
            if parent.ledgerStyle {
                label.textColor = header == "Change" && text.hasPrefix("-") ? .systemRed : .labelColor
            } else if isMoney && (text.hasPrefix("-") || (header == "Debit" && !text.isEmpty)) {
                label.textColor = .systemRed
            } else if header == "Credit" || (header == "Balance" && text != "$0.00") {
                label.textColor = .systemGreen
            } else {
                label.textColor = .labelColor
            }

            return summary == nil ? label : topAlignedCell(label)
        }

        private func assetCell(_ name: String, asset: Int, summary: String?) -> NSView {
            let expanded = parent.expandedAsset == asset
            let action = "\(expanded ? "Collapse" : "Expand") \(name) history"
            let arrow = NSButton(title: "", target: self, action: #selector(toggleAsset(_:)))
            arrow.image = NSImage(systemSymbolName: expanded ? "chevron.down" : "chevron.right",
                accessibilityDescription: nil)
            arrow.imagePosition = .imageOnly
            arrow.isBordered = false
            arrow.setAccessibilityLabel(action)
            arrow.toolTip = action
            arrow.tag = asset

            let cell = NSView()
            let title = assetLabel(name, size: 12, color: .labelColor)
            arrow.translatesAutoresizingMaskIntoConstraints = false
            cell.addSubview(arrow)
            cell.addSubview(title)
            NSLayoutConstraint.activate([
                arrow.leadingAnchor.constraint(equalTo: cell.leadingAnchor),
                arrow.widthAnchor.constraint(equalToConstant: 20),
                arrow.centerYAnchor.constraint(equalTo: title.centerYAnchor),
                title.leadingAnchor.constraint(equalTo: arrow.trailingAnchor, constant: 4),
                title.trailingAnchor.constraint(equalTo: cell.trailingAnchor, constant: -Self.assetRowTextInset),
            ])

            if let summary {
                let subtitle = assetLabel(summary, size: 11, color: .secondaryLabelColor)
                cell.addSubview(subtitle)
                NSLayoutConstraint.activate([
                    title.topAnchor.constraint(equalTo: cell.topAnchor, constant: Self.assetRowTopInset),
                    subtitle.topAnchor.constraint(equalTo: title.bottomAnchor, constant: 1),
                    subtitle.leadingAnchor.constraint(equalTo: title.leadingAnchor),
                    subtitle.trailingAnchor.constraint(equalTo: title.trailingAnchor),
                ])
            } else {
                title.centerYAnchor.constraint(equalTo: cell.centerYAnchor).isActive = true
            }

            return cell
        }

        private func assetLabel(_ text: String, size: CGFloat, color: NSColor) -> NSTextField {
            let label = NSTextField(labelWithString: text)
            label.font = .systemFont(ofSize: size)
            label.textColor = color
            label.lineBreakMode = .byTruncatingTail
            label.maximumNumberOfLines = 1
            label.toolTip = text
            label.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
            label.translatesAutoresizingMaskIntoConstraints = false
            return label
        }

        private func topAlignedCell(_ content: NSView) -> NSView {
            let cell = NSView()
            content.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
            content.translatesAutoresizingMaskIntoConstraints = false
            cell.addSubview(content)
            NSLayoutConstraint.activate([
                content.leadingAnchor.constraint(equalTo: cell.leadingAnchor, constant: Self.assetRowTextInset),
                content.trailingAnchor.constraint(equalTo: cell.trailingAnchor, constant: -Self.assetRowTextInset),
                content.topAnchor.constraint(equalTo: cell.topAnchor, constant: Self.assetRowTopInset),
            ])
            return cell
        }

        @objc private func toggleAsset(_ sender: NSButton) { parent.activate(sender.tag) }

        func tableViewSelectionDidChange(_ notification: Notification) {
            guard !updating, let table = notification.object as? NSTableView else { return }

            parent.select(Set(rowIDs(in: table.selectedRowIndexes)))
        }

        func rowIDs(in rows: IndexSet) -> [Int] {
            rows.compactMap { ids.indices.contains($0) ? ids[$0] : nil }
        }

        @MainActor func requestDeletion(of rows: IndexSet) -> Bool {
            guard !updating, !rows.isEmpty, let model = parent.draftModel, let draftAccount,
                model.sidebarAccount == .ledger(draftAccount), model.error == nil, !model.draft.showCalendar
            else { return false }

            // A refresh can change the model selection before the table catches up.
            let selected = rowIDs(in: rows)
            guard selected.count == rows.count, Set(selected) == model.selectedTransactions else { return false }

            let command = DesktopCommand(["action": "ledger.delete_transactions"])
            let selection = model.selectedEntryDetails
            guard selection.count == rows.count, model.canInvoke(command, for: selection) else { return false }

            model.invoke(command)
            return true
        }

        @MainActor @objc func doubleClick(_ table: NSTableView) { _ = activateRow(table.clickedRow) }

        @MainActor func activateRow(_ row: Int) -> Bool {
            guard ids.indices.contains(row), let id = ids[row], id != parent.draftModel?.inlineTransaction else {
                return false
            }

            // Let the ledger worker explain how to change a protected posting.
            if parent.draftModel == nil, details.indices.contains(row), !details[row].canEdit { return false }

            parent.activate(id)
            return true
        }

        @MainActor func ledgerMenu(for event: NSEvent, in table: NSTableView) -> NSMenu? {
            let row = table.row(at: table.convert(event.locationInWindow, from: nil))
            guard let model = parent.draftModel, ids.indices.contains(row), let id = ids[row],
                details.indices.contains(row), model.inlineTransaction == nil
            else { return nil }

            if !table.selectedRowIndexes.contains(row) {
                table.selectRowIndexes(IndexSet(integer: row), byExtendingSelection: false)
            }

            let selectedRows = table.selectedRowIndexes
            let selection = selectedRows.compactMap { details.indices.contains($0) ? details[$0] : nil }
            let selectedIDs = rowIDs(in: selectedRows)

            let item = details[row]
            let menu = NSMenu()
            menu.autoenablesItems = false
            var group: [NSMenuItem] = []

            func add(_ title: String, _ action: String, context: Object = [:]) {
                let menuItem = NSMenuItem(title: title, action: #selector(invokeMenuItem(_:)), keyEquivalent: "")
                menuItem.target = self
                var target = context
                target["selected"] = selectedIDs
                let command = DesktopCommand(["title": title, "action": action, "context": target])
                menuItem.representedObject = command
                menuItem.isEnabled = model.canInvoke(command, for: selection)
                group.append(menuItem)
            }

            func finishGroup(_ title: String? = nil) {
                guard !group.isEmpty else { return }
                if menu.numberOfItems > 0 { menu.addItem(.separator()) }

                let items = group.sorted { menuTitlePrecedes($0.title, $1.title) }
                if let title {
                    let submenu = NSMenu(title: title)
                    submenu.autoenablesItems = false
                    items.forEach(submenu.addItem)
                    let item = NSMenuItem(title: title, action: nil, keyEquivalent: "")
                    item.submenu = submenu
                    item.isEnabled = items.contains { $0.isEnabled }
                    menu.addItem(item)
                } else {
                    items.forEach(menu.addItem)
                }
                group.removeAll(keepingCapacity: true)
            }

            let target: Object = ["transaction": id]
            if !item.splitAllocation { add("Edit Transaction", "ledger.edit_transaction", context: target) }

            if !item.assetTransaction { add(item.splitActionTitle, "ledger.split", context: target) }
            if selection.count > 1 { add("Edit Selected Transactions…", "ledger.bulk") }

            finishGroup()
            let cleared = item.clearance == "cleared"
            add(
                cleared ? "Mark Not Cleared" : "Mark Cleared", "ledger.flags",
                context: ["flags": ["clearance": cleared ? "" : "cleared"]])
            add(
                item.reviewed ? "Mark Not Reviewed" : "Mark Reviewed", "ledger.flags",
                context: ["flags": ["reviewed": !item.reviewed]])
            add(
                item.state == "pending" ? "Mark Posted" : "Mark Pending", "ledger.flags",
                context: ["flags": ["state": item.state == "pending" ? "posted" : "pending"]])
            if item.state == "voided" {
                add("Mark Posted", "ledger.flags", context: ["flags": ["state": "posted"]])
            }

            add(
                item.tax ? "Remove Tax Flag" : "Mark Tax-related", "ledger.flags",
                context: ["flags": ["tax_related": !item.tax]])
            finishGroup(selection.count == 1 ? "Mark Transaction" : "Mark Selected Transactions")
            add("Add Attachment…", "ledger.attachment", context: ["transaction": id, "mode": "add"])
            add("Save Attachment As…", "ledger.attachment", context: ["transaction": id, "mode": "save"])
            add("Delete Attachment…", "ledger.attachment", context: ["transaction": id, "mode": "delete"])
            finishGroup("Attachments")

            if selection.count == 1 {
                if item.assetTransaction { add("Asset Transaction Details…", "assets.details", context: target) }
                if item.state == "posted" {
                    add("Record as Asset…", "property.acquire", context: ["transaction": id, "link": true])
                    add("Link Activity to Existing Asset…", "property.link_activity", context: target)
                    add("Link Disposal Proceeds…", "property.link_disposal", context: target)
                    if item.split || item.splitAllocation {
                        add("Link Multiple Assets…", "property.bulk", context: target)
                    }
                }
                add("Related Assets…", "property.related", context: target)
                finishGroup("Assets")
            }

            add("Delete Selected Transactions…", "ledger.delete_transactions")
            if item.state != "voided" {
                add("Void…", "ledger.flags", context: ["flags": ["state": "voided"]])
            }

            finishGroup()
            return menu
        }

        @MainActor @objc private func invokeMenuItem(_ item: NSMenuItem) {
            if let command = item.representedObject as? DesktopCommand { parent.draftModel?.invoke(command) }
        }
    }

    fileprivate final class MenuTable: NSTableView {
        private var coordinator: Coordinator? { delegate as? Coordinator }

        override func menu(for event: NSEvent) -> NSMenu? {
            coordinator?.ledgerMenu(for: event, in: self) ?? super.menu(for: event)
        }

        override func cancelOperation(_ sender: Any?) {
            guard let model = coordinator?.parent.draftModel, model.inlineTransaction != nil else {
                super.cancelOperation(sender)
                return
            }

            model.cancelInlineEdit()
        }

        override func validateProposedFirstResponder(_ responder: NSResponder, for event: NSEvent?) -> Bool {
            // Allow controls in nonselectable editor rows to become first responder.
            if editorRow(owning: responder) != nil, (responder as? NSControl)?.isEnabled != false {
                return true
            }

            return super.validateProposedFirstResponder(responder, for: event)
        }

        func editorRow(owning responder: NSResponder?) -> NSTableRowView? {
            var candidate = responder as? NSView
            if let fieldEditor = responder as? NSTextView, fieldEditor.isFieldEditor,
                let field = fieldEditor.delegate as? NSView
            {
                candidate = field
            }

            while let view = candidate, view !== self {
                if view is HostedRow<QuickEntry> { return view as? NSTableRowView }

                candidate = view.superview
            }

            return nil
        }

        func focusTextField(at point: NSPoint, inRow row: Int) -> Bool {
            guard let window, let content = window.contentView,
                let editor = rowView(atRow: row, makeIfNecessary: false) as? HostedRow<QuickEntry>,
                let field = content.hitTest(convert(point, to: content.superview)) as? NSTextField,
                field.isEditable, field.isEnabled, field.isDescendant(of: editor) else { return false }

            if let current = field.currentEditor(), current === window.firstResponder { return false }

            // The table can keep the previous row as first responder even when a hosted field was clicked.
            guard window.makeFirstResponder(field), let text = field.currentEditor() as? NSTextView else {
                return false
            }

            let insertion = text.characterIndexForInsertion(at: text.convert(point, from: self))
            if insertion != NSNotFound { text.setSelectedRange(NSRange(location: insertion, length: 0)) }

            return true
        }

        override func mouseDown(with event: NSEvent) {
            let clicked = row(at: convert(event.locationInWindow, from: nil))
            if event.clickCount == 2, let coordinator,
                (coordinator.parent.ledgerStyle || coordinator.parent.singleEntrySelection),
                coordinator.activateRow(clicked) { return }

            super.mouseDown(with: event)
        }

        override func keyDown(with event: NSEvent) {
            let modified = event.modifierFlags.intersection([.command, .shift, .option, .control])
            let key = event.charactersIgnoringModifiers

            // The Delete and Forward Delete keys emit different characters on macOS.
            if modified.isEmpty, !event.isARepeat, key == "\u{7f}" || key == "\u{f728}",
                let window, window.firstResponder === self, window.attachedSheet == nil,
                coordinator?.requestDeletion(of: selectedRowIndexes) == true
            {
                return
            }

            if let coordinator, coordinator.parent.singleEntrySelection, modified.isEmpty,
                selectedRowIndexes.count == 1,
                key == "\r" || key == "\u{3}", coordinator.activateRow(selectedRow)
            {
                return
            }

            super.keyDown(with: event)
        }
    }

    private final class LedgerHost<Content: View>: NSHostingView<Content> {
        var interactive = true

        override func hitTest(_ point: NSPoint) -> NSView? { interactive ? super.hitTest(point) : nil }
    }

    private final class HostedRow<Content: View>: NSTableRowView {
        let host: LedgerHost<Content>

        init(_ entry: Content, interactive: Bool = true) {
            host = LedgerHost(rootView: entry)
            super.init(frame: .zero)
            host.interactive = interactive
            host.sizingOptions = []
            host.frame = bounds
            host.autoresizingMask = [.width, .height]
            addSubview(host)
        }

        required init?(coder: NSCoder) { nil }
    }
}
