"""add bot_config and bot_config_history

Revision ID: b3f7c1d84e20
Revises: c5d2e9a71b3f

The doctor's answers move from data/*.json into the database so an edit goes
live on the next call (no restart, no redeploy).
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op # type: ignore
from sqlalchemy.dialects import postgresql

revision: str = 'b3f7c1d84e20'
down_revision: Union[str, Sequence[str], None] = 'c5d2e9a71b3f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1) the current value of each config file (4 rows: one per file)
    op.create_table(
        'bot_config',
        sa.Column('key', sa.Text(), nullable=False),
        sa.Column('value', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('version', sa.Integer(), server_default='1', nullable=False),
        sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
        sa.Column('updated_by', sa.Text(), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('key'),
    )

    # 2) every save keeps the old value here (who changed what, and what it was before)
    op.create_table(
        'bot_config_history',
        sa.Column('id', sa.BigInteger(), nullable=False),
        sa.Column('key', sa.Text(), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('value', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('changed_by', sa.Text(), nullable=True),
        sa.Column('changed_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_bot_config_history_key'), 'bot_config_history', ['key'], unique=False)


def downgrade() -> None:
    """Local testing only: this deletes the table and its data. Never run it on production."""
    op.drop_index(op.f('ix_bot_config_history_key'), table_name='bot_config_history')
    op.drop_table('bot_config_history')
    op.drop_table('bot_config')