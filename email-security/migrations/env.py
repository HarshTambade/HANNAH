from __future__ import annotations

from alembic import context

from hannah_email_security.config import get_config
from hannah_email_security.db.models import Base, UtcDateTime
from hannah_email_security.db.session import make_engine

url = context.config.attributes.get("url") or get_config().database_url.get_secret_value()

if context.is_offline_mode():
    raise SystemExit("Offline migrations aren't supported: run against the database.")


def render_item(kind, item, autogen_context):
    return "sa.DateTime(timezone=True)" if kind == "type" and isinstance(item, UtcDateTime) else False


engine = make_engine(url)
with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata, render_as_batch=connection.dialect.name == "sqlite", render_item=render_item, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()
engine.dispose()
