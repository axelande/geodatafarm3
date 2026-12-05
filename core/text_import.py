"""Reading machine data from a text (CSV) file into a DataFrame that
core.dataset_import can turn into a data set - the rules of the plugin's
text import (import_data/handle_text_data.py), without Qt:

* the encoding is UTF-8 (with or without BOM) or else Windows-1252, the
  separator the most frequent of , ; and tab on the heading line;
* each column's type (0 int, 1 decimal, 2 text) is guessed from the first
  1000 rows the way the plugin does, and can be overridden;
* rows whose length differs from the heading's, or whose coordinates don't
  parse, are skipped and counted; harvest rows outside the yield limits too;
* decimal commas become points; text values are check_text'd (as stored by
  the plugin);
* the date is a column (with a strptime format) or one date for every row;
* harvest data can be time shifted (core.time_shift) to undo the delay
  between where a combine is and when its yield sensor reports.
"""
import csv
import math
from datetime import date as Date
from datetime import datetime

from .naming import check_text
from .time_shift import shift_import_attributes

TEXT_ENCODING = 'utf-8-sig'
FALLBACK_ENCODING = 'cp1252'   # what the plugin's 'ansi' means on Windows
LATITUDE_NAMES = ('latitude', 'lat', 'y')
LONGITUDE_NAMES = ('longitude', 'lon', 'x')
# The plugin's date format list (import_text_dialog_base.ui).
DATE_FORMATS = ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d', '%y%m%d', '%Y-%m',
                '%m/%d/%Y %H:%M:%S', '%m/%d/%y', '%Y/%m/%d %H:%M:%S', '%y/%m/%d')
TYPE_INT, TYPE_FLOAT, TYPE_TEXT = 0, 1, 2
SAMPLE_ROWS = 1000


def detect_encoding(path) -> str:
    with open(path, 'rb') as f:
        data = f.read()
    try:
        data.decode('utf-8')
    except UnicodeDecodeError:
        return FALLBACK_ENCODING
    return TEXT_ENCODING


def detect_separator(heading_line: str) -> str:
    """, ; or tab - whichever occurs most on the heading line."""
    counts = [(heading_line.count(','), ','), (heading_line.count(';'), ';'),
              (heading_line.strip().count('\t'), '\t')]
    return max(counts, key=lambda c: c[0])[1]


def read_head(path, encoding: str, separator: str, rows: int = SAMPLE_ROWS):
    """(heading, first ``rows`` data rows, total data row count)."""
    heading, sample, total = [], [], 0
    with open(path, encoding=encoding, newline='') as f:
        reader = csv.reader(f, delimiter=separator)
        heading = next(reader, [])
        for row in reader:
            total += 1
            if len(sample) < rows:
                sample.append(row)
    return heading, sample, total


def _is_int(value: str) -> bool:
    try:
        number = float(value)
        return number == int(number)
    except (ValueError, OverflowError, TypeError):
        return False


def _is_float(value: str) -> bool:
    try:
        float(value)
    except (ValueError, OverflowError, TypeError):
        return False
    return True


def guess_types(heading, sample) -> list[int]:
    """0 int, 1 decimal, 2 text per column - the plugin's
    determine_column_type: a column is as "wide" as 70 % of its rows say."""
    scores = [0] * len(heading)
    rows = len(sample) + 1
    for row in sample:
        for j, value in enumerate(row[:len(heading)]):
            value = value.replace(',', '.')
            if _is_int(value):
                continue
            scores[j] += 1 if _is_float(value) else 2
    return [min(int(score / (rows * 0.7)), TYPE_TEXT) for score in scores]


def guess_coordinates(heading) -> tuple[str | None, str | None]:
    """The latitude and longitude columns, by name (any word of the
    heading: "Latitude", "lat (deg)", "Y" ...)."""
    lat = lon = None
    for name in heading:
        words = [w.lower() for w in name.replace('(', ' ').split()]
        if lat is None and any(w in LATITUDE_NAMES for w in words):
            lat = name
        if lon is None and any(w in LONGITUDE_NAMES for w in words):
            lon = name
    return lat, lon


