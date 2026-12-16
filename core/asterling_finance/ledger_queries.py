"""Read-only ledger searches and reports."""

from __future__ import annotations

from collections import Counter
from datetime import date
from typing import TYPE_CHECKING, Callable, Iterable

from .models import ReportRequest, ReportResult, Transaction, alphabetize_labels, cents_to_decimal, cents_to_dollars

if TYPE_CHECKING:
    from sqlite3 import Row

    from .database import Database, FinanceConnection


# Match the quotient and remainder used by ledger_totals.sql.
LEDGER_AMOUNT_BASE = 1_000_000_000
# Matched deposits and trade allowances must follow the same exclusion as
# conventional asset sales in category-based income and spending reports.
ORDINARY_ACTIVITY = """NOT EXISTS (SELECT 1 FROM asset_transactions asset WHERE asset.transaction_id = t.id)
    AND NOT EXISTS (SELECT 1 FROM asset_events e WHERE e.transaction_id = t.id
        AND e.kind IN ('sale', 'return', 'other', 'trade_in', 'trade_allowance', 'settlement'))"""
ACTIVE_ACCOUNT_IDS = "SELECT id FROM accounts WHERE is_archived = 0"
SPLIT_CATEGORY_NAMES = """(
    SELECT GROUP_CONCAT(name, char(31)) FROM (
        SELECT COALESCE('Account: ' || other.name, 'Equity: ' || equity.name, c.name) AS name
        FROM transaction_splits s JOIN categories c ON c.id = s.category_id
        LEFT JOIN split_transfer_links link ON link.transaction_id = s.transaction_id AND link.position = s.position
        LEFT JOIN transactions counterpart ON counterpart.id = link.counterpart_id
        LEFT JOIN accounts other ON other.id = counterpart.account_id
        LEFT JOIN equity_accounts equity ON equity.id = s.equity_account_id
        WHERE s.transaction_id = t.id ORDER BY s.position
    )
)"""
SPLIT_EQUITY_CATEGORY_NAMES = """(
    SELECT GROUP_CONCAT(c.name, ' ') FROM transaction_splits split JOIN categories c ON c.id = split.category_id
    WHERE split.transaction_id = t.id AND split.equity_account_id IS NOT NULL
)"""
REPORT_SPLIT_JOIN = "LEFT JOIN transaction_splits s ON s.transaction_id = t.id"
REPORT_AMOUNT = "COALESCE(s.amount, t.amount)"
REPORT_CATEGORY_ID = "COALESCE(s.category_id, t.category_id)"
BREAKDOWN_DIMENSIONS = {
    "category": ("c.name", ""),
    "payee": ("p.name", "JOIN payees p ON p.id = t.payee_id"),
    "label": ("l.name", "JOIN transaction_labels tl ON tl.transaction_id = t.id JOIN labels l ON l.id = tl.label_id"),
}


def _amount_sum_sql(amount: str, name: str) -> str:
    """Keep grouped totals exact when their sum exceeds SQLite's integer range."""
    return (
        f"COALESCE(SUM(({amount}) / {LEDGER_AMOUNT_BASE}), 0) AS {name}_high, "
        f"COALESCE(SUM(({amount}) % {LEDGER_AMOUNT_BASE}), 0) AS {name}_low"
    )


def _amount_sum(row: Row, name: str) -> int:
    return row[f"{name}_high"] * LEDGER_AMOUNT_BASE + row[f"{name}_low"]


