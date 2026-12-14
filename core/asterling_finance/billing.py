"""Itemized documents, reusable tax tables, and unposted drafts."""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from functools import cache, lru_cache

from .models import ASSET_ACCOUNT_TYPES, TransactionSplit


BILL_ASSET_ACCOUNT_TYPES = (*ASSET_ACCOUNT_TYPES, "Current Asset")
MAX_AMOUNT = 2**63 - 1
LINE_COLUMNS = """position, description, quantity, unit_rate, discount, subtotal, tax, total,
    category_id, category, asset_account_id, tax_table_id, tax_name, tax_rate, tax_account_id"""
LINE_VALUES = """:position, :description, :quantity, :unit_rate, :discount, :subtotal, :tax, :total,
    :category_id, :category, :asset_account_id, :tax_table_id, :tax_name, :tax_rate, :tax_account_id"""


@dataclass(frozen=True)
class BillingLine:
    """One invoice or bill line. Unit rate and discount are in cents."""

    description: str
    quantity: str | Decimal | int
    unit_rate: int
    category: str | None = None
    discount: int = 0
    asset_account_id: int | None = None
    tax_table_id: int | None = None


def _decimal(value, maximum, label, *, allow_zero=False):
    try:
        number = Decimal(str(value).strip())
        if (not number.is_finite() or not 0 <= number <= maximum or (not number and not allow_zero)
                or number.as_tuple().exponent < -18):
            raise InvalidOperation
    except InvalidOperation as exc:
        qualifier = "nonnegative" if allow_zero else "positive"
        raise ValueError(f"Enter a {qualifier} {label} up to {maximum}, with at most 18 decimal places.") from exc
    return number


def _rounded_cents(value):
    return int(value.to_integral_value(rounding=ROUND_HALF_UP))


class _LineBuilder:
    """Resolve each category, account and tax table once per document edit."""

    def __init__(self, ledger, kind):
        self.kind = kind
        self.account = lru_cache(maxsize=None, typed=True)(ledger._billing_account)
        self.category_id = cache(ledger._business_category_id)
        self.tax_table = cache(ledger.tax_table)

    def prepare_all(self, lines):
        return [self.prepare(position, line) for position, line in enumerate(lines)]

    def prepare(self, position, line, previous=None):
        kind = self.kind
        if isinstance(line, BillingLine):
            line = vars(line)
        description = line["description"].strip()
        if not description:
            raise ValueError("Enter an item description.")
        quantity = _decimal(line.get("quantity", "1"), MAX_AMOUNT, "quantity")
        unit_rate, discount = line["unit_rate"], line.get("discount", 0)
        if type(unit_rate) is not int or not 0 <= unit_rate <= MAX_AMOUNT:
            raise ValueError("Enter a nonnegative unit rate in cents.")
        with localcontext() as context:
            context.prec = 60
            gross = _rounded_cents(quantity * unit_rate)
        if type(discount) is not int or not 0 <= discount <= min(gross, MAX_AMOUNT):
            raise ValueError("The line discount cannot exceed the item price.")
        subtotal = gross - discount
        category = (line.get("category") or "").strip()
        asset, category_id = line.get("asset_account_id"), None
        if asset is not None:
            if kind != "bill" or category:
                raise ValueError("Choose either an expense category or an asset account for a bill line.")
            self.account(asset, BILL_ASSET_ACCOUNT_TYPES)
        else:
            category_id = self.category_id(kind, category)
        table_id, tax, tax_name, tax_rate, tax_account = line.get("tax_table_id"), 0, None, None, None
        if table_id is not None:
            if kind != "invoice":
                raise ValueError("Sales tax tables apply to invoice lines.")
            if previous is not None and previous["tax_table_id"] == table_id:
                tax_name, tax_rate, tax_account = previous["tax_name"], previous["tax_rate"], previous["tax_account_id"]
            else:
                table = self.tax_table(table_id)
                if table["is_archived"]:
                    raise ValueError("Choose an active sales tax table.")
                tax_name, tax_rate, tax_account = table["name"], table["rate"], table["account_id"]
            self.account(tax_account, ("Sales Tax Payable",))
            with localcontext() as context:
                context.prec = 60
                tax = _rounded_cents(Decimal(tax_rate) * subtotal / 100)
        if subtotal + tax > MAX_AMOUNT:
            raise ValueError("Item total is outside the supported range.")
        return {"position": position, "description": description, "quantity": format(quantity, "f"),
            "unit_rate": unit_rate, "discount": discount, "subtotal": subtotal, "tax": tax, "total": subtotal + tax,
            "category_id": category_id, "category": category or None, "asset_account_id": asset,
            "tax_table_id": table_id, "tax_name": tax_name, "tax_rate": tax_rate, "tax_account_id": tax_account}


