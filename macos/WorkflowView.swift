import AppKit
import Observation
import SwiftUI

@Observable final class SplitAllocation: Identifiable {
    let id = UUID()
    let counterpart: String
    let equityCategory: String
    let equityDirection: String
    var account: String { didSet { if !account.isEmpty { category = "" } } }

    var category: String
    var amount: String

    init(_ row: [String: String] = [:]) {
        let account = row["account"] ?? ""
        counterpart = row["counterpart"] ?? ""
        equityCategory = row["equity_category"] ?? ""
        equityDirection = row["equity_direction"] ?? ""
        self.account = account
        category = account.isEmpty ? row["category"] ?? "" : ""
        amount = row["amount"] ?? ""
    }

    var values: [String: String] {
        ["account": account, "category": category, "amount": amount, "counterpart": counterpart,
            "equity_category": equityCategory, "equity_direction": equityDirection]
    }
}

final class WorkflowDraft: ObservableObject {
    @Published var values: Object
    @Published var selected: Set<Int> = []
    @Published var allocations: [SplitAllocation]
    private let splitKey: String?

    init(_ workflow: Workflow) {
        let splitKey = workflow.fields.first { $0["kind"] as? String == "split" }?["key"] as? String
        let fields: [(String, Any)] = workflow.fields.compactMap { field in
            guard let key = field["key"] as? String else { return nil }

            return (key, field["value"] ?? "")
        }

        var values = Dictionary(uniqueKeysWithValues: fields)
        let rows = splitKey.flatMap { values.removeValue(forKey: $0) as? [[String: String]] } ?? []
        self.splitKey = splitKey
        self.values = values
        allocations = rows.map(SplitAllocation.init)
    }

    var submission: Object {
        var result = values
        if let splitKey { result[splitKey] = allocations.map(\.values) }

        return result
    }
}

struct WorkflowView: View {
    @ObservedObject var model: DesktopModel
    let workflow: Workflow
    private let guideTopics: [UserGuideTopic]
    @StateObject private var draft: WorkflowDraft

    private var values: Object {
        get { draft.values }

        nonmutating set { draft.values = newValue }
    }

    private var selected: Set<Int> {
        get { draft.selected }

        nonmutating set { draft.selected = newValue }
    }

    private var reconciliationDifference: Decimal? {
        guard let field = workflow.fields.first(where: { $0["amounts"] != nil }), let key = field["key"] as? String,
            let amounts = field["amounts"] as? [String: Int], let targetText = field["target"] as? String,
            let target = Decimal(string: targetText)
        else { return nil }

        return (values[key] as? [String] ?? []).reduce(-target) { $0 + Decimal(amounts[$1] ?? 0) }
    }

    init(model: DesktopModel, workflow: Workflow) {
        self.model = model
        self.workflow = workflow
        guideTopics = (workflow.object["topics"] as? [Object] ?? []).compactMap(UserGuideTopic.init)
        _draft = StateObject(wrappedValue: WorkflowDraft(workflow))
    }

    var body: some View {
        let difference = reconciliationDifference
        let width: CGFloat = guideTopics.isEmpty && workflow.table == nil && workflow.kind != "image" ? 570 : 900
        VStack(alignment: .leading, spacing: 15) {
            Text(workflow.title).font(.title2.weight(.semibold))
            if !workflow.detail.isEmpty && workflow.kind != "text" {
                Text(workflow.detail).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            }

            if let table = workflow.table {
                let action = table["action"] as? String ?? ""
                NativeTable(
                    data: table, selected: selected, select: { selected = $0 },
                    activate: { id in if !action.isEmpty { model.request(action, context: ["transaction": id]) } }
                ).frame(minHeight: workflow.kind == "table" ? 360 : 145)
            }

            if !workflow.fields.isEmpty {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 12) {
                        ForEach(workflow.fields.indices, id: \.self) { index in
                            let field = workflow.fields[index]
                            if isVisible(field) {
                                editor(field)
                                if let hint = field["hint"] as? String {
                                    Text(hint).font(.callout).foregroundStyle(.secondary)
                                }
                            }
                        }
                    }.padding(.vertical, 3)
                }.frame(maxHeight: workflow.fields.count > 6 || workflow.table != nil ? 420 : 350).disabled(model.busy)
            }

            if !guideTopics.isEmpty {
                UserGuideView(topics: guideTopics)
            } else if workflow.kind == "text" {
                ScrollView {
                    Text(workflow.detail).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
                }.frame(height: 460)
            }

            if workflow.kind == "image", let path = workflow.object["path"] as? String,
                let image = NSImage(contentsOfFile: path)
            {
                Image(nsImage: image).resizable().scaledToFit().frame(maxHeight: 480)
            }

            if let error = model.error { Text(error).foregroundStyle(.red).textSelection(.enabled) }

