"""Moves a farm's weather data from the old one-table-per-field-per-year
layout to the three-tables-per-year layout in weather_store.py.

Old tables: ``weather.<check_text(field)>_weather_<year>`` and
``weather.<check_text(field)>_irrigation_events_<year>``.

* The field a table belongs to is found by matching its name prefix
  against ``check_text`` of every field in ``fields``. A table whose
  prefix matches no field (a since-deleted field) is left untouched and
  reported back - nothing is guessed.
* Weather rows are upserted into ``weather.weather_<year>``.
* Irrigation rows are copied as they are, under a ``legacy:`` run key that
  hashes the row's date, mm and geometry - so exact duplicates (repeated
  Raindancer imports, common in the old layout) collapse into one row.
  These rows have no line/time/width; a later "Add from raindancer" for
  the same field and day replaces them with complete runs (see
  weather_store.store_irrigation_run).
* Each old table gets the comment :data:`MIGRATED_COMMENT` after its rows
  are copied - in the same transaction - and is skipped from then on. It
  is *not* dropped: the old tables stay as a fallback until the user
  removes them (:func:`drop_migrated_tables`). An older plugin version
  writing to the same farm recreates its table without the comment, so a
  later run picks that data up again; nothing is double-counted because
  every copy is an upsert.
* The grid (``weather.irrigation_<year>``) is already one table per year
  and is not touched here.

Pure database code (no Qt).
"""
import re

from psycopg2 import sql as pgsql

from ..support_scripts.__init__ import check_text, db_rows
from . import weather_store

__author__ = 'Axel Horteborn'

MIGRATED_COMMENT = 'geodatafarm: migrated to weather_<year>/irrigation_events_<year>'
_LEGACY_PATTERN = re.compile(r'^(?P<prefix>.+)_(?P<kind>weather|irrigation_events)_(?P<year>\d{4})$')


def _legacy_tables(db):
    """``[(table, kind, prefix, year, migrated), ...]`` for every old-layout
    table in the weather schema."""
    rows = db_rows(db.execute_and_return(
        "SELECT c.relname, coalesce(obj_description(c.oid, 'pg_class'), '')"
        " FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = 'weather' AND c.relkind = 'r' ORDER BY c.relname"))
    out = []
    for name, comment in rows:
        match = _LEGACY_PATTERN.match(name)
        if not match:
            continue
        out.append((name, match.group('kind'), match.group('prefix'),
                    int(match.group('year')), comment == MIGRATED_COMMENT))
    return out


def _field_by_prefix(db):
    """``{check_text(field_name): field_name}`` - and the set of prefixes
    two different fields share (those can't be resolved safely). Both the
    current spelling and the pre-2026-11 one (å/ä/ö -> "_", which is what
    every old table was named with) are recognised."""
    mapping, clashes = {}, set()
    for (name,) in db_rows(db.execute_and_return("SELECT field_name FROM fields")):
        for key in {check_text(name), check_text(name, legacy=True)}:
            if key in mapping and mapping[key] != name:
                clashes.add(key)
            mapping[key] = name
    return mapping, clashes


def pending_tables(db):
    """Old-layout tables not migrated yet, as ``(table, kind, field_name or
    None, year)`` - ``field_name`` is None when the table can't be tied to
    exactly one existing field."""
    mapping, clashes = _field_by_prefix(db)
    out = []
    for table, kind, prefix, year, migrated in _legacy_tables(db):
        if migrated:
            continue
        field = None if prefix in clashes else mapping.get(prefix)
        out.append((table, kind, field, year))
    return out


def migrated_tables(db):
    """Old-layout tables already copied over (safe to drop)."""
    return [t for t, _k, _p, _y, migrated in _legacy_tables(db) if migrated]


def _columns(db, table):
    return {r[0] for r in db_rows(db.execute_and_return(
        "SELECT column_name FROM information_schema.columns"
        " WHERE table_schema = 'weather' AND table_name = %s", params=(table,)))}


def _row_years(db, table):
    """Calendar years the old table's rows actually fall in - not always
    just the one in its name: a fetch across New Year stored both years
    under the start year's table."""
    return [int(r[0]) for r in db_rows(db.execute_and_return(pgsql.SQL(
        "SELECT DISTINCT extract(year FROM date_)::int FROM weather.{tbl}"
        " WHERE date_ IS NOT NULL").format(tbl=pgsql.Identifier(table))))]


def _copy_and_mark(db, table, statements, params):
    """Runs every copy statement plus the "migrated" comment as one
    execute_sql call - one transaction, so a table is either fully copied
    and marked, or untouched."""
    statements.append(pgsql.SQL("COMMENT ON TABLE weather.{tbl} IS {c}").format(
        tbl=pgsql.Identifier(table), c=pgsql.Literal(MIGRATED_COMMENT)))
    return db.execute_sql(pgsql.SQL('; ').join(statements), params=tuple(params),
                          return_failure=True)


