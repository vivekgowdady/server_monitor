"""Enable TimescaleDB when the server has it installed.

Metrics hypertables come in a later milestone. On a plain PostgreSQL server
(e.g. local Windows install) this only logs a notice, so dev still works.

Revision ID: 0001
Revises:
Create Date: 2026-12-01
"""
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_available_extensions WHERE name = 'timescaledb') THEN
                BEGIN
                    CREATE EXTENSION IF NOT EXISTS timescaledb;
                EXCEPTION WHEN OTHERS THEN
                    -- e.g. installed but missing from shared_preload_libraries
                    RAISE NOTICE 'timescaledb could not be enabled: %', SQLERRM;
                END;
            ELSE
                RAISE NOTICE 'timescaledb is not installed on this server; skipping';
            END IF;
        END $$;
    """)


def downgrade() -> None:
    # Dropping the extension would drop every hypertable; never do it implicitly.
    pass
