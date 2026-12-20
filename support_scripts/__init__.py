from typing import Self
from datetime import datetime
import os

from qgis.PyQt.QtCore import QCoreApplication

# Read text files as utf-8-sig, never plain utf-8: a byte order mark
# survives into the heading read from the file but not into the combo box
# the user picks a column from - Qt's line edit drops the zero width mark -
# and check_text() then turns it into a leading underscore on one side only,
# so the two names for the same column no longer match. On a file without a
# mark utf-8-sig behaves exactly like utf-8.
TEXT_ENCODING = 'utf-8-sig'


class TR:
    def __init__(self: Self, class_name: str='GeoDataFarm') -> None:
        self.class_name =class_name

    def tr(self: Self, message: str) -> str:
        """Get the translation for a string using Qt translation API.
        We implement this ourselves since we do not inherit QObject.

        Parameters
        ----------
        message: str, String for translation.

        Returns
        -------
        QString
            Translated version of message.
        """
        # noinspection PyTypeChecker,PyArgumentList,PyCallByClass
        return QCoreApplication.translate(self.class_name, message)


# check_text lives in core/naming.py, shared with the web site and the API
# so every client derives the same Postgres names. Re-exported here because
# the plugin imports it from support_scripts everywhere.
try:
    from ..core.naming import check_text  # noqa: F401,E402
except ImportError:  # support_scripts imported as a top-level package (dev scripts)
    from core.naming import check_text  # noqa: F401,E402


def is_placeholder(text: str | None) -> bool:
    """True for an empty choice or a "-- Select … --" placeholder, in any
    language and with any number of dashes.

    Comparing against ``self.tr('--- Select field ---')`` breaks whenever
    the combo box got its text from another translation context (a .ui
    file, Populate) than the class doing the check: then a French
    "-- Sélectionner un champ --" or a Portuguese "--- Selecionar cultura
    ---" got through as a real field or crop name (server log, 2026-10/11).
    """
    text = (text or '').strip()
    return not text or (text.startswith('--') and text.endswith('--'))


def isfloat(x: str) -> bool:
    """Checks if the inserted value is of float type

    Parameters
    ----------
    x: str

    Returns
    -------
    bool
    """
    try:
        a = float(x)
    except (ValueError, OverflowError, TypeError):
        return False
    else:
        return True


def db_rows(result) -> list:
    """Normalises a ``DB.execute_and_return()`` result to always be a
    list of rows.

    On failure (with ``return_failure=False``, the default), that method
    returns a plain error *string* instead of rows - ``'There were an
    error..'`` in test mode, or nothing at all otherwise (it shows the
    error itself and returns the same string). A bare ``result or []``
    guard doesn't catch this, since a non-empty string is truthy: the
    caller ends up iterating it character by character, each character
    then failing to unpack/index as if it were a row - a confusing
    IndexError/ValueError far from the real cause. Wrap every
    ``execute_and_return`` call site that iterates its result with this
    instead of ``result or []``.

    Parameters
    ----------
    result

    Returns
    -------
    list
    """
    return result if isinstance(result, list) else []


class PluginRunner:
    """The plugin's ``DB`` as a core runner (core/sql_runner.py): ``rows``
    and ``run``, so core storage code can use the plugin's connection."""

    def __init__(self, db):
        self.db = db

    def rows(self, sql, params=None):
        return db_rows(self.db.execute_and_return(sql, params=params))

    def run(self, sql, params=None):
        self.db.execute_sql(sql, params=params)


def isint(x: str) -> bool:
    """Checks if the inserted value is of int type

    Parameters
    ----------
    x: str

    Returns
    -------
    bool
    """
    try:
        a = float(x)
        b = int(a)
    except (ValueError, OverflowError, TypeError):
        return False
    else:
        return a == b


def check_date_format(sample: list, column: str,
                      format_: str) -> tuple[bool, datetime | None, str]:
    """Checks that the date format matches the selected format

    Parameters
    ----------
    sample: list
        the sample of the data including a heading row
    column: str
        the column in the heading row containing the date
    format_: str
        the format of the date

    Returns
    -------
    tuple[bool, datetime | None, str]
        Whether the sample matched the format, the first date read from it,
        and - when it did not match - what stood in the way. Saying only that
        the format was wrong leaves the one person who can fix it guessing at
        which column and which value were meant.
    """
    heading_row = sample[0] if sample else []
    if column not in heading_row:
        return False, None, (f'no column named "{column}" among '
                             f'{len(heading_row)} columns: {heading_row}')
    index = heading_row.index(column)
    first_date = None
    for number, row in enumerate(sample[1:], start=2):
        if index >= len(row) or not row[index].strip():
            # An export can carry a unit row right under the heading, and rows
            # that only report a sensor reading can leave the stamp out. The
            # import drops those rows, so they must not condemn the format.
            continue
        value = row[index].strip().strip('"')
        try:
            date = datetime.strptime(value, format_)
        except ValueError:
            return False, None, (f'row {number} of column "{column}" holds '
                                 f'"{value}", which is not "{format_}"')
        if first_date is None:
            first_date = date
    if first_date is None:
        return False, None, f'column "{column}" holds no date at all'
    return True, first_date, ''


def error_in_sign(sign):
    if sign in ['+', '-', '*', '/']:
        return False
    return True

def getfile_insensitive(path: str) -> str:
    directory, filename = os.path.split(path)
    directory, filename = (directory or '.'), filename.lower()
    for f in os.listdir(directory):
        newpath = os.path.join(directory, f)
        if os.path.isfile(newpath) and f.lower() == filename:
            return newpath
    return "Not found"