def _migrate_weather_table(db, table, field_name):
    cols = _columns(db, table)
    def col(name):
        return pgsql.Identifier(name) if name in cols else pgsql.SQL('NULL')
    source = (pgsql.SQL("coalesce(t.source, 'open-meteo')") if 'source' in cols
              else pgsql.Literal('open-meteo'))
    statements, params = [], []
    for year in _row_years(db, table):
        target = weather_store.ensure_weather_table(db, year)
        statements.append(pgsql.SQL(
            "INSERT INTO weather.{target} (field_name, date_, precipitation_mm,"
            " temp_mean_c, et0_mm, source)"
            " SELECT DISTINCT ON (t.date_) %s, t.date_, t.{p}, t.{tm}, t.{e}, {src}"
            " FROM weather.{tbl} t WHERE extract(year FROM t.date_) = %s"
            " ORDER BY t.date_"
            " ON CONFLICT (field_name, date_) DO UPDATE SET"
            " precipitation_mm = EXCLUDED.precipitation_mm,"
            " temp_mean_c = EXCLUDED.temp_mean_c, et0_mm = EXCLUDED.et0_mm,"
            " source = EXCLUDED.source"
        ).format(target=pgsql.Identifier(target), tbl=pgsql.Identifier(table),
                 p=col('precipitation_mm'), tm=col('temp_mean_c'), e=col('et0_mm'),
                 src=source))
        params += [field_name, year]
    return _copy_and_mark(db, table, statements, params)


def _migrate_events_table(db, table, field_name):
    cols = _columns(db, table)
    polygon = pgsql.SQL('t.polygon') if 'polygon' in cols else pgsql.SQL('NULL::geometry')
    mm = pgsql.SQL('t.irrigation_mm') if 'irrigation_mm' in cols else pgsql.SQL('NULL::float8')
    source = pgsql.SQL('t.source') if 'source' in cols else pgsql.Literal('legacy')
    statements, params = [], []
    for year in _row_years(db, table):
        target = weather_store.ensure_events_table(db, year)
        statements.append(pgsql.SQL(
            "INSERT INTO weather.{target} (run_key, field_name, date_, irrigation_mm,"
            " polygon, source)"
            " SELECT DISTINCT ON (k) k, %s, date_, irrigation_mm, polygon, source FROM ("
            "  SELECT 'legacy:' || md5(t.date_::text || ':' || coalesce({mm}::text, '')"
            "   || ':' || coalesce(encode(st_asbinary({polygon}), 'hex'), '')) AS k,"
            "   t.date_, {mm} AS irrigation_mm, {polygon} AS polygon, {source} AS source"
            "  FROM weather.{tbl} t WHERE extract(year FROM t.date_) = %s) x"
            " ON CONFLICT (run_key, field_name) DO NOTHING"
        ).format(target=pgsql.Identifier(target), tbl=pgsql.Identifier(table),
                 polygon=polygon, mm=mm, source=source))
        params += [field_name, year]
    return _copy_and_mark(db, table, statements, params)


def migrate(db, progress=None, is_canceled=None, only=None):
    """Copies every pending old-layout table (see :func:`pending_tables`).

    ``progress(done, total)`` and ``is_canceled()`` are optional callbacks
    for a QgsTask. Each table is copied and marked in one transaction, so
    a cancel or failure leaves no half-copied table behind. ``only``, if
    given, limits the run to those table names.

    Returns
    -------
    dict
        ``migrated`` (count), ``failed`` (``[(table, error), ...]``) and
        ``unmatched`` (tables whose field couldn't be identified).
    """
    pending = pending_tables(db)
    if only is not None:
        pending = [p for p in pending if p[0] in only]
    result = {'migrated': 0, 'failed': [], 'unmatched': []}
    total = len(pending) or 1
    for done, (table, kind, field_name, year) in enumerate(pending, start=1):
        if is_canceled is not None and is_canceled():
            break
        if field_name is None:
            result['unmatched'].append(table)
        else:
            if kind == 'weather':
                status = _migrate_weather_table(db, table, field_name)
            else:
                status = _migrate_events_table(db, table, field_name)
            if isinstance(status, list) and status and status[0] is True:
                result['migrated'] += 1
            else:
                error = status[2] if isinstance(status, list) and len(status) > 2 else status
                result['failed'].append((table, str(error)))
        if progress is not None:
            progress(done, total)
    return result


def drop_migrated_tables(db):
    """Drops the old tables that :func:`migrate` has already copied.

    Returns
    -------
    int
        Number of tables dropped.
    """
    tables = migrated_tables(db)
    for table in tables:
        db.execute_sql(pgsql.SQL("DROP TABLE IF EXISTS weather.{tbl}").format(
            tbl=pgsql.Identifier(table)))
    return len(tables)
