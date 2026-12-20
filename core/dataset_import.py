"""Turning parsed machine data (pandas DataFrames, e.g. from
core.pyagriculture) into a farm data set - the rules the plugin's ISOBUS
import follows (import_data/handle_iso11783.py, handle_text_data.py
create_table/create_polygons, database_scripts/db.py create_indexes), as
plain functions and plain SQL text so any client can run them:

* a data set is one table in the operation's schema, named
  ``<field>_<crop>_<date>`` (check_text'd);
* columns keep their (check_text'd) names, with the chosen unit appended
  (``yield_t_ha``); latitude/longitude become ``pos`` (and ``polygon`` for
  everything but harvest); ``time_stamp`` becomes ``date_``;
* only points inside the chosen field are kept; non-harvest data sets get
  cells (Voronoi polygons clipped to the field);
* the chosen value columns get a btree index - that is what makes them a
  data set's values in the plugin's lists (and on the web map).

SQL comes back as text with %s / %(name)s placeholders and identifiers
quoted by :func:`ident`, which both psycopg2 and psycopg 3 accept.
"""
import math

from .naming import check_text

GEOMETRY_COLUMNS = ('latitude', 'longitude', 'geometry', 'wkt')

# ---------------------------------------------------------------------
# Units: what a column's unit can be converted to, and by what factor.
# Same table as the plugin's Iso11783.get_units_option / change_unit_type.
# A factor is a multiplier, or 'C' / 'F' for a temperature conversion.
# ---------------------------------------------------------------------
UNIT_CONVERSIONS = {
    'C': {'F': 'F'},
    'F': {'C': 'C'},
    'ft': {'in': 12, 'cm': 30.48, 'm': 0.3048},
    'in': {'ft': 1 / 12, 'cm': 2.54, 'm': 0.0254},
    'lb/bu': {'kg/m3': 12.87},
    'lb/h': {'kg/h': 0.453592},
    'ac/h': {'ha/h': 0.404686},
    'bu/ac': {'kg/ha': 67},
    'lb/ac': {'kg/ha': 1.12085},
    'gal/h': {'l/h': 3.7854},
    # Metric (an ISOBUS log is read in metric - pyagriculture.METRIC_UNITS).
    'kg/ha': {'t/ha': 0.001},
    'kg/h': {'t/h': 0.001},
    'm': {'cm': 100},
}


def unit_options(unit: str) -> list[str]:
    """The units a column recorded in ``unit`` can be stored in (its own first)."""
    return [unit or '', *UNIT_CONVERSIONS.get(unit or '', {})]


def scale_factor(from_unit: str, to_unit: str):
    """Multiplier (or 'C'/'F') from one unit to another; 1 if unchanged."""
    if not to_unit or to_unit == from_unit:
        return 1
    return UNIT_CONVERSIONS.get(from_unit or '', {}).get(to_unit, 1)


def scale_column(series, factor):
    """A pandas Series converted by :func:`scale_factor`'s result."""
    if factor == 'C':
        return (series - 32) * 5.0 / 9.0
    if factor == 'F':
        return 9.0 / 5.0 * series + 32
    if factor == 1:
        return series
    return series * float(factor)


def column_name(column: str, unit: str = '') -> str:
    """The database column for a source column stored in ``unit``."""
    name = check_text(column.strip())
    return f'{name}_{check_text(unit)}' if unit else name


def table_name(field: str, crop: str, date: str) -> str:
    """``<field>_<crop>_<date>`` - the ISOBUS data set name (plugin and web).

    The date keeps its first digit. Before 2026-12 it was cleaned as if it
    began the name, so 2023 became ``_023`` and 1970 ``one970``. Tables made
    back then keep those names: they are found through the manual table,
    never rebuilt from the parts."""
    return (f'{check_text(field)}_{check_text(crop)}_'
            f'{check_text(date, allow_first_digit=True)}')


