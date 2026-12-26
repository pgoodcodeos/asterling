from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from enum import Enum
from itertools import chain, count
from pathlib import Path
from sqlite3 import Connection, Cursor, Row
from typing import TYPE_CHECKING, Iterable, Literal

from .journal import OPENING_EQUITY, OWNER_CAPITAL, OWNER_CAPITAL_ID, BusinessJournal
from .ledger_queries import REPORT_AMOUNT, REPORT_CATEGORY_ID, _amount_sum, _amount_sum_sql, validate_date_range
from .models import CASH_ACCOUNT_TYPES, SYSTEM_CATEGORY_NAMES, ReportResult, cents_to_dollars

if TYPE_CHECKING:
    from .service import FinanceService


BUSINESS_CATEGORY_ROLES = {None: "Unassigned", "income": "Income", "sales_return": "Sales Returns",
    "expense": "Operating Expense", "owner_equity": "Owner Equity", "non_operating": "Unresolved Non-operating Activity",
    "tax_review": "Tax Review", "other_income": "Other Income", "other_expense": "Other Expense"}

BUSINESS_CATEGORY_DEFAULTS = {"App Sales": "income", "Service Revenue": "income", "Sales Returns": "sales_return",
    "Bad Debt Expense": "expense", "Processing Fees": "expense", "Hosting and Domains": "expense", "Software and Subscriptions": "expense",
    "Developer Memberships": "expense", "Professional Fees": "expense", "Advertising": "expense",
    "Owner Contributions": "owner_equity", "Owner Draws": "owner_equity", "Interest Expense": "expense",
    "Startup Costs": "tax_review", "Equipment Purchases": "tax_review"}

OPERATING_SECTIONS = {"income": "Gross Revenue", "sales_return": "Returns and Allowances",
    "expense": "Operating Expenses"}
OTHER_PROFIT_ROLES = frozenset({"other_income", "other_expense"})
OWNER_EXPENSE_ROLES = frozenset({"expense", "tax_review"})
ASSET_ACTIVITY_ROLES = {"contribution": "owner_equity", "owner_draw": "owner_equity", "depreciation": "expense",
    "amortization": "expense", "sale": "non_operating", "write_off": "non_operating"}
ASSET_ROLE_CASES = " ".join(f"WHEN '{activity}' THEN '{role}'" for activity, role in ASSET_ACTIVITY_ROLES.items())
BUSINESS_ROLE = (
    f"COALESCE(CASE WHEN c.is_system = 0 THEN CASE asset.activity {ASSET_ROLE_CASES} END END, "
    "CASE WHEN c.name = 'Loan Principal' COLLATE NOCASE THEN 'non_operating' END, "
    "(SELECT role FROM category_roles_extra WHERE category_id = c.id), c.business_role)"
)
OWNER_ASSET_ACTIVITIES = ", ".join(f"'{activity}'" for activity, role in ASSET_ACTIVITY_ROLES.items()
    if role == "owner_equity")

# A matched deposit can be the split parent, and a trade-in allowance can post
# directly to the replacement account. Neither has an asset_transactions anchor.
PROPERTY_SALE = "property.kind IN ('sale', 'return', 'other', 'trade_in', 'trade_allowance', 'settlement')"
# Linking a small part of a mixed purchase cannot classify the remainder. Keep
# the line in review until fully allocated or assigned a category role.
PROPERTY_ROLE = f"""CASE
    WHEN {PROPERTY_SALE} AND c.is_system = 0 THEN 'non_operating'
    WHEN (property.kind = 'repair' OR (property.kind IN ('acquisition', 'refund') AND property.account_id IS NULL))
        AND c.is_system = 0 AND c.business_role IS NULL
        AND NOT EXISTS (SELECT 1 FROM category_roles_extra WHERE category_id = c.id)
        AND (SELECT SUM(e.amount) FROM asset_events e WHERE e.transaction_id = t.id
            AND e.split_index IS s.position AND e.kind IN ('acquisition', 'repair', 'refund'))
            = ABS({REPORT_AMOUNT}) THEN 'expense'
    ELSE {BUSINESS_ROLE} END"""

# Keep the asset and allocation lookups anchored on candidates, which can be sparse in large books.
OWNER_CAPITAL_CANDIDATES = f"""
    WITH candidates AS (
        SELECT t.id FROM accounts a CROSS JOIN transactions t
        WHERE t.account_id = a.id AND t.transaction_state = 'posted'
          AND t.transaction_date BETWEEN :start AND :end
          AND t.category_id IN (SELECT id FROM categories WHERE business_role = 'owner_equity')
        UNION
        SELECT t.id FROM categories c CROSS JOIN transaction_splits s JOIN transactions t ON t.id = s.transaction_id
        WHERE s.category_id = c.id AND c.business_role = 'owner_equity'
          AND t.transaction_state = 'posted' AND t.transaction_date BETWEEN :start AND :end
        UNION
        SELECT t.id FROM asset_transactions asset CROSS JOIN transactions t
        WHERE asset.activity IN ({OWNER_ASSET_ACTIVITIES}) AND t.id = asset.transaction_id
          AND t.transaction_state = 'posted' AND t.transaction_date BETWEEN :start AND :end
    )
"""
OWNER_ALLOCATIONS = f"""
    owner_allocations AS (
        SELECT t.id, {REPORT_AMOUNT} AS amount, c.name AS category, s.position, asset.activity AS asset_activity,
               s.equity_account_id AS split_equity_id
        FROM candidates CROSS JOIN transactions t JOIN accounts a ON a.id = t.account_id
        LEFT JOIN transaction_splits s ON s.transaction_id = t.id
        JOIN categories c ON c.id = {REPORT_CATEGORY_ID}
        LEFT JOIN asset_transactions asset ON asset.transaction_id = t.id
        WHERE t.id = candidates.id AND {BUSINESS_ROLE} = 'owner_equity'
          AND c.is_system = 0 AND c.name COLLATE NOCASE NOT IN ('Transfer', 'Balance Adjustment')
          AND (a.business_role IS NOT 'owner_reimbursements' OR t.amount != 0 OR {REPORT_AMOUNT} > 0)
          AND t.transfer_group IS NULL
          AND NOT EXISTS (SELECT 1 FROM split_transfer_links WHERE counterpart_id = t.id)
          AND NOT EXISTS (SELECT 1 FROM split_transfer_links WHERE transaction_id = t.id AND position = s.position)
    )
"""
OWNER_CAPITAL_ALLOCATIONS = f"{OWNER_CAPITAL_CANDIDATES}, {OWNER_ALLOCATIONS}"


