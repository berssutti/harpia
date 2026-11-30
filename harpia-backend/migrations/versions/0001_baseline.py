"""Baseline existing Harpia databases and install functional indexes.

Revision ID: 0001_baseline
Revises:
"""

from alembic import op
from sqlalchemy import inspect, text
import re

import models

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None


def _check_normalized_duplicates(connection, table, expression, label):
    if table not in inspect(connection).get_table_names():
        return
    duplicates = connection.execute(
        text(
            f"SELECT MIN(id) AS first_id, MAX(id) AS last_id "
            f"FROM {table} GROUP BY {expression} HAVING COUNT(*) > 1 LIMIT 5"
        )
    ).all()
    if duplicates:
        examples = ", ".join(f"{row.first_id}/{row.last_id}" for row in duplicates)
        raise RuntimeError(
            f"Migration stopped: duplicate normalized {label} values exist "
            f"({examples}). Resolve these rows, then restart the backend."
        )


def _normalize_legacy_cpfs(connection):
    if "watchlist" not in inspect(connection).get_table_names():
        return
    rows = connection.execute(
        text("SELECT id, value FROM watchlist WHERE lower(target_type) = 'cpf'")
    ).all()
    seen = {}
    updates = []
    for row in rows:
        raw_value = row.value
        if re.fullmatch(r"(?:\d{11}|\d{3}\.\d{3}\.\d{3}-\d{2})", raw_value) is None:
            continue
        normalized = re.sub(r"\D", "", raw_value)
        if normalized in seen:
            raise RuntimeError(
                "Migration stopped: CPF targets "
                f"{seen[normalized]} and {row.id} normalize to the same value "
                "Resolve the duplicate, then restart the backend."
            )
        seen[normalized] = row.id
        if normalized != raw_value:
            updates.append({"id": row.id, "value": normalized})
    if updates:
        connection.execute(
            text("UPDATE watchlist SET value = :value WHERE id = :id"),
            updates,
        )


def upgrade():
    connection = op.get_bind()
    _check_normalized_duplicates(
        connection, "watchlist", "lower(value)", "watchlist"
    )
    _check_normalized_duplicates(
        connection,
        "monitored_groups",
        "lower(ltrim(name, '@'))",
        "group",
    )
    _normalize_legacy_cpfs(connection)

    # create_all is safe for this baseline: it creates absent tables and indexes
    # while leaving populated tables untouched. The explicit column addition
    # below upgrades the pre-migration retention_settings table.
    models.Base.metadata.create_all(bind=connection)
    columns = {
        column["name"]
        for column in inspect(connection).get_columns("retention_settings")
    }
    if "enabled" not in columns:
        op.execute(
            "ALTER TABLE retention_settings "
            "ADD COLUMN enabled BOOLEAN NOT NULL DEFAULT 1"
        )
    group_columns = {
        column["name"]
        for column in inspect(connection).get_columns("monitored_groups")
    }
    if "resolved_chat_id" not in group_columns:
        op.execute(
            "ALTER TABLE monitored_groups ADD COLUMN resolved_chat_id VARCHAR(64)"
        )


def downgrade():
    raise RuntimeError(
        "The baseline migration is intentionally irreversible to protect stored data."
    )
