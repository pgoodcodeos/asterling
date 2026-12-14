from __future__ import annotations

import os
import re
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .models import LEGACY_ASSET_ACCOUNT_TYPES

DEFAULT_DATA_DIR = Path.home() / ".asterling"
DEFAULT_DATABASE = DEFAULT_DATA_DIR / "finance.db"
CURRENT_SCHEMA_VERSION = 10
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


# Version 7 protects the opening balances carried into a locked period as well
# as activity within it. Replace these version 6 triggers on existing books.
PERIOD_GUARDS = {
    "transactions_transfer_guard", "category_role_guard", "account_type_guard", "opening_balance_guard",
    "opening_balance_insert_guard", "opening_balance_delete_guard",
    *(f"transactions_b{event}_guard" for event in "iud"),
    *(f"{table}_{event}_guard" for event in "iud" for table in
        ("splits", "asset_transactions", "equity_sources", "equity_transfers", "category_roles_extra")),
}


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
        with closing(sqlite3.connect(target)) as output:
            self.connection.backup(output)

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
        version = self._validate_schema(self.connection, allow_older=True)
        if version < CURRENT_SCHEMA_VERSION:
            with self.connection.atomic():
                version = self.schema_version
                if preserve_legacy and version < CURRENT_SCHEMA_VERSION:
                    self._back_up_legacy_schema()

                if version == 1:
                    self.connection.execute(Path(__file__).with_name("asset_transactions.sql").read_text("utf-8"))

                if version <= 2:
                    self.connection.execute("""CREATE TABLE equity_accounts (
                        id INTEGER PRIMARY KEY,
                        name TEXT NOT NULL COLLATE NOCASE UNIQUE
                    )""")
                    self.connection.execute("""INSERT INTO equity_accounts (id, name)
                        SELECT 1, 'Owner Capital' FROM business_settings WHERE id = 1""")
                    self.connection.execute("""CREATE TABLE equity_sources (
                        transaction_id INTEGER PRIMARY KEY REFERENCES transactions(id) ON DELETE CASCADE,
                        equity_account_id INTEGER NOT NULL REFERENCES equity_accounts(id) ON DELETE RESTRICT
                    )""")
                    self.connection.execute("""CREATE TABLE equity_transfers (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        transaction_date TEXT NOT NULL,
                        source_id INTEGER NOT NULL REFERENCES equity_accounts(id) ON DELETE RESTRICT,
                        destination_id INTEGER NOT NULL REFERENCES equity_accounts(id) ON DELETE RESTRICT,
                        amount INTEGER NOT NULL CHECK(typeof(amount) = 'integer' AND amount > 0),
                        memo TEXT NOT NULL,
                        CHECK(source_id != destination_id)
                    )""")
                    self.connection.execute("""CREATE INDEX equity_transfers_date
                        ON equity_transfers(transaction_date, id)""")

                if version <= 3:
                    self.connection.execute("""ALTER TABLE transaction_splits ADD COLUMN equity_account_id INTEGER
                        REFERENCES equity_accounts(id) ON DELETE RESTRICT""")

                if version <= 4:
                    self.connection.executemany(
                        "UPDATE accounts SET account_type = ? WHERE account_type = ? COLLATE NOCASE",
                        [(current, previous) for previous, current in LEGACY_ASSET_ACCOUNT_TYPES.items()])

                if version < 6:
                    if not any(r[1] == "opening_date" for r in self.connection.execute("PRAGMA table_info(accounts)")):
                        self.connection.execute("ALTER TABLE accounts ADD COLUMN opening_date TEXT")
                    self.connection.execute("""CREATE TABLE IF NOT EXISTS category_roles_extra (
                        category_id INTEGER PRIMARY KEY REFERENCES categories(id) ON DELETE CASCADE,
                        role TEXT NOT NULL CHECK (role IN ('other_income','other_expense')))""")
                    self.connection.execute("""CREATE TABLE IF NOT EXISTS journal_adjustments (
                        transaction_id INTEGER PRIMARY KEY REFERENCES transactions(id) ON DELETE RESTRICT,
                        reverses INTEGER UNIQUE REFERENCES journal_adjustments(transaction_id))""")
                if version < 7:
                    if version == 6:
                        for trigger in PERIOD_GUARDS | {"adjustment_UPDATE"}:
                            self.connection.execute(f"DROP TRIGGER IF EXISTS {trigger}")
                    from .adjustments import protect_entries
                    from .controls import install_controls
                    protect_entries(self.connection)
                    install_controls(self.connection)
                    for event in ("INSERT", "UPDATE OF transaction_date, account_id"):
                        name = event.split()[0].lower()
                        self.connection.execute(f"""CREATE TRIGGER IF NOT EXISTS transactions_opening_{name}
                            BEFORE {event} ON transactions
                            WHEN NEW.transaction_date < (SELECT opening_date FROM accounts WHERE id = NEW.account_id)
                            BEGIN SELECT RAISE(ABORT, 'Transaction precedes the account opening date.'); END""")

                if version < 9:
                    self._upgrade_documents()

                if version < 10:
                    self.connection.execute("""CREATE TABLE IF NOT EXISTS monthly_budgets (
                        month TEXT NOT NULL CHECK (
                            typeof(month) = 'text' AND length(month) = 7
                            AND month GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]'
                            AND substr(month, 1, 4) != '0000'
                            AND substr(month, 6, 2) BETWEEN '01' AND '12'
                        ),
                        category_id INTEGER NOT NULL REFERENCES categories(id) ON DELETE RESTRICT,
                        amount INTEGER NOT NULL CHECK (typeof(amount) = 'integer' AND amount >= 0),
                        PRIMARY KEY (month, category_id)
                    )""")
                    self.connection.execute("""CREATE INDEX IF NOT EXISTS monthly_budgets_category_month
                        ON monthly_budgets(category_id, month)""")

                if version < CURRENT_SCHEMA_VERSION:
                    self.connection.execute(f"PRAGMA user_version = {CURRENT_SCHEMA_VERSION}")

                self._validate_schema(self.connection)

    def _install_sql(self, filename: str) -> None:
        # executescript would commit the surrounding upgrade before the first statement.
        statement = ""
        for line in Path(__file__).with_name(filename).read_text("utf-8").splitlines(True):
            statement += line
            if sqlite3.complete_statement(statement):
                self.connection.execute(statement)
                statement = ""
        if statement.strip():
            raise sqlite3.DatabaseError(f"Incomplete schema in {filename}.")

    def _upgrade_documents(self) -> None:
        db = self.connection
        columns = {r[1] for r in db.execute("PRAGMA table_info(document_payments)")}
        legacy = columns and "kind" not in columns
        version_eight = bool(columns and not legacy and not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='payment_funding'").fetchone())
        if legacy or version_eight:
            # Drop referencing guards before renaming so SQLite won't redirect them to the old table.
            for suffix in ("transaction_update", "transaction_delete", "payment_delete", "payment_update",
                           "split_insert", "split_update", "split_delete"):
                db.execute(f"DROP TRIGGER IF EXISTS protect_document_{suffix}")
            for key in ("transaction", "transfer", "document", "date", "party", "reversed"):
                db.execute(f"DROP INDEX IF EXISTS document_payments_{key}_idx")
            db.execute("ALTER TABLE document_payments RENAME TO legacy_payments")
        self._install_sql("documents.sql")
        if legacy:
            db.execute("""INSERT INTO document_payments
                (id,document_id,kind,party,ledger_account_id,payment_date,amount,activity,sales_tax,
                 transfer_group,transaction_id,memo,reason)
                SELECT p.id,p.document_id,d.kind,d.party,d.ledger_account_id,p.payment_date,p.amount,p.activity,
                    p.sales_tax,p.transfer_group,p.transaction_id,p.memo,
                    CASE WHEN p.activity='credit' THEN 'correction' ELSE '' END
                FROM legacy_payments p LEFT JOIN documents d ON d.id=p.document_id""")
        if version_eight:
            # Version 8 allowed just one reversal row per payment. A reassigned
            # payment may now have to reopen several different documents.
            fields = """id,document_id,kind,party,ledger_account_id,payment_date,amount,activity,
                sales_tax,transfer_group,transaction_id,memo,reason,line_position,bank_payee,reverses"""
            db.execute(f"INSERT INTO document_payments ({fields}) SELECT {fields} FROM legacy_payments")
            from .settlements import backfill_funding
            backfill_funding(db)
        if legacy or version_eight:
            db.execute("DROP TABLE legacy_payments")
        self._install_sql("parties.sql")
        self._install_sql("billing.sql")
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

        if version >= 10:
            budget_columns = {
                row[1]: (row[2].upper(), bool(row[3]), row[5])
                for row in connection.execute("PRAGMA table_info(monthly_budgets)")
            }
            budget_foreign_keys = {
                (row[2], row[3], row[4], row[6])
                for row in connection.execute("PRAGMA foreign_key_list(monthly_budgets)")
            }
            expected_budget_columns = {
                "month": ("TEXT", True, 1),
                "category_id": ("INTEGER", True, 2),
                "amount": ("INTEGER", True, 0),
            }
            has_category_foreign_key = ("categories", "category_id", "id", "RESTRICT") in budget_foreign_keys
            if budget_columns != expected_budget_columns or not has_category_foreign_key:
                raise sqlite3.DatabaseError("The selected database is missing its monthly budget records.")

        if version >= 6 and ("opening_date" not in columns["accounts"] or not
                {"category_roles_extra", "journal_adjustments", "documents", "document_payments",
                 "accounting_periods", "accounting_change_history"} <= tables):
            raise sqlite3.DatabaseError("The selected database is missing business accounting records.")

        if version >= 6:
            required_guards = {"transactions_bi_guard", "transactions_bu_guard", "transactions_bd_guard",
                "category_role_guard", "protect_document_transaction_update", "protect_document_transaction_delete",
                "adjustment_UPDATE", "adjustment_DELETE", "opening_balance_guard"}
            triggers = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
            if version >= 7:
                required_guards.update(PERIOD_GUARDS)
                required_guards.update({"transactions_opening_insert", "transactions_opening_update",
                    "protect_document_update", "protect_document_delete", "protect_document_payment_update",
                    "protect_document_payment_delete", "protect_document_split_insert", "protect_document_split_update",
                    "protect_document_split_delete", "adjustment_split_INSERT", "adjustment_split_UPDATE",
                    "adjustment_split_DELETE", "adjustment_journal_UPDATE", "adjustment_journal_DELETE"})
            if version >= 8:
                required_guards.update({"payment_period_guard", "payment_audit"})
                required_guards.update({"protect_document_line_insert", "protect_document_line_update",
                    "protect_document_line_delete", "protect_document_transfer_update", "protect_document_transfer_delete"})
                payment_columns = {row[1] for row in connection.execute("PRAGMA table_info(document_payments)")}
                if (not {"parties", "document_descriptions", "document_lines", "billing_drafts",
                        "billing_draft_lines", "sales_tax_tables"} <= tables
                        or not {"kind", "party", "ledger_account_id", "reason", "line_position",
                            "bank_payee", "reverses"} <= payment_columns):
                    raise sqlite3.DatabaseError("The selected database is missing business records.")
            if version >= 9:
                required_guards.update({"payment_funding_update", "payment_funding_delete", "payment_funding_guard"})
                if "payment_funding" not in tables:
                    raise sqlite3.DatabaseError("The selected database is missing payment allocations.")
            if not required_guards <= triggers:
                raise sqlite3.DatabaseError("The selected database is missing accounting safeguards.")

        if version >= 3:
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

        if version >= 4 and not any(
            (row[2], row[3], row[4], row[6]) == ("equity_accounts", "equity_account_id", "id", "RESTRICT")
            for row in connection.execute("PRAGMA foreign_key_list(transaction_splits)")
        ):
            raise sqlite3.DatabaseError("The selected database is missing its split equity accounts.")

        if not Database._split_transfers_ready(connection):
            raise sqlite3.DatabaseError("The selected database is missing its split transfer links or cleanup trigger.")

        if version >= 2:
            asset_columns = {row[1] for row in connection.execute("PRAGMA table_info(asset_transactions)")}
            if not {"transaction_id", "activity", "original_cost", "tax_basis", "fair_market_value"} <= asset_columns:
                raise sqlite3.DatabaseError("The selected database is missing its asset transaction details.")

        return version


def _restrict_permissions(path: Path, mode: int) -> None:
    """Restrict application-owned financial data on platforms with Unix modes."""
    if os.name == "nt":
        return

    try:
        path.chmod(mode)
    except OSError:
        pass
