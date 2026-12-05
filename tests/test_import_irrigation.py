"""Tests for the Raindancer irrigation import (import_data/handle_irrigation.py)
and the weather schema's per-year storage (database_scripts/weather_store.py)
plus the move from the old per-field tables (database_scripts/
weather_migration.py).

Uses the shared ``gdf``/database fixture like tests/test_import_data.py, so
it must run as part of the full suite (`pytest tests`), not on its own -
see tests/conftest.py and the project's stateful/order-dependent test setup.
No network access needed - MyRainDancer.get_operation_data is mocked.

Everything here uses the year 2097, so it can't collide with the 2024
fixtures tests/test_n_crop_simulation.py builds in the same shared tables.
"""
from datetime import date
from unittest import mock

from qgis.PyQt.QtCore import QDate

from ..GeoDataFarm import GeoDataFarm
from ..database_scripts import weather_migration, weather_store
from ..import_data.handle_irrigation import IrrigationHandler
from . import gdf

_YEAR = 2097
_EVENTS = 'irrigation_events_{}'.format(_YEAR)
_WEATHER = 'weather_{}'.format(_YEAR)
_GRID = 'irrigation_{}'.format(_YEAR)


def _operation(guid='5b8f9a8e-0000-4000-8000-000000000001', day=15, mm=18.5,
               width=30.0, origin=(13.555, 55.395), destination=(13.557, 55.396)):
    """A Raindancer operation shaped like the real API's (see the
    raindancer-api-payload notes): UTC start/end, widths, machine name.
    The default line lies well inside test_field (tests/test_field.py:
    roughly lat 55.394-55.397, lng 13.552-13.560)."""
    return {
        'guid': guid,
        'start': {'year': _YEAR, 'month': 6, 'day': day - 1, 'hour': 20, 'minute': 36, 'second': 0},
        'end': {'year': _YEAR, 'month': 6, 'day': day, 'hour': 13, 'minute': 13, 'second': 0},
        'finished': {'year': _YEAR, 'month': 6, 'day': day, 'hour': 13, 'minute': 16, 'second': 0},
        'origin': {'lng': origin[0], 'lat': origin[1]},
        'destination': {'lng': destination[0], 'lat': destination[1]},
        'precipitation': mm, 'totalVolume': 438.0, 'distTotal': 395.0,
        'widthLeft': width, 'widthRight': width, 'preparedOnly': False,
        'missionDetails': {'operationText': '04 100-380 kanon xx-auf 14'},
    }


def _drop_test_tables(db):
    for table in (_EVENTS, _WEATHER, _GRID, 'test_field_weather_{}'.format(_YEAR),
                  'test_field_irrigation_events_{}'.format(_YEAR),
                  'gone_field_weather_{}'.format(_YEAR)):
        db.execute_sql('DROP TABLE IF EXISTS weather.{}'.format(table))


def _rows(db, sql, params=None):
    return db.execute_and_return(sql, params=params)


# -- parsing (no database) -------------------------------------------------

def test_parse_raindancer_operation_keeps_times_widths_and_machine():
    run = weather_store.parse_raindancer_operation(_operation(width=24.0))

    assert run['run_key'] == '5b8f9a8e-0000-4000-8000-000000000001'
    assert run['date_'] == date(_YEAR, 6, 15)
    assert run['start_ts'].hour == 20 and run['start_ts'].tzinfo is not None
    assert run['end_ts'].hour == 13
    assert run['width_left_m'] == 24.0 and run['width_right_m'] == 24.0
    assert run['machine'] == '04 100-380 kanon'
    assert run['srid'] == 32633  # UTM 33N for southern Sweden


def test_parse_raindancer_operation_skips_unfinished_and_prepared_runs():
    unfinished = _operation()
    unfinished['finished'] = None
    prepared = _operation()
    prepared['preparedOnly'] = True

    assert weather_store.parse_raindancer_operation(unfinished) is None
    assert weather_store.parse_raindancer_operation(prepared) is None


def test_parse_raindancer_operation_defaults_width_and_key_for_old_payloads():
    # Payloads seen in the old tests had only finished/origin/destination/
    # precipitation - no guid and no widths.
    op = {'finished': {'year': _YEAR, 'month': 6, 'day': 15},
          'origin': {'lng': 13.555, 'lat': 55.395},
          'destination': {'lng': 13.557, 'lat': 55.396}, 'precipitation': 18.5}

    run = weather_store.parse_raindancer_operation(op)

    assert run['width_left_m'] == weather_store.DEFAULT_HALF_WIDTH_M
    assert run['run_key'].startswith('rd:')


# -- storing runs ----------------------------------------------------------

