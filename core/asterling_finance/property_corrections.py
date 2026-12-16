"""Explicit corrections to the last recorded event on tracked property."""

from __future__ import annotations

from .property_models import DISPOSALS, AssetSnapshot, Event


class CorrectionMixin:
    def unregister(self, asset_id: int, event_id: int) -> None:
        """Undo a mistaken acquisition allocation, leaving all ledger entries intact."""
        connection = self.finance.db.connection
        with connection.atomic():
            snapshot = self.snapshot(asset_id)
            events = snapshot.events
            if events[-1].id != event_id or not self._is_registration(events):
                raise ValueError("Correct subsequent activity before removing an acquisition allocation.")
            if self._is_locked(events[0]):
                raise ValueError("Reopen the locked accounting period before removing this allocation.")
            transactions = [e.transaction_id for e in events if e.transaction_id is not None]
            if transactions and self.finance._contains_reconciled_transaction(transactions, include_transfers=True):
                raise ValueError("Undo the account reconciliation before removing this allocation.")
            details = f"Removed registration for {snapshot.asset.name!r}. " + "; ".join(
                f"{event.kind} #{event.id}: {event.amount} cents, account {event.account_id}, "
                f"transaction {event.transaction_id}, split {event.split_index}"
                for event in events
            )
            connection.execute("DELETE FROM asset_events WHERE asset_id = ?", (asset_id,))
            connection.execute("DELETE FROM tracked_assets WHERE id = ?", (asset_id,))
            connection.execute(
                """INSERT INTO accounting_change_history (action, entity, entity_id, accounting_date, details)
                   VALUES ('CORRECT', 'tracked_asset', ?, ?, ?)""",
                (str(asset_id), events[0].day.isoformat(), f"{details}. Ledger entries retained: {transactions}"),
            )

    def correct_last_event(self, asset_id: int, event_id: int, *, delete_transaction: bool = False) -> int | None:
        """Remove the selected latest event and return its former transaction ID, if any."""
        connection = self.finance.db.connection
        with connection.atomic():
            events = self.snapshot(asset_id).events
            event = events[-1]
            if event.id != event_id:
                raise ValueError("Only the latest event can be corrected. Review later events first.")
            error = self._correction_error(events)
            if error:
                raise ValueError(error)
            if event.kind != "note" and self._is_locked(event):
                raise ValueError("Reopen the locked accounting period before correcting this event.")

            transaction_id = event.transaction_id
            if transaction_id is not None:
                if self.finance._contains_reconciled_transaction([transaction_id], include_transfers=True):
                    raise ValueError("Undo the account reconciliation before correcting this event.")
                if self.requires_posting_removal(event) and not delete_transaction:
                    raise ValueError("Delete the linked ledger posting together with this event to keep book values consistent.")
                if delete_transaction and event.split_index is not None:
                    raise ValueError("Remove the asset allocation before editing this transaction's splits.")
                if delete_transaction and self._has_other_allocations(transaction_id, event_id):
                    raise ValueError("Another property event uses this transaction. Remove only this event's allocation.")

            connection.execute("DELETE FROM asset_events WHERE id = ?", (event_id,))
            if delete_transaction and transaction_id is not None:
                self.finance.delete_transaction(transaction_id)
            details = f"{event.kind} removed from property {asset_id} for {event.amount} cents"
            if event.account_id is not None:
                details += f", asset account {event.account_id}"
            if event.memo:
                details += f", memo {event.memo!r}"
            if event.proceeds is not None:
                details += f", with {event.proceeds} cents in proceeds and {event.fees} cents in fees"
            if event.split_index is not None:
                details += f", split {event.split_index + 1}"
            if transaction_id is not None:
                disposition = "deleted" if delete_transaction else "retained"
                details += f". Transaction {transaction_id} {disposition}."
            connection.execute(
                """INSERT INTO accounting_change_history
                   (action, entity, entity_id, accounting_date, details)
                   VALUES ('CORRECT', 'asset_event', ?, ?, ?)""",
                (str(event_id), event.day.isoformat(), details),
            )
        return transaction_id

    def correction_action(self, snapshot: AssetSnapshot) -> str | None:
        """Return the available correction for this event history, before ledger checks."""
        events = snapshot.events
        if self._is_registration(events):
            return "unregister"
        event = events[-1]
        if self._correction_error(events) or (event.split_index is not None and self.requires_posting_removal(event)):
            return None
        return "correct"

    @staticmethod
    def _is_registration(events: tuple[Event, ...]) -> bool:
        return all(
            event.kind == "acquisition" or (event.kind == "depreciation" and event.transaction_id is None)
            for event in events
        )

    def _correction_error(self, events: tuple[Event, ...]) -> str | None:
        event = events[-1]
        if event.kind in {"acquisition", "trade_in", "trade_allowance"}:
            return "An acquisition or a trade-in needs a correction that preserves its related records."
        if event.kind == "depreciation" and event.transaction_id is None:
            return "Opening accumulated depreciation is part of the acquisition allocation."
        if event.kind == "note" and self._is_trade_in_note(event):
            return "Correct the trade-in and replacement property together."
        if event.kind == "settlement":
            return "This settlement requires a combined disposal correction."
        if event.kind in DISPOSALS and len(events) > 1:
            previous = events[-2]
            if previous.day == event.day and previous.kind == "settlement":
                return "This disposal has multiple postings that require a combined correction."
        return None

    def _is_locked(self, event: Event) -> bool:
        return self.finance.db.connection.execute(
            "SELECT 1 FROM accounting_periods WHERE status = 'locked' AND ? <= end_date LIMIT 1",
            (event.day.isoformat(),),
        ).fetchone() is not None

    @staticmethod
    def requires_posting_removal(event: Event) -> bool:
        return event.transaction_id is not None and (
            event.kind in {"depreciation", "impairment", "transfer", *DISPOSALS}
            or (event.kind == "refund" and event.account_id is not None)
        )

    def _is_trade_in_note(self, event: Event) -> bool:
        prefix = "Trade-in property #"
        if not event.memo.startswith(prefix):
            return False
        replacement = f"Replacement property #{event.asset_id}"
        return self.finance.db.connection.execute(
            """SELECT 1 FROM asset_events
               WHERE CAST(asset_id AS TEXT) = ? AND kind = 'trade_in' AND day = ?
                 AND (memo = ? OR substr(memo, 1, length(?)) = ?)""",
            (event.memo.removeprefix(prefix), event.day.isoformat(),
                replacement, replacement + " · ", replacement + " · "),
        ).fetchone() is not None

    def _has_other_allocations(self, transaction_id: int, event_id: int) -> bool:
        family_ids = self.finance._split_family_ids([transaction_id])
        placeholders = ",".join("?" for _ in family_ids)
        return self.finance.db.connection.execute(
            f"""WITH family AS (SELECT id, transfer_group FROM transactions WHERE id IN ({placeholders}))
                SELECT 1 FROM asset_events e JOIN transactions t ON t.id = e.transaction_id
                WHERE e.id != ? AND (t.id IN (SELECT id FROM family)
                    OR t.transfer_group IN (SELECT transfer_group FROM family)) LIMIT 1""",
            (*family_ids, event_id),
        ).fetchone() is not None
