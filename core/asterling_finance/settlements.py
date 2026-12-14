"""Immutable settlement events. Positive amounts reduce the party's balance due."""
from datetime import date

from .models import CASH_ACCOUNT_TYPES, cents_to_dollars


def settlement_accounts(kind):
    return (*CASH_ACCOUNT_TYPES, "Credit Card") if kind == "bill" else CASH_ACCOUNT_TYPES


# Parties and payees are keyed using SQLite NOCASE, which folds ASCII only.
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def party_key(name):
    return name.strip().translate(_ASCII_LOWER)


def _positive(amount):
    if type(amount) is not int or not 0 < amount < 2**63:
        raise ValueError("Enter a positive payment amount.")


# Unapplied funds arise either directly from a bank entry or by releasing an allocation.
_POOL_EVENT = "(document_id IS NULL OR activity IN ('allocate','unapply'))"
_POOL_CHANGE = "CASE WHEN document_id IS NULL THEN amount ELSE -amount END"


def _funded_lots(predicate, *, historical=False):
    # Reserve scheduled uses when posting, while reports only reflect events
    # through the requested date. Each source can combine several receipts.
    cutoff = "JOIN document_payments e ON e.id=used.event_id AND e.payment_date<=:end" if historical else ""
    return f"""WITH lots AS (
        SELECT p.id, p.party, p.kind, p.payment_date, p.ledger_account_id,
            CASE WHEN p.activity IN ('payment','allocate') THEN p.document_id END AS document_id,
            COALESCE(f.receipt_id,p.id) AS receipt_id, SUM(COALESCE(f.amount,p.amount)) AS funded
        FROM document_payments p LEFT JOIN payment_funding f ON f.event_id=p.id
        WHERE ({predicate}) AND (p.activity='payment' OR f.receipt_id IS NOT NULL)
        GROUP BY p.id, f.receipt_id)
        SELECT lots.*, funded - COALESCE((SELECT SUM(used.amount) FROM payment_funding used {cutoff}
            WHERE used.source_id=lots.id AND used.receipt_id=lots.receipt_id),0) AS available FROM lots"""


def _available(db, predicate, params):
    return db.execute(f"""SELECT held.*,
            (SELECT document_number FROM documents WHERE id=held.document_id) AS document_number
        FROM ({_funded_lots(predicate)}) held WHERE available>0
        ORDER BY payment_date DESC,id DESC,receipt_id DESC""", params).fetchall()


def _fund(db, event, *, source=None, receipt=None, migrating=False):
    """Associate a use of funds with the latest available sources, in exact cents."""
    activity = event["activity"]
    if activity in {"payment", "credit", "writeoff"}:
        return
    on_document = activity == "unapply" or (activity == "reversal" and event["document_id"] is not None)
    if source is not None:
        lots = _available(db, "p.id=?", (source,))
    else:
        if on_document:
            location = "p.document_id=? AND p.activity IN ('payment','allocate')"
            args = (event["document_id"],)
        else:
            location = """p.kind=? AND p.party=? AND p.ledger_account_id=? AND
                ((p.activity='payment' AND p.document_id IS NULL) OR p.activity IN ('unapply','move_in'))"""
            args = (event["kind"], event["party"], event["ledger_account_id"])
        lots = _available(db, location + " AND (p.payment_date,p.id)<(?,?)",
            (*args, event["payment_date"], event["id"]))
    remaining = abs(event["amount"])
    if migrating and event["reverses"]:
        # Older books could reverse a payment against another receipt. Preserve
        # the actual posted document and show that discrepancy in review.
        lots.sort(key=lambda lot: lot["receipt_id"] != event["reverses"])
    for lot in lots:
        if receipt is not None and lot["receipt_id"] != receipt:
            continue
        used = min(remaining, lot["available"])
        db.execute("INSERT INTO payment_funding(event_id,source_id,receipt_id,amount) VALUES(?,?,?,?)",
            (event["id"], lot["id"], lot["receipt_id"], used))
        remaining -= used
        if not remaining:
            return
    if on_document:
        raise ValueError("Cannot release more than was paid on the document by this date.")
    raise ValueError("Insufficient unapplied funds on this date or a later date.")


def backfill_funding(db):
    outgoing = None
    for row in db.execute("""SELECT * FROM document_payments WHERE activity NOT IN ('payment','credit','writeoff')
            ORDER BY payment_date,id"""):
        source = outgoing if row["activity"] == "move_in" else None
        _fund(db, row, source=source, migrating=True)
        outgoing = row["id"] if row["activity"] == "move_out" else None


