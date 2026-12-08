"""Storage for the ``weather`` schema: three tables per year instead of one
per field per year. Shared by the QGIS plugin
(database_scripts/weather_store.py is a thin wrapper) and the web site.

* ``weather.weather_<year>`` - daily Open-Meteo weather, one row per field
  and day (``field_name`` + ``date_`` is the primary key). The field's
  polygon is *not* repeated on every row; it lives in ``fields``.
* ``weather.irrigation_events_<year>`` - one row per irrigation run and
  field it touches (a Raindancer run crossing two fields gives two rows,
  each clipped to its own field). ``run_key`` + ``field_name`` is the
  primary key, so re-importing the same Raindancer history updates rows
  instead of double-counting them. The run's own line, start/end time,
  left/right working width and machine name are kept, so later analyses
  (e.g. gun-vs-boom wind drift) can use the real direction and timing.
* ``weather.irrigation_<year>`` - the 2x2 m grid ("Create irrigation
  year"), what the plugin's mean_analyse joins harvest points against.

Every function takes a *runner*: any object with

* ``rows(sql, params=None) -> list[tuple]`` and
* ``run(sql, params=None) -> None``.

(see core/sql_runner.py; :class:`CursorRunner` makes one from a psycopg2
or psycopg 3 connection, the plugin wraps its own ``DB`` object).
"""
import json
import math
import re
from datetime import date, datetime, timezone

from .sql_runner import CursorRunner, ident  # noqa: F401  (CursorRunner re-exported)

WEATHER_TABLE = 'weather_{year}'
EVENTS_TABLE = 'irrigation_events_{year}'
GRID_TABLE = 'irrigation_{year}'
# Names of the per-year tables - used to keep them out of the plugin's
# generic "weather" table list, since they hold every field's rows.
STORAGE_TABLE_PATTERN = re.compile(r'^(weather|irrigation_events)_\d{4}$')

# Raindancer reports 30 m to each side for a standard 60 m boom; used only
# when an operation carries no widthLeft/widthRight at all.
DEFAULT_HALF_WIDTH_M = 30.0


def _weather(table: str) -> str:
    return 'weather.' + ident(table)


def table_exists(db, table):
    rows = db.rows(
        "SELECT count(*) FROM information_schema.tables"
        " WHERE table_schema = 'weather' AND table_name = %s", (table,))
    return bool(rows and rows[0][0])


# ----------------------------------------------------------------------
# Daily weather
# ----------------------------------------------------------------------

def ensure_weather_table(db, year):
    """Creates ``weather.weather_<year>`` if it doesn't exist yet."""
    table = WEATHER_TABLE.format(year=int(year))
    db.run(
        "CREATE TABLE IF NOT EXISTS " + _weather(table) + " ("
        " field_name text NOT NULL, date_ date NOT NULL,"
        " precipitation_mm double precision, temp_mean_c double precision,"
        " et0_mm double precision, source text,"
        " fetched_at timestamptz NOT NULL DEFAULT now(),"
        " PRIMARY KEY (field_name, date_))")
    return table


def store_daily_weather(db, field_name, daily, source='open-meteo'):
    """Upserts ``daily`` (a list of dicts with ``date``, ``precipitation_mm``,
    ``temp_mean_c`` and ``et0_mm``) for ``field_name``, one year table at a
    time. A day already on file for the field is overwritten, without
    touching other fields or other days.

    Returns
    -------
    int
        Number of days stored.
    """
    by_year = {}
    for day in daily:
        by_year.setdefault(str(day['date'])[:4], []).append(day)
    stored = 0
    for year, days in by_year.items():
        table = ensure_weather_table(db, year)
        db.run(
            "INSERT INTO " + _weather(table) + " (field_name, date_, precipitation_mm,"  # nosec B608
            " temp_mean_c, et0_mm, source, fetched_at)"
            " SELECT %s, d, p, t, e, %s, now()"
            " FROM unnest(%s::date[], %s::float8[], %s::float8[], %s::float8[])"
            " AS u(d, p, t, e)"
            " ON CONFLICT (field_name, date_) DO UPDATE SET"
            " precipitation_mm = EXCLUDED.precipitation_mm,"
            " temp_mean_c = EXCLUDED.temp_mean_c, et0_mm = EXCLUDED.et0_mm,"
            " source = EXCLUDED.source, fetched_at = EXCLUDED.fetched_at",
            (field_name, source,
             [str(d['date']) for d in days],
             [d.get('precipitation_mm') for d in days],
             [d.get('temp_mean_c') for d in days],
             [d.get('et0_mm') for d in days]))
        stored += len(days)
    return stored


