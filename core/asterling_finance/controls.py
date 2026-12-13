"""Accounting period locks and their durable change history."""

from __future__ import annotations

import sqlite3
from datetime import date

LOCK_MESSAGE = "accounting period is locked"
ROW_OPERATIONS = (("i", "INSERT", "NEW"), ("u", "UPDATE", "NEW"), ("d", "DELETE", "OLD"))


def install_controls(connection: sqlite3.Connection) -> None:
    """Install controls tables and guards; safe to call repeatedly during schema upgrades."""
    connection.execute(
        """CREATE TABLE IF NOT EXISTS accounting_periods (
        id INTEGER PRIMARY KEY,
        start_date TEXT NOT NULL,
        end_date TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('locked', 'reopened')),
        reason TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        reopened_at TEXT,
        reopen_reason TEXT,
        CHECK(start_date <= end_date)
    )"""
    )
    connection.execute(
        """CREATE TABLE IF NOT EXISTS accounting_change_history (
        id INTEGER PRIMARY KEY,
        changed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        action TEXT NOT NULL,
        entity TEXT NOT NULL,
        entity_id TEXT NOT NULL,
        accounting_date TEXT,
        details TEXT NOT NULL DEFAULT ''
    )"""
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS ix_accounting_periods_dates "
        "ON accounting_periods(start_date, end_date, status)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS ix_accounting_history_date "
        "ON accounting_change_history(id DESC)"
    )
    connection.execute(
        """CREATE TRIGGER IF NOT EXISTS accounting_period_no_overlap
        BEFORE INSERT ON accounting_periods WHEN NEW.status = 'locked' AND EXISTS (
            SELECT 1 FROM accounting_periods p WHERE p.status = 'locked'
            AND NEW.start_date <= p.end_date AND NEW.end_date >= p.start_date)
        BEGIN SELECT RAISE(ABORT, 'accounting period overlaps an existing lock'); END"""
    )

    _install_transactions(connection)
    _install_splits(connection)
    _install_accounts(connection)
    _install_categories(connection)
    # Linked accounting records use the owning transaction's date.
    _install_linked_guards(connection, "asset_transactions", "transaction_id", "asset_activity")
    _install_linked_guards(connection, "equity_sources", "transaction_id", "equity_source")
    _install_linked_guards(connection, "equity_transfers", None, "equity_transfer", date_column="transaction_date")


def _install_transactions(connection: sqlite3.Connection) -> None:
    # Main ledger rows. Metadata edits (review flags, memo, clearance) are excluded.
    accounting_fields = (
        "account_id",
        "transaction_date",
        "amount",
        "category_id",
        "payee_id",
        "transaction_state",
        "transfer_group",
    )
    changed = " OR ".join(f"NEW.{name} IS NOT OLD.{name}" for name in accounting_fields)
    for suffix, event, row in ROW_OPERATIONS:
        when = f"{row}.transaction_date"
        condition = changed if event == "UPDATE" else "1"
        guard = _locked(when, "OLD.transaction_date") if event == "UPDATE" else None
        _trigger(
            connection,
            f"transactions_b{suffix}_guard",
            f"BEFORE {event} ON transactions",
            when,
            condition=condition,
            guard_expr=guard,
        )
        _trigger(
            connection,
            f"transactions_a{suffix}_audit",
            f"AFTER {event} ON transactions",
            when,
            action=event,
            entity="transaction",
            ident=f"{row}.id",
            condition=condition,
            details=_details(event, accounting_fields),
        )
    connection.execute("""CREATE TRIGGER IF NOT EXISTS transactions_transfer_guard
        BEFORE UPDATE OF transfer_group ON transactions WHEN NEW.transfer_group IS NOT OLD.transfer_group
        AND (EXISTS (SELECT 1 FROM accounting_periods p WHERE p.status='locked' AND OLD.transaction_date <= p.end_date)
          OR EXISTS (SELECT 1 FROM transactions peer JOIN accounting_periods p ON p.status='locked'
             AND peer.transaction_date <= p.end_date
             WHERE peer.transfer_group IN (OLD.transfer_group, NEW.transfer_group)))
        BEGIN SELECT RAISE(ABORT, 'accounting period is locked'); END""")


