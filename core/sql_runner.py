"""The small database interface the core's storage code runs through, so
the same SQL serves the plugin (its own ``DB`` wrapper, psycopg2) and the
web site (psycopg 3).

A *runner* is any object with

* ``rows(sql, params=None) -> list[tuple]`` and
* ``run(sql, params=None) -> None``.

SQL is plain text with ``%s`` placeholders (``%%`` for a literal ``%``
when there are parameters) and identifiers quoted by :func:`ident`, which
both drivers accept. A statement string with several statements is only
allowed without parameters (psycopg 3 binds parameters server side).
"""


def ident(name) -> str:
    """A quoted SQL identifier."""
    return '"' + str(name).replace('"', '""') + '"'


def qualified(schema, table) -> str:
    return f'{ident(schema)}.{ident(table)}'


class CursorRunner:
    """A runner over a DB-API connection - psycopg2 or psycopg 3. Commits
    are left to the caller."""

    def __init__(self, conn):
        self.conn = conn

    def rows(self, sql, params=None):
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall() if cur.description else []

    def run(self, sql, params=None):
        with self.conn.cursor() as cur:
            cur.execute(sql, params)


def db_rows(result) -> list:
    """A query result as a list of rows - the plugin DB wrapper returns an
    error string instead of rows on failure; that becomes ``[]``."""
    return result if isinstance(result, list) else []


def isfloat(value) -> bool:
    """Whether ``value`` parses as a float."""
    try:
        float(value)
    except (TypeError, ValueError):
        return False
    return True


class DBFacade(CursorRunner):
    """A psycopg 3 connection with the plugin DB wrapper's interface
    (``execute_and_return``/``execute_sql``) *and* a runner's
    (``rows``/``run``), for core code moved from the plugin.

    Like the plugin's wrapper, a failing statement doesn't raise:
    ``execute_and_return`` answers an error string (which
    :func:`db_rows` turns into ``[]``) and ``execute_sql`` returns quietly.
    Each statement runs in a savepoint, so a failure doesn't abort the
    request's transaction. ``errors`` keeps what failed, for logging."""

    ERROR = 'There were an error..'

    def __init__(self, conn):
        super().__init__(conn)
        self.errors = []

    def execute_and_return(self, sql, params=None, return_failure=False, **_kwargs):
        try:
            with self.conn.transaction():
                rows = list(self.rows(sql, params))
        except Exception as e:  # noqa: BLE001 - mirror the plugin wrapper
            self.errors.append(str(e))
            return [False, type(e), e] if return_failure else self.ERROR
        return [True, rows] if return_failure else rows

    def execute_sql(self, sql, params=None, return_failure=False, **_kwargs):
        try:
            with self.conn.transaction():
                self.run(sql, params)
        except Exception as e:  # noqa: BLE001
            self.errors.append(str(e))
            return [False, type(e), e] if return_failure else None
        return [True, 'suc'] if return_failure else None
