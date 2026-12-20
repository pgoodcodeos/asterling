from __future__ import annotations

from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Iterable, Mapping

from .assets import ASSET_PURCHASE_ACCOUNT_TYPES
from .database import SQLITE_BATCH_SIZE, id_batches
from .models import SYSTEM_CATEGORY_NAMES, TANGIBLE_ASSET, Transaction
from .property_corrections import CorrectionMixin
from .property_lifecycle import LifecycleMixin
from .property_models import Asset, AssetSnapshot, Event

if TYPE_CHECKING:
    from .service import FinanceService

_METADATA = {
    "classification": "", "description": "", "in_service": None, "policy": "none", "life_months": None,
    "residual": 0, "original_cost": None, "tax_basis": None, "tax_depreciation": None, "business_use_bps": None,
    "market_value": None, "manufacturer": "", "model": "", "serial": "", "warranty": None,
    "location": "", "notes": "",
}
_METHODS = {"purchase", "contribution", "opening", "existing", "owner_paid"}


def _cents(value: int, label: str) -> None:
    if type(value) is not int or not 0 <= value < 2**63:
        raise ValueError(f"Enter a nonnegative {label} in cents.")


def _asset_name(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Enter an asset name.")
    return value.strip()


def _encode(value):
    return value.isoformat() if isinstance(value, date) else value


def _asset(row) -> Asset:
    data = dict(row)
    for key in ("acquired", "in_service", "warranty"):
        if data[key] is not None:
            data[key] = date.fromisoformat(data[key])
    return Asset(**data)


def _event(row) -> Event:
    return Event(row["id"], row["asset_id"], date.fromisoformat(row["day"]), row["kind"], row["amount"],
        row["account_id"], row["transaction_id"], row["split_index"], row["proceeds"], row["fees"], row["memo"])


class PropertyRegister(LifecycleMixin, CorrectionMixin):
    """Associate individually identifiable property with its posted ledger activity."""

    def __init__(self, finance: FinanceService):
        self.finance = finance

    @staticmethod
    def _metadata(values, acquired, capitalized):
        unknown = values.keys() - _METADATA.keys()
        if unknown:
            raise ValueError(f"Unknown property fields: {', '.join(sorted(unknown))}.")
        result = dict(values)
        for key, value in result.items():
            if isinstance(_METADATA[key], str):
                if not isinstance(value, str):
                    raise ValueError(f"Enter text for {key.replace('_', ' ')}.")
                result[key] = value.strip()
        for key in ("in_service", "warranty"):
            if result.get(key) is not None and type(result[key]) is not date:
                raise ValueError(f"Enter a valid {key.replace('_', ' ')} date.")
        if result.get("in_service") is not None and result["in_service"] < acquired:
            raise ValueError("Choose a placed-in-service date on or after acquisition.")

        for key in ("original_cost", "tax_basis", "tax_depreciation", "market_value", "business_use_bps"):
            if result.get(key) is not None:
                _cents(result[key], key.replace("_", " "))
        _cents(result["residual"], "residual value")
        if result.get("business_use_bps") is not None and result["business_use_bps"] > 10_000:
            raise ValueError("Business use must be between 0% and 100%.")
        if result["life_months"] is not None and (
            type(result["life_months"]) is not int or not 1 <= result["life_months"] <= 1200
        ):
            raise ValueError("Enter a useful life between 1 and 1,200 months.")
        if result["policy"] not in {"none", "manual", "monthly", "annual"}:
            raise ValueError("Choose a depreciation policy.")
        if not capitalized and (result["policy"] != "none" or result["residual"]):
            raise ValueError("Book depreciation requires capitalized property.")
        if result["policy"] in {"monthly", "annual"} and (
            result["life_months"] is None or result["in_service"] is None
        ):
            raise ValueError("Automatic depreciation requires a service date and useful life.")
        return result

    def acquire(self, name: str, day: date, method: str, amount: int, *, account_id: int | None = None,
        settlement_account_id: int | None = None, category: str = "", transaction_id: int | None = None,
        split_index: int | None = None, opening_depreciation: int = 0,
        funding: Iterable[tuple[int, int]] = (), opening_day: date | None = None,
        equity_id: int | None = None, receipt: str | Path | None = None,
        _trade_in_transaction_id: int | None = None, **metadata) -> int:
        name = _asset_name(name)
        if type(day) is not date or not isinstance(method, str) or method not in _METHODS:
            raise ValueError("Enter an asset name, acquisition date and acquisition method.")
        _cents(amount, "acquisition amount")
        _cents(opening_depreciation, "opening depreciation")
        capitalized = account_id is not None
        historical = method in {"opening", "existing"}
        values = self._metadata({**_METADATA, **metadata}, day, capitalized)
        if opening_day is not None and (type(opening_day) is not date or opening_day < day or not historical):
            raise ValueError("Choose an opening date on or after historical acquisition.")
        if opening_depreciation and (not historical or not capitalized or opening_depreciation > amount):
            raise ValueError("Opening depreciation must be within a capitalized historical asset's acquisition cost.")
        if capitalized and values["residual"] > amount - opening_depreciation:
            raise ValueError("Residual value cannot exceed the initial book value.")
        funding = tuple(funding)
        if split_index is not None:
            if transaction_id is None:
                raise ValueError("Choose the transaction for the split allocation.")
            if type(split_index) is not int or split_index < 0:
                raise ValueError("Choose the purchase split to allocate.")
        if not isinstance(category, str):
            raise ValueError("Enter an expense category name.")
        category = category.strip()
        if (funding or settlement_account_id is not None) and (transaction_id is not None or method != "purchase"):
            raise ValueError("Payment accounts apply when recording a new purchase.")
        if funding and (not capitalized or settlement_account_id is not None):
            raise ValueError("Use funding allocations for a capitalized purchase with no separate payment account.")
        if equity_id is not None and (method not in {"contribution", "owner_paid"} or transaction_id is not None):
            raise ValueError("Choose equity when posting a new owner contribution or owner-funded purchase.")
        if method == "contribution" and not capitalized:
            raise ValueError("Choose a tangible asset account for a property contribution.")

        connection = self.finance.db.connection
        with connection.atomic():
            account = self._asset_account(account_id) if capitalized else None
            effective_day = day
            postings = []
            if transaction_id is not None:
                transaction = self.finance.get_transaction(transaction_id)
                effective_day = transaction.date
                if (not historical and effective_day != day) or effective_day < day:
                    raise ValueError("Use the transaction date for the purchase or a prior historical acquisition date.")
                linked, linked_split = self._acquisition_link(
                    transaction, split_index, account_id, category, amount - opening_depreciation,
                )
                effective_day = linked.date
                if effective_day < day:
                    raise ValueError("The asset posting cannot precede acquisition.")
                if opening_day is not None and opening_day != effective_day:
                    raise ValueError("Use the linked opening transaction's date.")
                postings.append((linked.id, linked_split, amount, "acquisition"))
            elif historical:
                effective_day = opening_day or (account.opening_date if account else None) or day
                if effective_day < day:
                    raise ValueError("Choose an opening date on or after historical acquisition.")
                if account:
                    self._check_opening_allocation(account, amount - opening_depreciation, effective_day)
                postings.append((None, None, amount, "acquisition"))
            elif method in {"contribution", "owner_paid"} and capitalized:
                postings.append((self.finance.assets.record(
                    account_id, day, "contribution", amount, equity_id=equity_id,
                    memo=f"{'Owner-paid purchase' if method == 'owner_paid' else 'Property contribution'}: {name}",
                ), None, amount, "acquisition"))
            elif capitalized:
                postings = self._purchase_postings(
                    account_id, day, name, amount, funding, settlement_account_id, _trade_in_transaction_id,
                )
            else:
                if not amount:
                    raise ValueError("Enter a positive purchase amount.")
                self._expense_category(category)
                if method == "owner_paid":
                    created = self.finance.business.record_owner_paid_expense(
                        day, name, amount, self.finance._category_id(category), equity_id=equity_id,
                    )
                else:
                    self._payment_account(settlement_account_id)
                    created = self.finance.add_transaction(settlement_account_id, day, name, -amount, category)
                    if self.finance.get_transaction(created).category.casefold() != category.casefold():
                        raise ValueError("A matching transaction rule selected a different expense category.")
                postings.append((created, 0 if method == "owner_paid" else None, amount, "acquisition"))

            data = dict(name=name, acquired=day, method=method, treatment="capitalized" if capitalized else "expensed",
                account_id=account_id, **values)
            cursor = connection.execute(
                f"INSERT INTO tracked_assets ({', '.join(data)}) VALUES ({', '.join('?' for _ in data)})",
                tuple(map(_encode, data.values())),
            )
            asset_id = int(cursor.lastrowid)
            for linked_id, linked_split, part, kind in postings:
                self._event(asset_id, effective_day, kind, part, account_id=account_id,
                    transaction_id=linked_id, split_index=linked_split)
            if opening_depreciation:
                self._event(asset_id, effective_day, "depreciation", opening_depreciation, account_id=account_id,
                    memo="Opening accumulated depreciation")
            if receipt is not None:
                receipt_transaction = transaction_id if transaction_id is not None else postings[0][0]
                if receipt_transaction is None:
                    raise ValueError("Link a ledger transaction to attach the property's receipt.")
                self.finance.add_attachment(receipt_transaction, receipt)
            return asset_id

    def _purchase_postings(
        self, account_id: int, day: date, name: str, amount: int, funding: tuple[tuple[int, int], ...],
        settlement_account_id: int | None, trade_in_id: int | None,
    ) -> list[tuple[int, None, int, str]]:
        postings = []
        if trade_in_id is not None:
            allowance = self.finance.get_transaction(trade_in_id)
            if allowance.date != day or allowance.account_id != account_id:
                raise ValueError("The trade-in allowance must be posted to the replacement asset account.")
            self._acquisition_link(allowance, None, account_id, "", allowance.amount)
            postings.append((allowance.id, None, allowance.amount, "trade_allowance"))
            remaining = amount - allowance.amount
        else:
            remaining = amount
        allocations = funding or (((settlement_account_id, remaining),) if remaining else ())
        for _, part in allocations:
            _cents(part, "funding amount")
        if (
            not (postings or allocations)
            or any(not part for _, part in allocations)
            or sum(part for _, part in allocations) != remaining
        ):
            raise ValueError("Positive funding allocations must add up to the purchase amount.")
        for source_id, part in allocations:
            postings.append((self.finance.assets.record(
                account_id, day, "purchase", part, settlement_account_id=source_id, memo=name,
            ), None, part, "acquisition"))
        return postings

    def acquire_bulk(self, acquisitions: Iterable[Mapping]) -> tuple[int, ...]:
        """Register multiple identified allocations together or roll the whole batch back."""
        with self.finance.db.connection.atomic():
            return tuple(self.acquire(**allocation) for allocation in acquisitions)

    def _asset_account(self, account_id):
        account = self.finance.get_account(account_id)
        if account.account_type != TANGIBLE_ASSET or account.is_archived or account.business_role:
            raise ValueError("Choose an active tangible asset account.")
        return account

    def _payment_account(self, account_id):
        if account_id is None:
            raise ValueError("Choose a payment account.")
        account = self.finance.get_account(account_id)
        if account.account_type not in ASSET_PURCHASE_ACCOUNT_TYPES or account.is_archived or account.business_role:
            raise ValueError("Choose an active bank, cash, card or loan account.")

    def _expense_category(self, category):
        category = category.strip()
        if not category or category.casefold() in SYSTEM_CATEGORY_NAMES | {"loan principal"}:
            raise ValueError("Choose an ordinary expense category.")
        row = self.finance.db.connection.execute(
            """SELECT c.is_system, COALESCE(extra.role, c.business_role) AS business_role FROM categories c
               LEFT JOIN category_roles_extra extra ON extra.category_id=c.id WHERE c.name=? COLLATE NOCASE""",
            (category,),
        ).fetchone()
        if row is not None and (row["is_system"] or row["business_role"] in {
            "owner_equity", "income", "sales_return", "other_income", "non_operating"
        }):
            raise ValueError("Choose an ordinary expense category.")

    def _check_opening_allocation(self, account, net, effective_day):
        if account.opening_date is not None and effective_day < account.opening_date:
            raise ValueError("Choose a date on or after the account's opening date.")
        used = self.finance.db.connection.execute(
            """SELECT COALESCE(SUM(e.amount - COALESCE((
                       SELECT SUM(d.amount) FROM asset_events d WHERE d.asset_id=e.asset_id
                       AND d.kind='depreciation' AND d.transaction_id IS NULL
                       AND d.memo='Opening accumulated depreciation'), 0)), 0)
               FROM tracked_assets a JOIN asset_events e ON e.asset_id=a.id
               WHERE a.account_id=? AND a.method IN ('opening', 'existing')
                 AND e.transaction_id IS NULL AND e.kind='acquisition'""",
            (account.id,),
        ).fetchone()[0]
        if used + net > account.opening_balance:
            raise ValueError("The allocated book value exceeds the account's opening balance.")

    def _split_position(self, transaction_id, index):
        # UI indices are dense. An older or restored ledger can have gaps in its stored positions.
        row = self.finance.db.connection.execute(
            "SELECT position FROM transaction_splits WHERE transaction_id=? ORDER BY position LIMIT 1 OFFSET ?",
            (transaction_id, index),
        ).fetchone()
        if row is None:
            raise ValueError("Choose an existing transaction split.")
        return row[0]

    def _acquisition_link(
        self, transaction: Transaction, split_index: int | None, account_id: int | None, category: str, net: int,
    ) -> tuple[Transaction, int | None]:
        finance = self.finance
        connection = finance.db.connection
        if transaction.state != "posted":
            raise ValueError("Choose a posted acquisition transaction.")
        parent_id = finance.split_parent_transaction_id(transaction.id)
        counterpart_id = transaction.id if parent_id is not None else None
        if parent_id is not None:
            transaction = finance.get_transaction(parent_id)
        splits = finance.transaction_splits(transaction.id)
        if counterpart_id is not None:
            for index, split in enumerate(splits):
                if split.counterpart_id == counterpart_id:
                    if split_index is not None and split_index != index:
                        raise ValueError("Choose the matching transaction split.")
                    split_index = index
                    break
            else:
                raise ValueError("The selected transaction has no matching split.")
            if transaction.state != "posted":
                raise ValueError("Choose a posted acquisition transaction.")
        if splits:
            if type(split_index) is not int or not 0 <= split_index < len(splits):
                raise ValueError("Choose the purchase split to allocate.")
            split = splits[split_index]
            split_index = self._split_position(transaction.id, split_index)
            if split.amount >= 0 or split.account_id != account_id or split.equity_account_id is not None:
                raise ValueError("The selected split must record the expense or fund the chosen asset account.")
            if split.counterpart_id is not None:
                if (
                    split.counterpart_id != counterpart_id
                    and finance.get_transaction(split.counterpart_id).state != "posted"
                ):
                    raise ValueError("Choose a posted acquisition transaction.")
                if connection.execute(
                    "SELECT 1 FROM asset_events WHERE transaction_id=? LIMIT 1", (split.counterpart_id,),
                ).fetchone():
                    raise ValueError("The other side of this split is already allocated to property.")
            if account_id is None:
                self._expense_category(split.category)
                if category and category.casefold() != split.category.casefold():
                    raise ValueError("Use the existing split's expense category.")
            capacity = -split.amount
        elif split_index is not None:
            raise ValueError("This transaction has no split to allocate.")
        elif account_id is None:
            if transaction.amount >= 0 or transaction.transfer_group:
                raise ValueError("Choose an expense transaction.")
            if finance.assets.recorded_ids([transaction.id]):
                raise ValueError("Choose an ordinary expense transaction.")
            self._expense_category(transaction.category)
            if category and category.casefold() != transaction.category.casefold():
                raise ValueError("Use the existing transaction's expense category.")
            capacity = -transaction.amount
        else:
            if transaction.transfer_group and transaction.account_id != account_id:
                peer = connection.execute(
                    "SELECT id FROM transactions WHERE transfer_group=? AND account_id=?",
                    (transaction.transfer_group, account_id),
                ).fetchone()
                if peer is not None:
                    transaction = finance.get_transaction(peer["id"])
            if transaction.account_id != account_id:
                if transaction.transfer_group or transaction.amount != -net or net <= 0:
                    raise ValueError("Allocate a partial purchase by splitting the transaction first.")
                self._payment_account(transaction.account_id)
                if self.for_transaction(transaction.id):
                    raise ValueError("This posting is already allocated to property.")
                group = finance.convert_transaction_to_transfer(transaction.id, account_id, transaction.date,
                    transaction.amount, transaction.memo, labels=transaction.labels)
                transaction = finance.get_transaction(finance.transfer_entry_id(group, account_id))
                connection.execute(
                    "INSERT INTO asset_transactions(transaction_id, activity) VALUES (?, 'purchase')",
                    (transaction.id,),
                )
            if transaction.state != "posted" or transaction.amount <= 0:
                raise ValueError("Choose a posted addition to the asset account.")
            capacity = transaction.amount

        if transaction.transfer_group and connection.execute(
            """SELECT 1 FROM transactions peer JOIN asset_events event ON event.transaction_id = peer.id
               WHERE peer.transfer_group = ? AND peer.id != ? LIMIT 1""",
            (transaction.transfer_group, transaction.id),
        ).fetchone():
            raise ValueError("The other side of this transfer is already allocated to property.")
        used = connection.execute(
            """SELECT COALESCE(SUM(CASE WHEN e.kind='acquisition' THEN e.amount - COALESCE((
                       SELECT SUM(d.amount) FROM asset_events d WHERE d.asset_id=e.asset_id
                       AND d.kind='depreciation' AND d.transaction_id IS NULL
                       AND d.memo='Opening accumulated depreciation'), 0) ELSE e.amount END), 0)
               FROM asset_events e WHERE e.transaction_id=? AND e.split_index IS ?
                AND e.kind IN ('acquisition', 'trade_allowance', 'improvement', 'repair')""",
            (transaction.id, split_index),
        ).fetchone()[0]
        if not net or used + net > capacity:
            raise ValueError("The acquisition exceeds the unallocated transaction amount.")
        return transaction, split_index

    def update(self, asset_id: int, **metadata) -> None:
        connection = self.finance.db.connection
        with connection.atomic():
            current = self.snapshot(asset_id)
            name = _asset_name(metadata.pop("name", current.asset.name))
            values = self._metadata(
                {**{key: getattr(current.asset, key) for key in _METADATA}, **metadata},
                current.asset.acquired, current.asset.treatment == "capitalized",
            )
            if values["in_service"] is not None and any(
                event.kind == "depreciation" and event.transaction_id is not None and event.day < values["in_service"]
                for event in current.events
            ):
                raise ValueError("The in-service date cannot follow posted depreciation.")
            if values["residual"] != current.asset.residual and values["residual"] > current.book_value:
                raise ValueError("Residual value cannot exceed current book value.")
            values["name"] = name
            connection.execute(
                f"UPDATE tracked_assets SET {', '.join(f'{key}=?' for key in values)} WHERE id=?",
                (*map(_encode, values.values()), asset_id),
            )

    def _event(self, asset_id: int, day: date, kind: str, amount: int, *, account_id=None,
        transaction_id=None, split_index=None, proceeds=None, fees=0, memo="") -> int:
        for value, label in ((amount, "event amount"), (fees, "fee amount")):
            _cents(value, label)
        if proceeds is not None:
            _cents(proceeds, "proceeds amount")
        cursor = self.finance.db.connection.execute(
            """INSERT INTO asset_events
                (asset_id, day, kind, amount, account_id, transaction_id, split_index, proceeds, fees, memo)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (asset_id, day.isoformat(), kind, amount, account_id, transaction_id, split_index, proceeds, fees,
                memo.strip()),
        )
        return int(cursor.lastrowid)

    def snapshot(self, asset_id: int, as_of: date | None = None) -> AssetSnapshot:
        connection = self.finance.db.connection
        with connection.read_snapshot():
            row = connection.execute("SELECT * FROM tracked_assets WHERE id=?", (asset_id,)).fetchone()
            if row is None:
                raise ValueError("Asset not found.")
            query = "SELECT * FROM asset_events WHERE asset_id=?"
            params = (asset_id,)
            if as_of is not None:
                query += " AND day<=?"
                params += (_encode(as_of),)
            events = tuple(_event(event) for event in connection.execute(query + " ORDER BY day, id", params))
            if not events:
                raise ValueError("The asset has no registered activity on or before that date.")
            return AssetSnapshot.project(_asset(row), events)

    def snapshots(
        self, as_of: date | None = None, *, asset_ids: Iterable[int] | None = None,
    ) -> tuple[AssetSnapshot, ...]:
        connection = self.finance.db.connection
        batches = ((),) if asset_ids is None else id_batches(asset_ids)
        cutoff = "day <= ?" if as_of is not None else "1"
        parameters = (_encode(as_of),) if as_of is not None else ()
        events = defaultdict(list)
        with connection.read_snapshot():
            for batch in batches:
                scope = f" AND asset_id IN ({', '.join('?' for _ in batch)})" if batch else ""
                for row in connection.execute(
                    f"SELECT * FROM asset_events WHERE {cutoff}{scope} ORDER BY asset_id, day, id",
                    (*parameters, *batch),
                ):
                    events[row["asset_id"]].append(_event(row))

            if not events:
                return ()

            matching = tuple(events) if len(events) <= SQLITE_BATCH_SIZE else ()
            scope = f" WHERE id IN ({', '.join('?' for _ in matching)})" if matching else ""
            sql = f"SELECT * FROM tracked_assets{scope} ORDER BY name COLLATE NOCASE, id"
            assets = connection.execute(sql, matching)
            return tuple(AssetSnapshot.project(_asset(row), tuple(events[row["id"]])) for row in assets
                if row["id"] in events)

    def for_transaction(self, transaction_id: int) -> tuple[int, ...]:
        return self.for_transactions((transaction_id,))

    def latest_event_day(self, asset_ids: Iterable[int]) -> date | None:
        connection = self.finance.db.connection
        latest = ""
        with connection.read_snapshot():
            for batch in id_batches(asset_ids):
                placeholders = ", ".join("?" for _ in batch)
                result = connection.execute(f"SELECT MAX(day) FROM asset_events WHERE asset_id IN ({placeholders})",
                    batch).fetchone()[0]
                latest = max(latest, result or "")

        return date.fromisoformat(latest) if latest else None

    def for_transactions(
        self, transaction_ids: Iterable[int], *, include_split_family: bool = False,
    ) -> tuple[int, ...]:
        """Resolve linked assets, including sibling allocations when reviewing a deletion."""
        connection = self.finance.db.connection
        assets = set()
        with connection.read_snapshot():
            ids = self.finance._split_family_ids(transaction_ids) if include_split_family else transaction_ids
            for batch in id_batches(ids):
                placeholders = ", ".join("?" for _ in batch)
                rows = connection.execute(
                    f"""WITH selected AS (SELECT id, transfer_group FROM transactions WHERE id IN ({placeholders})),
                        linked AS (
                            SELECT id FROM selected
                            UNION ALL SELECT peer.id FROM transactions peer
                                WHERE peer.transfer_group IN (SELECT transfer_group FROM selected)
                                AND peer.id NOT IN (SELECT id FROM selected)
                            UNION ALL SELECT link.counterpart_id FROM selected s
                                JOIN split_transfer_links link ON link.transaction_id = s.id
                        )
                        SELECT e.asset_id FROM linked JOIN asset_events e ON e.transaction_id=linked.id
                        UNION
                        SELECT e.asset_id FROM selected s JOIN split_transfer_links link ON link.counterpart_id=s.id
                            JOIN asset_events e ON e.transaction_id=link.transaction_id
                                AND (e.split_index IS NULL OR e.split_index=link.position)""", batch,
                )
                assets.update(row[0] for row in rows)

        return tuple(sorted(assets))