def validate_owner_allocation(amount: int, role: str | None) -> None:
    if not _valid_owner_allocation(amount, role):
        raise ValueError("Owner-funded entries require owner equity credits and expense or tax review debits.")


def _valid_owner_allocation(amount: int, role: str | None) -> bool:
    return role == "owner_equity" if amount > 0 else amount < 0 and role in OWNER_EXPENSE_ROLES


@dataclass(frozen=True)
class ProfitAndLoss:
    summary: ReportResult
    detail: ReportResult
    review_count: int


class OwnerEquityActivity(Enum):
    DIRECT = "Direct Contributions"
    NON_CASH_CONTRIBUTION = "Non-Cash Contributions"
    FUNDED_EXPENSE = "Owner-Funded Expenses"
    DRAW = "Owner Draws"
    NON_CASH_DRAW = "Non-Cash Owner Draws"

    @classmethod
    def for_line(cls, line: Row) -> OwnerEquityActivity:
        if line["asset_activity"] == "contribution" or line["is_prepaid_contribution"]:
            return cls.NON_CASH_CONTRIBUTION

        if line["asset_activity"] == "owner_draw":
            return cls.NON_CASH_DRAW

        if line["amount"] < 0:
            return cls.DRAW

        if line["account_role"] == "owner_reimbursements" and line["entry_amount"] == 0:
            return cls.FUNDED_EXPENSE

        return cls.DIRECT


@dataclass(frozen=True)
class OwnerCapitalReport:
    opening: int
    summary: ReportResult
    detail: ReportResult

    @property
    def closing(self) -> int:
        return self.opening + self.summary.net


