"""Journal fields: what each operation's manual entry records, and how a
form's values are split between real columns and the jsonb ``extra``.

Shared by the QGIS plugin (support_scripts/journal_fields.py adds the
database and Qt parts) and the web site, so a spraying entered on the web
lands in exactly the same columns as one entered in QGIS, under the same
template. No Qt; the storage functions at the end run through a runner
(core/sql_runner.py) so both clients share the same SQL.

Why the field list is data rather than code: what a spraying journal must
contain is set by national regulation, not by this plugin. Sweden's
Jordbruksverket adds eight new required items from 2026, and another
country's list differs. A :data:`TEMPLATES` entry seeds the farm's
``public.journal_fields`` table, and from then on that table *is* the
configuration (see the plugin's journal-field settings dialog).

Storage is split in two on purpose:

* Fields whose ``key`` is already a real column on the operation's manual
  table (:data:`COLUMN_BACKED`) keep writing to that column - the report
  generator, crop simulation and fertilizer-timing model read them.
* Everything else goes into a single ``extra`` jsonb column. A field the
  user never fills in is simply absent from ``extra``.

Labels and choices are English literals. :func:`translate` turns a label
into the reader's language; each client sets it once (the plugin to Qt's
translator, the web to Django's gettext). A label the user typed has no
translation and comes back unchanged.
"""
from collections.abc import Callable
from typing import Self

from .naming import check_text
from .sql_runner import ident

# Table names in every farm's public schema.
FIELDS_TABLE = 'journal_fields'
SETTINGS_TABLE = 'journal_settings'

# Set by each client - see the module docstring.
translate: Callable[[str], str] = lambda label: label  # noqa: E731

# Field types a journal field can have. Drives which input a form shows and
# nothing else - every value is stored as text/jsonb regardless, so changing
# a field's type never invalidates data already recorded under it.
TEXT = 'text'
NUMBER = 'number'
CHOICE = 'choice'
DATE = 'date'
BOOL = 'bool'
FIELD_TYPES = (TEXT, NUMBER, CHOICE, DATE, BOOL)

# The columns that physically exist on each operation's manual table (see
# core.farm_schema). A journal field whose key is listed here writes to
# that column; anything else goes to the jsonb ``extra`` column.
COLUMN_BACKED = {
    'plant': ('variety', 'spacing', 'seed_rate', 'saw_depth'),
    'ferti': ('variety', 'rate', 'nutrient', 'saw_depth'),
    'spray': ('variety', 'rate', 'wind_speed', 'wind_dir'),
    'harvest': ('total_yield', 'yield'),
    'soil': ('clay', 'humus', 'ph', 'rx'),
    'plowing': ('depth',),
    'harrowing': ('depth',),
}

# operation id -> schema-qualified manual table.
MANUAL_TABLES = {
    'plant': 'plant.manual',
    'ferti': 'ferti.manual',
    'spray': 'spray.manual',
    'harvest': 'harvest.manual',
    'soil': 'soil.manual',
    'plowing': 'other.plowing_manual',
    'harrowing': 'other.harrowing_manual',
}

# Which operations record a crop, and which mark manual rows with
# table_ = 'None' (the imported-data marker) - as the plugin's Add-data form.
NEEDS_CROP = frozenset(('plant', 'ferti', 'spray', 'harvest'))
TABLE_NONE = frozenset(('plant', 'ferti', 'spray', 'harvest', 'soil'))

DEFAULT_TEMPLATE = 'generic'


def remembers_by_default(field_type: str) -> bool:
    """Whether a field of this type starts out offering its own history.

    Free text and numbers do: on a spraying journal the operator, the
    nozzle, the pressure, the registration number and the buffer distances
    are the same entry most days. A date is different every time, and a
    fixed choice list and a checkbox already are the shortlist.
    """
    return field_type in (TEXT, NUMBER)


