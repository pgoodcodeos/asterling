from contextlib import closing
from datetime import date
import sqlite3
from unittest.mock import patch

from asterling_finance.assets import AssetValuation
from asterling_finance.billing import BillingLine
from asterling_finance.controls import lock_period
from asterling_finance.database import Database
from asterling_finance.handoff import asset_rollforward
from asterling_finance.models import TANGIBLE_ASSET
from asterling_finance.service import FinanceService
from tests.unittest_support import fixture, make_load_tests, raises


ISSUE = date(2026, 9, 1)
DUE = date(2026, 9, 30)


@fixture
def finance(tmp_path):
    with closing(Database(tmp_path / "billing.db")) as db:
        service = FinanceService(db)
        service.business.configure("Studio")
        yield service


def _category(finance, role):
    return next(name for _, name, current_role in finance.business.category_roles() if current_role == role)


def test_itemized_invoice_rounds_per_line_and_preserves_tax_snapshots(finance):
    ledger = finance.documents
    income = _category(finance, "income")
    receivable = finance.add_account("Receivables", "Accounts Receivable")
    local = finance.add_account("Local sales tax", "Sales Tax Payable")
    state = finance.add_account("State sales tax", "Sales Tax Payable")
    local_table = ledger.save_tax_table("Local tax", "7.5", local)
    state_table = ledger.save_tax_table("State tax", "6", state)

    draft = ledger.create_draft("invoice", "I-1", "Client", ISSUE, DUE, receivable, [
        BillingLine("Editing", "1.5", 1001, category=income, discount=101, tax_table_id=local_table),
        BillingLine("Design", "0.5", 1501, category=income, tax_table_id=state_table),
        BillingLine("Second edit", "1.5", 1001, category=income, discount=101, tax_table_id=local_table),
        BillingLine("Proof", 1, 500, category=income, discount=500),
    ])
    assert ledger.drafts()[0]["amount"] == 3808
    assert ledger.list(as_of=DUE) == []
    assert finance.get_account(receivable).balance == 0

    ledger.save_tax_table("Updated tax", "8", state, table_id=local_table)
    ledger.archive_tax_table(state_table)
    posted = ledger.post_draft(draft)
    document = ledger.get(posted, as_of=DUE)
    first, second, repeat, proof = ledger.lines(posted)
    assert (first["quantity"], first["subtotal"], first["tax"], first["total"]) == ("1.5", 1401, 105, 1506)
    assert (second["subtotal"], second["tax"], second["total"]) == (751, 45, 796)
    assert (first["tax_name"], first["tax_rate"], first["tax_account_id"]) == ("Local tax", "7.5", local)
    assert (repeat["tax"], repeat["tax_account_id"]) == (105, local)
    assert proof["total"] == 0
    assert document.amount == document.balance == 3808
    assert finance.get_account(receivable).balance == 3808
    assert finance.get_account(local).balance == -210
    assert finance.get_account(state).balance == -45
    local_splits = [line for line in finance.transaction_splits(document.transaction_id) if line.account_id == local]
    assert [line.amount for line in local_splits] == [105, 105]
    assert len({line.counterpart_id for line in local_splits}) == 2
    assert finance.business.profit_and_loss(ISSUE, DUE).summary.net == 3553
    assert ledger.drafts() == []
    with raises(sqlite3.IntegrityError, match="Posted document lines"):
        finance.db.connection.execute("UPDATE document_lines SET description = 'Changed' WHERE document_id = ?", (posted,))


def test_draft_edits_and_failed_post_do_not_write_to_the_ledger(finance):
    ledger = finance.documents
    income = _category(finance, "income")
    receivable = finance.add_account("Receivables", "Accounts Receivable")
    draft = ledger.create_draft("invoice", "I-2", "Client", ISSUE, DUE, receivable)
    with raises(ValueError, match="Add at least one line"):
        ledger.post_draft(draft)
    first = ledger.save_draft_line(draft, BillingLine("Consultation", 2, 1000, category=income))
    second = ledger.save_draft_line(draft, BillingLine("Workshop", 3, 1000, category=income))
    ledger.update_draft(draft, "I-3", "New client", ISSUE, DUE, receivable, "Revised")
    ledger.save_draft_line(draft, BillingLine("Workshop", 4, 1000, category=income, discount=250), position=second)
    ledger.remove_draft_line(draft, first)
    assert ledger.drafts()[0]["amount"] == 3750
    assert ledger.draft_lines(draft)[0]["position"] == second
    with finance.db.connection.atomic():
        lock_period(finance.db.connection, ISSUE, DUE, "Period closed")
    with raises(sqlite3.IntegrityError, match="accounting period is locked"):
        ledger.post_draft(draft)
    assert ledger.drafts()[0]["document_number"] == "I-3"
    assert ledger.get_party("invoice", "New client") is None
    assert finance.get_account(receivable).balance == 0
    ledger.discard_draft(draft)
    assert ledger.drafts() == []


