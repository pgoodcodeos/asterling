from datetime import date

from ..controls import lock_period, period_history, periods, reopen_period
from .views import choice, date_fields, dates, field, form, table


def action_periods(session, values, context):
    connection = session.service.db.connection
    rows = periods(connection)
    buttons = [
        {"title": "Lock a Period…", "action": "controls.lock"},
        {"title": "View Change History…", "action": "controls.history"},
    ]
    if any(row["status"] == "locked" for row in rows):
        buttons.append({"title": "Reopen Period…", "action": "controls.reopen"})
    rows_for_table = (
        (
            row["start_date"],
            row["end_date"],
            row["status"],
            row["reason"]
            if row["status"] == "locked"
            else row["reopen_reason"] or row["reason"],
        )
        for row in rows
    )
    return {
        "kind": "table",
        "title": "Accounting Periods",
        "buttons": buttons,
        "table": table(
            ("From", "Through", "Status", "Reason"),
            rows_for_table,
            (row["id"] for row in rows),
        ),
    }


def action_lock(session, values, context):
    if not values:
        today = date.today()
        year_start = today.replace(month=1, day=1)
        return form(
            "Lock Accounting Period",
            "controls.lock",
            [*date_fields(year_start, today), field("reason", "Reason")],
            detail=(
                "Protects accounting changes through the end date, including earlier "
                "entries that affect opening balances."
            ),
        )
    start, end = dates(values)
    connection = session.service.db.connection
    with connection.atomic():
        review = session.service.business.month_end_review(start, end)
        exceptions = [row for row in review.rows if row[0] in {
            "Document mismatch", "Possible duplicate payment", "Confirm payer", "Reconciliation mismatch",
            "Prepaid expense due"}]
        reviewed_dates = [str(start), str(end)]
        if exceptions and (not values.get("reviewed") or context.get("reviewed_dates") != reviewed_dates):
            return form("Review Before Locking", "controls.lock",
                [*date_fields(start, end), field("reason", "Reason", values["reason"]),
                 field("reviewed", "I reviewed these exceptions and want to lock the period", False, kind="toggle")],
                detail="Review the items below. Cancel if you need to post prepaid expenses or make corrections.",
                table=table(review.headers, exceptions), button="Lock Period", context={"reviewed_dates": reviewed_dates})
        lock_period(connection, start, end, values["reason"])
    session.discard_undo()
    return action_periods(session, {}, {})


def action_reopen(session, values, context):
    connection = session.service.db.connection
    if not values:
        options = [
            choice(row["id"], f"{row['start_date']} through {row['end_date']}")
            for row in periods(connection)
            if row["status"] == "locked"
        ]
        if not options:
            raise ValueError("There are no locked accounting periods.")
        return form(
            "Reopen Accounting Period",
            "controls.reopen",
            [
                field(
                    "period",
                    "Period",
                    str(context.get("period", options[0]["value"])),
                    kind="choice",
                    options=options,
                ),
                field("reason", "Reason"),
            ],
            button="Reopen",
        )
    period_id = int(values["period"])
    with connection.atomic():
        reopen_period(connection, period_id, values["reason"])
    session.discard_undo()
    return action_periods(session, {}, {})


def action_history(session, values, context):
    rows = period_history(session.service.db.connection)
    return {
        "kind": "table",
        "title": "Accounting Change History",
        "buttons": [{"title": "Accounting Periods", "action": "controls.periods"}],
        "table": table(
            ("Changed", "Action", "Record", "ID", "Date", "Details"),
            (
                (
                    row["changed_at"],
                    row["action"],
                    row["entity"],
                    row["entity_id"],
                    row["accounting_date"] or "",
                    row["details"],
                )
                for row in rows
            ),
            (row["id"] for row in rows),
        ),
    }
