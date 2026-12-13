"""Cross-report checks for the business desktop and ledger."""
from datetime import date
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from asterling_finance import adjustments, business_reports as reports
from asterling_finance.desktop.session import Session
from asterling_finance.models import ReportRequest


class AccountingTests(unittest.TestCase):
    day = date(2025, 3, 31)
    later = date(2025, 4, 1)

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.session = Session()
        self.addCleanup(self.session.shutdown)
        self.session.open(self.folder / "studio.db", create=True, business_name="Studio & Co")
        self.f = self.session.service
        self.book = self.f.business
        self.bank = self.f.add_account("Bank", "Checking", 200_000)

    def request(self, action, values=None, **context):
        return self.session.dispatch({"action": action, "values": values or {}, "context": context})

    def submit(self, form, **values):
        return self.request(form["action"], {**{i["key"]: i["value"] for i in form["fields"]},
            **values, "_confirmed": True}, **form["context"])

    def test_legacy_principal_is_unresolved_and_desktop_offers_a_linked_transfer(self):
        loan = self.f.add_account("Note", "Loan", 100_000)
        tx = self.f.add_transaction(self.bank, self.day, "Lender", -10_000, "Loan Principal")
        category = next(k for k, n, _ in self.book.category_roles() if n == "Loan Principal")
        self.book.set_category_roles({category: "non_operating"})
        self.assertEqual(dict(reports.financial_position(self.book, self.day).series)["Total Equity"], 100_000)
        self.assertEqual(self.book.profit_and_loss(self.day, self.day).review_count, 1)
        self.assertIn("Link principal to a loan", {r[0] for r in self.book.month_end_review(self.later, self.later).rows})
        draft = self.request("ledger.edit_transaction", {"date": str(self.day), "payee": "Lender",
            "category": "Loan Principal", "debit": "100"}, transaction=tx)
        self.submit(draft, transfer=str(loan))
        self.assertEqual(self.f.get_account(loan).balance, -90_000)
        self.assertEqual(self.book.profit_and_loss(self.day, self.day).review_count, 0)
        self.assertEqual(dict(reports.business_cash_flow(self.book, self.day, self.day).series)["Debt Financing"], -10_000)

    def test_dated_opening_affects_all_reports_at_the_same_cutoff(self):
        bank = self.f.add_account("New bank", "Savings", 50_000, opening_date=self.later)
        self.assertEqual(self.f.balance_on(bank, self.day), 0)
        self.assertEqual(self.f.balance_history([bank]), [(str(self.later), 50_000)])
        self.assertEqual(reports.financial_position(self.book, self.day).net, 200_000)
        self.assertEqual(reports.financial_position(self.book, self.later).net, 250_000)
        self.assertEqual(reports.general_journal(self.book, self.later, self.later).rows[0][1], str(self.later))
        self.assertEqual(dict(reports.business_cash_flow(self.book, self.day, self.later).series)
            ["Dated Opening Balances"], 50_000)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "precedes"):
            self.f.add_transaction(bank, self.day, "Invalid", 500, "App Sales")

    def test_editing_a_dated_opening_can_preserve_or_clear_the_date(self):
        bank = self.f.add_account("New bank", "Savings", 50_000, opening_date=self.later)
        self.f.update_account(bank, "Savings", "Savings", 50_000)
        self.assertEqual(self.f.balance_on(bank, self.day), 0)
        self.f.update_account(bank, "Savings", "Savings", 50_000, opening_date=None)
        self.assertEqual(self.f.balance_on(bank, self.day), 50_000)

    def test_net_profit_includes_assets_and_other_roles(self):
        asset = self.f.add_account("Laptop", "Tangible Asset", 50_000)
        self.f.assets.record(asset, self.day, "sale", 70_000, settlement_account_id=self.bank)
        self.f.add_transaction(self.bank, self.day, "Bank", 500, "Interest")
        self.f.add_transaction(self.bank, self.day, "Expense", -100, "Other cost")
        roles = {"Interest": "other_income", "Other cost": "other_expense"}
        self.book.set_category_roles({key: roles[name] for key, name, _ in self.book.category_roles() if name in roles})
        profit = self.book.profit_and_loss(self.day, self.day)
        self.assertEqual(profit.summary.net, 20_400)
        self.assertEqual(profit.review_count, 0)
        self.assertEqual(reports.profit_trend(self.book, self.day, self.day, "none")[0].net, 20_400)
        self.assertIn(("Equity", "Earnings", "Accumulated Profit / Loss", "$204.00"),
            reports.financial_position(self.book, self.day).rows)
        self.assertIn("Gain or Loss on Asset Sale", {r[0] for r in reports.tax_review(self.book, self.day, self.day)[0].rows})
        self.assertFalse(any(r[0] == "Needs reconciliation" and r[1] == "Laptop"
            for r in self.book.month_end_review(self.day, self.day).rows))
        self.assertEqual(self.f.build_report(ReportRequest(("debit", "credit"))).headers, ("Money out", "Money in"))

    def test_adjustment_and_reversal_preserve_prior_period_and_journal(self):
        owed = self.f.add_account("Accrued costs", "Current Liability")
        role = next(key for key, name, _ in self.book.category_roles() if name == "Professional Fees")
        first = self.submit(self.request("adjustments.post"), count="2")
        with self.assertRaisesRegex(ValueError, "equal"):
            self.submit(first, date=str(self.day), memo="Accrue fees", target0=f"category:{role}", debit0="90",
                target1=f"account:{owed}", credit1="100")
        self.submit(first, date=str(self.day), memo="Accrue fees", target0=f"category:{role}", debit0="100",
            target1=f"account:{owed}", credit1="100")
        entry = int(self.request("adjustments.reverse")["fields"][0]["value"])
        with self.assertRaises(sqlite3.IntegrityError):
            self.f.delete_transaction(entry)
        self.submit(self.request("adjustments.reverse"), date=str(self.later), memo="Reverse fees")
        with self.assertRaises(ValueError):
            adjustments.reverse(self.book, entry, self.later, "Again")
        self.assertEqual(self.book.profit_and_loss(self.day, self.day).summary.net, -10_000)
        self.assertEqual(self.book.profit_and_loss(self.day, self.later).summary.net, 0)
        self.assertEqual(reports.trial_balance(self.book, self.day).rows[-1][-2:], ("$2,100.00", "$2,100.00"))
        gl = reports.general_ledger(self.book, self.later, self.later)
        self.assertEqual([row[7] for row in gl.rows if row[1] == "Accrued costs"], ["-$100.00", "$0.00", "$0.00"])

    def test_invoice_tax_credit_application_and_package(self):
        tax = self.f.add_account("State", "Sales Tax Payable")
        form = self.submit(self.request("documents.new", kind="invoice"), name="AR")
        listing = self.submit(form, issue=str(self.day), due=str(self.day), number="2025-1", party="A & B",
            amount="106", category="Service Revenue", tax="6", tax_account=str(tax))
        key = listing["table"]["ids"][0]
        detail = self.request("documents.details", transaction=key)
        self.assertEqual(detail["kind"], "table")
        self.assertEqual(self.f.get_account(tax).balance, -600)
        self.assertEqual(self.book.profit_and_loss(self.day, self.day).summary.net, 10_000)
        self.submit(self.request("documents.credit", document=key), date=str(self.later), amount="53", tax="3")
        self.assertEqual(self.f.get_account(tax).balance, -300)
        self.assertEqual(self.book.profit_and_loss(self.day, self.later).summary.net, 5_000)
        tx = self.f.add_transaction(self.bank, self.later, "A & B", 3_000, "Service Revenue")
        self.submit(self.request("documents.apply_existing", document=key), transaction=str(tx))
        self.assertEqual(self.f.documents.get(key).balance, 2_300)
        self.assertEqual(self.book.profit_and_loss(self.day, self.later).summary.net, 5_000)
        self.assertFalse(any(r[0] == "Document mismatch" for r in self.book.month_end_review(self.day, self.later).rows))
        html = self.folder / "invoice.html"
        self.submit(self.request("documents.print", document=key), path=str(html))
        self.assertIn("A &amp; B", html.read_text())
        self.assertIn("Sales tax $6.00", html.read_text())
        dest = self.folder / "books.zip"
        self.submit(self.request("handoff.accountant_package"), start=str(self.day), end=str(self.later), path=str(dest))
        with ZipFile(dest) as archive:
            self.assertIn(",23.00", archive.read("receivables_aging.csv").decode())
            self.assertIn(",-3.00", archive.read("financial_position.csv").decode())
        self.f.reconcile_account(self.bank, self.later, 203_000, [tx])

    def test_undo_retains_the_audit_history(self):
        with self.session.edit():
            self.f.add_transaction(self.bank, self.day, "Client", 500, "Service Revenue")
        self.request("files.undo")
        self.assertEqual(self.f.get_account(self.bank).balance, 200_000)
        history = self.request("controls.history")["table"]["rows"]
        self.assertEqual([row[1] for row in history[:2]], ["UNDO", "INSERT"])

    def test_lock_reopen_and_undo(self):
        with self.session.edit():
            self.f.add_transaction(self.bank, self.day, "Client", 500, "Service Revenue")
        lock = self.submit(self.request("controls.lock"), start=str(self.day), end=str(self.day), reason="Reviewed")
        with self.assertRaisesRegex(ValueError, "no ordinary"):
            self.request("files.undo")
        with self.assertRaisesRegex(ValueError, "locked"):
            self.request("ledger.new_transaction", {"date": str(self.day), "payee": "New",
                "credit": "100", "category": "App Sales"}, account=self.bank)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "locked"):
            self.f.add_account("Backdated", "Savings", 500)
        self.submit(self.request("controls.reopen", period=lock["table"]["ids"][0]), reason="Correction")
        self.assertEqual(self.request("controls.history")["table"]["rows"][0][1], "REOPEN")

    def test_income_cannot_be_hidden_by_renaming_a_locked_category(self):
        self.f.add_transaction(self.bank, self.day, "Customer", 5000, "App Sales")
        self.submit(self.request("controls.lock"), start=str(self.day), end=str(self.day), reason="Done")
        with self.assertRaisesRegex(ValueError, "Loan Principal"):
            self.f.rename_classification("category", "App Sales", "LOAN PRINCIPAL")
        self.assertEqual(self.book.profit_and_loss(self.day, self.day).summary.net, 5000)
        # An empty account created after closing can still be set up with a later opening.
        empty = self.f.add_account("New", "Savings")
        self.f.update_account(empty, "New", "Checking", 1000, opening_date=self.later)
        self.assertEqual(self.f.balance_on(empty, self.day), 0)

    def test_old_principal_assignment_cannot_enter_equity_and_can_be_linked_from_loan(self):
        loan = self.f.add_account("Loan", "Loan", 50_000)
        tx = self.f.add_transaction(loan, self.day, "Payment", 10_000, "Loan Principal")
        with self.f.db.connection as connection:
            connection.execute("UPDATE categories SET business_role='owner_equity' WHERE name='Loan Principal'")
        self.assertEqual(self.book.owner_capital_balance(self.day), 0)
        self.assertIn("Link principal to a loan", {r[0] for r in self.book.month_end_review(self.later, self.later).rows})
        category = next(k for k, n, _ in self.book.category_roles() if n == "Loan Principal")
        with self.assertRaisesRegex(ValueError, "Link principal"):
            self.book.set_category_roles({category: "expense"})
        draft = self.request("ledger.edit_transaction", {"date": str(self.day), "payee": "Payment",
            "category": "Loan Principal", "credit": "100"}, transaction=tx)
        self.assertEqual(draft["fields"][0]["options"][1]["value"], str(self.bank))
        self.submit(draft, transfer=str(self.bank))
        self.assertEqual(self.f.get_account(self.bank).balance, 190_000)
        self.assertEqual(self.f.get_account(loan).balance, -40_000)
        self.assertEqual(self.book.profit_and_loss(self.day, self.day).review_count, 0)

    def test_payment_and_tax_registers_survive_renames_and_keep_their_types(self):
        ar = self.f.add_account("AR", "Accounts Receivable")
        tax = self.f.add_account("State", "Sales Tax Payable")
        doc = self.f.documents.create("invoice", "1", "A", self.day, self.day, 11000, ar,
            "App Sales", sales_tax=1000, tax_account_id=tax)
        self.f.documents.payment(doc, self.day, 5000, self.bank)
        self.f.update_account(ar, "Receivables", "Accounts Receivable", 0)
        self.f.update_account(self.bank, "New Bank", "Savings", 200_000)
        with self.assertRaisesRegex(ValueError, "cash or bank"):
            self.f.update_account(self.bank, "New Bank", "Other", 200_000)
        market = self.book.add_marketplace_account("Store")
        with self.assertRaisesRegex(ValueError, "ordinary account"):
            self.f.update_account(market, "Store", "Loan", 1000)
        self.assertEqual(self.f.get_account(ar).balance, 6000)
        self.assertEqual(self.f.get_account(tax).balance, -1000)

    def test_tax_only_credit_can_clear_final_balance_without_reducing_income_twice(self):
        ar = self.f.add_account("AR", "Accounts Receivable")
        tax = self.f.add_account("State", "Sales Tax Payable")
        doc = self.f.documents.create("invoice", "1", "A", self.day, self.day, 11000, ar,
            "App Sales", sales_tax=1000, tax_account_id=tax)
        self.f.documents.credit(doc, self.day, 10000)
        self.assertEqual(self.f.documents.get(doc, as_of=self.day).balance, 1000)
        self.f.documents.credit(doc, self.later, 1000, sales_tax=1000)
        self.assertEqual(self.f.documents.get(doc, as_of=self.later).balance, 0)
        for account in (ar, tax):
            self.assertEqual(self.f.get_account(account).balance, 0)
            with self.assertRaises(sqlite3.IntegrityError):
                self.f.delete_transaction(self.f.transactions(account)[-1].id)
        self.assertEqual(self.book.profit_and_loss(self.later, self.later).summary.net, 0)
        self.assertEqual(self.book.profit_and_loss(self.day, self.later).review_count, 0)

    def test_two_period_accrual_book_agrees_with_independent_control_totals(self):
        from asterling_finance import handoff
        from asterling_finance.models import TransactionSplit

        f, bank, d, e = self.f, self.bank, self.day, self.later
        f.update_account(bank, "Bank", "Checking", 100_000)
        ar = f.add_account("AR", "Accounts Receivable")
        ap = f.add_account("AP", "Accounts Payable")
        tax = f.add_account("Sales tax", "Sales Tax Payable")
        loan = f.add_account("Note", "Loan", 50_000)
        laptop = f.add_account("Laptop", "Tangible Asset")
        invoice = f.documents.create("invoice", "1", "X", d, e, 11000, ar, "Service Revenue",
            sales_tax=1000, tax_account_id=tax)
        bill = f.documents.create("bill", "1", "Y", d, e, 3000, ap, "Hosting and Domains")
        f.documents.payment(invoice, d, 5500, bank)
        f.documents.payment(bill, d, 1000, bank)
        f.assets.record(laptop, d, "purchase", 25000, settlement_account_id=bank)
        f.assets.record(laptop, d, "depreciation", 5000)
        payment = f.add_transaction(bank, d, "Lender", -7000, "Uncategorized")
        f.set_transaction_splits(payment, (TransactionSplit("Transfer", -6000, loan),
            TransactionSplit("Interest Expense", -1000)))
        self.book.record_cash_equity(bank, 1, d, 2000, "Funding")
        f.documents.credit(invoice, e, 2200, sales_tax=200)
        f.documents.payment(invoice, e, 3300, bank)
        f.documents.credit(bill, e, 500)
        f.documents.payment(bill, e, 1500, bank)
        f.create_transfer(bank, tax, e, 800)
        f.assets.record(laptop, e, "sale", 18000, settlement_account_id=bank)

        # First month earns 100 - 30 - 50 - 10. Next month earns -20 + 5 - 20.
        for end, profit, cash, equity, trial, receivable, payable, tax_due in (
            (d, 1000, 74500, 53000, 109000, 5500, 2000, 1000),
            (e, -2500, 93500, 49500, 104000, 0, 0, 0),
        ):
            pnl = self.book.profit_and_loss(d, end)
            self.assertEqual((pnl.summary.net, pnl.review_count), (profit, 0))
            self.assertEqual(reports.profit_trend(self.book, d, end, "none")[0].net, profit)
            flows = dict(reports.business_cash_flow(self.book, d, end).series)
            self.assertEqual((flows["Closing Cash"], flows["Debt Financing"]), (cash, -6000))
            self.assertNotIn("Unexplained Balance Difference", flows)
            position = reports.financial_position(self.book, end)
            self.assertEqual((position.net, dict(position.series)["Total Equity"]), (equity, equity))
            tb = reports.trial_balance(self.book, end)
            self.assertEqual((tb.income, tb.spending), (trial, trial))
            self.assertEqual(f.documents.aging_report("invoice", end).net, receivable)
            self.assertEqual(f.documents.aging_report("bill", end).net, payable)
            self.assertEqual([f.balance_on(a, end) for a in (ar, ap, tax)], [receivable, -payable, -tax_due])
            for entry in self.book.journal.entries(d, end, include_opening=True):
                self.assertEqual(sum(posting.amount for posting in entry.postings), 0)
        self.assertEqual(handoff.asset_rollforward(self.book, e, e).rows[0][1:7],
            ("$200.00", "$0.00", "$0.00", "-$200.00", "$0.00", "$0.00"))

    def test_linking_both_imported_loan_sides_does_not_post_principal_twice(self):
        loan = self.f.add_account("Vehicle loan", "Loan", 50_000)
        bank_tx = self.f.add_transaction(self.bank, self.day, "Principal paid", -10_000, "Loan Principal")
        loan_tx = self.f.add_transaction(loan, self.day, "Principal received", 10_000, "Loan Principal")
        with self.f.db.connection as connection:
            connection.execute("UPDATE categories SET business_role='non_operating' WHERE name='Loan Principal'")
        group = self.f.convert_transaction_to_transfer(bank_tx, loan, self.day, -10_000)
        self.assertEqual(self.f.transfer_entry_id(group, loan), loan_tx)
        self.assertEqual(self.f.get_account(loan).balance, -40_000)
        self.assertEqual(self.book.profit_and_loss(self.day, self.day).review_count, 0)
        self.assertEqual(reports.financial_position(self.book, self.day).net, 150_000)

    def test_multiple_loan_matches_do_not_pick_an_arbitrary_entry(self):
        loan = self.f.add_account("Loan", "Loan", 50_000)
        payment = self.f.add_transaction(self.bank, self.day, "Lender", -1000, "Loan Principal")
        for day in (self.day, self.later):
            self.f.add_transaction(loan, day, "Unknown", 1000, "Uncategorized")
        with self.assertRaisesRegex(ValueError, "Multiple entries"):
            self.f.convert_transaction_to_transfer(payment, loan, self.day, -1000)
        self.assertIsNone(self.f.get_transaction(payment).transfer_group)

    def test_archiving_zero_register_does_not_hide_open_invoices(self):
        ar = self.f.add_account("Customers", "Accounts Receivable")
        self.f.documents.create("invoice", "2", "Studio", self.day, self.day, 9000, ar, "App Sales")
        self.f.add_transaction(ar, self.day, "Manual offset", -9000, "Service Revenue")
        self.f.set_account_archived(ar, True)
        rows = self.book.month_end_review(self.later, self.later).rows
        self.assertIn(("Document mismatch", "Customers", "", "Register less open documents", "-$90.00", ""), rows)

    def test_adjustment_role_cannot_change_and_its_cash_line_can_reconcile(self):
        expense = next(key for key, name, _ in self.book.category_roles() if name == "Professional Fees")
        entry = adjustments.post(self.book, self.day, "Accrual adjustment",
            [(f"category:{expense}", 2500), (f"account:{self.bank}", -2500)])
        with self.assertRaisesRegex(ValueError, "posted journal adjustment"):
            self.book.set_category_roles({expense: "owner_equity"})
        tx = self.f.transaction_splits(entry)[1].counterpart_id
        self.f.reconcile_account(self.bank, self.day, 197500, [tx])
        self.assertEqual(self.f.get_transaction(tx).clearance, "reconciled")
        self.assertEqual(self.book.profit_and_loss(self.day, self.day).summary.net, -2500)

    def test_marketplace_statement_detects_unexplained_activity(self):
        from asterling_finance.handoff import marketplace_statement_comparison
        store = self.book.add_marketplace_account("Store")
        self.f.add_transaction(store, self.day, "Adjustment", 1250, "Uncategorized")
        comparison = marketplace_statement_comparison(self.book, self.day, self.day, store,
            {"Remaining Balance": 1250})
        self.assertIn(("Other Activity", "$12.50", "$0.00", "-$12.50"), comparison.rows)
        self.assertEqual(comparison.rows[-1], ("Unexplained Balance Difference", "$0.00", "$12.50", "$12.50"))
