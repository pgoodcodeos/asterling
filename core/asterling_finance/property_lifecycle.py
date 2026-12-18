from __future__ import annotations

from calendar import monthrange
from datetime import date
from fractions import Fraction

from .assets import ASSET_PURCHASE_ACCOUNT_TYPES
from .models import CASH_ACCOUNT_TYPES, TANGIBLE_ASSET, TransactionSplit
from .property_models import DISPOSALS, AssetSnapshot


SALE_CATEGORY = "Gain or Loss on Asset Sale"
FINANCIAL_EVENTS = {"improvement", "refund", "depreciation", "impairment", "transfer", "trade_allowance", *DISPOSALS}


def _amount(value: int) -> None:
    if type(value) is not int or not 0 <= value < 2**63:
        raise ValueError("Enter a nonnegative amount in cents.")


def _month_after(day: date, months: int) -> tuple[int, int]:
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    return year, month + 1


def latest_financial_date(snapshot: AssetSnapshot) -> date:
    return next((event.day for event in reversed(snapshot.events) if event.kind in FINANCIAL_EVENTS),
        snapshot.events[0].day)


class LifecycleMixin:
    def _lifecycle_snapshot(self, asset_id: int, day: date, *, financial: bool = True):
        if type(day) is not date:
            raise ValueError("Choose a valid activity date.")
        current = self.snapshot(asset_id)
        if day < current.asset.acquired:
            raise ValueError("Activity cannot precede acquisition.")
        if current.disposal and (financial or day >= current.disposal.day):
            raise ValueError("This asset has already been disposed of.")
        if financial and any(event.day > day and event.kind in FINANCIAL_EVENTS | {"acquisition"}
            for event in current.events):
            raise ValueError("A later financial event depends on this asset. Review it before posting backdated activity.")
        return current.through(day)

    def _eligible_lifecycle_account(self, account_id, types):
        if account_id is None:
            raise ValueError("Choose an account for this activity.")
        account = self.finance.get_account(account_id)
        if account.account_type not in types or account.is_archived or account.business_role:
            raise ValueError("Choose an eligible active account.")
        return account.id

    def _ordinary_link(self, transaction_id, day, amount, split_index=None):
        """Validate a posting and return its transaction, stored split position, and category."""
        transaction = self.finance.get_transaction(transaction_id)
        category = transaction.category
        signed_amount = transaction.amount
        if split_index is not None:
            splits = self.finance.transaction_splits(transaction_id)
            if type(split_index) is not int or not 0 <= split_index < len(splits):
                raise ValueError("Choose an existing split.")
            split = splits[split_index]
            if split.account_id is not None or split.equity_account_id is not None:
                raise ValueError("Choose an ordinary category split.")
            category, signed_amount = split.category, split.amount
        whole_split = split_index is None and (transaction.split_categories
            or self.finance.has_split_counterparts([transaction_id]))
        if (transaction.date != day or transaction.state != "posted" or transaction.transfer_group or whole_split
            or signed_amount * amount <= 0):
            raise ValueError("The selected posting must match the activity date and payment direction.")
        if split_index is not None:
            split_index = self._split_position(transaction_id, split_index)
        links = self.finance.db.connection.execute(
            "SELECT split_index, amount FROM asset_events WHERE transaction_id = ?", (transaction_id,)
        ).fetchall()
        if any(link[0] is None or split_index is None for link in links):
            raise ValueError("This posting is already allocated to property.")
        if sum(link[1] for link in links if link[0] == split_index) + abs(amount) > abs(signed_amount):
            raise ValueError("The amount exceeds the available allocation on the posting.")
        return transaction, split_index, category

    def activity(self, asset_id, day, kind, amount=0, *, settlement_account_id=None, category="",
        transaction_id=None, split_index=None, account_id=None, memo=""):
        if kind not in {"improvement", "repair", "refund", "depreciation", "impairment", "transfer", "note"}:
            raise ValueError("Choose a property activity.")
        _amount(amount)
        if split_index is not None and transaction_id is None:
            raise ValueError("Choose the transaction containing that split.")
        if transaction_id is not None and settlement_account_id is not None:
            raise ValueError("Choose a payment account or an existing transaction.")
        if account_id is not None and kind != "transfer":
            raise ValueError("Choose a destination asset account only for a transfer.")
        with self.finance.db.connection.atomic():
            snapshot = self._lifecycle_snapshot(asset_id, day, financial=kind not in {"note", "repair"})
            current_account = snapshot.account_id
            if ((kind in {"note", "transfer"} and amount)
                or (kind not in {"note", "transfer", "repair"} and not amount)):
                raise ValueError("Enter a positive amount for monetary activity.")
            if kind in {"note", "transfer", "depreciation", "impairment"} and (
                settlement_account_id is not None or transaction_id is not None
            ):
                raise ValueError("The selected activity has no payment account or existing payment.")
            if kind not in {"note", "repair", "refund"} and current_account is None:
                raise ValueError("This activity requires capitalized property.")

            if kind == "transfer":
                destination = self._eligible_lifecycle_account(account_id, (TANGIBLE_ASSET,))
                if destination == current_account:
                    raise ValueError("Choose a different asset account.")
                amount = snapshot.book_value
                if amount:
                    if self.finance.balance_on(current_account, day, posted_only=True) < amount:
                        raise ValueError("The source account has insufficient posted book value.")
                    group = self.finance.create_transfer(current_account, destination, day, amount, memo)
                    transaction_id = self.finance.transfer_entry_id(group, current_account)
                current_account = destination
            elif kind in {"depreciation", "impairment"}:
                transaction_id = self._record_reduction(snapshot, day, kind, amount, snapshot.book_value, memo)
            elif kind in {"repair", "improvement", "refund"}:
                if kind == "repair" and category:
                    self._expense_category(category)
                if kind == "refund" and amount > (snapshot.book_value if current_account is not None else snapshot.cost):
                    raise ValueError("The refund exceeds the property's remaining cost or book value.")
                signed_amount = amount if kind == "refund" else -amount
                if transaction_id is not None:
                    linked, split_index, expense = self._ordinary_link(transaction_id, day, signed_amount, split_index)
                    self._eligible_lifecycle_account(linked.account_id, ASSET_PURCHASE_ACCOUNT_TYPES)
                    if kind == "repair" or current_account is None:
                        self._expense_category(expense)
                    if current_account is not None and kind in {"refund", "improvement"}:
                        if split_index is not None or abs(linked.amount) != amount:
                            raise ValueError("Match the complete posting to move its book value.")
                        self.finance.convert_transaction_to_transfer(
                            transaction_id, current_account, day, linked.amount, linked.memo)
                elif settlement_account_id is not None:
                    settlement = self._eligible_lifecycle_account(
                        settlement_account_id, ASSET_PURCHASE_ACCOUNT_TYPES)
                    if kind == "improvement":
                        transaction_id = self.finance.assets.record(current_account, day, "purchase", amount,
                            settlement_account_id=settlement, payee=snapshot.asset.name, memo=memo)
                    elif kind == "refund" and current_account is not None:
                        if self.finance.balance_on(current_account, day, posted_only=True) < amount:
                            raise ValueError("The source account has insufficient posted book value.")
                        group = self.finance.create_transfer(current_account, settlement, day, amount, memo)
                        transaction_id = self.finance.transfer_entry_id(group, current_account)
                    else:
                        expense = category or ("Repairs and Maintenance" if kind == "repair" else "Equipment Expense")
                        self._expense_category(expense)
                        transaction_id = self.finance.add_transaction(settlement, day, snapshot.asset.name,
                            signed_amount, expense, memo, labels=())
                        if self.finance.get_transaction(transaction_id).category.casefold() != expense.strip().casefold():
                            raise ValueError("A transaction rule selected a different expense category.")
                elif amount:
                    raise ValueError("Choose a payment account or an existing transaction.")

            event_id = self._event(asset_id, day, kind, amount, account_id=current_account,
                transaction_id=transaction_id, split_index=split_index, memo=memo)
            if snapshot.account_id is not None and kind in {"transfer", "refund"}:
                self.finance.assets.check_book_values([snapshot.account_id])
            return event_id

    def _record_reduction(self, snapshot, day, kind, amount, book_value, memo):
        asset = snapshot.asset
        depreciation = kind == "depreciation"
        if depreciation and asset.policy == "none":
            raise ValueError("Choose a depreciation policy before posting depreciation.")
        if depreciation and asset.in_service and day < asset.in_service:
            raise ValueError("Depreciation cannot precede the in-service date.")
        floor = asset.residual if depreciation else 0
        if amount > book_value - floor:
            raise ValueError("The reduction exceeds the available book value.")
        return self.finance.assets.record(snapshot.account_id, day,
            "depreciation" if depreciation else "write_off", amount, payee=asset.name, memo=memo,
            category="" if depreciation else "Asset Impairment")

    def schedule(self, asset_id, through):
        """Return unposted straight-line amounts at the selected calendar period ends."""
        return self.project_schedule(self.snapshot(asset_id), through)

    @staticmethod
    def project_schedule(current: AssetSnapshot, through: date, *, closing: bool = False) -> tuple[tuple[date, int], ...]:
        """Project unposted depreciation from an asset snapshot already loaded by the caller."""
        if type(through) is not date:
            raise ValueError("Choose a valid depreciation date.")

        asset = current.asset
        if (asset.policy not in {"monthly", "annual"} or not asset.life_months
            or current.disposal is not None):
            return ()
        first_posting = current.events[0].day
        service_day = asset.in_service or asset.acquired
        start = max(service_day, first_posting)
        year, month = _month_after(service_day, asset.life_months)
        anniversary_day = min(service_day.day, monthrange(year, month)[1])

        # Gregorian leap years repeat every 400 years. Preserve the useful life even beyond date.max.
        cycles, cycle_year = divmod(year - 1, 400)
        anniversary = cycles * 146_097 + date(cycle_year + 1, month, anniversary_day).toordinal()
        last_day = max(start.toordinal(), anniversary - 1)
        last = date.fromordinal(min(last_day, date.max.toordinal()))
        schedule_end = min(through, last)
        if schedule_end < start:
            return ()

        opening = current.through(start)
        historical_depreciation = sum(event.amount for event in opening.events
            if event.kind == "depreciation" and event.transaction_id is None)
        basis = max(0, opening.cost - opening.impairment - historical_depreciation - asset.residual)
        closing_snapshot = current.through(through)
        recognized = closing_snapshot.depreciation - historical_depreciation
        capacity = closing_snapshot.book_value - asset.residual
        period = date(start.year, 12, 31) if asset.policy == "annual" else date(
            start.year, start.month, monthrange(start.year, start.month)[1])
        dues = []
        forecast = 0
        remaining = opening.book_value - asset.residual
        accrual_day = start.toordinal()
        daily_rate = Fraction(basis, last_day - accrual_day + 1)
        earned = Fraction(0)
        subsequent = iter(event for event in current.events if event.day > start)
        event = next(subsequent, None)
        while True:
            posting_day = min(period, last)
            if posting_day > schedule_end:
                if not closing:
                    break
                posting_day = schedule_end
            while event is not None and event.day <= posting_day:
                if event.kind in {"improvement", "refund", "impairment"}:
                    change = event.amount if event.kind == "improvement" else -event.amount
                    remaining += change
                    effective = event.day.toordinal()
                    # Accrue up to the change, then spread it over the remaining life.
                    earned += daily_rate * (effective - accrual_day)
                    daily_rate += Fraction(change, last_day - effective + 1)
                    accrual_day = effective
                elif event.kind == "depreciation":
                    remaining -= event.amount
                event = next(subsequent, None)
            next_day = posting_day.toordinal() + 1
            earned += daily_rate * (next_day - accrual_day)
            accrual_day = next_day
            # Match the ledger's half-up convention without converting to floating point.
            target = (2 * earned.numerator + earned.denominator) // (2 * earned.denominator)
            due = min(target - recognized, remaining, capacity) - forecast
            if due > 0:
                dues.append((posting_day, due))
                forecast += due
            if posting_day >= schedule_end:
                break
            if asset.policy == "annual":
                period = date(period.year + 1, 12, 31)
            else:
                year, month = _month_after(period, 1)
                period = date(year, month, monthrange(year, month)[1])
        return tuple(dues)

    def post_due(self, asset_id, through):
        with self.finance.db.connection.atomic():
            return self._post_schedule(self.snapshot(asset_id), through)

    def _closing_snapshot(self, asset_id, day):
        snapshot = self._lifecycle_snapshot(asset_id, day)
        if self._post_schedule(snapshot, day, closing=True):
            return self.snapshot(asset_id, day)
        return snapshot

    def _post_schedule(self, snapshot, through, *, closing=False):
        # Derived catch-up never rewrites a completed period. If an intervening event
        # has already posted, recognize older scheduled amounts on its effective date.
        dues = self.project_schedule(snapshot, through, closing=closing)
        if not dues:
            return ()
        if snapshot.account_id is None:
            raise ValueError("This activity requires capitalized property.")
        latest = latest_financial_date(snapshot)
        if latest > through:
            raise ValueError("Post through the latest asset activity to recognize earlier depreciation.")
        grouped = {}
        for day, amount in dues:
            effective = max(day, latest)
            grouped[effective] = grouped.get(effective, 0) + amount
        # Every effective date follows the existing financial history, so the only
        # book value change between scheduled postings is the depreciation just recorded.
        event_ids = []
        book_value = snapshot.book_value
        memo = "Scheduled straight-line depreciation"
        for day, amount in grouped.items():
            _amount(amount)
            transaction_id = self._record_reduction(snapshot, day, "depreciation", amount, book_value, memo)
            event_ids.append(self._event(snapshot.asset.id, day, "depreciation", amount, account_id=snapshot.account_id,
                transaction_id=transaction_id, memo=memo))
            book_value -= amount
        return tuple(event_ids)

    def dispose(self, asset_id, day, kind, *, proceeds=0, fees=0, settlement_account_id=None,
        transaction_id=None, memo=""):
        if kind not in DISPOSALS or kind == "trade_in":
            raise ValueError("Choose a disposal method or use the trade-in workflow.")
        _amount(proceeds)
        _amount(fees)
        if (proceeds or fees or transaction_id is not None or settlement_account_id is not None
            ) and kind not in {"sale", "return", "other"}:
            raise ValueError("This disposal method does not take proceeds or fees.")
        if transaction_id is not None and settlement_account_id is not None:
            raise ValueError("Choose a settlement account or an existing deposit.")
        with self.finance.db.connection.atomic():
            snapshot = self._closing_snapshot(asset_id, day)
            account_id = snapshot.account_id
            value = snapshot.book_value
            net = proceeds - fees
            proceeds_id = None
            asset_posting = None
            if transaction_id is not None:
                if net <= 0:
                    raise ValueError("An existing deposit requires positive net proceeds.")
                deposit, _, _ = self._ordinary_link(transaction_id, day, net)
                if deposit.amount != net:
                    raise ValueError("The existing deposit must equal the net proceeds.")
                self._eligible_lifecycle_account(deposit.account_id, CASH_ACCOUNT_TYPES)
                if value and self.finance.balance_on(account_id, day, posted_only=True) < value:
                    raise ValueError("The asset account has insufficient posted book value.")
                if value and self.finance._contains_reconciled_transaction([transaction_id]):
                    self.finance.update_transaction_flags([transaction_id], category=SALE_CATEGORY)
                    asset_posting = self.finance.assets.record(account_id, day, "write_off", value,
                        category=SALE_CATEGORY, payee=snapshot.asset.name, memo=memo)
                elif value and net == value:
                    self.finance.convert_transaction_to_transfer(transaction_id, account_id, day, net, deposit.memo,
                        labels=deposit.labels)
                elif value:
                    self.finance.set_transaction_splits(transaction_id, (
                        TransactionSplit("Transfer", value, account_id),
                        TransactionSplit(SALE_CATEGORY, net - value),
                    ))
                else:
                    self.finance.update_transaction_flags([transaction_id], category=SALE_CATEGORY)
                proceeds_id = transaction_id
            elif account_id is not None and net > 0:
                settlement = self._eligible_lifecycle_account(settlement_account_id, CASH_ACCOUNT_TYPES)
                asset_posting = self.finance.assets.record(account_id, day, "sale", net, carrying_value=value,
                    settlement_account_id=settlement, payee=snapshot.asset.name, memo=memo)
            else:
                if net:
                    settlement = self._eligible_lifecycle_account(settlement_account_id, CASH_ACCOUNT_TYPES)
                    proceeds_id = self.finance.add_transaction(settlement, day, snapshot.asset.name, net,
                        SALE_CATEGORY, memo, labels=())
                    if self.finance.get_transaction(proceeds_id).category.casefold() != SALE_CATEGORY.casefold():
                        raise ValueError("A transaction rule selected a different disposal category.")
                if value:
                    asset_posting = self.finance.assets.record(account_id, day,
                        "owner_draw" if kind == "owner_draw" else "write_off", value,
                        payee=snapshot.asset.name, memo=memo, **(
                            {"category": SALE_CATEGORY} if kind in {"sale", "return", "other"} else {}
                        ))
            if asset_posting is not None and proceeds_id is not None:
                self._event(asset_id, day, "settlement", 0, account_id=account_id, transaction_id=proceeds_id,
                    memo="Disposal settlement")
            event_id = self._event(asset_id, day, kind, value, account_id=account_id,
                transaction_id=asset_posting if asset_posting is not None else proceeds_id,
                proceeds=proceeds, fees=fees, memo=memo)
            if account_id is not None and transaction_id is not None:
                self.finance.assets.check_book_values([account_id])
            return event_id

    def trade_in(self, asset_id, day, allowance, replacement_name, replacement_amount, *,
        account_id, funding=(), memo="", **metadata):
        """Link disposal and acquisition in one atomic, noncash exchange."""
        _amount(allowance)
        _amount(replacement_amount)
        if not 0 < allowance <= replacement_amount:
            raise ValueError("Enter a positive allowance within the replacement price.")
        if metadata.get("transaction_id") is not None:
            raise ValueError("Use trade-in funding allocations for the replacement's remaining cost.")
        with self.finance.db.connection.atomic():
            old = self._closing_snapshot(asset_id, day)
            destination = self._eligible_lifecycle_account(account_id, (TANGIBLE_ASSET,))
            removal_id = None
            if old.book_value:
                removal_id = self.finance.assets.record(old.account_id, day, "write_off", old.book_value,
                    category=SALE_CATEGORY, payee=old.asset.name, memo=memo)
            # The trade allowance is recognized directly in the replacement asset.
            # There is no fictional bank deposit or cash purchase for the allowance.
            allowance_id = self.finance.add_transaction(destination, day, replacement_name, allowance,
                SALE_CATEGORY, memo, labels=())
            if self.finance.get_transaction(allowance_id).category.casefold() != SALE_CATEGORY.casefold():
                raise ValueError("A transaction rule selected a different trade-in category.")
            replacement_id = self.acquire(replacement_name, day, "purchase", replacement_amount,
                account_id=destination, funding=funding, _trade_in_transaction_id=allowance_id, **metadata)
            self._event(asset_id, day, "trade_in", old.book_value, account_id=old.account_id,
                transaction_id=removal_id or allowance_id, proceeds=allowance,
                memo=f"Replacement property #{replacement_id}" + (f" · {memo}" if memo else ""))
            self._event(replacement_id, day, "note", 0, account_id=destination, transaction_id=removal_id,
                memo=f"Trade-in property #{asset_id}")
            return replacement_id
