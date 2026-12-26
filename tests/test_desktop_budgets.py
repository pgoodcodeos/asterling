import csv
from datetime import date

from asterling_finance.desktop.session import Session
from tests.test_desktop import add_account, database_settings, desktop, dispatch, open_form, submit
from tests.unittest_support import make_load_tests, raises


def view_budget(session, month):
    overview = open_form(session, "manage.monthly_budget")
    return submit(session, overview, month=month, operation="view")


def test_monthly_budget_manage_copy_remove_and_undo(desktop):
    desktop.service.add_category("Food")
    checking = add_account(desktop, "Checking")
    desktop.service.add_transaction(checking, date(2026, 1, 9), "Grocer", -8_500, "Food")

    overview = view_budget(desktop, "2026-01")
    assert "All active accounts" in overview["detail"]
    assert ["Food", "—", "$85.00", "—", "Unbudgeted"] in overview["table"]["rows"]

    action = submit(desktop, overview, operation="edit", category="Food")
    with raises(ValueError, "zero or more dollars"):
        submit(desktop, action, amount="-1.00")
    saved = submit(desktop, action, amount="60.00")
    assert saved["kind"] == "form" and "Over budget" in str(saved["table"]["rows"])
    assert desktop.service.budgets.summary("2026-01").rows[0].remaining == -2_500
    dispatch(desktop, "files.undo")
    assert desktop.service.budgets.summary("2026-01").planned == 0

    # Save again, then copying only fills missing categories in the new month.
    overview = view_budget(desktop, "2026-01")
    submit(desktop, submit(desktop, overview, operation="edit", category="Food"), amount="60.00")
    february = submit(desktop, view_budget(desktop, "2026-02"), operation="copy")
    assert "Copied 1 limit" in february["detail"]
    # Existing month limit is prefilled when editing.
    edit = submit(desktop, february, operation="edit", category="Food")
    assert edit["fields"][0]["value"] == "$60.00"
    submit(desktop, edit, amount="70.00")
    # Copying again does not overwrite the February value.
    submit(desktop, view_budget(desktop, "2026-02"), operation="copy")
    assert desktop.service.budgets.summary("2026-02").planned == 7_000
    # A no-op copy preserves the prior undo record.
    dispatch(desktop, "files.undo")
    assert desktop.service.budgets.summary("2026-02").planned == 6_000
    february = view_budget(desktop, "2026-02")
    edit = submit(desktop, february, operation="edit", category="Food")
    submit(desktop, edit, amount="70.00")

    removal = submit(desktop, view_budget(desktop, "2026-02"), operation="remove", category="Food")
    assert removal["action"] == "manage.budget_remove"
    assert "confirm" in {field["key"] for field in removal["fields"]}
    with raises(ValueError, "Confirm removal"):
        submit(desktop, removal, confirm=False)
    assert desktop.service.budgets.summary("2026-02").planned == 7_000
    submit(desktop, removal, confirm=True)
    assert desktop.service.budgets.summary("2026-02").planned == 0
    dispatch(desktop, "files.undo")
    assert desktop.service.budgets.summary("2026-02").planned == 7_000


def test_budget_report_period_totals_and_csv_export(desktop, tmp_path):
    desktop.service.add_category("Food")
    desktop.service.add_category("Unplanned")
    account = add_account(desktop, "Checking")
    desktop.service.add_transaction(account, date(2026, 3, 2), "Grocer", -2_500, "Food")
    desktop.service.add_transaction(account, date(2026, 3, 3), "Ride", -500, "Unplanned")
    with desktop.edit():
        desktop.service.budgets.set_limit("2026-03", "Food", 2_000)

    form = open_form(desktop, "reports.run", mode="budget")
    assert form["fields"][0]["value"] == date.today().strftime("%Y-%m")
    report = submit(desktop, form, month="2026-03")
    assert report["title"] == "Budget vs. Actual"
    assert "All active accounts" in report["detail"] and "2026-03" in report["detail"]
    assert "Unbudgeted spending $5.00" in report["detail"]
    assert ["Food", "$20.00", "$25.00", "-$5.00", "Over budget"] in report["table"]["rows"]
    assert ["Unplanned", "—", "$5.00", "—", "Unbudgeted"] in report["table"]["rows"]
    assert ["TOTAL", "$20.00", "$30.00", "-$10.00", ""] in report["table"]["rows"]
    assert any(button["title"] == "Export…" for button in report["buttons"])
    assert any(button["title"] == "View Chart" for button in report["buttons"])
    assert desktop.report.chart == "bar"
    assert desktop.report.datasets == {"Limit": [("Food", 2_000)], "Spent": [("Food", 2_500), ("Unplanned", 500)]}
    export = open_form(desktop, "reports.export")
    destination = tmp_path / "budget.csv"
    result = submit(desktop, export, path=str(destination))
    assert result["kind"] == "notice"
    with destination.open(newline="", encoding="utf-8") as stream:
        rows = list(csv.reader(stream))
    assert "Period" in rows[0] and "2026-03" in rows[1]
    food = next(row for row in rows if row[0] == "Food")
    assert food[1:4] == ["20.00", "25.00", "-5.00"]
    total = next(row for row in rows if row[0] == "TOTAL")
    assert total[1:4] == ["20.00", "30.00", "-10.00"]


