import AppKit
import SwiftUI

struct NativeTable: NSViewRepresentable {
    let data: Object
    var selected: Set<Int> = []
    var focus: Int?
    var savedTransactionID: Int?
    var ledgerStyle = false
    var singleEntrySelection = false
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
        table.allowsMultipleSelection = !singleEntrySelection
        table.opensEntryOnReturn = singleEntrySelection
        table.allowsColumnReordering = !ledgerStyle
        table.columnAutoresizingStyle =
            ledgerStyle ? .uniformColumnAutoresizingStyle : .lastColumnOnlyAutoresizingStyle
        table.rowHeight = 26
        table.dataSource = context.coordinator
        table.delegate = context.coordinator
        table.target = context.coordinator
        table.doubleAction = #selector(Coordinator.doubleClick(_:))
        if ledgerStyle || singleEntrySelection {
            table.activateRow = { [weak coordinator = context.coordinator] row in coordinator?.activateRow(row) ?? false
            }
        }

        if draftModel != nil {
            table.menuForEvent = { [weak coordinator = context.coordinator, weak table] event in
                guard let table else { return nil }

                return coordinator?.ledgerMenu(for: event, in: table)
            }

            table.cancelEdit = { [weak coordinator = context.coordinator] in
                guard let model = coordinator?.parent.draftModel, model.inlineTransaction != nil else { return false }

                model.cancelInlineEdit()
                return true
            }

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

    func updateNSView(_ scroll: NSScrollView, context: Context) {
        guard let table = scroll.documentView as? NSTableView else { return }

        let coordinator = context.coordinator
        let previousSavedID = coordinator.parent.savedTransactionID
        coordinator.parent = self
        coordinator.updating = true
        defer { coordinator.updating = false }

        let headers = data["headers"] as? [String] ?? []
        let rows = data["rows"] as? [[String]] ?? []
        let ids = (data["ids"] as? [Any] ?? []).map { $0 as? Int }

        let details = (data["details"] as? [Object] ?? []).map(LedgerDetails.init)
        let account = draftModel?.account
        let draftAccount = headers.isEmpty ? nil : account?.id
        let editing = draftModel?.inlineTransaction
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

        let editingChanged = coordinator.editing != editing
        let rowsChanged = coordinator.rows != rows
        let reload =
            headersChanged || rowsChanged || coordinator.ids != ids || coordinator.draftAccount != draftAccount
            || coordinator.details != details || editingChanged
        if reload {
            let origin = scroll.contentView.bounds.origin
            coordinator.rows = rows
            coordinator.ids = ids
            coordinator.details = details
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

        let indexes = IndexSet(ids.indices.filter { index in ids[index].map(selected.contains) ?? false })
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
        var parent: NativeTable
        var headers: [String] = []
        var rows: [[String]] = []
        var ids: [Int?] = []
        var details: [LedgerDetails] = []
        var updating = false
        var focus: Int?
        var draftAccount: Int?
        var liability: Bool?
        var editing: Int?
        let draftLayout = QuickEntryLayout()
        private var layoutScheduled = false
        private var needsMeasurement = false
        private var needsAmountFit = false
        var draftFocusRequest: Int
        var navigation: Int?

        @MainActor init(_ parent: NativeTable) {
            self.parent = parent
            draftFocusRequest = parent.draftModel?.draftFocusRequest ?? 0
        }

        func numberOfRows(in tableView: NSTableView) -> Int { rows.count + (draftAccount == nil ? 0 : 1) }

        func tableView(_ tableView: NSTableView, heightOfRow row: Int) -> CGFloat {
            draftAccount == nil ? tableView.rowHeight : QuickEntry.lineHeight * 2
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
            let label =
                tableView.makeView(withIdentifier: id, owner: nil) as? NSTextField ?? NSTextField(labelWithString: "")
            let text = rows[row][column]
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

            return label
        }

        func tableViewSelectionDidChange(_ notification: Notification) {
            guard !updating, let table = notification.object as? NSTableView else { return }

            parent.select(
                Set(table.selectedRowIndexes.compactMap { index in ids.indices.contains(index) ? ids[index] : nil }))
        }

        @objc func doubleClick(_ table: NSTableView) { _ = activateRow(table.clickedRow) }

        func activateRow(_ row: Int) -> Bool {
            guard ids.indices.contains(row), let id = ids[row], id != editing else { return false }

            if details.indices.contains(row), !details[row].canEdit { return false }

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
            let selectedIDs = selectedRows.compactMap { ids.indices.contains($0) ? ids[$0] : nil }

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

    private final class MenuTable: NSTableView {
        var menuForEvent: (@MainActor (NSEvent) -> NSMenu?)?
        var activateRow: ((Int) -> Bool)?
        var cancelEdit: (() -> Bool)?
        var opensEntryOnReturn = false

        override func menu(for event: NSEvent) -> NSMenu? { menuForEvent?(event) ?? super.menu(for: event) }

        override func cancelOperation(_ sender: Any?) { if cancelEdit?() != true { super.cancelOperation(sender) } }

        override func validateProposedFirstResponder(_ responder: NSResponder, for event: NSEvent?) -> Bool {
            if let view = responder as? NSView {
                let index = row(for: view)

                // AppKit can reject controls inside a draft row because the row itself cannot be selected.
                if index >= 0, rowView(atRow: index, makeIfNecessary: false) is HostedRow<QuickEntry>,
                    (view as? NSControl)?.isEnabled != false
                {
                    return true
                }
            }

            return super.validateProposedFirstResponder(responder, for: event)
        }

        override func mouseDown(with event: NSEvent) {
            let clicked = row(at: convert(event.locationInWindow, from: nil))
            if event.clickCount == 2, activateRow?(clicked) == true { return }

            super.mouseDown(with: event)
        }

        override func keyDown(with event: NSEvent) {
            let modified = event.modifierFlags.intersection([.command, .shift, .option, .control])
            if opensEntryOnReturn, modified.isEmpty, selectedRowIndexes.count == 1,
                ["\r", "\u{3}"].contains(event.charactersIgnoringModifiers ?? ""), activateRow?(selectedRow) == true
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
