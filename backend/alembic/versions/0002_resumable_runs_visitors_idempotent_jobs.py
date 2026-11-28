"""resumable runs, visitors, idempotent jobs

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-28 12:56:14.764780
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from alembic import op

revision: str = '0002'
down_revision: str | None = '0001'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        'agent_runs', sa.Column('retries', sa.Integer(), nullable=False, server_default='0')
    )
    op.add_column('agent_runs', sa.Column('state', postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.create_index(op.f('ix_agent_runs_created_at'), 'agent_runs', ['created_at'], unique=False)
    op.create_index('uq_agent_runs_one_active', 'agent_runs', ['incident_id'], unique=True, postgresql_where=sa.text("status IN ('queued', 'running')"))
    op.add_column('incidents', sa.Column('visitor_id', sa.String(length=64), nullable=True))
    op.add_column('incidents', sa.Column('client_hash', sa.String(length=64), nullable=True))
    op.create_index(op.f('ix_incidents_client_hash'), 'incidents', ['client_hash'], unique=False)
    op.create_index(op.f('ix_incidents_visitor_id'), 'incidents', ['visitor_id'], unique=False)
    op.add_column('jobs', sa.Column('dedupe_key', sa.String(length=80), nullable=True))
    op.create_unique_constraint('uq_jobs_dedupe_key', 'jobs', ['dedupe_key'])


def downgrade() -> None:
    op.drop_constraint('uq_jobs_dedupe_key', 'jobs', type_='unique')
    op.drop_column('jobs', 'dedupe_key')
    op.drop_index(op.f('ix_incidents_visitor_id'), table_name='incidents')
    op.drop_index(op.f('ix_incidents_client_hash'), table_name='incidents')
    op.drop_column('incidents', 'client_hash')
    op.drop_column('incidents', 'visitor_id')
    op.drop_index('uq_agent_runs_one_active', table_name='agent_runs', postgresql_where=sa.text("status IN ('queued', 'running')"))
    op.drop_index(op.f('ix_agent_runs_created_at'), table_name='agent_runs')
    op.drop_column('agent_runs', 'state')
    op.drop_column('agent_runs', 'retries')