def test_budget_without_categories_only_offers_view(desktop):
    for category in desktop.service.list_categories(include_system=False):
        desktop.service.delete_classification("Category", category)

    view = open_form(desktop, "manage.monthly_budget")
    assert "No categories yet" in view["detail"]
    assert [item["key"] for item in view["fields"]] == ["month", "operation"]
    assert [option["value"] for option in view["fields"][1]["options"]] == ["view"]


def test_budget_manage_and_report_empty_states_without_account_activity(desktop):
    view = open_form(desktop, "manage.monthly_budget")
    assert "No category limits or spending" in view["detail"]
    assert view["table"]["rows"] == []
    report = submit(desktop, open_form(desktop, "reports.run", mode="budget"), month="2026-12")
    assert "All active accounts" in report["detail"]
    assert ["TOTAL", "$0.00", "$0.00", "$0.00", ""] in report["table"]["rows"]


def test_budget_months_require_valid_nonblank_month_and_manage_navigation_is_explicit(desktop):
    overview = open_form(desktop, "manage.monthly_budget")
    assert overview["title"].endswith(date.today().strftime("%Y-%m"))
    assert "View month" in [option["label"] for option in overview["fields"][1]["options"]]
    assert overview["fields"][2]["visible_when"] == "operation"
    assert overview["fields"][2]["visible_values"] == ["edit", "remove"]
    viewed = submit(desktop, overview, month="2026-01", operation="view")
    assert viewed["title"].endswith("2026-01")
    contextless_view = dispatch(desktop, "manage.monthly_budget", values={"month": "2026-02", "operation": "view"})
    assert contextless_view["title"].endswith("2026-02")
    with raises(ValueError, "Choose a category"):
        submit(desktop, overview, operation="edit")
    with raises(ValueError, "YYYY-MM"):
        submit(desktop, overview, month="")
    report_form = open_form(desktop, "reports.run", mode="budget")
    with raises(ValueError, "YYYY-MM"):
        submit(desktop, report_form, month="")


def test_stale_budget_save_and_remove_forms_are_rejected(desktop):
    desktop.service.add_category("Food")
    with desktop.edit():
        desktop.service.budgets.set_limit("2026-04", "Food", 4_000)
    overview = view_budget(desktop, "2026-04")
    editor = submit(desktop, overview, operation="edit", category="Food")
    remover = submit(desktop, overview, operation="remove", category="Food")

    other = Session()
    other.open(desktop.database.path)
    try:
        with other.edit():
            other.service.budgets.set_limit("2026-04", "Food", 9_000)
    finally:
        other.shutdown()

    with raises(ValueError, "Another window changed"):
        submit(desktop, editor, amount="50.00")
    with raises(ValueError, "Another window changed"):
        submit(desktop, remover, confirm=True)
    assert desktop.service.budgets.get_limit("2026-04", "Food") == 9_000


def test_monthly_budget_overview_cannot_mutate_a_different_open_book(desktop, tmp_path):
    desktop.service.add_category("Food")
    stale_overview = view_budget(desktop, "2026-05")

    desktop.open(tmp_path / "other-book.db", create=True)
    desktop.service.add_category("Food")
    desktop.service.budgets.set_limit("2026-04", "Food", 4_000)

    with raises(ValueError, "open database changed"):
        submit(desktop, stale_overview, operation="copy")
    with raises(ValueError, "open database changed"):
        submit(desktop, stale_overview, operation="edit", category="Food")
    assert desktop.service.budgets.summary("2026-05").planned == 0


load_tests = make_load_tests(globals())
