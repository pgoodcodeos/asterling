from __future__ import annotations

import gzip
import logging
import os
import shutil
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from types import TracebackType
from typing import Callable

from .database import DEFAULT_DATA_DIR
from .local_data import LogRetention, load_log_retention

LOGGER_NAME = "asterling_finance"
LOG_FILE_NAME = "asterling.log"
MAX_LOG_SIZE = 1_000_000
LOG_BACKUP_COUNT = 3

_log_path: Path | None = None


@dataclass(frozen=True)
class LogMaintenanceReport:
    compressed: int
    deleted: int


class SecureRotatingFileHandler(RotatingFileHandler):
    def _open(self):
        stream = super()._open()
        _restrict_permissions(Path(self.baseFilename), 0o600)
        return stream


def _restrict_permissions(path: Path, mode: int) -> None:
    """Apply POSIX permissions; Windows uses inherited user-profile ACLs instead."""
    if os.name == "nt":
        return

    try:
        path.chmod(mode)
    except OSError:
        pass


def configure_logging(directory: str | Path | None = None) -> Path:
    """Configure the application log and return its location."""
    global _log_path

    log_directory = Path(directory or DEFAULT_DATA_DIR / "logs").expanduser().resolve()
    try:
        log_directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        log_directory = Path(tempfile.gettempdir()) / "asterling-finance-logs"
        log_directory.mkdir(parents=True, exist_ok=True)

    _restrict_permissions(log_directory, 0o700)
    path = log_directory / LOG_FILE_NAME
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    _close_asterling_handlers(logger)
    try:
        maintain_logs(log_directory)
    except OSError:
        pass

    handler = SecureRotatingFileHandler(path, maxBytes=MAX_LOG_SIZE, backupCount=LOG_BACKUP_COUNT, encoding="utf-8")
    handler._asterling_handler = True
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logger.addHandler(handler)
    _log_path = path
    logger.info("Logging initialized")
    return path


def close_logging() -> None:
    """Close ASterling-owned handlers so their files can be safely cleaned up."""
    global _log_path

    _close_asterling_handlers(logging.getLogger(LOGGER_NAME))
    _log_path = None


def maintain_logs(directory: str | Path, retention: LogRetention | None = None, *, now: float | None = None
) -> LogMaintenanceReport:
    """Compress inactive logs after two days and enforce optional retention."""
    log_directory = Path(directory).expanduser().resolve()
    if not log_directory.is_dir():
        return LogMaintenanceReport(0, 0)

    settings = retention or load_log_retention()
    current_time = time.time() if now is None else now
    compress_before = current_time - (2 * 24 * 60 * 60)
    delete_before = current_time - (settings.days * 24 * 60 * 60)
    compressed = 0
    deleted = 0

    for active in tuple(log_directory.glob("*.log")):
        if active.is_file() and active.stat().st_mtime < compress_before:
            timestamp = datetime.fromtimestamp(active.stat().st_mtime).strftime("%Y%m%d-%H%M%S")
            archived = log_directory / f"{active.name}.{timestamp}"
            active.replace(_available_log_path(archived))

    for path in tuple(log_directory.glob("*.log.*")):
        if not path.is_file() or path.name.endswith(".tmp"):
            continue

        modified = path.stat().st_mtime
        if settings.automatic_deletion and modified < delete_before:
            path.unlink()
            deleted += 1
            continue

        if not path.name.endswith(".gz") and modified < compress_before:
            destination = _available_archive_path(path)
            temporary = destination.with_name(f"{destination.name}.tmp")
            with path.open("rb") as source, gzip.open(temporary, "wb") as output:
                shutil.copyfileobj(source, output)

            _restrict_permissions(temporary, 0o600)
            temporary.replace(destination)
            os.utime(destination, (modified, modified))
            path.unlink()
            compressed += 1

    return LogMaintenanceReport(compressed, deleted)


def _available_log_path(path: Path) -> Path:
    candidate = path
    number = 2
    while candidate.exists() or candidate.with_name(f"{candidate.name}.gz").exists():
        candidate = path.with_name(f"{path.name}.{number}")
        number += 1

    return candidate


def _available_archive_path(path: Path) -> Path:
    destination = path.with_name(f"{path.name}.gz")
    number = 2
    while destination.exists() or destination.with_name(f"{destination.name}.tmp").exists():
        destination = path.with_name(f"{path.name}.{number}.gz")
        number += 1

    return destination


def _close_asterling_handlers(logger: logging.Logger) -> None:
    for handler in list(logger.handlers):
        if getattr(handler, "_asterling_handler", False):
            logger.removeHandler(handler)
            handler.close()


def log_path() -> Path:
    return _log_path or DEFAULT_DATA_DIR / "logs" / LOG_FILE_NAME


def report_exception(context: str, exception: BaseException, traceback: TracebackType | None = None) -> None:
    error_traceback = traceback if traceback is not None else exception.__traceback__
    logging.getLogger(LOGGER_NAME).error("%s: %s", context, exception,
        exc_info=(type(exception), exception, error_traceback))


def install_exception_hook(show_error: Callable[[BaseException, Path], None]) -> None:
    """Log otherwise-unhandled GUI callback failures and make them visible."""
    previous_hook = sys.excepthook

    def handle_exception(exception_type: type[BaseException], exception: BaseException, traceback: TracebackType | None
    ) -> None:
        if issubclass(exception_type, KeyboardInterrupt):
            previous_hook(exception_type, exception, traceback)
            return

        report_exception("Unhandled application error", exception, traceback)
        try:
            show_error(exception, log_path())
        except Exception:
            previous_hook(exception_type, exception, traceback)

    sys.excepthook = handle_exception
