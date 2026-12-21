"""An offline, selectable guide with topic navigation and simple Markdown formatting."""

import re
from html import escape

from gi.repository import Gtk, Pango

from .widgets import inset, label, scroller


def guide_blocks(body):
    blocks = []
    lines = []
    marker = ""

    def finish():
        if lines:
            blocks.append((marker, " ".join(lines)))
            lines.clear()

    for line in body.splitlines():
        item = re.match(r"^\s*(\d+[.)]|[-*+])\s+(.+)$", line)
        if not line.strip() or item:
            finish()
            marker = ""

        if item:
            marker = "•" if item[1] in "-*+" else item[1]
            lines.append(item[2])
        elif line.strip():
            lines.append(line.strip())

    finish()
    return blocks


def inline_markup(text):
    def format_token(match):
        token = match[0]
        marker = "**" if token.startswith("**") else token[0]
        tag = {"**": "b", "*": "i", "`": "tt"}[marker]
        return f"<{tag}>{token[len(marker):-len(marker)]}</{tag}>"

    # Escape once, then introduce only the tags for supported Markdown tokens.
    return re.sub(r"`[^`]+`|\*\*[^*]+\*\*|\*[^*]+\*", format_token, escape(text))


class UserGuide(Gtk.Box):
    def __init__(self, topics):
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=0, vexpand=True)
        self.topics = topics
        self.navigation = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.navigation.add_css_class("navigation-sidebar")
        self.navigation.update_property([Gtk.AccessibleProperty.LABEL], ["Guide topics"])
        for topic in topics:
            self.navigation.append(inset(label(topic["title"], wrap=True), 10))

        self.append(scroller(self.navigation, width_request=225, hexpand=False,
            hscrollbar_policy=Gtk.PolicyType.NEVER))
        self.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        self.content = inset(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16), 22)
        self.scroll = scroller(self.content, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.append(self.scroll)
        self.navigation.connect("row-selected", self._select)
        self.navigation.select_row(self.navigation.get_row_at_index(0))

    def _select(self, _navigation, row):
        if row is None:
            return

        while child := self.content.get_first_child():
            self.content.remove(child)

        topic = self.topics[row.get_index()]
        heading = self._paragraph(topic["title"], role=Gtk.AccessibleRole.HEADING)
        heading.add_css_class("title-2")
        self.content.append(heading)
        for marker, text in guide_blocks(topic["body"]):
            paragraph = self._paragraph(text)
            if marker:
                item = Gtk.Box(spacing=8)
                item.append(label(marker, secondary=True, width_request=25, xalign=1, valign=Gtk.Align.START))
                item.append(paragraph)
                self.content.append(item)
            else:
                self.content.append(paragraph)

        self.scroll.get_vadjustment().set_value(0)

    @staticmethod
    def _paragraph(text, *, role=Gtk.AccessibleRole.LABEL):
        paragraph = Gtk.Label(xalign=0, selectable=True, wrap=True, hexpand=True, width_chars=1,
            accessible_role=role, wrap_mode=Pango.WrapMode.WORD_CHAR)
        paragraph.set_markup(inline_markup(text))
        return paragraph
