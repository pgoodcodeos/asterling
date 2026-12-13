from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Iterable

CASH_ACCOUNT_TYPES = ("Checking", "Savings", "Cash")
TANGIBLE_ASSET = "Tangible Asset"
INTANGIBLE_ASSET = "Intangible Asset"
ASSET_ACCOUNT_TYPES = (TANGIBLE_ASSET, INTANGIBLE_ASSET)
LEGACY_ASSET_ACCOUNT_TYPES = {
    "Equipment": TANGIBLE_ASSET, "Vehicle": TANGIBLE_ASSET, "Real Estate": TANGIBLE_ASSET,
    "Other Tangible Asset": TANGIBLE_ASSET, "Domain Name": INTANGIBLE_ASSET, "Other Intangible Asset": INTANGIBLE_ASSET,
}
ACCOUNT_TYPES = ("Checking", "Savings", "Credit Card", "Loan", "Cash", "Other", *ASSET_ACCOUNT_TYPES)
BUSINESS_ACCOUNT_TYPES = ("Current Asset", "Current Liability", "Sales Tax Payable",
    "Accounts Receivable", "Accounts Payable")
LIABILITY_ACCOUNT_TYPES = frozenset({"credit card", "loan", "current liability", "sales tax payable", "accounts payable"})
SYSTEM_CATEGORY_NAMES = frozenset({"transfer", "balance adjustment"})


def alphabetize_labels(labels: Iterable[str]) -> tuple[str, ...]:
    """Return clean, case-insensitively unique labels in display order."""
    normalized: dict[str, str] = {}
    for label in labels:
        name = label.strip()
        if name:
            normalized.setdefault(name.casefold(), name)

    return tuple(sorted(normalized.values(), key=str.casefold))


def dollars_to_cents(value: str | Decimal | int | float) -> int:
    """Convert a display amount into exact integer cents."""
    try:
        amount = Decimal(str(value).replace(",", "").replace("$", "").strip())
        if not amount.is_finite():
            raise InvalidOperation

        cents = int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        if not -(2**63 - 1) <= cents <= 2**63 - 1:
            raise ValueError("Amount is outside the supported range.")

        return cents
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Enter a valid dollar amount.") from exc


def cents_to_dollars(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    amount = abs(cents)
    return f"{sign}${amount // 100:,}.{amount % 100:02d}"


def cents_to_decimal(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    dollars, remainder = divmod(abs(cents), 100)
    return f"{sign}{dollars}.{remainder:02d}"


def draft_to_transaction(draft: dict[str, str], *, allow_zero: bool = False) -> tuple[date, str, int, str, str]:
    """Validate an editable ledger row and convert it to service arguments."""
    debit = draft.get("debit", "").strip()
    credit = draft.get("credit", "").strip()
    if bool(debit) == bool(credit):
        raise ValueError("Enter an amount in either Debit or Credit, but not both.")

    amount = abs(dollars_to_cents(debit or credit))
    if not amount and not allow_zero:
        raise ValueError("Amount must be greater than zero.")

    if debit:
        amount = -amount

    payee = draft.get("payee", "").strip()
    category = draft.get("category", "").strip()
    if not payee:
        raise ValueError("Payee is required.")

    if not category:
        raise ValueError("Category is required.")

    try:
        transaction_date = date.fromisoformat(draft.get("date", "").strip())
    except ValueError as exc:
        raise ValueError("Dates must use YYYY-MM-DD format.") from exc

    return transaction_date, payee, amount, category, draft.get("memo", "").strip()


@dataclass(frozen=True)
class Account:
    id: int
    name: str
    account_type: str
    opening_balance: int
    balance: int
    account_last_four: str | None = None
    is_archived: bool = False
    business_role: str | None = None
    opening_date: date | None = None

    @property
    def is_liability(self) -> bool:
        return self.business_role == "owner_reimbursements" or self.account_type.casefold() in LIABILITY_ACCOUNT_TYPES


@dataclass(frozen=True)
class TransactionSplit:
    """A signed source allocation to a category, register account, or equity account."""

    category: str
    amount: int
    account_id: int | None = None
    counterpart_id: int | None = field(default=None, compare=False)
    equity_account_id: int | None = None


@dataclass(frozen=True)
class Transaction:
    id: int
    account_id: int
    date: date
    payee: str
    amount: int
    category: str
    memo: str
    running_balance: int
    transfer_group: str | None = None
    clearance: str = ""
    state: str = "posted"
    is_reviewed: bool = False
    is_tax_related: bool = False
    attachment_count: int = 0
    labels: tuple[str, ...] = ()
    split_categories: tuple[str, ...] = ()
    split_search_terms: str = field(default="", compare=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "labels", alphabetize_labels(self.labels))

    @property
    def display_category(self) -> str:
        return "Split" if self.split_categories else self.category


@dataclass(frozen=True)
class ReportRequest:
    fields: tuple[str, ...]
    account_ids: tuple[int, ...] = ()
    start: date | None = None
    end: date | None = None
    query: str = ""
    status: str = "All"
    minimum_amount: int | None = None
    maximum_amount: int | None = None
    category: str | None = None
    label: str | None = None
    direction: str = "all"
    include_transfers: bool = False
    group_by: str | None = None
    metric: str = "spending"


@dataclass(frozen=True)
class ReportResult:
    headers: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]
    transaction_count: int
    income: int
    spending: int
    net: int
    series: tuple[tuple[str, int], ...] = ()
    series_is_currency: bool = True
    row_ids: tuple[int | None, ...] = ()
    warning: str = ""


@dataclass(frozen=True)
class TransactionRule:
    id: int
    match_text: str
    replacement_payee: str | None
    category: str | None
    added_labels: tuple[str, ...] = ()
    removed_labels: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "added_labels", alphabetize_labels(self.added_labels))
        object.__setattr__(self, "removed_labels", alphabetize_labels(self.removed_labels))


@dataclass(frozen=True)
class Attachment:
    id: int
    transaction_id: int
    file_name: str
    media_type: str
    size: int


@dataclass(frozen=True)
class ReconciliationPreview:
    opening_balance: int
    ending_balance: int
    transactions: tuple[Transaction, ...]

    @property
    def selected_total(self) -> int:
        return sum(transaction.amount for transaction in self.transactions)

    @property
    def difference(self) -> int:
        return self.opening_balance + self.selected_total - self.ending_balance
