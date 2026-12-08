"""Archived fields: fields the farm no longer farms (sold, rented out,
merged) but whose history should stay.

An archived field keeps its row in ``public.fields`` and all its data; it
is only left out of the lists where new work is chosen - the field
pickers, the map, the crop rotation. The list of archived fields lives in
the farm's own database (``public.archived_fields``), so the plugin and
the web site agree.

Every function takes a runner (core/sql_runner.py).
"""
from .sql_runner import ident

TABLE = 'archived_fields'
_T = 'public.' + ident(TABLE)


def ensure_table(db):
    db.run("CREATE TABLE IF NOT EXISTS " + _T + " ("
           " field_name text PRIMARY KEY,"
           " archived_at timestamptz NOT NULL DEFAULT now(),"
           " archived_by text)")


def archived(db) -> set:
    """The names of the archived fields. Reading never creates the table
    (a farm that never archived a field has none, and a user may lack the
    right to create it)."""
    found = db.rows("SELECT to_regclass(%s)", ('public.' + TABLE,))
    if not found or not found[0][0]:
        return set()
    return {name for (name,) in db.rows("SELECT field_name FROM " + _T)}  # nosec B608


def archive(db, field_name, by=''):
    ensure_table(db)
    db.run("INSERT INTO " + _T + " (field_name, archived_by) VALUES (%s, %s)"  # nosec B608
           " ON CONFLICT (field_name) DO NOTHING", (field_name, by))


def restore(db, field_name):
    if not archived(db):
        return
    db.run("DELETE FROM " + _T + " WHERE field_name = %s", (field_name,))  # nosec B608


def rename(db, old, new):
    """Keeps a renamed field archived under its new name."""
    if not archived(db):
        return
    db.run("UPDATE " + _T + " SET field_name = %s WHERE field_name = %s", (new, old))  # nosec B608


def active(names, archived_names) -> list:
    """``names`` without the archived ones, order kept."""
    return [n for n in names if n not in archived_names]
