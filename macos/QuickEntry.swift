import AppKit
import SwiftUI

final class TransactionDraft: ObservableObject {
    @Published var date = Date.now
    @Published var fields: [String: String] = [:]
    @Published var showCalendar = false
    @Published var focusPayee = false
    @Published private var rememberedLabels: [String] = []
    private var suggestedFields: Set<String> = []
    private var previewedInput: [String: String]?
    private var manuallyEntered: Set<String> = []
    private var originalEdit: (fields: [String: String], date: String)?

    var classificationInput: [String: String] { fields.filter { ["payee", "debit", "credit"].contains($0.key) } }

    var values: Object {
        var result: Object = fields
        result["date"] = Self.dateFormatter.string(from: date)
        result["classification_previewed"] = previewedInput == classificationInput || manuallyEntered.contains("labels")
        return result
    }

    var changedPayeeOrDirection: Bool {
        guard let original = originalEdit?.fields else { return false }

        let payee = fields["payee", default: ""].trimmingCharacters(in: .whitespacesAndNewlines)
        let hasDebit = !fields["debit", default: ""].trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        let hasCredit = !fields["credit", default: ""].trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        guard !payee.isEmpty, hasDebit != hasCredit else { return false }

        let originalDebit = !original["debit", default: ""].isEmpty
        return hasDebit != originalDebit
            || payee.caseInsensitiveCompare(original["payee", default: ""]) != .orderedSame
    }

    var hasUnsavedChanges: Bool {
        guard let originalEdit else { return false }

        return fields != originalEdit.fields || Self.dateFormatter.string(from: date) != originalEdit.date
    }

    var additionalLabels: [String] {
        guard !rememberedLabels.isEmpty else { return [] }

        let existing = Set(Self.labelNames(fields["labels", default: ""]).map { $0.lowercased() })
        return rememberedLabels.filter { !existing.contains($0.lowercased()) }
    }

    private static func labelNames(_ text: String) -> [String] {
        text.split(separator: ",").map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
    }

    func clear(focus: Bool = false) {
        fields = [:]
        date = .now
        showCalendar = false
        suggestedFields = []
        previewedInput = nil
        manuallyEntered = []
        originalEdit = nil
        rememberedLabels = []
        focusPayee = focus
    }

    func load(fields: [String: String], date: String) {
        clear(focus: true)
        self.fields = fields
        self.date = Self.dateFormatter.date(from: date) ?? .now
        originalEdit = (fields, Self.dateFormatter.string(from: self.date))
    }

    func suggest(category: String, labels: String) {
        for (key, value) in [("category", category), ("labels", labels)] where !manuallyEntered.contains(key) {
            fields[key] = value
            suggestedFields.insert(key)
        }

        previewedInput = classificationInput
    }

    func setField(_ key: String, to value: String) {
        if !rememberedLabels.isEmpty, fields[key] != value, ["payee", "debit", "credit"].contains(key) {
            rememberedLabels = []
        }

        if key == "category" || key == "labels" {
            manuallyEntered.insert(key)
            suggestedFields.remove(key)
        }

        fields[key] = value
        if let previewedInput, previewedInput != classificationInput {
            for field in suggestedFields { fields.removeValue(forKey: field) }

            suggestedFields.removeAll()
            self.previewedInput = nil
        }
    }

    func offerRememberedLabels(_ text: String) { rememberedLabels = Self.labelNames(text) }

    func applySuggestedLabels() {
        let current = Self.labelNames(fields["labels", default: ""])
        setField("labels", to: (current + additionalLabels).joined(separator: ", "))
    }

    static let dateFormatter = {
        let formatter = DateFormatter()
        formatter.calendar = Calendar(identifier: .gregorian)
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "yyyy-MM-dd"
        return formatter
    }()
}

final class QuickEntryLayout: ObservableObject {
    @Published private(set) var columns: [String: CGRect] = [:]
    private weak var table: NSTableView?
    private var ledgerWidths: [String: CGFloat] = [:]
    private static let amountFont = NSFont.monospacedDigitSystemFont(ofSize: 12, weight: .regular)
    private static let amountAttributes: [NSAttributedString.Key: Any] = [.font: amountFont]

    func update(from table: NSTableView) {
        self.table = table
        let frames = Dictionary(
            uniqueKeysWithValues: table.tableColumns.enumerated().map { index, column in
                (column.identifier.rawValue, table.rect(ofColumn: index))
            })
        if columns != frames { columns = frames }
    }

