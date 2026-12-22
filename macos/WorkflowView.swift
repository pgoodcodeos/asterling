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

@Observable final class ImportRow: Identifiable {
    private struct Group: Hashable {
        let payee: String
        let debit: Bool
    }

    let caption: String
    private(set) var values: [String: String]
    @ObservationIgnored private weak var nextMatch: ImportRow?

    private init(_ record: [String: String]) {
        values = record
        caption = [record["date"], record["payee"], record["amount"]].compactMap { $0 }.joined(separator: " · ")
    }

    static func rows(for records: [[String: String]]) -> [ImportRow] {
        // Payees and amounts stay fixed throughout the preview. Link later matches once.
        var last: [Group: ImportRow] = [:]
        return records.map { record in
            let row = ImportRow(record)
            guard let payee = record["payee"], let amount = record["amount"] else { return row }

            let normalized = payee.split(whereSeparator: \.isWhitespace).joined(separator: " ")
                .folding(options: .caseInsensitive, locale: nil)
            let group = Group(payee: normalized, debit: amount.hasPrefix("-"))
            last.updateValue(row, forKey: group)?.nextMatch = row
            return row
        }
    }

    var category: String {
        get { values["category"] ?? "" }
        set {
            var current: ImportRow? = self
            while let row = current {
                if row.category != newValue { row.values["category"] = newValue }

                current = row.nextMatch
            }
        }
    }

    var labels: String {
        get { values["labels"] ?? "" }
        set { values["labels"] = newValue }
    }
}

final class WorkflowDraft: ObservableObject {
    @Published var values: Object
    @Published var selected: Set<Int>
    @Published var allocations: [SplitAllocation]
    private let splitKey: String?
    private(set) var imports: [String: [ImportRow]] = [:]

    init(_ workflow: Workflow) {
        let splitKey = workflow.fields.first { $0["kind"] as? String == "split" }?["key"] as? String
        var values: Object = [:]
        for field in workflow.fields {
            guard let key = field["key"] as? String else { continue }

            if field["kind"] as? String == "import", let records = field["value"] as? [[String: String]] {
                imports[key] = ImportRow.rows(for: records)
            } else {
                values[key] = field["value"] ?? ""
            }
        }

        let rows = splitKey.flatMap { values.removeValue(forKey: $0) as? [[String: String]] } ?? []
        self.splitKey = splitKey
        self.values = values
        selected = workflow.selectedRow.map { [$0] } ?? []
        allocations = rows.map(SplitAllocation.init)
    }

    var submission: Object {
        var result = values
        if let splitKey { result[splitKey] = allocations.map(\.values) }

        for (key, rows) in imports { result[key] = rows.map(\.values) }

        return result
    }

    func hint(for field: Object) -> String? {
        if let hint = field["hint"] as? Object, let selector = hint["field"] as? String,
            let selection = values[selector] as? String, let messages = hint["messages"] as? [String: String]
        {
            return messages[selection]
        }

        return field["hint"] as? String
    }
}

struct WorkflowSheet: View {
    @ObservedObject var model: DesktopModel

    var body: some View {
        if let workflow = model.workflow {
            WorkflowView(model: model, workflow: workflow).id(workflow.id)
        }
    }
}

struct WorkflowView: View {
    @ObservedObject var model: DesktopModel
    let workflow: Workflow
    private let guideTopics: [UserGuideTopic]
    private let navigationCommands: [DesktopCommand]
    private let workflowCommands: [DesktopCommand]
    @StateObject private var draft: WorkflowDraft
    @FocusState private var accountFocus: String?

    private var visibleFieldIndices: [Int] {
        workflow.fields.indices.filter { isVisible(workflow.fields[$0]) }
    }

    private var assetRegister: Bool { workflow.rowAction == "property.toggle" }

    private var emptyAssetRegister: Bool { assetRegister && workflow.actionableRows.isEmpty }

    private var selectedResult: Int? {
        draft.selected.first.flatMap { workflow.actionableRows.contains($0) ? $0 : nil }
    }