def _install_splits(connection: sqlite3.Connection) -> None:
    # Splits inherit their accounting date from the parent transaction.
    for op, event, row in ROW_OPERATIONS:
        when = f"(SELECT transaction_date FROM transactions WHERE id = {row}.transaction_id)"
        guard = (
            _locked(
                when,
                "(SELECT transaction_date FROM transactions "
                "WHERE id = OLD.transaction_id)",
            )
            if event == "UPDATE"
            else None
        )
        _trigger(
            connection,
            f"splits_{op}_guard",
            f"BEFORE {event} ON transaction_splits",
            when,
            guard_expr=guard,
        )
        _trigger(
            connection,
            f"splits_{op}_audit",
            f"AFTER {event} ON transaction_splits",
            when,
            action=event,
            entity="transaction_split",
            ident=f"{row}.transaction_id || ':' || {row}.position",
            details=_details(event, ("amount", "category_id", "equity_account_id")),
        )


def _install_accounts(connection: sqlite3.Connection) -> None:
    # An opening balance changes reported balances from its effective date onward.
    if "opening_date" in {row[1] for row in connection.execute("PRAGMA table_info(accounts)")}:
        connection.execute("""CREATE TRIGGER IF NOT EXISTS opening_balance_insert_guard
            BEFORE INSERT ON accounts WHEN NEW.opening_balance != 0 AND EXISTS (
              SELECT 1 FROM accounting_periods p WHERE p.status='locked'
                AND (NEW.opening_date IS NULL OR NEW.opening_date <= p.end_date))
            BEGIN SELECT RAISE(ABORT, 'accounting period is locked'); END""")
        connection.execute("""CREATE TRIGGER IF NOT EXISTS opening_balance_delete_guard
            BEFORE DELETE ON accounts WHEN OLD.opening_balance != 0 AND EXISTS (
                SELECT 1 FROM accounting_periods p WHERE p.status='locked'
                AND (OLD.opening_date IS NULL OR OLD.opening_date <= p.end_date))
            BEGIN SELECT RAISE(ABORT, 'accounting period is locked'); END""")
        connection.execute("""CREATE TRIGGER IF NOT EXISTS opening_balance_delete_audit
            AFTER DELETE ON accounts WHEN OLD.opening_balance != 0 AND EXISTS (SELECT 1 FROM business_settings WHERE id=1)
            BEGIN INSERT INTO accounting_change_history(action,entity,entity_id,accounting_date,details)
              VALUES('DELETE','account_opening',CAST(OLD.id AS TEXT),OLD.opening_date,CAST(OLD.opening_balance AS TEXT)); END""")
        connection.execute("""CREATE TRIGGER IF NOT EXISTS opening_balance_insert_audit
            AFTER INSERT ON accounts WHEN NEW.opening_balance != 0 AND EXISTS (SELECT 1 FROM business_settings WHERE id=1)
            BEGIN INSERT INTO accounting_change_history(action,entity,entity_id,accounting_date,details)
              VALUES('INSERT','account_opening',CAST(NEW.id AS TEXT),NEW.opening_date,CAST(NEW.opening_balance AS TEXT)); END""")
        connection.execute("""CREATE TRIGGER IF NOT EXISTS opening_balance_guard
            BEFORE UPDATE OF opening_balance, opening_date ON accounts WHEN (NEW.opening_balance != OLD.opening_balance OR NEW.opening_date IS NOT OLD.opening_date)
            AND EXISTS (SELECT 1 FROM accounting_periods p WHERE p.status='locked'
              AND ((OLD.opening_balance != 0 AND (OLD.opening_date IS NULL OR OLD.opening_date <= p.end_date))
                OR (NEW.opening_balance != 0 AND (NEW.opening_date IS NULL OR NEW.opening_date <= p.end_date))))
            BEGIN SELECT RAISE(ABORT, 'accounting period is locked'); END""")
        connection.execute("""CREATE TRIGGER IF NOT EXISTS opening_balance_audit
            AFTER UPDATE OF opening_balance, opening_date ON accounts WHEN (NEW.opening_balance != OLD.opening_balance OR NEW.opening_date IS NOT OLD.opening_date)
            AND EXISTS (SELECT 1 FROM business_settings WHERE id=1)
            BEGIN INSERT INTO accounting_change_history(action, entity, entity_id, accounting_date, details)
              VALUES ('UPDATE','account_opening',CAST(NEW.id AS TEXT),NEW.opening_date,OLD.opening_balance || ' -> ' || NEW.opening_balance || '; ' || COALESCE(OLD.opening_date,'') || ' -> ' || COALESCE(NEW.opening_date,'')); END""")
        connection.execute("""CREATE TRIGGER IF NOT EXISTS account_type_guard
            BEFORE UPDATE OF account_type ON accounts WHEN NEW.account_type != OLD.account_type AND EXISTS (
              SELECT 1 FROM transactions t JOIN accounting_periods p ON p.status='locked'
                AND t.transaction_date <= p.end_date WHERE t.account_id=OLD.id)
              OR (NEW.account_type != OLD.account_type AND OLD.opening_balance != 0 AND EXISTS (SELECT 1 FROM accounting_periods p
                WHERE p.status='locked' AND (OLD.opening_date IS NULL OR OLD.opening_date <= p.end_date)))
            BEGIN SELECT RAISE(ABORT, 'accounting period is locked'); END""")
        connection.execute("""CREATE TRIGGER IF NOT EXISTS account_type_audit
            AFTER UPDATE OF account_type ON accounts WHEN NEW.account_type != OLD.account_type AND EXISTS (SELECT 1 FROM business_settings WHERE id=1)
            BEGIN INSERT INTO accounting_change_history(action,entity,entity_id,details) VALUES('UPDATE','account_type',CAST(NEW.id AS TEXT),OLD.account_type || ' -> ' || NEW.account_type); END""")