class JournalField:
    """One configurable field on one operation's manual form."""

    __slots__ = ('operation', 'key', 'label', 'unit', 'field_type',
                 'choices', 'required', 'sort_order', 'enabled', 'builtin',
                 'remember')

    def __init__(self: Self, operation: str, key: str, label: str,
                 unit: "str | None" = None, field_type: str = TEXT,
                 choices: tuple = (), required: bool = False,
                 sort_order: int = 0, enabled: bool = True,
                 builtin: bool = True, remember: "bool | None" = None) -> None:
        self.operation = operation
        self.key = key
        self.label = label
        self.unit = unit or None
        self.field_type = field_type if field_type in FIELD_TYPES else TEXT
        self.choices = tuple(choices)
        self.required = bool(required)
        self.sort_order = int(sort_order)
        self.enabled = bool(enabled)
        self.builtin = bool(builtin)
        # None means "whatever suits this type" rather than a hard default,
        # so a template entry only has to say so when it wants the opposite.
        self.remember = remembers_by_default(self.field_type) \
            if remember is None else bool(remember)

    @property
    def suggestible(self: Self) -> bool:
        """Whether this field should offer what was entered in it before:
        the user left "Remember" ticked *and* a past value is a plausible
        next value (not a date or a fixed choice list)."""
        return self.remember and self.field_type in (TEXT, NUMBER)

    @property
    def storage(self: Self) -> str:
        """``'column'`` if this field writes to a real column on the
        operation's manual table, ``'extra'`` if it lives in the jsonb
        column - see the module docstring."""
        return 'column' if self.key in COLUMN_BACKED.get(self.operation, ()) else 'extra'

    def translated_label(self: Self) -> str:
        """The label in the reader's language (see :func:`translate`)."""
        return translate(self.label)

    def __repr__(self: Self) -> str:
        return f'<JournalField {self.operation}.{self.key}>'

    def __eq__(self: Self, other) -> bool:
        if not isinstance(other, JournalField):
            return NotImplemented
        return all(getattr(self, s) == getattr(other, s) for s in self.__slots__)


def _f(key, label, unit=None, field_type=TEXT, choices=(), required=False,
       remember=None):
    """Terser spelling of a template entry - the operation and sort_order
    are filled in by :func:`template_fields`."""
    return dict(key=key, label=label, unit=unit, field_type=field_type,
                choices=tuple(choices), required=required, remember=remember)


# Yes/No rather than a bool for the fields Jordbruksverket's form asks to be
# answered in words ("ange Ja eller Nej"): an unticked checkbox can't tell
# "no" from "not answered yet", and on a journal that distinction is the
# difference between a documented decision and a gap.
_YES_NO = ('', 'Yes', 'No')

# 'generic' reproduces exactly the fields the plugin's Add-data form has
# always shown, so a farm that never opens the journal-field settings sees
# no change at all. Every other template is opt-in.
_GENERIC = {
    'plant': [
        _f('variety', 'Variety'),
        _f('seed_rate', 'Seed rate', 'kg/ha', NUMBER),
        _f('spacing', 'Spacing', 'cm', NUMBER),
        _f('saw_depth', 'Sowing depth', 'cm', NUMBER)],
    'ferti': [
        _f('variety', 'Variety'),
        _f('nutrient', 'Nutrient', None, CHOICE, ('N', 'P', 'K', 'Mg', 'S', 'Na')),
        _f('rate', 'Rate', 'kg/ha', NUMBER),
        _f('saw_depth', 'Sowing depth', 'cm', NUMBER)],
    'spray': [
        _f('variety', 'Variety'),
        _f('rate', 'Rate', 'kg/ha', NUMBER),
        _f('wind_speed', 'Wind speed', 'm/s', NUMBER),
        _f('wind_dir', 'Wind direction', 'deg', NUMBER)],
    'harvest': [
        _f('yield', 'Yield', 'kg/ha', NUMBER),
        _f('total_yield', 'Total yield', 'tonnes', NUMBER)],
    'soil': [
        _f('clay', 'Clay', '%', NUMBER),
        _f('humus', 'Humus', '%', NUMBER),
        _f('ph', 'pH (0-14)', None, NUMBER),
        _f('rx', 'Average Rx', None, NUMBER)],
    'plowing': [_f('depth', 'Depth', 'cm', NUMBER)],
    'harrowing': [_f('depth', 'Depth', 'cm', NUMBER)],
}