def test_draft_cannot_post_a_zero_tax_snapshot_to_an_archived_account(finance):
    ledger = finance.documents
    receivable = finance.add_account("Receivables", "Accounts Receivable")
    tax = finance.add_account("Tax payable", "Sales Tax Payable")
    table = ledger.save_tax_table("Zero rate", "0", tax)
    draft = ledger.create_draft("invoice", "I-5", "Client", ISSUE, DUE, receivable, [
        BillingLine("Design", 1, 1000, category=_category(finance, "income"), tax_table_id=table),
    ])
    ledger.archive_tax_table(table)
    finance.set_account_archived(tax, True)
    with raises(ValueError, match="active account of type Sales Tax Payable"):
        ledger.post_draft(draft)
    assert ledger.draft_lines(draft)[0]["tax_table_id"] == table
    assert finance.get_account(receivable).balance == 0


def test_posting_a_draft_does_not_reuse_its_id(finance):
    ledger = finance.documents
    receivable = finance.add_account("Receivables", "Accounts Receivable")
    lines = [BillingLine("Design", 1, 1000, category=_category(finance, "income"))]
    original = ledger.create_draft("invoice", "I-6", "Client", ISSUE, DUE, receivable, lines)
    ledger.post_draft(original)
    replacement = ledger.create_draft("invoice", "I-7", "Client", ISSUE, DUE, receivable, lines)
    with raises(ValueError, match="Draft not found"):
        ledger.post_draft(original)
    assert ledger.draft(replacement)["document_number"] == "I-7"
    assert finance.get_account(receivable).balance == 1000


def test_bill_capitalizes_asset_and_prepayment_alongside_expense(finance):
    ledger = finance.documents
    expense = _category(finance, "expense")
    payable = finance.add_account("Payables", "Accounts Payable")
    equipment = finance.add_account("Equipment", TANGIBLE_ASSET)
    prepaid = finance.add_account("Prepaid protection", "Current Asset")
    bill = ledger.create_itemized("bill", "B-1", "Vendor", ISSUE, DUE, payable, [
        BillingLine("Equipment", 1, 40000, asset_account_id=equipment),
        BillingLine("Second equipment", 1, 40000, asset_account_id=equipment),
        BillingLine("Prepaid coverage", 1, 5000, asset_account_id=prepaid),
        BillingLine("Service", 1, 2500, category=expense),
    ])
    assert finance.get_account(payable).balance == -87500
    assert finance.get_account(equipment).balance == 80000
    assert finance.get_account(prepaid).balance == 5000
    assert finance.business.profit_and_loss(ISSUE, DUE).summary.net == -2500
    asset_line, repeat_asset, prepaid_line, expense_line = ledger.lines(bill)
    asset = finance.assets.details(asset_line["asset_transaction_id"])
    assert repeat_asset["asset_transaction_id"] != asset_line["asset_transaction_id"]
    assert finance.assets.details(repeat_asset["asset_transaction_id"]).posted_book_value == 80000
    assert asset.activity == "purchase"
    assert asset.account_id == equipment
    assert asset.valuation.original_cost == asset.book_value_change == 40000
    assert finance.assets.details(prepaid_line["asset_transaction_id"]) is None
    assert expense_line["asset_transaction_id"] is None
    assert finance.db.connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_single_asset_line_protects_both_transfer_entries(finance):
    ledger = finance.documents
    payable = finance.add_account("Payables", "Accounts Payable")
    equipment = finance.add_account("Equipment", TANGIBLE_ASSET)
    bill = ledger.create_itemized("bill", "B-2", "Vendor", ISSUE, DUE, payable, [
        BillingLine("Equipment", 1, 40000, asset_account_id=equipment),
    ])
    line = ledger.lines(bill)[0]
    document = ledger.get(bill, as_of=DUE)
    assert finance.get_transaction(document.transaction_id).transfer_group
    assert finance.get_account(payable).balance == -40000
    assert finance.get_account(equipment).balance == 40000
    with raises(sqlite3.IntegrityError, match="Posted document transactions"):
        finance.db.connection.execute("DELETE FROM transactions WHERE id = ?", (line["asset_transaction_id"],))


