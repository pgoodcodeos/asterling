import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from stat import S_ISREG
from tempfile import TemporaryDirectory
from uuid import uuid4

from ..database import DEFAULT_DATABASE, Database
from ..error_reporting import report_exception
from ..models import ASSET_ACCOUNT_TYPES, SYSTEM_CATEGORY_NAMES, Account, cents_to_dollars
from ..service import FinanceService
from . import (adjustments, assets, billing, controls, documents, equity, files, handoff, imports, ledger, manage,
    parties, property, reports, settlements)
from .menu import DATABASE_OPTIONAL_ACTIONS, menus
from .views import LEDGER_HEADERS, STATUSES, ledger_row, private_output, table

DOMAINS = {"billing": billing, "parties": parties, "settlements": settlements,
    "adjustments": adjustments, "controls": controls, "documents": documents, "handoff": handoff,
    "assets": assets, "equity": equity, "files": files, "imports": imports, "ledger": ledger,
    "manage": manage, "property": property, "reports": reports}
LAST_DATABASE_PATH = DEFAULT_DATABASE.with_name("last-database.json")
STARTUP_DATABASE_PATH = DEFAULT_DATABASE.with_name("startup-database.json")
DATABASE_HISTORY_PATH = DEFAULT_DATABASE.with_name("database-history.json")
MAX_DATABASE_PREFERENCE_BYTES = 64 * 1024


def _account_payload(account: Account) -> dict:
    balance = cents_to_dollars(account.balance)
    display_balance = balance
    balance_caption = "Book value" if account.account_type in ASSET_ACCOUNT_TYPES else "Ledger balance"
    if account.account_type == "Loan":
        display_balance = cents_to_dollars(abs(account.balance))
        balance_caption = "Amount owed" if account.balance <= 0 else "Credit balance"

    return {
        "id": account.id,
        "name": account.name,
        "type": f"{account.account_type} · Archived" if account.is_archived else account.account_type,
        "balance": balance,
        "is_liability": account.is_liability,
        "display_balance": display_balance,
        "balance_caption": balance_caption,
    }


@contextmanager
def _preference_file(path, *, lock=False):
    flags = os.O_WRONLY | os.O_CREAT if lock else os.O_RDONLY
    if os.name == "nt":
        if path.is_symlink():
            raise ValueError("The database preference is a symbolic link.")

        flags |= os.O_BINARY
    else:
        flags |= os.O_NOFOLLOW | os.O_NONBLOCK

    with os.fdopen(os.open(path, flags, 0o600), "wb" if lock else "rb") as stream:
        info = os.fstat(stream.fileno())
        if not S_ISREG(info.st_mode) or (os.name == "nt" and not os.path.samestat(info, path.lstat())):
            raise ValueError("The database preference is not a regular file.")

        # Closing the descriptor releases either platform's exclusive lock.
        if lock:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl

                fcntl.flock(stream, fcntl.LOCK_EX)

        yield stream


def _read_database_preference(settings, *, max_bytes=None):
    with _preference_file(settings) as stream:
        data = stream.read(max_bytes + 1 if max_bytes is not None else -1)

    if max_bytes is not None and len(data) > max_bytes:
        raise ValueError("The database preference file is too large.")

    try:
        return json.loads(data)
    except RecursionError as exc:
        raise ValueError("The database preference is nested too deeply.") from exc


def _write_database_preference(settings, record):
    with private_output(settings) as temporary:
        temporary.write_text(json.dumps(record), encoding="utf-8")


def _absolute_database_path(value):
    if not isinstance(value, str) or "\x00" in value:
        return None

    path = Path(value)
    return path if path.is_absolute() else None


