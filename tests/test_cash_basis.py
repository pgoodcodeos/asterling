from contextlib import closing
from datetime import date

from asterling_finance import adjustments, business_reports
from asterling_finance.billing import BillingLine
from asterling_finance.database import Database
from asterling_finance.models import TransactionSplit
from asterling_finance.service import FinanceService
from tests.unittest_support import fixture, make_load_tests


JAN = date(2026, 1, 1)
FEB = date(2026, 2, 1)
MAR = date(2026, 3, 1)
APR = date(2026, 4, 1)


@fixture
def finance(tmp_path):
    with closing(Database(tmp_path / "books.db")) as database:
        service = FinanceService(database)
        service.business.configure("Studio")
        yield service


def test_cash_profit_recognizes_partial_receipts_and_mixed_asset_bills_on_payment(finance, tmp_path):
    bank = finance.add_account("Bank", "Checking")
    card = finance.add_account("Card", "Credit Card")
    receivable = finance.add_account("Receivables", "Accounts Receivable")
    payable = finance.add_account("Payables", "Accounts Payable")
    tax = finance.add_account("Sales Tax", "Sales Tax Payable")
    laptop = finance.add_account("Laptop", "Tangible Asset")
    docs = finance.documents
    rate = docs.save_tax_table("State", "10", tax)
    invoice = docs.create_itemized("invoice", "I-1", "Client", JAN, FEB, receivable, [
        BillingLine("App", 1, 2001, category="App Sales", tax_table_id=rate),
        BillingLine("Setup", 1, 1000, category="Service Revenue"),
    ])
    bill = docs.create_itemized("bill", "B-1", "Vendor", JAN, FEB, payable, [
        BillingLine("Hosting", 1, 900, category="Hosting and Domains"),
        BillingLine("Laptop", 1, 2100, asset_account_id=laptop),
    ])
    payment = docs.payment(invoice, FEB, 1600, bank, "Partial payment")
    group = finance.db.connection.execute(
        "SELECT transfer_group FROM document_payments WHERE id = ?", (payment,)).fetchone()[0]
    bank_entry = finance.transfer_entry_id(group, bank)
    receipt = tmp_path / "receipt.txt"
    receipt.write_text("Partial payment received", encoding="utf-8")
    finance.add_attachment(bank_entry, receipt)
    docs.payment(invoice, MAR, 1601, bank)
    docs.payment(bill, FEB, 1000, card)
    docs.payment(bill, MAR, 2000, bank)
    finance.create_transfer(bank, card, MAR, 1000)

    book = finance.business
    assert book.profit_and_loss(JAN, JAN).summary.net == 2101
    assert book.cash_basis_profit_and_loss(JAN, JAN).summary.net == 0
    february = book.cash_basis_profit_and_loss(FEB, FEB)
    assert (february.summary.income, february.summary.spending, february.summary.net) == (1500, 300, 1200)
    assert ("Gross Revenue", "App Sales", "$10.00") in february.summary.rows
    assert ("Gross Revenue", "Service Revenue", "$5.00") in february.summary.rows
    assert any(row[4:7] == ("Sales Tax", "$1.00", "Sales Tax Liability") for row in february.detail.rows)
    assert any(row[4:7] == ("Laptop", "-$7.00", "Capitalized Bill Payment") for row in february.detail.rows)
    payment_rows = [row for row in february.detail.rows if row[0] == str(bank_entry)]
    assert len(payment_rows) == 3
    assert all(row[7:] == ("1", "I-1 · Partial payment") for row in payment_rows)
    march = book.cash_basis_profit_and_loss(MAR, MAR)
    assert (march.summary.income, march.summary.spending, march.summary.net) == (1501, 600, 901)
    assert book.cash_basis_profit_and_loss(JAN, MAR).summary.net == 2101

    flow = dict(business_reports.business_cash_flow(book, MAR, MAR).rows)
    assert flow["Operating Cash Activity"] == "$9.01"
    assert flow["Sales Tax Collections & Remittances"] == "$1.00"
    assert flow["Capitalized Asset Purchases"] == "-$14.00"
    assert flow["Card & Owner Reimbursement Payments"] == "-$10.00"
    assert flow["Net Cash Movement"] == "-$13.99"