def test_asset_bill_credit_reduces_rollforward_cost_and_checks_book_value(finance):
    ledger = finance.documents
    payable = finance.add_account("Payables", "Accounts Payable")
    equipment = finance.add_account("Equipment", TANGIBLE_ASSET)
    bill = ledger.create_itemized("bill", "B-3", "Vendor", ISSUE, DUE, payable, [
        BillingLine("Equipment", 1, 40000, asset_account_id=equipment),
    ])
    ledger.credit(bill, date(2026, 9, 5), 5000, "Partial return")
    assert finance.get_account(equipment).balance == 35000
    assert finance.get_account(payable).balance == -35000
    row = asset_rollforward(finance.business, ISSUE, DUE).rows[0]
    assert row[2] == row[6] == row[7] == "$350.00"

    original_transfer = ledger.history(bill, as_of=DUE)[0]["transfer_group"]
    credit = finance.transfer_entry_id(original_transfer, equipment)
    finance.assets.set_valuation(credit, AssetValuation(original_cost=40000))
    assert asset_rollforward(finance.business, ISSUE, DUE).rows[0][7] == "$350.00"

    finance.assets.record(equipment, date(2026, 9, 10), "depreciation", 30000)
    with raises(ValueError, match="posted asset balance"):
        ledger.credit(bill, date(2026, 9, 15), 10000)
    assert finance.get_account(equipment).balance == 5000
    assert finance.get_account(payable).balance == -35000


def test_backdated_prepayment_credit_preserves_later_credit_balance(finance):
    ledger = finance.documents
    payable = finance.add_account("Payables", "Accounts Payable")
    prepaid = finance.add_account("Prepaid coverage", "Current Asset")
    first = ledger.create_itemized("bill", "B-4", "Vendor", ISSUE, DUE, payable, [
        BillingLine("Prepaid coverage", 1, 10000, asset_account_id=prepaid),
    ])
    second = ledger.create_itemized("bill", "B-5", "Vendor", ISSUE, DUE, payable, [
        BillingLine("Additional coverage", 1, 6000, asset_account_id=prepaid),
    ])
    finance.add_transaction(prepaid, date(2026, 9, 3), "Coverage used", -10000, _category(finance, "expense"))
    ledger.credit(second, date(2026, 9, 15), 5000)
    with raises(ValueError, match="prepaid asset balance would be too low for a later credit"):
        ledger.credit(first, date(2026, 9, 10), 2000)
    assert not ledger.history(first, as_of=DUE)
    assert finance.get_account(prepaid).balance == 1000
    assert finance.get_account(payable).balance == -11000


def test_desktop_draft_uses_party_defaults_and_edits_before_posting(tmp_path):
    from asterling_finance.desktop.session import Session

    session = Session()
    try:
        session.open(tmp_path / "billing.db", create=True, business_name="Studio")
        finance = session.service
        category = _category(finance, "income")
        receivable = finance.add_account("Receivables", "Accounts Receivable")
        finance.documents.save_party("customer", "Client", terms_days=21, default_account_id=receivable,
            default_category=category)

        def request(action, values=None, context=None):
            return session.dispatch({"action": f"billing.{action}", "values": values or {}, "context": context or {}})

        party_window = request("new", context={"kind": "invoice"})
        assert party_window["fields"][0]["options"][0]["value"] == "Client"
        header = request("new", {"party": "Client", "issue": str(ISSUE)}, party_window["context"])
        defaults = {item["key"]: item["value"] for item in header["fields"]}
        assert defaults["due"] == "2026-09-22"
        assert defaults["account"] == str(receivable)
        draft_view = request("create_draft", {**defaults, "number": "I-4"}, header["context"])
        context = next(button["context"] for button in draft_view["buttons"] if button["action"] == "billing.line")
        line = request("line", context=context)
        defaults = {item["key"]: item["value"] for item in line["fields"]}
        assert defaults["destination"] == f"category:{category}"
        draft_view = request("line", {**defaults, "description": "Design", "unit_rate": "15.00"}, line["context"])
        assert draft_view["table"]["rows"][0][0] == "Design"
        choice_window = request("select_line", context=context)
        edit = request("select_line", {"position": choice_window["fields"][0]["value"]}, choice_window["context"])
        line_values = {item["key"]: item["value"] for item in edit["fields"]}
        request("line", {**line_values, "quantity": "2"}, edit["context"])
        posting = request("post_draft", context=context)
        assert "30.00" in posting["detail"]
        with patch.object(session.database, "backup_to") as backup:
            response = request("post_draft", {"_confirmed": True}, posting["context"])
            backup.assert_not_called()
        assert session.undo_path is None
        assert response["title"].endswith("I-4")
        assert finance.get_account(receivable).balance == 3000
        document = finance.documents.list(as_of=DUE)[0]
        lines = request("lines", context={"document": document.id})["table"]["rows"]
        assert lines[0][0] == "Design"
        assert lines[0][-1] == "$30.00"
    finally:
        session.shutdown()


