"""User-definable journal fields per operation - the field list the
Add-data form renders, the manual save writes, and the spray-journal
report prints, all read from the farm's own database instead of a Python
literal.

The field definitions, the templates (generic, Sweden 2026 ...) and the
pure logic - how values split between real columns and the jsonb ``extra``
- live in core/journal_fields.py, shared with the web site so an entry made
there lands exactly where one made here does. This module adds what needs
the plugin's database wrapper and Qt: reading and writing the farm's
``journal_fields`` / ``journal_settings`` tables, the lazy migrations, the
history suggestions and the autofill, and the translated labels.

See core/journal_fields.py for why the field list is data and why storage
is split between columns and ``extra``.
"""
from psycopg2 import sql as pgsql
from psycopg2.extras import Json

from .__init__ import TR, PluginRunner, db_rows

try:
    from ..core import journal_fields as _core
except ImportError:  # imported as a top-level package (tests, tools)
    from core import journal_fields as _core

__author__ = 'Axel Horteborn'

# Built-in labels are English literals in the templates and are picked up by
# the .ts extraction under the "JournalFields" context.
_core.translate = lambda label: TR('JournalFields').tr(label)

# The shared part, under the names the rest of the plugin has always used.
TEXT = _core.TEXT
NUMBER = _core.NUMBER
CHOICE = _core.CHOICE
DATE = _core.DATE
BOOL = _core.BOOL
FIELD_TYPES = _core.FIELD_TYPES
COLUMN_BACKED = _core.COLUMN_BACKED
MANUAL_TABLES = _core.MANUAL_TABLES
DEFAULT_TEMPLATE = _core.DEFAULT_TEMPLATE
JournalField = _core.JournalField
remembers_by_default = _core.remembers_by_default
TEMPLATES = _core.TEMPLATES
FIXED_BUFFER_DISTANCES_M = _core.FIXED_BUFFER_DISTANCES_M
fixed_buffer_distance = _core.fixed_buffer_distance
TEMPLATE_LABELS = _core.TEMPLATE_LABELS
COUNTRIES = _core.COUNTRIES
COUNTRY_KEY = _core.COUNTRY_KEY
template_country = _core.template_country
templates_for = _core.templates_for
RESERVED_KEYS = _core.RESERVED_KEYS
make_key = _core.make_key
template_fields = _core.template_fields
split_values = _core.split_values
missing_required = _core.missing_required
extra_of = _core.extra_of
value_of = _core.value_of
SUGGESTION_ROWS = _core.SUGGESTION_ROWS
SUGGESTIONS_PER_FIELD = _core.SUGGESTIONS_PER_FIELD
AUTOFILL_KEYS = _core.AUTOFILL_KEYS
DEFAULT_OPERATOR_KEY = _core.DEFAULT_OPERATOR_KEY
# Used by tests and the settings dialog.
_YES_NO = _core._YES_NO
_GENERIC = _core._GENERIC
_SE_2026_SPRAY = _core._SE_2026_SPRAY
_split_choices = _core.split_choices
_join_choices = _core.join_choices
_template_key = _core.template_key

_FIELDS_TABLE = _core.FIELDS_TABLE
_SETTINGS_TABLE = _core.SETTINGS_TABLE


def farm_country(db) -> str:
    """The farm's country, or '' when it has not been chosen (inferred from
    a national template in use - see core/journal_fields.farm_country)."""
    ensure_tables(db)
    return _core.farm_country(PluginRunner(db))


def set_farm_country(db, country: str) -> None:
    """Records the farm's country. Empty string clears it."""
    set_setting(db, COUNTRY_KEY, (country or '').strip() or None)


# ---------------------------------------------------------------------
# Table creation / migration
# ---------------------------------------------------------------------
def ensure_tables(db) -> None:
    """Creates the journal-field and journal-settings tables if they
    don't exist yet - lazy, like every other table in this codebase (see
    support_scripts.crop_model_settings.ensure_settings_table)."""
    _core.ensure_tables(PluginRunner(db))


def ensure_extra_column(db, table: str) -> None:
    """Lazily adds the jsonb ``extra`` column to a manual table, for farms
    whose database was created before user-defined journal fields existed.
    Rows written before simply have NULL there, which :func:`extra_of`
    reads as "no user-defined fields recorded".

    Parameters
    ----------
    table: str
        Schema-qualified, e.g. ``'spray.manual'``.
    """
    schema, _, name = table.partition('.')
    has_column = db_rows(db.execute_and_return(
        "SELECT 1 FROM information_schema.columns WHERE table_schema = %s"
        " AND table_name = %s AND column_name = 'extra'",
        params=(schema, name)))
    if has_column:
        return
    db.execute_sql(pgsql.SQL("ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS extra jsonb").format(
        tbl=pgsql.SQL('.').join(pgsql.Identifier(p) for p in (schema, name))))


def ensure_seeded(db, operation: str) -> None:
    """Makes sure ``operation`` has a field list, seeding it from the
    default template the first time.

    The "has it been seeded" marker is a :func:`get_setting` row rather
    than "does the table have rows for this operation": a user is allowed
    to disable or delete every field on an operation, and a row-count check
    would silently recreate the whole template, undoing that."""
    ensure_tables(db)
    if get_setting(db, _template_key(operation)) is None:
        apply_template(db, operation, DEFAULT_TEMPLATE)


