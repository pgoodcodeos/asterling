"""Report paid document amounts separately from their opening accrual postings."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace
from heapq import merge
from itertools import chain, groupby
from typing import TYPE_CHECKING, Iterator

from .models import CASH_ACCOUNT_TYPES

if TYPE_CHECKING:
    from datetime import date
    from sqlite3 import Row

    from .business import BusinessLedger


CASH_BASIS_NOTE = "Shows document payments and advances when applied, with ordinary card and owner-paid costs on purchase dates."
CASH_BASIS_LIMITATION = (
    "The report includes prepaid expense allocations and asset depreciation, amortization and disposals. "
    "Other journal adjustments require cash or card offsets."
)

PAYMENT_TREATMENTS = {
    "allocate": "Advance Applied",
    "unapply": "Payment Unapplied",
    "reversal": "Payment Reversal",
    "credit": "Credit Reallocation",
}
CASH_PAYMENT_SECTIONS = {
    "Unapplied payment activity": "Unapplied Document Payments & Refunds",
    "Sales Tax Liability": "Sales Tax Collections & Remittances",
    "Capitalized Bill Payment": "Capitalized Asset Purchases",
}

RELEVANT_DOCUMENTS = """
    SELECT DISTINCT document_id FROM document_payments
    WHERE payment_date BETWEEN :start AND :end AND document_id IS NOT NULL
      AND activity IN ('payment', 'allocate', 'unapply', 'reversal', 'credit')
      AND (:bank_only = 0 OR activity IN ('payment', 'reversal'))
