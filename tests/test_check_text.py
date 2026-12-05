"""check_text (support_scripts/__init__.py): letters such as å/ä/ö are
spelled out instead of becoming "_", and the old spelling stays available
for things named before the change - see also the login fallback in
database_scripts/create_new_farm.py. Pure-function tests, no database."""
from unittest import mock

from ..database_scripts.create_new_farm import CreateFarm
from ..support_scripts.__init__ import check_text


def test_swedish_letters_are_spelled_out():
    assert check_text('Hörtegården') == 'hoertegaarden'
    assert check_text('Värnhem öster') == 'vaernhem_oester'
    assert check_text('ÅÄÖ') == 'aaaeoe'


def test_other_nordic_and_german_letters():
    assert check_text('Søndergård') == 'soendergaard'
    assert check_text('Æblehave') == 'aeblehave'
    assert check_text('Müller Straße') == 'mueller_strasse'


def test_accents_are_dropped():
    assert check_text('Café crème') == 'cafe_creme'


def test_latin_letters_that_are_not_letter_plus_accent():
    assert check_text('Łąka') == 'laka'
    assert check_text('Þórður') == 'thordur'
    assert check_text('Bœuf') == 'boeuf'
    assert check_text('Kırşehir') == 'kirsehir'
    assert check_text('Đakovo') == 'dakovo'


def test_cyrillic_and_greek_get_readable_distinct_names():
    assert check_text('Поле 3') == 'pole_3'
    assert check_text('Північ') == 'pivnich'
    assert check_text('Південь') == 'pivden'
    assert check_text('Χωράφι') == 'chorafi'  # accented ά spelled via its base letter


def test_scripts_without_a_spelling_still_become_underscores():
    assert check_text('北田') == '__'
    assert check_text('﻿date') == '_date'  # byte order mark, see TEXT_ENCODING


def test_existing_rules_are_unchanged():
    assert check_text('yield/ha 50%') == 'yield_per_ha_50pct'
    assert check_text('2024 harvest') == '_024_harvest'
    assert check_text('2024 harvest', allow_first_digit=True) == '2024_harvest'


def test_legacy_gives_the_old_spelling():
    assert check_text('Hörtegården', legacy=True) == 'h_rteg_rden'
    assert check_text('Värnhem öster', legacy=True) == 'v_rnhem__ster'
    assert check_text('plain_name', legacy=True) == check_text('plain_name')


def _farm(test_mode=False):
    farm = CreateFarm.__new__(CreateFarm)
    farm.parent_widget = mock.Mock(test_mode=test_mode)
    return farm


def test_login_with_plain_ascii_never_tries_a_fallback():
    farm = _farm()
    with mock.patch.object(CreateFarm, '_can_connect') as can_connect:
        names = farm._login_names('anders', 'secret', 'hortegarden')
    can_connect.assert_not_called()
    assert names == CreateFarm._derive_login('anders', 'secret', 'hortegarden')


def test_login_falls_back_to_the_old_spelling_for_an_existing_farm():
    # A farm created as "Hörtegården" before the change lives in the
    # database "h_rteg_rden" - only the old spelling can connect to it.
    farm = _farm()
    old = CreateFarm._derive_login('anders', 'lösen', 'Hörtegården', legacy=True)
    with mock.patch.object(CreateFarm, '_can_connect',
                           side_effect=lambda u, p, f: (u, p, f) == old):
        names = farm._login_names('anders', 'lösen', 'Hörtegården')
    assert names == old
    assert names[2] == 'h_rteg_rden'


def test_login_prefers_the_new_spelling_when_it_connects():
    farm = _farm()
    new = CreateFarm._derive_login('anders', 'lösen', 'Hörtegården')
    with mock.patch.object(CreateFarm, '_can_connect', return_value=True):
        names = farm._login_names('anders', 'lösen', 'Hörtegården')
    assert names == new
    assert names[2] == 'hoertegaarden'
