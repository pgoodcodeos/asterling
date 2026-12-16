"""Individual property and its dated allocations to the financial ledger."""

from dataclasses import dataclass
from datetime import date

DISPOSALS = frozenset({"sale", "scrap", "loss", "donation", "trade_in", "return", "owner_draw", "other"})


@dataclass(frozen=True, slots=True)
class Asset:
    id: int
    name: str
    acquired: date
    method: str
    treatment: str
    account_id: int | None
    classification: str = ""
    description: str = ""
    in_service: date | None = None
    policy: str = "none"
    life_months: int | None = None
    residual: int = 0
    original_cost: int | None = None
    tax_basis: int | None = None
    tax_depreciation: int | None = None
    business_use_bps: int | None = None
    market_value: int | None = None
    manufacturer: str = ""
    model: str = ""
    serial: str = ""
    warranty: date | None = None
    location: str = ""
    notes: str = ""


@dataclass(frozen=True, slots=True)
class Event:
    id: int
    asset_id: int
    day: date
    kind: str
    amount: int
    account_id: int | None = None
    transaction_id: int | None = None
    split_index: int | None = None
    proceeds: int | None = None
    fees: int = 0
    memo: str = ""


@dataclass(frozen=True, slots=True)
class AssetSnapshot:
    asset: Asset
    events: tuple[Event, ...]
    account_id: int | None
    cost: int
    depreciation: int
    impairment: int
    book_value: int
    disposal: Event | None
    status: str
    gain: int | None

    @classmethod
    def project(cls, asset: Asset, events: tuple[Event, ...]) -> "AssetSnapshot":
        account_id = asset.account_id
        cost = depreciation = impairment = 0
        disposal = None
        for event in events:
            if event.kind in {"acquisition", "trade_allowance", "improvement"}:
                cost += event.amount
            elif event.kind == "refund":
                cost -= event.amount
            elif event.kind == "depreciation":
                depreciation += event.amount
            elif event.kind == "impairment":
                impairment += event.amount
            elif event.kind == "transfer":
                account_id = event.account_id
            elif event.kind in DISPOSALS:
                disposal = event
        capitalized = asset.treatment == "capitalized"
        book_value = cost - depreciation - impairment if capitalized and disposal is None else 0
        status = "active"
        gain = None
        if disposal is not None:
            status = "disposed"
            if disposal.kind != "owner_draw":
                gain = (disposal.proceeds or 0) - disposal.fees - disposal.amount
        elif capitalized and depreciation and book_value <= asset.residual:
            status = "fully_depreciated"
        return cls(asset, events, account_id, cost, depreciation, impairment, book_value,
            disposal, status, gain)

    def through(self, day: date) -> "AssetSnapshot":
        """Project the available history through an earlier cutoff without another ledger read."""
        if self.events[-1].day <= day:
            return self
        events = tuple(event for event in self.events if event.day <= day)
        if not events:
            raise ValueError("The asset has no registered activity on or before that date.")
        return self.project(self.asset, events)
