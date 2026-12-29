"""add callers, call_messages and caller links

Revision ID: c5d2e9a71b3f
Revises: a7c3e91b5d24
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op # type: ignore

revision: str = 'c5d2e9a71b3f'
down_revision: Union[str, Sequence[str], None] = 'a7c3e91b5d24'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1) the person: one row per phone number
    op.create_table(
        'callers',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('phone', sa.String(length=20), nullable=False),
        sa.Column('name', sa.String(length=200), nullable=True),
        sa.Column('date_of_birth', sa.String(length=20), nullable=True),
        sa.Column('status', sa.String(length=20), server_default='open', nullable=False),
        sa.Column('patient_id', sa.Integer(), nullable=True),
        sa.Column('first_call_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('last_call_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('total_calls', sa.Integer(), server_default='0', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['patient_id'], ['patients.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_callers_phone'), 'callers', ['phone'], unique=True)
    op.create_index(op.f('ix_callers_status'), 'callers', ['status'], unique=False)

    # 2) the conversation: one row per spoken line
    op.create_table(
        'call_messages',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('call_id', sa.String(length=64), nullable=False),
        sa.Column('caller_id', sa.Integer(), nullable=True),
        sa.Column('phone', sa.String(length=20), nullable=False),
        sa.Column('role', sa.String(length=10), nullable=False),
        sa.Column('text', sa.Text(), nullable=False),
        sa.Column('text_en', sa.Text(), nullable=True),
        sa.Column('language', sa.String(length=10), nullable=True),
        sa.Column('seq', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['caller_id'], ['callers.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('call_id', 'seq', name='uq_call_messages_call_seq'),
    )
    op.create_index(op.f('ix_call_messages_call_id'), 'call_messages', ['call_id'], unique=False)
    op.create_index(op.f('ix_call_messages_caller_id'), 'call_messages', ['caller_id'], unique=False)
    op.create_index(op.f('ix_call_messages_phone'), 'call_messages', ['phone'], unique=False)

    # 3) link the old per-call tables to the person (nullable: old rows are filled by the backfill script)
    for table in ('call_logs', 'inbound_inquiries', 'callbacks'):
        op.add_column(table, sa.Column('caller_id', sa.Integer(), nullable=True))
        op.create_foreign_key(f'fk_{table}_caller_id', table, 'callers', ['caller_id'], ['id'])
        op.create_index(op.f(f'ix_{table}_caller_id'), table, ['caller_id'], unique=False)

    # 4) a rolled-up record on the patient
    op.add_column('patients', sa.Column('summary', sa.Text(), nullable=True))
    op.add_column('patients', sa.Column('notes', sa.Text(), nullable=True))
    op.add_column('patients', sa.Column('first_call_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('patients', sa.Column('last_call_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    """Local testing only: this deletes the new tables and their data. Never run it on production."""
    for column in ('last_call_at', 'first_call_at', 'notes', 'summary'):
        op.drop_column('patients', column)
    for table in ('callbacks', 'inbound_inquiries', 'call_logs'):
        op.drop_index(op.f(f'ix_{table}_caller_id'), table_name=table)
        op.drop_constraint(f'fk_{table}_caller_id', table, type_='foreignkey')
        op.drop_column(table, 'caller_id')
    op.drop_table('call_messages')
    op.drop_table('callers')