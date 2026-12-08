from __future__ import annotations

import json
import shutil
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from stat import S_ISREG
from tempfile import TemporaryDirectory

from .database import DEFAULT_DATA_DIR

LOG_RETENTION_PATH = DEFAULT_DATA_DIR / "log-retention.json"
GENERATED_DIRECTORY_NAMES = ("bank_downloads", "browser_profiles", "logs")
GENERATED_FILE_NAMES = ("launcher.log",)


@dataclass(frozen=True)
class LogRetention:
    automatic_deletion: bool = True
    days: int = 30


@dataclass(frozen=True)
class LocalDataSummary:
    files: int
    bytes: int
    bank_download_files: int
    browser_profile_files: int
    log_files: int
    temporary_files: int


def load_log_retention(path: str | Path | None = None) -> LogRetention:
    settings_path = Path(path or LOG_RETENTION_PATH).expanduser()
    try:
        value = json.loads(settings_path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValueError

        days = int(value.get("days", 30))
        enabled = value.get("automatic_deletion", True)
        if not isinstance(enabled, bool) or not 3 <= days <= 3650:
            raise ValueError

        return LogRetention(enabled, days)
    except (OSError, ValueError, TypeError, OverflowError):
        return LogRetention()


def save_log_retention(settings: LogRetention, path: str | Path | None = None) -> Path:
    if not 3 <= settings.days <= 3650:
        raise ValueError("Log retention must be between 3 and 3,650 days.")

    settings_path = Path(path or LOG_RETENTION_PATH).expanduser()
    settings_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with TemporaryDirectory(prefix=".log-retention-", dir=settings_path.parent) as directory:
        temporary = Path(directory) / settings_path.name
        temporary.touch(mode=0o600)
        temporary.write_text(
            json.dumps({"automatic_deletion": settings.automatic_deletion, "days": settings.days}, separators=(",", ":")
            ),
            encoding="utf-8",
        )
        temporary.replace(settings_path)

    return settings_path


def local_data_summary(data_root: str | Path | None = None, active_database: str | Path | None = None
) -> LocalDataSummary:
    root = Path(data_root or DEFAULT_DATA_DIR).expanduser().resolve()
    downloads, profiles, logs = (_file_usage((root / name).rglob("*")) for name in GENERATED_DIRECTORY_NAMES)
    temporary = _file_usage(_temporary_files(root, active_database))
    return LocalDataSummary(downloads[0] + profiles[0] + logs[0] + temporary[0],
        downloads[1] + profiles[1] + logs[1] + temporary[1], downloads[0], profiles[0], logs[0], temporary[0])


def clear_generated_local_data(data_root: str | Path | None = None, active_database: str | Path | None = None
) -> LocalDataSummary:
    """Remove generated data while preserving databases, backups, and settings."""
    root = Path(data_root or DEFAULT_DATA_DIR).expanduser().resolve()
    directories = [root / name for name in GENERATED_DIRECTORY_NAMES]
    temporary = _temporary_files(root, active_database)
    database = Path(active_database).expanduser().resolve() if active_database else None
    for directory in directories:
        if directory.is_symlink():
            raise ValueError(f"Refusing to remove unexpected path: {directory}")

    if database and (any(database.is_relative_to(directory) for directory in directories) or database in temporary):
        raise ValueError("Move the active database out of the generated data locations before clearing them.")

    before = local_data_summary(root, active_database)
    for directory in directories:
        if directory.is_dir():
            shutil.rmtree(directory)

    for path in temporary:
        if path.is_file() or path.is_symlink():
            path.unlink()

    return before


def _temporary_files(root: Path, active_database: str | Path | None) -> tuple[Path, ...]:
    paths = [root / name for name in GENERATED_FILE_NAMES]
    paths.extend(root.glob(".*.undo.db"))
    if active_database:
        database = Path(active_database).expanduser().resolve()
        undo = database.with_name(f".{database.name}.undo.db")
        paths.append(undo)

    return tuple(dict.fromkeys(path.absolute() for path in paths))


def _file_usage(paths: Iterable[Path]) -> tuple[int, int]:
    count = size = 0
    for path in paths:
        try:
            info = path.stat()
        except OSError:
            continue

        if S_ISREG(info.st_mode):
            count += 1
            size += info.st_size

    return count, size
