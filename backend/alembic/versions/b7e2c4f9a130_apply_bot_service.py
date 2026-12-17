"""apply bot service: pause-before-submit per company, bot heartbeat

Revision ID: b7e2c4f9a130
Revises: e5b8a3c7d912
Create Date: 2026-12-17 04:50:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b7e2c4f9a130'
down_revision: Union[str, Sequence[str], None] = 'e5b8a3c7d912'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('prep_companies', sa.Column('bot_pause', sa.Boolean(), server_default=sa.true(), nullable=False))
    op.create_table(
        'prep_bot',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('last_seen', sa.DateTime(timezone=True), nullable=False),
        sa.Column('host', sa.String(length=128), nullable=False),
        sa.Column('version', sa.String(length=32), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('prep_bot')
    op.drop_column('prep_companies', 'bot_pause')