class BillingMixin:
    def lines(self, document_id):
        """Return immutable billing lines in display order, or none for a non-itemized document."""
        return self.db.connection.execute(
            "SELECT * FROM document_lines WHERE document_id = ? ORDER BY position", (document_id,)
        ).fetchall()

    def tax_tables(self, *, include_archived=False):
        return self.db.connection.execute(
            """SELECT * FROM sales_tax_tables WHERE ? OR is_archived = 0 ORDER BY name""",
            (int(include_archived),),
        ).fetchall()

    def tax_table(self, table_id):
        row = self.db.connection.execute("SELECT * FROM sales_tax_tables WHERE id = ?", (table_id,)).fetchone()
        if row is None:
            raise ValueError("Sales tax table not found.")
        return row

    def save_tax_table(self, name, rate, account_id, *, table_id=None):
        connection = self.db.connection
        with connection.atomic():
            self.service.business.require_configured()
            name = name.strip()
            if not name:
                raise ValueError("Enter a sales tax table name.")
            rate = format(_decimal(rate, 100, "tax rate", allow_zero=True), "f")
            self._billing_account(account_id, ("Sales Tax Payable",))
            if connection.execute(
                "SELECT 1 FROM sales_tax_tables WHERE name = ? AND id IS NOT ?", (name, table_id)
            ).fetchone():
                raise ValueError("This sales tax table name is already in use.")
            if table_id is None:
                return int(connection.execute(
                    "INSERT INTO sales_tax_tables(name, rate, account_id) VALUES (?, ?, ?)", (name, rate, account_id)
                ).lastrowid)
            self.tax_table(table_id)
            connection.execute("UPDATE sales_tax_tables SET name = ?, rate = ?, account_id = ? WHERE id = ?",
                (name, rate, account_id, table_id))
            return table_id

    def archive_tax_table(self, table_id, archived=True):
        connection = self.db.connection
        with connection.atomic():
            row = self.tax_table(table_id)
            if not archived:
                self._billing_account(row["account_id"], ("Sales Tax Payable",))
            connection.execute("UPDATE sales_tax_tables SET is_archived = ? WHERE id = ?", (int(archived), table_id))

    def create_itemized(self, kind, document_number, party, issue_date, due_date, ledger_account_id,
        lines, memo="", *, party_id=None):
        with self.db.connection.atomic():
            header = self._billing_header(kind, document_number, party, issue_date, due_date, ledger_account_id,
                memo, party_id)
            prepared = _LineBuilder(self, kind).prepare_all(lines)
            return self._post_itemized_document(header, prepared)

    def create_draft(self, kind, document_number, party, issue_date, due_date, ledger_account_id,
        lines=(), memo="", *, party_id=None):
        connection = self.db.connection
        with connection.atomic():
            header = self._billing_header(kind, document_number, party, issue_date, due_date, ledger_account_id,
                memo, party_id)
            draft_id = int(connection.execute(
                """INSERT INTO billing_drafts
                   (kind, document_number, party, issue_date, due_date, ledger_account_id, memo)
                   VALUES (:kind, :document_number, :party, :issue_date, :due_date, :ledger_account_id, :memo)""",
                header,
            ).lastrowid)
            prepared_lines = _LineBuilder(self, kind).prepare_all(lines)
            total = sum(line["total"] for line in prepared_lines)
            if total > MAX_AMOUNT:
                raise ValueError("Document total is outside the supported range.")
            connection.executemany(
                f"INSERT INTO billing_draft_lines(draft_id, {LINE_COLUMNS}) VALUES (:draft_id, {LINE_VALUES})",
                ({**line, "draft_id": draft_id} for line in prepared_lines),
            )
            return draft_id

    def drafts(self, kind=None):
        if kind is not None:
            self._kind(kind)
        return self.db.connection.execute(
            """SELECT d.*, COALESCE(SUM(l.total), 0) AS amount
               FROM billing_drafts d LEFT JOIN billing_draft_lines l ON l.draft_id = d.id
               WHERE ? IS NULL OR d.kind = ? GROUP BY d.id ORDER BY d.issue_date DESC, d.id DESC""",
            (kind, kind),
        ).fetchall()

    def draft(self, draft_id):
        row = self.db.connection.execute("SELECT * FROM billing_drafts WHERE id = ?", (draft_id,)).fetchone()
        if row is None:
            raise ValueError("Draft not found.")
        return row

    def draft_lines(self, draft_id):
        self.draft(draft_id)
        return self.db.connection.execute(
            "SELECT * FROM billing_draft_lines WHERE draft_id = ? ORDER BY position", (draft_id,)
        ).fetchall()

    def update_draft(self, draft_id, document_number, party, issue_date, due_date, ledger_account_id,
        memo="", *, party_id=None):
        connection = self.db.connection
        with connection.atomic():
            draft = self.draft(draft_id)
            header = self._billing_header(draft["kind"], document_number, party, issue_date, due_date,
                ledger_account_id, memo, party_id)
            connection.execute(
                """UPDATE billing_drafts SET document_number = :document_number, party = :party,
                   issue_date = :issue_date, due_date = :due_date, ledger_account_id = :ledger_account_id,
                   memo = :memo WHERE id = :id""",
                {**header, "id": draft_id},
            )

    def save_draft_line(self, draft_id, line, *, position=None):
        connection = self.db.connection
        with connection.atomic():
            draft = self.draft(draft_id)
            previous = None
            if position is None:
                position = connection.execute(
                    "SELECT COALESCE(MAX(position), -1) + 1 FROM billing_draft_lines WHERE draft_id = ?", (draft_id,)
                ).fetchone()[0]
            else:
                previous = self.draft_line(draft_id, position)
            prepared = _LineBuilder(self, draft["kind"]).prepare(position, line, previous)
            self._save_draft_line(draft_id, prepared)
            return position

    def draft_line(self, draft_id, position):
        row = self.db.connection.execute(
            "SELECT * FROM billing_draft_lines WHERE draft_id = ? AND position = ?", (draft_id, position)
        ).fetchone()
        if row is None:
            raise ValueError("Draft line not found.")
        return row

    def _save_draft_line(self, draft_id, line):
        previous_total = self.db.connection.execute(
            """SELECT COALESCE(SUM(total), 0) FROM billing_draft_lines WHERE draft_id = ? AND position != ?""",
            (draft_id, line["position"]),
        ).fetchone()[0]
        if previous_total + line["total"] > MAX_AMOUNT:
            raise ValueError("Document total is outside the supported range.")
        self.db.connection.execute(
            f"INSERT OR REPLACE INTO billing_draft_lines(draft_id, {LINE_COLUMNS}) VALUES (:draft_id, {LINE_VALUES})",
            {**line, "draft_id": draft_id},
        )

    def remove_draft_line(self, draft_id, position):
        connection = self.db.connection
        with connection.atomic():
            self.draft_line(draft_id, position)
            connection.execute("DELETE FROM billing_draft_lines WHERE draft_id = ? AND position = ?",
                (draft_id, position))

    def discard_draft(self, draft_id):
        connection = self.db.connection
        with connection.atomic():
            self.draft(draft_id)
            connection.execute("DELETE FROM billing_drafts WHERE id = ?", (draft_id,))

    def post_draft(self, draft_id):
        connection = self.db.connection
        with connection.atomic():
            draft = self.draft(draft_id)
            header = self._billing_header(draft["kind"], draft["document_number"], draft["party"],
                date.fromisoformat(draft["issue_date"]), date.fromisoformat(draft["due_date"]),
                draft["ledger_account_id"], draft["memo"], None)
            posted_id = self._post_itemized_document(header, self.draft_lines(draft_id))
            self.discard_draft(draft_id)
            return posted_id

    def _billing_header(self, kind, number, party, issue_date, due_date, account_id, memo, party_id):
        self.service.business.require_configured()
        self._kind(kind)
        number, party = number.strip(), party.strip()
        if party_id is not None:
            party_kind = "customer" if kind == "invoice" else "vendor"
            row = self.db.connection.execute("SELECT name FROM parties WHERE id = ? AND kind = ?",
                (party_id, party_kind)).fetchone()
            if row is None:
                raise ValueError(f"Choose an existing {party_kind}.")
            party = row["name"]
        if not number or not party:
            raise ValueError("Document number and customer or vendor are required.")
        if due_date < issue_date:
            raise ValueError("Due date must be on or after the issue date.")
        expected = "Accounts Receivable" if kind == "invoice" else "Accounts Payable"
        self._billing_account(account_id, (expected,))
        return {"kind": kind, "document_number": number, "party": party, "issue_date": issue_date.isoformat(),
            "due_date": due_date.isoformat(), "ledger_account_id": account_id, "memo": memo.strip()}

    def _billing_account(self, account_id, account_types):
        if type(account_id) is not int:
            raise ValueError("Choose an account.")
        account = self.service.get_account(account_id)
        if account.account_type not in account_types or account.is_archived or account.business_role:
            title = ", ".join(account_types)
            raise ValueError(f"Choose an active account of type {title}.")
        return account

    def _category_for_line(self, line):
        return self.db.connection.execute(
            "SELECT name FROM categories WHERE id = ?", (line["category_id"],)
        ).fetchone()["name"]

    def _post_itemized_document(self, header, lines):
        connection = self.db.connection
        kind = header["kind"]
        if not lines:
            raise ValueError("Add at least one line before posting this document.")
        amount = sum(line["total"] for line in lines)
        if not amount:
            raise ValueError("Document total must be greater than zero.")
        if amount > MAX_AMOUNT:
            raise ValueError("Document total is outside the supported range.")
        if connection.execute(
            """SELECT 1 FROM documents WHERE kind = ? AND document_number = ? COLLATE NOCASE
               AND (kind = 'invoice' OR party = ? COLLATE NOCASE)""",
            (kind, header["document_number"], header["party"]),
        ).fetchone():
            raise ValueError("This document number is already in use.")
        self.ensure_party(kind, header["party"])

        direction = 1 if kind == "invoice" else -1
        allocations, asset_positions = [], {}
        # A saved draft may outlive a category or account change. Revalidate
        # the current destinations at posting, once per distinct destination.
        billing_account = cache(self._billing_account)
        category_cache = {}
        tax_amount, tax_account, category = 0, None, None
        for line in lines:
            if line["asset_account_id"] is None:
                category_id = line["category_id"]
                if category_id not in category_cache:
                    name = self._category_for_line(line)
                    self._business_category_id(kind, name)
                    category_cache[category_id] = name
                name = category_cache[category_id]
                category = category or name
                if line["subtotal"]:
                    allocations.append(TransactionSplit(name, direction * line["subtotal"]))
            else:
                asset = billing_account(line["asset_account_id"], BILL_ASSET_ACCOUNT_TYPES)
                if line["subtotal"]:
                    asset_positions[line["position"]] = (len(allocations), asset.account_type)
                    allocations.append(TransactionSplit("Transfer", direction * line["subtotal"], asset.id))
            if line["tax_table_id"] is not None:
                billing_account(line["tax_account_id"], ("Sales Tax Payable",))
            if line["tax"]:
                tax_account = tax_account or line["tax_account_id"]
                tax_amount += line["tax"]
                allocations.append(TransactionSplit("Transfer", line["tax"], line["tax_account_id"]))
        transaction_id, counterparts = self._post_itemized_allocations(header["ledger_account_id"],
            date.fromisoformat(header["issue_date"]), header["party"], header["memo"], allocations)

        # Insert the lines before their header so the header seals them against changes.
        document_id = connection.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM documents").fetchone()[0]
        for line in lines:
            asset_transaction = None
            destination = asset_positions.get(line["position"])
            if destination:
                offset, asset_type = destination
                asset_transaction = counterparts[offset]
                if asset_type in ASSET_ACCOUNT_TYPES:
                    connection.execute(
                        """INSERT INTO asset_transactions(transaction_id, activity, original_cost)
                           VALUES (?, 'purchase', ?)""", (asset_transaction, line["subtotal"])
                    )
            connection.execute(
                f"""INSERT INTO document_lines(document_id, {LINE_COLUMNS}, asset_transaction_id)
                    VALUES (:document_id, {LINE_VALUES}, :asset_transaction_id)""",
                {**dict(line), "document_id": document_id, "asset_transaction_id": asset_transaction},
            )
        connection.execute(
            """INSERT INTO documents(id, kind, document_number, party, issue_date, due_date, amount,
                   ledger_account_id, category, transaction_id, memo, sales_tax, tax_account_id)
               VALUES (:id, :kind, :document_number, :party, :issue_date, :due_date, :amount, :ledger_account_id,
                   :category, :transaction_id, :memo, :sales_tax, :tax_account_id)""",
            {**header, "id": document_id, "amount": amount, "category": category or "Asset purchases",
                "transaction_id": transaction_id, "sales_tax": tax_amount, "tax_account_id": tax_account},
        )
        return document_id

    def _post_itemized_allocations(self, account, when, party, memo, allocations):
        """Post signed category/account allocations and identify each transfer counterpart."""
        if len(allocations) == 1:
            line = allocations[0]
            if line.account_id is None:
                return self._post(account, when, party, line.amount, line.category, memo, 0, None), (None,)
            group = self.service.create_transfer_from_entry(account, line.account_id, when, line.amount, memo)
            source = self.service.transfer_entry_id(group, account)
            counterpart = self.service.transfer_entry_id(group, line.account_id)
            self.db.connection.execute("UPDATE transactions SET payee_id = ? WHERE id IN (?, ?)",
                (self.service._account_payee_id(party), source, counterpart))
            return source, (counterpart,)

        category = next((line.category for line in allocations if line.account_id is None), None)
        if category is None:
            category = next((name for _, name, role in self.service.business.category_roles() if role == "expense"),
                None) or self.service.assets._available_category("Bill Allocations")
        transaction_id = self._post(account, when, party, sum(line.amount for line in allocations),
            category, memo, 0, None)
        self.service.set_transaction_splits(transaction_id, allocations)
        counterparts = tuple(line.counterpart_id for line in self.service.transaction_splits(transaction_id))
        payee = self.service._account_payee_id(party)
        self.db.connection.execute(
            """UPDATE transactions SET payee_id = ? WHERE id IN
               (SELECT counterpart_id FROM split_transfer_links WHERE transaction_id = ?)""",
            (payee, transaction_id),
        )
        return transaction_id, counterparts

    def _record_asset_credit(self, transaction_id):
        connection = self.db.connection
        account_id, day, account_type = connection.execute(
            """SELECT t.account_id, t.transaction_date, a.account_type
               FROM transactions t JOIN accounts a ON a.id = t.account_id WHERE t.id = ?""", (transaction_id,)
        ).fetchone()
        if account_type in ASSET_ACCOUNT_TYPES:
            connection.execute(
                "INSERT INTO asset_transactions(transaction_id, activity) VALUES (?, 'purchase')", (transaction_id,)
            )
            self.service.assets.check_book_values([account_id])
            return

        balance = self.service._balance_through(account_id, day, transaction_id, posted_only=True)
        if balance < 0:
            raise ValueError("The prepaid asset balance is too low for this credit.")
        for row in connection.execute(
            """SELECT t.amount, EXISTS (
                   SELECT 1 FROM document_payments p WHERE p.transfer_group = t.transfer_group AND p.activity = 'credit'
               ) AS is_credit
               FROM transactions t
               WHERE t.account_id = ? AND t.transaction_state = 'posted' AND (t.transaction_date, t.id) > (?, ?)
               ORDER BY t.transaction_date, t.id""",
            (account_id, day, transaction_id),
        ):
            balance += row["amount"]
            if row["is_credit"] and balance < 0:
                raise ValueError("The prepaid asset balance would be too low for a later credit.")