class Session:
    def __init__(self, *, ledger_page_size: int | None = None):
        self.database = None
        self.service = None
        self.import_plan = None
        self.report = None
        self.business_report = None
        self.report_view = None
        self.property_view = {}
        self._temporary = TemporaryDirectory(prefix="asterling-")
        self.temporary = Path(self._temporary.name)
        self.undo_version = None
        self.undo_path = None
        self.edit_generation = 0
        self.ledger_page_size = ledger_page_size
        self._category_revision = None
        self._ledger_categories = []

    @staticmethod
    def check_book_location(path):
        path = Path(path).expanduser()
        if path.drive.startswith("\\\\"):
            raise ValueError("Choose a local database file. Copy network backups to a local drive before restoring.")

        return path

    def open(self, path=DEFAULT_DATABASE, *, create=False, business_name="", remember=False):
        path = self.check_book_location(path)
        if not create and not path.is_file():
            raise FileNotFoundError(f"Database not found: {path}")

        if self.database and path.resolve() == self.database.path:
            if create:
                raise FileExistsError("Choose a new database filename.")

            if remember:
                self._remember_database()

            return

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
        self.book_token = uuid4().hex
        if remember:
            self._remember_database()

    @staticmethod
    def check_database_destination(path):
        preferences = (LAST_DATABASE_PATH, STARTUP_DATABASE_PATH, DATABASE_HISTORY_PATH,
            DATABASE_HISTORY_PATH.with_suffix(".lock"))
        if path.resolve() in {settings.resolve() for settings in preferences}:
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
                else:
                    service.seed_personal_categories()
            except Exception:
                if new is not None:
                    new.close()

                reserved.close()
                try:
                    if os.path.samestat(created, path.lstat()):
                        path.unlink()
                except OSError as exc:
                    report_exception("Could not remove the incomplete new database", exc)

                raise

        return new, service

    @staticmethod
    def _read_database_path(settings):
        try:
            record = _read_database_preference(settings, max_bytes=MAX_DATABASE_PREFERENCE_BYTES)
        except FileNotFoundError:
            return None

        if not isinstance(record, dict) or "path" not in record:
            raise ValueError("Expected an ASterling database preference.")

        if record["path"] is None:
            return None

        path = _absolute_database_path(record["path"])
        if path is None:
            raise ValueError("Expected an absolute database path.")

        return path

    def _save_database_path(self, settings, path):
        # Preserve any unrelated file at the settings path.
        if path != self._read_database_path(settings):
            settings.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            _write_database_preference(settings, {"path": str(path) if path is not None else None})

    def _last_database(self):
        try:
            return self._read_database_path(LAST_DATABASE_PATH)
        except (OSError, ValueError):
            return None

    def _remember_database(self):
        path = self.database.path
        self._remember_database_history(path)
        try:
            self._save_database_path(LAST_DATABASE_PATH, path)
        except (OSError, ValueError) as exc:
            report_exception("Could not remember the open database", exc)

    def _remember_database_history(self, path):
        lock = DATABASE_HISTORY_PATH.with_suffix(".lock")
        try:
            DATABASE_HISTORY_PATH.parent.mkdir(mode=0o700, parents=True, exist_ok=True)

            # Merge updates from other app instances before publishing a complete list.
            with _preference_file(lock, lock=True):
                records = self._read_database_history()
                paths = [path, self._last_database(), *self._database_history_paths(records)]
                updated = list(dict.fromkeys(str(item) for item in paths if item is not None))
                if updated != records:
                    _write_database_preference(DATABASE_HISTORY_PATH, {"paths": updated})
        except (OSError, ValueError) as exc:
            report_exception("Could not update database history", exc)

    @staticmethod
    def _read_database_history():
        try:
            record = _read_database_preference(DATABASE_HISTORY_PATH)
        except FileNotFoundError:
            return []

        paths = record.get("paths") if isinstance(record, dict) else None
        if not isinstance(paths, list):
            raise ValueError("Expected an ASterling database history.")

        return paths

    @staticmethod
    def _database_history_paths(records):
        for record in records:
            if path := _absolute_database_path(record):
                yield path

    def known_databases(self):
        current = self.database.path if self.database else None
        paths = [current, self._last_database()]
        try:
            paths.extend(self._database_history_paths(self._read_database_history()))
        except (OSError, ValueError) as exc:
            report_exception("Could not read database history", exc)

        available = []
        for path in dict.fromkeys(paths):
            try:
                if path is not None and path.is_file():
                    available.append(path)
            except OSError:
                continue

        return available

    def startup_database(self):
        try:
            return self._read_database_path(STARTUP_DATABASE_PATH)
        except (OSError, ValueError):
            return None

    def set_startup_database(self, value):
        path = None
        if value is not None:
            path = self.check_book_location(value)
            if not path.is_absolute() or not path.is_file():
                raise ValueError("Choose an existing database file.")

            path = path.resolve()
            Database.validate_existing(path)

        self._save_database_path(STARTUP_DATABASE_PATH, path)

    def _startup(self, path, context):
        if path is None:
            path = self.startup_database()

        if path is None:
            path = self._last_database() or DEFAULT_DATABASE
            if not path.is_file():
                return {"kind": "welcome"}

        self.open(path, remember=True)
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
        self._category_revision = None
        self._ledger_categories = []
        self.property_view = {}
        self.report = self.business_report = self.report_view = None

    def shutdown(self):
        try:
            self.close()
        finally:
            self._temporary.cleanup()

    def version(self):
        return self.database.connection.execute("PRAGMA data_version").fetchone()[0]

    def restore_book(self, path):
        backup = self.database.restore_from(path)
        self.book_token = uuid4().hex
        self.discard_undo()
        self.property_view = {}
        self.import_plan = self.report = self.business_report = self.report_view = None
        return backup

    def asset_revision(self):
        return [self.book_token, self.version(), self.edit_generation]

    def _check_asset_revision(self, revision, current):
        if revision is not None and revision != current:
            raise ValueError("The book changed while this form was open. Cancel and reopen the form.")

    @contextmanager
    def edit(self, *, expected_version=None, asset_revision=None):
        version = self.version()
        if expected_version is not None and expected_version != version:
            raise ValueError("Another window changed this database. Cancel the edit and reopen the form.")

        staged = self.temporary / f"undo-{uuid4().hex}.db"
        try:
            self.database.backup_to(staged)

            # Another connection can write between taking the backup and acquiring the write lock.
            with self.database.connection.atomic():
                current_version = self.version()
                if version != current_version:
                    raise ValueError("Another window changed this database. Refresh and try again.")

                self._check_asset_revision(asset_revision, [self.book_token, current_version, self.edit_generation])
                changes = self.database.connection.total_changes
                yield
                changed = self.database.connection.total_changes != changes
        except BaseException:
            self.remove_undo_file(staged)
            raise

        if not changed:
            self.remove_undo_file(staged)
            return

        self.edit_generation += 1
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

    def _category_choices(self, *, nested):
        # A caller's transaction may still roll back.
        if nested:
            return self.service.list_categories()

        # Avoid rechecking legacy category usage on every keystroke. Track restores, other windows and local edits.
        revision = (self.book_token, self.version(), self.database.connection.total_changes)
        if revision != self._category_revision:
            self._ledger_categories = self.service.list_categories()
            self._category_revision = revision

        return self._ledger_categories.copy()

    def dashboard(self, context, *, include_accounts=True):
        nested = self.database.connection.in_transaction
        with self.database.connection.read_snapshot():
            account_id = context.get("account")
            result = {"kind": "dashboard", "statuses": list(STATUSES)}
            if include_accounts:
                accounts = self.service.list_accounts()
                assets = sum(account.balance for account in accounts if not account.is_liability)
                liabilities = sum(account.balance for account in accounts if account.is_liability)
                visible = [_account_payload(account) for account in accounts]
                business = self.service.business
                business_name, default_report = business.settings()
                result.update(menus=menus(), accounts=visible, path=str(self.database.path),
                    equity_accounts=equity.equity_accounts_payload(business) if business_name else [],
                    assets=cents_to_dollars(assets), liabilities=cents_to_dollars(liabilities),
                    net=cents_to_dollars(assets + liabilities), business=business_name or "",
                    business_default=default_report)
                available = {item.id for item in accounts}
                archived = context.get("show_archived")
                if archived is not None and archived not in available and self.service.account_names([archived]):
                    item = self.service.get_account(archived)
                    visible.append(_account_payload(item))
                    available.add(item.id)

                if account_id not in available:
                    account_id = accounts[0].id if accounts else None

            result["account"] = account_id
            query = context.get("query", "")
            status = context.get("status", "All")
            result.update(ledger_query=query, ledger_status=status)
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
            asset_transactions = self.service.asset_transaction_ids(item.id for item in transactions)
            protected_postings = self.service.protected_posting_kinds(item.id for item in transactions)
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
                    "asset_transaction": item.id in asset_transactions,
                    "posting_kind": protected_postings.get(item.id, ""),
                    "can_split": item.id not in asset_transactions and item.id not in protected_postings and (
                        item.id in split_parents or (
                            bool(item.amount)
                            and not item.transfer_group
                            and item.state != "voided"
                            and item.category.casefold() not in SYSTEM_CATEGORY_NAMES
                        )
                    ),
                    "split_categories": ", ".join(item.split_categories),
                }
                for item in transactions
            ]
            result["ledger"]["categories"] = self._category_choices(nested=nested) if account_id is not None else []
            return result

    def _posting_form(self, operation, values, context):
        # Read the form and its revision together. At submission, check under the
        # write lock before interpreting bank amounts or applying a correction.
        db = self.database.connection
        if not values:
            transaction = db.read_snapshot()
        elif operation is documents.action_setup:
            transaction = self.edit()
        else:
            transaction = db.atomic()
        with transaction:
            def revision():
                last_change = db.execute("SELECT MAX(id) FROM accounting_change_history").fetchone()[0]
                revision = [self.book_token, self.version(), last_change]
                if operation is parties.action_edit:
                    revision.append(db.total_changes)
                return revision

            if values and "posting_revision" in context and context["posting_revision"] != revision():
                raise ValueError("The book changed while this form was open. Reopen it and check the amounts.")
            result = operation(self, values, context)
            if result and result.get("kind") == "form":
                result["context"] = {**result["context"], "posting_revision": revision()}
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

        if domain in {"billing", "parties", "settlements", "documents", "controls", "handoff", "adjustments"}:
            self.service.business.require_configured()
        property_workflow = domain == "property"
        revision = None
        if property_workflow or action == "assets.owner_contribution":
            revision = self.asset_revision()
            self._check_asset_revision(context.get("asset_revision"), revision)
        try:
            if domain == "settlements" or action in {"documents.new", "documents.setup", "documents.payment",
                    "documents.credit", "documents.apply_existing", "controls.lock", "parties.edit"}:
                result = self._posting_form(operation, values, context)
            else:
                result = operation(self, values, context)
        except sqlite3.IntegrityError as exc:
            if "accounting period is locked" in str(exc):
                raise ValueError("This entry affects a locked period. Reopen it under Manage → Accounting Periods.") from exc
            if str(exc).startswith(("Posted document", "Transaction precedes", "Journal adjustment",
                    "Correct the linked asset", "Reopen the locked accounting period", "This account has tracked")):
                raise ValueError(str(exc)) from exc
            raise
        if revision is not None and result and result["kind"] == "form" and result["action"].startswith("property."):
            result["context"]["asset_revision"] = revision
        if property_workflow and result and self.edit_generation != revision[-1]:
            result["refresh"] = True
        return result if result is not None else {"kind": "refresh"}