# Jordbruksverket's documentation requirements for plant protection
# products as they stand from 2026, in the order of their own form, plus the
# three a sprayer operator needs and the regulation doesn't ask for (water
# volume, nozzle type, pressure).
#
# ``variety`` and ``rate`` are reused rather than replaced: they are the
# existing spray.manual columns the report generator and the fertilizer/crop
# models already read, and for a spraying they have always meant "what was
# applied" and "how much" - here they just get the labels the regulation uses.
_SE_2026_SPRAY = [
    _f('purpose', 'Purpose of the treatment', None, CHOICE,
       ('', 'Weeds', 'Fungi', 'Insects', 'Growth regulation', 'Other'), required=True),
    _f('use_type', 'Type of use', None, CHOICE,
       ('', 'Field', 'Fruit growing', 'Golf course', 'Forest', 'Other'), required=True),
    # Place and treated area are filled in from the selected field
    # (autofill), so a history list of them would only repeat what the form
    # already knows - unlike the operator, which is usually the same name.
    _f('location', 'Place of application', None, TEXT, required=True,
       remember=False),
    _f('operator', 'Operator', None, TEXT, required=True),
    _f('eppo_code', 'Crop or situation (EPPO code)', None, TEXT, required=True),
    _f('bbch', 'Growth stage (BBCH)', None, TEXT, required=True),
    _f('variety', 'Plant protection product', None, TEXT, required=True),
    _f('reg_number', 'Registration number', None, TEXT, required=True),
    _f('rate', 'Dose', 'kg/ha or l/ha', NUMBER, required=True),
    _f('treated_area_ha', 'Treated area', 'ha', NUMBER, required=True,
       remember=False),
    # Both buffer rows on Jordbruksverket's form ask for the object *and*
    # the distance in whole metres - a bare "6" documents nothing. The fixed
    # row's object is a fixed list because the distance follows from it in
    # law (NFS 2015:2, see FIXED_BUFFER_DISTANCES_M); the adapted row's
    # object is free text (a dwelling, an organic holding, a bee yard ...).
    _f('sensitivity', 'Consideration', None, CHOICE,
       ('', 'General', 'Special')),
    _f('fixed_buffer_object', 'Fixed buffer zone - object', None, CHOICE,
       ('', 'Nothing requiring a fixed distance', 'Open ditch or drain',
        'Watercourse or lake', 'Drinking water well'), required=True),
    _f('fixed_buffer_m', 'Fixed buffer zone - distance', 'm', NUMBER,
       required=True),
    _f('adapted_buffer_object', 'Adapted buffer zone - object', None, TEXT,
       required=True),
    _f('adapted_buffer_m', 'Adapted buffer zone - distance', 'm', NUMBER,
       required=True),
    _f('flowering_vegetation', 'Flowering vegetation', None, CHOICE, _YES_NO),
    _f('phi_days', 'Pre-harvest interval', 'days', NUMBER),
    _f('harvest_date', 'Harvest date', None, DATE),
    # Jordbruksverket's form heads every application column with "Datum:"
    # *and* "Klockslag:", so the time of day is required alongside the date.
    # The date itself is the row's date_ column, outside this list.
    _f('spray_time', 'Time of day', None, TEXT, required=True),
    _f('water_volume_l_ha', 'Water volume', 'l/ha', NUMBER),
    # Not required by the regulation, but a farm with more than one sprayer
    # cannot reconstruct a treatment from the nozzle alone.
    _f('equipment', 'Sprayer', None, TEXT),
    _f('nozzle_type', 'Nozzle type', None, TEXT),
    # The remaining Hjälpredan inputs. Spray quality and drift-reduction
    # class come from the equipment manufacturer, so they are recorded
    # rather than derived from the nozzle name.
    _f('spray_quality', 'Spray quality', None, CHOICE,
       ('', 'Fine', 'Medium', 'Coarse')),
    _f('drift_reduction_percent', 'Drift reduction class', '%', CHOICE,
       ('', '50', '75', '90')),
    _f('boom_height_cm', 'Boom height', 'cm', CHOICE,
       ('', '25', '40', '50', '60')),
    # Asked only by the orchard variant of the Hjälpredan; an arable farm
    # switches them off in the journal settings.
    _f('foliage', 'Foliage (orchard)', None, CHOICE,
       ('', 'Sparse', 'Dense')),
    # Separate from the boom sprayer's because the two books print different
    # classes (0 % is the fläktspruta booklet's own instruction when the
    # sprayer's drift properties are not known).
    _f('drift_reduction_orchard_percent', 'Drift reduction class (orchard)',
       '%', CHOICE, ('', '0', '25', '50', '75', '90', '95', '99')),
    # The dose column is a fraction of the label's *highest* dose.
    _f('label_max_dose', 'Label maximum dose', 'kg/ha or l/ha', NUMBER),
    _f('pressure_bar', 'Pressure', 'bar', NUMBER),
    _f('wind_speed', 'Wind speed', 'm/s', NUMBER),
    _f('wind_dir', 'Wind direction', 'deg', NUMBER),
    _f('temperature_c', 'Temperature', 'C', NUMBER),
]

