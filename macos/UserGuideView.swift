import SwiftUI

struct UserGuideTopic: Identifiable {
    struct Block {
        let text: AttributedString
        let marker: String?
    }

    let title: String
    let blocks: [Block]
    var id: String { title }

    init?(_ object: Object) {
        guard let title = object["title"] as? String, let body = object["body"] as? String else { return nil }

        self.title = title
        let markdown = (try? AttributedString(markdown: body)) ?? AttributedString(body)
        blocks = markdown.runs[\.presentationIntent].map { intent, range in
            let kinds = intent?.components.map(\.kind) ?? []
            let ordinal = kinds.compactMap { kind -> Int? in
                if case let .listItem(number) = kind { return number }

                return nil
            }.first
            let marker = ordinal.map { kinds.contains(.orderedList) ? "\($0)." : "•" }
            return Block(text: AttributedString(markdown[range]), marker: marker)
        }
    }
}

struct UserGuideView: View {
    let topics: [UserGuideTopic]
    @State private var selection: String?

    init(topics: [UserGuideTopic]) {
        self.topics = topics
        _selection = State(initialValue: topics.first?.id)
    }

    var body: some View {
        HStack(spacing: 0) {
            List(topics, selection: $selection) { topic in
                Text(topic.title).tag(topic.id)
            }.listStyle(.sidebar).frame(width: 225).accessibilityLabel("Guide topics")

            Divider()
            if let topic = topics.first(where: { $0.id == selection }) ?? topics.first {
                ScrollView {
                    VStack(alignment: .leading, spacing: 16) {
                        Text(topic.title).font(.title.weight(.semibold)).accessibilityAddTraits(.isHeader)
                        ForEach(topic.blocks.indices, id: \.self) { index in
                            block(topic.blocks[index])
                        }
                    }.frame(maxWidth: .infinity, alignment: .leading).padding(24).textSelection(.enabled)
                }.id(topic.id)
            }
        }.frame(height: 480)
    }

    @ViewBuilder private func block(_ block: UserGuideTopic.Block) -> some View {
        let text = Text(block.text).lineSpacing(4).fixedSize(horizontal: false, vertical: true)
        if let marker = block.marker {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(marker).monospacedDigit().foregroundStyle(.secondary).frame(width: 22, alignment: .trailing)
                text
            }.accessibilityElement(children: .combine)
        } else {
            text
        }
    }
}
