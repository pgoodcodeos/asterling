"""Small business invoice and bill subledger backed by ordinary ledger postings."""
from dataclasses import dataclass
from datetime import date

from .models import CASH_ACCOUNT_TYPES, TransactionSplit, ReportResult, cents_to_dollars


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


class DocumentLedger:
    def __init__(self, service):
        self.service = service
        self.db = service.db

    def create(self, kind, document_number, party, issue_date, due_date, amount, ledger_account_id, category,
        memo="", *, sales_tax=0, tax_account_id=None):
        with self.db.connection.atomic():
            kind = self._kind(kind)
            number, party, category = document_number.strip(), party.strip(), category.strip()
            if not number or not party or not category:
                raise ValueError("Document number, customer or vendor, and category are required.")
            if due_date < issue_date:
                raise ValueError("Due date must be on or after the issue date.")
            self._validate_business_category(kind, category)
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
            signed_amount = amount if kind == "invoice" else -amount
            transaction_id = self._post(ledger_account_id, issue_date, party, signed_amount, category, memo,
                sales_tax, tax_account_id)
            cursor = self.db.connection.execute(
                """INSERT INTO documents
                   (kind, document_number, party, issue_date, due_date, amount, ledger_account_id, category,
                    transaction_id, memo, sales_tax, tax_account_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (kind, number, party, issue_date.isoformat(), due_date.isoformat(), amount, ledger_account_id,
                    category, transaction_id, memo.strip(), sales_tax, tax_account_id))
        return int(cursor.lastrowid)

    def _post(self, account, when, party, amount, category, memo, tax, tax_account):
        # Bank classification rules must never overwrite the document's category or party.
        tx = self.db.connection.execute("""INSERT INTO transactions
            (account_id, transaction_date, payee_id, amount, category_id, memo) VALUES (?,?,?,?,?,?)""",
            (account, when.isoformat(), self.service._payee_id(party), amount,
                self.service._category_id(category), memo.strip())).lastrowid
        if tax:
            self.service.set_transaction_splits(tx, (TransactionSplit(category, amount - tax),
                TransactionSplit("Transfer", tax, tax_account)))
        return tx

    def credit(self, document_id, credit_date, amount, memo="", *, sales_tax=0):
        with self.db.connection.atomic():
            doc = self._row(document_id)
            self._validate_document_date(doc, credit_date)
            if type(amount) is not int or amount <= 0 or amount > self._remaining(doc):
                raise ValueError("Credit must be greater than zero and cannot exceed the open balance.")
            signed = -amount if doc["kind"] == "invoice" else amount
            original = self.db.connection.execute("SELECT category_id FROM transactions WHERE id = ?",
                (doc["transaction_id"],)).fetchone()
            if original is None:
                raise ValueError("The original document posting is missing.")
            category_id = original["category_id"]
            category = self.db.connection.execute("SELECT name FROM categories WHERE id = ?", (category_id,)).fetchone()[0]
            credited, credited_tax = self.db.connection.execute("""SELECT COALESCE(SUM(amount),0),
                COALESCE(SUM(sales_tax),0) FROM document_payments WHERE document_id=? AND activity='credit'""",
                (document_id,)).fetchone()
            if (type(sales_tax) is not int or not 0 <= sales_tax <= amount
                    or credited_tax + sales_tax > doc["sales_tax"]
                    or credited + amount - credited_tax - sales_tax > doc["amount"] - doc["sales_tax"]):
                raise ValueError("Enter the tax included in this credit without exceeding the original tax or sale.")
            group = None
            if amount == sales_tax:
                # A tax-only credit reduces the receivable and tax payable without touching revenue.
                group = self.service.create_transfer(doc["ledger_account_id"], doc["tax_account_id"],
                    credit_date, amount, memo)
                tx = self.service.transfer_entry_id(group, doc["ledger_account_id"])
            else:
                tx = self._post(doc["ledger_account_id"], credit_date, doc["party"], signed, category, memo,
                    -sales_tax, doc["tax_account_id"])
            cursor = self.db.connection.execute(
                """INSERT INTO document_payments(document_id, payment_date, amount, activity, transaction_id,
                       memo, sales_tax, transfer_group)
                   VALUES (?, ?, ?, 'credit', ?, ?, ?, ?)""",
                (document_id, credit_date.isoformat(), amount, tx, memo.strip(), sales_tax, group))
        return int(cursor.lastrowid)

    def payment(self, document_id, payment_date, amount, cash_account_id, memo=""):
        with self.db.connection.atomic():
            doc = self._row(document_id)
            self._validate_document_date(doc, payment_date)
            if type(amount) is not int or amount <= 0 or amount > self._remaining(doc):
                raise ValueError("Payment must be greater than zero and cannot exceed the open balance.")
            cash = self.service.get_account(cash_account_id)
            if cash.is_archived or cash.business_role or cash.account_type not in CASH_ACCOUNT_TYPES:
                raise ValueError("Choose an active cash or bank account for settlement.")
            if doc["kind"] == "invoice":
                group = self.service.create_transfer(doc["ledger_account_id"], cash_account_id, payment_date, amount, memo)
            else:
                group = self.service.create_transfer(cash_account_id, doc["ledger_account_id"], payment_date, amount, memo)
            cursor = self.db.connection.execute(
                """INSERT INTO document_payments(document_id, payment_date, amount, activity, transfer_group, memo)
                   VALUES (?, ?, ?, 'payment', ?, ?)""",
                (document_id, payment_date.isoformat(), amount, group, memo.strip()))
        return int(cursor.lastrowid)

    def apply_existing(self, document_id, transaction_id, amount, memo=""):
        with self.db.connection.atomic():
            doc = self._row(document_id)
            tx = self.service.get_transaction(transaction_id)
            self._validate_document_date(doc, tx.date)
            if type(amount) is not int or amount <= 0 or amount > self._remaining(doc):
                raise ValueError("Applied amount must be greater than zero and cannot exceed the open balance.")
            account = self.service.get_account(tx.account_id)
            if tx.state != "posted" or account.is_archived or account.business_role or account.account_type not in CASH_ACCOUNT_TYPES:
                raise ValueError("Choose a transaction from a cash or bank account.")
            if amount != abs(tx.amount):
                raise ValueError("Applying an existing entry must use its full transaction amount.")
            if (doc["kind"] == "invoice" and tx.amount <= 0) or (doc["kind"] == "bill" and tx.amount >= 0):
                raise ValueError("Choose a deposit for an invoice or a withdrawal for a bill.")
            counterpart = self.service._unlinked_transfer_counterpart(tx.account_id, doc["ledger_account_id"],
                tx.date, -tx.amount)
            if counterpart and counterpart["id"] != transaction_id:
                raise ValueError("Another bank transaction could match this payment. Review it before applying this entry.")
            group = self.service.convert_transaction_to_transfer(transaction_id, doc["ledger_account_id"], tx.date,
                tx.amount, memo or tx.memo, labels=tx.labels)
            cursor = self.db.connection.execute(
                """INSERT INTO document_payments(document_id, payment_date, amount, activity, transfer_group, memo)
                   VALUES (?, ?, ?, 'payment', ?, ?)""",
                (document_id, tx.date.isoformat(), amount, group, memo.strip()))
        return int(cursor.lastrowid)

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

    def _balances(self, as_of, predicate, args):
        rows = self.db.connection.execute(f"""
            SELECT d.*, d.amount - COALESCE(SUM(p.amount), 0) AS remaining
            FROM documents d LEFT JOIN document_payments p ON p.document_id = d.id AND p.payment_date <= ?
            WHERE {predicate} GROUP BY d.id ORDER BY d.due_date, d.id""", (as_of.isoformat(), *args))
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

    def list(self, kind=None, *, as_of=None):
        as_of = as_of or date.today()
        predicate = "d.issue_date <= ?"
        params = [as_of.isoformat()]
        if kind is not None:
            predicate += " AND d.kind = ?"
            params.append(self._kind(kind))
        return list(self._balances(as_of, predicate, params))

    def history(self, document_id, *, as_of=None):
        as_of = as_of or date.today()
        return self.db.connection.execute(
            """SELECT payment_date, amount, activity, memo FROM document_payments
               WHERE document_id = ? AND payment_date <= ? ORDER BY payment_date, id""",
            (document_id, as_of.isoformat())).fetchall()

    def _remaining(self, row):
        paid = self.db.connection.execute("SELECT COALESCE(SUM(amount), 0) FROM document_payments WHERE document_id = ?",
            (row["id"],)).fetchone()[0]
        return max(0, row["amount"] - paid)

    @staticmethod
    def _validate_document_date(row, entry_date):
        if entry_date < date.fromisoformat(row["issue_date"]):
            raise ValueError("Payment or credit date cannot be before the document issue date.")

    def _validate_business_category(self, kind, category):
        self.service.business.require_configured()
        if category.casefold() == "loan principal":
            raise ValueError("Loan Principal is reserved for linking loan payments, not invoices or bills.")
        expected_role = "income" if kind == "invoice" else "expense"
        # Resolve the same category as the SQLite foreign key, even for names whose
        # Unicode case folding differs from SQLite's NOCASE collation.
        row = self.db.connection.execute(
            "SELECT business_role FROM categories WHERE name=? COLLATE NOCASE AND is_system=0",
            (category,)).fetchone()
        role = row[0] if row else None
        if role != expected_role:
            raise ValueError(f"Choose a category assigned the {expected_role} business role.")

    def aging(self, kind, *, as_of=None):
        """Return open documents grouped into current, 1-30, 31-60, 61-90, and 90+ day buckets."""
        as_of = as_of or date.today()
        return self._group_aging(self.list(kind, as_of=as_of), as_of)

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