def test_cash_profit_reallocates_paid_tax_at_credit_date_and_reverses_current_allocation(finance):
    bank = finance.add_account("Bank", "Checking")
    receivable = finance.add_account("Receivables", "Accounts Receivable")
    tax = finance.add_account("Sales Tax", "Sales Tax Payable")
    docs = finance.documents
    invoice = docs.create("invoice", "I-2", "Client", JAN, FEB, 11000, receivable, "Service Revenue",
        sales_tax=1000, tax_account_id=tax)
    payment = docs.payment(invoice, FEB, 5500, bank)
    docs.credit(invoice, MAR, 5500)
    docs.reverse_payment(payment, APR)

    cash = finance.business.cash_basis_profit_and_loss
    assert cash(FEB, FEB).summary.income == 5000
    assert cash(MAR, MAR).summary.income == -500
    assert cash(FEB, MAR).summary.income == 4500
    assert cash(APR, APR).summary.income == -4500
    assert cash(JAN, APR).summary.income == 0
    assert business_reports.business_cash_flow(finance.business, MAR, MAR).net == 0


def test_partial_receipts_allocate_each_cent_and_reversal_uses_original_share(finance):
    bank = finance.add_account("Bank", "Checking")
    receivable = finance.add_account("Receivables", "Accounts Receivable")
    tax = finance.add_account("Sales Tax", "Sales Tax Payable")
    docs = finance.documents
    invoice = docs.create("invoice", "I-1", "Client", JAN, FEB, 3, receivable, "App Sales",
        sales_tax=1, tax_account_id=tax)
    payment = docs.payment(invoice, FEB, 1, bank)
    docs.payment(invoice, MAR, 1, bank)
    docs.payment(invoice, MAR, 1, bank)
    docs.reverse_payment(payment, APR)

    book = finance.business
    assert book.cash_basis_profit_and_loss(FEB, FEB).summary.income == 1
    assert book.cash_basis_profit_and_loss(MAR, MAR).summary.income == 1
    assert book.cash_basis_profit_and_loss(APR, APR).summary.income == -1
    flow = dict(business_reports.business_cash_flow(book, FEB, APR).series)
    assert flow["Operating Cash Activity"] == flow["Sales Tax Collections & Remittances"] == 1
    assert flow["Closing Cash"] == 2


def test_full_itemized_line_credit_moves_prior_collections_between_categories(finance):
    bank = finance.add_account("Bank", "Checking")
    receivable = finance.add_account("Receivables", "Accounts Receivable")
    docs = finance.documents
    invoice = docs.create_itemized("invoice", "I-3", "Client", JAN, FEB, receivable, [
        BillingLine("App", 1, 5000, category="App Sales"),
        BillingLine("Setup", 1, 5000, category="Service Revenue"),
    ])
    docs.payment(invoice, FEB, 5000, bank)
    docs.credit(invoice, MAR, 5000, line_position=0)

    march = finance.business.cash_basis_profit_and_loss(MAR, MAR)
    assert ("Gross Revenue", "App Sales", "-$25.00") in march.summary.rows
    assert ("Gross Revenue", "Service Revenue", "$25.00") in march.summary.rows
    assert march.summary.income == 0


def test_paid_correction_shows_only_the_net_change_to_each_category(finance):
    bank = finance.add_account("Bank", "Checking")
    receivable = finance.add_account("Receivables", "Accounts Receivable")
    docs = finance.documents
    invoice = docs.create_itemized("invoice", "I-1", "Client", JAN, FEB, receivable, [
        BillingLine("App", 1, 10000, category="App Sales"),
        BillingLine("Setup", 1, 10000, category="Service Revenue"),
    ])
    docs.payment(invoice, FEB, 15000, bank)
    docs.credit(invoice, MAR, 10000, line_position=0, release_paid=True)

    report = finance.business.cash_basis_profit_and_loss(MAR, MAR)
    assert report.summary.income == -5000
    assert [row[4:7] for row in report.detail.rows] == [
        ("App Sales", "-$75.00", "Credit Reallocation"),
        ("Service Revenue", "$25.00", "Credit Reallocation"),
    ]