def weather_day_count(db, field_name, year):
    """Number of stored weather days for the field in ``year`` (0 if the
    year's table doesn't exist)."""
    table = WEATHER_TABLE.format(year=int(year))
    if not table_exists(db, table):
        return 0
    rows = db.rows("SELECT count(*) FROM " + _weather(table) + " WHERE field_name = %s",  # nosec B608
                   (field_name,))
    return int(rows[0][0]) if rows else 0


def read_weather(db, field_name, date_from, date_to):
    """``[(date_, precipitation_mm, temp_mean_c, et0_mm), ...]`` for the
    field over ``[date_from, date_to]`` (dates or ``YYYY-MM-DD``), oldest
    first."""
    out = []
    for year in range(int(str(date_from)[:4]), int(str(date_to)[:4]) + 1):
        table = WEATHER_TABLE.format(year=year)
        if not table_exists(db, table):
            continue
        out.extend(db.rows(
            "SELECT date_, precipitation_mm, temp_mean_c, et0_mm"  # nosec B608
            " FROM " + _weather(table) + " WHERE field_name = %s"
            " AND date_ >= %s AND date_ <= %s ORDER BY date_",
            (field_name, str(date_from), str(date_to))))
    return out


def stored_ranges(db, years):
    """Per field: ``(first day, last day, day count)`` over ``years``."""
    found = {}
    for year in years:
        table = WEATHER_TABLE.format(year=int(year))
        if not table_exists(db, table):
            continue
        for name, first, last, n in db.rows(
                "SELECT field_name, min(date_), max(date_), count(*) FROM "  # nosec B608
                + _weather(table) + " GROUP BY 1"):
            cur = found.get(name)
            found[name] = ([min(cur[0], first), max(cur[1], last), cur[2] + n]
                           if cur else [first, last, n])
    return {k: tuple(v) for k, v in found.items()}


# ----------------------------------------------------------------------
# Irrigation runs
# ----------------------------------------------------------------------

def ensure_events_table(db, year):
    """Creates ``weather.irrigation_events_<year>`` if it doesn't exist."""
    table = EVENTS_TABLE.format(year=int(year))
    db.run(
        "CREATE TABLE IF NOT EXISTS " + _weather(table) + " ("
        " run_key text NOT NULL, field_name text NOT NULL,"
        " run_guid text, start_ts timestamptz, end_ts timestamptz,"
        " date_ date NOT NULL, irrigation_mm double precision,"
        " volume_m3 double precision, dist_m double precision,"
        " width_left_m double precision, width_right_m double precision,"
        " machine text, line geometry(LineString, 4326), polygon geometry,"
        " source text, raw jsonb,"
        " PRIMARY KEY (run_key, field_name));"
        " CREATE INDEX IF NOT EXISTS " + ident(table + '_polygon_gix')
        + " ON " + _weather(table) + " USING gist (polygon)")
    return table


def utm_srid(longitude, latitude):
    """EPSG code of the WGS 84 / UTM zone containing the point."""
    zone = int(math.floor((longitude + 180.0) / 6.0)) + 1
    zone = min(max(zone, 1), 60)
    return (32600 if latitude >= 0 else 32700) + zone


def _ts(parts):
    """Raindancer's ``{'year':..,'month':..,...}`` (UTC) to a datetime."""
    if not parts:
        return None
    return datetime(int(parts['year']), int(parts['month']), int(parts['day']),
                    int(parts.get('hour', 0)), int(parts.get('minute', 0)),
                    int(parts.get('second', 0)), tzinfo=timezone.utc)


