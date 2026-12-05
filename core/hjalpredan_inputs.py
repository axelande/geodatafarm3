"""Turning a spraying-journal row into the Hjälpredan's inputs: which
tables apply, which journal fields feed which input, and what is still
missing. Shared by the plugin (support_scripts/hjalpredan_client.py) and the
web site (apps/pesticides, which also serves the tables themselves), so both
read a journal row the same way.

The journal's choices are human labels (see journal_fields._SE_2026_SPRAY);
the lookup takes the vocabulary its tables are keyed on.
"""

# Journal choice text -> the wire value the API expects. The journal
# offers human labels (see journal_fields._SE_2026_SPRAY); the API takes
# the vocabulary its tables are keyed on. Anything not listed is sent as
# nothing rather than guessed - see :func:`_wire`.
NEAREST_OBJECTS = {
    'Nothing requiring a fixed distance': 'none',
    'Open ditch or drain': 'open_ditch',
    'Watercourse or lake': 'watercourse',
    'Drinking water well': 'drinking_water_well',
}
SENSITIVITIES = {'General': 'general', 'Special': 'special'}
SPRAY_QUALITIES = {'Fine': 'fine', 'Medium': 'medium', 'Coarse': 'coarse'}
FOLIAGES = {'Sparse': 'sparse', 'Dense': 'dense'}

# The journal's ``use_type`` choice that means the orchard tables apply.
# Every other use type reads the boom sprayer's.
ORCHARD_USE_TYPE = 'Fruit growing'

# The Hjälpredan is Swedish law: Kemikalieinspektionen's tables plus the
# fixed minimum distances of Naturvårdsverket's NFS 2015:2. It answers a
# question about Swedish fields and nothing else.
COUNTRY = 'SE'


def applies_in(country: str) -> bool:
    """Whether the Hjälpredan governs a farm in ``country``.

    Guards the button that fills the adapted buffer distance in. Offering
    it elsewhere would hand a grower a Swedish number complete with
    edition and page reference - and a confident wrong distance is worse
    than an empty box, because an empty box is visibly the user's to
    fill and a filled one is not.
    """
    return (country or '').strip().upper() == COUNTRY

# The drift-reduction class is recorded in a different journal field per
# variant, because the two books print different classes: 50/75/90 % for the
# bomspruta, 0/25/50/75/90/95/99 % for the fläktspruta. One shared field
# would either cap a fruit grower at 90 %, or offer an arable user a 25 %
# the boom tables have no column for.
BOOM_REDUCTION_FIELD = 'drift_reduction_percent'
ORCHARD_REDUCTION_FIELD = 'drift_reduction_orchard_percent'

# The bomspruta booklet prints its drift-reduction columns on one boom
# height only - the height approved equipment is tested at (p. 19). A boom
# at or below it reads that row, which is the conservative direction since
# distance grows with height; above it the book gives nothing to read and
# the lookup refuses, so the spray-quality columns are the only way in.
REDUCTION_MAX_BOOM_HEIGHT_CM = 50

# What a reading's ``governed_by`` can say. The tables can give a shorter
# distance than NFS 2015:2 allows next to water, in which case the fixed
# minimum wins - and which rule produced the number is part of what makes
# a journal entry defensible.
GOVERNED_BY_TABLE = 'hjalpredan'
GOVERNED_BY_FIXED = 'fixed'

# Wire value -> the journal's own choice text, for reporting a reading
# back to the user in the words the form uses.
OBJECT_LABELS = {wire: label for label, wire in NEAREST_OBJECTS.items()}


def _wire(mapping, value):
    """Translates a journal choice to its wire value, or None.

    None when the choice is blank or is one this plugin does not
    recognise - a user may rename or extend a choice list in the journal
    settings, and sending an unmapped label would have the API reject the
    whole request over a field the caller could simply omit.
    """
    return mapping.get((value or '').strip())


def _number(value):
    """Journal values are text. Returns a float, or None if this one is
    blank or isn't a number - the caller decides whether that is fatal."""
    try:
        return float(str(value).replace(',', '.'))
    except (TypeError, ValueError):
        return None


def variant_for(values) -> str:
    """Which set of tables a journal row reads: ``'orchard'`` for a
    fläktspruta i fruktodling, ``'boom'`` for everything else.

    Taken from the journal's own ``use_type``, so the user never picks
    the variant twice.
    """
    return 'orchard' if (values.get('use_type') or '').strip() == ORCHARD_USE_TYPE \
        else 'boom'