def test_return_reclassifies_paid_item_even_when_remaining_invoice_covers_credit(finance):
    bank = finance.add_account("Bank", "Checking")
    receivable = finance.add_account("Receivables", "Accounts Receivable")
    docs = finance.documents
    invoice = docs.create_itemized("invoice", "I-1", "Client", JAN, FEB, receivable, [
        BillingLine("App", 1, 5000, category="App Sales"),
        BillingLine("Setup", 1, 5000, category="Service Revenue"),
    ])
    docs.payment(invoice, FEB, 5000, bank)
    docs.credit(invoice, MAR, 5000, line_position=0, reason="return")

    report = finance.business.cash_basis_profit_and_loss(MAR, MAR)
    assert report.summary.income == 0
    assert ("Returns and Allowances", "Sales Returns", "-$25.00") in report.summary.rows
    assert ("Gross Revenue", "Service Revenue", "$25.00") in report.summary.rows


def test_tax_only_credit_reclassifies_cash_without_treating_writeoff_as_expense(finance):
    bank = finance.add_account("Bank", "Checking")
    receivable = finance.add_account("Receivables", "Accounts Receivable")
    tax = finance.add_account("Sales Tax", "Sales Tax Payable")
    docs = finance.documents
    invoice = docs.create("invoice", "I-4", "Client", JAN, FEB, 11000, receivable, "Service Revenue",
        sales_tax=1000, tax_account_id=tax)
    docs.payment(invoice, FEB, 5500, bank)
    docs.credit(invoice, MAR, 1000, sales_tax=1000)
    docs.write_off(invoice, APR, 4500, "Professional Fees")

    book = finance.business
    assert book.cash_basis_profit_and_loss(FEB, FEB).summary.income == 5000
    assert book.cash_basis_profit_and_loss(MAR, MAR).summary.income == 500
    assert book.cash_basis_profit_and_loss(APR, APR).summary.spending == 0
    assert book.cash_basis_profit_and_loss(FEB, APR).summary.net == 5500
    assert book.profit_and_loss(FEB, APR).summary.spending == 4500


def test_cash_profit_tracks_unapplied_money_and_returns_without_double_counting(finance):
    bank = finance.add_account("Bank", "Checking")
    receivable = finance.add_account("Receivables", "Accounts Receivable")
    tax = finance.add_account("Sales Tax", "Sales Tax Payable")
    docs = finance.documents
    invoice = docs.create("invoice", "I-4", "Client", FEB, FEB, 11000, receivable, "App Sales",
        sales_tax=1000, tax_account_id=tax)
    docs.settle("invoice", "Client", receivable, JAN, 11000, bank, {})
    docs.allocate(invoice, FEB, 11000)
    docs.unapply(invoice, MAR, 2200)
    docs.credit(invoice, MAR, 2200, sales_tax=200, reason="return")
    docs.refund("invoice", "Client", receivable, APR, 2200, bank)

    book = finance.business
    cash = book.cash_basis_profit_and_loss
    assert (cash(JAN, JAN).summary.income, cash(JAN, JAN).review_count) == (0, 1)
    assert cash(FEB, FEB).summary.income == 10000
    assert cash(MAR, MAR).summary.income == -2000
    assert cash(APR, APR).summary.income == 0
    assert cash(JAN, APR).summary.income == 8000
    assert ("Returns and Allowances", "Sales Returns", "-$20.00") in book.profit_and_loss(MAR, MAR).summary.rows
    assert business_reports.business_cash_flow(book, JAN, JAN).net == 11000
    assert business_reports.business_cash_flow(book, FEB, MAR).net == 0
    assert business_reports.business_cash_flow(book, APR, APR).net == -2200


