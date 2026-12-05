"""item design: a carpentry line's inside design for the Workshop cut list (app/cutlist.py), JSON

Safe to run after deploy: until it runs, Design the inside and the Cut list stay hidden.

Revision ID: d8a4f2c6e0b9
Revises: c5f9d3b7e1a2
Create Date: 2026-12-06 12:00:00

"""
from alembic import op
import sqlalchemy as sa


revision = 'd8a4f2c6e0b9'
down_revision = 'c5f9d3b7e1a2'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('items', sa.Column('design', sa.Text(), nullable=True))


def downgrade():
    op.drop_column('items', 'design')
