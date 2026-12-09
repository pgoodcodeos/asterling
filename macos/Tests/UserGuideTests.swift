import Testing

@testable import ASterling

@Test func guideKeepsWrappedStepsAndInlineFormatting() throws {
    let topic = try #require(UserGuideTopic([
        "title": "Guide topic",
        "body": "A **bold** paragraph.\n\n1. A step that wraps\n   onto another line.\n\n- A bullet."
    ]))
    #expect(topic.blocks.map(\.marker) == [nil, "1.", "•"])
    #expect(topic.blocks.map { String($0.text.characters) } == [
        "A bold paragraph.", "A step that wraps onto another line.", "A bullet."
    ])
    #expect(topic.blocks.first?.text.runs.contains {
        $0.inlinePresentationIntent?.contains(.stronglyEmphasized) == true
    } == true)
}
