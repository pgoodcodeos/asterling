from __future__ import annotations

import gzip
import logging
import os
import stat
import sys
from datetime import datetime, timedelta
from types import SimpleNamespace

import asterling_finance.error_reporting as error_reporting
from asterling_finance.error_reporting import (LOGGER_NAME, LogMaintenanceReport, configure_logging,
    install_exception_hook, maintain_logs, report_exception)
from asterling_finance.local_data import LogRetention
from tests.unittest_support import make_load_tests


def test_errors_are_written_to_the_application_log(tmp_path):
    path = configure_logging(tmp_path)
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600

    try:
        raise RuntimeError("diagnostic detail")
    except RuntimeError as exc:
        report_exception("Test operation failed", exc)

    for handler in logging.getLogger(LOGGER_NAME).handlers:
        handler.flush()

    contents = path.read_text(encoding="utf-8")
    assert "Test operation failed: diagnostic detail" in contents
    assert "Traceback" in contents


def test_global_exception_hook_logs_and_notifies(tmp_path):
    path = configure_logging(tmp_path)
    previous_hook = sys.excepthook
    notifications = []
    try:
        install_exception_hook(lambda exception, log: notifications.append((str(exception), log)))
        error = RuntimeError("callback failed")
        sys.excepthook(type(error), error, error.__traceback__)
    finally:
        sys.excepthook = previous_hook

    assert notifications == [("callback failed", path)]
    for handler in logging.getLogger(LOGGER_NAME).handlers:
        handler.flush()

    assert "Unhandled application error: callback failed" in path.read_text(encoding="utf-8")


def test_windows_skips_posix_permission_changes(monkeypatch):
    class PermissionProbe:
        @staticmethod
        def chmod(_mode):
            raise AssertionError("chmod must not be called on Windows")

    monkeypatch.setattr(error_reporting, "os", SimpleNamespace(name="nt"))
    error_reporting._restrict_permissions(PermissionProbe(), 0o600)


def test_old_logs_are_compressed_and_expired_logs_are_deleted(tmp_path):
    now = datetime(2026, 7, 26, 12, 0).timestamp()
    three_days_old = now - timedelta(days=3).total_seconds()
    forty_days_old = now - timedelta(days=40).total_seconds()
    active = tmp_path / "asterling.log"
    rotated = tmp_path / "asterling.log.1"
    expired = tmp_path / "asterling.log.ancient"
    active.write_text("active history", encoding="utf-8")
    rotated.write_text("rotated history", encoding="utf-8")
    expired.write_text("expired history", encoding="utf-8")
    os.utime(active, (three_days_old, three_days_old))
    os.utime(rotated, (three_days_old, three_days_old))
    os.utime(expired, (forty_days_old, forty_days_old))

    report = maintain_logs(tmp_path, LogRetention(True, 30), now=now)

    assert report == LogMaintenanceReport(2, 1)
    assert not active.exists()
    assert not rotated.exists()
    assert not expired.exists()
    archives = sorted(tmp_path.glob("*.gz"))
    assert len(archives) == 2
    assert sorted(gzip.open(path, "rt").read() for path in archives) == ["active history", "rotated history"]


def test_disabling_log_deletion_still_compresses_old_logs(tmp_path):
    now = datetime(2026, 7, 26, 12, 0).timestamp()
    old = tmp_path / "asterling.log.1"
    old.write_text("keep compressed", encoding="utf-8")
    modified = now - timedelta(days=90).total_seconds()
    os.utime(old, (modified, modified))

    report = maintain_logs(tmp_path, LogRetention(False, 30), now=now)

    assert report == LogMaintenanceReport(1, 0)
    assert not old.exists()
    assert (tmp_path / "asterling.log.1.gz").is_file()


def test_log_compression_never_overwrites_an_existing_archive(tmp_path):
    now = datetime(2026, 7, 26, 12, 0).timestamp()
    modified = now - timedelta(days=3).total_seconds()
    old = tmp_path / "asterling.log.1"
    archive = tmp_path / "asterling.log.1.gz"
    old.write_text("new history", encoding="utf-8")
    with gzip.open(archive, "wt") as output:
        output.write("existing history")

    os.utime(old, (modified, modified))
    os.utime(archive, (modified, modified))

    report = maintain_logs(tmp_path, LogRetention(False, 30), now=now)

    assert report == LogMaintenanceReport(1, 0)
    assert gzip.open(archive, "rt").read() == "existing history"
    assert gzip.open(tmp_path / "asterling.log.1.2.gz", "rt").read() == "new history"


load_tests = make_load_tests(globals())
