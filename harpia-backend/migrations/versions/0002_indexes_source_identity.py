"""Install indexes on legacy tables and assign immutable source identities."""

import uuid

from alembic import op
from sqlalchemy import inspect, text

revision = "0002_indexes_source_identity"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    columns = {column["name"] for column in inspect(connection).get_columns("monitored_groups")}
    if "source_token" not in columns:
        op.execute("ALTER TABLE monitored_groups ADD COLUMN source_token VARCHAR(32)")
    for (group_id,) in connection.execute(
        text("SELECT id FROM monitored_groups WHERE source_token IS NULL")
    ):
        connection.execute(
            text("UPDATE monitored_groups SET source_token = :token WHERE id = :id"),
            {"token": uuid.uuid4().hex, "id": group_id},
        )
    op.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_watchlist_value_lower ON watchlist (lower(value))")
    op.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_monitored_groups_normalized_name ON monitored_groups (lower(ltrim(name, '@')))")
    op.execute("CREATE INDEX IF NOT EXISTS ix_alerts_received_at ON alerts (received_at)")
    op.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_monitored_groups_source_token ON monitored_groups (source_token)")


def downgrade():
    raise RuntimeError("This migration is irreversible to protect source identities.")