def check_date_format(heading, sample, column: str, format_: str):
    """(ok, first date, problem) - the plugin's check_date_format on the raw
    heading and sample (not check_text'd)."""
    if column not in heading:
        return False, None, f'no column named "{column}"'
    index = heading.index(column)
    first = None
    for number, row in enumerate(sample, start=2):
        if index >= len(row) or not row[index].strip():
            continue  # unit rows and sensor-only rows have no time stamp
        value = row[index].strip().strip('"')
        try:
            stamp = datetime.strptime(value, format_)
        except ValueError:
            return False, None, f'row {number} of "{column}" holds "{value}", which is not "{format_}"'
        if first is None:
            first = stamp
    if first is None:
        return False, None, f'column "{column}" holds no date'
    return True, first, ''


def _number(value: str, kind: int):
    value = value.strip().replace(',', '.')
    if not value:
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return int(number) if kind == TYPE_INT else number


def read_frame(path, *, encoding: str, separator: str, types: dict, latitude: str,
               longitude: str, date_column: str = '', date_format: str = '',
               fixed_date: Date | None = None, yield_column: str = '',
               min_yield: float | None = None, max_yield: float | None = None,
               time_shift_seconds: float = 0.0, time_shift_strategy: str = 'nearest',
               time_shift_tolerance: float = 1.0):
    """The file as a DataFrame with ``longitude``, ``latitude``,
    ``time_stamp`` and one column per other heading (original names; typed
    per ``types`` {heading: 0/1/2}). Returns (frame, skipped_rows)."""
    import pandas as pd

    with open(path, encoding=encoding, newline='') as f:
        reader = csv.reader(f, delimiter=separator)
        heading = next(reader, [])
        rows = [row for row in reader if any(v.strip() for v in row)]

    lat_i, lon_i = heading.index(latitude), heading.index(longitude)
    date_i = heading.index(date_column) if date_column else None
    stamps = []
    if date_i is not None:
        for row in rows:
            value = row[date_i].strip().strip('"') if date_i < len(row) else ''
            try:
                stamps.append(datetime.strptime(value, date_format) if value else None)
            except ValueError:
                stamps.append(None)
        if time_shift_seconds:
            rows, _ = shift_import_attributes(rows, stamps, date_i, lon_i, lat_i,
                                              time_shift_seconds, time_shift_strategy,
                                              time_shift_tolerance)

    value_columns = [(i, name) for i, name in enumerate(heading)
                     if i not in (lat_i, lon_i, date_i)]
    yield_i = heading.index(yield_column) if yield_column else None
    data = {'longitude': [], 'latitude': [], 'time_stamp': []}
    for _i, name in value_columns:
        data[name] = []
    skipped = 0
    for n, row in enumerate(rows):
        if len(row) != len(heading) or len(row) < 2:
            skipped += 1
            continue
        lat, lon = _number(row[lat_i], TYPE_FLOAT), _number(row[lon_i], TYPE_FLOAT)
        if lat is None or lon is None or (lat == 0 and lon == 0):
            skipped += 1
            continue
        if yield_i is not None:
            harvest = _number(row[yield_i], TYPE_FLOAT)
            if harvest is None or (max_yield is not None and harvest > max_yield) \
                    or (min_yield is not None and harvest < min_yield):
                skipped += 1
                continue
        data['latitude'].append(lat)
        data['longitude'].append(lon)
        data['time_stamp'].append(stamps[n] if date_i is not None else fixed_date)
        for i, name in value_columns:
            kind = types.get(name, TYPE_TEXT)
            raw = row[i]
            data[name].append(_number(raw, kind) if kind != TYPE_TEXT
                              else (check_text(raw, allow_first_digit=True) if raw.strip() else None))
    frame = pd.DataFrame(data)
    for _i, name in value_columns:   # keep the chosen types even with gaps
        kind = types.get(name, TYPE_TEXT)
        if kind == TYPE_INT:
            frame[name] = frame[name].astype('Int64')
        elif kind == TYPE_FLOAT:
            frame[name] = frame[name].astype('float64')
    return frame, skipped


def add_course(frame):
    """A ``course`` column (degrees from north to the next point) unless the
    file has one - the plugin's create_course_column, done before upload."""
    if any(c.lower() == 'course' for c in frame.columns):
        return frame
    dx = frame['longitude'].shift(-1) - frame['longitude']
    dy = frame['latitude'].shift(-1) - frame['latitude']
    course = (dx.combine(dy, lambda x, y: math.degrees(math.atan2(x, y)) % 360
                         if x == x and y == y and (x or y) else None))
    return frame.assign(course=course.astype('float64'))
