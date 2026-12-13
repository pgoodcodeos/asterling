from contextlib import closing
from datetime import date
import sqlite3

from asterling_finance.database import Database
from asterling_finance.documents import DocumentLedger
from asterling_finance.service import FinanceService
from tests.unittest_support import fixture, make_load_tests, raises



@fixture
def finance(tmp_path):
    with closing(Database(tmp_path / "docs.db")) as db:
        yield FinanceService(db)


def test_invoice_partial_payment_credit_and_as_of_aging(finance):
    service = finance
    service.business.configure("Studio")
    income = next(name for _, name, role in service.business.category_roles() if role == "income")
    ar = service.add_account("Trade Receivables", "Accounts Receivable")
    cash = service.add_account("Checking", "Checking")
    ledger = DocumentLedger(service)
    invoice = ledger.create("invoice", "INV-10", "Acme", date(2026, 1, 1), date(2026, 1, 15),
        10000, ar, income)
    ledger.payment(invoice, date(2026, 1, 20), 3000, cash, "ACH")
    ledger.credit(invoice, date(2026, 1, 25), 1000, "Courtesy credit")
    assert ledger.get(invoice, as_of=date(2026, 1, 19)).balance == 10000
    assert ledger.get(invoice, as_of=date(2026, 1, 31)).balance == 6000
    aged = ledger.aging("invoice", as_of=date(2026, 2, 20))
    assert [doc.id for doc in aged["31-60"]] == [invoice]
    as_of = date(2026, 2, 20)
    assert ledger.aging_totals(ledger.list("invoice", as_of=as_of), as_of)["31-60"] == 6000
    assert service.get_account(ar).balance == 6000
    assert service.get_account(cash).balance == 3000
    with raises(ValueError, match="cannot be before"):
        ledger.payment(invoice, date(2025, 12, 31), 100, cash)
    with raises(ValueError, match="open balance"):
        ledger.payment(invoice, date(2026, 1, 10), 6001, cash)
    with raises(ValueError, match="income business role"):
        ledger.create("invoice", "INV-11", "Acme", date(2026, 1, 1), date(2026, 1, 5),
            100, ar, next(name for _, name, role in service.business.category_roles() if role == "expense"))


def test_bill_payment_and_posted_entries_are_protected_but_review_state_can_change(finance):
    db, service = finance.db, finance
    service.business.configure("Studio")
    expense = next(name for _, name, role in service.business.category_roles() if role == "expense")
    ap = service.add_account("Trade Payables", "Accounts Payable")
    cash = service.add_account("Checking", "Checking")
    ledger = DocumentLedger(service)
    bill = ledger.create("bill", "B-2", "Paper Co", date(2026, 3, 1), date(2026, 3, 10),
        8000, ap, expense)
    ledger.payment(bill, date(2026, 3, 5), 2500, cash)
    doc = ledger.get(bill, as_of=date(2026, 3, 6))
    assert doc.balance == 5500
    with raises(sqlite3.IntegrityError, match="Posted document"):
        service.update_transaction(doc.transaction_id, date(2026, 3, 1), "Changed", -8000,
            "Office Supplies")
    with raises(sqlite3.IntegrityError, match="Posted document"):
        db.connection.execute("DELETE FROM transactions WHERE id = ?", (doc.transaction_id,))
    # Clearance and review metadata remain manageable.
    db.connection.execute("UPDATE transactions SET is_reviewed = 1 WHERE id = ?", (doc.transaction_id,))
    assert db.connection.execute("SELECT is_reviewed FROM transactions WHERE id = ?",
        (doc.transaction_id,)).fetchone()[0] == 1
    assert service.get_account(ap).balance == -5500


def test_apply_existing_receipt_and_reject_wrong_sign(finance):
    service = finance
    service.business.configure("Studio")
    income = next(name for _, name, role in service.business.category_roles() if role == "income")
    ar = service.add_account("AR", "Accounts Receivable")
    cash = service.add_account("Checking", "Checking")
    ledger = DocumentLedger(service)
    invoice = ledger.create("invoice", "INV-20", "Acme", date(2026, 4, 1), date(2026, 4, 30),
        5000, ar, income)
    receipt = service.add_transaction(cash, date(2026, 4, 3), "Acme", 2000, income)
    ledger.apply_existing(invoice, receipt, 2000)
    assert ledger.get(invoice, as_of=date(2026, 4, 4)).balance == 3000
    assert service.get_transaction(receipt).transfer_group
    assert ledger.history(invoice)[0]["activity"] == "payment"

    wrong_sign = service.add_transaction(cash, date(2026, 4, 5), "Acme", -1000, income)
    with raises(ValueError, match="deposit"):
        ledger.apply_existing(invoice, wrong_sign, 1000)


def test_loan_principal_is_not_a_document_category_even_if_misassigned(finance):
    service = finance
    service.business.configure("Studio")
    service.add_category("Loan Principal")
    principal_id = service.db.connection.execute(
        "SELECT id FROM categories WHERE name = 'Loan Principal'").fetchone()[0]
    # Simulate a misclassified category already present in an older book.
    with service.db.connection:
        service.db.connection.execute("UPDATE categories SET business_role='income' WHERE id=?", (principal_id,))
    ar = service.add_account("AR", "Accounts Receivable")
    with raises(ValueError, match="reserved for linking loan payments"):
        DocumentLedger(service).create("invoice", "INV-LOAN", "Acme", date(2026, 5, 1), date(2026, 5, 2),
            1000, ar, "Loan Principal")


def test_invoice_sales_tax_and_tax_credit_keep_registers_balanced(finance):
    service = finance
    service.business.configure("Studio")
    income = next(name for _, name, role in service.business.category_roles() if role == "income")
    ar = service.add_account("AR", "Accounts Receivable")
    tax = service.add_account("Tax Due", "Sales Tax Payable")
    cash = service.add_account("Checking", "Checking")
    ledger = DocumentLedger(service)
    invoice = ledger.create("invoice", "INV-TAX", "Acme", date(2026, 6, 1), date(2026, 6, 30),
        11000, ar, income, sales_tax=1000, tax_account_id=tax)
    assert service.get_account(ar).balance == 11000
    assert service.get_account(tax).balance == -1000
    ledger.credit(invoice, date(2026, 6, 10), 2200, "Partial return", sales_tax=200)
    ledger.payment(invoice, date(2026, 6, 15), 3000, cash)
    assert service.get_account(ar).balance == 5800
    assert service.get_account(tax).balance == -800
    with raises(ValueError, match="tax included"):
        ledger.credit(invoice, date(2026, 6, 16), 900, sales_tax=900)


load_tests = make_load_tests(globals())
