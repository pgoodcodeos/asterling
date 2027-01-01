"""Presentation of saved ledger transactions, independent of the Windows controls."""

POSTING_LABELS = {"document": "Document posting", "adjustment": "Journal adjustment"}


def single_line(text):
    # Imports and pasted text can contain tabs and other whitespace controls in
    # addition to line endings. Collapse all whitespace before native drawing.
    return " ".join(text.split())


def transaction_lines(row, detail):
    """Match the saved transaction layout used by the macOS and GTK front ends."""
    flags = (detail["state"].title() if detail["state"] != "posted" else "", detail["clearance"].title(),
        "Reviewed" if detail["reviewed"] else "", "Tax-related" if detail["tax"] else "",
        POSTING_LABELS.get(detail.get("posting_kind"), ""))
    status = " · ".join(filter(None, map(single_line, (*flags, row[7]))))
    count = detail["attachments"]
    attachments = f"{count} attachment{'s' if count != 1 else ''}" if count else ""
    category = "Split allocation" if detail.get("split_allocation") else detail["category"]
    return (
        (single_line(row[0]), single_line(row[1]), "", "-" + single_line(row[3]) if row[3] else "",
            single_line(row[4]), ""),
        (attachments, single_line(category), single_line(detail["labels"]), status, "", single_line(row[5])),
    )


def column_widths(base, available, minimums=None):
    """Keep the balance column in view even when the ledger is unusually narrow."""
    minimums = list(minimums or (0,) * len(base))
    widths = [max(width, minimum) for width, minimum in zip(base, minimums)]
    available = max(0, available)
    widths[1] = widths[2] = 0
    fixed = sum(widths)
    text_minimum = minimums[1] + minimums[2]
    if available >= fixed + text_minimum:
        spare = available - fixed
        extra = spare - text_minimum
        widths[1] = minimums[1] + (extra + 1) // 2
        widths[2] = minimums[2] + extra // 2
        return widths

    # Preserve usable entry controls before allocating the remaining space to
    # date and currency measurements. At smaller than the minimum, scale all
    # columns together rather than making an entire field disappear.
    if available < sum(minimums):
        return _scale(minimums, available)

    extra = available - sum(minimums)
    deficits = [max(0, width - minimum) for width, minimum in zip(widths, minimums)]
    return [minimum + addition for minimum, addition in zip(minimums, _scale(deficits, extra))]


def _scale(widths, available):
    result = []
    total = sum(widths)
    position = 0
    for width in widths:
        end = position + width
        result.append(end * available // total - position * available // total)
        position = end

    return result
