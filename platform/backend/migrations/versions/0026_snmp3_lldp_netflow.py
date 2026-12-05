"""SNMP v3 settings and LLDP neighbours on SNMP devices; NetFlow top talkers.

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-05
"""
import sqlalchemy as sa
from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("snmp_devices", sa.Column("snmp_version", sa.String(3), nullable=False, server_default="2c"))
    op.add_column("snmp_devices", sa.Column("snmp_v3", sa.JSON))
    op.add_column("snmp_devices", sa.Column("lldp_neighbors", sa.JSON))
    op.add_column("snmp_devices", sa.Column("lldp_at", sa.DateTime(timezone=True)))
    op.create_table(
        "netflow_talkers",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("exporter", sa.String(45), nullable=False),
        sa.Column("src", sa.String(45), nullable=False),
        sa.Column("dst", sa.String(45), nullable=False),
        sa.Column("proto", sa.Integer, nullable=False),
        sa.Column("port", sa.Integer, nullable=False),
        sa.Column("bytes", sa.BigInteger, nullable=False),
        sa.Column("packets", sa.BigInteger, nullable=False),
        sa.Column("flows", sa.Integer, nullable=False),
    )
    op.create_index("ix_netflow_talkers_exporter_ts", "netflow_talkers", ["exporter", "ts"])
    op.create_index("ix_netflow_talkers_ts", "netflow_talkers", ["ts"])


def downgrade() -> None:
    op.drop_index("ix_netflow_talkers_ts", "netflow_talkers")
    op.drop_index("ix_netflow_talkers_exporter_ts", "netflow_talkers")
    op.drop_table("netflow_talkers")
    op.drop_column("snmp_devices", "lldp_at")
    op.drop_column("snmp_devices", "lldp_neighbors")
    op.drop_column("snmp_devices", "snmp_v3")
    op.drop_column("snmp_devices", "snmp_version")