def test_store_operations_logs_one_row_per_field_with_the_real_run(gdf: GeoDataFarm):
    _drop_test_tables(gdf.db)
    handler = IrrigationHandler(gdf)

    summary = handler.store_operations([_operation()])

    assert summary == {'stored': 1, 'new': 1, 'outside_fields': 0}
    rows = _rows(gdf.db,
                 "SELECT field_name, date_, irrigation_mm, machine, width_left_m,"
                 " source, st_area(polygon::geography), st_npoints(line)"
                 " FROM weather.{}".format(_EVENTS))
    assert len(rows) == 1
    field_name, day, mm, machine, width, source, area, npoints = rows[0]
    assert field_name == 'test_field'
    assert day.isoformat() == '{}-06-15'.format(_YEAR)
    assert (mm, machine, width, source) == (18.5, '04 100-380 kanon', 30.0, 'raindancer')
    assert area > 0 and npoints == 2

    _drop_test_tables(gdf.db)


def test_store_operations_twice_does_not_double_count(gdf: GeoDataFarm):
    # The old per-field tables gained a full copy of every run on each
    # "Add from raindancer" over an overlapping range.
    _drop_test_tables(gdf.db)
    handler = IrrigationHandler(gdf)

    first = handler.store_operations([_operation()])
    second = handler.store_operations([_operation(mm=20.0)])

    assert first['new'] == 1 and second['new'] == 0
    rows = _rows(gdf.db, "SELECT irrigation_mm FROM weather.{}".format(_EVENTS))
    assert len(rows) == 1 and rows[0][0] == 20.0  # updated in place

    _drop_test_tables(gdf.db)


def test_store_operations_uses_the_runs_own_width(gdf: GeoDataFarm):
    _drop_test_tables(gdf.db)
    handler = IrrigationHandler(gdf)

    handler.store_operations([_operation(guid='wide', width=30.0),
                              _operation(guid='narrow', width=10.0)])

    areas = dict(_rows(gdf.db,
                       "SELECT run_key, st_area(polygon::geography)"
                       " FROM weather.{}".format(_EVENTS)))
    assert areas['narrow'] < areas['wide'] * 0.5

    _drop_test_tables(gdf.db)


def test_store_operations_ignores_runs_far_from_every_field(gdf: GeoDataFarm):
    _drop_test_tables(gdf.db)
    handler = IrrigationHandler(gdf)

    summary = handler.store_operations(
        [_operation(origin=(0.0, 0.0), destination=(0.001, 0.001))])

    assert summary == {'stored': 0, 'new': 0, 'outside_fields': 1}
    count = _rows(gdf.db, "SELECT count(*) FROM weather.{}".format(_EVENTS))[0][0]
    assert count == 0

    _drop_test_tables(gdf.db)


def test_get_grid_data_only_stores_runs_inside_the_selected_range(gdf: GeoDataFarm):
    _drop_test_tables(gdf.db)
    handler = IrrigationHandler(gdf)
    handler.IIR.CWFrom.setSelectedDate(QDate(_YEAR, 6, 1))
    handler.IIR.CWTo.setSelectedDate(QDate(_YEAR, 6, 20))
    handler.dancer = mock.Mock()
    handler.dancer.get_operation_data.return_value = [
        _operation(guid='in-range', day=15), _operation(guid='too-late', day=25)]

    handler.get_grid_data()

    keys = [r[0] for r in _rows(gdf.db, "SELECT run_key FROM weather.{}".format(_EVENTS))]
    assert keys == ['in-range']

    _drop_test_tables(gdf.db)


def test_new_runs_are_added_to_the_grid_once(gdf: GeoDataFarm):
    _drop_test_tables(gdf.db)
    gdf.db.execute_sql(
        "CREATE TABLE weather.{} (field_row_id serial PRIMARY KEY, polygon geometry,"
        " irrigation_mm double precision)".format(_GRID))
    gdf.db.execute_sql(
        "INSERT INTO weather.{} (polygon, irrigation_mm)"
        " VALUES (st_buffer(st_setsrid(st_point(13.556, 55.3955), 4326), 0.00001), 0)"
        .format(_GRID))
    handler = IrrigationHandler(gdf)

    handler.store_operations([_operation()])
    handler.store_operations([_operation()])  # same run again

    mm = _rows(gdf.db, "SELECT irrigation_mm FROM weather.{}".format(_GRID))[0][0]
    assert mm == 18.5

    _drop_test_tables(gdf.db)


def test_rebuild_grid_counts_each_run_once(gdf: GeoDataFarm):
    _drop_test_tables(gdf.db)
    gdf.db.execute_sql(
        "CREATE TABLE weather.{} (field_row_id serial PRIMARY KEY, polygon geometry,"
        " irrigation_mm double precision)".format(_GRID))
    gdf.db.execute_sql(
        "INSERT INTO weather.{} (polygon, irrigation_mm)"
        " VALUES (st_buffer(st_setsrid(st_point(13.556, 55.3955), 4326), 0.00001), 999)"
        .format(_GRID))
    handler = IrrigationHandler(gdf)
    handler.store_operations([_operation(guid='a', mm=10.0), _operation(guid='b', mm=5.0)])

    assert weather_store.rebuild_grid_from_events(gdf.db, _YEAR) is True

    mm = _rows(gdf.db, "SELECT irrigation_mm FROM weather.{}".format(_GRID))[0][0]
    assert mm == 15.0  # the stale 999 is replaced, each run counted once

    _drop_test_tables(gdf.db)