# A template only has to say what it changes: template_fields falls back to
# 'generic' for any operation it doesn't list.
TEMPLATES = {
    'generic': _GENERIC,
    'se_2026': dict(_GENERIC, spray=_SE_2026_SPRAY),
}

# Naturvårdsverket's fixed minimum distances (NFS 2015:2), keyed by the
# choice the journal offers for ``fixed_buffer_object``. Keyed on the
# English choice text; if a user renames one the lookup simply misses and
# the distance is typed by hand. ``None`` means "no fixed distance applies".
FIXED_BUFFER_DISTANCES_M = {
    'Nothing requiring a fixed distance': None,
    'Open ditch or drain': 2,
    'Watercourse or lake': 6,
    'Drinking water well': 12,
}


def fixed_buffer_distance(choice) -> "int | None":
    """The NFS 2015:2 distance for a ``fixed_buffer_object`` choice, or None
    if the choice is blank, unrecognised, or means no fixed distance."""
    return FIXED_BUFFER_DISTANCES_M.get((choice or '').strip())


# The template picker: (key, label, country). ``None`` = no national claim.
TEMPLATE_LABELS = (
    ('generic', 'Generic (no national requirements)', None),
    ('se_2026', 'Sweden - Jordbruksverket 2026', 'SE'),
)

# The countries a farm can be set to - only those with something
# country-specific, plus "not set".
COUNTRIES = (
    ('', 'Not set'),
    ('SE', 'Sweden'),
)

# Where the farm's country is kept. NOT derived from a UI language: plenty
# of growers run QGIS in English from a Swedish farm, and a language is not
# a jurisdiction.
COUNTRY_KEY = 'country'


def template_country(template: str) -> "str | None":
    """Which country's rules a template encodes, or None."""
    for key, _label, country in TEMPLATE_LABELS:
        if key == template:
            return country
    return None


def templates_for(country: str) -> tuple:
    """The templates worth offering a farm in ``country``: all when the
    country is unset, else the country-neutral ones plus that country's."""
    return tuple(entry for entry in TEMPLATE_LABELS
                 if not country or entry[2] in (None, country))


def template_key(operation: str) -> str:
    """The journal_settings key that records an operation's template."""
    return f'template:{operation}'


# Column names every manual row already uses for something else. A
# user-added field must not claim one of these as its key.
RESERVED_KEYS = frozenset(
    ('field', 'crop', 'date_', 'date_text', 'other', 'table_', 'extra'))


def make_key(label: str, taken=()) -> str:
    """A storage key for a user-added field, derived from its label: stable,
    unique within the operation, and safe as a jsonb key and (for the
    built-in names) as an SQL identifier."""
    base = check_text(label).strip('_') or 'field'
    taken = set(taken) | RESERVED_KEYS
    key, n = base, 2
    while key in taken:
        key = f'{base}_{n}'
        n += 1
    return key


def template_fields(template: str, operation: str) -> list:
    """The :class:`JournalField` list a template defines for one operation,
    falling back to ``'generic'`` for an operation the template doesn't
    override."""
    spec = TEMPLATES.get(template, _GENERIC).get(operation)
    if spec is None:
        spec = _GENERIC.get(operation, [])
    return [JournalField(operation=operation, sort_order=i * 10, builtin=True, **entry)
            for i, entry in enumerate(spec)]


def all_template_texts() -> set[str]:
    """Every label, unit and choice the templates show - what a client's
    translations must cover."""
    texts = set()
    for template in TEMPLATES.values():
        for spec in template.values():
            for entry in spec:
                texts.add(entry['label'])
                texts.update(c for c in entry['choices'] if c)
    return texts


def split_choices(choices) -> tuple:
    """Choices are stored newline-separated; an entry may legitimately be
    the empty string (that is how a CHOICE field offers "not answered"), so
    the split must not filter blanks out."""
    if not choices:
        return ()
    return tuple(choices.split('\n'))


def join_choices(choices) -> "str | None":
    return '\n'.join(choices) if choices else None


