import SwiftUI

struct LedgerDetails: Equatable {
    enum PostingKind: String {
        case document, adjustment

        var title: String {
            switch self {
            case .document: "Document posting"
            case .adjustment: "Journal adjustment"
            }
        }

        var editHelp: String {
            switch self {
            case .document: "Review posted document activity in Invoices, Bills, or Payments and Advances."
            case .adjustment: "Use Reverse Journal Adjustment to correct a posted adjustment."
            }
        }
    }

    let category: String
    let labels: String
    let clearance: String
    let state: String
    let reviewed: Bool
    let tax: Bool
    let attachments: Int
    let transfer: Bool
    let split: Bool
    let splitAllocation: Bool
    let assetTransaction: Bool
    let canSplit: Bool
    let splitCategories: String
    let postingKind: PostingKind?

    init(_ data: Object) {
        splitAllocation = data["split_allocation"] as? Bool ?? false
        assetTransaction = data["asset_transaction"] as? Bool ?? false
        category = splitAllocation ? "Split allocation" : data["category"] as? String ?? ""
        labels = data["labels"] as? String ?? ""
        clearance = data["clearance"] as? String ?? ""
        state = data["state"] as? String ?? "posted"
        reviewed = data["reviewed"] as? Bool ?? false
        tax = data["tax"] as? Bool ?? false
        attachments = data["attachments"] as? Int ?? 0
        transfer = data["transfer"] as? Bool ?? false
        split = data["split"] as? Bool ?? false
        canSplit = data["can_split"] as? Bool ?? false
        splitCategories = data["split_categories"] as? String ?? ""
        postingKind = (data["posting_kind"] as? String).flatMap(PostingKind.init(rawValue:))
    }

    var splitActionTitle: String {
        if splitAllocation { return "Edit Original Split…" }

        return split ? "Edit Split…" : "Split Transaction…"
    }

    var canEdit: Bool { !transfer && postingKind == nil }

    var editHelp: String {
        if let postingKind { return postingKind.editHelp }

        if transfer { return "To change a linked transfer, delete it and record it again." }

        return splitAllocation ? "Open the split that created this allocation." : "Edit the selected transaction."
    }

    var canDelete: Bool { clearance != "reconciled" && !splitAllocation && postingKind == nil }

    var canChangeState: Bool { canDelete && !transfer }

    var statusSummary: String {
        [
            state == "posted" ? "" : state.capitalized, clearance.capitalized, reviewed ? "Reviewed" : "",
            tax ? "Tax-related" : "", postingKind?.title ?? ""
        ].filter { !$0.isEmpty }.joined(separator: " · ")
    }

    var attachmentSummary: String { attachments > 0 ? "\(attachments) attachment\(attachments == 1 ? "" : "s")" : "" }

    func summary(memo: String) -> String {
        [statusSummary, attachmentSummary, memo.isEmpty ? "" : "Memo: \(memo)"].filter { !$0.isEmpty }.joined(
            separator: " · ")
    }
}

struct SavedLedgerEntry: View {
    let values: [String]
    let details: LedgerDetails
    let account: LedgerAccount?
    @ObservedObject var layout: QuickEntryLayout
    var showsSaveConfirmation = false

    var body: some View {
        let status = details.statusSummary
        let memo = values[7]
        VStack(spacing: 0) {
            Color.clear.overlay(alignment: .topLeading) {
                ZStack(alignment: .topLeading) {
                    layout.cell(layout.columns["Date"]) { line(values[0]) }

                    layout.cell(layout.span("Payee", "Category / Labels")) { line(values[1]) }

                    layout.cell(layout.columns["Debit"], alignment: .trailing) {
                        money(values[3].isEmpty ? "" : "-" + values[3])
                    }

                    layout.cell(layout.columns["Credit"], alignment: .trailing) { money(values[4]) }

                    if showsSaveConfirmation {
                        layout.cell(layout.columns["Balance"], alignment: .trailing) {
                            Image(systemName: "checkmark.circle.fill").foregroundStyle(.green)
                        }
                    }
                }
            }

            Color.primary.opacity(0.035).overlay(alignment: .topLeading) {
                ZStack(alignment: .topLeading) {
                    if details.attachments > 0 {
                        layout.cell(layout.columns["Date"]) {
                            Label("\(details.attachments)", systemImage: "paperclip").font(.system(size: 11))
                                .foregroundStyle(.secondary).help(details.attachmentSummary)
                        }
                    }

                    layout.cell(layout.columns["Payee"]) {
                        line(
                            details.category, secondary: true,
                            help: details.splitAllocation
                                ? "Open the original split to change this account allocation." : details.splitCategories
                        )
                    }

                    layout.cell(layout.columns["Category / Labels"]) { line(details.labels, secondary: true) }

                    layout.cell(layout.span("Debit", "Credit")) {
                        HStack(spacing: 5) {
                            if !status.isEmpty { line(status, secondary: true).layoutPriority(1) }

                            if !memo.isEmpty {
                                if !status.isEmpty { line("·", secondary: true) }

                                line(memo, secondary: true)
                            }
                        }
                    }

                    layout.cell(layout.columns["Balance"], alignment: .trailing) {
                        money(values[5], runningBalance: true)
                    }
                }
            }
        }.overlay(alignment: .bottom) { Divider() }.frame(height: QuickEntry.lineHeight * 2).accessibilityElement(
            children: .ignore
        ).accessibilityLabel(accessibilitySummary(memo: memo))
    }

    private func accessibilitySummary(memo: String) -> String {
        [
            values[0], values[1], details.category, details.labels,
            values[3].isEmpty ? "" : "\(account?.debitLabel ?? "Debit") \(values[3])",
            values[4].isEmpty ? "" : "\(account?.creditLabel ?? "Credit") \(values[4])", "Running balance \(values[5])",
            details.summary(memo: memo)
        ].filter { !$0.isEmpty }.joined(separator: ", ")
    }

    private func line(_ text: String, secondary: Bool = false, help: String = "") -> some View {
        Text(text).font(.system(size: secondary ? 11 : 12)).foregroundStyle(
            secondary || details.state == "voided" ? Color.secondary : Color.primary
        ).strikethrough(details.state == "voided").lineLimit(1).help(help.isEmpty ? text : help)
    }

    private func money(_ text: String, runningBalance: Bool = false) -> some View {
        let color: Color =
            details.state == "voided"
            ? .secondary : text.hasPrefix("-") && !runningBalance ? Color(nsColor: .systemRed) : .primary
        return Text(text).font(.system(size: 12)).monospacedDigit().lineLimit(1).foregroundStyle(color).strikethrough(
            details.state == "voided"
        ).help(text)
    }
}
