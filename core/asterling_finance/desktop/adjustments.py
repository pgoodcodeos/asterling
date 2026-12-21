from datetime import date

from .. import adjustments
from ..models import dollars_to_cents
from .views import choice, day, field, form, notice


def action_post(session, values, context):
    ledger = session.service.business
    if not values:
        return form("New Journal Adjustment", "adjustments.post",
            [field("count", "Number of posting lines", "2")], button="Continue")
    if "count" in values:
        count = int(values["count"])
        if not 2 <= count <= 50:
            raise ValueError("Choose between 2 and 50 lines.")
        options = [choice("", "Select an account"), *(choice(k, v) for k, v in adjustments.targets(ledger).items())]
        fields = [field("date", "Posting date", str(date.today()), kind="date"), field("memo", "Reason")]
        for index in range(count):
            fields.extend([field(f"target{index}", f"Line {index + 1}", kind="choice", options=options),
                field(f"debit{index}", "Debit"), field(f"credit{index}", "Credit")])
        return form("Journal Adjustment", "adjustments.post", fields, context={"lines": count},
            detail="Enter one positive amount per line. Debits and credits must balance.", button="Post")
    lines = []
    for index in range(context["lines"]):
        debit, credit = [dollars_to_cents(values.get(f"{side}{index}") or "0") for side in ("debit", "credit")]
        if debit < 0 or credit < 0 or bool(debit) == bool(credit):
            raise ValueError("Enter a positive debit or credit for each line.")
        lines.append((values[f"target{index}"], debit - credit))
    entry = adjustments.post(ledger, day(values["date"]), values["memo"], lines)
    session.discard_undo()
    return notice("Adjustment Posted", f"General Journal entry {entry}", refresh=True)


def action_reverse(session, values, context):
    if not values:
        entries = adjustments.reversible_entries(session.service.business)
        if not entries:
            raise ValueError("There are no unreversed journal adjustments.")

        options = [choice(row["transaction_id"], f"{row['transaction_date']} · #{row['transaction_id']} · {row['memo']}")
            for row in entries]
        hints = {str(row["transaction_id"]): "Reverses posted allocations and cancels remaining allocations."
            for row in entries if row["prepaid_account_id"] is not None}
        return form("Reverse Journal Adjustment", "adjustments.reverse", [
            field("entry", "Original entry", options[0]["value"], kind="choice", options=options,
                hint={"field": "entry", "messages": hints}),
            field("date", "Reversal date", str(date.today()), kind="date"), field("memo", "Reason")],
            button="Reverse")
    entry = adjustments.reverse(session.service.business, int(values["entry"]), day(values["date"]), values["memo"])
    session.discard_undo()
    return notice("Reversal Posted", f"General Journal entry {entry}", refresh=True)
