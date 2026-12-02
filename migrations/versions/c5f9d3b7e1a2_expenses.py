"""expenses: money spent on a quotation's job (material, labour, transport…), admins only

Safe to run after deploy: until it runs, the Expenses card stays hidden.

Revision ID: c5f9d3b7e1a2
Revises: b4e8c2a6d0f3
Create Date: 2026-12-02 15:00:00

"""
from alembic import op
import sqlalchemy as sa


revision = 'c5f9d3b7e1a2'
down_revision = 'b4e8c2a6d0f3'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'expenses',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('project_id', sa.Integer(), sa.ForeignKey('projects.id', ondelete='CASCADE'), nullable=False),
        sa.Column('spent_on', sa.Date(), nullable=False),
        sa.Column('amount', sa.Text(), nullable=False),
        sa.Column('category', sa.String(30), nullable=False, server_default='Material'),
        sa.Column('paid_to', sa.Text(), nullable=True),
        sa.Column('mode', sa.String(20), nullable=True),
        sa.Column('note', sa.Text(), nullable=True),
        sa.Column('recorded_by', sa.Integer(), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
        sa.Column('recorded_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_expenses_project_id', 'expenses', ['project_id'])


def downgrade():
    op.drop_index('ix_expenses_project_id', 'expenses')
    op.drop_table('expenses')
