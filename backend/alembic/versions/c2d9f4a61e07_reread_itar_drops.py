"""re-read postings dropped for "itar" or "us person"

The clearance check matched "itar" inside "military" (in every Microsoft EEO statement) and
"us person" inside longer words, so forget those drops; the next run reads them again.

Revision ID: c2d9f4a61e07
Revises: 1994ab6fd1fb
Create Date: 2026-12-17 04:30:00

"""
from typing import Sequence, Union

from alembic import op


revision: str = 'c2d9f4a61e07'
down_revision: Union[str, Sequence[str], None] = '1994ab6fd1fb'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("DELETE FROM prep_seen WHERE outcome LIKE 'requires itar%' OR outcome LIKE 'requires us person%'")


def downgrade() -> None:
    pass
