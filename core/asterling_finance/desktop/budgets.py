from datetime import date

from ..budgets import BudgetSummary, validate_month
from ..models import cents_to_dollars, dollars_to_cents
from .views import choice, field, form, table

BUDGET_HEADERS = ("Category", "Limit", "Spent", "Remaining", "Status")


def _budget_status(remaining: int | None) -> str:
    if remaining is None:
        return "Unbudgeted"
    if remaining < 0:
        return "Over budget"
    return "At limit" if remaining == 0 else "Within budget"


def budget_display_rows(summary: BudgetSummary) -> list[tuple[str, ...]]:
    rows = []
    for item in summary.rows:
        remaining = item.remaining
        rows.append((item.category, cents_to_dollars(item.limit) if item.limit is not None else "—",
            cents_to_dollars(item.spent), cents_to_dollars(remaining) if remaining is not None else "—",
            _budget_status(remaining)))
    return rows


def _assert_book(session, context):
    if context.get("book_token") != session.book_token:
        raise ValueError("The open database changed. Reopen the monthly budget and try again.")


def _selected_limit(session, month, category):
    expected_version = session.version()
    limit = session.service.budgets.get_limit(month, category)
    return limit, {"month": month, "category": category, "expected_version": expected_version,
        "book_token": session.book_token}


def _monthly_budget_overview(session, month, *, message=""):
    with session.database.connection.read_snapshot():
        expected_version = session.version()
        summary = session.service.budgets.summary(month)
        categories = session.service.list_categories(include_system=False)
    if not categories:
        message = "No categories yet. Choose Manage → Categories & Labels → New Category to add one."
    elif not summary.rows:
        message = message or "No category limits or spending for this month yet. Choose Add or edit a limit to start."

    detail = " · ".join(filter(None, (
        "All active accounts",
        message,
        f"Planned {cents_to_dollars(summary.planned)}",
        f"Spending {cents_to_dollars(summary.spent)}",
        f"Remaining {cents_to_dollars(summary.remaining)}",
        f"Unbudgeted spending {cents_to_dollars(summary.unbudgeted)}",
    )))
    operations = [choice("view", "View month")]
    if categories:
        operations.extend([choice("edit", "Add or edit a limit"), choice("remove", "Remove a limit"),
            choice("copy", "Copy previous month")])

    fields = [
        field("month", "Month (YYYY-MM)", month),
        field("operation", "Action", "view", kind="choice", options=operations),
    ]
    if categories:
        fields.append(field("category", "Category", "", kind="choice",
            options=[choice("", "Choose…"), *categories], visible_when="operation",
            visible_values=["edit", "remove"]))

    return form(
        f"Monthly Budget · {month}",
        "manage.monthly_budget",
        fields,
        detail=detail,
        table=table(BUDGET_HEADERS, budget_display_rows(summary)),
        button="Continue",
        context={"month": month, "expected_version": expected_version, "book_token": session.book_token},
    )


def action_monthly_budget(session, values, context):
    if not values:
        month = context.get("month") or date.today().strftime("%Y-%m")
        return _monthly_budget_overview(session, month)

    month = validate_month(values.get("month"))
    operation = values.get("operation", "view")
    category = values.get("category", "")

    if operation in {"edit", "remove", "copy"}:
        _assert_book(session, context)
    if operation in {"edit", "remove"} and not category:
        raise ValueError("Choose a category to add, edit or remove a monthly limit.")
    if operation == "edit":
        limit, selected_context = _selected_limit(session, month, category)
        return form(
            "Monthly Budget Limit",
            "manage.budget_limit",
            [field("amount", "Monthly limit", cents_to_dollars(limit) if limit is not None else "")],
            detail=f"{month} · {category}",
            context=selected_context,
            button="Save Limit",
        )
    if operation == "remove":
        limit, selected_context = _selected_limit(session, month, category)
        if limit is None:
            raise ValueError("There is no limit for that category in this month.")
        return form(
            "Remove Monthly Budget Limit",
            "manage.budget_remove",
            [field("confirm", f"Remove the {cents_to_dollars(limit)} limit for {category}?", False,
                kind="toggle")],
            detail=f"{month} · {category}",
            context=selected_context,
            button="Remove Limit",
        )
    if operation == "copy":
        with session.edit(expected_version=context.get("expected_version")):
            copied = session.service.budgets.copy_previous(month)
        noun = "limit" if copied == 1 else "limits"
        return _monthly_budget_overview(session, month, message=f"Copied {copied} {noun}.")
    if operation != "view":
        raise ValueError("Choose an available budget action.")
    return _monthly_budget_overview(session, month)


def action_budget_limit(session, values, context):
    if not values:
        return _monthly_budget_overview(session, context["month"])

    _assert_book(session, context)
    amount = dollars_to_cents(values["amount"])
    if amount < 0:
        raise ValueError("Monthly budget limits must be zero or more dollars.")
    with session.edit(expected_version=context.get("expected_version")):
        session.service.budgets.set_limit(context["month"], context["category"], amount)
    return _monthly_budget_overview(session, context["month"],
        message=f"Saved the limit for {context['category']}.")


def action_budget_remove(session, values, context):
    _assert_book(session, context)
    if not values.get("confirm"):
        raise ValueError("Confirm removal to continue.")
    with session.edit(expected_version=context.get("expected_version")):
        session.service.budgets.remove_limit(context["month"], context["category"])
    return _monthly_budget_overview(session, context["month"],
        message=f"Removed the limit for {context['category']}.")
