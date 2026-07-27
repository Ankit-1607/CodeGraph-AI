"""Verifies hand-written migrations match the ORM metadata (no drift) on SQLite."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

from packages.storage.models import Base

ROOT = Path(__file__).resolve().parents[2]


def test_migrations_create_all_orm_tables_and_columns(tmp_path: Path, monkeypatch) -> None:
    db = tmp_path / "mig.db"
    monkeypatch.setenv("ALEMBIC_DATABASE_URL", f"sqlite:///{db}")
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations" / "alembic"))
    command.upgrade(cfg, "head")

    engine = create_engine(f"sqlite:///{db}")
    inspector = inspect(engine)
    migrated_tables = set(inspector.get_table_names()) - {"alembic_version"}
    orm_tables = set(Base.metadata.tables)
    assert migrated_tables == orm_tables, migrated_tables ^ orm_tables
    for table in orm_tables:
        migrated_cols = {c["name"] for c in inspector.get_columns(table)}
        orm_cols = {c.name for c in Base.metadata.tables[table].columns}
        assert migrated_cols == orm_cols, (table, migrated_cols ^ orm_cols)

    command.downgrade(cfg, "base")
    assert set(inspect(create_engine(f"sqlite:///{db}")).get_table_names()) <= {"alembic_version"}
