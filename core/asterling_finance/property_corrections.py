"""Explicit corrections to the last recorded event on tracked property."""

from __future__ import annotations

from .models import Transaction
from .property_models import DISPOSALS, AssetSnapshot, Event


class CorrectionMixin:
    def unregister(self, asset_id: int, event_id: int, *, delete_postings: bool = False) -> None:
        """Remove a registration and, on request, its dedicated ledger postings."""
        connection = self.finance.db.connection
        with connection.atomic():
            snapshot = self.snapshot(asset_id)
            events = snapshot.events
            transactions = self.check_registration_removal(snapshot, event_id)
            postings = self.registration_postings(snapshot) if delete_postings else ()
            if delete_postings and not postings:
                raise ValueError("These ledger entries can’t be removed with the asset. Remove the registration first.")

            details = f"Removed registration for {snapshot.asset.name!r}. " + "; ".join(
                f"{event.kind} #{event.id}: {event.amount} cents, account {event.account_id}, "
                f"transaction {event.transaction_id}, split {event.split_index}"
                for event in events
            )
            connection.execute("DELETE FROM asset_events WHERE asset_id = ?", (asset_id,))
            connection.execute("DELETE FROM tracked_assets WHERE id = ?", (asset_id,))
            if postings:
                self.finance.delete_transactions(postings)

            ledger_details = f"deleted: {list(postings)}" if postings else f"retained: {transactions}"
            connection.execute(
                """INSERT INTO accounting_change_history (action, entity, entity_id, accounting_date, details)
                   VALUES ('CORRECT', 'tracked_asset', ?, ?, ?)""",
                (str(asset_id), events[0].day.isoformat(), f"{details}. Ledger entries {ledger_details}"),
            )

    def check_registration_removal(self, snapshot: AssetSnapshot, event_id: int) -> list[int]:
        """Check whether the registration can be removed and return its posting references."""
        events = snapshot.events
        if events[-1].id != event_id or not self._is_registration(events):
            raise ValueError("Correct subsequent activity before removing an acquisition allocation.")
        if self._is_locked(events[0]):
            raise ValueError("Reopen the locked accounting period before removing this allocation.")

        transactions = [event.transaction_id for event in events if event.transaction_id is not None]
        if transactions and self.finance._contains_reconciled_transaction(transactions, include_transfers=True):
            raise ValueError("Undo the account reconciliation before removing this allocation.")

        return transactions

    def registration_postings(self, snapshot: AssetSnapshot) -> tuple[int, ...]:
        """Return acquisition postings that can be removed together without deleting another allocation."""
        if not self._is_registration(snapshot.events) or snapshot.asset.method in {"opening", "existing"}:
            return ()

        transactions = set()
        for event in snapshot.events:
            identity = event.transaction_id
            if identity is None:
                continue

            posting = self.finance.get_transaction(identity)
            if event.split_index is None:
                if abs(posting.amount) != event.amount or posting.split_categories:
                    return ()
            elif not self._is_owner_paid_expense(snapshot, event, posting):
                return ()

            if self._has_other_allocations(identity, event.id):
                return ()

            transactions.add(identity)
            if posting.transfer_group is not None:
                peers = self.finance.db.connection.execute(
                    """SELECT id, account_id, amount, transaction_state, EXISTS (
                           SELECT 1 FROM accounting_periods p
                           WHERE p.status = 'locked' AND transaction_date <= p.end_date
                       ) AS locked FROM transactions WHERE transfer_group = ? AND id != ? LIMIT 2""",
                    (posting.transfer_group, identity),
                ).fetchall()
                if len(peers) != 1:
                    return ()

                peer, = peers
                if (peer["account_id"] == posting.account_id or peer["amount"] != -posting.amount
                    or peer["transaction_state"] != "posted" or peer["locked"]):
                    return ()

                transactions.add(peer["id"])

        if self.finance.has_split_counterparts(transactions) or self.finance.protected_posting_kinds(transactions):
            return ()

        return tuple(sorted(transactions))

    def _is_owner_paid_expense(self, snapshot: AssetSnapshot, event: Event, posting: Transaction) -> bool:
        if (snapshot.asset.method != "owner_paid" or snapshot.asset.treatment != "expensed"
            or event.split_index != 0 or posting.amount != 0
            or self.finance.get_account(posting.account_id).business_role != "owner_reimbursements"):
            return False

        splits = self.finance.transaction_splits(posting.id)
        if len(splits) != 2 or any(split.account_id is not None for split in splits):
            return False

        expense, funding = splits
        return (expense.amount == -event.amount and funding.amount == event.amount
            and any(name == funding.category and role == "owner_equity"
                for _, name, role in self.finance.business.category_roles()))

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
