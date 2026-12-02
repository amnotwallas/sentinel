"""Index bounded retention scans."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_executions_retention",
        "executions",
        ["finished_at", "id"],
        postgresql_where=sa.text("status IN ('completed','failed')"),
    )
    op.create_index("ix_response_artifacts_expiry", "response_artifacts", ["expires_at"])


def downgrade() -> None:
    op.drop_index("ix_response_artifacts_expiry", table_name="response_artifacts")
    op.drop_index("ix_executions_retention", table_name="executions")