class LedgerQueries:
    def __init__(self, database: Database):
        self.database = database

    @property
    def connection(self) -> FinanceConnection:
        return self.database.connection

    def balance_history(self, account_ids: Iterable[int]) -> list[tuple[str, int]]:
        ids = list(account_ids)
        if not ids:
            return []

        placeholders = ",".join("?" for _ in ids)
        history: list[tuple[str, int]] = []
        with self.connection.read_snapshot():
            opening = self.connection.execute(
                f"""SELECT {_amount_sum_sql("opening_balance", "opening")}
                    FROM accounts WHERE id IN ({placeholders}) AND opening_date IS NULL""",
                ids,
            ).fetchone()
            balance = _amount_sum(opening, "opening")
            rows = self.connection.execute(
                f"""SELECT transaction_date, {_amount_sum_sql("amount", "activity")} FROM (
                        SELECT transaction_date, amount FROM transactions
                        WHERE account_id IN ({placeholders}) AND transaction_state != 'voided'
                        UNION ALL SELECT opening_date, opening_balance FROM accounts
                        WHERE id IN ({placeholders}) AND opening_date IS NOT NULL AND opening_balance != 0
                    ) GROUP BY transaction_date ORDER BY transaction_date""",
                (*ids, *ids),
            )
            for row in rows:
                balance += _amount_sum(row, "activity")
                history.append((row["transaction_date"], balance))

        return history

    def breakdown(self, account_ids: Iterable[int] | None, dimension: str, income: bool = False, start: date | None = None,
        end: date | None = None) -> list[tuple[str, int]]:
        if dimension not in BREAKDOWN_DIMENSIONS:
            raise ValueError("Unsupported report dimension.")

        if (start is None) != (end is None):
            raise ValueError("Choose both a report start date and end date.")

        if start is not None and end is not None:
            validate_date_range(start, end)

        parameters: list[object] = []
        if account_ids is None:
            account_filter = ACTIVE_ACCOUNT_IDS
        else:
            parameters.extend(account_ids)
            if not parameters:
                return []
            account_filter = ",".join("?" for _ in parameters)

        name_column, dimension_join = BREAKDOWN_DIMENSIONS[dimension]
        operator = ">" if income else "<"
        date_filter = "AND t.transaction_date BETWEEN ? AND ?" if start is not None else ""
        if start is not None and end is not None:
            parameters.extend((start.isoformat(), end.isoformat()))

        rows = self.connection.execute(
            f"""SELECT {name_column} label, {_amount_sum_sql(REPORT_AMOUNT, "total")}
                FROM transactions t {REPORT_SPLIT_JOIN}
                JOIN categories c ON c.id = {REPORT_CATEGORY_ID}
                {dimension_join}
                WHERE t.account_id IN ({account_filter}) AND {REPORT_AMOUNT} {operator} 0
                  AND t.transaction_state != 'voided'
                  AND c.is_system = 0
                  AND {ORDINARY_ACTIVITY}
                  {date_filter}
                GROUP BY {name_column} ORDER BY {name_column} DESC""",
            parameters,
        )
        totals = [(row["label"], abs(_amount_sum(row, "total"))) for row in rows]
        totals.sort(key=lambda item: item[1], reverse=True)
        return totals

    def search_transactions(self, query: str = "", status_filter: str = "All", include_archived: bool = True, *,
        account_ids: Iterable[int] | None = None, start: date | None = None, end: date | None = None,
        minimum_amount: int | None = None, maximum_amount: int | None = None, category: str | None = None,
        label: str | None = None, _report_fields: tuple[str, ...] | None = None, _report_include_transfers: bool = True
    ) -> list[tuple[str, Transaction]]:
        if start is not None and end is not None:
            validate_date_range(start, end)

        conditions = ["1 = 1"]
        parameters: list[object] = []
        normalized_query = query.strip().casefold().replace("$", "").replace(",", "")
        report_lines = _report_fields is not None
        amount_column = REPORT_AMOUNT if report_lines else "t.amount"
        category_column = REPORT_CATEGORY_ID if report_lines else "t.category_id"
        split_join = REPORT_SPLIT_JOIN if report_lines else ""
        split_names = "NULL" if report_lines else SPLIT_CATEGORY_NAMES
        split_search_terms = "NULL"
        if normalized_query:
            split_search_terms = ("(SELECT 'Equity: ' || name FROM equity_accounts WHERE id = s.equity_account_id)"
                if report_lines else SPLIT_EQUITY_CATEGORY_NAMES)

        split_order = ", s.position" if report_lines else ""
        if report_lines and not _report_include_transfers:
            conditions.extend(
                (
                    "t.transfer_group IS NULL",
                    """NOT EXISTS (SELECT 1 FROM split_transfer_links link
                    WHERE link.counterpart_id = t.id
                       OR (link.transaction_id = t.id AND link.position = s.position))""",
                )
            )

        needs_balance = _report_fields is None or "running_balance" in _report_fields
        selected_accounts = sorted(set(account_ids or ()))
        balance_query = balance_join = ""
        running_high = running_low = opening_balance = "0"
        balance_parameters: list[object] = []
        if needs_balance:
            eligible_conditions = ["1 = 1"]
            balance_conditions = ["ledger.account_id = ledger_account.id"]
            if selected_accounts:
                eligible_conditions.append(f"id IN ({','.join('?' for _ in selected_accounts)})")
                balance_parameters.extend(selected_accounts)

            if not include_archived:
                eligible_conditions.append("is_archived = 0")

            if end is not None:
                balance_conditions.append("ledger.transaction_date <= ?")
                balance_parameters.append(end.isoformat())

            if start is not None:
                balance_conditions.append("ledger.transaction_date >= ?")
                balance_parameters.append(start.isoformat())

            balance_query = f"""WITH eligible_accounts AS (
                SELECT id FROM accounts WHERE {" AND ".join(eligible_conditions)}
            ), running_balances AS (
                SELECT ledger.id,
                       SUM(CASE WHEN ledger.transaction_state != 'voided' THEN ledger.amount / {LEDGER_AMOUNT_BASE}
                                ELSE 0 END) OVER sequence AS high,
                       SUM(CASE WHEN ledger.transaction_state != 'voided' THEN ledger.amount % {LEDGER_AMOUNT_BASE}
                                ELSE 0 END) OVER sequence AS low
                FROM eligible_accounts ledger_account CROSS JOIN transactions ledger
                WHERE {" AND ".join(balance_conditions)}
                WINDOW sequence AS (PARTITION BY ledger.account_id ORDER BY ledger.transaction_date, ledger.id
                                    ROWS UNBOUNDED PRECEDING)
            )"""
            balance_join = "JOIN running_balances running ON running.id = t.id"
            opening_balance = "a.opening_balance"
            running_high, running_low = "running.high", "running.low"
            if start is not None:
                month = start.isoformat()[:7]
                balance_parameters.extend((month, f"{month}-01", start.isoformat()))
                balance_query += f""", prior_amounts AS (
                    SELECT ledger_high AS high, ledger_low AS low, account_id
                    FROM eligible_accounts previous_account CROSS JOIN ledger_monthly_totals
                    WHERE account_id = previous_account.id AND month < ?
                    UNION ALL
                    SELECT amount / {LEDGER_AMOUNT_BASE}, amount % {LEDGER_AMOUNT_BASE}, account_id
                    FROM eligible_accounts prior_account CROSS JOIN transactions
                    WHERE account_id = prior_account.id AND transaction_state != 'voided'
                      AND transaction_date >= ? AND transaction_date < ?
                ), prior_balances AS (
                    SELECT account_id, SUM(high) AS high, SUM(low) AS low FROM prior_amounts GROUP BY account_id
                )"""
                balance_join += " LEFT JOIN prior_balances prior ON prior.account_id = t.account_id"
                running_high += " + COALESCE(prior.high, 0)"
                running_low += " + COALESCE(prior.low, 0)"

        if not include_archived:
            conditions.append("a.is_archived = 0")

        if selected_accounts:
            conditions.append(f"t.account_id IN ({','.join('?' for _ in selected_accounts)})")
            parameters.extend(selected_accounts)

        if start is not None:
            conditions.append("t.transaction_date >= ?")
            parameters.append(start.isoformat())

        if end is not None:
            conditions.append("t.transaction_date <= ?")
            parameters.append(end.isoformat())

        if minimum_amount is not None:
            conditions.append(f"{amount_column} >= ?")
            parameters.append(minimum_amount)

        if maximum_amount is not None:
            conditions.append(f"{amount_column} <= ?")
            parameters.append(maximum_amount)

        if category:
            if report_lines:
                conditions.append("c.name = ? COLLATE NOCASE")
            else:
                conditions.append(
                    """? COLLATE NOCASE IN (
                           SELECT split_category.name FROM transaction_splits line
                           JOIN categories split_category ON split_category.id = line.category_id
                           WHERE line.transaction_id = t.id
                           UNION ALL
                           SELECT c.name WHERE NOT EXISTS (
                               SELECT 1 FROM transaction_splits WHERE transaction_id = t.id
                           )
                       )"""
                )

            parameters.append(category.strip())

        if label:
            conditions.append(
                """EXISTS (
                       SELECT 1 FROM transaction_labels filter_tl
                       JOIN labels filter_l ON filter_l.id = filter_tl.label_id
                       WHERE filter_tl.transaction_id = t.id
                         AND filter_l.name = ? COLLATE NOCASE
                   )"""
            )
            parameters.append(label.strip())

        rows = self.connection.execute(
            f"""
            {balance_query}
            SELECT t.id, t.account_id, t.transaction_date, t.memo, t.transfer_group,
                   t.clearance, t.transaction_state, t.is_reviewed, t.is_tax_related,
                   a.name AS account_name, p.name AS payee, c.name AS category,
                   {split_names} AS split_categories, {amount_column} AS amount,
                   {split_search_terms} AS split_search_terms,
                   {opening_balance} AS balance_opening, {running_high} AS balance_high, {running_low} AS balance_low,
                   COALESCE((
                       SELECT GROUP_CONCAT(name, char(31)) FROM (
                           SELECT l.name AS name FROM transaction_labels tl
                           JOIN labels l ON l.id = tl.label_id
                           WHERE tl.transaction_id = t.id
                           ORDER BY l.name COLLATE NOCASE
                       )
                   ), '') AS labels,
                   (SELECT COUNT(*) FROM attachments x WHERE x.transaction_id = t.id)
                       AS attachment_count
            FROM transactions t
            {split_join}
            {balance_join}
            JOIN accounts a ON a.id = t.account_id
            JOIN payees p ON p.id = t.payee_id
            JOIN categories c ON c.id = {category_column}
            WHERE {" AND ".join(conditions)}
            ORDER BY t.transaction_date, t.id{split_order}
            """,
            [*balance_parameters, *parameters],
        )
        results = []
        for row in rows:
            transaction = transaction_from_row(row,
                row["balance_opening"] + row["balance_high"] * LEDGER_AMOUNT_BASE + row["balance_low"])
            if normalized_query and not matches_transaction_query(transaction, normalized_query):
                continue

            if not matches_status_filter(transaction, status_filter):
                continue

            results.append((row["account_name"], transaction))

        return results

    def monthly_cash_flow(self, account_ids: Iterable[int], start: date, end: date) -> list[tuple[str, int, int]]:
        validate_date_range(start, end)
        ids = list(account_ids)
        if not ids:
            return []

        placeholders = ",".join("?" for _ in ids)
        income_sql = _amount_sum_sql(f"MAX({REPORT_AMOUNT}, 0)", "income")
        spending_sql = _amount_sum_sql(f"MIN({REPORT_AMOUNT}, 0)", "spending")
        rows = self.connection.execute(
            f"""SELECT substr(t.transaction_date, 1, 7) AS month, {income_sql}, {spending_sql}
                FROM transactions t {REPORT_SPLIT_JOIN}
                JOIN categories c ON c.id = {REPORT_CATEGORY_ID}
                WHERE t.account_id IN ({placeholders})
                  AND t.transaction_date BETWEEN ? AND ?
                  AND t.transaction_state != 'voided'
                  AND c.is_system = 0
                  AND {ORDINARY_ACTIVITY}
                GROUP BY month ORDER BY month""",
            (*ids, start.isoformat(), end.isoformat()),
        )
        return [(row["month"], _amount_sum(row, "income"), -_amount_sum(row, "spending")) for row in rows]

    def category_trend(self, account_ids: Iterable[int], start: date, end: date) -> list[tuple[str, str, int]]:
        validate_date_range(start, end)
        ids = list(account_ids)
        if not ids:
            return []

        placeholders = ",".join("?" for _ in ids)
        rows = self.connection.execute(
            f"""SELECT substr(t.transaction_date, 1, 7) AS month, c.name,
                       {_amount_sum_sql(REPORT_AMOUNT, "spending")}
                FROM transactions t {REPORT_SPLIT_JOIN}
                JOIN categories c ON c.id = {REPORT_CATEGORY_ID}
                WHERE t.account_id IN ({placeholders})
                  AND t.transaction_date BETWEEN ? AND ? AND {REPORT_AMOUNT} < 0
                  AND t.transaction_state != 'voided'
                  AND c.is_system = 0
                  AND {ORDINARY_ACTIVITY}
                GROUP BY month, c.id ORDER BY month, c.id DESC""",
            (*ids, start.isoformat(), end.isoformat()),
        )
        totals = [(row["month"], row["name"], -_amount_sum(row, "spending")) for row in rows]
        totals.sort(key=lambda item: (item[0], -item[2]))
        return totals


