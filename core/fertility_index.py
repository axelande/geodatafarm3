"""Fertility index (bördighetsindex) built from spatially matched source values.

The arithmetic (:func:`percentile_ranks`, :func:`combine_sources`,
:func:`classify_index`) is independent of the database: a caller supplies
one value per source and cell, and receives an index on a 0-100 scale plus
user-adjustable classes. :func:`calculate` reads the sources for a field
through core.field_grid - shared by the QGIS plugin and the web site.
"""
from math import isfinite

from . import field_grid
from .sql_compose import pgsql
from .sql_runner import db_rows

__author__ = 'Axel Horteborn'

# Schemas a source may come from - harvest data plus soil samples.
SOURCE_SCHEMAS = ('harvest', 'soil')


def _finite_values(values):
    return [float(value) for value in values
            if value is not None and isfinite(float(value))]


def percentile_ranks(values):
    """Return values on a 0-100 scale using inclusive percentile ranks."""
    clean = _finite_values(values)
    if not clean:
        return [None for _ in values]
    ordered = sorted(clean)
    if len(ordered) == 1:
        return [0.0 if value is not None else None for value in values]
    result = []
    for value in clean:
        lower = sum(item < value for item in ordered)
        equal = sum(item == value for item in ordered)
        result.append(100.0 * (lower + (equal - 1) / 2) / (len(ordered) - 1))
    ranked = iter(result)
    return [next(ranked) if value is not None and isfinite(float(value))
            else None for value in values]


def combine_sources(source_values, weights=None):
    """Combine aligned source arrays into one fertility index.

    Missing sources are ignored per cell and the remaining weights are
    renormalized. ``source_values`` maps a source name to values aligned by
    cell index. Sources are percentile-ranked before combining so yield and
    laboratory measurements can be used together.
    """
    if not source_values:
        return []
    names = list(source_values)
    lengths = {len(source_values[name]) for name in names}
    if len(lengths) != 1:
        raise ValueError('All source arrays must have the same length.')
    size = lengths.pop()
    weights = weights or {}
    ranked = {name: percentile_ranks(source_values[name]) for name in names}
    result = []
    for index in range(size):
        weighted_sum = 0.0
        weight_sum = 0.0
        for name in names:
            value = source_values[name][index]
            if value is None or not isfinite(float(value)):
                continue
            weight = float(weights.get(name, 1.0))
            if weight <= 0:
                continue
            weighted_sum += ranked[name][index] * weight
            weight_sum += weight
        result.append(weighted_sum / weight_sum if weight_sum else None)
    return result


def default_class_boundaries(class_count=5):
    """Return equal-area starting boundaries for ``class_count`` classes."""
    if not isinstance(class_count, int) or class_count < 2:
        raise ValueError('class_count must be an integer greater than 1.')
    return [100.0 * index / class_count for index in range(1, class_count)]


def classify_index(index_values, boundaries=None, class_count=5):
    """Assign classes starting at 1 using ascending index boundaries."""
    if boundaries is None:
        boundaries = default_class_boundaries(class_count)
    boundaries = [float(value) for value in boundaries]
    if any(left >= right for left, right in zip(boundaries, boundaries[1:])):
        raise ValueError('Class boundaries must be strictly increasing.')
    if any(value <= 0 or value >= 100 for value in boundaries):
        raise ValueError('Class boundaries must be between 0 and 100.')
    classes = []
    for value in index_values:
        if value is None:
            classes.append(None)
            continue
        class_number = 1
        while class_number <= len(boundaries) and value >= boundaries[class_number - 1]:
            class_number += 1
        classes.append(class_number)
    return classes


# ----------------------------------------------------------------------
# Reading the sources from the farm database
# ----------------------------------------------------------------------

def _columns(db, schema, table):
    """``{column: data_type}`` of ``schema.table``."""
    rows = db_rows(db.execute_and_return(
        "SELECT column_name, data_type FROM information_schema.columns"
        " WHERE table_schema = %s AND table_name = %s",
        params=(schema, table)))
    return {name: kind for name, kind in rows}


