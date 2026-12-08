from __future__ import annotations

import argparse
import random
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from typing import Sequence

from asterling_finance.database import CURRENT_SCHEMA_VERSION, Database
from asterling_finance.models import TransactionSplit
from asterling_finance.service import FinanceService

SEED = 20260717
START_DATE = date(2024, 1, 1)
END_DATE = date(2026, 7, 17)
TRANSACTIONS_PER_ACCOUNT = 254
BUSINESS_START = date(2026, 11, 1)
BUSINESS_END = date(2026, 11, 30)
PayeeRule = tuple[str, str, int, int, int, int]


def create_demo_database(destination: str | Path, seed: int = SEED) -> Path:
    """Create a reproducible three-account database for manual and automated QA."""
    target = Path(destination).expanduser().resolve()
    if target.exists():
        raise FileExistsError(f"Refusing to replace existing database: {target}")

    target.parent.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    database = Database(target)
    try:
        database.connection.execute("PRAGMA synchronous = OFF")
        service = FinanceService(database)
        checking = service.add_account("Household Checking", "Checking", 850_000)
        savings = service.add_account("Emergency Savings", "Savings", 2_500_000)
        card = service.add_account("Rewards Credit Card", "Credit Card", -120_000)

        _populate_account(
            service,
            checking,
            "checking",
            230,
            rng,
            (("Northstar Payroll", "Salary", 175_000, 340_000, 1, 18),
                ("Fresh Market", "Groceries", 2_500, 18_000, -1, 16),
                ("City Electric", "Utilities", 6_000, 24_000, -1, 8),
                ("Lakeside Apartments", "Housing", 110_000, 180_000, -1, 9),
                ("Corner Gas", "Transportation", 2_000, 8_500, -1, 10),
                ("Neighborhood Cafe", "Dining", 1_200, 9_000, -1, 10),
                ("Health Clinic", "Healthcare", 2_500, 30_000, -1, 5),
                ("Online Shop", "Shopping", 1_500, 22_000, -1, 8), ("StreamFlix", "Subscriptions", 999, 2_499, -1, 4),
                ("Merchant Refund", "Refunds", 1_000, 12_000, 1, 3), ("ATM Withdrawal", "Cash", 2_000, 20_000, -1, 9)),
        )
        _populate_account(
            service,
            savings,
            "savings",
            242,
            rng,
            (("Monthly Interest", "Interest", 100, 3_500, 1, 22),
                ("Savings Deposit", "Savings Deposit", 5_000, 75_000, 1, 28),
                ("Emergency Withdrawal", "Emergency Expense", 5_000, 90_000, -1, 18),
                ("Savings Bonus", "Interest", 500, 10_000, 1, 8),
                ("Home Project", "Home Improvement", 8_000, 65_000, -1, 12),
                ("Vacation Fund", "Travel", 5_000, 55_000, -1, 12)),
        )
        _populate_account(
            service,
            card,
            "credit",
            242,
            rng,
            (("Fresh Market", "Groceries", 1_500, 16_000, -1, 18), ("Online Shop", "Shopping", 1_000, 35_000, -1, 18),
                ("Corner Gas", "Transportation", 1_800, 9_000, -1, 12),
                ("Neighborhood Cafe", "Dining", 900, 12_000, -1, 15),
                ("Airline Tickets", "Travel", 12_000, 95_000, -1, 6), ("Hotel Stay", "Travel", 8_000, 75_000, -1, 6),
                ("Pharmacy", "Healthcare", 800, 14_000, -1, 8), ("StreamFlix", "Subscriptions", 999, 2_499, -1, 5),
                ("Card Refund", "Refunds", 1_000, 20_000, 1, 7), ("Cashback Credit", "Rewards", 500, 8_000, 1, 5)),
        )

        transfer_dates = _spaced_dates(24)
        for index, transfer_date in enumerate(transfer_dates[:12], start=1):
            service.create_transfer(checking, savings, transfer_date, rng.randrange(10_000, 50_001, 500),
                f"Demo savings transfer {index}")

        for index, transfer_date in enumerate(transfer_dates[12:], start=1):
            service.create_transfer(checking, card, transfer_date, rng.randrange(12_000, 80_001, 500),
                f"Demo card payment {index}")

        _add_workflow_examples(database, service, (checking, savings, card))

        for account in service.list_accounts():
            count = len(service.transactions(account.id))
            if count != TRANSACTIONS_PER_ACCOUNT:
                raise RuntimeError(f"{account.name} has {count} transactions, expected {TRANSACTIONS_PER_ACCOUNT}")

        if database.schema_version != CURRENT_SCHEMA_VERSION:
            raise RuntimeError("The generated database does not use the current schema version.")

        database.connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        database.close()

    return target


