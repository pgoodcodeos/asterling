"""Monthly category budgets."""

from __future__ import annotations

import re
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING

from .database import SQLITE_INTEGER_MAX
from .models import SYSTEM_CATEGORY_NAMES

if TYPE_CHECKING:
    from .database import Database
    from .service import FinanceService

_MONTH = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])")


def validate_month(month: str) -> str:
    """Validate and return a canonical YYYY-MM month."""
    if not isinstance(month, str) or _MONTH.fullmatch(month) is None or month[:4] == "0000":
        raise ValueError("Month must be in YYYY-MM format from 0001-01 through 9999-12.")
    return month


@dataclass(frozen=True)
class BudgetRow:
    category: str
    limit: int | None
    spent: int

    @property
    def remaining(self) -> int | None:
        return None if self.limit is None else self.limit - self.spent


@dataclass(frozen=True)
class BudgetSummary:
    rows: tuple[BudgetRow, ...]
    planned: int
    spent: int
    unbudgeted: int

    @property
    def remaining(self) -> int:
        return self.planned - self.spent


class MonthlyBudgets:
    def __init__(self, service: FinanceService):
        self.service = service
        self.db: Database = service.db

    def set_limit(self, month: str, category: str, amount: int) -> None:
        month = validate_month(month)
        if type(amount) is not int or not 0 <= amount <= SQLITE_INTEGER_MAX:
            raise ValueError("Budget limit must be a nonnegative integer number of cents.")
        with self.db.connection.atomic():
            category_id = self._category_id(category)
            self.db.connection.execute(
                """INSERT INTO monthly_budgets(month, category_id, amount) VALUES (?, ?, ?)
                   ON CONFLICT(month, category_id) DO UPDATE SET amount=excluded.amount
                   WHERE amount != excluded.amount""",
                (month, category_id, amount),
            )

    def remove_limit(self, month: str, category: str) -> None:
        month = validate_month(month)
        with self.db.connection.atomic():
            category_id = self._category_id(category)
            self.db.connection.execute("DELETE FROM monthly_budgets WHERE month=? AND category_id=?",
                (month, category_id))

    def get_limit(self, month: str, category: str) -> int | None:
        month = validate_month(month)
        with self.db.connection.read_snapshot():
            category_id = self._category_id(category)
            row = self.db.connection.execute(
                "SELECT amount FROM monthly_budgets WHERE month=? AND category_id=?", (month, category_id)
            ).fetchone()
            return None if row is None else int(row["amount"])

    def copy_previous(self, month: str) -> int:
        month = validate_month(month)
        start = date.fromisoformat(f"{month}-01")
        if start == date.min:
            return 0
        previous = (start - timedelta(days=1)).isoformat()[:7]
        with self.db.connection.atomic():
            cursor = self.db.connection.execute(
                """INSERT INTO monthly_budgets(month, category_id, amount)
                   SELECT ?, category_id, amount FROM monthly_budgets WHERE month=?
                   ON CONFLICT(month, category_id) DO NOTHING""", (month, previous))
            return cursor.rowcount

    def summary(self, month: str) -> BudgetSummary:
        month = validate_month(month)
        start = date.fromisoformat(f"{month}-01")
        end = start.replace(day=monthrange(start.year, start.month)[1])
        with self.db.connection.read_snapshot():
            limits = dict(self.db.connection.execute(
                """SELECT c.name, b.amount FROM monthly_budgets b
                   JOIN categories c ON c.id=b.category_id WHERE b.month=?""", (month,)))
            spent = dict(self.service.breakdown(None, "category", start=start, end=end))

        categories = sorted(limits.keys() | spent.keys(), key=str.casefold)
        rows = []
        planned = total_spent = unbudgeted = 0
        for category in categories:
            limit = limits.get(category)
            category_spent = spent.get(category, 0)
            rows.append(BudgetRow(category, limit, category_spent))
            planned += limit or 0
            total_spent += category_spent
            if limit is None:
                unbudgeted += category_spent
        return BudgetSummary(tuple(rows), planned, total_spent, unbudgeted)

    def _category_id(self, category: str) -> int:
        if not isinstance(category, str) or not category.strip():
            raise ValueError("Choose a category.")
        row = self.db.connection.execute(
            "SELECT id, name, is_system FROM categories WHERE name=? COLLATE NOCASE", (category.strip(),)
        ).fetchone()
        if row is None:
            raise ValueError("Category not found.")
        if row["is_system"] or row["name"].casefold() in SYSTEM_CATEGORY_NAMES:
            raise ValueError("System categories cannot have budgets.")
        return int(row["id"])
