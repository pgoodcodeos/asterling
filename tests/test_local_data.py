from __future__ import annotations

from asterling_finance.local_data import (LogRetention, clear_generated_local_data, load_log_retention,
    local_data_summary, save_log_retention)
from tests.unittest_support import make_load_tests, raises


def test_log_retention_settings_default_validate_and_round_trip(tmp_path):
    path = tmp_path / "settings/log-retention.json"
    assert load_log_retention(path) == LogRetention(True, 30)

    saved = save_log_retention(LogRetention(False, 90), path)

    assert saved == path
    assert load_log_retention(path) == LogRetention(False, 90)
    with raises(ValueError, match="between 3 and 3,650"):
        save_log_retention(LogRetention(True, 2), path)


def test_invalid_or_non_object_log_retention_settings_use_defaults(tmp_path):
    path = tmp_path / "log-retention.json"
    for value in ("null", "[]", '{"days": 1e999}'):
        path.write_text(value, encoding="utf-8")
        assert load_log_retention(path) == LogRetention()


def test_generated_local_data_clear_preserves_databases_backups_and_settings(tmp_path):
    root = tmp_path / ".asterling"
    database = root / "finance.db"
    database.parent.mkdir()
    database.write_bytes(b"database")
    backup = root / "backups/finance-20260726.db"
    backup.parent.mkdir()
    backup.write_bytes(b"backup")
    browser_setting = root / "browser.json"
    browser_setting.write_text('{"mode":"disabled"}', encoding="utf-8")
    retention_setting = root / "log-retention.json"
    retention_setting.write_text('{"days":30}', encoding="utf-8")

    generated = (root / "bank_downloads/ally/statement.qfx", root / "browser_profiles/ally-1/Default/Preferences",
        root / "logs/asterling.log", root / "launcher.log", root / ".finance.db.undo.db")
    for path in generated:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"generated")

    external_database = tmp_path / "Documents/household.db"
    external_database.parent.mkdir()
    external_database.write_bytes(b"external database")
    external_undo = external_database.with_name(".household.db.undo.db")
    external_undo.write_bytes(b"undo")

    summary = local_data_summary(root, external_database)
    removed = clear_generated_local_data(root, external_database)

    assert summary == removed
    assert summary.files == 6
    assert summary.bank_download_files == 1
    assert summary.browser_profile_files == 1
    assert summary.log_files == 1
    assert summary.temporary_files == 3
    assert all(not path.exists() for path in (*generated, external_undo))
    assert database.read_bytes() == b"database"
    assert backup.read_bytes() == b"backup"
    assert browser_setting.is_file()
    assert retention_setting.is_file()
    assert external_database.read_bytes() == b"external database"


def test_generated_data_cleanup_refuses_to_delete_active_database(tmp_path):
    log_directory = tmp_path / "logs"
    log_directory.mkdir()
    database = log_directory / "books.db"
    database.write_bytes(b"books")
    launcher_log = tmp_path / "launcher.log"
    launcher_log.write_text("log", encoding="utf-8")

    with raises(ValueError, match="active database"):
        clear_generated_local_data(tmp_path, database)

    assert database.read_bytes() == b"books"
    assert launcher_log.is_file()


load_tests = make_load_tests(globals())