def _add_workflow_examples(database: Database, service: FinanceService, account_ids: Sequence[int]) -> None:
    """Exercise workflow data without changing transaction counts."""
    statement_date = date(2024, 12, 31)
    for account_id in account_ids:
        account = service.get_account(account_id)
        statement_transactions = [
            transaction for transaction in service.transactions(account_id) if transaction.date <= statement_date
        ]
        ending_balance = account.opening_balance + sum(transaction.amount for transaction in statement_transactions)
        service.reconcile_account(account_id, statement_date, ending_balance,
            [transaction.id for transaction in statement_transactions])
        later = [
            transaction
            for transaction in service.transactions(account_id)
            if transaction.date > statement_date and not transaction.transfer_group
        ]
        service.update_transaction_flags([later[0].id], clearance="cleared")
        service.update_transaction_flags([later[1].id], state="pending")
        service.update_transaction_flags([later[2].id], reviewed=True)
        service.update_transaction_flags([later[3].id], tax_related=True)
        service.update_transaction_flags([later[4].id], state="voided")

    first_transaction = service.transactions(account_ids[0])[0]
    database.connection.execute(
        """INSERT INTO attachments(transaction_id, file_name, media_type, content)
           VALUES (?, 'demo-receipt.txt', 'text/plain', ?)""",
        (first_transaction.id, b"Generated receipt for attachment testing."),
    )
    service.add_rule("demo coffee", "Neighborhood Cafe", "Dining")


def _populate_account(service: FinanceService, account_id: int, prefix: str, count: int, rng: random.Random,
    payee_rules: Sequence[PayeeRule]) -> None:
    weighted: list[PayeeRule] = []
    for rule in payee_rules:
        weighted.extend([rule] * rule[-1])

    transaction_dates = [START_DATE, END_DATE]
    transaction_dates.extend(_random_date(rng) for _ in range(count - 2))
    transaction_dates.sort()
    for index, transaction_date in enumerate(transaction_dates, start=1):
        payee, category, minimum, maximum, sign, _weight = rng.choice(weighted)
        amount = rng.randrange(minimum, maximum + 1)
        memo = f"Generated demo activity {index}" if rng.random() < 0.18 else ""
        service.add_transaction(account_id, transaction_date, payee, sign * amount, category, memo,
            external_id=f"demo-{prefix}-{index:04d}")


def _random_date(rng: random.Random) -> date:
    span = (END_DATE - START_DATE).days
    return START_DATE + timedelta(days=rng.randint(0, span))


def _spaced_dates(count: int) -> list[date]:
    span = (END_DATE - START_DATE).days
    return [START_DATE + timedelta(days=round((index + 1) * span / (count + 1))) for index in range(count)]


def create_business_demo(destination: str | Path) -> Path:
    """Generate one month of synthetic small-business bookkeeping."""
    target = Path(destination).expanduser().resolve()
    if target.exists():
        raise FileExistsError(f"Refusing to replace existing database: {target}")

    with closing(Database(target)) as database:
        finance = FinanceService(database)
        finance.business.configure("Northwind Studio")
        checking = finance.add_account("Business Checking", "Checking")
        marketplace = finance.business.add_marketplace_account("App Marketplace")
        categories = {name: key for key, name, _ in finance.business.category_roles()}

        finance.add_transaction(checking, BUSINESS_START, "Owner", 100_000, "Owner Contributions")
        payout = finance.add_transaction(marketplace, date(2026, 11, 10), "App Marketplace", 110_000, "App Sales",
            "November payout")
        finance.set_transaction_splits(
            payout,
            (TransactionSplit("App Sales", 120_000), TransactionSplit("Sales Returns", -6_000),
                TransactionSplit("Processing Fees", -4_000)),
        )
        with database.connection:
            finance._insert_attachment(payout,
                ("synthetic-payout.txt", "text/plain", b"Sales $1,200. Returns $60. Fees $40. Net $1,100."))

        finance.create_transfer(marketplace, checking, date(2026, 11, 12), 110_000, "Marketplace settlement")
        finance.add_transaction(checking, date(2026, 11, 14), "Cloud Host", -2_400, "Hosting and Domains")
        finance.business.record_owner_paid_expense(date(2026, 11, 15), "Developer Program", 9_900,
            categories["Developer Memberships"])
        finance.business.record_owner_paid_expense(date(2026, 11, 16), "Bookkeeper", 15_000,
            categories["Professional Fees"], reimburse=True)
        reimbursement = next(a.id for a in finance.list_accounts() if a.name == "Owner Reimbursements")
        finance.create_transfer(checking, reimbursement, date(2026, 11, 20), 15_000, "Owner reimbursement")
        finance.add_transaction(marketplace, date(2026, 11, 27), "App Marketplace", 15_000, "App Sales")
        finance.add_transaction(checking, date(2026, 11, 28), "Electronics Shop", -5_000, "Equipment Purchases")
        statement_entries = [entry.id for entry in finance.transactions(checking)]
        finance.reconcile_account(checking, BUSINESS_END, 187_600, statement_entries)

    return target


def main() -> None:
    parser = argparse.ArgumentParser(description="Create the ASterling demo finance database")
    parser.add_argument("destination", type=Path)
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--business", action="store_true", help="Generate the small-business demo.")
    args = parser.parse_args()
    path = (
        create_business_demo(args.destination) if args.business else create_demo_database(args.destination, args.seed)
    )
    print(path)


if __name__ == "__main__":
    main()