def value_columns(tasks) -> list[tuple[str, int]]:
    """Columns worth offering, across all tasks (a column missing from one
    task but present in another still counts): not geometry, not all
    empty, and with unit information. ``[(column, task_index)]`` in
    first-seen order - the task index says whose stats/unit to show."""
    found, seen = [], set()
    for t_idx, task in enumerate(tasks):
        unit_map = task.attrs.get('unit_map', {})
        for column in task.columns:
            if (column in GEOMETRY_COLUMNS or column == 'time_stamp' or column in seen
                    or column not in unit_map):
                continue
            if task[column].isnull().all():
                continue
            seen.add(column)
            found.append((column, t_idx))
    return found


def column_stats(series) -> dict:
    """Mean/min/max for showing a column before import ('' if not numeric)."""
    out = {}
    for key, func in (('mean', 'mean'), ('min', 'min'), ('max', 'max')):
        try:
            value = getattr(series, func)()
            out[key] = round(float(value), 2) if not math.isnan(float(value)) else ''
        except (TypeError, ValueError):
            out[key] = ''
    return out


def sql_type(dtype) -> str:
    """INT / REAL / text, as the plugin's get_col_types."""
    kind = getattr(dtype, 'kind', '')
    if kind in ('i', 'u'):
        return 'INT'
    if kind == 'f':
        return 'REAL'
    return 'text'


def with_coordinates(df):
    """Make sure a task has latitude/longitude (GRD tasks have polygons:
    their centroids are used, as in the plugin), without (0, 0) rows."""
    if 'longitude' not in df.columns and 'geometry' in df.columns:
        centroids = df['geometry'].apply(lambda g: g.centroid if g is not None else None)
        df = df.assign(latitude=centroids.apply(lambda c: c.y if c is not None else None),
                       longitude=centroids.apply(lambda c: c.x if c is not None else None))
    if 'latitude' not in df.columns or 'longitude' not in df.columns:
        return df.iloc[0:0]
    return df[~((df['latitude'] == 0) & (df['longitude'] == 0))]


def task_date(df) -> str:
    """The task's date (its last time stamp, as the plugin), YYYY-MM-DD."""
    if 'time_stamp' not in df.columns or df['time_stamp'].isnull().all():
        return ''
    return str(df['time_stamp'].dropna().iloc[-1])[:10]