def _date(parts):
    return date(int(parts['year']), int(parts['month']), int(parts['day']))


def parse_raindancer_operation(op):
    """Normalises one Raindancer ``operations`` entry, or returns None if it
    can't be placed on the map/calendar (unfinished, no coordinates).

    ``date_`` is the ``finished`` calendar day exactly as Raindancer gives
    it, while ``start_ts``/``end_ts`` keep the full UTC timestamps.
    """
    finished = op.get('finished')
    origin, destination = op.get('origin') or {}, op.get('destination') or {}
    if not finished or origin.get('lng') is None or destination.get('lng') is None:
        return None
    if op.get('preparedOnly'):
        return None
    details = op.get('missionDetails') or {}
    machine = (details.get('operationText') or '').split(' xx')[0] or None
    guid = op.get('guid')
    line = 'LINESTRING({} {}, {} {})'.format(
        origin['lng'], origin['lat'], destination['lng'], destination['lat'])
    run_key = guid or 'rd:{}:{}:{}'.format(_date(finished).isoformat(), line,
                                           op.get('precipitation'))
    width_left = op.get('widthLeft')
    width_right = op.get('widthRight')
    return dict(
        run_key=run_key, run_guid=guid, line=line,
        start_ts=_ts(op.get('start')), end_ts=_ts(op.get('end')) or _ts(finished),
        date_=_date(finished), irrigation_mm=op.get('precipitation'),
        volume_m3=op.get('totalVolume'), dist_m=op.get('distTotal'),
        width_left_m=float(width_left) if width_left else DEFAULT_HALF_WIDTH_M,
        width_right_m=float(width_right) if width_right else DEFAULT_HALF_WIDTH_M,
        machine=machine, srid=utm_srid(float(origin['lng']), float(origin['lat'])),
        raw=json.dumps(op))


def _strip_sql():
    """SQL expression for a run's strip: the line buffered by its own left
    and right working width (one-sided buffers in the run's UTM zone, so
    the widths are metres), as WGS 84. "Left" is relative to the line's
    direction, origin -> destination. Parameters: line, srid, width_left,
    line, srid, width_right."""
    return (
        "ST_Transform(ST_Union("
        " ST_Buffer(ST_Transform(ST_GeomFromText(%s, 4326), %s), %s, 'side=left endcap=flat'),"
        " ST_Buffer(ST_Transform(ST_GeomFromText(%s, 4326), %s), %s, 'side=right endcap=flat')"
        "), 4326)")


def _strip_params(run):
    return (run['line'], run['srid'], run['width_left_m'],
            run['line'], run['srid'], run['width_right_m'])


