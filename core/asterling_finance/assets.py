from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Iterable, Sequence

from .models import ASSET_ACCOUNT_TYPES, CASH_ACCOUNT_TYPES, INTANGIBLE_ASSET, TransactionSplit

if TYPE_CHECKING:
    from sqlite3 import Row

    from .service import FinanceService


ASSET_ACTIVITIES = {
    "purchase": "Asset Purchase", "contribution": "Asset Contribution", "depreciation": "Depreciation",
    "amortization": "Amortization", "sale": "Asset Sale", "write_off": "Asset Write-Off",
    "owner_draw": "Non-Cash Owner Draw",
}
ASSET_PURCHASE_ACCOUNT_TYPES = (*CASH_ACCOUNT_TYPES, "Credit Card", "Loan")
BOOK_VALUE_REMOVAL = """(a.activity IN ('amortization', 'depreciation', 'owner_draw', 'sale', 'write_off')
    OR (a.activity = 'purchase' AND t.amount < 0)
    OR (t.amount < 0 AND EXISTS (SELECT 1 FROM property_postings p WHERE p.id = t.id)))"""
ASSET_TYPE_PARAMETERS = ", ".join("?" for _ in ASSET_ACCOUNT_TYPES)
ASSET_ANCHORS = """
    SELECT selected.id AS selected_id, COALESCE(
        direct.transaction_id, split_parent.transaction_id, (
            SELECT peer.id FROM transactions peer
            JOIN asset_transactions asset ON asset.transaction_id = peer.id
            WHERE selected.transfer_group IS NOT NULL AND peer.transfer_group = selected.transfer_group
            ORDER BY peer.id LIMIT 1
        )
    ) AS transaction_id
    FROM transactions selected
    LEFT JOIN split_transfer_links link ON link.counterpart_id = selected.id
    LEFT JOIN asset_transactions direct ON direct.transaction_id = selected.id
    LEFT JOIN asset_transactions split_parent ON split_parent.transaction_id = link.transaction_id
"""


@dataclass(frozen=True)
class AssetValuation:
    original_cost: int | None = None
    tax_basis: int | None = None
    fair_market_value: int | None = None

    def values(self) -> tuple[int | None, int | None, int | None]:
        amounts = (self.original_cost, self.tax_basis, self.fair_market_value)
        if any(amount is not None and (type(amount) is not int or not 0 <= amount < 2**63) for amount in amounts):
            raise ValueError("Enter nonnegative amounts for supplementary asset values.")

        return amounts


@dataclass(frozen=True)
class AssetTransaction:
    transaction_id: int
    account_id: int
    activity: str
    book_value_change: int
    posted_book_value: int
    valuation: AssetValuation