def build_transaction_report(request: ReportRequest, search_transactions: Callable[..., list[tuple[str, Transaction]]]
) -> ReportResult:
    field_headers = {"account": "Account", "date": "Date", "month": "Month", "payee": "Payee", "amount": "Amount",
        "debit": "Money out", "credit": "Money in", "category": "Category", "labels": "Labels", "memo": "Memo",
        "status": "Status", "reviewed": "Reviewed", "tax_related": "Tax-related", "running_balance": "Running Balance"}
    group_fields = {"month", "account", "category", "payee", "label", "status"}
    if not request.fields:
        raise ValueError("Choose at least one report field.")

    if unknown := set(request.fields) - set(field_headers):
        raise ValueError(f"Unsupported report field: {sorted(unknown)[0]}")

    if request.direction not in {"all", "income", "spending"}:
        raise ValueError("Unsupported report direction.")

    if request.group_by is not None and request.group_by not in group_fields:
        raise ValueError("Unsupported report grouping.")

    if request.metric not in {"net", "income", "spending", "count"}:
        raise ValueError("Unsupported report metric.")

    matches = search_transactions(request.query, request.status, include_archived=True,
        account_ids=request.account_ids or None, start=request.start, end=request.end,
        minimum_amount=request.minimum_amount, maximum_amount=request.maximum_amount, category=request.category,
        label=request.label, _report_fields=request.fields, _report_include_transfers=request.include_transfers)
    selected: list[tuple[str, Transaction]] = []
    hide_voided = request.status.casefold() == "all"
    for account_name, transaction in matches:
        if hide_voided and transaction.state == "voided":
            continue

        if not request.include_transfers and transaction.transfer_group:
            continue

        if request.direction == "income" and transaction.amount <= 0:
            continue

        if request.direction == "spending" and transaction.amount >= 0:
            continue

        selected.append((account_name, transaction))

    def status_text(transaction: Transaction) -> str:
        if transaction.state != "posted":
            return transaction.state.title()

        if transaction.clearance:
            return transaction.clearance.title()

        return "Posted"

    def report_row(account_name: str, transaction: Transaction) -> tuple[str, ...]:
        values = {"account": account_name, "date": transaction.date.isoformat(),
            "month": transaction.date.strftime("%Y-%m"), "payee": transaction.payee,
            "amount": cents_to_dollars(transaction.amount),
            "debit": (cents_to_dollars(-transaction.amount) if transaction.amount < 0 else ""),
            "credit": (cents_to_dollars(transaction.amount) if transaction.amount > 0 else ""),
            "category": transaction.category, "labels": ", ".join(transaction.labels), "memo": transaction.memo,
            "status": status_text(transaction), "reviewed": "Yes" if transaction.is_reviewed else "No",
            "tax_related": "Yes" if transaction.is_tax_related else "No",
            "running_balance": cents_to_dollars(transaction.running_balance)}
        return tuple(values[field] for field in request.fields)

    rows = tuple(report_row(account_name, transaction) for account_name, transaction in selected)
    effective_amounts = [transaction.amount if transaction.state != "voided" else 0 for _account,
        transaction in selected]
    income = sum(max(amount, 0) for amount in effective_amounts)
    spending = sum(max(-amount, 0) for amount in effective_amounts)
    net = income - spending

    grouped: Counter[str] = Counter()
    counted_groups: set[tuple[str, int]] = set()
    if request.group_by:
        for account_name, transaction in selected:
            if request.group_by == "label":
                keys = transaction.labels or ("Unlabeled",)
            else:
                keys = (
                    {"month": transaction.date.strftime("%Y-%m"), "account": account_name,
                        "category": transaction.category, "payee": transaction.payee, "status": status_text(transaction)
                    }[request.group_by],
                )

            amount = transaction.amount if transaction.state != "voided" else 0
            metric_value = {"net": amount, "income": max(amount, 0), "spending": max(-amount, 0), "count": 1}[
                request.metric
            ]
            for key in keys:
                if request.metric == "count":
                    entry = (key, transaction.id)
                    if entry in counted_groups:
                        continue

                    counted_groups.add(entry)

                grouped[key] += metric_value

    series = tuple(
        sorted(
            ((label, value) for label, value in grouped.items() if value or request.metric == "count"),
            key=(
                (lambda item: item[0])
                if request.group_by == "month"
                else (lambda item: (-abs(item[1]), item[0].casefold()))
            ),
        )
    )
    return ReportResult(headers=tuple(field_headers[field] for field in request.fields), rows=rows,
        transaction_count=len({transaction.id for _, transaction in selected}), income=income, spending=spending,
        net=net, series=series, series_is_currency=request.metric != "count")


