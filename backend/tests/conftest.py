"""Pytest：临时 SQLite + Flask app_context。"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

import pytest
from flask import Flask

from app.config import config as settings


def pytest_configure(config: pytest.Config) -> None:
    # Tests may import app.core during collection, before any fixture runs.
    resources = ExitStack()
    config.add_cleanup(resources.close)
    log_dir = resources.enter_context(TemporaryDirectory(prefix="video-factory-test-logs-"))
    overrides = resources.enter_context(pytest.MonkeyPatch.context())
    overrides.setattr(settings, "log_dir", Path(log_dir))


@pytest.fixture(scope="session")
def empty_database(tmp_path_factory: pytest.TempPathFactory) -> Path:
    from app.repositories.schema import apply_schema

    path = tmp_path_factory.mktemp("schema") / "empty.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.row_factory = sqlite3.Row
        apply_schema(conn)
        conn.commit()
    return path


@pytest.fixture
def app_ctx(tmp_path: Path, empty_database: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Flask]:
    db_path = tmp_path / "test.db"
    copyfile(empty_database, db_path)
    monkeypatch.setattr(settings, "sqlite_path", db_path)
    # A test that reloads settings can restore the default log path before the first app import.
    monkeypatch.setattr(settings, "log_dir", tmp_path / "logs")
    from app.core import create_app
    from app.repositories import database
    from app.repositories.db_obj import db

    monkeypatch.setattr(database, "_app", database._app)
    app = create_app()
    with app.app_context():
        engine = db.engine
        try:
            yield app
        finally:
            db.session.remove()
            engine.dispose()


@pytest.fixture
def caplog(caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> pytest.LogCaptureFixture:
    # Production loggers use dedicated handlers, while pytest captures the root logger.
    for namespace in ("app", "worker"):
        monkeypatch.setattr(logging.getLogger(namespace), "propagate", True)
    return caplog


@pytest.fixture
def noop_atomic(monkeypatch):
    from app.repositories import sql_exec as sql_exec_module

    original = sql_exec_module.atomic

    @contextmanager
    def _noop():
        yield

    monkeypatch.setattr(sql_exec_module, "atomic", _noop)
    monkeypatch.setattr(sql_exec_module, "commit", lambda: None)
    monkeypatch.setattr(sql_exec_module, "rollback", lambda: None)

    import sys

    for mod in sys.modules.values():
        if mod is not None and getattr(mod, "atomic", None) is original:
            monkeypatch.setattr(mod, "atomic", _noop, raising=False)