def _install_categories(connection: sqlite3.Connection) -> None:
    # Role changes can change historical report classification without editing transactions.
    connection.execute("""CREATE TRIGGER IF NOT EXISTS category_role_guard
        BEFORE UPDATE OF business_role ON categories WHEN NEW.business_role IS NOT OLD.business_role
        AND EXISTS (SELECT 1 FROM transactions t JOIN accounting_periods p
          ON p.status='locked' AND t.transaction_date <= p.end_date
          WHERE (t.category_id=OLD.id OR EXISTS (SELECT 1 FROM transaction_splits s WHERE s.transaction_id=t.id AND s.category_id=OLD.id))
            AND t.transaction_state != 'voided')
        BEGIN SELECT RAISE(ABORT, 'accounting period is locked'); END""")
    connection.execute("""CREATE TRIGGER IF NOT EXISTS category_role_audit
        AFTER UPDATE OF business_role ON categories WHEN NEW.business_role IS NOT OLD.business_role
        BEGIN INSERT INTO accounting_change_history(action, entity, entity_id, details)
          SELECT 'UPDATE','category_role',CAST(NEW.id AS TEXT),COALESCE(OLD.business_role,'') || ' -> ' || COALESCE(NEW.business_role,'')
          WHERE EXISTS (SELECT 1 FROM business_settings WHERE id=1); END""")

    # Optional newer classification roles.
    if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='category_roles_extra'").fetchone():
        for op, event, row in ROW_OPERATIONS:
            connection.execute(f"""CREATE TRIGGER IF NOT EXISTS category_roles_extra_{op}_guard
                BEFORE {event} ON category_roles_extra WHEN EXISTS (
                  SELECT 1 FROM transactions t JOIN accounting_periods p ON p.status='locked'
                   AND t.transaction_date <= p.end_date
                  WHERE (t.category_id={row}.category_id OR EXISTS (SELECT 1 FROM transaction_splits s WHERE s.transaction_id=t.id AND s.category_id={row}.category_id))
                    AND t.transaction_state != 'voided')
                BEGIN SELECT RAISE(ABORT, 'accounting period is locked'); END""")
            if event == "UPDATE":
                role_detail = "OLD.role || ' -> ' || NEW.role"
            elif event == "INSERT":
                role_detail = "NEW.role"
            else:
                role_detail = "OLD.role"
            connection.execute(f"""CREATE TRIGGER IF NOT EXISTS category_roles_extra_{op}_audit
                AFTER {event} ON category_roles_extra BEGIN INSERT INTO accounting_change_history(action,entity,entity_id,details)
                SELECT '{event}','category_role_extra',CAST({row}.category_id AS TEXT),CAST({role_detail} AS TEXT)
                WHERE EXISTS (SELECT 1 FROM business_settings WHERE id=1); END""")


def _locked(*dates):
    return " OR ".join(
        "EXISTS (SELECT 1 FROM accounting_periods p "
        f"WHERE p.status='locked' AND {value} <= p.end_date)"
        for value in dates
    )


def _details(event, columns):
    # Column names are fixed by the installer. Values stay inside SQLite.
    result = []
    for column in columns:
        row = "OLD" if event == "DELETE" else "NEW"
        value = f"COALESCE({row}.{column}, '')"
        if event == "UPDATE":
            value = f"COALESCE(OLD.{column}, '') || ' -> ' || {value}"
        result.append(f"'{column}=' || {value}")
    return " || '; ' || ".join(result)


