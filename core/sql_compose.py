"""A small stand-in for ``psycopg2.sql`` that composes plain SQL text.

Code moved from the plugin into core keeps its ``pgsql.SQL(...).format(...)``
style, but every piece is already a ``str`` (a subclass), so the result can
be handed straight to psycopg2 (the plugin's DB wrapper) or psycopg 3 (the
web site). Identifiers are double-quoted like :func:`core.sql_runner.ident`,
literals quoted for the simple types used here, and ``%s`` placeholders are
left for the driver.

Usage::

    from .sql_compose import pgsql
    q = pgsql.SQL("SELECT {cols} FROM {schema}.{tbl} WHERE x = %s").format(
        cols=pgsql.SQL(', ').join(pgsql.Identifier(c) for c in cols),
        schema=pgsql.Identifier('plant'), tbl=pgsql.Identifier(table))
    db.execute_and_return(q, params=(1,))

A ``psycopg2.sql`` object passed in from plugin code (e.g. a ``where=``
argument) is rendered too, by its ``string``/``strings``/``seq`` attributes.
"""
import string as _string
import types

from .sql_runner import ident


def _text(part):
    if isinstance(part, str):
        return str.__str__(part)
    if hasattr(part, 'strings'):          # psycopg2.sql.Identifier
        return '.'.join(ident(s) for s in part.strings)
    if hasattr(part, 'string'):           # psycopg2.sql.SQL
        return part.string
    if hasattr(part, 'seq'):              # psycopg2.sql.Composed
        return ''.join(_text(p) for p in part.seq)
    if hasattr(part, 'wrapped'):          # psycopg2.sql.Literal
        return Literal(part.wrapped)
    raise TypeError('cannot compose {!r}'.format(part))


class SQL(str):
    """A piece of SQL text; ``format``/``join``/``+`` give more of it."""

    def format(self, *args, **kwargs):
        out = []
        auto = 0
        for literal, name, spec, conv in _string.Formatter().parse(str.__str__(self)):
            out.append(literal)
            if name is None:
                continue
            if spec or conv:
                raise ValueError('no format specs in SQL templates')
            if name == '':
                value = args[auto]
                auto += 1
            elif name.isdigit():
                value = args[int(name)]
            else:
                value = kwargs[name]
            out.append(_text(value))
        return SQL(''.join(out))

    def join(self, seq):
        return SQL(str.__str__(self).join(_text(p) for p in seq))

    def __add__(self, other):
        return SQL(str.__str__(self) + _text(other))

    def __radd__(self, other):
        return SQL(_text(other) + str.__str__(self))

    def as_string(self, _context=None):
        return str.__str__(self)


def Identifier(*strings):  # noqa: N802 - mirrors psycopg2.sql.Identifier
    return SQL('.'.join(ident(s) for s in strings))


def Literal(value):  # noqa: N802 - mirrors psycopg2.sql.Literal
    if value is None:
        return SQL('NULL')
    if isinstance(value, bool):
        return SQL('true' if value else 'false')
    if isinstance(value, (int, float)):
        return SQL(repr(value))
    return SQL("'" + str(value).replace("'", "''") + "'")


def Placeholder():  # noqa: N802
    return SQL('%s')


# ``from .sql_compose import pgsql`` reads like ``from psycopg2 import sql as pgsql``.
pgsql = types.SimpleNamespace(SQL=SQL, Identifier=Identifier, Literal=Literal,
                              Placeholder=Placeholder, Composed=SQL)
