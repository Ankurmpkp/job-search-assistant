"""rescore postings the daily prep dropped for low fit

The first fit scoring scored postings that name no skills (or list "Java, C++ or C#") far too low,
so forget those decisions; the next run scores them again under the fixed rules.

Revision ID: a7c1e5d20b44
Revises: 3f666e58f8d1
Create Date: 2026-12-17 04:00:00

"""
from typing import Sequence, Union

from alembic import op


revision: str = 'a7c1e5d20b44'
down_revision: Union[str, Sequence[str], None] = '3f666e58f8d1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("DELETE FROM prep_seen WHERE outcome LIKE 'fit %'")


def downgrade() -> None:
    pass
