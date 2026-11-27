"""Create tables (idempotent) and the append-only guard on po_events.

Run on every deploy: `python -m app.init_db`. create_all only creates what is
missing, so it is safe to re-run. (For a longer-lived product I would switch
to Alembic migrations; for this scope create_all keeps the moving parts few.)
"""
from sqlalchemy import text

from app import models  # noqa: F401  (registers tables on Base.metadata)
from app.db import Base, engine

APPEND_ONLY_SQL = [
    """
    CREATE OR REPLACE FUNCTION po_events_append_only() RETURNS trigger AS $$
    BEGIN
      RAISE EXCEPTION 'po_events is append-only: % is not allowed', TG_OP;
    END;
    $$ LANGUAGE plpgsql;
    """,
    "DROP TRIGGER IF EXISTS po_events_no_update_delete ON po_events;",
    """
    CREATE TRIGGER po_events_no_update_delete
    BEFORE UPDATE OR DELETE ON po_events
    FOR EACH ROW EXECUTE FUNCTION po_events_append_only();
    """,
]

APPEND_ONLY_SQLITE = [
    """CREATE TRIGGER IF NOT EXISTS po_events_no_update BEFORE UPDATE ON po_events
       BEGIN SELECT RAISE(ABORT, 'po_events is append-only'); END;""",
    """CREATE TRIGGER IF NOT EXISTS po_events_no_delete BEFORE DELETE ON po_events
       BEGIN SELECT RAISE(ABORT, 'po_events is append-only'); END;""",
]


def init_db(eng=engine) -> None:
    Base.metadata.create_all(eng)
    stmts = APPEND_ONLY_SQL if eng.dialect.name == "postgresql" else APPEND_ONLY_SQLITE
    with eng.begin() as conn:
        for s in stmts:
            conn.execute(text(s))


if __name__ == "__main__":
    init_db()
    print("database ready")
