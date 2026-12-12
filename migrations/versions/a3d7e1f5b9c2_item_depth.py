"""item depth: a line's depth, shown on the quotation only (app/depth.py), in feet

Safe to run after deploy: until it runs, the Depth box stays hidden.

Revision ID: a3d7e1f5b9c2
Revises: d8a4f2c6e0b9
Create Date: 2026-12-12 12:00:00

"""
from alembic import op
import sqlalchemy as sa


revision = 'a3d7e1f5b9c2'
down_revision = 'd8a4f2c6e0b9'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('items', sa.Column('depth', sa.Float(), nullable=True))


def downgrade():
    op.drop_column('items', 'depth')