def validate_date_range(start: date, end: date) -> None:
    if start > end:
        raise ValueError("Start date must be on or before end date.")


def transaction_from_row(row, running_balance: int) -> Transaction:
    return Transaction(id=row["id"], account_id=row["account_id"], date=date.fromisoformat(row["transaction_date"]),
        payee=row["payee"], amount=row["amount"], category=row["category"], memo=row["memo"],
        running_balance=running_balance, transfer_group=row["transfer_group"], clearance=row["clearance"],
        state=row["transaction_state"], is_reviewed=bool(row["is_reviewed"]),
        is_tax_related=bool(row["is_tax_related"]), attachment_count=row["attachment_count"],
        labels=alphabetize_labels(row["labels"].split("\x1f")),
        split_categories=(tuple(row["split_categories"].split("\x1f")) if row["split_categories"] else ()),
        split_search_terms=row["split_search_terms"] or "")


def _category_search_text(transaction: Transaction) -> str:
    categories = transaction.split_categories or (transaction.category,)
    return " ".join(filter(None, (*categories, transaction.split_search_terms)))


def _transaction_search_text(transaction: Transaction) -> str:
    return " ".join(
        (transaction.date.isoformat(), transaction.payee,
            _category_search_text(transaction), " ".join(transaction.labels),
            transaction.memo, str(transaction.amount), cents_to_decimal(transaction.amount), transaction.clearance,
            transaction.state)
    ).casefold()


def matches_transaction_query(transaction: Transaction, query: str) -> bool:
    scope, separator, value = query.partition(":")
    if separator:
        scoped_text = {"category": _category_search_text(transaction),
            "label": " ".join(transaction.labels), "payee": transaction.payee, "memo": transaction.memo
        }.get(scope.strip())
        if scoped_text is not None:
            term = value.strip()
            return bool(term) and term in scoped_text.casefold()

    return query in _transaction_search_text(transaction)


def matches_status_filter(transaction: Transaction, status_filter: str) -> bool:
    key = status_filter.casefold()
    return (
        key == "all"
        or key == transaction.clearance
        or key == transaction.state
        or (key == "unreviewed" and not transaction.is_reviewed)
        or (key == "reviewed" and transaction.is_reviewed)
        or (key == "tax-related" and transaction.is_tax_related)
    )
