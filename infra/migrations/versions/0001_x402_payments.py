"""x402 facilitator settlement store (Phase 4).

Revision ID: 0001
Revises:
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None


def upgrade() -> None:
    op.create_table(
        "x402_payments",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("payload_hash", sa.Text(), nullable=False),
        sa.Column("network", sa.Text(), nullable=False),
        sa.Column("method", sa.Text(), nullable=False),
        sa.Column("asset", sa.Text(), nullable=False),
        sa.Column("payer", sa.Text(), nullable=False),
        sa.Column("pay_to", sa.Text(), nullable=False),
        sa.Column("amount", sa.Numeric(78, 0), nullable=False),
        sa.Column("nonce", sa.Text(), nullable=False),
        sa.Column("valid_before", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("tx_to", sa.Text(), nullable=False),
        sa.Column("calldata", sa.Text(), nullable=False),
        sa.Column("tx_hash", sa.Text()),
        sa.Column("tx_hashes", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("tx_nonce", sa.BigInteger()),
        sa.Column("max_fee_per_gas", sa.Numeric(78, 0)),
        sa.Column("max_priority_fee_per_gas", sa.Numeric(78, 0)),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_reason", sa.Text()),
        sa.Column("block_number", sa.BigInteger()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "status IN ('settling', 'submitted', 'settled', 'failed')", name="x402_payments_status"
        ),
        sa.CheckConstraint("amount >= 0", name="x402_payments_amount"),
    )
    op.create_index("x402_payments_unfinished", "x402_payments", ["status", "updated_at"])
    op.create_index("x402_payments_payer", "x402_payments", ["payer", "created_at"])


def downgrade() -> None:
    op.drop_table("x402_payments")