    func measureAmounts(in rows: [[String]]) {
        for (title, index, minimum) in [("Debit", 3, 78.0), ("Credit", 4, 78.0), ("Balance", 5, 91.0)] {
            ledgerWidths[title] = rows.lazy.filter { $0.indices.contains(index) && !$0[index].isEmpty }.map {
                Self.amountWidth(index == 3 ? "-" + $0[index] : $0[index])
            }.reduce(minimum, max)
        }
    }

    func fitAmounts(_ input: [String: String]) {
        for (title, key) in [("Debit", "debit"), ("Credit", "credit"), ("Balance", "balance")] {
            guard let column = table?.tableColumns.first(where: { $0.identifier.rawValue == title }),
                let minimum = ledgerWidths[title]
            else { continue }

            let value = input[key, default: ""]
            let labelWidth = Self.amountWidth(column.title)
            let width = value.isEmpty ? max(minimum, labelWidth) : max(minimum, labelWidth, Self.amountWidth(value))
            if column.minWidth != width { column.minWidth = width }
        }
    }

    private static func amountWidth(_ text: String) -> CGFloat {
        ceil((text as NSString).size(withAttributes: amountAttributes).width) + 22
    }

    func cell<Content: View>(_ column: String, spanning spanEnd: String? = nil, alignment: Alignment = .leading,
        @ViewBuilder content: () -> Content) -> some View {
        let start = columns[column]
        var rect = start ?? .zero
        if let spanEnd, let start, let end = columns[spanEnd], abs(start.maxX - end.minX) <= 4 {
            rect = start.union(end)
        }

        return content().padding(.horizontal, 10).frame(
            width: rect.width, height: QuickEntry.lineHeight, alignment: alignment
        ).clipped().contentShape(Rectangle()).offset(x: rect.minX)
    }

    func row<Content: View>(_ color: Color, @ViewBuilder content: () -> Content) -> some View {
        ZStack(alignment: .topLeading, content: content).frame(maxWidth: .infinity, alignment: .leading)
            .frame(height: QuickEntry.lineHeight).background(color)
    }
}

struct QuickEntry: View {
    static let lineHeight: CGFloat = 26
    @ObservedObject var model: DesktopModel
    @ObservedObject var draft: TransactionDraft
    @ObservedObject var layout = QuickEntryLayout()
    var standalone = false
    var transaction: Int?
    var balance: String?
    @FocusState private var focus: String?

