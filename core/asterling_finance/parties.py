"""Persistent customer and vendor records and document descriptions."""
from datetime import date


class PartiesMixin:
    """Customer/vendor data, balances, statements, and invoice descriptions."""

    @staticmethod
    def _party_kind(kind):
        aliases = {"invoice": "customer", "bill": "vendor"}
        kind = aliases.get(kind, kind)
        if kind not in {"customer", "vendor"}:
            raise ValueError("Party kind must be customer or vendor.")
        return kind

    def ensure_party(self, kind, party):
        kind = self._party_kind(kind)
        name = (party or "").strip()
        if not name:
            raise ValueError("Customer or vendor name is required.")
        with self.db.connection.atomic():
            self.db.connection.execute("INSERT OR IGNORE INTO parties(kind,name) VALUES (?,?)", (kind, name))
        return self.get_party(kind, name)

    def get_party(self, kind, name):
        kind = self._party_kind(kind)
        return self.db.connection.execute("SELECT * FROM parties WHERE kind=? AND name=? COLLATE NOCASE",
            (kind, (name or "").strip())).fetchone()

    def get_party_by_id(self, party_id, kind=None):
        if kind is None:
            return self.db.connection.execute("SELECT * FROM parties WHERE id=?", (party_id,)).fetchone()
        return self.db.connection.execute("SELECT * FROM parties WHERE id=? AND kind=?", (party_id, self._party_kind(kind))).fetchone()

    def list_parties(self, kind):
        kind = self._party_kind(kind)
        return self.db.connection.execute("SELECT * FROM parties WHERE kind=? ORDER BY name COLLATE NOCASE", (kind,)).fetchall()

    def save_party(self, kind, name, *, address1="", address2="", city="", region="", postal_code="",
            country="", terms_days=30, default_account_id=None, default_category=""):
        kind = self._party_kind(kind)
        name = (name or "").strip()
        if not name:
            raise ValueError("Customer or vendor name is required.")
        if type(terms_days) is not int or not 0 <= terms_days <= 36500:
            raise ValueError("Payment terms must be between 0 and 36,500 days.")
        with self.db.connection.atomic():
            if default_account_id is not None:
                account = self.service.get_account(default_account_id)
                expected = "Accounts Receivable" if kind == "customer" else "Accounts Payable"
                if account.is_archived or account.account_type != expected:
                    raise ValueError(f"Choose an active {expected} account.")
            if default_category:
                expected_role = "income" if kind == "customer" else "expense"
                role = self.db.connection.execute(
                    "SELECT business_role, name FROM categories WHERE name=? COLLATE NOCASE",
                    (default_category.strip(),)).fetchone()
                if not role or role[0] != expected_role:
                    raise ValueError(f"Choose a category assigned the {expected_role} business role.")
                default_category = role["name"]
            self.ensure_party(kind, name)
            self.db.connection.execute("""UPDATE parties SET address1=?,address2=?,city=?,region=?,postal_code=?,country=?,
                terms_days=?,default_account_id=?,default_category=? WHERE kind=? AND name=? COLLATE NOCASE""",
                tuple(str(x or "").strip() for x in (address1,address2,city,region,postal_code,country)) +
                (terms_days, default_account_id, default_category, kind, name))
        return self.get_party(kind, name)

    def party_balances(self, kind, party, *, as_of=None, register=None, open_only=False):
        doc_kind = "invoice" if self._party_kind(kind) == "customer" else "bill"
        cutoff = (as_of or date.today()).isoformat()
        args = [cutoff, doc_kind, party, cutoff]
        filters = ""
        if register is not None:
            filters = "AND d.ledger_account_id=?"
            args.append(register)
        having = "HAVING balance != 0" if open_only else ""
        return self.db.connection.execute(f"""
            SELECT d.id, d.document_number, d.issue_date, d.due_date, d.amount, d.ledger_account_id,
                   d.amount - COALESCE(SUM(p.amount), 0) AS balance
            FROM documents d LEFT JOIN document_payments p ON p.document_id=d.id AND p.payment_date<=?
            WHERE d.kind=? AND d.party=? COLLATE NOCASE AND d.issue_date<=? {filters}
            GROUP BY d.id {having} ORDER BY d.due_date, d.id""", args).fetchall()

    def party_history(self, kind, party, *, start=None, end=None):
        kind = self._party_kind(kind)
        sql = """SELECT p.payment_date,p.activity,p.amount,p.memo,p.document_id,d.document_number,p.reason
            FROM document_payments p LEFT JOIN documents d ON d.id=p.document_id
            WHERE p.kind=? AND p.party=?"""
        args = ["invoice" if kind == "customer" else "bill", party]
        if start:
            sql += " AND payment_date>=?"
            args.append(start.isoformat())
        if end:
            sql += " AND payment_date<=?"
            args.append(end.isoformat())
        return self.db.connection.execute(sql + " ORDER BY payment_date,p.id", args).fetchall()

    def set_description(self, document_id, description):
        value = (description or "").strip()
        with self.db.connection.atomic():
            self.db.connection.execute("INSERT INTO document_descriptions(document_id,description) VALUES (?,?) "
                "ON CONFLICT(document_id) DO UPDATE SET description=excluded.description", (document_id, value))

    def description(self, document_id):
        row = self.db.connection.execute("SELECT description FROM document_descriptions WHERE document_id=?", (document_id,)).fetchone()
        return row[0] if row else ""
