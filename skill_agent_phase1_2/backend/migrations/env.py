from alembic import context
from sqlalchemy import create_engine
from skill_agent_phase1_2.backend.config import Settings

url = Settings.environment().dsn.replace('postgresql://', 'postgresql+psycopg://', 1)
if context.is_offline_mode():
    context.configure(url=url, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
elif context.config.attributes.get('connection') is not None:
    context.configure(connection=context.config.attributes['connection'])
    with context.begin_transaction():
        context.run_migrations()
else:
    with create_engine(url).connect() as connection:
        context.configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()
