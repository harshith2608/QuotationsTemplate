"""leads: when to call them (the "Connect with us" form: a day and morning / afternoon / evening)

Safe to run after deploy: until it runs, the form works and just doesn't store it.

Revision ID: c6e2a8f0d4b1
Revises: a3d7e1f5b9c2
Create Date: 2026-12-14 15:00:00

"""
from alembic import op
import sqlalchemy as sa


revision = 'c6e2a8f0d4b1'
down_revision = 'a3d7e1f5b9c2'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('leads', schema=None) as batch_op:
        batch_op.add_column(sa.Column('call_time', sa.Text(), nullable=True))


def downgrade():
    with op.batch_alter_table('leads', schema=None) as batch_op:
        batch_op.drop_column('call_time')
