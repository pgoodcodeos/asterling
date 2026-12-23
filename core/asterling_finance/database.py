from __future__ import annotations

import os
import re
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable

DEFAULT_DATA_DIR = Path.home() / ".asterling"
DEFAULT_DATABASE = DEFAULT_DATA_DIR / "finance.db"
CURRENT_SCHEMA_VERSION = 5
OLDEST_SCHEMA_VERSION = 1
SQLITE_BATCH_SIZE = 500
SQLITE_INTEGER_MAX = (1 << 63) - 1
REQUIRED_TABLES = frozenset(
    {"accounts", "categories", "payees", "import_batches", "import_sources", "transactions", "transaction_external_ids",
        "imported_transactions", "reconciliations", "reconciliation_transactions", "transaction_rules", "attachments",
        "duplicate_ignores", "transfer_account_mappings", "ignored_transfer_identifiers", "labels",
        "transaction_labels", "payee_default_labels", "transaction_rule_labels", "payee_match_decisions",
        "transaction_splits", "business_settings", "import_opening_balances"}
)


PERIOD_GUARDS = {
    "transactions_transfer_guard", "category_role_guard", "account_type_guard", "opening_balance_guard",
    "opening_balance_insert_guard", "opening_balance_delete_guard",
    *(f"transactions_b{event}_guard" for event in "iud"),
    *(f"{table}_{event}_guard" for event in "iud" for table in
        ("splits", "asset_transactions", "equity_sources", "equity_transfers", "category_roles_extra")),
}


PROPERTY_GUARDS_V3 = {
    "property_posting_update", "property_posting_delete", "property_account_update",
    "property_split_insert", "property_split_update", "property_split_delete",
}
PROPERTY_GUARDS = PROPERTY_GUARDS_V3 | {
    "property_posting_insert", "property_split_link_insert", "property_split_link_update",
    "property_split_link_delete", "property_event_locked_insert", "property_event_locked_update",
    "property_event_locked_delete",
}


def id_batches(ids: Iterable[int]) -> Iterable[list[int]]:
    """Yield sorted, unique IDs in batches for SQLite queries."""
    ordered = sorted(set(ids))
    for start in range(0, len(ordered), SQLITE_BATCH_SIZE):
        yield ordered[start:start + SQLITE_BATCH_SIZE]


class DatabaseVersionError(sqlite3.DatabaseError):
    """Raised when a database does not use the supported schema."""


@dataclass(frozen=True)
class DatabaseRepairReport:
    backup_path: Path | None
    integrity_errors: tuple[str, ...]
    foreign_key_issues: int
    invalid_transfer_entries_unlinked: int
    transfer_categories_fixed: int
    reconciliation_statuses_fixed: int
    account_types_fixed: int
    account_count: int
    transaction_count: int

    @property
    def repaired_count(self) -> int:
        return (
            self.invalid_transfer_entries_unlinked
            + self.transfer_categories_fixed
            + self.reconciliation_statuses_fixed
            + self.account_types_fixed
        )

    @property
    def needs_manual_attention(self) -> bool:
        return bool(self.integrity_errors or self.foreign_key_issues)


class FinanceConnection(sqlite3.Connection):
    """Use savepoints so nested service calls leave the workflow in control of the commit."""

    _atomic_depth = 0

    def __enter__(self):
        if not self._atomic_depth:
            return super().__enter__()

        depth = self._atomic_depth + 1
        self.execute(f"SAVEPOINT finance_{depth}")
        self._atomic_depth = depth
        return self

    def __exit__(self, exc_type, exc, traceback):
        if not self._atomic_depth:
            return super().__exit__(exc_type, exc, traceback)

        name = f"finance_{self._atomic_depth}"
        try:
            if exc_type is not None:
                self.execute(f"ROLLBACK TO {name}")

            self.execute(f"RELEASE {name}")
        finally:
            self._atomic_depth -= 1

        return False

    @contextmanager
    def atomic(self):
        if self._atomic_depth:
            with self:
                yield

            return

        self.execute("BEGIN IMMEDIATE")
        self._atomic_depth = 1
        try:
            yield
            self.commit()
        except BaseException:
            self.rollback()
            raise
        finally:
            self._atomic_depth = 0

    @contextmanager
    def read_snapshot(self):
        if self.in_transaction:
            yield
            return

        self.execute("BEGIN")
        try:
            yield
        finally:
            self.rollback()