    private var reconciliationDifference: Decimal? {
        guard let field = workflow.fields.first(where: { $0["amounts"] != nil }), let key = field["key"] as? String,
            let amounts = field["amounts"] as? [String: Int], let targetText = field["target"] as? String,
            let target = Decimal(string: targetText)
        else { return nil }

        return (draft.values[key] as? [String] ?? []).reduce(-target) { $0 + Decimal(amounts[$1] ?? 0) }
    }

    init(model: DesktopModel, workflow: Workflow) {
        self.model = model
        self.workflow = workflow
        guideTopics = (workflow.object["topics"] as? [Object] ?? []).compactMap(UserGuideTopic.init)
        let navigationActions = Set(workflow.object["navigation_actions"] as? [String] ?? [])
        navigationCommands = workflow.buttons.filter { navigationActions.contains($0.action) }
        workflowCommands = workflow.buttons.filter { !navigationActions.contains($0.action) }
        _draft = StateObject(wrappedValue: WorkflowDraft(workflow))
    }

    var body: some View {
        let difference = reconciliationDifference
        let accountForm = workflow.action == "ledger.account"
        let wide = !guideTopics.isEmpty || workflow.table != nil || workflow.kind == "image"
        let width: CGFloat = if accountForm {
            530
        } else if emptyAssetRegister {
            650
        } else {
            wide ? 900 : 570
        }
        VStack(alignment: .leading, spacing: 15) {
            Text(workflow.title).font(.title2.weight(.semibold)).lineLimit(2).help(workflow.title)
            if !workflow.detail.isEmpty && workflow.kind != "text" {
                workflowMessage(workflow.detail, color: .secondary, maxHeight: 100)
            }

            if !navigationCommands.isEmpty {
                assetNavigation.disabled(model.busy)
            }

            if let table = workflow.table, !emptyAssetRegister {
                resultTable(table)
            }

            if accountForm {
                accountFields.disabled(model.busy)
            } else if !workflow.fields.isEmpty {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 12) {
                        ForEach(visibleFieldIndices, id: \.self) { index in
                            let field = workflow.fields[index]
                            editor(field)
                            if let hint = draft.hint(for: field) {
                                Text(hint).font(.callout).foregroundStyle(.secondary)
                            }
                        }
                    }.padding(.vertical, 3)
                }.frame(maxHeight: workflow.table == nil ? 420 : 260).disabled(model.busy)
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

            if let error = model.error { workflowMessage(error, color: .red, maxHeight: 70) }

            if assetRegister {
                Divider()
                assetFooter.disabled(model.busy)
            } else {
                VStack(alignment: .leading, spacing: 12) {
                    if workflowCommands.count > 2 {
                        LazyVGrid(columns: Array(repeating: GridItem(.flexible(), alignment: .leading), count: 3)) {
                            workflowButtons
                        }
                    }

                    HStack {
                        if workflowCommands.count <= 2 { workflowButtons }

                        Spacer()
                        if let difference {
                            Text("Difference " + (difference / 100).formatted(.currency(code: "USD"))).monospacedDigit()
                                .foregroundStyle(difference == 0 ? Color.secondary : Color.red)
                        }

                        footer(difference: difference)
                    }
                }.disabled(model.busy)
            }
        }.padding(22).frame(width: width).interactiveDismissDisabled(model.busy)
            .onExitCommand(perform: cancel)
    }

    private var assetNavigation: some View {
        let scopeActions: Set<String> = ["property.register", "property.transactions"]
        let registerCommands = navigationCommands.filter { !scopeActions.contains($0.action) }
        let scopeCommands = navigationCommands.filter { scopeActions.contains($0.action) }
        return ViewThatFits(in: .horizontal) {
            HStack(spacing: 8) {
                assetNavigationButtons(registerCommands).fixedSize()
                Spacer(minLength: 16)
                assetNavigationButtons(scopeCommands).fixedSize()
            }
            VStack(alignment: .leading, spacing: 8) {
                assetNavigationButtons(registerCommands)
                assetNavigationButtons(scopeCommands)
            }
        }
    }

    private func assetNavigationButtons(_ commands: [DesktopCommand]) -> some View {
        HStack(spacing: 8) {
            ForEach(commands) { command in
                if command.action == "property.acquire" {
                    let addAsset = Button(command.title, systemImage: "plus") { invoke(command) }
                        .labelStyle(.titleAndIcon).disabled(!command.enabled)
                    if emptyAssetRegister {
                        addAsset.buttonStyle(.borderedProminent)
                            .keyboardShortcut(command.enabled ? .defaultAction : nil)
                    } else {
                        addAsset.buttonStyle(.bordered)
                    }
                } else {
                    workflowButton(command)
                }
            }
        }
    }

    @ViewBuilder private func resultTable(_ data: Object) -> some View {
        let table = NativeTable(data: data, selected: draft.selected, focus: workflow.selectedRow,
            singleEntrySelection: workflow.rowAction != nil, expandedAsset: workflow.expandedAsset,
            select: { draft.selected = $0 }, activate: openRow)
        if assetRegister {
            let border = RoundedRectangle(cornerRadius: 8)
            table.frame(height: table.assetRegisterHeight)
                .clipShape(border).overlay { border.strokeBorder(.quaternary).allowsHitTesting(false) }
        } else {
            table.frame(height: workflow.fields.isEmpty ? 350 : 165)
        }
    }

    private var assetFooter: some View {
        HStack(spacing: 8) {
            if let id = workflow.expandedAsset, selectedResult == id, let name = workflow.expandedAssetName {
                let activity = workflowCommands.first { $0.action == "property.activity" }
                let menuCommands = workflowCommands.filter { $0.action != "property.activity" }
                let groups = Dictionary(grouping: menuCommands, by: \.section).sorted { $0.key < $1.key }
                    .map { DesktopMenuSection(id: $0.key, commands: $0.value) }
                Text(name).font(.callout.weight(.semibold)).lineLimit(1).help(name)
                if let activity { workflowButton(activity).fixedSize() }
                if !groups.isEmpty {
                    Menu("Asset Actions") {
                        MenuSections(groups: groups, item: workflowButton)
                    }.menuOrder(.fixed).fixedSize().accessibilityLabel("Asset Actions for \(name)")
                }
            }

            Spacer(minLength: 16)
            Button("Done") { model.dismiss() }.keyboardShortcut(.cancelAction)
            if let id = selectedResult, id < 0 {
                Button("Show in Ledger") { openRow(id) }.keyboardShortcut(.defaultAction)
            }
        }
    }

    private var accountFields: some View {
        VStack(alignment: .leading, spacing: 12) {
            ForEach(visibleFieldIndices, id: \.self) { index in
                let field = workflow.fields[index]
                let key = field["key"] as? String ?? ""
                let label = field["label"] as? String ?? ""
                if key == "balance" || key == "setup" {
                    Divider()
                }

                HStack(alignment: .top, spacing: 16) {
                    Text(label).font(.callout.weight(.medium)).frame(width: 146, alignment: .leading)
                        .padding(.top, 5).accessibilityHidden(true)

                    VStack(alignment: .leading, spacing: 6) {
                        accountInput(field, key: key, label: label)
                        if let hint = draft.hint(for: field) {
                            Text(hint).font(.caption).foregroundStyle(.secondary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                }
            }
        }.padding(16).background(Color.primary.opacity(0.035), in: RoundedRectangle(cornerRadius: 12))
            .overlay {
                RoundedRectangle(cornerRadius: 12).strokeBorder(Color.primary.opacity(0.08)).allowsHitTesting(false)
            }
            .defaultFocus($accountFocus, "name")
    }

    @ViewBuilder private func accountInput(_ field: Object, key: String, label: String) -> some View {
        if field["kind"] as? String == "choice" {
            choicePicker(binding(key, ""), label: label, options: field["options"] as? [Object] ?? [])
                .labelsHidden().accessibilityLabel(label).frame(maxWidth: .infinity, alignment: .leading)
        } else {
            TextField(label, text: binding(key, ""), prompt: Text(field["placeholder"] as? String ?? ""))
                .labelsHidden().accessibilityLabel(label).textFieldStyle(.roundedBorder)
                .multilineTextAlignment(key == "balance" ? .trailing : .leading).monospacedDigit()
                .focused($accountFocus, equals: key).frame(maxWidth: .infinity)
        }
    }

    private func workflowMessage(_ message: String, color: Color, maxHeight: CGFloat) -> some View {
        ViewThatFits(in: .vertical) {
            Text(message).fixedSize(horizontal: false, vertical: true)
            ScrollView {
                Text(message).frame(maxWidth: .infinity, alignment: .leading)
            }
        }.foregroundStyle(color).textSelection(.enabled).frame(maxHeight: maxHeight)
    }

    private var workflowButtons: some View {
        ForEach(workflowCommands, content: workflowButton)
    }

    private func workflowButton(_ command: DesktopCommand) -> some View {
        Button(command.title) { invoke(command) }.disabled(!command.enabled)
    }

    private func invoke(_ command: DesktopCommand) {
        if model.workflow?.id == workflow.id { model.invoke(command) }
    }

    private func openRow(_ id: Int) {
        if model.workflow?.id == workflow.id, workflow.actionableRows.contains(id), let action = workflow.rowAction {
            model.request(action, context: ["transaction": id])
        }
    }

    private func cancel() {
        if let action = workflow.context["cancel_action"] as? String {
            model.request(action)
        } else {
            model.dismiss()
        }
    }

    private func isVisible(_ field: Object) -> Bool {
        guard let key = field["visible_when"] as? String else { return true }
        if let allowed = field["visible_values"] as? [String], let value = draft.values[key] as? String {
            return allowed.contains(value)
        }

        if let expected = field["visible_value"] as? Bool {
            return draft.values[key] as? Bool == expected
        }

        if let expected = field["visible_value"] as? String {
            return draft.values[key] as? String == expected
        }

        return draft.values[key] as? Bool == true
    }

    @ViewBuilder private func footer(difference: Decimal?) -> some View {
        if workflow.kind == "form" {
            Button("Cancel", action: cancel).keyboardShortcut(.cancelAction)
            let title = workflow.object["button"] as? String ?? "Save"
            if workflow.object["destructive"] as? Bool == true {
                Button(title, role: .destructive, action: submit)
            } else {
                Button(title, action: submit).keyboardShortcut(.defaultAction)
                    .disabled(difference.map { $0 != 0 } ?? false)
            }
        } else if let action = workflow.rowAction, !workflow.actionableRows.isEmpty {
            let result = selectedResult
            let title = switch action {
            case "ledger.reveal": "Show in Ledger"
            case "settlements.reverse": "Reverse Payment…"
            case "billing.tax": "Edit Tax Table…"
            default: "Open Entry"
            }
            Button("Done") { model.dismiss() }.keyboardShortcut(.cancelAction)
            Button(title) {
                if let result { openRow(result) }
            }.keyboardShortcut(.defaultAction).disabled(result == nil)
        } else {
            Button("Done") { model.dismiss() }.keyboardShortcut(.defaultAction)
        }
    }

    private func submit() {
        model.request(workflow.action, values: draft.submission, context: workflow.context, submitted: true)
    }

    @ViewBuilder private func editor(_ field: Object) -> some View {
        let key = field["key"] as? String ?? ""
        let label = field["label"] as? String ?? ""
        let kind = field["kind"] as? String ?? ""
        let options = field["options"] as? [Object] ?? []
        switch kind {
        case "toggle": Toggle(label, isOn: binding(key, false))
        case "choice": choicePicker(choiceBinding(key, options: options), label: label, options: options)
        case "checks":
            let checked = Set(draft.values[key] as? [String] ?? [])
            LazyVStack(alignment: .leading, spacing: 7) {
                HStack {
                    Text(label).font(.headline)
                    if field["amounts"] != nil, !options.isEmpty {
                        Spacer()
                        Button("Select All") { draft.values[key] = options.compactMap { $0["value"] as? String } }
                            .disabled(checked.count == options.count)
                        Button("Clear Selection") { draft.values[key] = [String]() }.disabled(checked.isEmpty)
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
                                var selected = draft.values[key] as? [String] ?? []
                                if enabled {
                                    if !selected.contains(value) { selected.append(value) }
                                } else {
                                    selected.removeAll { $0 == value }
                                }

                                draft.values[key] = selected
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

        default:
            LabeledContent(label) {
                TextField(label, text: binding(key, ""), prompt: Text("")).labelsHidden()
            }
        }
    }

    private func choicePicker(_ selection: Binding<String>, label: String, options: [Object]) -> some View {
        Picker(label, selection: selection) {
            ForEach(options.indices, id: \.self) { index in
                Text(options[index]["label"] as? String ?? "").tag(options[index]["value"] as? String ?? "")
            }
        }
    }

    private func splitAllocations(label: String, options: [Object], accounts: [Object]) -> some View {
        LazyVStack(alignment: .leading, spacing: 8) {
            Text(label).font(.headline)
            ForEach(draft.allocations) { row in
                @Bindable var row = row
                HStack {
                    if !accounts.isEmpty {
                        choicePicker($row.account, label: "Destination", options: accounts)
                            .labelsHidden().accessibilityLabel("Allocation destination").frame(width: 205)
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
        LazyVStack(alignment: .leading, spacing: 8) {
            Text(label).font(.headline)
            ForEach(draft.imports[key] ?? []) { row in
                @Bindable var row = row
                HStack {
                    Text(row.caption).font(.caption).frame(width: 245, alignment: .leading).lineLimit(1)
                    suggestedText("Category", text: $row.category, options: options)
                    TextField("Labels", text: $row.labels)
                }.textFieldStyle(.roundedBorder)
            }
        }
    }

    private func suggestedText(_ label: String, text: Binding<String>, options: [Object]) -> some View {
        HStack(spacing: 5) {
            TextField(label, text: text).labelsHidden().accessibilityLabel(label)
            let needle = text.wrappedValue
            let filtered = options.lazy.filter {
                needle.isEmpty || ($0["label"] as? String ?? "").localizedCaseInsensitiveContains(needle)
            }.prefix(60)

            if !filtered.isEmpty {
                Menu {
                    ForEach(Array(filtered.enumerated()), id: \.offset) { _, option in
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
        Binding(get: { draft.values[key] as? T ?? fallback }, set: { draft.values[key] = $0 })
    }

    private func dateBinding(_ key: String) -> Binding<Date> {
        let formatter = TransactionDraft.dateFormatter
        return Binding(
            get: { formatter.date(from: draft.values[key] as? String ?? "") ?? .now },
            set: { draft.values[key] = formatter.string(from: $0) })
    }

    private func chooseFile(_ key: String, save: Bool) {
        let panel = save ? NSSavePanel() : NSOpenPanel()
        let current = draft.values[key] as? String ?? ""
        if save && !current.isEmpty { panel.nameFieldStringValue = URL(fileURLWithPath: current).lastPathComponent }

        if current.hasPrefix("/") { panel.directoryURL = URL(fileURLWithPath: current).deletingLastPathComponent() }

        if panel.runModal() == .OK, let url = panel.url { draft.values[key] = url.path }
    }

    private func choiceBinding(_ key: String, options: [Object]) -> Binding<String> {
        guard key == "attachment", workflow.action == "ledger.attachment", workflow.context["mode"] as? String == "save"
        else { return binding(key, "") }

        func filename(for id: String?) -> String? {
            options.first { $0["value"] as? String == id }?["label"] as? String
        }

        return Binding(
            get: { draft.values[key] as? String ?? "" },
            set: { selection in
                var updated = draft.values
                let path = updated["path"] as? String ?? ""
                if path.isEmpty || path == filename(for: updated[key] as? String) {
                    updated["path"] = filename(for: selection) ?? ""
                }

                updated[key] = selection
                draft.values = updated
            })
    }
}