            HStack {
                ForEach(workflow.buttons) { command in
                    Button(command.title) { model.invoke(command) }.disabled(!command.enabled)
                }

                Spacer()
                if let difference {
                    Text("Difference " + (difference / 100).formatted(.currency(code: "USD"))).monospacedDigit()
                        .foregroundStyle(difference == 0 ? Color.secondary : Color.red)
                }

                footer(difference: difference)
            }.disabled(model.busy)
        }.padding(22).frame(width: width).interactiveDismissDisabled(model.busy)
    }

    private func isVisible(_ field: Object) -> Bool {
        guard let key = field["visible_when"] as? String else { return true }
        if let allowed = field["visible_values"] as? [String], let value = values[key] as? String {
            return allowed.contains(value)
        }

        if let expected = field["visible_value"] as? Bool {
            return values[key] as? Bool == expected
        }


        if let expected = field["visible_value"] as? String {
            return values[key] as? String == expected
        }

        return values[key] as? Bool == true
    }

    @ViewBuilder private func footer(difference: Decimal?) -> some View {
        if workflow.kind == "form" {
            Button("Cancel") {
                if let action = workflow.context["cancel_action"] as? String {
                    model.request(action)
                } else {
                    model.dismiss()
                }
            }.keyboardShortcut(.cancelAction)
            Button(workflow.object["button"] as? String ?? "Save") {
                model.request(workflow.action, values: draft.submission, context: workflow.context, submitted: true)
            }.keyboardShortcut(.defaultAction).disabled(difference.map { $0 != 0 } ?? false)
        } else if let action = workflow.table?["action"] as? String, ["ledger.reveal", "equity.entry", "documents.details"].contains(action) {
            let result = selected.count == 1 ? selected.first : nil
            Button("Done") { model.dismiss() }.keyboardShortcut(.cancelAction)
            Button(action == "ledger.reveal" ? "Show in Ledger" : "Open Entry") {
                if let result { model.request(action, context: ["transaction": result]) }
            }.keyboardShortcut(.defaultAction).disabled(result == nil)
        } else {
            Button("Done") { model.dismiss() }.keyboardShortcut(.defaultAction)
        }
    }

    @ViewBuilder private func editor(_ field: Object) -> some View {
        let key = field["key"] as? String ?? ""
        let label = field["label"] as? String ?? ""
        let kind = field["kind"] as? String ?? ""
        let options = field["options"] as? [Object] ?? []
        switch kind {
        case "toggle": Toggle(label, isOn: binding(key, false))
        case "choice":
            Picker(label, selection: choiceBinding(key, options: options)) {
                ForEach(options.indices, id: \.self) { index in
                    Text(options[index]["label"] as? String ?? "").tag(options[index]["value"] as? String ?? "")
                }
            }

        case "checks":
            let checked = Set(values[key] as? [String] ?? [])
            LazyVStack(alignment: .leading, spacing: 7) {
                HStack {
                    Text(label).font(.headline)
                    if field["amounts"] != nil, !options.isEmpty {
                        Spacer()
                        Button("Select All") { values[key] = options.compactMap { $0["value"] as? String } }.disabled(
                            checked.count == options.count)
                        Button("Clear Selection") { values[key] = [String]() }.disabled(checked.isEmpty)
                    }
                }

                ForEach(options.indices, id: \.self) { index in
                    let option = options[index]
                    let value = option["value"] as? String ?? ""
                    Toggle(
                        option["label"] as? String ?? value,
                        isOn: Binding(
                            get: { checked.contains(value) },
                            set: { enabled in
                                var selected = values[key] as? [String] ?? []
                                if enabled {
                                    if !selected.contains(value) { selected.append(value) }
                                } else {
                                    selected.removeAll { $0 == value }
                                }

                                values[key] = selected
                            }))
                }
            }

        case "split": splitAllocations(label: label, options: options, accounts: field["accounts"] as? [Object] ?? [])
        case "import": importAllocations(key: key, label: label, options: options)
        case "open", "save":
            LabeledContent(label) {
                HStack {
                    TextField(label, text: binding(key, "")).labelsHidden()
                    Button("Browse…") { chooseFile(key, save: kind == "save") }
                }
            }

        case "suggest": LabeledContent(label) { suggestedText(label, text: binding(key, ""), options: options) }

        case "date":
            LabeledContent(label) {
                DatePicker(label, selection: dateBinding(key), displayedComponents: .date).labelsHidden()
            }

        default: TextField(label, text: binding(key, ""))
        }
    }

    private func splitAllocations(label: String, options: [Object], accounts: [Object]) -> some View {
        LazyVStack(alignment: .leading, spacing: 8) {
            Text(label).font(.headline)
            ForEach(draft.allocations) { row in
                @Bindable var row = row
                HStack {
                    if !accounts.isEmpty {
                        Picker("Destination", selection: $row.account) {
                            ForEach(accounts.indices, id: \.self) { index in
                                let account = accounts[index]
                                Text(account["label"] as? String ?? "").tag(account["value"] as? String ?? "")
                            }
                        }.labelsHidden().accessibilityLabel("Allocation destination").frame(width: 205)
                    }

                    if row.account.isEmpty {
                        suggestedText("Category", text: $row.category, options: options)
                    } else {
                        Spacer()
                    }

                    TextField("Signed amount", text: $row.amount).multilineTextAlignment(.trailing).monospacedDigit()
                        .frame(width: 110)
                    Button(role: .destructive) {
                        draft.allocations.removeAll { $0.id == row.id }
                    } label: {
                        Image(systemName: "minus.circle")
                    }.accessibilityLabel("Remove allocation")
                }.textFieldStyle(.roundedBorder)
            }

            Button("Add Allocation", systemImage: "plus") { draft.allocations.append(SplitAllocation()) }
        }
    }

    private func importAllocations(key: String, label: String, options: [Object]) -> some View {
        let rows = values[key] as? [[String: String]] ?? []
        return LazyVStack(alignment: .leading, spacing: 8) {
            Text(label).font(.headline)
            ForEach(rows.indices, id: \.self) { index in
                let item = rows[index]
                let caption = [item["date"], item["payee"], item["amount"]].compactMap { $0 }.joined(separator: " · ")
                HStack {
                    Text(caption).font(.caption).frame(width: 245, alignment: .leading).lineLimit(1)
                    suggestedText("Category", text: rowBinding(key, index, "category"), options: options)
                    TextField("Labels", text: rowBinding(key, index, "labels"))
                }.textFieldStyle(.roundedBorder)
            }
        }
    }

    private func suggestedText(_ label: String, text: Binding<String>, options: [Object]) -> some View {
        HStack(spacing: 5) {
            TextField(label, text: text).labelsHidden().accessibilityLabel(label)
            let needle = text.wrappedValue
            let filtered = options.filter {
                needle.isEmpty || ($0["label"] as? String ?? "").localizedCaseInsensitiveContains(needle)
            }

            if !filtered.isEmpty {
                Menu {
                    ForEach(Array(filtered.prefix(60).enumerated()), id: \.offset) { _, option in
                        Button(option["label"] as? String ?? "") {
                            text.wrappedValue = option["value"] as? String ?? ""
                        }
                    }
                } label: {
                    Image(systemName: "list.bullet")
                }.menuStyle(.borderlessButton).fixedSize().accessibilityLabel("Suggestions")
            }
        }
    }

    private func binding<T>(_ key: String, _ fallback: T) -> Binding<T> {
        Binding(get: { values[key] as? T ?? fallback }, set: { values[key] = $0 })
    }

    private func rowBinding(_ key: String, _ index: Int, _ column: String) -> Binding<String> {
        Binding {
            let rows = values[key] as? [[String: String]] ?? []
            return rows.indices.contains(index) ? rows[index][column] ?? "" : ""
        } set: { value in
            var rows = values[key] as? [[String: String]] ?? []
            guard rows.indices.contains(index) else { return }

            rows[index][column] = value
            if column == "category", let payee = rows[index]["payee"], let amount = rows[index]["amount"] {
                let group = normalizedPayee(payee)
                let debit = amount.hasPrefix("-")
                for candidate in (index + 1)..<rows.count
                where normalizedPayee(rows[candidate]["payee"] ?? "") == group
                    && (rows[candidate]["amount"]?.hasPrefix("-") ?? false) == debit
                { rows[candidate]["category"] = value }
            }

            values[key] = rows
        }
    }

    private func normalizedPayee(_ value: String) -> String {
        value.lowercased().split(whereSeparator: \.isWhitespace).joined(separator: " ")
    }

    private func dateBinding(_ key: String) -> Binding<Date> {
        let formatter = DateFormatter()
        formatter.calendar = Calendar(identifier: .gregorian)
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "yyyy-MM-dd"
        return Binding(
            get: { formatter.date(from: values[key] as? String ?? "") ?? .now },
            set: { values[key] = formatter.string(from: $0) })
    }

    private func chooseFile(_ key: String, save: Bool) {
        let panel = save ? NSSavePanel() : NSOpenPanel()
        let current = values[key] as? String ?? ""
        if save && !current.isEmpty { panel.nameFieldStringValue = URL(fileURLWithPath: current).lastPathComponent }

        if current.hasPrefix("/") { panel.directoryURL = URL(fileURLWithPath: current).deletingLastPathComponent() }

        if panel.runModal() == .OK, let url = panel.url { values[key] = url.path }
    }

    private func choiceBinding(_ key: String, options: [Object]) -> Binding<String> {
        guard key == "attachment", workflow.action == "ledger.attachment", workflow.context["mode"] as? String == "save"
        else { return binding(key, "") }

        func filename(for id: String?) -> String? {
            options.first { $0["value"] as? String == id }?["label"] as? String
        }

        return Binding(
            get: { values[key] as? String ?? "" },
            set: { selection in
                var updated = values
                let path = updated["path"] as? String ?? ""
                if path.isEmpty || path == filename(for: updated[key] as? String) {
                    updated["path"] = filename(for: selection) ?? ""
                }

                updated[key] = selection
                values = updated
            })
    }
}
