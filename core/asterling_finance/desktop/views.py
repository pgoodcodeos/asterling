from contextlib import contextmanager
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Iterable

from ..models import Transaction, cents_to_dollars, dollars_to_cents

STATUSES = ("All", "Cleared", "Reconciled", "Unreviewed", "Reviewed", "Pending", "Voided", "Tax-related")
LEDGER_HEADERS = ("Date", "Payee", "Category / Labels", "Debit", "Credit", "Balance", "Status", "Memo")


def choice(value, label: str | None = None) -> dict:
    return {"value": str(value), "label": str(value) if label is None else label}


def field(key: str, label: str, value="", *, kind="text", options=(), **properties) -> dict:
    result = {"key": key, "label": label, "value": value, "kind": kind, **properties}
    if options:
        result["options"] = [item if isinstance(item, dict) else choice(item) for item in options]

    return result


def form(title: str, action: str, fields=(), *, detail="", button="Save", context=None, table=None) -> dict:
    return {"kind": "form", "title": title, "detail": detail, "action": action, "button": button,
        "fields": list(fields), "context": context or {}, "table": table}


def notice(title: str, detail: str, **properties) -> dict:
    return {"kind": "notice", "title": title, "detail": detail, **properties}


def table(headers: Iterable[str], rows: Iterable[Iterable], ids=(), action="") -> dict:
    return {"headers": list(headers), "rows": [[str(value) for value in row] for row in rows], "ids": list(ids),
        "action": action}


def labels(value: str) -> tuple[str, ...]:
    return tuple(name.strip() for name in value.split(",") if name.strip())


def day(value: str) -> date:
    return date.fromisoformat(value)


def dates(values: dict) -> tuple[date, date]:
    start, end = day(values["start"]), day(values["end"])
    if end < start:
        raise ValueError("Choose an end date on or after the start date.")

    return start, end


def date_fields(start=None, end=None) -> list[dict]:
    today = date.today()
    return [field("start", "From", str(start or today.replace(month=1, day=1)), kind="date"),
        field("end", "Through", str(end or today), kind="date")]


def optional_amount(value: str) -> int | None:
    return dollars_to_cents(value) if value.strip() else None


def ledger_row(transaction: Transaction) -> tuple[str, ...]:
    flags = [transaction.clearance, transaction.state if transaction.state != "posted" else "",
        "Reviewed" if transaction.is_reviewed else "", "Tax" if transaction.is_tax_related else "",
        "Receipt" if transaction.attachment_count else ""]
    category = transaction.display_category
    if transaction.labels:
        category += " · " + ", ".join(transaction.labels)

    return (str(transaction.date), transaction.payee, category,
        cents_to_dollars(-transaction.amount) if transaction.amount < 0 else "",
        cents_to_dollars(transaction.amount) if transaction.amount > 0 else "",
        cents_to_dollars(transaction.running_balance), " · ".join(flag for flag in flags if flag), transaction.memo)


def destination_path(value, database_path):
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError("Use Browse to choose a full destination path.")

    path = path.resolve()
    if path in {database_path,
        *(database_path.with_name(database_path.name + suffix) for suffix in ("-wal", "-shm", "-journal"))}:
        raise ValueError("Choose a destination other than a file used by the active database.")

    return path


@contextmanager
def private_output(path):
    """Publish a complete, user-private export after it has been written successfully."""
    with TemporaryDirectory(prefix=".asterling-output-", dir=path.parent) as directory:
        temporary = Path(directory) / path.name
        temporary.touch(mode=0o600)
        yield temporary
        temporary.chmod(0o600)
        temporary.replace(path)
