from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

import app.models.audit  # noqa: F401
import app.models.automation  # noqa: F401
import app.models.backup  # noqa: F401
import app.models.check  # noqa: F401
import app.models.dbhealth  # noqa: F401
import app.models.cloud  # noqa: F401
import app.models.incident  # noqa: F401
import app.models.log  # noqa: F401
import app.models.oncall  # noqa: F401
import app.models.network  # noqa: F401
import app.models.security  # noqa: F401
import app.models.slo  # noqa: F401
import app.models.trace  # noqa: F401
import app.models.virtualization  # noqa: F401
import app.models.user  # noqa: F401
from app.core.config import get_settings
from app.core.db import Base

config = context.config
if config.config_file_name:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

# The legacy Flask app owns its tables (webapp_users, machine_registry,
# machine_*, alert_*, dvr_*, dbmon_*, app_settings ...). Never let
# autogenerate drop or alter them.
VERSION_TABLE = "alembic_version_platform"


def include_object(obj, name, type_, reflected, compare_to):
    if type_ == "table":
        if obj.info.get("legacy"):
            return False
        if reflected and compare_to is None:  # exists in DB, not in our models
            return False
    return True


def run_migrations_offline():
    context.configure(url=get_settings().database_url, target_metadata=target_metadata,
                      literal_binds=True, version_table=VERSION_TABLE,
                      include_object=include_object)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online():
    engine = create_engine(get_settings().database_url, poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata,
                          version_table=VERSION_TABLE, include_object=include_object)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