"""


@dataclass(frozen=True, slots=True)
class _Component:
    position: int
    category: str
    role: str | None
    amount: int
    treatment: str | None = None


def _components(ledger: BusinessLedger, parameters: dict[str, str | bool]):
    rows = ledger.connection.execute(f"""
        WITH relevant AS ({RELEVANT_DOCUMENTS})
        SELECT d.id, d.kind, COALESCE(line.position, 0) AS position,
               COALESCE(c.name, line.category, d.category) AS category,
               COALESCE(extra.role, c.business_role) AS role,
               COALESCE(line.subtotal, d.amount - d.sales_tax) AS subtotal,
               COALESCE(line.tax, d.sales_tax) AS tax, asset.name AS asset
        FROM relevant JOIN documents d ON d.id = relevant.document_id
        JOIN transactions t ON t.id = d.transaction_id
        LEFT JOIN document_lines line ON line.document_id = d.id
        LEFT JOIN categories c ON c.id = CASE WHEN line.document_id IS NULL THEN t.category_id ELSE line.category_id END
        LEFT JOIN category_roles_extra extra ON extra.category_id = c.id
        LEFT JOIN accounts asset ON asset.id = line.asset_account_id
        ORDER BY d.id, line.position
    """, parameters)
    result = defaultdict(list)
    for row in rows:
        amount, tax = row["subtotal"], row["tax"]
        if row["kind"] == "bill":
            amount += tax
            tax = 0

        treatment = "Capitalized Bill Payment" if row["asset"] else None
        result[row["id"]].append(_Component(row["position"], row["asset"] or row["category"], row["role"],
            amount, treatment))
        if tax:
            result[row["id"]].append(_Component(row["position"], "Sales Tax", None, tax, "Sales Tax Liability"))

    return result


def _apportion(amount: int, balances: list[int]) -> list[int]:
    """Assign every cent across components, preserving their order on ties."""
    total = sum(balances)
    if amount == total:
        return balances.copy()

    quotients = [divmod(amount * balance, total) for balance in balances]
    amounts = [whole for whole, _ in quotients]
    remainder = amount - sum(amounts)
    if remainder:
        largest = sorted(range(len(balances)), key=lambda index: -quotients[index][1])
        for index in largest[:remainder]:
            amounts[index] += 1

    return amounts


class _DocumentAllocation:
    def __init__(self, components: list[_Component]):
        self.components = components
        self.remaining = [component.amount for component in components]
        self.written_off = [0] * len(components)
        self.paid: dict[int, list[int]] = {}

    def apply(self, event: Row, sources=()) -> list[int]:
        activity = event["activity"]
        amount = event["amount"]
        if activity == "credit":
            return self._credit(event)

        if activity in {"payment", "allocate", "writeoff"}:
            portions = _apportion(amount, self.remaining)
            if activity == "writeoff":
                self.written_off = [previous + written_off for previous, written_off in zip(self.written_off, portions)]
            else:
                self.paid[event["id"]] = portions
        else:
            portions = self._withdraw(-amount, sources)

        self.remaining = [balance - paid for balance, paid in zip(self.remaining, portions)]
        return [] if activity == "writeoff" else portions

    def _credit(self, event: Row) -> list[int]:
        for index, component in enumerate(self.components):
            if component.position == (event["line_position"] or 0):
                tax = event["sales_tax"]
                credit = tax if component.treatment == "Sales Tax Liability" else event["amount"] - tax
                self.remaining[index] -= credit

        # A credit can exceed the unpaid portion of its line or tax component.
        # Move the excess from earlier write-offs or receipts into amounts still due.
        # Recognize only the resulting change in the categorization of paid money.
        adjustment = [0] * len(self.components)
        for paid in chain((self.written_off,), reversed(self.paid.values())):
            if min(self.remaining) >= 0:
                break

            released = [min(portion, max(0, -balance)) for portion, balance in zip(paid, self.remaining)]
            if not any(released):
                continue

            reassigned = _apportion(sum(released), [max(0, balance) for balance in self.remaining])
            for index, (old, new) in enumerate(zip(released, reassigned)):
                change = new - old
                paid[index] += change
                self.remaining[index] -= change
                if paid is not self.written_off:
                    adjustment[index] += change

        return adjustment

    def _withdraw(self, amount: int, sources) -> list[int]:
        # Use the same application(s) as the subledger, including after a
        # reallocation. Another receipt may have a different tax/rounding split.
        portions = [0] * len(self.components)
        for payment, used in sources:
            balances = self.paid.get(payment)
            if not balances or used > sum(balances):
                raise ValueError("Payment history does not support this release or reversal.")
            shares = _apportion(used, balances)
            self.paid[payment] = [balance - share for balance, share in zip(balances, shares)]
            portions = [paid - share for paid, share in zip(portions, shares)]
            amount -= used
        if amount:
            raise ValueError("Missing payment allocation for a release or reversal.")
        return portions


def _payment_events(ledger: BusinessLedger, parameters: dict[str, str | bool]):
    # Earlier payments need replay amounts and dates only. Report details are read for the selected period.
    return ledger.connection.execute(f"""
        WITH relevant AS ({RELEVANT_DOCUMENTS}), selected AS (
            SELECT p.* FROM relevant JOIN document_payments p ON p.document_id = relevant.document_id
            WHERE p.payment_date <= :end
            UNION ALL
            SELECT p.* FROM document_payments p WHERE p.document_id IS NULL
              AND p.payment_date BETWEEN :start AND :end AND p.activity IN ('payment', 'refund', 'reversal')
        )
        SELECT p.*, d.document_number, d.transaction_id AS issue_transaction_id, bank.id AS bank_transaction_id,
               COALESCE(cash.name, ledger.name) AS account, cash.account_type AS bank_account_type,
               posted_category.name AS posted_category,
               CASE WHEN :bank_only = 0 AND p.payment_date >= :start THEN (
                   SELECT COUNT(*) FROM attachments WHERE transaction_id = COALESCE(bank.id, p.transaction_id,
                       d.transaction_id)
               ) ELSE 0 END AS receipts
        FROM selected p JOIN accounts ledger ON ledger.id = p.ledger_account_id
        LEFT JOIN documents d ON d.id = p.document_id AND :bank_only = 0 AND p.payment_date >= :start
        LEFT JOIN transactions posting ON posting.id = p.transaction_id
            AND :bank_only = 0 AND p.payment_date >= :start AND p.activity = 'credit' AND p.reason = 'return'
        LEFT JOIN categories posted_category ON posted_category.id = posting.category_id
        LEFT JOIN transactions bank ON bank.id = (
            SELECT t.id FROM transactions t JOIN accounts a ON a.id = t.account_id
            WHERE p.payment_date >= :start AND t.transfer_group = p.transfer_group
              AND t.account_id != p.ledger_account_id AND t.transaction_state = 'posted' AND a.business_role IS NULL
            LIMIT 1
        )
        LEFT JOIN accounts cash ON cash.id = bank.account_id
        ORDER BY p.document_id, p.payment_date, p.id
    """, parameters)


def _payment_group(event: Row):
    if event["activity"] in {"unapply", "credit"} and event["transaction_id"] is not None:
        return event["document_id"], event["payment_date"], event["transaction_id"]
    return (event["id"],)


def _document_allocations(ledger: BusinessLedger, start: date, end: date, *,
    bank_only: bool = False) -> Iterator[tuple[Row, list[tuple[_Component, int]]]]:
    start_date = start.isoformat()
    parameters = {"start": start_date, "end": end.isoformat(), "bank_only": bank_only}
    documents = _components(ledger, parameters)
    sources = defaultdict(list)
    for event_id, source_id, amount in ledger.connection.execute(f"""
            WITH relevant AS ({RELEVANT_DOCUMENTS})
            SELECT f.event_id, f.source_id, SUM(f.amount)
            FROM relevant r JOIN document_payments p ON p.document_id=r.document_id
            JOIN payment_funding f ON f.event_id=p.id
            WHERE p.payment_date<=:end AND p.activity IN ('unapply','reversal')
            GROUP BY f.event_id, f.source_id""", parameters):
        sources[event_id].append((source_id, amount))
    current_document, allocation = None, None
    for _, group in groupby(_payment_events(ledger, parameters), key=_payment_group):
        event = next(group)
        document = event["document_id"]
        if document is None:
            label = "Unapplied Customer Payment" if event["kind"] == "invoice" else "Unapplied Vendor Payment"
            component = _Component(0, label, None, event["amount"], "Unapplied payment activity")
            yield event, [(component, component.amount)]
            continue

        if document != current_document:
            current_document, allocation = document, _DocumentAllocation(documents[document])

        portions = allocation.apply(event, sources.get(event["id"], ()))
        # A credit can release part of the payment in the same operation.
        # Report the net change to each component from both events.
        credit = next(group, None)
        if credit is not None:
            portions = [released + reassigned for released, reassigned in zip(portions, allocation.apply(credit))]
            event = credit

        if event["payment_date"] < start_date or (bank_only and event["activity"] not in {"payment", "refund", "reversal"}):
            continue

        paid_return = (event["activity"] == "credit" and event["reason"] == "return"
            and event["amount"] > event["sales_tax"])
        changes = []
        for component, amount in zip(allocation.components, portions):
            if not amount:
                continue

            if (paid_return and amount < 0 and component.role == "income"
                    and component.position == (event["line_position"] or 0)):
                component = replace(component, category=event["posted_category"], role="sales_return",
                    treatment="Paid Sales Return")
            changes.append((component, amount))
        if changes:
            yield event, changes


def profit_lines(ledger: BusinessLedger, start: date, end: date):
    direct = ((line, ledger._review_reason(line), None) for line in ledger._period_lines(start, end, cash_basis=True))
    documents = []
    for event, changes in _document_allocations(ledger, start, end):
        direction = 1 if event["kind"] == "invoice" else -1
        unapplied_payment = event["document_id"] is None and event["activity"] == "payment"
        event_treatment = PAYMENT_TREATMENTS.get(event["activity"])
        source_id = event["bank_transaction_id"] or event["transaction_id"] or event["issue_transaction_id"]
        memo = " · ".join(filter(None, (event["document_number"], event["memo"])))
        common = {"id": source_id, "transaction_date": event["payment_date"], "account": event["account"],
            "payee": event["party"], "transfer_group": None, "asset_activity": None, "receipts": event["receipts"],
            "memo": memo}
        for component, amount in changes:
            line = dict(common, amount=direction * amount, category=component.category, business_role=component.role)
            reason = component.treatment if unapplied_payment else None
            documents.append((line, reason, component.treatment or event_treatment))

    def line_order(entry):
        return entry[0]["transaction_date"], entry[0]["id"] or 0

    return merge(direct, sorted(documents, key=line_order), key=line_order)


def payment_cash_activity(ledger: BusinessLedger, start: date, end: date) -> dict[int, dict[str, int]]:
    sections = defaultdict(lambda: defaultdict(int))
    for event, changes in _document_allocations(ledger, start, end, bank_only=True):
        if event["bank_account_type"] not in CASH_ACCOUNT_TYPES:
            continue

        direction = 1 if event["kind"] == "invoice" else -1
        totals = sections[event["bank_transaction_id"]]
        for component, amount in changes:
            section = CASH_PAYMENT_SECTIONS.get(component.treatment, "Operating Cash Activity")
            totals[section] += direction * amount

    return sections
