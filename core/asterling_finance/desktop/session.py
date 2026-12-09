import json
import os
from contextlib import contextmanager
from pathlib import Path
from stat import S_ISREG
from tempfile import TemporaryDirectory
from uuid import uuid4

from ..database import DEFAULT_DATABASE, Database
from ..error_reporting import report_exception
from ..models import SYSTEM_CATEGORY_NAMES, cents_to_dollars
from ..service import FinanceService
from . import files, imports, ledger, manage, reports
from .menu import DATABASE_OPTIONAL_ACTIONS, menus
from .views import LEDGER_HEADERS, STATUSES, ledger_row, private_output, table

DOMAINS = {"files": files, "imports": imports, "ledger": ledger, "manage": manage, "reports": reports}
LAST_DATABASE_PATH = DEFAULT_DATABASE.with_name("last-database.json")
STARTUP_DATABASE_PATH = DEFAULT_DATABASE.with_name("startup-database.json")
MAX_DATABASE_PREFERENCE_BYTES = 64 * 1024


class Session:
    def __init__(self, *, ledger_page_size: int | None = None):
        self.database = None
        self.service = None
        self.import_plan = None
        self.report = None
        self.report_detail = None
        self.report_summary = None
        self.report_view = None
        self._temporary = TemporaryDirectory(prefix="asterling-")
        self.temporary = Path(self._temporary.name)
        self.undo_version = None
        self.undo_path = None
        self.ledger_page_size = ledger_page_size

    def open(self, path=DEFAULT_DATABASE, *, create=False, business_name="", remember=False):
        path = Path(path).expanduser()
        if self.database and path.resolve() == self.database.path:
            if create:
                raise FileExistsError("Choose a new database filename.")

            if remember:
                self._remember_database()

            return

        if not create and not path.is_file():
            raise FileNotFoundError(f"Database not found: {path}")

        new = None
        try:
            if create:
                new, service = self._create_database(path, business_name)
            else:
                new = Database(path, initialize=False)
                service = FinanceService(new)

            self.backup(new)
            self.close()
        except Exception:
            if new is not None:
                new.close()

            raise

        self.database, self.service = new, service
        if remember:
            self._remember_database()

    @staticmethod
    def check_database_destination(path):
        if path.resolve() in {LAST_DATABASE_PATH.resolve(), STARTUP_DATABASE_PATH.resolve()}:
            raise ValueError("Choose a filename other than an ASterling preference file.")

    def _create_database(self, path, business_name):
        if not path.is_absolute():
            raise ValueError("Choose a full path for the new database.")

        self.check_database_destination(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError as exc:
            raise FileExistsError("Choose a new database filename.") from exc

        new = None
        with os.fdopen(descriptor, "wb") as reserved:
            created = os.fstat(reserved.fileno())
            try:
                for suffix in ("-wal", "-shm", "-journal"):
                    sidecar = path.with_name(path.name + suffix)
                    if sidecar.exists() or sidecar.is_symlink():
                        raise ValueError("Choose a filename without existing SQLite companion files.")

                new = Database(path)
                service = FinanceService(new)
                if business_name:
                    service.business.configure(business_name)
            except Exception:
                if new is not None:
                    new.close()

                try:
                    if os.path.samestat(created, path.lstat()):
                        path.unlink()
                except OSError as exc:
                    report_exception("Could not remove the incomplete new database", exc)

                raise

        return new, service

    @staticmethod
    def _read_database_path(settings):
        if not S_ISREG(settings.lstat().st_mode):
            raise ValueError("The database preference is not a regular file.")

        with settings.open("rb") as stream:
            data = stream.read(MAX_DATABASE_PREFERENCE_BYTES + 1)

        if len(data) > MAX_DATABASE_PREFERENCE_BYTES:
            raise ValueError("The database preference file is too large.")

        record = json.loads(data)
        if not isinstance(record, dict) or "path" not in record:
            raise ValueError("Expected an ASterling database preference.")

        value = record["path"]
        if value is None:
            return None

        path = Path(value) if isinstance(value, str) else None
        if path is None or not path.is_absolute():
            raise ValueError("Expected an absolute database path.")

        return path

    def _save_database_path(self, settings, path):
        # Preserve any unrelated file at the settings path.
        try:
            previous = self._read_database_path(settings)
        except FileNotFoundError:
            previous = None

        if path == previous:
            return

        settings.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with private_output(settings) as temporary:
            temporary.write_text(json.dumps({"path": str(path) if path is not None else None}), encoding="utf-8")

    def _remember_database(self):
        try:
            self._save_database_path(LAST_DATABASE_PATH, self.database.path)
        except (OSError, ValueError) as exc:
            report_exception("Could not remember the open database", exc)

    def startup_database(self):
        try:
            return self._read_database_path(STARTUP_DATABASE_PATH)
        except (OSError, ValueError):
            return None

    def set_startup_database(self, value):
        path = None
        if value is not None:
            path = Path(value).expanduser()
            if not path.is_absolute() or not path.is_file():
                raise ValueError("Choose an existing database file.")

            path = path.resolve()
            Database.validate_existing(path)

        self._save_database_path(STARTUP_DATABASE_PATH, path)

    def _startup(self, path, context):
        if path is None:
            path = self.startup_database()

        remember = path is not None
        if path is None:
            try:
                path = self._read_database_path(LAST_DATABASE_PATH) or DEFAULT_DATABASE
            except (OSError, ValueError):
                path = DEFAULT_DATABASE

            if not path.is_file():
                return {"kind": "welcome"}

        self.open(path, remember=remember)
        return self.dashboard(context)

    @staticmethod
    def backup(database):
        try:
            database.create_automatic_backup()
        except Exception as exc:
            report_exception("Automatic database backup failed", exc)

    def close(self):
        if self.database:
            self.backup(self.database)
            self.database.close()

        self.discard_undo()
        self.database = self.service = self.import_plan = None
        self.report = self.report_detail = self.report_summary = self.report_view = None

    def shutdown(self):
        try:
            self.close()
        finally:
            self._temporary.cleanup()

    def version(self):
        return self.database.connection.execute("PRAGMA data_version").fetchone()[0]

    @contextmanager
    def edit(self, *, expected_version=None):
        version = self.version()
        if expected_version is not None and expected_version != version:
            raise ValueError("Another window changed this database. Cancel the edit and reopen the transaction.")

        staged = self.temporary / f"undo-{uuid4().hex}.db"
        try:
            self.database.backup_to(staged)

            # Another connection can write between taking the backup and acquiring the write lock.
            with self.database.connection.atomic():
                if version != self.version():
                    raise ValueError("Another window changed this database. Refresh and try again.")

                changes = self.database.connection.total_changes
                yield
                changed = self.database.connection.total_changes != changes
        except BaseException:
            self.remove_undo_file(staged)
            raise

        if not changed:
            self.remove_undo_file(staged)
            return

        self.discard_undo()
        self.undo_version = version
        self.undo_path = staged

    @staticmethod
    def remove_undo_file(path):
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            report_exception("Temporary undo file cleanup failed", exc)

    def discard_undo(self):
        self.undo_version = None
        if self.undo_path:
            self.remove_undo_file(self.undo_path)
            self.undo_path = None

    def dashboard(self, context, *, include_accounts=True):
        with self.database.connection.read_snapshot():
            account_id = context.get("account")
            result = {"kind": "dashboard", "statuses": list(STATUSES)}
            if include_accounts:
                accounts = self.service.list_accounts()
                assets = sum(account.balance for account in accounts if not account.is_liability)
                liabilities = sum(account.balance for account in accounts if account.is_liability)
                visible = [
                    {
                        "id": account.id,
                        "name": account.name,
                        "type": account.account_type,
                        "balance": cents_to_dollars(account.balance),
                        "display_balance": cents_to_dollars(
                            abs(account.balance) if account.account_type == "Loan" else account.balance
                        ),
                        "balance_caption": ("Amount owed" if account.balance <= 0 else "Credit balance")
                        if account.account_type == "Loan"
                        else "Ledger balance",
                    }
                    for account in accounts
                ]
                result.update(menus=menus(), accounts=visible, path=str(self.database.path),
                    assets=cents_to_dollars(assets), liabilities=cents_to_dollars(liabilities),
                    net=cents_to_dollars(assets + liabilities), business=self.service.business.name() or "",
                    business_default=self.service.business.default_report_enabled())
                available = {item.id for item in accounts}
                archived = context.get("show_archived")
                if archived is not None and archived not in available:
                    item = self.service.get_account(archived)
                    balance = cents_to_dollars(item.balance)
                    visible.append(
                        {"id": item.id, "name": item.name, "type": f"{item.account_type} · Archived",
                            "balance": balance, "display_balance": balance, "balance_caption": "Ledger balance"}
                    )
                    available.add(item.id)

                if account_id not in available:
                    account_id = accounts[0].id if accounts else None

            result["account"] = account_id
            query = context.get("query", "")
            status = context.get("status", "All")
            transactions = []
            if account_id is not None:
                if self.ledger_page_size and not query.strip() and status == "All":
                    before = context.get("ledger_before")
                    through = context.get("ledger_through")
                    transactions, has_more = self.service.transaction_page(account_id, self.ledger_page_size,
                        before=before, through=through)
                    if has_more:
                        first = transactions[0]
                        result["ledger_older"] = [str(first.date), first.id]

                    if before is not None:
                        result["ledger_before"] = before
                    elif through is not None:
                        result["ledger_through"] = through
                else:
                    transactions = self.service.transactions(account_id, query, status)

            result["ledger"] = table(LEDGER_HEADERS, (ledger_row(item) for item in transactions),
                (item.id for item in transactions), "ledger.edit_transaction")
            split_parents = self.service.split_parent_transaction_ids(
                item.id for item in transactions if item.category == "Transfer" and not item.transfer_group
            )
            result["ledger"]["details"] = [
                {
                    "category": item.display_category,
                    "labels": ", ".join(item.labels),
                    "clearance": item.clearance,
                    "state": item.state,
                    "reviewed": item.is_reviewed,
                    "tax": item.is_tax_related,
                    "attachments": item.attachment_count,
                    "transfer": bool(item.transfer_group),
                    "split": bool(item.split_categories),
                    "split_allocation": item.id in split_parents,
                    "can_split": item.id in split_parents
                    or (
                        bool(item.amount)
                        and not item.transfer_group
                        and item.state != "voided"
                        and item.category.casefold() not in SYSTEM_CATEGORY_NAMES
                    ),
                    "split_categories": ", ".join(item.split_categories),
                }
                for item in transactions
            ]
            result["ledger"]["categories"] = self.service.list_categories() if account_id is not None else []
            return result

    def dispatch(self, request):
        action = request["action"]
        values = request.get("values", {})
        context = request.get("context", {})
        if action == "startup":
            return self._startup(values.get("path"), context)

        if action == "open":
            self.open(values.get("path") or DEFAULT_DATABASE, create=values.get("create", False))
            return self.dashboard(context)

        if action == "commands":
            return {"kind": "commands", "menus": menus()}

        if not self.database and action not in DATABASE_OPTIONAL_ACTIONS:
            raise ValueError("Open or create a database first.")

        if action in {"dashboard", "ledger"}:
            return self.dashboard(context, include_accounts=action == "dashboard")

        domain, _, name = action.partition(".")
        operation = getattr(DOMAINS.get(domain), "action_" + name, None)
        if not operation:
            raise ValueError(f"Unknown action: {action}")

        result = operation(self, values, context)
        return result if result is not None else {"kind": "refresh"}