def test_desktop_requires_reselection_after_a_billing_account_is_archived(tmp_path):
    from asterling_finance.desktop.session import Session

    session = Session()
    try:
        session.open(tmp_path / "billing.db", create=True, business_name="Studio")
        finance = session.service
        receivable = finance.add_account("Receivables", "Accounts Receivable")
        replacement = finance.add_account("New Receivables", "Accounts Receivable")
        tax_account = finance.add_account("Tax", "Sales Tax Payable")
        tax_replacement = finance.add_account("New Tax", "Sales Tax Payable")
        draft = finance.documents.create_draft("invoice", "I-1", "Client", ISSUE, DUE, receivable)
        tax = finance.documents.save_tax_table("State", "6", tax_account)
        finance.documents.archive_tax_table(tax)
        finance.set_account_archived(receivable, True)
        finance.set_account_archived(tax_account, True)

        for action, context, new_account in (
            ("billing.edit_draft", {"draft": draft}, replacement),
            ("billing.tax", {"tax_table": tax}, tax_replacement),
        ):
            form = session.dispatch({"action": action, "context": context})
            account = next(field for field in form["fields"] if field["key"] == "account")
            assert account["value"] == ""
            assert [option["value"] for option in account["options"]] == ["", str(new_account)]
            values = {field["key"]: field["value"] for field in form["fields"]}
            with raises(ValueError, "Choose an active account"):
                session.dispatch({"action": action, "values": values, "context": form["context"]})

            session.dispatch({"action": action, "values": {**values, "account": str(new_account)},
                "context": form["context"]})
    finally:
        session.shutdown()


def test_desktop_post_confirmation_rejects_changes_in_the_same_session(tmp_path):
    from asterling_finance.desktop.session import Session

    session = Session()
    try:
        session.open(tmp_path / "billing.db", create=True, business_name="Studio")
        finance = session.service
        receivable = finance.add_account("Receivables", "Accounts Receivable")
        new = session.dispatch({"action": "billing.new", "context": {"kind": "invoice"}})
        finance.documents.save_party("customer", "Client", terms_days=15)
        with raises(ValueError, match="changed while this form was open"):
            session.dispatch({"action": new["action"], "context": new["context"],
                "values": {"party": "Client", "issue": str(ISSUE)}})
        line = BillingLine("Design", 1, 1000, category=_category(finance, "income"))
        draft = finance.documents.create_draft("invoice", "I-8", "Client", ISSUE, DUE, receivable, [line])
        form = session.dispatch({"action": "billing.post_draft", "context": {"draft": draft}})
        finance.documents.save_draft_line(draft, line)
        with raises(ValueError, match="changed while this form was open"):
            session.dispatch({"action": "billing.post_draft", "context": form["context"], "values": {"_confirmed": True}})
        assert finance.documents.drafts()[0]["amount"] == 2000
        assert finance.get_account(receivable).balance == 0
    finally:
        session.shutdown()


def test_repeated_invoice_lines_reuse_lookups_only_within_one_operation(finance):
    ledger = finance.documents
    ar = finance.add_account("Receivables", "Accounts Receivable")
    state = finance.add_account("State tax", "Sales Tax Payable")
    table = ledger.save_tax_table("State", "6", state)
    line = BillingLine("Item", 1, 100, category=_category(finance, "income"), tax_table_id=table)

    def post_and_count(number, count):
        queries = []
        finance.db.connection.set_trace_callback(queries.append)
        try:
            draft = ledger.create_draft("invoice", number, "Client", ISSUE, DUE, ar, [line] * count)
            posted = ledger.post_draft(draft)
        finally:
            finance.db.connection.set_trace_callback(None)
        return posted, sum(q.lstrip().startswith("SELECT") for q in queries)

    first, few = post_and_count("1", 2)
    ledger.save_tax_table("State", "8", state, table_id=table)
    second, many = post_and_count("2", 40)
    # Reusing the two existing payees can add one lookup per payee.
    assert many <= few + 2
    assert ledger.get(first).sales_tax == 12
    assert ledger.get(second).sales_tax == 320
    assert finance.get_account(state).balance == -332
    assert finance.get_account(ar).balance == 4532


load_tests = make_load_tests(globals())
