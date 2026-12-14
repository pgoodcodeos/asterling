"""Cross-check document balances, bank statements, and accounting reports after corrections."""
from datetime import date
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from asterling_finance import business_reports, controls
from asterling_finance.billing import BillingLine
from asterling_finance.models import TransactionSplit
from asterling_finance.desktop.session import Session


class Settlements(unittest.TestCase):
    issued = date(2025, 1, 1)
    paid = date(2025, 1, 31)
    later = date(2025, 2, 1)

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.session = Session()
        self.addCleanup(self.session.shutdown)
        self.session.open(Path(directory.name) / "studio.db", create=True, business_name="Studio")
        self.f = self.session.service
        self.ledger = self.f.documents
        self.ar = self.f.add_account("Customers", "Accounts Receivable")
        self.ap = self.f.add_account("Suppliers", "Accounts Payable")
        self.bank = self.f.add_account("Bank", "Checking")

    def invoice(self, number="1", party="A", amount=10000):
        return self.ledger.create("invoice", number, party, self.issued, self.paid, amount, self.ar, "Service Revenue")

    def request(self, action, **context):
        return self.session.dispatch({"action": action, "context": context})

    def submit(self, form, **values):
        return self.session.dispatch({"action": form["action"], "context": form["context"],
            "values": {**{f["key"]: f["value"] for f in form["fields"]}, **values, "_confirmed": True}})

    def review(self, end):
        return {r[0] for r in self.f.business.month_end_review(self.issued, end).rows}

    def test_combined_deposit_and_bounced_payment(self):
        first, second = self.invoice(), self.invoice("2", amount=15000)
        tx = self.f.add_transaction(self.bank, self.paid, "A", 25000, "Service Revenue", "ACH-123")
        self.assertIn("Possible duplicate payment", self.review(self.paid))
        warning = self.submit(self.request("controls.lock"), start=str(self.issued), end=str(self.paid), reason="Check")
        self.assertEqual(warning["title"], "Review Before Locking")
        self.assertFalse(controls.periods(self.f.db.connection))
        form = self.submit(self.request("documents.apply_existing", document=first), transaction=str(tx))
        self.submit(form, **{f"apply_{first}": "100", f"apply_{second}": "150"})
        self.assertEqual(self.f.get_transaction(tx).payee, "A")
        self.assertEqual(self.f.get_transaction(tx).memo, "ACH-123")
        self.f.reconcile_account(self.bank, self.paid, 25000, [tx])
        self.assertEqual(self.f.business.profit_and_loss(self.issued, self.paid).summary.net, 25000)
        self.assertEqual(self.f.business.cash_basis_profit_and_loss(self.issued, self.paid).summary.net, 25000)
        self.assertEqual(self.ledger.aging_report("invoice", self.paid).net, 0)
        self.assertEqual(self.review(self.paid), {"Account"})
        payments = self.request("settlements.list")
        self.assertEqual(len(payments["table"]["ids"]), 1)
        key = payments["table"]["ids"][0]
        self.submit(self.request("settlements.reverse", transaction=key), date=str(self.later), memo="Returned")
        self.assertEqual(self.f.get_account(self.bank).balance, 0)
        self.assertEqual(self.ledger.aging_report("invoice", self.later).net, 25000)
        self.assertEqual(self.ledger.aging_report("invoice", self.paid).net, 0)
        self.assertEqual(self.f.business.cash_basis_profit_and_loss(self.later, self.later).summary.net, -25000)
        self.assertNotIn("Document mismatch", self.review(self.later))
        with self.assertRaisesRegex(ValueError, "already"):
            self.ledger.reverse_payment(key, self.later)

    def test_confirm_third_party_then_correct_without_touching_bank(self):
        alice, bob = self.invoice(), self.invoice("2", "Bob")
        tx = self.f.add_transaction(self.bank, self.paid, "Bob", 10000, "Service Revenue")
        with self.assertRaisesRegex(ValueError, "payee"):
            self.ledger.apply_existing(alice, tx, 10000)
        with self.assertRaisesRegex(ValueError, "one customer"):
            self.ledger.settle("invoice", "A", self.ar, self.paid, 10000, self.bank, {bob: 10000})
        self.assertIsNone(self.f.get_transaction(tx).transfer_group)
        form = self.submit(self.request("documents.apply_existing", document=alice), transaction=str(tx))
        self.assertIn("confirm", [f["key"] for f in form["fields"]])
        self.submit(form, confirm=True)
        self.assertIn("Confirm payer", self.review(self.paid))
        self.assertEqual(self.f.get_transaction(tx).payee, "Bob")
        with self.f.db.connection.atomic():
            controls.lock_period(self.f.db.connection, self.issued, self.paid, "Approved")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "locked"):
            self.ledger.reassign(alice, bob, self.paid, 10000, "Wrong invoice")
        self.ledger.reassign(alice, bob, self.later, 10000, "Wrong invoice")
        self.assertEqual(self.ledger.get(alice, as_of=self.paid).balance, 0)
        self.assertEqual(self.ledger.get(alice).balance, 10000)
        self.assertEqual(self.ledger.get(bob).balance, 0)
        self.assertEqual(self.f.get_account(self.bank).balance, 10000)
        self.assertEqual(self.ledger.unapplied(), [])
        self.assertEqual(self.f.business.cash_basis_profit_and_loss(self.later, self.later).summary.net, 0)

    def test_overpayment_advance_and_refund_with_as_of_controls(self):
        first, second = self.invoice(), self.invoice("2")
        key = self.ledger.settle("invoice", "A", self.ar, self.paid, 15000, self.bank, {first: 10000})
        rows = business_reports.financial_position(self.f.business, self.paid).rows
        self.assertIn(("Liabilities", "Customer Advances", "A", "-$50.00"), rows)
        self.assertIn(("Assets", "Accounts Receivable", "Customers", "$100.00"), rows)
        self.assertIn("Unapplied funds", self.review(self.paid))
        self.assertNotIn("Document mismatch", self.review(self.paid))
        self.ledger.allocate(second, self.later, 4000)
        with self.assertRaisesRegex(ValueError, "Insufficient"):
            self.ledger.refund("invoice", "A", self.ar, self.paid, 1001, self.bank)
        with self.assertRaisesRegex(ValueError, "Insufficient"):
            self.ledger.reverse_payment(key, self.later)
        self.assertEqual(self.f.get_account(self.bank).balance, 15000)
        self.assertEqual(self.ledger.get(first).balance, 0)
        self.ledger.refund("invoice", "A", self.ar, self.later, 1000, self.bank)
        self.assertEqual(self.ledger.unapplied(self.paid)[0]["balance"], 5000)
        self.assertEqual(self.ledger.unapplied(self.later), [])
        self.assertEqual(self.f.get_account(self.ar).balance, 6000)
        self.assertEqual(self.f.get_account(self.bank).balance, 14000)
        self.assertEqual(self.f.business.cash_basis_profit_and_loss(self.issued, self.later).summary.net, 14000)

    def test_return_on_paid_taxed_invoice_and_writeoff(self):
        tax = self.f.add_account("State", "Sales Tax Payable")
        doc = self.ledger.create("invoice", "1", "A", self.issued, self.paid, 10600, self.ar,
            "Service Revenue", sales_tax=600, tax_account_id=tax)
        self.ledger.payment(doc, self.paid, 10600, self.bank)
        self.ledger.unapply(doc, self.later, 2120)
        self.ledger.credit(doc, self.later, 2120, reason="return", sales_tax=120)
        self.ledger.refund("invoice", "A", self.ar, self.later, 2120, self.bank)
        rows = self.f.business.profit_and_loss(self.issued, self.later).summary.rows
        self.assertIn(("Gross Revenue", "Subtotal", "$100.00"), rows)
        self.assertIn(("Returns and Allowances", "Subtotal", "-$20.00"), rows)
        self.assertEqual(self.f.get_account(tax).balance, -480)
        bad = self.invoice("2", "B")
        self.ledger.write_off(bad, self.later, 10000, "Bad Debt Expense")
        self.assertEqual(self.f.get_account(self.ar).balance, 0)
        self.assertEqual(self.f.business.profit_and_loss(self.issued, self.later).summary.net, 8000)
        self.assertEqual(self.f.business.cash_basis_profit_and_loss(self.issued, self.later).summary.net, 8000)

    def test_itemized_credit_cap_and_card_paid_bill(self):
        card = self.f.add_account("Card", "Credit Card")
        equipment = self.f.add_account("Equipment", "Tangible Asset")
        bill = self.ledger.create_itemized("bill", "1", "Shop", self.issued, self.paid, self.ap, [
            BillingLine("Laptop", 1, 120000, asset_account_id=equipment),
            BillingLine("Delivery", 1, 2000, "Professional Fees")])
        self.ledger.credit(bill, self.paid, 10000, line_position=0)
        with self.assertRaisesRegex(ValueError, "original"):
            self.ledger.credit(bill, self.paid, 2001, line_position=1)
        self.ledger.credit(bill, self.paid, 500, line_position=1)
        self.ledger.payment(bill, self.paid, 111500, card)
        self.assertEqual(self.f.get_account(equipment).balance, 110000)
        self.assertEqual(self.f.get_account(card).balance, -111500)
        self.assertEqual(self.f.get_account(self.ap).balance, 0)
        self.assertEqual(self.f.business.cash_basis_profit_and_loss(self.issued, self.paid).summary.net, -1500)
        self.assertEqual(self.f.business.profit_and_loss(self.issued, self.paid).summary.net, -1500)
        self.assertNotIn("Document mismatch", self.review(self.paid))
        self.assertFalse(self.f.db.connection.execute("PRAGMA foreign_key_check").fetchall())

    def test_linked_paid_credit_and_refund_from_desktop(self):
        doc = self.invoice()
        self.ledger.payment(doc, self.paid, 10000, self.bank)
        credit = self.request("documents.credit", document=doc)
        with self.assertRaisesRegex(ValueError, "release"):
            self.submit(credit, date=str(self.later), amount="25", reason="Sales Returns")
        self.assertEqual(len(self.ledger.history(doc)), 1)
        self.submit(credit, date=str(self.later), amount="25", reason="Sales Returns", release_paid=True)
        self.assertEqual(self.ledger.get(doc).balance, 0)
        self.assertEqual(self.ledger.party_unapplied("invoice", "A"), 2500)
        refund = self.submit(self.request("settlements.refund"), source=f"{self.ar}|A")
        self.submit(refund, date=str(self.later), account=str(self.bank))
        self.assertEqual(self.f.get_account(self.bank).balance, 7500)
        self.assertEqual(self.f.get_account(self.ar).balance, 0)
        self.assertEqual(self.f.business.cash_basis_profit_and_loss(self.issued, self.later).summary.net, 7500)

    def test_native_party_routing_statement_history_and_print_privacy(self):
        customer = self.ledger.save_party("customer", "A & B", address1="Main <Street>", terms_days=15)
        vendor = self.ledger.save_party("vendor", "A & B", terms_days=30)
        view = self.request("parties.details", transaction=vendor["id"])
        self.assertIn("New Bill", {b["title"] for b in view["buttons"]})
        invoice = self.ledger.create_itemized("invoice", "#1", "A & B", self.issued, self.paid, self.ar, [
            BillingLine("Design <draft>", "2.5", 5000, "Service Revenue", discount=2500)], "Confidential")
        self.ledger.settle("invoice", "A & B", self.ar, self.paid, 11000, self.bank, {invoice: 10000})
        self.ledger.refund("invoice", "A & B", self.ar, self.later, 1000, self.bank)
        history = self.request("parties.activity", party=customer["id"], as_of=str(self.paid))
        self.assertEqual(history["table"]["rows"][-1][-1], "-$10.00")
        statement = self.request("parties.export_statement", party=customer["id"], as_of=str(self.paid))
        html = self.f.db.path.with_suffix(".html")
        self.submit(statement, path=str(html))
        self.assertIn("Outstanding -$10.00", html.read_text())
        self.submit(self.request("documents.print", document=invoice), path=str(html))
        rendered = html.read_text()
        for expected in ("A &amp; B", "Main &lt;Street&gt;", "Design &lt;draft&gt;", "Net 30 days", "$100.00", "$0.00"):
            self.assertIn(expected, rendered)
        for internal in ("Confidential", "Service Revenue", "Design <draft>"):
            self.assertNotIn(internal, rendered)

    def test_returned_receipt_follows_reassignment_and_preserves_replacement(self):
        alice = self.invoice()
        bob = self.ledger.create("invoice", "2", "Bob", self.issued, self.paid, 10000, self.ar, "App Sales")
        tx = self.f.add_transaction(self.bank, self.issued, "Bob", 10000, "Service Revenue")
        key = self.ledger.apply_existing(alice, tx, 10000, confirm_mismatch=True)
        self.ledger.reassign(alice, bob, self.paid, 10000, "Wrong document")
        self.ledger.payment(alice, self.paid, 10000, self.bank)
        preview = self.request("settlements.reverse", transaction=key)
        self.assertEqual(preview["table"]["rows"], [["Bob", "2", "$100.00"]])
        self.submit(preview, date=str(self.later), memo="Returned")
        self.assertEqual(self.ledger.get(alice).balance, 0)
        self.assertEqual(self.ledger.get(bob, as_of=self.paid).balance, 0)
        self.assertEqual(self.ledger.get(bob).balance, 10000)
        self.assertEqual(self.f.get_account(self.bank).balance, 10000)
        self.assertEqual(self.f.business.profit_and_loss(self.issued, self.later).summary.net, 20000)
        cash = self.f.business.cash_basis_profit_and_loss
        self.assertEqual(cash(self.issued, self.later).summary.net, 10000)
        self.assertIn(("Gross Revenue", "App Sales", "-$100.00"), cash(self.later, self.later).summary.rows)
        self.assertNotIn("Document mismatch", self.review(self.later))

    def test_reversal_after_partial_move_is_one_bank_entry(self):
        first, second = self.invoice(), self.invoice("2", "Bob")
        key = self.ledger.payment(first, self.issued, 10000, self.bank)
        self.ledger.reassign(first, second, self.paid, 4000, "Shared")
        with self.assertRaisesRegex(ValueError, "later application"):
            self.ledger.reverse_payment(key, self.issued)
        self.ledger.reverse_payment(key, self.later)
        self.assertEqual(self.ledger.get(first).balance, 10000)
        self.assertEqual(self.ledger.get(second).balance, 10000)
        self.assertEqual(self.f.get_account(self.bank).balance, 0)
        rows = self.request("settlements.list")["table"]["rows"]
        self.assertEqual([r[-2:] for r in rows], [["$100.00", "Reversed"]])
        self.assertEqual(self.f.business.cash_basis_profit_and_loss(self.later, self.later).summary.net, -10000)

    def test_refunded_payment_cannot_consume_replacement(self):
        doc = self.invoice()
        key = self.ledger.payment(doc, self.issued, 10000, self.bank)
        self.ledger.unapply(doc, self.paid, 10000)
        self.ledger.refund("invoice", "A", self.ar, self.paid, 10000, self.bank)
        self.ledger.payment(doc, self.paid, 10000, self.bank)
        with self.assertRaisesRegex(ValueError, "Insufficient original funds"):
            self.ledger.reverse_payment(key, self.later)
        self.assertEqual(self.ledger.get(doc).balance, 0)
        self.assertEqual(self.f.get_account(self.bank).balance, 10000)

    def test_reversal_uses_original_tax_rounding_after_reassignment(self):
        first = self.invoice(amount=1)
        tax = self.f.add_account("State", "Sales Tax Payable")
        second = self.ledger.create("invoice", "2", "A", self.issued, self.paid, 2, self.ar,
            "Service Revenue", sales_tax=1, tax_account_id=tax)
        key = self.ledger.payment(first, self.issued, 1, self.bank)
        self.ledger.reassign(first, second, self.paid, 1, "Correction")
        self.ledger.payment(second, self.paid, 1, self.bank)
        self.ledger.reverse_payment(key, self.later)
        cash = self.f.business.cash_basis_profit_and_loss
        self.assertEqual(cash(self.later, self.later).summary.net, -1)
        self.assertEqual(cash(self.issued, self.later).summary.net, 0)

    def test_stale_match_does_not_post_changed_bank_transaction(self):
        doc = self.invoice()
        tx = self.f.add_transaction(self.bank, self.issued, "A", 10000, "Service Revenue")
        form = self.submit(self.request("documents.apply_existing", document=doc), transaction=str(tx), split=True)
        self.f.update_transaction(tx, self.issued, "A", 20000, "Service Revenue")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.submit(form, excess=True)
        self.assertIsNone(self.f.get_transaction(tx).transfer_group)
        self.assertEqual(self.ledger.get(doc).balance, 10000)

    def test_review_follows_payee_after_reassignment_as_of_cutoff(self):
        alice, bob = self.invoice(), self.invoice("2", "Bob")
        tx = self.f.add_transaction(self.bank, self.issued, "Bob", 10000, "Service Revenue")
        self.ledger.apply_existing(alice, tx, 10000, confirm_mismatch=True)
        self.ledger.reassign(alice, bob, self.paid, 10000, "Correction")
        self.assertIn("Confirm payer", self.review(self.issued))
        self.assertNotIn("Confirm payer", self.review(self.paid))
        self.ledger.reassign(bob, alice, self.later, 4000, "Part belongs to A")
        self.assertNotIn("Confirm payer", self.review(self.paid))
        review = self.f.business.month_end_review(self.later, self.later)
        self.assertEqual([r[4] for r in review.rows if r[0] == "Confirm payer"], ["$40.00"])

    def test_fully_paid_duplicate_split_and_lock_confirmation_scope(self):
        self.ledger.payment(self.invoice(), self.paid, 10000, self.bank)
        self.f.add_transaction(self.bank, self.paid, "A", 11000, "Service Revenue")
        self.assertNotIn("Possible duplicate payment", self.review(self.paid))
        tx = self.f.add_transaction(self.bank, self.paid, "A", 10000, "Service Revenue")
        self.f.set_transaction_splits(tx, (TransactionSplit("App Sales", 9000),
            TransactionSplit("Service Revenue", 1000)))
        self.assertIn("Possible duplicate payment", self.review(self.paid))
        warning = self.submit(self.request("controls.lock"), start=str(self.issued), end=str(self.paid), reason="Check")
        second = self.submit(warning, reviewed=True, end=str(self.later))
        self.assertEqual(second["title"], "Review Before Locking")
        self.assertFalse(controls.periods(self.f.db.connection))

    def test_distinct_unicode_payees_and_categories_stay_separate(self):
        names = ("Straße", "Strasse")
        for name in names:
            self.f.add_category(name)
        self.f.business.set_category_roles({key: "income" for key, name, _ in self.f.business.category_roles()
            if name in names})
        doc = self.ledger.create_itemized("invoice", "1", names[0], self.issued, self.paid, self.ar, [
            BillingLine(names[0], 1, 4000, names[0]), BillingLine(names[1], 1, 6000, names[1])])
        tx = self.f.add_transaction(self.bank, self.issued, names[1], 10000, "Service Revenue")
        with self.assertRaisesRegex(ValueError, "payee"):
            self.ledger.apply_existing(doc, tx, 10000, confirm_mismatch="false")
        self.ledger.apply_existing(doc, tx, 10000, confirm_mismatch=True)
        self.assertIn("Confirm payer", self.review(self.paid))
        for report in (self.f.business.profit_and_loss, self.f.business.cash_basis_profit_and_loss):
            rows = report(self.issued, self.paid).summary.rows
            self.assertIn(("Gross Revenue", names[0], "$40.00"), rows)
            self.assertIn(("Gross Revenue", names[1], "$60.00"), rows)

    def test_active_tax_table_prevents_retyping_or_archiving_account(self):
        state = self.f.add_account("State", "Sales Tax Payable")
        table = self.ledger.save_tax_table("State", "6", state)
        with self.assertRaisesRegex(ValueError, "sales tax tables"):
            self.f.set_account_archived(state, True)
        with self.assertRaisesRegex(ValueError, "sales tax tables"):
            self.f.update_account(state, "State", "Checking", 0)
        self.ledger.archive_tax_table(table)
        self.f.set_account_archived(state, True)

    def test_party_defaults_follow_category_renames_and_merges(self):
        party = self.ledger.save_party("customer", "Bob", default_account_id=self.ar, default_category="app sales")
        self.assertEqual(party["default_category"], "App Sales")
        draft = self.ledger.create_draft("invoice", "1", "Bob", self.issued, self.paid, self.ar,
            [BillingLine("Software", 1, 1000, "App Sales")])
        form = self.request("parties.edit", party=party["id"])
        self.f.rename_classification("category", "App Sales", "Digital")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.submit(form)
        self.assertEqual(self.ledger.get_party("customer", "Bob")["default_category"], "Digital")
        self.assertEqual(self.ledger.draft_lines(draft)[0]["category"], "Digital")
        with self.assertRaisesRegex(ValueError, "default account"):
            self.f.set_account_archived(self.ar, True)
        with self.assertRaisesRegex(ValueError, "customer or vendor"):
            self.f.delete_classification("category", "Digital")
        self.f.merge_classifications("category", "Digital", "service revenue")
        self.assertEqual(self.ledger.get_party("customer", "Bob")["default_category"], "Service Revenue")
        self.assertEqual(self.ledger.draft_lines(draft)[0]["category"], "Service Revenue")
        role = next(key for key, name, _ in self.f.business.category_roles() if name == "Service Revenue")
        with self.assertRaisesRegex(ValueError, "default category"):
            self.f.business.set_category_roles({role: "expense"})

    def test_restore_invalidates_an_open_payment_even_with_identical_history(self):
        doc = self.invoice()
        form = self.request("documents.payment", document=doc)
        backup = self.f.db.path.with_name("copy.db")
        self.f.db.backup_to(backup)
        self.session.restore_book(backup)
        with self.assertRaisesRegex(ValueError, "changed"):
            self.submit(form, account=str(self.bank), date=str(self.paid))
        self.assertEqual(self.ledger.get(doc).balance, 10000)

    def test_reversal_isolates_one_receipt_in_a_shared_allocation(self):
        first, second, target = self.invoice(), self.invoice("2"), self.invoice("3")
        one = self.ledger.payment(first, self.issued, 4000, self.bank)
        two = self.ledger.payment(second, self.issued, 6000, self.bank)
        self.ledger.unapply(first, self.paid, 4000)
        self.ledger.unapply(second, self.paid, 6000)
        self.ledger.allocate(target, self.paid, 10000)
        preview = self.request("settlements.reverse", transaction=one)
        self.assertEqual(preview["table"]["rows"], [["A", "3", "$40.00"]])
        self.ledger.reverse_payment(one, self.later)
        self.assertEqual(self.ledger.get(target).balance, 4000)
        self.assertEqual(self.f.get_account(self.bank).balance, 6000)
        self.assertEqual(self.ledger.reversal_plan(two)[1][0]["available"], 6000)
        self.assertEqual(self.f.business.cash_basis_profit_and_loss(self.issued, self.later).summary.net, 6000)

    def test_open_queries_honor_register_and_cutoff_without_hiding_statement_history(self):
        paid, open_doc = self.invoice(), self.invoice("2")
        other = self.f.add_account("Other clients", "Accounts Receivable")
        self.ledger.create("invoice", "3", "A", self.issued, self.paid, 10000, other, "App Sales")
        self.ledger.payment(paid, self.paid, 10000, self.bank)
        self.assertEqual(self.ledger.aging_report("invoice", self.issued).net, 30000)
        self.assertEqual(self.ledger.aging_report("invoice", self.paid).net, 20000)
        balances = self.ledger.party_balances("invoice", "A", as_of=self.paid)
        self.assertEqual([row["balance"] for row in balances], [0, 10000, 10000])
        form = self.request("documents.payment", document=open_doc)
        allocations = [field["key"] for field in form["fields"] if field["key"].startswith("apply_")]
        self.assertEqual(allocations, [f"apply_{open_doc}"])