_NUMERIC_TYPES = ('smallint', 'integer', 'bigint', 'real', 'double precision',
                  'numeric', 'decimal')
# Columns that are never a useful source (bookkeeping, not measurements).
_SKIP_COLUMNS = ('cmax', 'cmin', 'field_row_id', 'id', 'gid')


def field_tables(db, schema, field_name):
    """Imported tables of ``schema`` for ``field_name`` that still exist:
    the ones ``<schema>.manual``'s ``table_`` column links to the field,
    plus any whose points/polygons lie on the field (older imports and
    data sets without a journal row - the crop simulation finds its
    tables the same way)."""
    if schema not in SOURCE_SCHEMAS:
        raise ValueError('Unknown source schema: {}'.format(schema))
    try:
        rows = db_rows(db.execute_and_return(
            pgsql.SQL("SELECT DISTINCT table_ FROM {}.manual WHERE field = %s").format(
                pgsql.Identifier(schema)),
            params=(field_name,)))
    except Exception:
        rows = []
    names = {row[0] for row in rows if row and row[0]}
    geometry = {row[0]: row[1] for row in db_rows(db.execute_and_return(
        "SELECT table_name, min(column_name) FROM information_schema.columns"
        " WHERE table_schema = %s AND table_name != 'manual'"
        " AND column_name IN ('pos', 'polygon') GROUP BY table_name",
        params=(schema,)))}
    for table, column in geometry.items():
        if table in names:
            continue
        overlap = db_rows(db.execute_and_return(
            pgsql.SQL("SELECT EXISTS (SELECT 1 FROM {schema}.{tbl} t, fields f"
                      " WHERE f.field_name = %s AND st_intersects(t.{geom}, f.polygon))").format(
                schema=pgsql.Identifier(schema), tbl=pgsql.Identifier(table),
                geom=pgsql.Identifier(column)),
            params=(field_name,)))
        if overlap and overlap[0][0]:
            names.add(table)
    existing = {row[0] for row in db_rows(db.execute_and_return(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = %s",
        params=(schema,)))}
    return sorted(name for name in names if name in existing)


def numeric_sources(db, schema, field_name):
    """Every numeric column of the field's ``schema`` tables, as
    ``(schema, table, column)`` tuples."""
    sources = []
    for table in field_tables(db, schema, field_name):
        for column, kind in sorted(_columns(db, schema, table).items()):
            if kind in _NUMERIC_TYPES and column not in _SKIP_COLUMNS:
                sources.append((schema, table, column))
    return sources


def source_values(db, source, grid_table=None):
    """One mean value per grid cell (``{cell_id: value}``) for ``source``
    = ``(schema, table, column)``. :func:`field_grid.build_grid` must have
    been called for the field first."""
    schema, table, attribute = source
    columns = _columns(db, schema, table)
    geometry = 'polygon' if 'polygon' in columns else 'pos'
    rows = field_grid.join_grid_to_table(
        db, schema, table, [attribute], geometry_column=geometry,
        grid_table=grid_table)
    totals = {}
    for row in rows:
        value = row[attribute]
        if value is not None:
            cell_id = row['cell_id']
            total, count = totals.get(cell_id, (0.0, 0))
            totals[cell_id] = (total + float(value), count + 1)
    return {cell_id: total / count for cell_id, (total, count) in totals.items()}


def source_label(source):
    return '{}.{}.{}'.format(*source)


def calculate(db, field_name, sources, weights=None, boundaries=None,
              class_count=5, grid_table=None):
    """Build the field grid and return ``[(cell, index, class_number)]``.

    ``weights`` maps :func:`source_label` to a weight (default 1 each).
    The grid table is left in place; call :func:`field_grid.drop_grid`
    when done with it.
    """
    cells = field_grid.build_grid(db, field_name, grid_table=grid_table)
    if not cells:
        return []
    aligned = {}
    for source in sources:
        values = source_values(db, source, grid_table=grid_table)
        aligned[source_label(source)] = [values.get(cell.cell_id) for cell in cells]
    index_values = combine_sources(aligned, weights)
    classes = classify_index(index_values, boundaries, class_count)
    return list(zip(cells, index_values, classes))