def test_paid_itemized_return_preserves_gross_revenue_and_uses_the_selected_return_category(finance):
    bank = finance.add_account("Bank", "Checking")
    receivable = finance.add_account("Receivables", "Accounts Receivable")
    tax = finance.add_account("Sales Tax", "Sales Tax Payable")
    docs = finance.documents
    rate = docs.save_tax_table("Local", "10", tax)
    finance.add_category("Product Returns")
    category = next(key for key, name, _ in finance.business.category_roles() if name == "Product Returns")
    finance.business.set_category_roles({category: "sales_return"})
    invoice = docs.create_itemized("invoice", "I-1", "Client", JAN, FEB, receivable, [
        BillingLine("App", 1, 10000, category="App Sales", tax_table_id=rate),
        BillingLine("Setup", 1, 10000, category="Service Revenue"),
    ])
    docs.payment(invoice, FEB, 21000, bank)
    docs.credit(invoice, MAR, 11000, sales_tax=1000, reason="return", line_position=0,
        category="Product Returns", release_paid=True)
    docs.refund("invoice", "Client", receivable, APR, 11000, bank)

    book = finance.business
    march = book.cash_basis_profit_and_loss(MAR, MAR)
    combined = book.cash_basis_profit_and_loss(FEB, MAR)
    assert ("Gross Revenue", "Subtotal", "$200.00") in combined.summary.rows
    assert ("Returns and Allowances", "Product Returns", "-$100.00") in march.summary.rows
    assert any(row[4:7] == ("Product Returns", "-$100.00", "Paid Sales Return") for row in march.detail.rows)
    assert any(row[4:7] == ("Sales Tax", "-$10.00", "Sales Tax Liability") for row in march.detail.rows)
    assert combined.summary.income == 10000
    assert book.cash_basis_profit_and_loss(APR, APR).summary.income == 0
    assert business_reports.business_cash_flow(book, MAR, MAR).net == 0
    assert business_reports.business_cash_flow(book, APR, APR).net == -11000


def test_partly_paid_return_reclassifies_other_items_and_tax_only_return_does_not_reduce_revenue(finance):
    bank = finance.add_account("Bank", "Checking")
    receivable = finance.add_account("Receivables", "Accounts Receivable")
    tax = finance.add_account("Sales Tax", "Sales Tax Payable")
    docs = finance.documents
    rate = docs.save_tax_table("Local", "10", tax)
    mixed = docs.create_itemized("invoice", "I-1", "Client", JAN, FEB, receivable, [
        BillingLine("App", 1, 10000, category="App Sales", tax_table_id=rate),
        BillingLine("Setup", 1, 10000, category="Service Revenue"),
    ])
    docs.payment(mixed, FEB, 13000, bank)
    docs.credit(mixed, MAR, 11000, sales_tax=1000, reason="return", line_position=0, release_paid=True)
    cash = finance.business.cash_basis_profit_and_loss
    report = cash(MAR, MAR)
    assert ("Returns and Allowances", "Sales Returns", "-$61.91") in report.summary.rows
    assert ("Gross Revenue", "Service Revenue", "$38.10") in report.summary.rows
    assert cash(FEB, MAR).summary.income == 10000

    taxed = docs.create("invoice", "I-2", "Other Client", JAN, APR, 11000, receivable, "App Sales",
        sales_tax=1000, tax_account_id=tax)
    docs.payment(taxed, MAR, 11000, bank)
    docs.credit(taxed, APR, 1000, sales_tax=1000, reason="return", release_paid=True)
    report = cash(APR, APR)
    assert report.summary.income == 0
    assert any(row[4:7] == ("Sales Tax", "-$10.00", "Sales Tax Liability") for row in report.detail.rows)


def test_one_bank_entry_can_pay_multiple_documents_and_leave_an_unallocated_balance(finance):
    bank = finance.add_account("Bank", "Checking")
    receivable = finance.add_account("Receivables", "Accounts Receivable")
    docs = finance.documents
    first = docs.create("invoice", "I-1", "Client", JAN, FEB, 1100, receivable, "App Sales")
    second = docs.create("invoice", "I-2", "Client", JAN, FEB, 2200, receivable, "Service Revenue")
    payment = docs.settle("invoice", "Client", receivable, FEB, 4000, bank, {first: 1100, second: 2200})
    docs.reverse_payment(payment, MAR)

    book = finance.business
    report = book.cash_basis_profit_and_loss(FEB, FEB)
    assert (report.summary.income, report.summary.transaction_count, report.review_count) == (3300, 1, 1)
    assert book.cash_basis_profit_and_loss(MAR, MAR).summary.income == -3300
    flows = dict(business_reports.business_cash_flow(book, FEB, FEB).rows)
    assert flows["Operating Cash Activity"] == "$33.00"
    assert flows["Unapplied Document Payments & Refunds"] == "$7.00"
    assert flows["Net Cash Movement"] == "$40.00"


