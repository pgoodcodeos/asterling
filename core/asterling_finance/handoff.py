"""Year-end schedules for sharing ledger records with an accountant."""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from sqlite3 import Row

from . import business_reports
from .models import ASSET_ACCOUNT_TYPES, ReportResult, cents_to_dollars


@dataclass(slots=True)
class _AssetActivity:
    period: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    reductions: int = 0
    cost: int | None = None
    missing_cost: bool = False
    basis: int | None = None

    def record(self, transaction: Row, start: str) -> None:
        activity = transaction["activity"]
        amount = transaction["amount"]
        if transaction["transaction_date"] >= start:
            self.period[activity] += amount
        if activity in {"depreciation", "amortization"}:
            self.reductions -= amount
        if activity in {"purchase", "contribution"}:
            original = transaction["original_cost"]
            if activity == "purchase" and (original is None or amount < 0):
                original = amount
            if original is None:
                self.missing_cost = True
            else:
                self.cost = (self.cost or 0) + original
        if transaction["tax_basis"] is not None:
            self.basis = transaction["tax_basis"]

    def cells(self, opening: int, closing: int) -> tuple[str, ...]:
        additions = self.period["purchase"] + self.period["contribution"]
        depreciation = self.period["depreciation"] + self.period["amortization"]
        disposals = self.period["sale"] + self.period["write_off"] + self.period["owner_draw"]
        other = closing - opening - additions - depreciation - disposals
        movement = (opening, additions, depreciation, disposals, other, closing)
        # A partial cost history must not be presented as a known total.
        cost = "" if self.cost is None or self.missing_cost else cents_to_dollars(self.cost)
        basis = "" if self.basis is None else cents_to_dollars(self.basis)
        return (*map(cents_to_dollars, movement), cost, cents_to_dollars(self.reductions), basis)


def asset_rollforward(ledger, start: date, end: date) -> ReportResult:
    """Return posted book value rollforwards by noncash asset account."""
    if end < start:
        raise ValueError("The end date must be on or after the start date.")
    with ledger.connection.read_snapshot():
        accounts = ledger.connection.execute(
            "SELECT id, name FROM accounts WHERE account_type IN (?, ?) ORDER BY name COLLATE NOCASE",
            ASSET_ACCOUNT_TYPES,
        ).fetchall()
        if not accounts:
            return ReportResult(_ASSET_ROLLFORWARD_HEADERS, (), 0, 0, 0, 0)

        opening_balances = business_reports.opening_balances(ledger, start)
        closing_balances = business_reports.posted_balances(ledger, end)
        activity_rows = ledger.connection.execute(
            """SELECT t.account_id, a.activity, t.transaction_date, t.amount,
                       a.original_cost, a.tax_basis
                FROM asset_transactions a
                JOIN transactions t ON a.transaction_id = t.id
                JOIN accounts account ON account.id = t.account_id
                WHERE account.account_type IN (?, ?)
                  AND t.transaction_state = 'posted' AND t.transaction_date <= ?
                ORDER BY t.transaction_date, t.id""",
            (*ASSET_ACCOUNT_TYPES, end.isoformat()),
        )
        activity_by_account = defaultdict(_AssetActivity)
        first_day = start.isoformat()
        for transaction in activity_rows:
            activity_by_account[transaction["account_id"]].record(transaction, first_day)

        # Imported deposits, split purchases, trade allowances and refunds can
        # reference the payment side. Classify only the allocated amount on
        # the asset side and never sum an existing account-level anchor twice.
        for transaction in ledger.connection.execute(
            """SELECT e.account_id, t.transaction_date,
                      CASE WHEN e.kind IN ('sale', 'return', 'other') THEN 'sale' ELSE 'purchase' END AS activity,
                      CASE WHEN e.kind IN ('sale', 'return', 'other', 'refund') THEN -e.amount
                           WHEN e.kind='acquisition' THEN e.amount - COALESCE((
                               SELECT SUM(d.amount) FROM asset_events d WHERE d.asset_id=e.asset_id
                                   AND d.kind='depreciation' AND d.transaction_id IS NULL), 0)
                           ELSE e.amount END AS amount, NULL AS original_cost, NULL AS tax_basis
               FROM asset_events e
               JOIN transactions linked ON linked.id=e.transaction_id
               LEFT JOIN split_transfer_links l ON l.transaction_id=linked.id
                   AND (l.position=e.split_index OR e.split_index IS NULL)
               JOIN transactions t ON t.id = CASE
                   WHEN linked.account_id=e.account_id THEN linked.id
                   WHEN linked.transfer_group IS NOT NULL THEN (
                       SELECT peer.id FROM transactions peer WHERE peer.transfer_group=linked.transfer_group
                           AND peer.account_id=e.account_id)
                   ELSE l.counterpart_id END
               WHERE e.account_id=t.account_id AND t.transaction_date<=? AND t.transaction_state='posted'
                   AND e.kind IN ('acquisition', 'improvement', 'trade_allowance', 'refund', 'sale', 'return', 'other')
                   AND NOT EXISTS (SELECT 1 FROM asset_transactions a WHERE a.transaction_id=t.id)""",
            (end.isoformat(),),
        ):
            activity_by_account[transaction["account_id"]].record(transaction, first_day)

        rows = []
        for account_id, name in accounts:
            activity = activity_by_account[account_id]
            rows.append((name, *activity.cells(opening_balances[account_id], closing_balances[account_id])))
    return ReportResult(_ASSET_ROLLFORWARD_HEADERS, tuple(rows), len(rows), 0, 0, 0)


_ASSET_ROLLFORWARD_HEADERS = (
    "Asset", "Opening Book Value", "Additions", "Depreciation / Amortization",
    "Disposals / Write-offs", "Other Change", "Closing Book Value",
    "Recorded acquisition costs to date", "Depreciation / amortization to date", "Last entered tax basis",
)


def marketplace_statement_comparison(ledger, start: date, end: date, account_id: int,
        reported: dict[str, int]) -> ReportResult:
    """Compare statement amounts in cents to the book settlement schedule."""
    book = business_reports.marketplace_settlement(ledger, start, end, account_id)
    amounts = dict(book.series)
    metrics = ("Opening Balance", "Gross Sales", "Refunds", "Fees & Expenses", "Payouts", "Other Activity",
        "Remaining Balance")
    rows = []
    for metric in metrics:
        amount = reported.get(metric, 0)
        book_cents = amounts[metric]
        rows.append((metric, cents_to_dollars(book_cents), cents_to_dollars(amount),
            cents_to_dollars(amount - book_cents)))
    difference = reported.get("Remaining Balance", 0) - sum(reported.get(key, 0) for key in metrics[:-1])
    book_difference = amounts.get("Unexplained Balance Difference", 0)
    rows.append(("Unexplained Balance Difference", cents_to_dollars(book_difference),
        cents_to_dollars(difference), cents_to_dollars(difference - book_difference)))
    return ReportResult(("Measure", "Book", "Statement", "Difference"), tuple(rows), book.transaction_count,
        0, 0, 0)
