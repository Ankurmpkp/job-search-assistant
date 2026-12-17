"""re-read the Microsoft "itar" drops once more

A run on the old revision during the PR 5 deploy re-dropped them with the old check.


Revision ID: e5b8a3c7d912
Revises: c2d9f4a61e07
Create Date: 2026-12-17 04:30:00

"""
from typing import Sequence, Union

from alembic import op


revision: str = 'e5b8a3c7d912'
down_revision: Union[str, Sequence[str], None] = 'c2d9f4a61e07'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("DELETE FROM prep_seen WHERE outcome LIKE 'requires itar%' OR outcome LIKE 'requires us person%'")


def downgrade() -> None:
    pass