def test_cash_profit_includes_paid_card_owner_and_marketplace_costs_and_asset_adjustments(finance):
    book = finance.business
    bank = finance.add_account("Bank", "Checking")
    card = finance.add_account("Card", "Credit Card")
    owed = finance.add_account("Accrued Fees", "Current Liability")
    intangible = finance.add_account("Licenses", "Intangible Asset", 3000)
    market = book.add_marketplace_account("Marketplace")
    hosting = next(key for key, name, _ in book.category_roles() if name == "Hosting and Domains")
    adjustments.post(book, JAN, "Accrue cost", ((f"category:{hosting}", 800), (f"account:{owed}", -800)))
    adjustments.post(book, JAN, "Record paid cost", ((f"category:{hosting}", 500), (f"account:{bank}", -500)))
    book.record_owner_paid_expense(JAN, "Host", 200, hosting, reimburse=True)
    finance.assets.record(intangible, JAN, "amortization", 100)
    finance.add_transaction(card, JAN, "Host", -300, "Hosting and Domains")
    sale = finance.add_transaction(market, JAN, "Marketplace", 3700, "App Sales")
    finance.set_transaction_splits(sale, (
        TransactionSplit("App Sales", 4000), TransactionSplit("Sales Returns", -200),
        TransactionSplit("Processing Fees", -100),
    ))
    finance.create_transfer(bank, card, FEB, 300)
    finance.create_transfer(market, bank, FEB, 3700)

    january = book.cash_basis_profit_and_loss(JAN, JAN)
    assert (january.summary.income, january.summary.spending, january.summary.net) == (3800, 1200, 2600)
    assert ("Returns and Allowances", "Sales Returns", "-$2.00") in january.summary.rows
    assert book.profit_and_loss(JAN, JAN).summary.net == 1800
    assert book.cash_basis_profit_and_loss(FEB, FEB).summary.net == 0


def test_cash_flow_separates_starting_book_balances_and_adjustments_from_cash_movement(finance):
    finance.add_account("Opening account", "Checking", 7500, opening_date=JAN)
    savings = finance.add_account("Existing savings", "Savings", 2000)
    finance.add_transaction(savings, JAN, "Opening correction", 300, "Balance Adjustment")
    finance.add_transaction(savings, JAN, "Customer", 1000, "App Sales")

    flow = business_reports.business_cash_flow(finance.business, JAN, JAN)
    assert flow.net == 1000
    assert flow.rows[-4:] == (
        ("Net Cash Movement", "$10.00"), ("Dated Opening Balances", "$75.00"),
        ("Balance Adjustments", "$3.00"), ("Closing Cash", "$108.00"),
    )
    assert dict(flow.series)["Opening Cash"] == 2000
    assert "Unexplained Balance Difference" not in dict(flow.series)


def test_cash_profit_desktop_detail_and_csv_show_basis(finance, tmp_path):
    from asterling_finance.desktop.session import Session

    bank = finance.add_account("Bank", "Checking")
    receivable = finance.add_account("Receivables", "Accounts Receivable")
    doc = finance.documents.create("invoice", "I-5", "Client", JAN, FEB, 1000, receivable, "App Sales")
    payment = finance.documents.payment(doc, FEB, 1000, bank)
    group = finance.db.connection.execute(
        "SELECT transfer_group FROM document_payments WHERE id = ?", (payment,)).fetchone()[0]
    session = Session()
    try:
        session.open(finance.db.path)
        result = session.dispatch({"action": "reports.run", "context": {"mode": "cash_profit"},
            "values": {"start": str(FEB), "end": str(FEB)}})
        assert result["title"] == "Studio · Cash-Basis Profit & Loss"
        assert "Cash basis" in result["detail"]
        detail = session.dispatch({"action": "reports.business_detail"})
        assert detail["table"]["ids"] == [finance.transfer_entry_id(group, bank)]
        path = tmp_path / "cash.csv"
        session.dispatch({"action": "reports.export", "values": {"path": str(path)}})
        output = path.read_text("utf-8")
        assert "Memo,Business,From,Through,Basis" in output
        assert "I-5,Studio,2026-02-01,2026-02-01,Cash basis" in output
    finally:
        session.shutdown()


load_tests = make_load_tests(globals())