class BusinessLedger:
    """Business settings, bookkeeping entries, and reports for one finance database."""

    def __init__(self, finance: FinanceService):
        self.finance = finance
        self.journal = BusinessJournal(self)

    @property
    def connection(self) -> Connection:
        return self.finance.db.connection

    def name(self) -> str | None:
        return self.settings()[0]

    def settings(self) -> tuple[str | None, bool]:
        row = self.connection.execute("SELECT name, default_report FROM business_settings WHERE id = 1").fetchone()
        return (row["name"], bool(row["default_report"])) if row else (None, False)

    def require_configured(self) -> str:
        name = self.name()
        if not name:
            raise ValueError("Configure a business in Manage → Business Setup first.")

        return name

    def default_report_enabled(self) -> bool:
        return self.settings()[1]

    def configure(self, name: str, *, seed_categories: bool = True, default_report: bool = True) -> None:
        name = name.strip()
        if not name:
            raise ValueError("Enter a business name.")

        with self.connection:
            self.connection.execute(
                """INSERT INTO business_settings(id, name, default_report) VALUES (1, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET name = excluded.name,
                       default_report = excluded.default_report""",
                (name, default_report),
            )
            capital = self.connection.execute(
                "INSERT OR IGNORE INTO equity_accounts(id, name) VALUES (?, 'Owner Capital')", (OWNER_CAPITAL_ID,))

            # The initial equity account needs its two categories even without the optional business presets.
            if seed_categories or capital.rowcount:
                self.connection.executemany(
                    """INSERT OR IGNORE INTO categories(name, business_role)
                       SELECT ?, ? WHERE NOT EXISTS (SELECT 1 FROM labels WHERE name = ?)""",
                    [(category, role, category) for category, role in BUSINESS_CATEGORY_DEFAULTS.items()
                        if seed_categories or role == "owner_equity"],
                )

    def equity_accounts(self) -> tuple[Row, ...]:
        return tuple(self.connection.execute("SELECT id, name FROM equity_accounts ORDER BY id"))

    def equity_account_balances(self) -> list[tuple[int, str, int]]:
        """Return posted capital balances over the same dates as the equity registers."""
        rows = self.connection.execute(
            f"""{OWNER_CAPITAL_ALLOCATIONS},
                equity_changes AS (
                    SELECT COALESCE(allocation.split_equity_id, source.equity_account_id, :default_equity) AS account_id,
                           allocation.amount
                    FROM owner_allocations allocation
                    LEFT JOIN equity_sources source ON source.transaction_id = allocation.id
                    UNION ALL
                    SELECT source_id, -amount FROM equity_transfers WHERE transaction_date BETWEEN :start AND :end
                    UNION ALL
                    SELECT destination_id, amount FROM equity_transfers WHERE transaction_date BETWEEN :start AND :end
                ),
                totals AS (
                    SELECT account_id, {_amount_sum_sql('amount', 'balance')}
                    FROM equity_changes GROUP BY account_id
                )
                SELECT equity.id, equity.name, COALESCE(totals.balance_high, 0) AS balance_high,
                       COALESCE(totals.balance_low, 0) AS balance_low
                FROM equity_accounts equity LEFT JOIN totals ON totals.account_id = equity.id
                ORDER BY equity.id""",
            {"start": date.min.isoformat(), "end": date.max.isoformat(), "default_equity": OWNER_CAPITAL_ID},
        )
        return [(row["id"], row["name"], _amount_sum(row, "balance")) for row in rows]

    def equity_account(self, account_id: int) -> Row:
        self.require_configured()
        row = self.connection.execute("SELECT id, name FROM equity_accounts WHERE id = ?", (account_id,)).fetchone()
        if row is None:
            raise ValueError("Choose an existing equity account.")

        return row

    def save_equity_account(self, name: str, account_id: int | None = None) -> int:
        name = name.strip()
        if not name:
            raise ValueError("Enter an equity account name.")

        if name.casefold() == OPENING_EQUITY.name.casefold():
            raise ValueError("Opening Balance Equity is reserved for opening balances.")

        with self.connection.atomic():
            self.require_configured()
            if self.connection.execute("SELECT 1 FROM equity_accounts WHERE name = ? AND id IS NOT ?",
                (name, account_id)).fetchone():
                raise ValueError("An equity account already uses this name.")

            if account_id is None:
                return self.connection.execute("INSERT INTO equity_accounts(name) VALUES (?)", (name,)).lastrowid

            self.equity_account(account_id)
            if account_id == OWNER_CAPITAL_ID:
                raise ValueError("Owner Capital is the default equity account.")

            self.connection.execute("UPDATE equity_accounts SET name = ? WHERE id = ?", (name, account_id))
            return account_id

    def assign_equity_account(self, transaction_id: int, account_id: int) -> None:
        with self.connection.atomic():
            self.equity_account(account_id)
            self._write_equity_assignment(transaction_id, account_id)

    def _write_equity_assignment(self, transaction_id: int, account_id: int) -> None:
        self.connection.execute(
            """INSERT INTO equity_sources(transaction_id, equity_account_id) VALUES (?, ?)
               ON CONFLICT(transaction_id) DO UPDATE SET equity_account_id = excluded.equity_account_id""",
            (transaction_id, account_id),
        )

    def transaction_equity_account(self, transaction_id: int, when: date) -> int:
        row = self.connection.execute(
            f"""{OWNER_CAPITAL_ALLOCATIONS}
                SELECT COALESCE(source.equity_account_id, :default_account) FROM owner_allocations allocation
                LEFT JOIN equity_sources source ON source.transaction_id = allocation.id
                WHERE allocation.id = :transaction AND allocation.amount != 0
                      AND allocation.split_equity_id IS NULL LIMIT 1""",
            {"start": when.isoformat(), "end": when.isoformat(), "transaction": transaction_id,
                "default_account": OWNER_CAPITAL_ID},
        ).fetchone()
        if row is None:
            raise ValueError("Select a posted transaction with an owner-equity category or an unassigned equity split.")

        return row[0]

    def has_equity_postings(self, transaction_ids: list[int]) -> bool:
        placeholders = ",".join("?" for _ in transaction_ids)
        return self.connection.execute(
            f"""WITH candidates AS (
                    SELECT id FROM transactions
                    WHERE id IN ({placeholders}) AND transaction_state = 'posted'
                ), {OWNER_ALLOCATIONS}
                SELECT 1 FROM owner_allocations allocation
                LEFT JOIN equity_sources source ON source.transaction_id = allocation.id
                JOIN equity_accounts equity
                  ON equity.id = COALESCE(allocation.split_equity_id, source.equity_account_id, ?)
                WHERE allocation.amount != 0 LIMIT 1""",
            (*transaction_ids, OWNER_CAPITAL_ID),
        ).fetchone() is not None

    def record_cash_equity(self, account_id: int, equity_id: int, when: date, amount: int, memo: str) -> int:
        if type(amount) is not int or amount == 0 or not -(2**63) < amount < 2**63:
            raise ValueError("Enter a positive amount for the contribution or draw.")

        with self.connection.atomic():
            account = self.connection.execute(
                "SELECT account_type, is_archived, business_role FROM accounts WHERE id = ?", (account_id,),
            ).fetchone()
            if account is None:
                raise ValueError("Account not found.")

            equity = self.equity_account(equity_id)
            if account["account_type"] not in CASH_ACCOUNT_TYPES or account["is_archived"] or account["business_role"]:
                raise ValueError("Choose an active cash or bank account.")

            category_id = self.cash_equity_category(amount)
            transaction = self.connection.execute(
                """INSERT INTO transactions(account_id, transaction_date, payee_id, amount, category_id, memo)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (account_id, when.isoformat(), self.finance._payee_id(equity["name"]), amount, category_id, memo.strip()),
            ).lastrowid
            self._write_equity_assignment(transaction, equity_id)
            return transaction

    def transfer_equity(self, source_id: int, destination_id: int, when: date, amount: int, memo: str, *,
        entry_id: int | None = None) -> int:
        if source_id == destination_id:
            raise ValueError("Choose two different equity accounts.")

        if type(amount) is not int or not 0 < amount < 2**63:
            raise ValueError("Enter a positive amount for the reclassification.")

        with self.connection.atomic():
            self.equity_account(source_id)
            self.equity_account(destination_id)
            arguments = (when.isoformat(), source_id, destination_id, amount, memo.strip())
            if entry_id is not None:
                self.equity_transfer(entry_id)
                self.connection.execute("""UPDATE equity_transfers
                    SET transaction_date = ?, source_id = ?, destination_id = ?, amount = ?, memo = ? WHERE id = ?""",
                    (*arguments, entry_id))
                return entry_id

            return self.connection.execute(
                """INSERT INTO equity_transfers(transaction_date, source_id, destination_id, amount, memo)
                   VALUES (?, ?, ?, ?, ?)""", arguments,
            ).lastrowid

    def equity_transfer(self, entry_id: int) -> Row:
        self.require_configured()
        row = self.connection.execute("SELECT * FROM equity_transfers WHERE id = ?", (entry_id,)).fetchone()
        if row is None:
            raise ValueError("Equity reclassification not found.")

        return row

    def delete_equity_transfer(self, entry_id: int) -> None:
        with self.connection.atomic():
            self.equity_transfer(entry_id)
            self.connection.execute("DELETE FROM equity_transfers WHERE id = ?", (entry_id,))

    def category_roles(self) -> list[tuple[int, str, str | None]]:
        return [
            (row["id"], row["name"], row["business_role"])
            for row in self.connection.execute(
                """SELECT id, name, CASE WHEN name = 'Loan Principal' COLLATE NOCASE THEN 'non_operating'
                       ELSE COALESCE(extra.role, business_role) END AS business_role FROM categories
                   LEFT JOIN category_roles_extra extra ON extra.category_id = categories.id
                   WHERE is_system = 0 ORDER BY name COLLATE NOCASE"""
            )
            if row["name"].casefold() not in SYSTEM_CATEGORY_NAMES
        ]

    def set_category_roles(self, roles: dict[int, str | None]) -> None:
        if not roles:
            return

        if any(role not in BUSINESS_CATEGORY_ROLES for role in roles.values()):
            raise ValueError("Choose a valid business reporting role.")

        with self.connection.atomic():
            current = {key: (name, role) for key, name, role in self.category_roles()}
            if roles.keys() - current.keys():
                raise ValueError("The selected categories must be ordinary categories.")

            for category_id, role in roles.items():
                name, previous_role = current[category_id]
                if role == previous_role:
                    continue
                if name.casefold() == "loan principal":
                    raise ValueError("Link principal to a loan instead of assigning it a reporting role.")

                if self.connection.execute("SELECT 1 FROM parties WHERE default_category=? COLLATE NOCASE LIMIT 1",
                        (name,)).fetchone():
                    raise ValueError(f"Change the customer or vendor default category before reassigning {name}.")

                if self.connection.execute("""SELECT 1 FROM journal_adjustments entry
                    JOIN transaction_splits s ON s.transaction_id=entry.transaction_id
                    WHERE s.category_id=? LIMIT 1""", (category_id,)).fetchone():
                    raise ValueError(f"{name} is used by a posted journal adjustment and must keep its business role.")

                if role not in OWNER_EXPENSE_ROLES and self.connection.execute("""SELECT 1
                    FROM prepaid_expense_allocations allocation WHERE category_id = ? AND posting_id IS NULL
                      AND NOT EXISTS (SELECT 1 FROM journal_adjustments WHERE reverses = allocation.purchase_id)
                    LIMIT 1""", (category_id,)).fetchone():
                    raise ValueError(f"{name} is used by a prepaid expense and must keep an expense or tax review role.")

                if self.connection.execute("""SELECT 1 FROM documents d JOIN transactions t ON t.id=d.transaction_id
                    WHERE t.category_id=? AND (CASE d.kind WHEN 'invoice' THEN 'income' ELSE 'expense' END) IS NOT ?
                    LIMIT 1""", (category_id, role)).fetchone():
                    raise ValueError(f"{name} is used by posted invoices or bills and must keep its business role.")

                if self.connection.execute("""SELECT 1 FROM document_lines WHERE category_id=:category
                    UNION ALL SELECT 1 FROM document_payments p JOIN transactions t ON t.id=p.transaction_id
                    WHERE t.category_id=:category LIMIT 1""", {"category": category_id}).fetchone():
                    raise ValueError(f"{name} is used by posted documents and must keep its business role.")

                if role not in {None, "expense", "other_expense", "tax_review"} and self.connection.execute(
                    """SELECT 1 FROM asset_events e JOIN transactions t ON t.id=e.transaction_id
                       LEFT JOIN transaction_splits s ON s.transaction_id=t.id AND s.position=e.split_index
                       WHERE (e.kind='repair' OR (e.kind IN ('acquisition', 'refund') AND e.account_id IS NULL))
                           AND COALESCE(s.category_id, t.category_id)=? LIMIT 1""", (category_id,)
                ).fetchone():
                    raise ValueError(f"{name} is used by tracked property and must keep an expense role.")

                if previous_role == "owner_equity" and self.connection.execute(
                    """SELECT 1 FROM transaction_splits WHERE category_id = ? AND equity_account_id IS NOT NULL
                       UNION ALL
                       SELECT 1 FROM equity_sources source JOIN transactions t ON t.id = source.transaction_id
                       LEFT JOIN asset_transactions asset ON asset.transaction_id = t.id
                       LEFT JOIN transaction_splits split ON split.transaction_id = t.id
                       WHERE t.transfer_group IS NULL AND asset.transaction_id IS NULL
                             AND COALESCE(split.category_id, t.category_id) = ? LIMIT 1""",
                    (category_id, category_id),
                ).fetchone():
                    raise ValueError(f"{name} has transactions assigned to an equity account. "
                        "Recategorize those transactions before changing this category's business role.")

                allocations = self.connection.execute(
                    """SELECT DISTINCT CASE WHEN s.amount > 0 THEN 1 ELSE -1 END AS direction
                       FROM transaction_splits s
                       JOIN transactions t ON t.id = s.transaction_id
                       JOIN accounts a ON a.id = t.account_id
                       WHERE s.category_id = ? AND t.amount = 0
                         AND a.business_role = 'owner_reimbursements'""",
                    (category_id,),
                )
                for allocation in allocations:
                    validate_owner_allocation(allocation["direction"], role)

                extra = role in OTHER_PROFIT_ROLES
                self.connection.execute("DELETE FROM category_roles_extra WHERE category_id = ?", (category_id,))
                self.connection.execute("UPDATE categories SET business_role = ? WHERE id = ?",
                    ("non_operating" if extra else role, category_id))
                if extra:
                    self.connection.execute("INSERT INTO category_roles_extra(category_id, role) VALUES (?, ?)",
                        (category_id, role))

    def add_marketplace_account(self, name: str) -> int:
        name = name.strip()
        if not name:
            raise ValueError("Enter a marketplace account name.")

        with self.connection.atomic():
            self.require_configured()
            cursor = self.connection.execute(
                """INSERT INTO accounts(name, account_type, business_role)
                   VALUES (?, 'Other', 'marketplace')""",
                (name,),
            )

        return int(cursor.lastrowid)

    def record_owner_paid_expense(self, paid_on: date, payee: str, amount: int, category_id: int, memo: str = "", *,
        reimburse: bool = False, receipt: Path | None = None, equity_id: int | None = None) -> int:
        if type(amount) is not int or not 0 < amount < 2**63:
            raise ValueError("Enter a positive expense amount.")

        if not payee.strip():
            raise ValueError("Enter a vendor.")

        attachment = None
        if receipt:
            self.require_configured()
            attachment = self.finance._read_attachment(receipt)

        with self.connection.atomic():
            self.require_configured()
            account = self.get_or_add_owner_reimbursement_account()
            category = self.connection.execute("SELECT business_role FROM categories WHERE id = ? AND is_system = 0 AND name != 'Loan Principal' COLLATE NOCASE",
                (category_id,)).fetchone()
            if category is None or category["business_role"] not in OWNER_EXPENSE_ROLES:
                raise ValueError("Choose an operating expense or tax review category.")

            payee_id = self.finance._payee_id(payee)
            cursor = self.connection.execute(
                """INSERT INTO transactions(account_id, transaction_date, payee_id, amount,
                                             category_id, memo)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (account, paid_on.isoformat(), payee_id, -amount if reimburse else 0, category_id, memo.strip()),
            )
            transaction_id = int(cursor.lastrowid)
            if not reimburse:
                funding_id = self._owner_funding_category()
                self.connection.executemany(
                    """INSERT INTO transaction_splits(transaction_id, position, category_id, amount)
                       VALUES (?, ?, ?, ?)""",
                    [(transaction_id, 0, category_id, -amount), (transaction_id, 1, funding_id, amount)],
                )
                if equity_id is not None:
                    self.assign_equity_account(transaction_id, equity_id)

            if attachment:
                self.finance._insert_attachment(transaction_id, attachment)

        return transaction_id

    def get_or_add_owner_reimbursement_account(self) -> int:
        with self.connection.atomic():
            self.require_configured()
            account = self.connection.execute(
                "SELECT id, is_archived FROM accounts WHERE business_role = 'owner_reimbursements'"
            ).fetchone()
            if account is None:
                new_account = self.connection.execute(
                    """INSERT INTO accounts(name, account_type, business_role)
                       VALUES ('Owner Reimbursements', 'Other', 'owner_reimbursements')
                       ON CONFLICT(name) DO NOTHING"""
                )
                if not new_account.rowcount:
                    raise ValueError("Rename the existing Owner Reimbursements account to free that name.")

                return int(new_account.lastrowid)

            if account["is_archived"]:
                raise ValueError("Restore the Owner Reimbursements account before recording an expense.")

            return account["id"]

    def _owner_funding_category(self) -> int:
        return self._owner_category(("Owner Contributions", "Owner-Funded Expenses"))

    def cash_equity_category(self, amount: int) -> int:
        names = (("Owner Contributions", "Owner-Funded Expenses", "Cash Owner Contributions") if amount > 0
            else ("Owner Draws", "Cash Owner Draws"))
        return self._owner_category(names, allow_suffix=True)

    def _owner_category(self, names: tuple[str, ...], *, allow_suffix: bool = False) -> int:
        candidates = chain(names, (f"{names[-1]} ({number})" for number in count(2))) if allow_suffix else names
        select_category = """SELECT id FROM categories WHERE name = ? AND is_system = 0
                             AND business_role = 'owner_equity'"""
        for name in candidates:
            row = self.connection.execute(select_category, (name,)).fetchone()
            if row:
                return row["id"]

            inserted = self.connection.execute(
                """INSERT OR IGNORE INTO categories(name, business_role)
                   SELECT ?, 'owner_equity' WHERE NOT EXISTS (
                       SELECT 1 FROM labels WHERE name = ?
                   )""",
                (name, name),
            )
            if inserted.rowcount:
                return inserted.lastrowid

            row = self.connection.execute(select_category, (name,)).fetchone()
            if row:
                return row["id"]

        raise ValueError(f"Assign the {names[0]} category the Owner Equity role.")

    def _period_lines(self, start: date, end: date, *, review_only: bool = False,
        posted_only: bool = False, funds: Literal["cash", "marketplace"] | None = None,
        account_id: int | None = None,
        include_detail: bool = True, journal: bool = False, equity_account_id: int | None = None,
        cash_basis: bool = False) -> Cursor:
        validate_date_range(start, end)
        joins = ""
        detail_fields = ""
        split_transfer = """EXISTS (
            SELECT 1 FROM split_transfer_links link
            WHERE link.counterpart_id = t.id OR (link.transaction_id = t.id AND link.position = s.position)
        )"""
        if review_only:
            period = """
                t.transaction_date <= ? AND (
                    t.transaction_date >= ? OR t.transaction_state = 'pending'
                    OR (a.business_role = 'owner_reimbursements' AND t.amount = 0)
                    OR c.name = 'Loan Principal' COLLATE NOCASE
                    OR c.business_role IS NULL OR c.business_role IN ('tax_review', 'non_operating')
                )
                AND (t.transfer_group IS NULL OR t.transaction_state = 'pending')
            """
            dates = (end.isoformat(), start.isoformat())
        else:
            if include_detail:
                detail_fields = ", t.memo"
                if not journal:
                    detail_fields += ", (SELECT COUNT(*) FROM attachments WHERE transaction_id = t.id) AS receipts"

            period = "t.transaction_date BETWEEN ? AND ?"
            dates = (start.isoformat(), end.isoformat())

        period += (" AND t.transaction_state = 'posted'" if posted_only or funds
            else " AND t.transaction_state != 'voided'")
        if account_id is not None:
            period += " AND a.id = ?"
            dates += (account_id,)

        if funds is not None:
            if funds == "cash":
                placeholders = ", ".join("?" for _ in CASH_ACCOUNT_TYPES)
                period += f" AND a.account_type IN ({placeholders}) AND a.business_role IS NULL"
                dates += CASH_ACCOUNT_TYPES
            else:
                period += " AND a.business_role = 'marketplace'"

        if cash_basis:
            paid_types = (*CASH_ACCOUNT_TYPES, "Credit Card")
            placeholders = ", ".join("?" for _ in paid_types)
            period += f"""
                AND (
                    (a.business_role IS NULL AND a.account_type IN ({placeholders}))
                    OR a.business_role IN ('marketplace', 'owner_reimbursements')
                    OR asset.activity IN ('depreciation', 'amortization', 'sale', 'write_off')
                    OR property.kind = 'trade_allowance'
                    OR EXISTS (SELECT 1 FROM prepaid_expense_allocations prepaid WHERE prepaid.posting_id =
                        COALESCE((SELECT reverses FROM journal_adjustments WHERE transaction_id = t.id), t.id))
                    OR (
                        EXISTS (SELECT 1 FROM journal_adjustments adj WHERE adj.transaction_id = t.id)
                        AND EXISTS (SELECT 1 FROM split_transfer_links l WHERE l.transaction_id = t.id)
                        AND NOT EXISTS (
                            SELECT 1 FROM split_transfer_links l JOIN transactions peer ON peer.id = l.counterpart_id
                            JOIN accounts destination ON destination.id = peer.account_id
                            WHERE l.transaction_id = t.id AND (destination.business_role IS NOT NULL
                                OR destination.account_type NOT IN ({placeholders}))
                        )
                        AND NOT EXISTS (SELECT 1 FROM transaction_splits offset
                            JOIN categories equity_category ON equity_category.id = offset.category_id
                            WHERE offset.transaction_id = t.id AND equity_category.business_role = 'owner_equity')
                    )
                )
                AND NOT EXISTS (SELECT 1 FROM document_payments payment WHERE payment.transaction_id = t.id)
                AND NOT EXISTS (SELECT 1 FROM document_payments payment WHERE payment.transfer_group = t.transfer_group)
            """
            dates += paid_types * 2

        if funds is not None or journal:
            detail_fields += """, other.transaction_date AS counterpart_date,
                other.transaction_state AS counterpart_state, destination.account_type AS counterpart_type,
                destination.business_role AS counterpart_role"""
            split_transfer = "source_link.counterpart_id IS NOT NULL OR counterpart_link.transaction_id IS NOT NULL"
            joins = """
               LEFT JOIN split_transfer_links source_link
                 ON source_link.transaction_id = t.id AND source_link.position = s.position
               LEFT JOIN split_transfer_links counterpart_link ON counterpart_link.counterpart_id = t.id
               LEFT JOIN transactions other ON other.id = COALESCE(
                   source_link.counterpart_id, counterpart_link.transaction_id,
                   CASE WHEN t.transfer_group IS NOT NULL THEN (
                       SELECT CASE WHEN COUNT(*) = 1 AND MIN(peer.account_id) != t.account_id
                                       AND MIN(peer.amount) = -t.amount THEN MIN(peer.id) END
                       FROM transactions peer
                       WHERE peer.transfer_group = t.transfer_group AND peer.id != t.id
                   ) END)
               LEFT JOIN accounts destination ON destination.id = other.account_id"""

        if funds == "cash":
            detail_fields += """, COALESCE(other_asset.activity, (
                SELECT 'purchase' FROM asset_events e WHERE e.transaction_id = other.id
                    AND e.account_id IS NOT NULL AND e.kind IN ('acquisition', 'improvement', 'refund')
                    AND (e.split_index IS NULL OR e.split_index = counterpart_link.position) LIMIT 1
            )) AS counterpart_asset_activity"""
            joins += " LEFT JOIN asset_transactions other_asset ON other_asset.transaction_id = other.id"

        if journal:
            detail_fields += """, a.account_type, c.id AS category_id, destination.id AS counterpart_account_id,
                equity.id AS equity_account_id, equity.name AS equity_account_name,
                destination.name AS counterpart_account, other.id AS counterpart_id,
                t.transfer_group IS NOT NULL AS has_transfer_group, s.position IS NOT NULL AS has_splits,
                other.transfer_group IS NOT NULL AS counterpart_has_transfer_group,
                CASE WHEN other.id IS NOT NULL THEN EXISTS (
                    SELECT 1 FROM transaction_splits peer_split WHERE peer_split.transaction_id = other.id
                ) ELSE 0 END AS counterpart_has_splits,
                CASE WHEN other.id IS NOT NULL THEN EXISTS (
                    SELECT 1 FROM split_transfer_links peer_link WHERE peer_link.counterpart_id = other.id
                ) ELSE 0 END AS counterpart_is_split_child,
                source_link.counterpart_id IS NOT NULL AS is_split_source,
                counterpart_link.transaction_id IS NOT NULL AS is_split_counterpart,
                COALESCE(other_split.amount, other.amount) AS counterpart_amount"""
            joins += """
               LEFT JOIN transaction_splits other_split ON other_split.transaction_id = counterpart_link.transaction_id
                   AND other_split.position = counterpart_link.position
               LEFT JOIN equity_sources equity_source ON equity_source.transaction_id = t.id
               LEFT JOIN equity_accounts equity ON equity.id = COALESCE(s.equity_account_id,
                   equity_source.equity_account_id)"""

        # Visit each account's date range through the ledger's account/date index.
        query_prefix = ""
        ledger_tables = "accounts a CROSS JOIN transactions t"
        parameters: tuple | dict = dates
        if equity_account_id is not None:
            query_prefix = f"""{OWNER_CAPITAL_CANDIDATES},
                selected_equity AS (
                    SELECT candidates.id FROM candidates
                    LEFT JOIN equity_sources source ON source.transaction_id = candidates.id
                    WHERE COALESCE(source.equity_account_id, :default_equity) = :equity_account
                       OR EXISTS (SELECT 1 FROM transaction_splits split WHERE split.transaction_id = candidates.id
                                  AND split.equity_account_id = :equity_account)
                )"""
            ledger_tables = ("selected_equity selected CROSS JOIN transactions t ON t.id = selected.id "
                "JOIN accounts a ON a.id = t.account_id")
            period = "t.transaction_state = 'posted'"
            parameters = {"start": start.isoformat(), "end": end.isoformat(), "default_equity": OWNER_CAPITAL_ID,
                "equity_account": equity_account_id}

        return self.connection.execute(
            f"""{query_prefix}
               SELECT t.id, t.account_id, t.transaction_date, a.name AS account, p.name AS payee,
                      a.business_role AS account_role, t.amount AS entry_amount,
                      COALESCE(s.amount, t.amount) AS amount, c.name AS category,
                      {PROPERTY_ROLE} AS business_role, c.is_system,
                      CASE WHEN asset.activity IS NOT NULL THEN asset.activity
                           WHEN {PROPERTY_SALE} THEN 'sale'
                           WHEN property.kind IN ('acquisition', 'improvement', 'refund')
                               AND property.account_id IS NOT NULL THEN 'purchase'
                           END AS asset_activity,
                      CASE WHEN {split_transfer} THEN 'split' ELSE t.transfer_group END AS transfer_group,
                      t.transaction_state, t.is_tax_related
                      {detail_fields}
               FROM {ledger_tables}
               JOIN payees p ON p.id = t.payee_id
               LEFT JOIN transaction_splits s ON s.transaction_id = t.id
               JOIN categories c ON c.id = COALESCE(s.category_id, t.category_id)
               LEFT JOIN asset_transactions asset ON asset.transaction_id = t.id
               LEFT JOIN asset_events property ON property.id = (
                   SELECT e.id FROM asset_events e WHERE e.transaction_id = t.id
                       AND (e.split_index IS NULL OR e.split_index = s.position) AND e.kind != 'note'
                   ORDER BY e.id LIMIT 1)
               {joins}
               WHERE t.account_id = a.id AND {period}
               ORDER BY t.transaction_date, t.id, s.position""",
            parameters,
        )

    def _review_reason(self, line: Row) -> str | None:
        if line["transaction_state"] == "pending":
            return "Pending"

        if line["transfer_group"] is not None:
            return None

        if line["category"].casefold() == "transfer":
            return "Unlinked transfer"

        if line["is_system"] or line["category"].casefold() in SYSTEM_CATEGORY_NAMES:
            return "System adjustment"

        if (
            line["account_role"] == "owner_reimbursements"
            and line["entry_amount"] == 0
            and not _valid_owner_allocation(line["amount"], line["business_role"])
        ):
            return "Invalid owner allocation"

        if line["category"].casefold() == "loan principal" and not line["asset_activity"]:
            return "Link principal to a loan"

        if line["business_role"] == "non_operating" and line["asset_activity"] not in {"sale", "write_off"}:
            return "Classify other activity"

        if line["business_role"] == "tax_review":
            return "Tax review"

        if line["business_role"] is None:
            return "Unassigned category role"

        return None

    @staticmethod
    def _profit_role(line: Row, reason: str | None) -> str | None:
        """Apply the same inclusion rules to period and monthly profit."""
        if reason or line["transfer_group"] is not None:
            return None

        role = line["business_role"]
        if role in OPERATING_SECTIONS or role in OTHER_PROFIT_ROLES:
            return role
        if line["asset_activity"] in {"sale", "write_off"}:
            return "non_operating"
        return None

    def profit_and_loss(self, start: date, end: date) -> ProfitAndLoss:
        lines = ((line, self._review_reason(line), None) for line in self._period_lines(start, end))
        return self._profit_report(lines)

    def cash_basis_profit_and_loss(self, start: date, end: date) -> ProfitAndLoss:
        from .cash_basis import profit_lines

        validate_date_range(start, end)
        with self.connection.read_snapshot():
            return self._profit_report(profit_lines(self, start, end))

    def _profit_report(self, lines: Iterable[tuple[Row | dict, str | None, str | None]]) -> ProfitAndLoss:
        totals: dict[str, dict[str, int]] = {role: defaultdict(int) for role in OPERATING_SECTIONS}
        tax_review: dict[str, int] = defaultdict(int)
        non_operating_assets: dict[str, int] = defaultdict(int)
        other_activity = defaultdict(int)
        excluded = defaultdict(int)
        details = []
        included_ids = set()
        review_ids = set()
        for line, reason, treatment in lines:
            role = line["business_role"]
            if reason:
                review_ids.add(line["id"])
                if reason != "Pending":
                    excluded["Positive amounts" if line["amount"] > 0 else "Negative amounts"] += line["amount"]

            if reason == "Tax review":
                tax_review[line["category"]] += line["amount"]

            profit_role = self._profit_role(line, reason)
            if profit_role is not None:
                included_ids.add(line["id"])
                if profit_role in OPERATING_SECTIONS:
                    totals[profit_role][line["category"]] += line["amount"]
                elif profit_role == "non_operating":
                    non_operating_assets[line["category"]] += line["amount"]
                else:
                    other_activity[profit_role, line["category"]] += line["amount"]

            treatment = reason or treatment
            if not treatment and line["transfer_group"] is not None:
                treatment = {"purchase": "Capitalized Asset Purchase", "sale": "Asset Sale Proceeds"}.get(
                    line["asset_activity"], "Internal Transfer")

            details.append(
                (str(line["id"]), line["transaction_date"], line["account"], line["payee"], line["category"],
                    cents_to_dollars(line["amount"]), treatment or BUSINESS_CATEGORY_ROLES[role],
                    str(line["receipts"]), line["memo"])
            )

        section_totals = {role: sum(amounts.values()) for role, amounts in totals.items()}
        revenue = section_totals["income"] + section_totals["sales_return"]
        expenses = section_totals["expense"]
        net = revenue + expenses
        rows = []
        for role, section in OPERATING_SECTIONS.items():
            if role == "expense":
                rows.append(("Result", "Net Revenue", cents_to_dollars(revenue)))
            rows.extend((section, category, cents_to_dollars(amount)) for category,
                amount in sorted(totals[role].items(), key=lambda item: item[0].casefold()))
            rows.append((section, "Subtotal", cents_to_dollars(section_totals[role])))

        rows.append(("Result", "Operating Profit / Loss", cents_to_dollars(net)))
        rows.extend(("Non-Operating Asset Activity", category, cents_to_dollars(amount)) for category,
            amount in sorted(non_operating_assets.items()))
        rows.extend((BUSINESS_CATEGORY_ROLES[role], category, cents_to_dollars(amount))
            for (role, category), amount in sorted(other_activity.items()))
        net += sum(non_operating_assets.values()) + sum(other_activity.values())
        rows.append(("Result", "Net Profit / Loss", cents_to_dollars(net)))
        warning = ""
        if review_ids:
            warning = f"Provisional · Transactions to review {len(review_ids)}"
            rows.append(("Provisional", "Transactions to review", str(len(review_ids))))
            rows.extend(("Excluded posted activity", label, cents_to_dollars(amount))
                for label, amount in sorted(excluded.items()))
        rows.extend(("Tax Review", category, cents_to_dollars(amount)) for category,
            amount in sorted(tax_review.items(), key=lambda item: item[0].casefold()))
        report = ReportResult(("Section", "Category", "Amount"), tuple(rows), len(included_ids), revenue, -expenses,
            net, warning=warning)
        detail = ReportResult(
            ("Transaction ID", "Date", "Account", "Payee", "Category", "Amount", "Treatment", "Receipts", "Memo"),
            tuple(details), len({row[0] for row in details}), revenue, -expenses, net, warning=warning)
        return ProfitAndLoss(report, detail, len(review_ids))

    @staticmethod
    def _operating_line(line: Row, reason: str | None) -> bool:
        return reason is None and line["transfer_group"] is None and line["business_role"] in OPERATING_SECTIONS

    def owner_capital_balance(self, through: date) -> int:
        row = self.connection.execute(
            f"{OWNER_CAPITAL_ALLOCATIONS} SELECT {_amount_sum_sql('amount', 'capital')} FROM owner_allocations",
            {"start": date.min.isoformat(), "end": through.isoformat()},
        ).fetchone()
        return _amount_sum(row, "capital")

    def owner_capital_report(self, start: date, end: date) -> OwnerCapitalReport:
        validate_date_range(start, end)
        with self.connection.read_snapshot():
            opening = self.owner_capital_balance(start - timedelta(days=1)) if start > date.min else 0
            summary, detail = self.owner_equity(start, end)

        return OwnerCapitalReport(opening, summary, detail)

    def owner_equity(self, start: date, end: date) -> tuple[ReportResult, ReportResult]:
        validate_date_range(start, end)
        always_show = (OwnerEquityActivity.DIRECT, OwnerEquityActivity.FUNDED_EXPENSE, OwnerEquityActivity.DRAW)
        totals = dict.fromkeys(always_show, 0)
        details = []
        transaction_ids = set()
        lines = self.connection.execute(
            f"""{OWNER_CAPITAL_ALLOCATIONS}
                SELECT allocation.*, t.transaction_date, a.name AS account, a.business_role AS account_role,
                       t.amount AS entry_amount, p.name AS payee, t.memo,
                       COALESCE(equity.name, :default_equity) AS equity_account,
                       EXISTS (SELECT 1 FROM prepaid_expense_allocations prepaid WHERE prepaid.purchase_id =
                           COALESCE((SELECT reverses FROM journal_adjustments WHERE transaction_id = t.id), t.id))
                           AS is_prepaid_contribution,
                       (SELECT COUNT(*) FROM attachments WHERE transaction_id = t.id) AS receipts
                FROM owner_allocations allocation JOIN transactions t ON t.id = allocation.id
                JOIN accounts a ON a.id = t.account_id JOIN payees p ON p.id = t.payee_id
                LEFT JOIN equity_sources source ON source.transaction_id = allocation.id
                LEFT JOIN equity_accounts equity ON equity.id = COALESCE(allocation.split_equity_id,
                    source.equity_account_id)
                ORDER BY t.transaction_date, t.id, allocation.position""",
            {"start": start.isoformat(), "end": end.isoformat(), "default_equity": OWNER_CAPITAL.name},
        )
        for line in lines:
            amount = line["amount"]
            activity = OwnerEquityActivity.for_line(line)
            totals[activity] = totals.get(activity, 0) + amount
            transaction_ids.add(line["id"])
            details.append((str(line["id"]), line["transaction_date"], line["account"], line["payee"], line["category"],
                activity.value, cents_to_dollars(amount), str(line["receipts"]), line["memo"], line["equity_account"]))

        net = sum(totals.values())
        draws = -totals[OwnerEquityActivity.DRAW] - totals.get(OwnerEquityActivity.NON_CASH_DRAW, 0)
        contributions = net + draws
        activity_totals = tuple(
            (activity.value, totals[activity]) for activity in OwnerEquityActivity if activity in totals
        )
        activity_totals += (("Net Owner Equity Activity", net),)
        transaction_count = len(transaction_ids)
        rows = tuple((activity, cents_to_dollars(amount)) for activity, amount in activity_totals)
        summary = ReportResult(("Activity", "Amount"), rows, transaction_count, contributions, draws, net,
            series=activity_totals if transaction_count else ())
        detail = ReportResult(
            ("Transaction ID", "Date", "Account", "Payee", "Category", "Activity", "Amount", "Receipts", "Memo",
                "Equity Account"),
            tuple(details), transaction_count, contributions, draws, net)
        return summary, detail

    def month_end_review(self, start: date, end: date) -> ReportResult:
        # Register balances, outstanding documents and exceptions must share a cutoff.
        with self.connection.read_snapshot():
            return self._month_end_review(start, end)

    def _month_end_review(self, start: date, end: date) -> ReportResult:
        from .prepaid_expenses import unposted

        validate_date_range(start, end)
        activity = _amount_sum_sql("CASE WHEN t.transaction_state = 'posted' THEN t.amount ELSE 0 END", "activity")
        accounts = self.connection.execute(
            f"""SELECT a.id, a.name, a.business_role, a.account_type, a.is_archived,
                      CASE WHEN a.opening_date > ? THEN 0 ELSE a.opening_balance END AS opening,
                      {activity}, MAX(t.transaction_date) AS latest,
                      (SELECT MAX(r.statement_date) FROM reconciliations r
                       WHERE r.account_id = a.id AND r.statement_date <= ?) AS reconciled_through,
                      COUNT(CASE WHEN t.transaction_state = 'posted'
                          AND NOT EXISTS (
                              SELECT 1 FROM reconciliation_transactions rt
                              JOIN reconciliations r ON r.id = rt.reconciliation_id
                              WHERE rt.transaction_id = t.id AND r.account_id = a.id
                                AND r.statement_date <= ?
                          ) THEN 1 END) AS unreconciled
               FROM accounts a LEFT JOIN transactions t
                 ON t.account_id = a.id AND t.transaction_date <= ?
               GROUP BY a.id
               ORDER BY a.name COLLATE NOCASE""",
            (end.isoformat(),) * 4,
        )
        rows = []
        open_items = defaultdict(int)
        documents = self.finance.documents
        open_docs = documents.list(as_of=end, open_only=True)
        for doc in open_docs:
            open_items[doc.ledger_account_id] += doc.balance if doc.kind == "invoice" else -doc.balance
        advances = documents.unapplied(end)
        for advance in advances:
            sign = 1 if advance["kind"] == "invoice" else -1
            open_items[advance["ledger_account_id"]] -= sign * advance["balance"]
        payment_issues = list(documents.payment_review(start, end, open_docs, advances))
        rows.extend(payment_issues)
        issue_ids = {int(row[-1]) for row in payment_issues if row[-1]}
        for line in unposted(self, end):
            issue_ids.add(line["purchase_id"])
            rows.append(("Prepaid expense due", line["account"], line["posting_date"],
                f"{line['payee']} · {line['category']}", cents_to_dollars(line["amount"]), str(line["purchase_id"])))

        for account in accounts:
            balance = account["opening"] + _amount_sum(account, "activity")
            if (account["is_archived"] and not balance and not open_items.get(account["id"])
                    and (account["latest"] or "") < start.isoformat()):
                continue
            reconciliation = account["reconciled_through"] or "No statement reconciled"
            account_kind = "Account"
            if account["business_role"] == "owner_reimbursements":
                account_kind = "Owner Reimbursements"
                reconciliation = "Negative balance is owed to owner"
            elif account["business_role"] == "marketplace":
                account_kind = "Marketplace Clearing"

            rows.append((account_kind, account["name"], "", reconciliation, cents_to_dollars(balance), ""))
            if account["business_role"] == "owner_reimbursements":
                continue

            if account["account_type"] in {"Accounts Receivable", "Accounts Payable"}:
                expected = open_items[account["id"]]
                rows[-1] = (account_kind, account["name"], "", f"Open documents less advances {cents_to_dollars(expected)}",
                    cents_to_dollars(balance), "")
                if balance != expected:
                    rows.append(("Document mismatch", account["name"], "", "Register less open documents",
                        cents_to_dollars(balance - expected), ""))
                continue

            if account["account_type"] not in {"Checking", "Savings", "Credit Card", "Loan", "Cash"} and not account["business_role"]:
                rows[-1] = (account_kind, account["name"], "", "Review ledger balance", cents_to_dollars(balance), "")
                continue

            if account["unreconciled"]:
                rows.append(
                    ("Needs reconciliation", account["name"], "",
                        f"{account['unreconciled']:,} posted entries without a statement match", "", "")
                )
            elif (
                not account["is_archived"]
                and account["account_type"] in {"Checking", "Savings", "Credit Card", "Loan"}
                and balance
                and not account["reconciled_through"]
            ):
                rows.append(
                    ("Needs reconciliation", account["name"], "", "Opening balance has no reconciled statement", "", "")
                )

        matched = _amount_sum_sql(
            "CASE WHEN t.transaction_state = 'posted' AND t.transaction_date <= r.statement_date THEN t.amount ELSE 0 END",
            "matched")
        for statement in self.connection.execute(
            f"""SELECT a.name, r.statement_date,
                      CASE WHEN NOT EXISTS (
                          SELECT 1 FROM reconciliations prior
                          WHERE prior.account_id = r.account_id
                            AND (prior.statement_date, prior.id) < (r.statement_date, r.id)
                      ) THEN a.opening_balance ELSE r.opening_balance END AS opening,
                      {matched}, r.ending_balance
               FROM reconciliations r
               JOIN accounts a ON a.id = r.account_id
               LEFT JOIN reconciliation_transactions rt ON rt.reconciliation_id = r.id
               LEFT JOIN transactions t ON t.id = rt.transaction_id
               WHERE r.statement_date <= ?
               GROUP BY r.id
               ORDER BY r.statement_date, a.name COLLATE NOCASE""",
            (end.isoformat(),),
        ):
            difference = statement["opening"] + _amount_sum(statement, "matched") - statement["ending_balance"]
            if not difference:
                continue
            rows.append(
                ("Reconciliation mismatch", statement["name"], statement["statement_date"],
                    "Reconciled entries differ from the statement", cents_to_dollars(difference), "")
            )

        for line in self._period_lines(start, end, review_only=True):
            if reason := self._review_reason(line):
                issue_ids.add(line["id"])
                rows.append(
                    (reason, line["account"], line["transaction_date"], f"{line['payee']} · {line['category']}",
                        cents_to_dollars(line["amount"]), str(line["id"]))
                )

        return ReportResult(("Review", "Account", "Date", "Details / Reconciled Through", "Amount", "Transaction ID"),
            tuple(rows), len(issue_ids), 0, 0, 0)