def sample_points(df, n: int = 10) -> list[str]:
    """WKT points spread over a task, to find which fields it covers."""
    if len(df) == 0:
        return []
    step = max(1, len(df) // n)
    return [f"POINT({row.longitude} {row.latitude})"
            for row in df.iloc[::step][['longitude', 'latitude']].itertuples()]


# How many of the sample points (sample_points) lie in each field - the
# share tells a field that was worked from one only crossed on the way.
FIELD_POINTS_SQL = (
    "SELECT f.field_name, count(*) FROM fields f"
    " JOIN unnest(%(points)s::text[]) p(wkt)"
    " ON ST_Intersects(f.polygon, ST_GeomFromText(p.wkt, 4326))"
    " GROUP BY f.field_name")
SHARE_SAMPLE_POINTS = 400
MIN_FIELD_SHARE = 0.02

# Which columns tell that the machine was working at a point, per operation:
# a numeric column whose name holds one of these words, above 0. A combine
# driving between fields logs a yield of 0 - those points don't make a
# field worked.
WORK_WORDS = {
    'harvest': ('yield',),
    'plant': ('seed', 'rate'),
    'ferti': ('rate', 'applied'),
    'spray': ('rate', 'applied', 'volume'),
}


def working_rows(df, schema: str):
    """The rows where the machine was working (WORK_WORDS); every row when
    the operation or the file has no such column."""
    words = WORK_WORDS.get(schema, ())
    cols = [c for c in df.columns
            if any(w in str(c).lower() for w in words)
            and str(df[c].dtype) not in ('object', 'string', 'bool')]
    if not cols:
        return df
    return df[(df[cols].fillna(0) > 0).any(axis=1)]


def covered_fields(rows, n_points: int) -> list:
    """(field, share of the task's points) from FIELD_POINTS_SQL's rows,
    most first - sample the working rows (working_rows), so a field with no
    valid point is not there at all. A field with less than MIN_FIELD_SHARE
    of them was only touched on the way and is left out too - unless no
    field has more."""
    if not n_points:
        return []
    shares = sorted(((name, count / n_points) for name, count in rows),
                    key=lambda s: (-s[1], s[0].casefold()))
    return [s for s in shares if s[1] >= MIN_FIELD_SHARE] or shares


FIELDS_COVERED_SQL = (
    "SELECT field_name FROM fields"
    " WHERE polygon && ST_Collect(ARRAY(SELECT ST_GeomFromText(p, 4326)"
    " FROM unnest(%(points)s::text[]) p))"
    " AND EXISTS (SELECT 1 FROM unnest(%(points)s::text[]) p"
    " WHERE ST_Intersects(polygon, ST_GeomFromText(p, 4326)))"
    " ORDER BY field_name")


# ---------------------------------------------------------------------
# SQL
# ---------------------------------------------------------------------
def ident(name: str) -> str:
    """A quoted SQL identifier."""
    return '"' + name.replace('"', '""') + '"'


def qualified(schema: str, table: str) -> str:
    return f'{ident(schema)}.{ident(table)}'


def plan_columns(df, units: dict) -> list[tuple[str, str, str]]:
    """``[(source_column, db_column, sql_type)]`` for a task's non-geometry
    columns; ``time_stamp`` becomes ``date_`` TIMESTAMP. Duplicate database
    names (two source columns that check_text the same) get _2, _3 ..."""
    planned, taken = [], {'field_row_id', 'pos', 'polygon'}
    for column in df.columns:
        if column in GEOMETRY_COLUMNS or column == 'centroid':
            continue
        if column == 'time_stamp':
            name, kind = 'date_', 'TIMESTAMP'
        else:
            name, kind = column_name(column, units.get(column, '')), sql_type(df[column].dtype)
        base, n = name, 2
        while name in taken:
            name = f'{base}_{n}'
            n += 1
        taken.add(name)
        planned.append((column, name, kind))
    return planned


def create_table_sql(schema: str, table: str, planned) -> str:
    """The data set table: field_row_id, pos (and polygon unless harvest),
    then the planned columns."""
    cols = ['field_row_id serial PRIMARY KEY', 'pos geometry(POINT, 4326)']
    if schema != 'harvest':
        cols.append('polygon geometry(MULTIPOLYGON, 4326)')
    cols += [f'{ident(name)} {kind}' for _src, name, kind in planned]
    return f"CREATE TABLE {qualified(schema, table)} ({', '.join(cols)})"


def temp_table_sql(temp_table: str, planned) -> str:
    """A session-temporary table for the raw rows: ``geom`` in whatever
    coordinate system the source uses, then the planned columns."""
    cols = ['geom geometry'] + [f'{ident(name)} {kind}' for _src, name, kind in planned]
    return f"CREATE TEMP TABLE {ident(temp_table)} ({', '.join(cols)})"


def copy_columns(planned) -> str:
    """The column list for ``COPY <temp> (...) FROM STDIN``."""
    return ', '.join(['geom', *(ident(name) for _src, name, _kind in planned)])


def keep_inside_field_sql(schema: str, table: str, temp_table: str, planned,
                          kind: str = 'point') -> str:
    """Move the rows that lie in the field (param ``field``) from the temp
    table into the data set, reprojected to WGS 84. Points keep their
    position (``pos``); polygons keep their shape (``polygon``, whole, as the
    plugin's shapefile import) with ``pos`` a point inside it."""
    names = [ident(name) for _src, name, _kind in planned]
    g = "ST_Transform(t.geom, 4326)"
    field = "(SELECT polygon FROM fields WHERE field_name = %(field)s)"
    if kind == 'polygon':
        geom_cols = ['pos', 'polygon'] if schema != 'harvest' else ['pos']
        geom_vals = [f"ST_PointOnSurface({g})",
                     f"ST_Multi(ST_CollectionExtract(ST_MakeValid({g}), 3))"][:len(geom_cols)]
    else:
        geom_cols, geom_vals = ['pos'], [g]
    select = ', '.join(geom_vals + [f't.{n}' for n in names])
    return (f"INSERT INTO {qualified(schema, table)} ({', '.join(geom_cols + names)})"  # nosec B608
            f" SELECT {select} FROM {ident(temp_table)} t"
            f" WHERE ST_Intersects({g}, {field})")


def cells_sql(schema: str, table: str) -> str:
    """Each point's Voronoi cell, clipped to the field (param ``field``) -
    the plugin's create_polygons, without its shared helper table."""
    t = qualified(schema, table)
    return (f"WITH f AS (SELECT polygon FROM fields WHERE field_name = %(field)s),"  # nosec B608
            f" v AS (SELECT (ST_Dump(ST_VoronoiPolygons(ST_Collect(pos)))).geom AS cell FROM {t})"
            f" UPDATE {t} d SET polygon = ST_Multi(ST_CollectionExtract("
            " ST_Intersection(v.cell, f.polygon), 3))"
            " FROM v, f WHERE ST_Intersects(d.pos, v.cell) AND ST_IsValid(v.cell)")


def index_sql(schema: str, table: str, value_columns) -> list[str]:
    """Spatial indexes, and a btree on every value column (what marks them
    as the data set's values) - names as the plugin's create_indexes."""
    safe = table.replace('.', '_')
    t = qualified(schema, table)
    statements = [f"CREATE INDEX {ident(f'gist_{schema}_{safe}')} ON {t} USING gist(pos)"]
    if schema != 'harvest':
        statements.append(
            f"CREATE INDEX {ident(f'gist2_{schema}_{safe}')} ON {t} USING gist(polygon)")
    statements += [f"CREATE INDEX {ident(f'{col}_{schema}_{safe}')} ON {t} USING btree({ident(col)})"
                   for col in value_columns]
    return statements


def nutrient_sql(schema: str, table: str) -> str:
    """Fertilizer imports record which nutrient they are (param
    ``nutrient``), as the plugin's import does."""
    return (f"ALTER TABLE {qualified(schema, table)} ADD COLUMN nutrient text"
            " DEFAULT %(nutrient)s")


def _plain(value):
    """None for NaN / pandas NA, else the value."""
    if value is None:
        return None
    if isinstance(value, float) and value != value:
        return None
    if type(value).__name__ in ('NAType', 'NaTType'):
        return None
    return value


def copy_rows(df, planned, srid: int = 4326):
    """Rows for ``COPY temp (geom, <db columns>)``: EWKT geometry (from
    ``wkt``, or ``longitude``/``latitude``) + values, NaN/NA as None."""
    sources = [src for src, _name, _kind in planned]
    geom = ['wkt'] if 'wkt' in df.columns else ['longitude', 'latitude']
    for row in df[[*geom, *sources]].itertuples(index=False, name=None):
        if len(geom) == 1:
            wkt, *values = row
            if not wkt:
                continue
            ewkt = f'SRID={srid};{wkt}'
        else:
            lon, lat, *values = row
            if _plain(lon) is None or _plain(lat) is None:
                continue
            ewkt = f'SRID={srid};POINT({lon} {lat})'
        yield [ewkt, *(_plain(v) for v in values)]


# ---------------------------------------------------------------------
# Harvest: moving the points (the plugin's move_points)
# ---------------------------------------------------------------------
def move_bearing(move_x: float, move_y: float) -> tuple[float, float]:
    """(distance in metres, bearing in degrees) of an offset given as metres
    to the right (x) and forward (y) of the driving direction."""
    distance = math.sqrt(move_x * move_x + move_y * move_y)
    if move_x > 0:
        bearing = 90 - math.degrees(math.atan(move_y / move_x))
    elif move_x < 0:
        bearing = 270 - math.degrees(math.atan(move_y / move_x))
    else:
        bearing = 0 if move_y > 0 else 180
    return distance, bearing


def move_points_sql(schema: str, table: str) -> str:
    """Move every point ``distance`` metres at ``bearing`` degrees relative
    to the driving direction (averaged over neighbouring points) - the
    plugin's move_points, in one statement (params ``distance``,
    ``bearing``)."""
    t = qualified(schema, table)
    return (f"WITH first_selected AS (SELECT field_row_id, pos, ST_Azimuth(pos,"  # nosec B608
            f" (SELECT pos FROM {t} n WHERE o.field_row_id + 1 = n.field_row_id)) AS bearing"
            f" FROM {t} o),"
            " sub_section AS (SELECT field_row_id,"
            " ST_Project(pos::geography, %(distance)s,"
            " (SELECT atan2(avg(sin(bearing)), avg(cos(bearing))) FROM first_selected fs"
            " WHERE fs.field_row_id > ss.field_row_id - 3"
            " AND fs.field_row_id < ss.field_row_id + 3)"
            " + radians(%(bearing)s))::geometry AS new_pos FROM first_selected ss)"
            f" UPDATE {t} SET pos = new_pos FROM sub_section"
            f" WHERE {t}.field_row_id = sub_section.field_row_id AND new_pos IS NOT NULL")


# ---------------------------------------------------------------------
# The journal row an imported file gets (the plugin's ManualFromFile)
# ---------------------------------------------------------------------
# Per operation: the journal details asked for at import, in the plugin's
# order, as (key, label). Each answer is a column of the file (stored as its
# check_text'd name - the report reads the values from the data set), a
# fixed value (stored as "c_<value>"), or nothing (stored as 'None').
JOURNAL_DETAILS = {
    'plant': [('variety', 'Variety')],
    'ferti': [('variety', 'Variety'), ('nutrient', 'Nutrient'), ('rate', 'Rate')],
    'spray': [('variety', 'Variety'), ('rate', 'Rate')],
    'harvest': [('yield', 'Yield'), ('total_yield', 'Total yield')],
    'soil': [('clay', 'Clay'), ('humus', 'Humus'), ('ph', 'pH'), ('rx', 'rx')],
}


def journal_value(kind: str, value: str = '') -> str:
    """How one journal detail is stored: kind 'column', 'fixed' or 'none'."""
    if kind == 'column' and value:
        return check_text(value)
    if kind == 'fixed' and value != '':
        return f'c_{value}'
    return 'None'


def journal_date(date_column_used: bool, fixed_date: str = '') -> str:
    """The journal row's date_text: 'date_' when the dates are in the data
    set, else 'c_<date>'."""
    return 'date_' if date_column_used else f'c_{fixed_date}'


def journal_row_sql(schema: str, *, field: str, crop: str, date_text: str, table: str,
                    details: dict):
    """(sql, params) for the INSERT the plugin's insert_manual_data makes for
    an imported file (``details`` = {key: stored value}); None for an
    operation without one."""
    if schema not in JOURNAL_DETAILS:
        return None
    keys = [k for k, _label in JOURNAL_DETAILS[schema]]
    values = [details.get(k, 'None') for k in keys]
    if schema == 'soil':
        cols = ['date_text', 'field', *keys, 'table_']
        params = [date_text, field, *values, table]
    else:
        cols = ['field', 'crop', 'table_', 'date_text', *keys]
        params = [field, crop, table, date_text, *values]
    return (f"INSERT INTO {ident(schema)}.manual ({', '.join(ident(c) for c in cols)})"  # nosec B608
            f" VALUES ({', '.join(['%s'] * len(cols))})", params)
