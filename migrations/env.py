"""Rehearsal fixture. Only accept an existing, explicitly supplied connection."""

from alembic import context

context.configure(connection=context.config.attributes["connection"])
with context.begin_transaction():
    context.run_migrations()