class AssetLedger:
    """Record noncash asset activity using ordinary ledger entries and linked transfers."""

    def __init__(self, finance: FinanceService):
        self.finance = finance

    def record(self, account_id: int, day: date, activity: str, amount: int | None = None, *,
        settlement_account_id: int | None = None, carrying_value: int | None = None, payee: str = "", memo: str = "",
        valuation: AssetValuation = AssetValuation(), receipt: Path | None = None, equity_id: int | None = None,
        category: str = "") -> int:
        """Use cents for all amounts. A sale amount is proceeds, separate from the carrying value removed."""
        if activity not in ASSET_ACTIVITIES:
            raise ValueError("Choose an asset activity.")

        if equity_id is not None and activity not in {"contribution", "owner_draw"}:
            raise ValueError("Choose an equity account for a contribution or draw.")

        if category and activity != "write_off":
            raise ValueError("Only a write-off supports a custom expense or disposal category.")

        optional = activity in {"write_off", "owner_draw"}
        minimum = 0 if activity == "contribution" else 1
        if not optional or amount is not None:
            if type(amount) is not int or not minimum <= amount < 2**63:
                raise ValueError("Enter a nonnegative contribution value." if minimum == 0
                    else "Enter a positive amount.")

        if carrying_value is not None and (
            activity != "sale" or type(carrying_value) is not int or not 0 <= carrying_value < 2**63
        ):
            raise ValueError("Enter a nonnegative book value for the asset being sold.")

        if activity not in {"purchase", "sale"} and settlement_account_id is not None:
            raise ValueError("Only asset purchases and sales use a payment account.")

        values = valuation.values()
        attachment = self.finance._read_attachment(receipt) if receipt else None
        payee = payee.strip()
        connection = self.finance.db.connection
        with connection.atomic():
            asset = self.finance.get_account(account_id)
            if asset.account_type not in ASSET_ACCOUNT_TYPES or asset.is_archived or asset.business_role:
                raise ValueError("Choose an active noncash asset account.")

            if activity in {"purchase", "sale"}:
                if settlement_account_id is None:
                    raise ValueError("Choose a payment account.")

                settlement = self.finance.get_account(settlement_account_id)
                eligible = ASSET_PURCHASE_ACCOUNT_TYPES if activity == "purchase" else CASH_ACCOUNT_TYPES
                if settlement.account_type not in eligible or settlement.is_archived or settlement.business_role:
                    raise ValueError("Choose an active cash, bank, card or loan account for a purchase."
                        if activity == "purchase" else "Choose an active cash or bank account for the sale proceeds.")

            if activity in {"depreciation", "amortization"}:
                expected = "amortization" if asset.account_type == INTANGIBLE_ASSET else "depreciation"
                if activity != expected:
                    raise ValueError(f"Use {expected} for this asset.")

            label = ASSET_ACTIVITIES[activity]
            if activity in {"purchase", "contribution"}:
                book_change = amount
            else:
                available = self.finance.balance_on(asset.id, day, posted_only=True)
                reduction = carrying_value if activity == "sale" else amount
                reduction = available if reduction is None else reduction
                if not 0 <= reduction <= available or reduction >= 2**63:
                    raise ValueError("The book value removed must be within the posted asset balance on that date.")

                book_change = -reduction

            if activity == "purchase" or (activity == "sale" and amount == -book_change):
                source, destination = (
                    (settlement.id, asset.id) if activity == "purchase" else (asset.id, settlement.id)
                )
                group = self.finance.create_transfer(source, destination, day, amount, memo)
                transaction_id = self.finance.transfer_entry_id(group, asset.id)
                if payee:
                    connection.execute("UPDATE transactions SET payee_id = ? WHERE transfer_group = ?",
                        (self.finance._payee_id(payee), group))
            else:
                category = self._available_category(
                    "Gain or Loss on Asset Sale" if activity == "sale" else category.strip() or label
                )
                cursor = connection.execute(
                    """INSERT INTO transactions(account_id, transaction_date, payee_id, amount, category_id, memo)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (asset.id, day.isoformat(), self.finance._payee_id(payee or label), book_change,
                        self.finance._category_id(category), memo.strip()),
                )
                transaction_id = int(cursor.lastrowid)
                if activity == "sale":
                    self.finance.set_transaction_splits(transaction_id, (
                        TransactionSplit("Transfer", -amount, settlement.id),
                        TransactionSplit(category, amount + book_change),
                    ))
                    if payee:
                        connection.execute(
                            """UPDATE transactions SET payee_id = ?
                               WHERE id IN (
                                   SELECT counterpart_id FROM split_transfer_links WHERE transaction_id = ?
                               )""",
                            (self.finance._payee_id(payee), transaction_id),
                        )

            connection.execute(
                """INSERT INTO asset_transactions(transaction_id, activity, original_cost, tax_basis, fair_market_value)
                   VALUES (?, ?, ?, ?, ?)""",
                (transaction_id, activity, *values),
            )
            if equity_id is not None:
                self.finance.business.assign_equity_account(transaction_id, equity_id)

            if book_change < 0:
                # The new entry follows all existing entries on this day. Its balance
                # was checked above, so only subsequent reductions can now fail.
                self._check_after(asset.id, asset.name, day.isoformat(), transaction_id, available + book_change)

            if attachment:
                self.finance._insert_attachment(transaction_id, attachment)

        return transaction_id

    def _available_category(self, name: str) -> str:
        # Existing labels may already use the preferred category name.
        connection = self.finance.db.connection
        candidate = name
        suffix = 1
        while connection.execute("SELECT 1 FROM labels WHERE name = ?", (candidate,)).fetchone():
            suffix += 1
            candidate = f"{name} ({suffix})"

        return candidate

    def check_book_values(self, account_ids: Iterable[int]) -> None:
        """Check posted reductions in ledger order after a change to their supporting balances."""
        connection = self.finance.db.connection
        for account_id in set(account_ids):
            first = connection.execute(
                f"""SELECT t.transaction_date, t.id, account.name
                    FROM accounts account CROSS JOIN transactions t
                    LEFT JOIN asset_transactions a ON a.transaction_id = t.id
                    WHERE account.id = ? AND account.account_type IN ({ASSET_TYPE_PARAMETERS})
                        AND t.account_id = account.id AND t.transaction_state = 'posted'
                        AND {BOOK_VALUE_REMOVAL}
                    ORDER BY t.transaction_date, t.id LIMIT 1""",
                (account_id, *ASSET_ACCOUNT_TYPES),
            ).fetchone()
            if first is None:
                continue

            day, previous = first["transaction_date"], first["id"] - 1
            balance = self.finance._balance_through(account_id, day, previous, posted_only=True)
            self._check_after(account_id, first["name"], day, previous, balance)

    def _check_after(self, account_id: int, name: str, day: str, entry_id: int, balance: int) -> None:
        for row in self.finance.db.connection.execute(
            f"""SELECT t.transaction_date, t.amount, {BOOK_VALUE_REMOVAL} AS is_reduction
                FROM transactions t LEFT JOIN asset_transactions a ON a.transaction_id = t.id
                WHERE t.account_id = ? AND t.transaction_state = 'posted' AND (t.transaction_date, t.id) > (?, ?)
                ORDER BY t.transaction_date, t.id""",
            (account_id, day, entry_id),
        ):
            balance += row["amount"]
            if row["is_reduction"] and balance < 0:
                raise ValueError(
                    f"The posted asset balance for {name} would be too low for the activity dated "
                    f"{row['transaction_date']}. Adjust that activity or its supporting entries first."
                )

    def recorded_ids(self, transaction_ids: Sequence[int]) -> set[int]:
        placeholders = ",".join("?" for _ in transaction_ids)
        return {row[0] for row in self.finance.db.connection.execute(
            f"""SELECT selected_id FROM ({ASSET_ANCHORS} WHERE selected.id IN ({placeholders}))
                WHERE transaction_id IS NOT NULL""",
            transaction_ids,
        )}

    def _recorded_entry(self, transaction_id: int) -> Row | None:
        return self.finance.db.connection.execute(
            f"""WITH anchor AS ({ASSET_ANCHORS} WHERE selected.id = ?)
                SELECT t.id, t.account_id, t.transaction_date, t.amount,
                       a.activity, a.original_cost, a.tax_basis, a.fair_market_value
                FROM anchor JOIN transactions t ON t.id = anchor.transaction_id
                JOIN asset_transactions a ON a.transaction_id = t.id""",
            (transaction_id,),
        ).fetchone()

    def details(self, transaction_id: int) -> AssetTransaction | None:
        with self.finance.db.connection.read_snapshot():
            row = self._recorded_entry(transaction_id)
            if row is None:
                return None

            balance = self.finance._balance_through(row["account_id"], row["transaction_date"], row["id"],
                posted_only=True)
            return AssetTransaction(row["id"], row["account_id"], row["activity"], row["amount"], balance,
                AssetValuation(row["original_cost"], row["tax_basis"], row["fair_market_value"]))

    def set_valuation(self, transaction_id: int, valuation: AssetValuation) -> None:
        connection = self.finance.db.connection
        with connection.atomic():
            entry = self._recorded_entry(transaction_id)
            if entry is None:
                raise ValueError("Select a recorded asset transaction.")

            connection.execute(
                """UPDATE asset_transactions SET original_cost = ?, tax_basis = ?, fair_market_value = ?
                   WHERE transaction_id = ?""",
                (*valuation.values(), entry["id"]),
            )