    var body: some View {
        let editing = transaction != nil
        let archived = !editing && model.account?.archived == true
        let readyToFocus = draft.focusPayee && model.workflow == nil && !model.busy && !archived
        Group {
            if archived {
                Text("Restore this account to add transactions.").foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, 10)
            } else if standalone {
                standaloneFields
            } else {
                alignedFields
            }
        }.frame(height: Self.lineHeight * 2).overlay(
            alignment: .bottom
        ) { Color.accentColor.opacity(0.45).frame(height: 1) }.font(.system(size: 12)).disabled(
            model.busy || (!editing && model.inlineTransaction != nil)
        ).task(id: readyToFocus) {
            guard readyToFocus else { return }

            await Task.yield()
            let isCurrentDraft = editing ? model.inlineTransaction == transaction : model.draft === draft
            guard !Task.isCancelled, isCurrentDraft, draft.focusPayee else { return }

            focus = "payee"
            draft.focusPayee = false
        }.onChange(of: focus) { previous, next in
            if next == "category" || ["payee", "debit", "credit"].contains(previous ?? "") {
                model.lookupDraftClassification(draft, editing: transaction)
            }
        }.onChange(of: draft.classificationInput) { previous, next in
            if !standalone && (previous["debit"] != next["debit"] || previous["credit"] != next["credit"]) {
                layout.fitAmounts(next)
            }
        }.onExitCommand { if editing { model.cancelInlineEdit() } }
    }

    private var alignedFields: some View {
        VStack(spacing: 0) {
            layout.row(Color.accentColor.opacity(0.08)) {
                layout.cell("Date") { dateEditor }

                layout.cell("Payee", spanning: "Category / Labels") { editor("Payee", "payee") }

                layout.cell("Debit") { debitEditor }

                layout.cell("Credit") { creditEditor }
            }

            layout.row(Color.accentColor.opacity(0.13)) {
                layout.cell("Payee") { categoryEditor }

                layout.cell("Category / Labels") { labelsEditor }

                layout.cell("Debit", spanning: "Credit") { editor("Memo", "memo") }

                layout.cell("Balance", alignment: .trailing) {
                    Text(balance ?? model.account?.balance ?? "").monospacedDigit().lineLimit(1)
                }

                layout.cell("Date") { submitButtons }
            }
        }
    }

    private var standaloneFields: some View {
        VStack(spacing: 0) {
            HStack(spacing: 12) {
                dateEditor.fixedSize()
                editor("Payee", "payee").frame(maxWidth: .infinity)
                debitEditor.frame(width: 110)
                creditEditor.frame(width: 110)
            }.padding(.horizontal, 10).frame(height: Self.lineHeight).background(Color.accentColor.opacity(0.08))
            HStack(spacing: 12) {
                submitButtons.fixedSize()
                categoryEditor
                editor("Labels", "labels")
                editor("Memo", "memo")
            }.padding(.horizontal, 10).frame(height: Self.lineHeight).background(Color.accentColor.opacity(0.13))
        }
    }

    private var debitEditor: some View { editor(model.account?.debitLabel ?? "Debit", "debit", money: true) }

    private var labelsEditor: some View {
        HStack(spacing: 5) {
            editor("Labels", "labels")
            let suggestions = draft.additionalLabels
            if transaction != nil && !suggestions.isEmpty {
                Button(action: draft.applySuggestedLabels) { Image(systemName: "tag") }.buttonStyle(.borderless)
                    .fixedSize().accessibilityLabel("Apply Suggested Labels").help(
                        "Apply Suggested Labels: \(suggestions.joined(separator: ", "))")
            }
        }
    }

    private var creditEditor: some View { editor(model.account?.creditLabel ?? "Credit", "credit", money: true) }

    private var hasDraftInput: Bool {
        draft.fields.values.contains { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
    }

    private var submitButtons: some View {
        HStack(spacing: 8) {
            Button(transaction == nil ? "Add" : "Save", action: submit).foregroundStyle(
                transaction == nil ? Color.accentColor : Color.primary
            ).help(transaction == nil ? "Add transaction (Return)" : "Save transaction (Return)")
                .disabled(transaction == nil && !hasDraftInput)
            if transaction != nil { Button("Cancel", action: model.cancelInlineEdit).help("Cancel edit (Escape)") }
        }.buttonStyle(.borderless)
    }

    private var categoryEditor: some View {
        let query = draft.fields["category", default: ""].trimmingCharacters(in: .whitespacesAndNewlines)
        let categories = model.ledger["categories"] as? [String] ?? []
        let options = query.count < 3 ? categories : categories.filter { $0.localizedCaseInsensitiveContains(query) }

        return HStack(spacing: 3) {
            editor("Category", "category")
            Menu {
                if options.isEmpty { Text("No matching categories") }

                ForEach(options, id: \.self) { category in
                    Button(category) { draft.setField("category", to: category) }
                }
            } label: {
                Image(systemName: "chevron.down").font(.system(size: 8))
            }.menuStyle(.borderlessButton).menuIndicator(.hidden).fixedSize().accessibilityLabel("Choose a category")
        }
    }

    private var dateEditor: some View {
        let date = TransactionDraft.dateFormatter.string(from: draft.date)
        return Button {
            draft.showCalendar.toggle()
        } label: {
            HStack(spacing: 4) {
                Text(date).monospacedDigit()
                Image(systemName: "chevron.down").font(.system(size: 8))
            }
        }.buttonStyle(.borderless).accessibilityLabel("Transaction date").accessibilityValue(date)
            .popover(isPresented: $draft.showCalendar) {
                DatePicker("Transaction date", selection: $draft.date, displayedComponents: .date).datePickerStyle(
                    .graphical
                ).labelsHidden().padding(8).onChange(of: draft.date) { draft.showCalendar = false }
            }
    }

    private func editor(_ prompt: String, _ key: String, money: Bool = false) -> some View {
        TextField(prompt, text: Binding(get: { draft.fields[key, default: ""] }, set: { draft.setField(key, to: $0) }))
            .textFieldStyle(.plain).multilineTextAlignment(money ? .trailing : .leading).monospacedDigit().focused(
                $focus, equals: key
            ).accessibilityLabel(key == "labels" ? "Labels (comma separated)" : prompt).onSubmit(submit)
    }

    private func submit() {
        if transaction != nil {
            model.saveInlineEdit()
        } else if hasDraftInput {
            model.request("ledger.new_transaction", values: draft.values, context: ["quick": true])
        }
    }
}
