"""Tests for log file rotation"""
import logging
import logging.handlers
import os
import subprocess
import sys

import logger as momalogger


def test_rotation_defaults(monkeypatch):
    monkeypatch.delenv("LOG_MAX_MB", raising=False)
    monkeypatch.delenv("LOG_BACKUPS", raising=False)
    assert momalogger.rotation_settings() == (10 * 1024 * 1024, 5)


def test_rotation_from_env(monkeypatch):
    monkeypatch.setenv("LOG_MAX_MB", "2")
    monkeypatch.setenv("LOG_BACKUPS", "3")
    assert momalogger.rotation_settings() == (2 * 1024 * 1024, 3)


def test_bad_env_falls_back(monkeypatch):
    monkeypatch.setenv("LOG_MAX_MB", "lots")
    monkeypatch.setenv("LOG_BACKUPS", "-4")
    assert momalogger.rotation_settings() == (10 * 1024 * 1024, 0)


def test_loggers_share_one_rotating_handler(tmp_path, monkeypatch):
    monkeypatch.setenv("LOG_MAX_MB", "1")
    monkeypatch.setenv("LOG_BACKUPS", "2")
    path = str(tmp_path / "app.log")
    a = momalogger.setup_logger("test.rot.a", log_file=path)
    b = momalogger.setup_logger("test.rot.b", log_file=path)
    handler_a = [h for h in a.handlers if isinstance(h, logging.handlers.RotatingFileHandler)]
    handler_b = [h for h in b.handlers if isinstance(h, logging.handlers.RotatingFileHandler)]
    assert len(handler_a) == 1 and handler_a == handler_b
    assert handler_a[0].maxBytes == 1024 * 1024 and handler_a[0].backupCount == 2


def test_file_is_rotated_and_capped(tmp_path, monkeypatch):
    monkeypatch.setenv("LOG_MAX_MB", "1")
    monkeypatch.setenv("LOG_BACKUPS", "2")
    path = tmp_path / "big.log"
    log = momalogger.setup_logger("test.rot.big", log_file=str(path))
    log.removeHandler(next(h for h in log.handlers if not isinstance(h, logging.handlers.RotatingFileHandler)))
    line = "x" * 1000
    for _ in range(4000):  # ~4 MB
        log.info(line)
    names = sorted(os.listdir(tmp_path))
    assert names == ["big.log", "big.log.1", "big.log.2"]
    assert all(os.path.getsize(tmp_path / n) <= 1024 * 1024 + 2000 for n in names)


def test_monitor_logs_to_its_own_file(tmp_path):
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = {k: v for k, v in os.environ.items() if k != "MOMAMOUSE_LOG_FILE"}
    env["CONFIG_DIR"] = str(tmp_path)
    code = ("import sys; sys.argv=['x']; import runpy, logger;"
            "runpy.run_path('scripts/transfer_monitor.py', run_name='not_main');"
            "print(logger.default_log_file())")
    out = subprocess.run([sys.executable, "-c", code], cwd=root, env=env, capture_output=True, text=True, timeout=60)
    assert out.stdout.strip().splitlines()[-1] == str(tmp_path / "transfer_monitor.log"), out.stderr


# Log Level setting

import pytest


@pytest.fixture
def restore_level():
    before = momalogger._level
    yield
    momalogger._level = before
    for name in momalogger._names:
        logging.getLogger(name).setLevel(before)


def test_loggers_follow_the_log_level_setting(tmp_path, restore_level):
    path = str(tmp_path / "app.log")
    assert momalogger.set_log_level("info")
    old = momalogger.setup_logger("test.level.old", log_file=path)
    old.debug("hidden debug line")
    old.info("visible info line")

    assert momalogger.set_log_level("DEBUG")
    new = momalogger.setup_logger("test.level.new", log_file=path)
    assert old.level == new.level == logging.DEBUG
    old.debug("debug line now shown")

    assert momalogger.set_log_level(" info ")
    assert old.level == new.level == logging.INFO
    for handler in old.handlers:
        handler.flush()
    text = open(path, encoding="utf-8").read()
    assert "visible info line" in text and "debug line now shown" in text and "hidden debug line" not in text


@pytest.mark.parametrize("value", [None, "", "verbose", 10])
def test_unknown_log_levels_change_nothing(value, restore_level):
    momalogger.set_log_level("info")
    assert momalogger.set_log_level(value) is False
    assert momalogger._level == logging.INFO


def test_a_fixed_level_is_kept(tmp_path, restore_level):
    fixed = momalogger.setup_logger("test.level.fixed", log_file=str(tmp_path / "x.log"), level=logging.WARNING)
    momalogger.set_log_level("debug")
    assert fixed.level == logging.WARNING


def test_saving_settings_applies_the_log_level(tmp_path, monkeypatch, restore_level):
    import settings as settings_module
    monkeypatch.setattr(settings_module.SettingsDB, "DB", str(tmp_path / "settings.db"))
    sdb = settings_module.SettingsDB()
    momalogger.set_log_level("info")
    current = {}
    for table in sdb.table_names:
        current |= sdb.get_settings(table)
    sdb.update_settings(dict(current, log_level="debug"))
    assert momalogger._level == logging.DEBUG
    assert logging.getLogger("settings").level == logging.DEBUG


def test_info_is_the_default(tmp_path):
    code = ("import logging, logger as m; l = m.setup_logger('x', log_file=%r); "
            "print(l.level == logging.INFO)" % str(tmp_path / "d.log"))
    env = {k: v for k, v in os.environ.items() if k != "LOG_LEVEL"}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env,
                         cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    assert out.stdout.strip() == "True", out.stderr