# -- daily weather ---------------------------------------------------------

def test_store_daily_weather_upserts_per_field_and_day(gdf: GeoDataFarm):
    _drop_test_tables(gdf.db)
    daily = [{'date': '{}-05-01'.format(_YEAR), 'precipitation_mm': 1.0,
              'et0_mm': 2.0, 'temp_mean_c': 10.0},
             {'date': '{}-05-02'.format(_YEAR), 'precipitation_mm': 3.0,
              'et0_mm': 2.5, 'temp_mean_c': 11.0}]

    weather_store.store_daily_weather(gdf.db, 'test_field', daily)
    weather_store.store_daily_weather(gdf.db, 'test_iso_field', daily[:1])
    weather_store.store_daily_weather(
        gdf.db, 'test_field', [dict(daily[0], precipitation_mm=7.0)])

    assert weather_store.weather_day_count(gdf.db, 'test_field', _YEAR) == 2
    assert weather_store.weather_day_count(gdf.db, 'test_iso_field', _YEAR) == 1
    rows = weather_store.read_weather(
        gdf.db, 'test_field', '{}-05-01'.format(_YEAR), '{}-05-31'.format(_YEAR))
    assert [r[1] for r in rows] == [7.0, 3.0]

    _drop_test_tables(gdf.db)


# -- migration from the old layout -----------------------------------------

def test_migrate_moves_old_tables_and_collapses_duplicate_runs(gdf: GeoDataFarm):
    _drop_test_tables(gdf.db)
    old_weather = 'test_field_weather_{}'.format(_YEAR)
    old_events = 'test_field_irrigation_events_{}'.format(_YEAR)
    gdf.db.execute_sql(
        "CREATE TABLE weather.{} (row_id serial PRIMARY KEY, date_ date,"
        " precipitation_mm double precision, temp_mean_c double precision,"
        " et0_mm double precision, polygon geometry, source text)".format(old_weather))
    gdf.db.execute_sql(
        "INSERT INTO weather.{} (date_, precipitation_mm, temp_mean_c, et0_mm, source)"
        " VALUES ('{y}-05-01', 1, 10, 2, 'open-meteo'), ('{y}-05-02', 0, 11, 3, 'open-meteo'),"
        " ('{n}-01-01', 4, 1, 0, 'open-meteo')".format(old_weather, y=_YEAR, n=_YEAR + 1))
    gdf.db.execute_sql(
        "CREATE TABLE weather.{} (row_id serial PRIMARY KEY, date_ date,"
        " irrigation_mm double precision, polygon geometry, source text)".format(old_events))
    for _ in range(3):  # the same run imported three times
        gdf.db.execute_sql(
            "INSERT INTO weather.{} (date_, irrigation_mm, polygon, source)"
            " VALUES ('{y}-06-15', 18.5, st_makeenvelope(13.555, 55.395, 13.556, 55.396, 4326),"
            " 'raindancer')".format(old_events, y=_YEAR))
    gdf.db.execute_sql(
        "CREATE TABLE weather.gone_field_weather_{} (date_ date)".format(_YEAR))

    pending = {t: f for t, _k, f, _y in weather_migration.pending_tables(gdf.db)}
    assert pending[old_weather] == 'test_field'
    assert pending['gone_field_weather_{}'.format(_YEAR)] is None

    ours = {old_weather, old_events, 'gone_field_weather_{}'.format(_YEAR)}
    result = weather_migration.migrate(gdf.db, only=ours)
    again = weather_migration.migrate(gdf.db, only=ours)  # nothing left to do

    assert result['failed'] == []
    assert 'gone_field_weather_{}'.format(_YEAR) in result['unmatched']
    assert again['migrated'] == 0
    assert weather_store.weather_day_count(gdf.db, 'test_field', _YEAR) == 2
    # The New Year's Day row went to the following year's table.
    assert weather_store.weather_day_count(gdf.db, 'test_field', _YEAR + 1) == 1
    events = _rows(gdf.db, "SELECT run_key, irrigation_mm FROM weather.{}"
                           " WHERE field_name = 'test_field'".format(_EVENTS))
    assert len(events) == 1 and events[0][0].startswith('legacy:')
    assert old_weather in weather_migration.migrated_tables(gdf.db)

    # A real Raindancer run for the same field and day replaces the legacy row.
    IrrigationHandler(gdf).store_operations([_operation(guid='real-run')])
    keys = [r[0] for r in _rows(gdf.db, "SELECT run_key FROM weather.{}"
                                        " WHERE field_name = 'test_field'".format(_EVENTS))]
    assert keys == ['real-run']

    dropped = weather_migration.drop_migrated_tables(gdf.db)
    tables = gdf.db.get_tables_in_db('weather')
    assert dropped >= 2
    assert old_weather not in tables and old_events not in tables
    assert 'gone_field_weather_{}'.format(_YEAR) in tables  # never guessed, never dropped

    gdf.db.execute_sql('DROP TABLE IF EXISTS weather.weather_{}'.format(_YEAR + 1))
    _drop_test_tables(gdf.db)