class Database:
    """Owns the SQLite connection and schema lifecycle."""

    def __init__(self, path: str | Path = DEFAULT_DATABASE, *, initialize: bool = True):
        self.path = Path(path).expanduser().resolve()
        parent_existed = self.path.parent.exists()
        if initialize:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if not self.path.exists():
                self.path.touch(mode=0o600)

        initialize_schema = initialize and not self.path.stat().st_size
        initialized_here = False
        self.connection = sqlite3.connect(f"{self.path.as_uri()}?mode=rw", uri=True, factory=FinanceConnection)
        self.connection.row_factory = sqlite3.Row
        try:
            self.connection.execute("PRAGMA foreign_keys = ON")
            if initialize_schema and self.schema_version == 0:
                try:
                    self.connection.executescript(Path(__file__).with_name("schema.sql").read_text("utf-8"))
                    initialized_here = True
                except sqlite3.OperationalError:
                    self.connection.rollback()

                    # Another process may have initialized the same new file first.
                    if not OLDEST_SCHEMA_VERSION <= self.schema_version <= CURRENT_SCHEMA_VERSION:
                        raise

            self._upgrade_schema(preserve_legacy=not initialized_here)
            if not parent_existed or self.path.parent == DEFAULT_DATA_DIR.expanduser().resolve():
                _restrict_permissions(self.path.parent, 0o700)

            _restrict_permissions(self.path, 0o600)
            self.connection.execute("PRAGMA journal_mode = WAL")
            self._ensure_ledger_totals()
        except Exception:
            self.connection.close()
            raise

    @classmethod
    def validate_existing(cls, path: Path) -> None:
        """Check that a file can be opened as an ASterling database without initializing it."""
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as connection:
            connection.execute("BEGIN")
            cls._validate_schema(connection, allow_older=True)

    def close(self) -> None:
        self.connection.close()
        _restrict_permissions(self.path, 0o600)

    def backup_to(self, destination: str | Path) -> Path:
        # sqlite3_backup waits indefinitely on a write held by its own connection.
        if self.connection.in_transaction:
            raise ValueError("Finish the current database transaction before backing up.")
        target = Path(destination).expanduser().resolve()
        database_files = (self.path, *(Path(f"{self.path}{suffix}") for suffix in ("-wal", "-shm", "-journal")))
        if target in database_files or (
            target.exists() and any(path.exists() and target.samefile(path) for path in database_files)
        ):
            raise ValueError("Choose a different filename for Save As or database backup.")

        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch(mode=0o600, exist_ok=True)
        _restrict_permissions(target, 0o600)

        # Python's backup loop retries SQLITE_BUSY (5) and SQLITE_LOCKED (6)
        # indefinitely, even after SQLite's own busy timeout has elapsed.
        def check_lock(status, remaining, total):
            if status in (5, 6):
                raise sqlite3.OperationalError("Database locked. Close other windows using the file and try again.")

        with closing(sqlite3.connect(target)) as output:
            self.connection.backup(output, progress=check_lock)

        return target

    def create_automatic_backup(self, keep: int = 14) -> Path:
        """Create or refresh today's rotating backup and retain the newest copies."""
        if keep < 1:
            raise ValueError("At least one automatic backup must be retained.")

        directory = self.path.parent / "backups"
        directory.mkdir(parents=True, exist_ok=True)
        _restrict_permissions(directory, 0o700)
        prefix = f"{self.path.name}-"
        destination = directory / f"{prefix}{datetime.now():%Y-%m-%d}.db"
        if destination.is_symlink():
            raise ValueError("The automatic backup destination is a symbolic link.")

        self.backup_to(destination)
        backup_name = re.compile(rf"{re.escape(prefix)}[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}\.db")
        backups = sorted(
            (
                path
                for path in directory.iterdir()
                if path != destination and backup_name.fullmatch(path.name) and not path.is_symlink() and path.is_file()
            ),
            reverse=True,
        )
        for expired in backups[keep - 1 :]:
            expired.unlink(missing_ok=True)

        return destination

    def restore_from(self, source: str | Path) -> Path:
        """Replace this database from a validated backup and return the safety-backup path."""
        source_path = Path(source).expanduser().resolve()
        if source_path == self.path:
            raise ValueError("Choose a backup file other than the active database.")

        if not source_path.is_file():
            raise FileNotFoundError(f"Backup file not found: {source_path}")

        if source_path.samefile(self.path):
            raise ValueError("Choose a backup file other than the active database.")

        with closing(sqlite3.connect(f"{source_path.as_uri()}?mode=ro", uri=True)) as restored:
            restored.execute("BEGIN")
            self._validate_restore_source(restored)

            safety_backup = self._next_restore_backup_path()
            self.backup_to(safety_backup)
            try:
                restored.backup(self.connection)
                self._upgrade_schema()
            except Exception:
                with closing(sqlite3.connect(safety_backup)) as safety:
                    safety.backup(self.connection)

                raise

        return safety_backup

    @staticmethod
    def _split_transfers_ready(connection: sqlite3.Connection) -> bool:
        return (
            connection.execute(
                """SELECT COUNT(*) FROM sqlite_master
               WHERE (type = 'table' AND name = 'split_transfer_links')
                  OR (type = 'trigger' AND name = 'split_transfer_links_delete')"""
            ).fetchone()[0]
            == 2
        )

    @staticmethod
    def _ledger_totals_ready(connection: sqlite3.Connection) -> bool:
        schema_objects = connection.execute(
            """SELECT COUNT(*) FROM sqlite_master
               WHERE (type = 'table' AND name = 'ledger_monthly_totals')
                  OR (type = 'trigger' AND name IN ('ledger_totals_insert', 'ledger_totals_update', 'ledger_totals_delete'))"""
        ).fetchone()[0]
        columns = {row[1] for row in connection.execute("PRAGMA table_info(ledger_monthly_totals)")}
        return schema_objects == 4 and {"ledger_high", "ledger_low", "posted_high", "posted_low"} <= columns

    def _ensure_ledger_totals(self, *, rebuild: bool = False) -> None:
        if rebuild or not self._ledger_totals_ready(self.connection):
            try:
                self.connection.executescript(Path(__file__).with_name("ledger_totals.sql").read_text("utf-8"))
            except sqlite3.Error:
                self.connection.rollback()
                raise

    def diagnose_and_repair(self) -> DatabaseRepairReport:
        """Back up, diagnose, and repair only deterministic consistency problems."""
        integrity = tuple(row[0] for row in self.connection.execute("PRAGMA integrity_check") if row[0] != "ok")
        account_count = int(self.connection.execute("SELECT COUNT(*) FROM accounts").fetchone()[0])
        transaction_count = int(self.connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0])
        if integrity:
            return DatabaseRepairReport(None, integrity,
                len(self.connection.execute("PRAGMA foreign_key_check").fetchall()), 0, 0, 0, 0, account_count,
                transaction_count)

        backup_path = self.create_safety_backup("repair")
        invalid_transfer_ids = [
            row[0]
            for row in self.connection.execute(
                """SELECT t.id FROM transactions t
                   WHERE t.transfer_group IN (
                       SELECT transfer_group FROM transactions
                       WHERE transfer_group IS NOT NULL
                       GROUP BY transfer_group
                       HAVING COUNT(*) != 2 OR SUM(amount) != 0
                           OR COUNT(DISTINCT account_id) != 2
                   )"""
            )
        ]
        with self.connection:
            for start in range(0, len(invalid_transfer_ids), 500):
                chunk = invalid_transfer_ids[start : start + 500]
                placeholders = ",".join("?" for _ in chunk)
                self.connection.execute(
                    f"""UPDATE transactions SET transfer_group = NULL
                        WHERE id IN ({placeholders})""",
                    chunk,
                )

            transfer_categories_fixed = self.connection.execute(
                """UPDATE transactions
                   SET category_id = (
                       SELECT id FROM categories
                       WHERE name = 'Transfer' COLLATE NOCASE
                   )
                   WHERE transfer_group IS NOT NULL
                     AND category_id IS NOT (
                         SELECT id FROM categories
                         WHERE name = 'Transfer' COLLATE NOCASE
                     )"""
            ).rowcount
            reconciled = self.connection.execute(
                """UPDATE transactions SET clearance = 'reconciled'
                   WHERE clearance != 'reconciled'
                     AND EXISTS (
                         SELECT 1 FROM reconciliation_transactions r
                         WHERE r.transaction_id = transactions.id
                     )"""
            ).rowcount
            unreconciled = self.connection.execute(
                """UPDATE transactions SET clearance = 'cleared'
                   WHERE clearance = 'reconciled'
                     AND NOT EXISTS (
                         SELECT 1 FROM reconciliation_transactions r
                         WHERE r.transaction_id = transactions.id
                     )"""
            ).rowcount
            account_types_fixed = self.connection.execute(
                """UPDATE accounts SET account_type = 'Other'
                   WHERE TRIM(account_type) = ''"""
            ).rowcount
            self.connection.execute("PRAGMA optimize")

        self._ensure_ledger_totals(rebuild=True)
        integrity_after = tuple(row[0] for row in self.connection.execute("PRAGMA integrity_check") if row[0] != "ok")
        foreign_key_issues = len(self.connection.execute("PRAGMA foreign_key_check").fetchall())
        return DatabaseRepairReport(backup_path, integrity_after, foreign_key_issues, len(invalid_transfer_ids),
            transfer_categories_fixed, reconciled + unreconciled, account_types_fixed, account_count, transaction_count)

    @property
    def schema_version(self) -> int:
        return int(self.connection.execute("PRAGMA user_version").fetchone()[0])

    def _next_restore_backup_path(self) -> Path:
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        base = self.path.with_name(f"{self.path.name}.before-restore-{timestamp}.bak")
        return self._available_path(base)

    def create_safety_backup(self, purpose: str) -> Path:
        """Create a uniquely named backup immediately before a maintenance operation."""
        if not re.fullmatch(r"[a-z0-9-]+", purpose):
            raise ValueError("Invalid safety-backup purpose.")

        destination = self._next_safety_backup_path(purpose)
        return self.backup_to(destination)

    def _next_safety_backup_path(self, purpose: str) -> Path:
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        base = self.path.with_name(f"{self.path.name}.before-{purpose}-{timestamp}.bak")
        return self._available_path(base)

    @staticmethod
    def _available_path(base: Path) -> Path:
        destination = base
        number = 2
        while destination.exists():
            destination = base.with_name(f"{base.name}.{number}")
            number += 1

        return destination

    @staticmethod
    def _validate_restore_source(connection: sqlite3.Connection) -> None:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise sqlite3.DatabaseError("The selected backup is damaged and cannot be restored safely.")

        Database._validate_schema(connection, allow_older=True)
        if not Database._ledger_totals_ready(connection):
            raise sqlite3.DatabaseError("The selected backup is missing its ledger totals or balance triggers.")

        if connection.execute("PRAGMA foreign_key_check").fetchone():
            raise sqlite3.DatabaseError("The selected backup contains broken references and cannot be restored safely.")

    def _upgrade_schema(self, *, preserve_legacy: bool = False) -> None:
        with self.connection.read_snapshot():
            version = self._validate_schema(self.connection, allow_older=True)

        if version == CURRENT_SCHEMA_VERSION:
            return

        with self.connection.atomic():
            version = self._validate_schema(self.connection, allow_older=True)
            if version == CURRENT_SCHEMA_VERSION:
                return

            if preserve_legacy:
                self._back_up_legacy_schema()

            if version < 2:
                self._install_schema_two()

            if version == 3:
                self._upgrade_property_register()
            elif version < 3:
                self._install_property_register()

            if version < 5 <= CURRENT_SCHEMA_VERSION:
                self.connection.execute("""CREATE TABLE prepaid_expense_allocations (
                    purchase_id INTEGER NOT NULL REFERENCES journal_adjustments(transaction_id),
                    posting_date TEXT NOT NULL,
                    account_id INTEGER NOT NULL REFERENCES accounts(id),
                    category_id INTEGER NOT NULL REFERENCES categories(id),
                    amount INTEGER NOT NULL CHECK(typeof(amount) = 'integer' AND amount > 0),
                    posting_id INTEGER REFERENCES journal_adjustments(transaction_id),
                    PRIMARY KEY (purchase_id, posting_date)
                )""")
                self.connection.execute("""CREATE INDEX prepaid_expense_allocations_due
                    ON prepaid_expense_allocations(posting_date, purchase_id) WHERE posting_id IS NULL""")
                self.connection.execute("""CREATE UNIQUE INDEX prepaid_expense_allocations_posted
                    ON prepaid_expense_allocations(posting_id) WHERE posting_id IS NOT NULL""")

            self.connection.execute(f"PRAGMA user_version = {CURRENT_SCHEMA_VERSION}")
            self._validate_schema(self.connection)

    def _install_schema_two(self) -> None:
        from .adjustments import protect_entries
        from .controls import install_controls

        db = self.connection
        self._install_sql("asset_transactions.sql")
        db.execute("""CREATE TABLE equity_accounts (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL COLLATE NOCASE UNIQUE
        )""")
        db.execute("""INSERT INTO equity_accounts (id, name)
            SELECT 1, 'Owner Capital' FROM business_settings WHERE id = 1""")
        db.execute("""CREATE TABLE equity_sources (
            transaction_id INTEGER PRIMARY KEY REFERENCES transactions(id) ON DELETE CASCADE,
            equity_account_id INTEGER NOT NULL REFERENCES equity_accounts(id) ON DELETE RESTRICT
        )""")
        db.execute("""CREATE TABLE equity_transfers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            transaction_date TEXT NOT NULL,
            source_id INTEGER NOT NULL REFERENCES equity_accounts(id) ON DELETE RESTRICT,
            destination_id INTEGER NOT NULL REFERENCES equity_accounts(id) ON DELETE RESTRICT,
            amount INTEGER NOT NULL CHECK(typeof(amount) = 'integer' AND amount > 0),
            memo TEXT NOT NULL,
            CHECK(source_id != destination_id)
        )""")
        db.execute("CREATE INDEX equity_transfers_date ON equity_transfers(transaction_date, id)")
        db.execute("""ALTER TABLE transaction_splits ADD COLUMN equity_account_id INTEGER
            REFERENCES equity_accounts(id) ON DELETE RESTRICT""")
        db.execute("ALTER TABLE accounts ADD COLUMN opening_date TEXT")
        db.execute("""CREATE TABLE category_roles_extra (
            category_id INTEGER PRIMARY KEY REFERENCES categories(id) ON DELETE CASCADE,
            role TEXT NOT NULL CHECK (role IN ('other_income','other_expense'))
        )""")
        db.execute("""CREATE TABLE journal_adjustments (
            transaction_id INTEGER PRIMARY KEY REFERENCES transactions(id) ON DELETE RESTRICT,
            reverses INTEGER UNIQUE REFERENCES journal_adjustments(transaction_id)
        )""")
        protect_entries(db)
        install_controls(db)
        for event in ("INSERT", "UPDATE OF transaction_date, account_id"):
            name = event.split()[0].lower()
            db.execute(f"""CREATE TRIGGER transactions_opening_{name}
                BEFORE {event} ON transactions
                WHEN NEW.transaction_date < (SELECT opening_date FROM accounts WHERE id = NEW.account_id)
                BEGIN SELECT RAISE(ABORT, 'Transaction precedes the account opening date.'); END""")

        self._install_documents()
        db.execute("""CREATE TABLE monthly_budgets (
            month TEXT NOT NULL CHECK (
                typeof(month) = 'text' AND length(month) = 7
                AND month GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]'
                AND substr(month, 1, 4) != '0000'
                AND substr(month, 6, 2) BETWEEN '01' AND '12'
            ),
            category_id INTEGER NOT NULL REFERENCES categories(id) ON DELETE RESTRICT,
            amount INTEGER NOT NULL CHECK(typeof(amount) = 'integer' AND amount >= 0),
            PRIMARY KEY (month, category_id)
        )""")
        db.execute("CREATE INDEX monthly_budgets_category_month ON monthly_budgets(category_id, month)")

    def _install_property_register(self) -> None:
        self._install_sql("tracked_assets.sql")
        self._install_sql("asset_events.sql")

    def _upgrade_property_register(self) -> None:
        """Rebuild the preview register under stricter constraints without replaying postings."""
        from .property_models import Asset, Event

        db = self.connection
        # Keep the high-water marks even when the last item was removed.
        sequences = dict(db.execute(
            "SELECT name, seq FROM sqlite_sequence WHERE name IN ('tracked_assets', 'asset_events')"))
        for trigger in PROPERTY_GUARDS:
            db.execute(f"DROP TRIGGER IF EXISTS {trigger}")
        db.execute("DROP VIEW property_postings")
        db.execute("ALTER TABLE tracked_assets RENAME TO prior_assets")
        db.execute("ALTER TABLE asset_events RENAME TO prior_events")
        self._install_sql("tracked_assets.sql")
        statements = self._schema_statements("asset_events.sql")
        db.execute(next(statements))  # Create the table before enforcing period locks on new writes.
        for name, previous, model in (("tracked_assets", "prior_assets", Asset), ("asset_events", "prior_events", Event)):
            columns = ", ".join(model.__annotations__)
            db.execute(f"INSERT INTO {name} ({columns}) SELECT {columns} FROM {previous}")
            if name in sequences:
                db.execute("UPDATE sqlite_sequence SET seq=MAX(seq, ?) WHERE name=?", (sequences[name], name))

        # The first acquisition posting of a replacement was the trade allowance.
        # Require the reciprocal trade-in reference, not a category or payee match.
        db.execute("""UPDATE asset_events AS acquisition SET kind='trade_allowance'
            WHERE acquisition.kind='acquisition' AND acquisition.id=(
                SELECT MIN(e.id) FROM asset_events e WHERE e.asset_id=acquisition.asset_id
                    AND e.kind IN ('acquisition', 'trade_allowance'))
            AND EXISTS (
                SELECT 1 FROM asset_events note JOIN asset_events disposal
                    ON note.memo='Trade-in property #' || disposal.asset_id AND disposal.kind='trade_in'
                WHERE note.asset_id=acquisition.asset_id AND note.kind='note'
                    AND note.day=acquisition.day AND disposal.day=acquisition.day
                    AND disposal.proceeds=acquisition.amount
                    AND (disposal.memo='Replacement property #' || acquisition.asset_id
                        OR disposal.memo LIKE 'Replacement property #' || acquisition.asset_id || ' · %')
            )""")
        db.execute("DROP TABLE prior_events")
        db.execute("DROP TABLE prior_assets")
        for statement in statements:
            db.execute(statement)

    @staticmethod
    def _validate_property_register(connection: sqlite3.Connection, tables: set[str], version: int) -> None:
        from .property_models import Asset, Event

        for table, model in (("tracked_assets", Asset), ("asset_events", Event)):
            columns = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
            if table not in tables or not model.__annotations__.keys() <= columns:
                raise sqlite3.DatabaseError("The selected database is missing tracked asset fields.")
        if not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'view' AND name = 'property_postings'"
        ).fetchone():
            raise sqlite3.DatabaseError("The selected database is missing the property posting links.")
        if not any(row[1] == "one_property_disposal" and row[2] and row[4]
                   for row in connection.execute("PRAGMA index_list(asset_events)")):
            raise sqlite3.DatabaseError("The selected database is missing its property disposal constraint.")
        guards = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE 'property_%'")}
        required = PROPERTY_GUARDS_V3 if version == 3 else PROPERTY_GUARDS
        if not required <= guards:
            raise sqlite3.DatabaseError("The selected database is missing tracked asset protections.")

    def _install_sql(self, filename: str) -> None:
        for statement in self._schema_statements(filename):
            self.connection.execute(statement)

    @staticmethod
    def _schema_statements(filename: str):
        # executescript would commit the surrounding upgrade before the first statement.
        statement = ""
        for line in Path(__file__).with_name(filename).read_text("utf-8").splitlines(True):
            statement += line
            if sqlite3.complete_statement(statement):
                yield statement
                statement = ""
        if statement.strip():
            raise sqlite3.DatabaseError(f"Incomplete schema in {filename}.")

    def _install_documents(self) -> None:
        db = self.connection
        for filename in ("documents.sql", "parties.sql", "billing.sql"):
            self._install_sql(filename)

        db.execute("""CREATE TRIGGER IF NOT EXISTS payment_funding_guard BEFORE INSERT ON payment_funding
            BEGIN
                SELECT RAISE(ABORT,'accounting period is locked') WHERE EXISTS (
                    SELECT 1 FROM document_payments p JOIN accounting_periods a ON p.payment_date<=a.end_date
                    WHERE p.id=NEW.event_id AND a.status='locked');
                SELECT RAISE(ABORT,'Invalid payment allocation.') WHERE EXISTS (
                    SELECT 1 FROM document_payments p WHERE p.id=NEW.event_id AND
                    (p.activity IN ('payment','credit','writeoff') OR abs(p.amount) - NEW.amount <
                     COALESCE((SELECT SUM(amount) FROM payment_funding WHERE event_id=p.id),0)));
            END""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS payment_period_guard BEFORE INSERT ON document_payments
            WHEN EXISTS (SELECT 1 FROM accounting_periods WHERE status='locked' AND NEW.payment_date<=end_date)
            BEGIN SELECT RAISE(ABORT,'accounting period is locked'); END""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS payment_audit AFTER INSERT ON document_payments
            BEGIN INSERT INTO accounting_change_history(action,entity,entity_id,accounting_date,details)
            VALUES('INSERT','document_payment',NEW.id,NEW.payment_date,
                NEW.activity || ' ' || NEW.amount || ' ' || NEW.party || ' document ' ||
                COALESCE(NEW.document_id,'unapplied') || ' ' || NEW.reason); END""")

    def _back_up_legacy_schema(self) -> None:
        destination = self._next_safety_backup_path("upgrade")
        destination.touch(mode=0o600, exist_ok=False)
        try:
            # The migration has the write lock. Read the committed book through a separate connection.
            with (
                closing(sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True)) as source,
                closing(sqlite3.connect(destination)) as output,
            ):
                source.backup(output)
        except BaseException:
            destination.unlink(missing_ok=True)
            raise

    @staticmethod
    def _validate_schema(connection: sqlite3.Connection, *, allow_older: bool = False) -> int:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version != CURRENT_SCHEMA_VERSION and not (
            allow_older and OLDEST_SCHEMA_VERSION <= version < CURRENT_SCHEMA_VERSION
        ):
            raise DatabaseVersionError(
                f"This database uses schema version {version}. ASterling requires version {CURRENT_SCHEMA_VERSION}."
            )

        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        columns = {
            table: {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
            for table in ("accounts", "categories", "transactions")
        }
        if not REQUIRED_TABLES.issubset(tables) or not (
            {"banking_id", "business_role"} <= columns["accounts"]
            and "business_role" in columns["categories"]
            and "transaction_state" in columns["transactions"]
        ):
            raise sqlite3.DatabaseError("The selected file is not a complete ASterling Finance database.")

        if not Database._split_transfers_ready(connection):
            raise sqlite3.DatabaseError("The selected database is missing its split transfer links or cleanup trigger.")

        if version >= 2:
            Database._validate_schema_two(connection, tables, columns["accounts"])
        if version >= 3:
            Database._validate_property_register(connection, tables, version)
        if version >= 5:
            prepaid_columns = {row[1] for row in connection.execute("PRAGMA table_info(prepaid_expense_allocations)")}
            required = {"purchase_id", "posting_date", "account_id", "category_id", "amount", "posting_id"}
            if not required <= prepaid_columns:
                raise sqlite3.DatabaseError("The selected database is missing prepaid expense records.")

        return version

    @staticmethod
    def _validate_schema_two(connection: sqlite3.Connection, tables: set[str], account_columns: set[str]) -> None:
        budget_columns = {
            row[1]: (row[2].upper(), bool(row[3]), row[5])
            for row in connection.execute("PRAGMA table_info(monthly_budgets)")
        }
        budget_foreign_keys = {
            (row[2], row[3], row[4], row[6])
            for row in connection.execute("PRAGMA foreign_key_list(monthly_budgets)")
        }
        expected_budget_columns = {"month": ("TEXT", True, 1), "category_id": ("INTEGER", True, 2),
            "amount": ("INTEGER", True, 0)}
        category_foreign_key = ("categories", "category_id", "id", "RESTRICT")
        if budget_columns != expected_budget_columns or category_foreign_key not in budget_foreign_keys:
            raise sqlite3.DatabaseError("The selected database is missing its monthly budget records.")

        if "opening_date" not in account_columns or not {
            "category_roles_extra", "journal_adjustments", "documents", "document_payments",
            "accounting_periods", "accounting_change_history",
        } <= tables:
            raise sqlite3.DatabaseError("The selected database is missing business accounting records.")

        payment_columns = {row[1] for row in connection.execute("PRAGMA table_info(document_payments)")}
        billing_tables = {"parties", "document_descriptions", "document_lines", "billing_drafts", "billing_draft_lines",
            "sales_tax_tables"}
        required_payment_columns = {"kind", "party", "ledger_account_id", "reason", "line_position", "bank_payee",
            "reverses"}
        if not billing_tables <= tables or not required_payment_columns <= payment_columns:
            raise sqlite3.DatabaseError("The selected database is missing business records.")

        if "payment_funding" not in tables:
            raise sqlite3.DatabaseError("The selected database is missing payment allocations.")

        required_guards = PERIOD_GUARDS | {
            "adjustment_UPDATE", "adjustment_DELETE", "adjustment_split_INSERT", "adjustment_split_UPDATE",
            "adjustment_split_DELETE", "adjustment_journal_UPDATE", "adjustment_journal_DELETE",
            "transactions_opening_insert", "transactions_opening_update", "protect_document_update",
            "protect_document_delete", "protect_document_transaction_update", "protect_document_transaction_delete",
            "protect_document_payment_update", "protect_document_payment_delete", "protect_document_split_insert",
            "protect_document_split_update", "protect_document_split_delete", "protect_document_line_insert",
            "protect_document_line_update", "protect_document_line_delete", "protect_document_transfer_update",
            "protect_document_transfer_delete", "payment_period_guard", "payment_audit", "payment_funding_update",
            "payment_funding_delete", "payment_funding_guard",
        }
        triggers = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
        if not required_guards <= triggers:
            raise sqlite3.DatabaseError("The selected database is missing accounting safeguards.")

        equity_columns = {
            "equity_accounts": {"id", "name"},
            "equity_sources": {"transaction_id", "equity_account_id"},
            "equity_transfers": {"id", "transaction_date", "source_id", "destination_id", "amount", "memo"},
        }
        if any(not required <= {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
            for table, required in equity_columns.items()
        ):
            raise sqlite3.DatabaseError("The selected database is missing its owner equity account details.")

        if connection.execute("""SELECT 1 FROM business_settings WHERE id = 1
            AND NOT EXISTS (
                SELECT 1 FROM equity_accounts WHERE id = 1 AND name COLLATE BINARY = 'Owner Capital'
            )""").fetchone():
            raise sqlite3.DatabaseError("The selected business database is missing its default Owner Capital account.")

        if not any(
            (row[2], row[3], row[4], row[6]) == ("equity_accounts", "equity_account_id", "id", "RESTRICT")
            for row in connection.execute("PRAGMA foreign_key_list(transaction_splits)")
        ):
            raise sqlite3.DatabaseError("The selected database is missing its split equity accounts.")

        asset_columns = {row[1] for row in connection.execute("PRAGMA table_info(asset_transactions)")}
        if not {"transaction_id", "activity", "original_cost", "tax_basis", "fair_market_value"} <= asset_columns:
            raise sqlite3.DatabaseError("The selected database is missing its asset transaction details.")


def _restrict_permissions(path: Path, mode: int) -> None:
    """Restrict application-owned financial data on platforms with Unix modes."""
    if os.name == "nt":
        return

    try:
        path.chmod(mode)
    except OSError:
        pass