# ---------------------------------------------------------------------
# Settings key/value
# ---------------------------------------------------------------------
def get_setting(db, key: str, default=None):
    """Reads one journal-level setting (the active template per operation,
    the default operator name, ...)."""
    ensure_tables(db)
    return _core.get_setting(PluginRunner(db), key, default)


def set_setting(db, key: str, value) -> None:
    """Writes one journal-level setting."""
    ensure_tables(db)
    _core.set_setting(PluginRunner(db), key, value)


def active_template(db, operation: str) -> str:
    """Which template ``operation``'s field list was last reset from."""
    return get_setting(db, _template_key(operation), DEFAULT_TEMPLATE)


# ---------------------------------------------------------------------
# Reading / writing the field list
# ---------------------------------------------------------------------
def get_fields(db, operation: str, enabled_only: bool = True) -> list:
    """The configured :class:`JournalField` list for one operation, in
    display order.

    Parameters
    ----------
    enabled_only: bool
        ``True`` (the default) for the form and the report - they should
        only ever see fields the user kept. ``False`` for the settings
        dialog, which has to show the disabled ones in order to let them be
        switched back on.
    """
    ensure_seeded(db, operation)
    return _read_fields(db, operation, enabled_only)


def _read_fields(db, operation: str, enabled_only: bool = True) -> list:
    """The stored field list, without seeding first.

    Split out from :func:`get_fields` because :func:`apply_template` needs
    to know which fields the user added before it writes the template -
    going through the seeding path would recurse on a farm that has never
    been seeded.
    """
    ensure_tables(db)
    return _core.read_fields(PluginRunner(db), operation, enabled_only)


def save_fields(db, operation: str, fields) -> None:
    """Replaces ``operation``'s whole field list with ``fields``.

    Whole-list rather than per-row because that is what the settings
    dialog produces (reorder and delete are as much a part of an edit as
    changing a label)."""
    ensure_tables(db)
    _core.save_fields(PluginRunner(db), operation, fields)


def apply_template(db, operation: str, template: str) -> list:
    """Resets ``operation``'s built-in fields to ``template``'s, keeping
    any the user added themselves (appended after the template's, so the
    regulation's own ordering is preserved in the journal)."""
    ensure_tables(db)
    return _core.apply_template(PluginRunner(db), operation, template)


# ---------------------------------------------------------------------
# Writing a row's values
# ---------------------------------------------------------------------
def json_param(extra):
    """Wraps an ``extra`` dict for a jsonb placeholder. ``None`` for an
    empty payload, so a row with nothing user-defined stores NULL rather
    than an empty object and reads back the same as every pre-migration
    row."""
    return Json(extra) if extra else None


# ---------------------------------------------------------------------
# What was entered here before
# ---------------------------------------------------------------------
def recent_values(db, operation: str, fields, rows: int = SUGGESTION_ROWS,
                  per_field: int = SUGGESTIONS_PER_FIELD) -> dict:
    """What has been entered in each field before, most recent first.

    One query over the operation's last ``rows`` rows rather than a
    ``SELECT DISTINCT`` per field: a configured journal runs to twenty
    fields, and twenty round trips every time the form opens is a visible
    pause for a list that is only a convenience.

    Returns ``{field_key: [value, ...]}``, only for fields that have
    history and ask for it (:attr:`JournalField.suggestible`).
    """
    table = MANUAL_TABLES.get(operation)
    wanted = [f for f in fields if f.suggestible]
    if table is None or not wanted:
        return {}
    ensure_extra_column(db, table)
    column_keys = [f.key for f in wanted if f.storage == 'column']
    needs_extra = any(f.storage == 'extra' for f in wanted)
    select = [pgsql.SQL("extra")] if needs_extra else [pgsql.SQL("NULL")]
    select.extend(pgsql.Identifier(k) for k in column_keys)
    sql = (pgsql.SQL("SELECT ") + pgsql.SQL(', ').join(select)
           + pgsql.SQL(" FROM {tbl} ORDER BY date_ DESC NULLS LAST LIMIT %s").format(
               tbl=pgsql.SQL('.').join(pgsql.Identifier(p) for p in table.split('.'))))
    return _core.group_recent_values(
        wanted, column_keys, db_rows(db.execute_and_return(sql, params=(rows,))), per_field)


# ---------------------------------------------------------------------
# Values that shouldn't be typed by hand
# ---------------------------------------------------------------------
def autofill_values(db, operation: str, field_name: "str | None") -> dict:
    """Values for :data:`AUTOFILL_KEYS` that can be derived from the
    selected field and the farm settings.

    Only keys the caller can actually use are returned; the caller is
    expected to fill *empty* widgets only, so a value the user typed is
    never overwritten (see GeoDataFarm._autofill_add_data_form).
    """
    values = {}
    operator = get_setting(db, DEFAULT_OPERATOR_KEY)
    if operator:
        values['operator'] = operator
    if not field_name:
        return values
    values['location'] = field_name
    area = db_rows(db.execute_and_return(
        "SELECT round((st_area(polygon::geography) / 10000)::numeric, 2)"
        " FROM fields WHERE field_name = %s", params=(field_name,)))
    if area and area[0][0] is not None:
        values['treated_area_ha'] = str(area[0][0])
    return values