def from_journal_values(values) -> dict:
    """Pulls the Hjälpredan's inputs out of a journal row's values.

    Returns the keyword arguments for the variant :func:`variant_for`
    chooses, with anything the journal did not record left as None - so
    the caller can name exactly which fields are still missing rather
    than sending a half-filled request and reading a 422 back.

    Parameters
    ----------
    values: dict
        keyed by journal field key, as produced by
        widgets.add_data_form.AddDataForm.values.
    """
    shared = {
        'wind_speed_ms': _number(values.get('wind_speed')),
        'sensitivity': _wire(SENSITIVITIES, values.get('sensitivity')),
        'used_dose': _number(values.get('rate')),
        'label_maximum_dose': _number(values.get('label_max_dose')),
        'nearest_object': _wire(NEAREST_OBJECTS, values.get('fixed_buffer_object')),
    }
    if variant_for(values) == 'orchard':
        # No temperature and no boom height in the orchard tables, and the
        # wind speed is the one measured inside the planting - the
        # booklet's own model, not a simplification.
        shared['foliage'] = _wire(FOLIAGES, values.get('foliage'))
        # Its own field, because the two books print different classes -
        # see journal_fields._SE_2026_SPRAY. Reading the boom sprayer's
        # here would cap a fruit grower at 90 % and silently cost them the
        # 95 % and 99 % columns their equipment may be approved for.
        shared['drift_reduction_percent'] = _number(
            values.get(ORCHARD_REDUCTION_FIELD))
        return shared
    shared['temperature_c'] = _number(values.get('temperature_c'))
    shared['boom_height_cm'] = _number(values.get('boom_height_cm'))
    shared['spray_quality'] = _wire(SPRAY_QUALITIES, values.get('spray_quality'))
    shared['drift_reduction_percent'] = _number(
        values.get(BOOM_REDUCTION_FIELD))
    _resolve_boom_columns(shared)
    return shared


def _resolve_boom_columns(prepared) -> None:
    """Picks one of the bomspruta's two column groups, in place.

    Every page of that book has a spray-quality group and a
    drift-reduction group, and the booklet has the operator read one or
    the other (steps 6 and 7) - the lookup rejects a request carrying
    both. A journal legitimately holds both facts, though: a grower knows
    their nozzle gives medium droplets *and* that their equipment is
    approved to 75 %, and filling in both boxes is the natural thing to
    do. So the choice is made here rather than handed to the user as an
    error.

    Drift reduction wins where the book allows it to be read, because
    that is what the equipment was bought for and what its approval
    entitles the operator to. Above :data:`REDUCTION_MAX_BOOM_HEIGHT_CM`
    the book prints no reduction row at all, so spray quality is the only
    reading there. Either way the answer's ``table_inputs`` names the
    column actually read, and its notes carry the booklet's own caveat
    that the equipment's approval conditions - boom height, nozzle
    pressure, 8 km/h - still govern.
    """
    if prepared.get('spray_quality') is None \
            or prepared.get('drift_reduction_percent') is None:
        return
    height = prepared.get('boom_height_cm')
    if height is not None and height <= REDUCTION_MAX_BOOM_HEIGHT_CM:
        prepared['spray_quality'] = None
    else:
        prepared['drift_reduction_percent'] = None


# The inputs each variant cannot be called without, and the journal field
# label to name when one is blank.
REQUIRED_INPUTS = {
    'boom': (('temperature_c', 'Temperature'),
             ('wind_speed_ms', 'Wind speed'),
             ('boom_height_cm', 'Boom height'),
             ('sensitivity', 'Consideration')),
    'orchard': (('wind_speed_ms', 'Wind speed'),
                ('foliage', 'Foliage (orchard)'),
                ('sensitivity', 'Consideration')),
}


def missing_inputs(prepared, variant='boom') -> list:
    """What the user still has to fill in before the lookup can be called.

    Mostly blank fields, but not only: an entry can be complete and still
    unreadable, and naming that here is far better than sending a request
    that comes back 422.

    The dose is checked as a pair: the class is a fraction of the label's
    highest dose, so one of the two without the other tells the lookup
    nothing. Drift reduction is an alternative to spray quality, and only
    on the boom variant - the orchard tables have a 0 % column, so
    leaving it out there is an answer rather than a gap.
    """
    missing = [label for name, label in REQUIRED_INPUTS[variant]
               if prepared.get(name) is None]
    if prepared.get('used_dose') is None or prepared.get('label_maximum_dose') is None:
        missing.append('Dose and label maximum dose')
    if variant == 'boom':
        missing.extend(_missing_boom_columns(prepared))
    return missing


def _missing_boom_columns(prepared) -> list:
    """Whether the bomspruta tables can be read at all for this row.

    Two ways they cannot. Neither column group filled in is the ordinary
    gap. The other is subtler and would otherwise only surface as a 422:
    a drift-reduction class recorded for a boom running higher than the
    book's reduction row, where there is nothing to read and the
    spray-quality columns are the only way to an answer.
    """
    quality = prepared.get('spray_quality')
    reduction = prepared.get('drift_reduction_percent')
    if quality is None and reduction is None:
        return ['Spray quality or drift reduction class']
    height = prepared.get('boom_height_cm')
    if quality is None and height is not None \
            and height > REDUCTION_MAX_BOOM_HEIGHT_CM:
        return ['Spray quality - the drift-reduction columns are only '
                'printed for booms at {} cm or lower'.format(
                    REDUCTION_MAX_BOOM_HEIGHT_CM)]
    return []
