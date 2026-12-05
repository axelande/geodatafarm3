"""Reading a shapefile into a DataFrame that core.dataset_import can turn
into a data set - the plugin's shapefile import
(import_data/handle_input_shp_data.py) with pyshp instead of GDAL:

* points or polygons (multipolygons too - the plugin refused those);
* attribute types: integer numbers INT, decimals REAL, the rest text;
* the coordinate system from the .prj (via pyproj when installed), else
  the one the user gives; the database reprojects (ST_Transform).

Geometry comes back as WKT in a ``wkt`` column, with ``geometry_kind``
'point' or 'polygon'.
"""
from pathlib import Path

from .naming import check_text

POINT_TYPES = {1, 11, 21}          # POINT, POINTZ, POINTM
POLYGON_TYPES = {5, 15, 25}        # POLYGON, POLYGONZ, POLYGONM


def find_shapefile(folder: Path) -> Path | None:
    """The (first) .shp in an unpacked upload."""
    found = sorted(p for p in Path(folder).rglob('*') if p.suffix.lower() == '.shp')
    return found[0] if found else None


def epsg_from_prj(shp: Path) -> int | None:
    """The EPSG code of the shapefile's .prj, if pyproj can tell."""
    prj = next((p for p in shp.parent.iterdir()
                if p.stem == shp.stem and p.suffix.lower() == '.prj'), None)
    if prj is None:
        return None
    try:
        import pyproj
        crs = pyproj.CRS.from_wkt(prj.read_text(encoding='utf-8', errors='ignore'))
        return crs.to_epsg(min_confidence=70)
    except Exception:
        return None


def _ring(coords) -> str:
    return '(' + ', '.join(f'{x} {y}' for x, y, *_ in coords) + ')'


def to_wkt(geo: dict) -> str | None:
    kind = geo.get('type')
    coords = geo.get('coordinates')
    if kind == 'Point':
        return f'POINT({coords[0]} {coords[1]})'
    if kind == 'Polygon':
        return 'POLYGON(' + ', '.join(_ring(r) for r in coords) + ')'
    if kind == 'MultiPolygon':
        return 'MULTIPOLYGON(' + ', '.join(
            '(' + ', '.join(_ring(r) for r in poly) + ')' for poly in coords) + ')'
    return None


def describe(shp: Path) -> dict:
    """What the review page shows: geometry kind, columns with a sample
    value and type (0 int, 1 decimal, 2 text), feature count, EPSG."""
    import shapefile  # pyshp

    with shapefile.Reader(str(shp)) as reader:
        if reader.shapeType in POINT_TYPES:
            kind = 'point'
        elif reader.shapeType in POLYGON_TYPES:
            kind = 'polygon'
        else:
            raise ValueError('only point and polygon shapefiles can be imported')
        fields = [f for f in reader.fields[1:]]
        first = reader.record(0) if len(reader) else None
        columns = []
        for i, (name, ftype, _size, decimals) in enumerate(fields):
            if ftype == 'N' and not decimals:
                kind_ = 0
            elif ftype in ('N', 'F'):
                kind_ = 1
            else:
                kind_ = 2
            columns.append({'column': name, 'type': kind_,
                            'sample': '' if first is None else str(first[i])})
        return {'kind': kind, 'columns': columns, 'rows': len(reader),
                'epsg': epsg_from_prj(shp), 'name': check_text(shp.stem)}


def read_frame(shp: Path, date_column: str = '', date_format: str = '', fixed_date=None):
    """The shapefile as a DataFrame: one column per attribute, ``wkt``, and
    ``time_stamp`` (from a date column - D fields or text with a format -
    or ``fixed_date``)."""
    import shapefile  # pyshp
    from datetime import date, datetime

    import pandas as pd

    with shapefile.Reader(str(shp)) as reader:
        names = [f[0] for f in reader.fields[1:]]
        rows = []
        for shape_record in reader.iterShapeRecords():
            wkt = to_wkt(shape_record.shape.__geo_interface__)
            if wkt is None:
                continue
            values = list(shape_record.record)
            rows.append([wkt, *values])
    frame = pd.DataFrame(rows, columns=['wkt', *names])
    if date_column:
        def parse(value):
            if isinstance(value, datetime):
                return value
            if isinstance(value, date):
                return datetime(value.year, value.month, value.day)
            try:
                return datetime.strptime(str(value).strip(), date_format)
            except (ValueError, TypeError):
                return None
        frame['time_stamp'] = frame.pop(date_column).map(parse)
    else:
        frame['time_stamp'] = fixed_date
    return frame