class SettlementMixin:
    def _event(self, owner, when, amount, activity, memo, *, document_id=None, group=None, tx=None,
               tax=0, reason="", line_position=None, reverses=None, payee="", source=None):
        db = self.db.connection
        key = db.execute("""INSERT INTO document_payments
            (kind,party,ledger_account_id,document_id,payment_date,amount,activity,memo,transfer_group,
             transaction_id,sales_tax,reason,line_position,reverses,bank_payee)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (owner["kind"], owner["party"], owner["ledger_account_id"], document_id, when.isoformat(),
             amount, activity, memo.strip(), group, tx, tax, reason, line_position, reverses, payee)).lastrowid

        if activity not in {"payment", "credit", "writeoff"}:
            event = db.execute("SELECT * FROM document_payments WHERE id=?", (key,)).fetchone()
            _fund(db, event, source=source, receipt=reverses)
        return key

    def _check_balance(self, doc):
        # A backdated event must keep every historical and scheduled balance valid.
        invalid = self.db.connection.execute("""WITH running AS (
            SELECT SUM(amount) OVER w AS settled,
                   SUM(CASE WHEN activity IN ('credit','writeoff') THEN 0 ELSE amount END) OVER w AS paid
            FROM document_payments WHERE document_id=?
            WINDOW w AS (ORDER BY payment_date,id ROWS UNBOUNDED PRECEDING))
            SELECT 1 FROM running WHERE settled>? OR paid<0 LIMIT 1""", (doc["id"], doc["amount"])).fetchone()
        if invalid:
            raise ValueError("Payment exceeds the open balance or would undo more than was paid on this date.")

    def _check_pool(self, owner):
        if self.db.connection.execute(f"""SELECT 1 FROM (
            SELECT SUM({_POOL_CHANGE}) OVER (ORDER BY payment_date,id ROWS UNBOUNDED PRECEDING) AS available
            FROM document_payments WHERE kind=? AND party=? AND ledger_account_id=? AND {_POOL_EVENT})
            WHERE available<0 LIMIT 1""", (owner["kind"], owner["party"], owner["ledger_account_id"])).fetchone():
            raise ValueError("Insufficient unapplied funds on this date or a later date.")

    def unapplied(self, as_of=None):
        return self.db.connection.execute(f"""SELECT kind,party,ledger_account_id,SUM({_POOL_CHANGE}) AS balance
            FROM document_payments WHERE payment_date<=? AND {_POOL_EVENT}
            GROUP BY kind,party,ledger_account_id HAVING balance!=0 ORDER BY kind,party,ledger_account_id""",
            ((as_of or date.today()).isoformat(),)).fetchall()

    def party_unapplied(self, kind, party, *, as_of=None):
        doc_kind = "invoice" if self._party_kind(kind) == "customer" else "bill"
        as_of = (as_of or date.today()).isoformat()
        row = self.db.connection.execute(f"""SELECT COALESCE(SUM({_POOL_CHANGE}),0) FROM document_payments
            WHERE kind=? AND party=? COLLATE NOCASE AND payment_date<=? AND {_POOL_EVENT}""",
            (doc_kind, party, as_of)).fetchone()
        return row[0]

    def _owner(self, kind, party, register):
        kind = self._kind(kind)
        self.service.business.require_configured()
        account = self.service.get_account(register)
        expected = "Accounts Receivable" if kind == "invoice" else "Accounts Payable"
        if account.account_type != expected or account.is_archived:
            raise ValueError(f"Choose an active {expected} account.")
        name = self.ensure_party(kind, party)["name"]
        return dict(kind=kind, party=name, ledger_account_id=register)

    def bank_payments(self):
        """Return one entry per bank movement, including payments split across documents."""
        return self.db.connection.execute("""SELECT MIN(p.id), p.payment_date, p.party, p.kind,
            SUM(p.amount), CASE WHEN EXISTS (SELECT 1 FROM document_payments reversal WHERE reversal.reverses=p.id)
                THEN 'Reversed' ELSE 'Posted' END, a.name
            FROM document_payments p JOIN transactions t ON t.transfer_group=p.transfer_group
                AND t.account_id!=p.ledger_account_id JOIN accounts a ON a.id=t.account_id
            WHERE p.activity='payment' GROUP BY p.transfer_group ORDER BY p.payment_date DESC, p.id DESC""").fetchall()

    def bank_candidates(self, kind, since):
        """List eligible bank entries for matching, newest first."""
        accounts = settlement_accounts(self._kind(kind))
        placeholders = ", ".join("?" for _ in accounts)
        return self.db.connection.execute(f"""SELECT t.id,t.transaction_date,a.name,p.name,t.amount
            FROM transactions t JOIN accounts a ON t.account_id=a.id JOIN payees p ON p.id=t.payee_id
            WHERE t.transaction_date>=? AND t.transaction_state='posted' AND t.clearance!='reconciled'
              AND t.amount * ?>0 AND t.transfer_group IS NULL AND a.is_archived=0
              AND a.account_type IN ({placeholders})
              AND a.business_role IS NULL AND NOT EXISTS (SELECT 1 FROM transaction_splits WHERE transaction_id=t.id)
              AND NOT EXISTS (SELECT 1 FROM split_transfer_links WHERE counterpart_id=t.id)
            ORDER BY t.transaction_date DESC, t.id DESC""",
            (since.isoformat(), 1 if kind == "invoice" else -1, *accounts))

    def _bank_transfer(self, owner, when, amount, account_id, memo, *, existing=None, confirm=False, payee=None):
        kind, register = owner["kind"], owner["ledger_account_id"]
        account = self.service.get_account(account_id)
        if account.is_archived or account.business_role or account.account_type not in settlement_accounts(kind):
            raise ValueError("Choose an active cash or bank account, or a credit card for bills.")
        signed = amount if kind == "invoice" else -amount
        payee = payee or owner["party"]
        if existing is not None:
            if existing.state != "posted" or existing.account_id != account_id or existing.date != when:
                raise ValueError("Choose a posted payment from the selected account and date.")
            if existing.amount != signed:
                if existing.amount * signed < 0:
                    raise ValueError("Choose a deposit for an invoice or a withdrawal for a bill.")
                raise ValueError("Applying an existing entry must use its full transaction amount.")
            payee = existing.payee
            if party_key(payee) != party_key(owner["party"]) and confirm is not True:
                raise ValueError("The bank payee differs from the customer or vendor. Confirm the mismatch to continue.")
            if self.service._unlinked_transfer_counterpart(account_id, register, when, -signed):
                raise ValueError("Another transaction could match this payment. Review it first.")
            group = self.service.convert_transaction_to_transfer(existing.id, register, when, signed,
                existing.memo, labels=existing.labels)
        else:
            source, dest = (register, account_id) if signed > 0 else (account_id, register)
            group = self.service.create_transfer(source, dest, when, abs(signed), memo)
        # Retain the original remitter in the bank register, including third-party payments.
        self.db.connection.execute("UPDATE transactions SET payee_id=? WHERE transfer_group=? AND account_id=?",
            (self.service._account_payee_id(payee), group, account_id))
        return group, payee

    def settle(self, kind, party, register, when, amount, account_id, allocations, memo="", *,
               transaction_id=None, confirm_mismatch=False):
        """Record a single bank movement. Unallocated excess stays with this party and register."""
        with self.db.connection.atomic():
            _positive(amount)
            owner = self._owner(kind, party, register)
            remaining = amount
            targets = []
            for key, applied in allocations.items():
                _positive(applied)
                doc = self._row(key)
                self._validate_document_date(doc, when)
                if (doc["kind"] != kind or doc["ledger_account_id"] != register
                        or party_key(doc["party"]) != party_key(owner["party"])):
                    raise ValueError("Select documents for one customer or vendor and register.")
                remaining -= applied
                targets.append((doc, applied))
            if remaining < 0:
                raise ValueError("Allocations exceed the payment amount.")
            existing = self.service.get_transaction(transaction_id) if transaction_id is not None else None
            group, payee = self._bank_transfer(owner, when, amount, account_id, memo,
                existing=existing, confirm=confirm_mismatch)
            ids = []
            for doc, applied in targets:
                ids.append(self._event(owner, when, applied, "payment", memo, document_id=doc["id"],
                    group=group, payee=payee))
                self._check_balance(doc)
            if remaining:
                ids.append(self._event(owner, when, remaining, "payment", memo, group=group, payee=payee))
            return ids[0]

    def payment(self, document_id, payment_date, amount, cash_account_id, memo=""):
        doc = self._row(document_id)
        return self.settle(doc["kind"], doc["party"], doc["ledger_account_id"], payment_date, amount,
            cash_account_id, {document_id: amount}, memo)

    def apply_existing(self, document_id, transaction_id, amount, memo="", *, confirm_mismatch=False):
        doc = self._row(document_id)
        tx = self.service.get_transaction(transaction_id)
        return self.settle(doc["kind"], doc["party"], doc["ledger_account_id"], tx.date, amount,
            tx.account_id, {document_id: amount}, memo, transaction_id=transaction_id,
            confirm_mismatch=confirm_mismatch)

    def _allocate(self, document_id, when, amount, memo, release, *, source=None):
        with self.db.connection.atomic():
            _positive(amount)
            doc = self._row(document_id)
            self._validate_document_date(doc, when)
            key = self._event(doc, when, -amount if release else amount, "unapply" if release else "allocate",
                memo, document_id=document_id, source=source)
            self._check_balance(doc)
            self._check_pool(doc)
            return key

    def unapply(self, document_id, when, amount, memo=""):
        return self._allocate(document_id, when, amount, memo, True)

    def allocate(self, document_id, when, amount, memo=""):
        return self._allocate(document_id, when, amount, memo, False)

    def reassign(self, source, target, when, amount, memo):
        """Correct a misapplication without fabricating bank activity."""
        with self.db.connection.atomic():
            old, new = self._row(source), self._row(target)
            if old["id"] == new["id"] or old["ledger_account_id"] != new["ledger_account_id"] or not memo.strip():
                raise ValueError("Choose another document in this register and explain the correction.")
            released = self.unapply(source, when, amount, memo)
            if party_key(old["party"]) != party_key(new["party"]):
                outgoing = self._event(old, when, -amount, "move_out", memo, source=released)
                released = self._event(new, when, amount, "move_in", memo, source=outgoing)
                self._check_pool(old)
            return self._allocate(target, when, amount, memo, False, source=released)

    def refund(self, kind, party, register, when, amount, account_id, memo=""):
        with self.db.connection.atomic():
            _positive(amount)
            owner = self._owner(kind, party, register)
            group, payee = self._bank_transfer(owner, when, -amount, account_id, memo)
            key = self._event(owner, when, -amount, "refund", memo, group=group, payee=payee)
            self._check_pool(owner)
            return key

    def reversal_plan(self, payment_id):
        """Find where each cent of a bank payment resides after later corrections."""
        db = self.db.connection
        payment = db.execute("""SELECT p.*, t.account_id, SUM(part.amount) AS total
            FROM document_payments p JOIN document_payments part ON part.transfer_group=p.transfer_group
            JOIN transactions t ON p.transfer_group=t.transfer_group AND p.ledger_account_id!=t.account_id
            WHERE p.id=? AND p.activity='payment' GROUP BY p.id""", (payment_id,)).fetchone()
        if not payment or db.execute("SELECT 1 FROM document_payments WHERE reverses=?", (payment_id,)).fetchone():
            raise ValueError("Choose a payment that has not already been reversed.")
        group = payment["transfer_group"]
        # Find affected events through the receipt index. A single allocation
        # can combine several deposits, so also filter its individual shares.
        lots = _available(db, """
            p.id IN (
                WITH receipts AS (SELECT id FROM document_payments WHERE transfer_group=:group)
                SELECT id FROM receipts
                UNION SELECT event_id FROM payment_funding WHERE receipt_id IN receipts
            )
            AND p.activity IN ('payment','allocate','unapply','move_in')
            AND COALESCE(f.receipt_id,p.id) IN (SELECT id FROM document_payments WHERE transfer_group=:group)
            """, {"group": group})
        if sum(lot["available"] for lot in lots) != payment["total"]:
            raise ValueError("Insufficient original funds to reverse this payment. Check refunds and past corrections.")
        advances = {row[0] for row in db.execute("""SELECT id FROM document_payments
            WHERE transfer_group=? AND document_id IS NULL""", (group,))}
        if any(lot["receipt_id"] in advances and lot["document_id"] is not None for lot in lots):
            raise ValueError("Insufficient unapplied funds. Release this payment’s applied advance before reversal.")
        return payment, lots

    def reverse_payment(self, payment_id, when, memo=""):
        """Reverse exactly the selected deposit or withdrawal, never a replacement payment."""
        with self.db.connection.atomic():
            payment, lots = self.reversal_plan(payment_id)
            if when.isoformat() < payment["payment_date"]:
                raise ValueError("A reversal cannot precede the payment.")
            if any(lot["payment_date"] > when.isoformat() for lot in lots):
                raise ValueError("The reversal cannot precede a later application of this payment.")
            group, payee = self._bank_transfer(payment, when, -payment["total"], payment["account_id"], memo,
                payee=payment["bank_payee"])
            for lot in lots:
                self._event(lot, when, -lot["available"], "reversal", memo, document_id=lot["document_id"],
                    group=group, reverses=lot["receipt_id"], payee=payee, source=lot["id"])
                if lot["document_id"] is not None:
                    self._check_balance(self._row(lot["document_id"]))
                else:
                    self._check_pool(lot)
            return group

    def write_off(self, document_id, when, amount, category, memo=""):
        with self.db.connection.atomic():
            _positive(amount)
            doc = self._row(document_id)
            self._validate_document_date(doc, when)
            if doc["kind"] != "invoice":
                raise ValueError("Only a customer receivable can be written off as bad debt.")
            self._business_category_id("bill", category)
            tx = self._post(doc["ledger_account_id"], when, doc["party"], -amount, category, memo, 0, None)
            key = self._event(doc, when, amount, "writeoff", memo, document_id=document_id, tx=tx)
            self._check_balance(doc)
            return key

    def payment_review(self, start, end, documents, advances):
        """Show ambiguous receipts even when statement and control account totals agree."""
        for row in self.db.connection.execute("""SELECT p.party,p.payment_date,t.id,a.name,SUM(f.amount) AS amount
                FROM payment_funding f JOIN document_payments p ON p.id=f.event_id
                JOIN transactions t ON t.transfer_group=p.transfer_group AND t.account_id!=p.ledger_account_id
                JOIN accounts a ON a.id=t.account_id
                WHERE p.activity='reversal' AND p.reverses!=f.receipt_id AND p.payment_date<=?
                GROUP BY p.id""", (end.isoformat(),)):
            yield ("Review past reversal", row["name"], row["payment_date"],
                f'{row["party"]} · reversal used a different receipt', cents_to_dollars(row["amount"]), str(row["id"]))
        for row in advances:
            yield ("Unapplied funds", row["party"], "", "Customer" if row["kind"] == "invoice" else "Vendor",
                cents_to_dollars(row["balance"]), "")
        # Review the current allocation, including corrections and partial refunds,
        # as it stood on the closing date. Later releases must not change this report.
        dates = {"start": start.isoformat(), "end": end.isoformat()}
        held = _funded_lots("""p.activity IN ('payment','allocate','unapply','move_in')
            AND p.payment_date BETWEEN :start AND :end""", historical=True)
        for row in self.db.connection.execute(f"""
            SELECT h.party, p.payment_date, p.bank_payee, t.id, a.name, SUM(h.available) AS remaining
            FROM ({held}) h JOIN document_payments p ON p.id=h.receipt_id
            JOIN transactions t ON t.transfer_group=p.transfer_group AND t.account_id!=p.ledger_account_id
            JOIN accounts a ON a.id=t.account_id
            WHERE p.bank_payee!='' AND h.party!=p.bank_payee COLLATE NOCASE
            GROUP BY p.transfer_group,h.party HAVING remaining>0""", dates):
            yield ("Confirm payer", row["name"], row["payment_date"], f'{row["bank_payee"]} → {row["party"]}',
                cents_to_dollars(row["remaining"]), str(row["id"]))
        parties = {(party_key(doc.party), doc.kind) for doc in documents if doc.balance}
        for row in self.db.connection.execute("""SELECT t.id,t.transaction_date,p.name AS party,t.amount,a.name,
                EXISTS (SELECT 1 FROM transactions bank JOIN document_payments pay
                    ON pay.transfer_group=bank.transfer_group AND pay.ledger_account_id!=bank.account_id
                    WHERE bank.account_id=t.account_id AND bank.transaction_date=t.transaction_date
                    AND bank.amount=t.amount AND bank.payee_id=t.payee_id AND pay.activity='payment'
                    AND NOT EXISTS (SELECT 1 FROM document_payments r
                        WHERE r.reverses=pay.id AND r.payment_date<=:end)) AS matched
            FROM transactions t JOIN accounts a ON a.id=t.account_id JOIN payees p ON p.id=t.payee_id
            JOIN categories c ON c.id=t.category_id
            LEFT JOIN transaction_splits s ON s.transaction_id=t.id
            LEFT JOIN categories sc ON sc.id=s.category_id
            WHERE t.transaction_date BETWEEN :start AND :end AND t.transaction_state='posted'
                AND t.transfer_group IS NULL AND a.business_role IS NULL
                AND a.account_type IN ('Checking','Savings','Cash','Credit Card')
                AND (CASE WHEN s.transaction_id IS NULL THEN c.business_role ELSE sc.business_role END)
                    = CASE WHEN t.amount>0 THEN 'income' WHEN t.amount<0 THEN 'expense' END
            GROUP BY t.id""", dates):
            kind = "invoice" if row["amount"] > 0 else "bill"
            if row["matched"] or (party_key(row["party"]), kind) in parties:
                reason = "matches a posted payment" if row["matched"] else f"check open {kind}s before counting this separately"
                yield ("Possible duplicate payment", row["name"], row["transaction_date"],
                    f'{row["party"]} · {reason}', cents_to_dollars(row["amount"]), str(row["id"]))
