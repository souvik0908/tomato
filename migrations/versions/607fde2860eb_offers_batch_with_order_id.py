"""offers batch_with_order_id

Revision ID: 607fde2860eb
Revises: e1518fe542cc
Create Date: 2026-12-27 15:03:02.538932

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '607fde2860eb'
down_revision: Union[str, Sequence[str], None] = 'e1518fe542cc'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

FK_NAME = 'offers_batch_with_order_id_fkey'


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('offers', sa.Column('batch_with_order_id', sa.Uuid(), nullable=True))
    op.create_foreign_key(
        FK_NAME, 'offers', 'orders', ['batch_with_order_id'], ['id'], ondelete='SET NULL'
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(FK_NAME, 'offers', type_='foreignkey')
    op.drop_column('offers', 'batch_with_order_id')