# The SELECT that reads an operation's configured fields (enabled ones,
# display order). One shape for every client.
SELECT_FIELDS_SQL = (
    "SELECT field_key, label, unit, field_type, choices, required,"
    " sort_order, enabled, builtin, remember FROM public.journal_fields"
    " WHERE operation = %s{enabled} ORDER BY sort_order, field_key")


def field_from_row(operation: str, row) -> JournalField:
    """A :class:`JournalField` from one row of :data:`SELECT_FIELDS_SQL`."""
    (key, label, unit, field_type, choices, required, sort_order, enabled,
     builtin, remember) = row
    return JournalField(
        operation=operation, key=key, label=label, unit=unit,
        field_type=field_type, choices=split_choices(choices),
        required=required, sort_order=sort_order, enabled=enabled,
        builtin=builtin, remember=remember)


def split_values(fields, values) -> tuple:
    """Splits form values into the real columns and the jsonb ``extra``
    payload. Empty values are dropped from ``extra`` rather than stored as
    nulls, so a field left blank is simply absent.

    Returns ``(column_values, extra_values)``.
    """
    columns, extra = {}, {}
    for field in fields:
        value = values.get(field.key)
        if field.storage == 'column':
            columns[field.key] = value if value not in ('', None) else None
        elif value not in ('', None):
            extra[field.key] = value
    return columns, extra


def normalise_number(text: str) -> str:
    """A decimal comma becomes a decimal point on NUMBER fields - only when
    the result actually parses as a number, so free-form entries like
    "2,5 l/ha per pass" stay exactly as typed. Everything is stored as
    text, and every downstream ``float()`` chokes on "2,5"."""
    swapped = text.replace(',', '.')
    try:
        float(swapped)
    except ValueError:
        return text
    return swapped


def form_value(field, raw) -> "str | None":
    """A submitted value as the plugin's Add-data form stores it: text or
    None; a ticked BOOL is "Yes"; a NUMBER gets :func:`normalise_number`."""
    if field.field_type == BOOL:
        return 'Yes' if raw in (True, 'Yes', 'on', 'true', '1') else None
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    return normalise_number(text) if field.field_type == NUMBER else text


def missing_required(fields, values) -> list:
    """The labels of every required field left blank. Empty list means the
    row can be saved."""
    return [f.translated_label() for f in fields
            if f.required and values.get(f.key) in ('', None)]


def extra_of(row_value) -> dict:
    """A row's ``extra`` column as a dict (NULL for rows written before the
    column existed)."""
    return row_value if isinstance(row_value, dict) else {}


def value_of(field, row_columns, extra) -> str:
    """One field's value for display, from wherever that field is stored."""
    if field.storage == 'column':
        value = row_columns.get(field.key)
    else:
        value = extra.get(field.key)
    return '' if value is None else str(value)


# History suggestions: how many past rows to look back over, and how many
# distinct values to offer per field.
SUGGESTION_ROWS = 300
SUGGESTIONS_PER_FIELD = 12


def group_recent_values(wanted, column_keys, rows,
                        per_field: int = SUGGESTIONS_PER_FIELD) -> dict:
    """``{field_key: [value, ...]}`` from manual rows newest first, each row
    ``(extra, *column_values)`` in ``column_keys`` order. Most recent first,
    de-duplicated; a field nobody has filled in is absent."""
    found = {}
    for row in rows:
        extra = extra_of(row[0])
        row_columns = dict(zip(column_keys, row[1:]))
        for field in wanted:
            value = value_of(field, row_columns, extra).strip()
            if not value:
                continue
            seen = found.setdefault(field.key, [])
            if value not in seen and len(seen) < per_field:
                seen.append(value)
    return found


# Journal keys that can be filled in from what is already known: the field
# that was picked, and the farm's default operator.
AUTOFILL_KEYS = ('location', 'treated_area_ha', 'operator')
DEFAULT_OPERATOR_KEY = 'default_operator'