def store_irrigation_run(db, run):
    """Upserts one parsed run (see :func:`parse_raindancer_operation`) into
    ``weather.irrigation_events_<year>``: one row per field the strip
    overlaps, clipped to that field. Any older row for the same field and
    day that predates run keys (``run_key`` starting with ``legacy:``) is
    replaced, so a re-fetch upgrades migrated data instead of adding to it.

    Returns
    -------
    tuple(list[str], bool)
        The field names the run touched, and whether the run was new (not
        already on file) - only a new run should be added to the grid.
    """
    year = run['date_'].year
    table = ensure_events_table(db, year)
    strip = _strip_sql()
    strip_params = _strip_params(run)
    fields = [r[0] for r in db.rows(
        "SELECT field_name FROM fields WHERE st_intersects(polygon, " + strip + ")",  # nosec B608
        strip_params)]
    if not fields:
        return [], False
    existing = db.rows("SELECT count(*) FROM " + _weather(table) + " WHERE run_key = %s",  # nosec B608
                       (run['run_key'],))
    is_new = not (existing and existing[0][0])
    for field_name in fields:
        db.run(
            "DELETE FROM " + _weather(table) + " WHERE field_name = %s AND date_ = %s"  # nosec B608
            " AND run_key LIKE 'legacy:%%'",
            (field_name, run['date_']))
        db.run(
            "INSERT INTO " + _weather(table) + " (run_key, field_name, run_guid, start_ts,"  # nosec B608
            " end_ts, date_, irrigation_mm, volume_m3, dist_m, width_left_m,"
            " width_right_m, machine, line, polygon, source, raw)"
            " SELECT %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
            " ST_GeomFromText(%s, 4326),"
            " ST_CollectionExtract(ST_Intersection(" + strip + ", f.polygon), 3),"  # nosec B608
            " 'raindancer', %s::jsonb"
            " FROM fields f WHERE f.field_name = %s"
            " ON CONFLICT (run_key, field_name) DO UPDATE SET"
            " run_guid = EXCLUDED.run_guid, start_ts = EXCLUDED.start_ts,"
            " end_ts = EXCLUDED.end_ts, date_ = EXCLUDED.date_,"
            " irrigation_mm = EXCLUDED.irrigation_mm, volume_m3 = EXCLUDED.volume_m3,"
            " dist_m = EXCLUDED.dist_m, width_left_m = EXCLUDED.width_left_m,"
            " width_right_m = EXCLUDED.width_right_m, machine = EXCLUDED.machine,"
            " line = EXCLUDED.line, polygon = EXCLUDED.polygon,"
            " source = EXCLUDED.source, raw = EXCLUDED.raw",
            (run['run_key'], field_name, run['run_guid'], run['start_ts'],
             run['end_ts'], run['date_'], run['irrigation_mm'], run['volume_m3'],
             run['dist_m'], run['width_left_m'], run['width_right_m'],
             run['machine'], run['line']) + strip_params + (run['raw'], field_name))
    return fields, is_new


def add_run_to_grid(db, run):
    """Adds a run's millimetres to every cell of ``weather.irrigation_<year>``
    its (unclipped) strip touches. Does nothing when that year's grid
    hasn't been created."""
    table = GRID_TABLE.format(year=run['date_'].year)
    if not table_exists(db, table):
        return False
    db.run(
        "UPDATE " + _weather(table) + " SET irrigation_mm = irrigation_mm + %s"  # nosec B608
        " WHERE st_intersects(polygon, " + _strip_sql() + ")",
        (run['irrigation_mm'],) + _strip_params(run))
    return True


def rebuild_grid_from_events(db, year):
    """Recomputes every cell of ``weather.irrigation_<year>`` from
    ``weather.irrigation_events_<year>`` - each run counted once per cell,
    even where its strip was split over two fields.

    This *replaces* whatever the grid held. Only call it when the events
    table is known to be complete for the year, e.g. right after importing
    the full Raindancer history.

    Returns
    -------
    bool
        False if either table is missing.
    """
    grid = GRID_TABLE.format(year=int(year))
    events = EVENTS_TABLE.format(year=int(year))
    if not (table_exists(db, grid) and table_exists(db, events)):
        return False
    g, e = _weather(grid), _weather(events)
    # One statement string (no parameters), so it runs in one transaction.
    db.run(
        "CREATE INDEX IF NOT EXISTS " + ident(grid + '_polygon_gix')  # nosec B608
        + " ON " + g + " USING gist (polygon);"  # nosec B608
        " UPDATE " + g + " SET irrigation_mm = 0;"  # nosec B608
        " UPDATE " + g + " g SET irrigation_mm = s.mm FROM ("  # nosec B608
        "  SELECT field_row_id, sum(irrigation_mm) AS mm FROM ("
        "   SELECT DISTINCT g2.field_row_id, e.run_key, e.irrigation_mm"
        "   FROM " + e + " e JOIN " + g + " g2"
        "   ON st_intersects(g2.polygon, e.polygon)"
        "   WHERE e.irrigation_mm IS NOT NULL) runs"
        "  GROUP BY field_row_id) s"
        " WHERE g.field_row_id = s.field_row_id")
    return True
