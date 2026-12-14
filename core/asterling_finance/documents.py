"""Small business invoice and bill subledger backed by ordinary ledger postings."""
from dataclasses import dataclass
from datetime import date

from .billing import BillingMixin
from .models import ReportResult, TransactionSplit, cents_to_dollars
from .parties import PartiesMixin
from .settlements import SettlementMixin


@dataclass(frozen=True)
class Document:
    id: int
    kind: str
    document_number: str
    party: str
    issue_date: date
    due_date: date
    amount: int
    balance: int
    ledger_account_id: int
    category: str
    transaction_id: int
    memo: str
    sales_tax: int


class DocumentLedger(SettlementMixin, BillingMixin, PartiesMixin):
    def __init__(self, service):
        self.service = service
        self.db = service.db

    def create(self, kind, document_number, party, issue_date, due_date, amount, ledger_account_id, category,
        memo="", *, sales_tax=0, tax_account_id=None, description=""):
        with self.db.connection.atomic():
            kind = self._kind(kind)
            number, party, category = document_number.strip(), party.strip(), category.strip()
            if not number or not party or not category:
                raise ValueError("Document number, customer or vendor, and category are required.")
            if due_date < issue_date:
                raise ValueError("Due date must be on or after the issue date.")
            self._business_category_id(kind, category)
            if type(amount) is not int or amount <= 0:
                raise ValueError("Document amount must be greater than zero.")
            account = self.service.get_account(ledger_account_id)
            expected = "Accounts Receivable" if kind == "invoice" else "Accounts Payable"
            if account.account_type != expected or account.is_archived:
                raise ValueError(f"Choose an active {expected} account.")
            if type(sales_tax) is not int or not 0 <= sales_tax < amount:
                raise ValueError("Enter sales tax included in the total, less than the total.")
            if sales_tax:
                if kind != "invoice" or not tax_account_id:
                    raise ValueError("Choose a sales tax payable account for the invoice.")
                tax = self.service.get_account(tax_account_id)
                if tax.account_type != "Sales Tax Payable" or tax.is_archived:
                    raise ValueError("Choose an active sales tax payable account.")
            else:
                tax_account_id = None
            if self.db.connection.execute("""SELECT 1 FROM documents WHERE kind = ? AND document_number = ? COLLATE NOCASE
                    AND (kind = 'invoice' OR party = ? COLLATE NOCASE)""", (kind, number, party)).fetchone():
                raise ValueError("This document number is already in use.")
            self.ensure_party(kind, party)
            signed_amount = amount if kind == "invoice" else -amount
            transaction_id = self._post(ledger_account_id, issue_date, party, signed_amount, category, memo,
                sales_tax, tax_account_id)
            cursor = self.db.connection.execute(
                """INSERT INTO documents
                   (kind, document_number, party, issue_date, due_date, amount, ledger_account_id, category,
                    transaction_id, memo, sales_tax, tax_account_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (kind, number, party, issue_date.isoformat(), due_date.isoformat(), amount, ledger_account_id,
                    category, transaction_id, memo.strip(), sales_tax, tax_account_id))
            if description.strip():
                self.set_description(cursor.lastrowid, description)
        return int(cursor.lastrowid)

    def _post(self, account, when, party, amount, category, memo, tax, tax_account):
        # Bank classification rules must never overwrite the document's category or party.
        tx = self.db.connection.execute("""INSERT INTO transactions
            (account_id, transaction_date, payee_id, amount, category_id, memo) VALUES (?,?,?,?,?,?)""",
            (account, when.isoformat(), self.service._account_payee_id(party), amount,
                self.service._category_id(category), memo.strip())).lastrowid
        if tax:
            self.service.set_transaction_splits(tx, (TransactionSplit(category, amount - tax),
                TransactionSplit("Transfer", tax, tax_account)))
        return tx

    def credit(self, document_id, credit_date, amount, memo="", *, sales_tax=0, reason="correction",
               line_position=None, category=None, release_paid=False):
        """Correct a posted line or record a return against a separate contra-revenue category."""
        with self.db.connection.atomic():
            doc = self._row(document_id)
            self._validate_document_date(doc, credit_date)
            if type(amount) is not int or amount <= 0:
                raise ValueError("Credit must be greater than zero.")
            if reason not in {"correction", "return"} or (reason == "return" and doc["kind"] != "invoice"):
                raise ValueError("Choose a valid credit reason.")
            lines = self.lines(document_id)
            line = None
            if lines:
                if line_position is None and len(lines) == 1:
                    line_position = lines[0]["position"]
                line = next((r for r in lines if r["position"] == line_position), None)
                if line is None:
                    raise ValueError("Choose the original line for this credit.")
            elif line_position is not None:
                raise ValueError("This document has no itemized lines.")
            original = line["total"] if line else doc["amount"]
            tax = line["tax"] if line else doc["sales_tax"]
            tax_account = line["tax_account_id"] if line else doc["tax_account_id"]
            credited, credited_tax = self.db.connection.execute("""SELECT COALESCE(SUM(amount),0),
                COALESCE(SUM(sales_tax),0) FROM document_payments
                WHERE document_id=? AND activity='credit' AND line_position IS ?""",
                (document_id, line_position)).fetchone()
            if (type(sales_tax) is not int or not 0 <= sales_tax <= amount or credited_tax + sales_tax > tax
                    or credited + amount - credited_tax - sales_tax > original - tax):
                raise ValueError("Enter the tax included in this credit without exceeding the original tax or sale.")
            account = doc["ledger_account_id"]
            group = None
            if amount == sales_tax:
                group = self.service.create_transfer(account, tax_account, credit_date, amount, memo)
                tx = self.service.transfer_entry_id(group, account)
            elif line and line["asset_account_id"]:
                asset = line["asset_account_id"]
                group = self.service.create_transfer(asset, account, credit_date, amount, memo)
                tx = self.service.transfer_entry_id(group, account)
                self._record_asset_credit(self.service.transfer_entry_id(group, asset))
            else:
                if reason == "return":
                    category = category or "Sales Returns"
                    if not any(role == "sales_return" and name == category
                               for _, name, role in self.service.business.category_roles()):
                        raise ValueError("Choose a Sales Returns category.")
                elif line:
                    category = self._category_for_line(line)
                else:
                    category = self.db.connection.execute("""SELECT c.name FROM transactions t
                        JOIN categories c ON c.id=t.category_id WHERE t.id=?""", (doc["transaction_id"],)).fetchone()[0]
                signed = -amount if doc["kind"] == "invoice" else amount
                tx = self._post(account, credit_date, doc["party"], signed, category, memo, -sales_tax, tax_account)
            open_amount = self.get(document_id, as_of=credit_date).balance
            if amount > open_amount:
                if not release_paid:
                    raise ValueError("Credit exceeds the open balance. Confirm release of the paid portion first.")
                self._event(doc, credit_date, open_amount - amount, "unapply", memo,
                    document_id=document_id, tx=tx, reason=reason, line_position=line_position)
            key = self._event(doc, credit_date, amount, "credit", memo, document_id=document_id,
                group=group, tx=tx, tax=sales_tax, reason=reason, line_position=line_position)
            self._check_balance(doc)
            return key

    def aging_report(self, kind, as_of):
        buckets = self.aging(kind, as_of=as_of)
        rows = []
        total = 0
        for bucket, docs in buckets.items():
            for doc in docs:
                total += doc.balance
                rows.append((doc.party, doc.document_number, str(doc.issue_date), str(doc.due_date),
                    bucket, cents_to_dollars(doc.balance)))
        return ReportResult(("Customer" if kind == "invoice" else "Vendor", "Number", "Issue date",
            "Due date", "Days overdue", "Open balance"), tuple(rows), len(rows), 0, 0, total)

    def _balances(self, as_of, predicate, args, *, open_only=False):
        having = "HAVING remaining != 0" if open_only else ""
        rows = self.db.connection.execute(f"""
            SELECT d.*, d.amount - COALESCE(SUM(p.amount), 0) AS remaining
            FROM documents d LEFT JOIN document_payments p ON p.document_id = d.id AND p.payment_date <= ?
            WHERE {predicate} GROUP BY d.id {having} ORDER BY d.due_date, d.id""", (as_of.isoformat(), *args))
        for row in rows:
            yield Document(row["id"], row["kind"], row["document_number"], row["party"],
                date.fromisoformat(row["issue_date"]), date.fromisoformat(row["due_date"]), row["amount"],
                row["remaining"], row["ledger_account_id"], row["category"], row["transaction_id"], row["memo"],
                row["sales_tax"])

    def get(self, document_id, *, as_of=None):
        predicate = "d.id = ?" if as_of is None else "d.id = ? AND d.issue_date <= ?"
        args = (document_id,) if as_of is None else (document_id, as_of.isoformat())
        doc = next(self._balances(as_of or date.today(), predicate, args), None)
        if doc is None:
            raise ValueError("Document not found.")
        return doc

    def list(self, kind=None, *, as_of=None, open_only=False):
        as_of = as_of or date.today()
        predicate = "d.issue_date <= ?"
        params = [as_of.isoformat()]
        if kind is not None:
            predicate += " AND d.kind = ?"
            params.append(self._kind(kind))
        return list(self._balances(as_of, predicate, params, open_only=open_only))

    def history(self, document_id, *, as_of=None):
        as_of = as_of or date.today()
        return self.db.connection.execute(
            """SELECT * FROM document_payments
               WHERE document_id = ? AND payment_date <= ? ORDER BY payment_date, id""",
            (document_id, as_of.isoformat())).fetchall()

    @staticmethod
    def _validate_document_date(row, entry_date):
        if entry_date < date.fromisoformat(row["issue_date"]):
            raise ValueError("Payment or credit date cannot be before the document issue date.")

    def _business_category_id(self, kind, category):
        self.service.business.require_configured()
        if category.casefold() == "loan principal":
            raise ValueError("Loan Principal is reserved for linking loan payments, not invoices or bills.")
        expected_role = "income" if kind == "invoice" else "expense"
        # Resolve the same category as the SQLite foreign key, even for names whose
        # Unicode case folding differs from SQLite's NOCASE collation.
        row = self.db.connection.execute(
            "SELECT id, business_role FROM categories WHERE name=? COLLATE NOCASE AND is_system=0",
            (category,)).fetchone()
        if row is None or row["business_role"] != expected_role:
            raise ValueError(f"Choose a category assigned the {expected_role} business role.")
        return row["id"]

    def aging(self, kind, *, as_of=None):
        """Return open documents grouped into current, 1-30, 31-60, 61-90, and 90+ day buckets."""
        as_of = as_of or date.today()
        return self._group_aging(self.list(kind, as_of=as_of, open_only=True), as_of)

    @staticmethod
    def _group_aging(documents, as_of):
        result = {"current": [], "1-30": [], "31-60": [], "61-90": [], "90+": []}
        for doc in documents:
            if not doc.balance:
                continue
            days = (as_of - doc.due_date).days
            bucket = "current" if days <= 0 else "1-30" if days <= 30 else "31-60" if days <= 60 else "61-90" if days <= 90 else "90+"
            result[bucket].append(doc)
        return result

    def aging_totals(self, documents, as_of):
        """Return bucket balances for an already-fetched document list."""
        grouped = self._group_aging(documents, as_of)
        return {bucket: sum(doc.balance for doc in docs) for bucket, docs in grouped.items()}

    def _row(self, document_id):
        row = self.db.connection.execute("SELECT * FROM documents WHERE id = ?", (document_id,)).fetchone()
        if row is None:
            raise ValueError("Document not found.")
        return row

    @staticmethod
    def _kind(kind):
        if kind not in {"invoice", "bill"}:
            raise ValueError("Document kind must be invoice or bill.")
        return kind