def _trigger(
    connection,
    name,
    timing,
    date_expr,
    *,
    condition="1",
    guard_expr=None,
    action=None,
    entity=None,
    ident=None,
    details="''",
):
    guard = timing.startswith("BEFORE") and action is None
    if guard:
        check = guard_expr or _locked(date_expr)
        sql = f"""CREATE TRIGGER IF NOT EXISTS {name} {timing}
            WHEN ({condition}) AND ({check})
            BEGIN SELECT RAISE(ABORT, '{LOCK_MESSAGE}'); END"""
    else:
        sql = f"""CREATE TRIGGER IF NOT EXISTS {name} {timing}
            WHEN ({condition})
              AND EXISTS (SELECT 1 FROM business_settings WHERE id=1)
            BEGIN
              INSERT INTO accounting_change_history(
                  action, entity, entity_id, accounting_date, details
              ) VALUES (
                  '{action}', '{entity}', CAST({ident} AS TEXT), {date_expr},
                  COALESCE(CAST({details} AS TEXT), '')
              );
            END"""
    connection.execute(sql)


def _install_linked_guards(connection, table, key, entity, *, date_column=None):
    if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
        return
    key = key or "id"
    columns = {
        "asset_transactions": ("activity", "original_cost", "tax_basis", "fair_market_value"),
        "equity_sources": ("equity_account_id",),
        "equity_transfers": ("source_id", "destination_id", "amount", "memo"),
    }[table]
    for op, event, row in ROW_OPERATIONS:
        when = f"{row}.{date_column}" if date_column else f"(SELECT transaction_date FROM transactions WHERE id={row}.{key})"
        guard = None
        if event == "UPDATE":
            old_when = f"OLD.{date_column}" if date_column else f"(SELECT transaction_date FROM transactions WHERE id=OLD.{key})"
            guard = _locked(old_when, when)
        _trigger(
            connection,
            f"{table}_{op}_guard",
            f"BEFORE {event} ON {table}",
            when,
            guard_expr=guard,
        )
        _trigger(
            connection,
            f"{table}_{op}_audit",
            f"AFTER {event} ON {table}",
            when,
            action=event,
            entity=entity,
            ident=f"{row}.{key}",
            details=_details(event, columns),
        )


def lock_period(connection: sqlite3.Connection, start_date: date | str, end_date: date | str, reason: str, *, actor: str = "") -> int:
    start, end = _date_text(start_date), _date_text(end_date)
    reason = _reason(reason)
    if end < start:
        raise ValueError("Choose an end date on or after the start date.")
    try:
        cursor = connection.execute("INSERT INTO accounting_periods(start_date,end_date,status,reason) VALUES(?,?,'locked',?)", (start, end, reason))
    except sqlite3.IntegrityError as exc:
        if "overlaps" in str(exc):
            raise ValueError("This date range overlaps an existing locked period.") from exc
        raise
    period_id = cursor.lastrowid
    connection.execute("INSERT INTO accounting_change_history(action,entity,entity_id,accounting_date,details) VALUES('LOCK','period',?,?,?)",
        (str(period_id), end, f"{start} through {end}: {reason}" + (f" (by {actor})" if actor else "")))
    return period_id


def reopen_period(connection: sqlite3.Connection, period_id: int, reason: str, *, actor: str = "") -> None:
    reason = _reason(reason)
    cursor = connection.execute("UPDATE accounting_periods SET status='reopened', reopened_at=CURRENT_TIMESTAMP, reopen_reason=? WHERE id=? AND status='locked'", (reason, int(period_id)))
    if not cursor.rowcount:
        raise ValueError("Choose an existing locked accounting period.")
    connection.execute("INSERT INTO accounting_change_history(action,entity,entity_id,accounting_date,details) SELECT 'REOPEN','period',CAST(id AS TEXT),end_date,? FROM accounting_periods WHERE id=?",
        (reason + (f" (by {actor})" if actor else ""), int(period_id)))


def periods(connection: sqlite3.Connection):
    return connection.execute("SELECT * FROM accounting_periods ORDER BY start_date DESC,id DESC").fetchall()


def period_history(connection: sqlite3.Connection, *, limit: int = 500):
    return connection.execute("SELECT * FROM accounting_change_history ORDER BY id DESC LIMIT ?", (max(1, min(int(limit), 5000)),)).fetchall()


def _date_text(value):
    try:
        return date.fromisoformat(value).isoformat() if isinstance(value, str) else value.isoformat()
    except (TypeError, ValueError, AttributeError) as exc:
        raise ValueError("Enter a valid accounting date.") from exc


def _reason(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Enter a reason for this accounting period change.")
    return value.strip()