# ---------------------------------------------------------------------
# Storage: the farm's public.journal_fields / public.journal_settings.
# Each function takes a runner (see core/sql_runner.py).
# ---------------------------------------------------------------------
def ensure_tables(db) -> None:
    """Creates the journal-field and journal-settings tables if they don't
    exist yet, and adds ``remember`` to a field table made before it
    existed (defaulting to true, so a configured farm gets history
    suggestions straight away)."""
    db.run(
        "CREATE TABLE IF NOT EXISTS public." + ident(FIELDS_TABLE) + " ("
        " operation text NOT NULL, field_key text NOT NULL, label text NOT NULL,"
        " unit text, field_type text NOT NULL DEFAULT 'text', choices text,"
        " required boolean NOT NULL DEFAULT false,"
        " sort_order integer NOT NULL DEFAULT 0,"
        " enabled boolean NOT NULL DEFAULT true,"
        " builtin boolean NOT NULL DEFAULT true,"
        " remember boolean NOT NULL DEFAULT true,"
        " PRIMARY KEY (operation, field_key))")
    has_remember = db.rows(
        "SELECT 1 FROM information_schema.columns WHERE table_schema = 'public'"
        " AND table_name = %s AND column_name = 'remember'", (FIELDS_TABLE,))
    if not has_remember:
        db.run("ALTER TABLE public." + ident(FIELDS_TABLE)
               + " ADD COLUMN IF NOT EXISTS remember boolean NOT NULL DEFAULT true")
    db.run(
        "CREATE TABLE IF NOT EXISTS public." + ident(SETTINGS_TABLE) + " ("
        " setting_key text PRIMARY KEY, setting_value text)")


def get_setting(db, key: str, default=None):
    """One journal-level setting (an operation's template, the default
    operator, the country, ...). The tables must exist."""
    rows = db.rows("SELECT setting_value FROM public." + ident(SETTINGS_TABLE)  # nosec B608
                   + " WHERE setting_key = %s", (key,))
    return rows[0][0] if rows else default


def set_setting(db, key: str, value) -> None:
    db.run(
        "INSERT INTO public." + ident(SETTINGS_TABLE) + " (setting_key, setting_value)"  # nosec B608
        " VALUES (%s, %s) ON CONFLICT (setting_key)"
        " DO UPDATE SET setting_value = EXCLUDED.setting_value",
        (key, None if value is None else str(value)))


def read_fields(db, operation: str, enabled_only: bool = True) -> list:
    """The stored field list, in display order, without seeding."""
    sql = SELECT_FIELDS_SQL.format(enabled=" AND enabled" if enabled_only else "")
    return [field_from_row(operation, row) for row in db.rows(sql, (operation,))]


def save_fields(db, operation: str, fields) -> None:
    """Replaces ``operation``'s whole field list (delete-then-insert keeps
    the stored sort_order in step with the order the user sees)."""
    db.run("DELETE FROM public." + ident(FIELDS_TABLE) + " WHERE operation = %s",  # nosec B608
           (operation,))
    for i, field in enumerate(fields):
        db.run(
            "INSERT INTO public." + ident(FIELDS_TABLE) + " (operation, field_key,"  # nosec B608
            " label, unit, field_type, choices, required, sort_order, enabled,"
            " builtin, remember) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (operation, field.key, field.label, field.unit, field.field_type,
             join_choices(field.choices), field.required, i * 10,
             field.enabled, field.builtin, field.remember))


def apply_template(db, operation: str, template: str) -> list:
    """Resets ``operation``'s built-in fields to ``template``'s, keeping any
    the farm added itself (after the template's, so the regulation's own
    order is kept), and records the template."""
    custom = [f for f in read_fields(db, operation, enabled_only=False) if not f.builtin]
    fields = template_fields(template, operation)
    known = {f.key for f in fields}
    fields.extend(f for f in custom if f.key not in known)
    save_fields(db, operation, fields)
    set_setting(db, template_key(operation), template)
    return fields


def farm_country(db) -> str:
    """The farm's country, or '' when it has not been chosen.

    Falls back to inferring it from the templates in use: a farm whose
    spraying journal is on ``se_2026`` has adopted Jordbruksverket's
    requirements. Once chosen, the setting wins. One query, since this
    runs at startup against a remote database."""
    rows = db.rows(
        "SELECT setting_key, setting_value FROM public." + ident(SETTINGS_TABLE)  # nosec B608
        + " WHERE setting_key = %s OR setting_key LIKE 'template:%%'", (COUNTRY_KEY,))
    settings = dict(rows)
    if settings.get(COUNTRY_KEY):
        return settings[COUNTRY_KEY]
    for operation in MANUAL_TABLES:
        country = template_country(settings.get(template_key(operation)) or DEFAULT_TEMPLATE)
        if country:
            return country
    return ''
