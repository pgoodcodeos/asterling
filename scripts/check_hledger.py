"""One-shot synthetic accounting comparison; requires an external hledger binary.

No production data is opened. The output directory must not already exist.
The canonical events feed two independent adapters; ASterling exports are never
used to create hledger's input or expected results.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import random
import subprocess
from calendar import monthrange
from collections import defaultdict
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from asterling_finance.database import Database
from asterling_finance.models import ReportRequest, TransactionSplit
from asterling_finance.service import FinanceService
from asterling_finance.transaction_import import parse_csv

ACCOUNTS = {"Checking": ("Checking", 2_500_000), "Savings": ("Savings", 4_000_000), "Card": ("Credit Card", -125_000),
    "Mortgage": ("Loan", -25_000_000), "Escrow": ("Savings", 240_000), "Cash": ("Cash", 30_000)}
ROLES = {"Salary": "income", "Sales": "income", "Bank Interest": "income", "Rewards": "income", "Groceries": "expense",
    "Dining": "expense", "Utilities": "expense", "Shopping": "expense", "Transport": "expense", "Healthcare": "expense",
    "Mortgage Interest": "expense", "Escrow Expense": "expense", "Property Tax": "expense", "Insurance": "expense",
    "Fees": "expense", "Mortgage Payment": "non_operating", "Transfer Allocation": "non_operating"}
START = date(2024, 1, 1)
END = date(2026, 12, 31)


def cents_to_decimal(amount: int) -> str:
    # Deliberately independent of ASterling's formatting/conversion helpers.
    return format(Decimal(amount).scaleb(-2), ".2f")


@dataclass(frozen=True)
class Allocation:
    target: str
    amount: int
    account: bool = False


@dataclass(frozen=True)
class Event:
    key: str
    day: date
    account: str
    payee: str
    amount: int
    allocations: tuple[Allocation, ...]
    state: str = "posted"
    edit: bool = False


def generate(seed: int, daily: int) -> list[Event]:
    rng = random.Random(seed)
    events = []

    def add(day, account, payee, *allocations):
        index = len(events) + 1
        events.append(
            Event(f"E{index:06}", day, account, payee, sum(line.amount for line in allocations), tuple(allocations))
        )

    day = START
    categories = ("Groceries", "Dining", "Utilities", "Shopping", "Transport", "Healthcare")
    while day <= END:
        for index in range(daily):
            category = rng.choice(categories)
            account = rng.choice(("Checking", "Card", "Cash"))
            amount = -rng.randint(1, 35_000)
            if rng.randrange(17) == 0:
                amount = -amount  # Refund: keep the original expense category.

            if index == 0 and day.day % 5 == 0 and abs(amount) >= 3:
                first = amount // 3
                add(day, account, 'Mixed basket, "synthetic"', Allocation(category, first),
                    Allocation("Shopping", amount - first))
            else:
                add(day, account, f"Synthetic {category}", Allocation(category, amount))

        if day.day in (1, 15):
            add(day, "Checking", "Payroll", Allocation("Salary", 650_000 + rng.randrange(1000)))

        if day.day == 5:
            principal = 70_000 + (day.year - 2024) * 1200 + day.month * 100
            escrow = Allocation("Escrow", -30_000, True) if day.month % 2 else Allocation("Escrow Expense", -30_000)
            add(day, "Checking", "Mortgage Lender", Allocation("Mortgage", -principal, True),
                Allocation("Mortgage Interest", -(220_000 - principal)), escrow)

        if day.day == 10:
            add(day, "Checking", "Savings transfer", Allocation("Savings", -50_000, True))
            add(day, "Checking", "Card payment", Allocation("Card", -500_000, True))
            add(day, "Checking", "ATM", Allocation("Cash", -40_000, True))

        if day.day == 20:
            # Mixed positive/negative split: deposit net of a processing fee.
            add(day, "Checking", "Sales payout", Allocation("Sales", 210_003), Allocation("Fees", -6001))

        if day.day == monthrange(day.year, day.month)[1]:
            add(day, "Savings", "Bank interest", Allocation("Bank Interest", rng.randint(101, 2500)))
            add(day, "Card", "Cashback", Allocation("Rewards", rng.randint(1, 1900)))

        if day.month in (6, 12) and day.day == 28:
            add(day, "Escrow", "County tax", Allocation("Property Tax", -180_000))
            add(day, "Escrow", "Home insurance", Allocation("Insurance", -72_000))

        day += timedelta(days=1)

    # Boundary cases, one-cent lines, and duplicate account destinations.
    add(date(2024, 2, 29), "Checking", "Leap-day mixed payment", Allocation("Mortgage", -1, True),
        Allocation("Fees", -1), Allocation("Escrow", -1, True))
    add(END, "Checking", "Two principal allocations", Allocation("Mortgage", -301, True),
        Allocation("Mortgage", -202, True), Allocation("Mortgage Interest", -103))
    add(date(2025, 12, 31), "Checking", "Large exact-cent transfer", Allocation("Savings", -1_234_567_891, True))
    add(date(2026, 1, 1), "Savings", "Large exact-cent return", Allocation("Checking", -1_234_567_891, True))
    ordered = sorted(events, key=lambda item: (item.day, item.key))
    return [
        Event(event.key, event.day, event.account, event.payee, event.amount, event.allocations,
            "voided" if index % 151 == 0 else "pending" if index % 97 == 0 else "posted",
            index % 137 == 0 and len(event.allocations) == 1 and not event.allocations[0].account)
        for index, event in enumerate(ordered, 1)
    ]


def account_name(name: str) -> str:
    prefix = "liabilities" if ACCOUNTS[name][0] in {"Loan", "Credit Card"} else "assets"
    return f"{prefix}:{name}"


def category_name(name: str) -> str:
    return f"{'income' if ROLES[name] == 'income' else 'expenses'}:{name}"


def write_journal(events: list[Event], output: Path) -> Path:
    lines = ["; Independent synthetic input. Account signs match ASterling's signed balances.",
        "2023-12-31 * Opening balances"]
    for name, (_, opening) in ACCOUNTS.items():
        lines.append(f"    {account_name(name)}  {cents_to_decimal(opening)}")

    lines.append(f"    equity:Opening  {cents_to_decimal(-sum(item[1] for item in ACCOUNTS.values()))}")
    for event in events:
        if event.state == "voided":
            continue

        lines.extend(
            ("", f"{event.day} {'!' if event.state == 'pending' else '*'} ({event.key}) {event.payee}",
                f"    {account_name(event.account)}  {cents_to_decimal(event.amount)}")
        )
        for line in event.allocations:
            target = account_name(line.target) if line.account else category_name(line.target)
            lines.append(f"    {target}  {cents_to_decimal(-line.amount)}")

    path = output / "reference.journal"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def csv_input(event: Event) -> tuple[bytes, str]:
    stream = io.StringIO()
    writer = csv.writer(stream)
    writer.writerow(("Date", "Payee", "Amount", "Category", "Transaction ID", "Memo"))
    only = event.allocations[0]
    category = (
        only.target
        if len(event.allocations) == 1 and not only.account
        else "Transfer Allocation"
        if only.account and len(event.allocations) == 1
        else "Mortgage Payment"
    )
    writer.writerow(
        ((event.day + timedelta(days=7) if event.edit else event.day).isoformat(), event.payee,
            cents_to_decimal(event.amount - 3 if event.edit else event.amount), category, event.key,
            f"Synthetic record {event.key}")
    )
    return stream.getvalue().encode("utf-8"), category


def populate(events: list[Event], output: Path) -> dict[str, int]:
    with closing(Database(output / "asterling.db")) as database:
        service = FinanceService(database)
        accounts = {name: service.add_account(name, kind, opening) for name, (kind, opening) in ACCOUNTS.items()}
        service.business.configure("Synthetic robustness comparison", seed_categories=False)
        for category in ROLES:
            service.add_category(category)

        service.business.set_category_roles(
            {identifier: ROLES[name] for identifier, name, _ in service.business.category_roles() if name in ROLES}
        )
        inputs = output / "csv-input"
        inputs.mkdir()

        # Import chronologically and allocate immediately so same-day ordering is
        # identical in both engines, including destination-account postings.
        with database.connection.atomic():
            for index, event in enumerate(events, 1):
                source, category = csv_input(event)
                (inputs / f"{event.key}.csv").write_bytes(source)
                document = parse_csv(source, f"{event.key}.csv")
                service.commit_import(accounts[event.account], document,
                    category_overrides={document.transactions[0].external_id: category})
                transaction_id = database.connection.execute(
                    "SELECT transaction_id FROM transaction_external_ids WHERE account_id = ? AND external_id = ?",
                    (accounts[event.account], document.transactions[0].external_id)).fetchone()[0]
                if event.edit:
                    service.update_transaction(transaction_id, event.day, event.payee, event.amount, category)

                if len(event.allocations) > 1:
                    service.set_transaction_splits(
                        transaction_id,
                        (
                            TransactionSplit("Transfer" if line.account else line.target, line.amount,
                                accounts[line.target] if line.account else None)
                            for line in event.allocations
                        ),
                    )
                elif event.allocations[0].account:
                    service.convert_transaction_to_transfer(transaction_id, accounts[event.allocations[0].target],
                        event.day, event.amount)

                if event.state != "posted":
                    service.update_transaction_flags([transaction_id], state=event.state)

                if index % 2000 == 0:
                    print(f"Imported {index:,}/{len(events):,} synthetic events", flush=True)

        # Check duplicate imports on a sample, including ordinary, edited, split,
        # pending, and voided transactions identified by their bank IDs.
        for event in events[::97]:
            document = parse_csv(csv_input(event)[0], f"{event.key}.csv")
            preview = service.preview_import(accounts[event.account], document)
            require(preview.duplicate_count, 1, f"duplicate detection {event.key}")

        require(database.connection.execute("PRAGMA integrity_check").fetchone()[0], "ok", "SQLite integrity")
        require(database.connection.execute("PRAGMA foreign_key_check").fetchall(), [], "foreign keys")
        return accounts


def require(actual, expected, description):
    if actual != expected:
        raise AssertionError(f"{description}: ASterling={actual!r}; reference={expected!r}")


def cents(value: str) -> int:
    amount = Decimal(value.replace(",", "").strip()) * 100
    if amount != amount.to_integral_value():
        raise ValueError(f"Reference returned a fractional cent: {value!r}")

    return int(amount)


def month_end(month: str) -> date:
    year, number = map(int, month.split("-"))
    return date(year, number, monthrange(year, number)[1])


def report_net(report: str) -> int:
    rows = csv.reader(io.StringIO(report))
    return cents(next(row[1] for row in rows if row and row[0] == "Net:"))


class Reference:
    def __init__(self, binary: str, journal: Path, output: Path):
        self.binary, self.journal, self.output = binary, journal, output

    def run(self, filename: str, *args: str) -> str:
        result = subprocess.run([self.binary, "-f", str(self.journal), *args], capture_output=True, text=True,
            check=True)
        (self.output / filename).write_text(result.stdout, encoding="utf-8")
        return result.stdout

    def rows(self, filename: str, *args: str) -> list[dict[str, str]]:
        return list(csv.DictReader(io.StringIO(self.run(filename, *args, "-O", "csv"))))


def compare(service: FinanceService, accounts: dict[str, int], reference: Reference) -> dict:
    counts = defaultdict(int)
    final = {}
    posted_final = {}
    for name, identifier in accounts.items():
        rows = reference.rows(f"register-{name}.csv", "register", f"^{account_name(name)}$", "-H", "-b", str(START))
        actual = [item for item in service.transactions(identifier) if item.state != "voided"]
        expected = [(row["date"], cents(row["amount"]), cents(row["total"])) for row in rows]
        require([(str(item.date), item.amount, item.running_balance) for item in actual], expected,
            f"every transaction and running balance in {name}")
        counts["running_balances"] += len(actual)
        final[name] = service.get_account(identifier).balance
        require(final[name], expected[-1][2] if expected else ACCOUNTS[name][1], f"final balance {name}")
        counts["final_balances"] += 1

        # The reference running balances independently establish daily closes.
        closes = {row["date"]: cents(row["total"]) for row in rows}
        for day, expected_close in closes.items():
            require(service.balance_on(identifier, date.fromisoformat(day)), expected_close, f"daily close {name} {day}"
            )
            counts["daily_balances"] += 1

        posted = reference.rows(f"posted-{name}.csv", "register", f"^{account_name(name)}$", "-H", "-b", str(START),
            "not:status:!")
        posted_final[name] = cents(posted[-1]["total"]) if posted else ACCOUNTS[name][1]
        require(service.balance_on(identifier, END, posted_only=True), posted_final[name],
            f"posted final balance {name}")
        posted_closes = {row["date"]: cents(row["total"]) for row in posted}
        for day, expected_close in posted_closes.items():
            require(service.balance_on(identifier, date.fromisoformat(day), posted_only=True), expected_close,
                f"posted daily close {name} {day}")
            counts["posted_daily_balances"] += 1

    for posted_only in (False, True):
        prefix = "posted-" if posted_only else ""
        count_key = "posted_monthly_balances" if posted_only else "monthly_balances"
        status = ("not:status:!",) if posted_only else ()
        monthly = reference.rows(f"{prefix}monthly-balances.csv", "balance", "assets", "liabilities", *status, "-M",
            "-H", "--flat", "--no-total", "-b", str(START), "-e", str(END + timedelta(days=1)))
        for row in monthly:
            name = row["account"].split(":", 1)[1]
            for month, amount in row.items():
                if month == "account":
                    continue

                require(service.balance_on(accounts[name], month_end(month), posted_only=posted_only), cents(amount),
                    f"{prefix}month-end {name} {month}")
                counts[count_key] += 1

    categories = reference.rows("category-postings.csv", "register", "^(income|expenses):", "-b", str(START))
    category_totals = defaultdict(int)
    monthly_flow = defaultdict(lambda: [0, 0])
    category_spending = defaultdict(int)
    category_income = defaultdict(int)
    trends = defaultdict(int)
    for row in categories:
        category = row["account"].split(":", 1)[1]
        amount = -cents(row["amount"])  # Category allocations use the bank entry's sign in ASterling.
        category_totals[category] += amount
        monthly_flow[row["date"][:7]][0 if amount > 0 else 1] += abs(amount)
        (category_income if amount > 0 else category_spending)[category] += abs(amount)
        if amount < 0:
            trends[row["date"][:7], category] -= amount

    report = service.build_report(
        ReportRequest(fields=("date", "category", "amount", "running_balance"), start=START, end=END,
            group_by="category", metric="net")
    )
    require(dict(report.series), {key: value for key, value in category_totals.items() if value}, "category net totals")
    require((report.income, report.spending), (sum(category_income.values()), sum(category_spending.values())),
        "gross income/spending")
    counts["category_totals"] = len(category_totals)
    require(dict(service.breakdown(accounts.values(), "category")), dict(category_spending), "expense breakdown")
    require(dict(service.breakdown(accounts.values(), "category", income=True)), dict(category_income),
        "income breakdown")
    require(service.monthly_cash_flow(accounts.values(), START, END),
        [(month, *amounts) for month, amounts in sorted(monthly_flow.items())], "monthly cash flow")
    counts["cash_flow_months"] = len(monthly_flow)
    require(
        {(month, category): amount for month, category, amount in service.category_trend(accounts.values(), START, END)
        },
        dict(trends),
        "monthly category spending trends",
    )
    counts["category_trend_totals"] = len(trends)

    posted_categories = reference.rows("posted-category-postings.csv", "register", "^(income|expenses):", "-b",
        str(START), "not:status:!")
    operating = defaultdict(int)
    monthly_operating = defaultdict(int)
    for row in posted_categories:
        amount = -cents(row["amount"])
        operating[row["account"].split(":", 1)[1]] += amount
        monthly_operating[row["date"][:7]] += amount

    profit = service.business.profit_and_loss(START, END)
    detail = defaultdict(int)
    for row in profit.summary.rows:
        if row[1] not in {"Subtotal", "Operating Profit / Loss"}:
            detail[row[1]] += cents(row[2].replace("$", ""))

    require(dict(detail), dict(operating), "profit and loss category totals")
    require(profit.summary.net, sum(operating.values()), "profit and loss net")
    counts["profit_and_loss_categories"] = len(operating)
    for month in monthly_flow:
        last = month_end(month)
        monthly_profit = service.business.profit_and_loss(last.replace(day=1), last)
        require(monthly_profit.summary.net, monthly_operating[month], f"monthly profit and loss {month}")
        counts["profit_and_loss_months"] += 1

    net_worth = report_net(
        reference.run("balance-sheet.csv", "balancesheet", "-e", str(END + timedelta(days=1)), "-O", "csv")
    )
    require(sum(final.values()), net_worth, "net worth / balance sheet")
    statement_net = report_net(
        reference.run("income-statement.csv", "incomestatement", "not:status:!", "-b", str(START), "-e",
            str(END + timedelta(days=1)), "-O", "csv")
    )
    require(profit.summary.net, statement_net, "profit and loss / hledger income statement")

    # Preserve ASterling reports alongside the independently generated reports.
    reports = (("asterling-category-detail.csv", report), ("asterling-profit-and-loss.csv", profit.summary),
        ("asterling-profit-and-loss-detail.csv", profit.detail))
    for filename, result in reports:
        with (reference.output / filename).open("w", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            writer.writerow(result.headers)
            writer.writerows(result.rows)

    return {"checks": dict(counts), "final_balances_cents": final, "posted_final_balances_cents": posted_final,
        "net_worth_cents": net_worth, "income_cents": report.income, "spending_cents": report.spending,
        "posted_profit_and_loss_net_cents": profit.summary.net}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--hledger", default="hledger")
    parser.add_argument("--seed", type=int, default=20261205)
    parser.add_argument("--daily", type=int, default=12, help="ordinary synthetic events per day (default: 12)")
    args = parser.parse_args()
    if args.daily < 1:
        parser.error("--daily must be at least 1")

    version = subprocess.run([args.hledger, "--version"], capture_output=True, text=True, check=True).stdout.strip()
    output = args.output.expanduser().resolve()
    output.mkdir(parents=True, exist_ok=False)
    events = generate(args.seed, args.daily)
    (output / "events.json").write_text(json.dumps([asdict(item) for item in events], default=str, indent=2) + "\n",
        encoding="utf-8")
    journal = write_journal(events, output)
    reference = Reference(args.hledger, journal, output)
    reference.run("journal-check.txt", "check")
    print(f"{version}; {len(events):,} synthetic events, {START} through {END}", flush=True)
    accounts = populate(events, output)
    with closing(Database(output / "asterling.db")) as database:
        service = FinanceService(database)
        results = compare(service, accounts, reference)

        # Reconcile actual account registers against the independently computed
        # posted ending balances, then exercise backup/restore and cache rebuild.
        for name, identifier in accounts.items():
            entries = [item.id for item in service.transactions(identifier) if item.state == "posted"]
            service.reconcile_account(identifier, END, results["posted_final_balances_cents"][name], entries)

        backup = database.backup_to(output / "reconciled-backup.db")
        database.restore_from(backup)
        require({name: service.get_account(identifier).balance for name, identifier in accounts.items()},
            results["final_balances_cents"], "balances after backup/restore")
        repair = database.diagnose_and_repair()
        require(repair.needs_manual_attention, False, "database integrity after repair")
        require({name: service.get_account(identifier).balance for name, identifier in accounts.items()},
            results["final_balances_cents"], "balances after rebuilding totals")
        results["checks"]["reconciliations"] = len(accounts)
        results["checks"]["backup_restore_and_repair"] = 2

    results.update(
        {
            "status": "PASS",
            "hledger": version,
            "seed": args.seed,
            "events": len(events),
            "date_range": [str(START), str(END)],
            "mixed_account_splits": sum(
                len(event.allocations) > 1 and any(line.account for line in event.allocations) for event in events
            ),
            "edited_events": sum(event.edit for event in events),
            "pending_events": sum(event.state == "pending" for event in events),
            "voided_events": sum(event.state == "voided" for event in events),
        }
    )
    (output / "result.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(results, indent=2), flush=True)
    print(f"Inputs, database, and comparison reports: {output}", flush=True)


if __name__ == "__main__":
    main()
