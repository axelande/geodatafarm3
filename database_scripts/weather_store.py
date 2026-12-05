"""Storage for the ``weather`` schema - moved to core/weather_store.py
(shared with the web site). This module keeps the plugin's call style,
``weather_store.<function>(db, ...)`` with the plugin's ``DB`` object, by
wrapping that object in a runner for the core functions.

Pure database code (no Qt), so it can run on a QgsTask's worker thread.
"""
from ..support_scripts.__init__ import PluginRunner

try:
    from ..core import weather_store as _core
except ImportError:  # imported as a top-level package (tests, tools)
    from core import weather_store as _core

__author__ = 'Axel Horteborn'

WEATHER_TABLE = _core.WEATHER_TABLE
EVENTS_TABLE = _core.EVENTS_TABLE
GRID_TABLE = _core.GRID_TABLE
STORAGE_TABLE_PATTERN = _core.STORAGE_TABLE_PATTERN
DEFAULT_HALF_WIDTH_M = _core.DEFAULT_HALF_WIDTH_M
utm_srid = _core.utm_srid
parse_raindancer_operation = _core.parse_raindancer_operation


def _runner(db):
    return PluginRunner(db)


def table_exists(db, table):
    return _core.table_exists(_runner(db), table)


def ensure_weather_table(db, year):
    return _core.ensure_weather_table(_runner(db), year)


def store_daily_weather(db, field_name, daily, source='open-meteo'):
    return _core.store_daily_weather(_runner(db), field_name, daily, source)


def weather_day_count(db, field_name, year):
    return _core.weather_day_count(_runner(db), field_name, year)


def read_weather(db, field_name, date_from, date_to):
    return _core.read_weather(_runner(db), field_name, date_from, date_to)


def ensure_events_table(db, year):
    return _core.ensure_events_table(_runner(db), year)


def store_irrigation_run(db, run):
    return _core.store_irrigation_run(_runner(db), run)


def add_run_to_grid(db, run):
    return _core.add_run_to_grid(_runner(db), run)


def rebuild_grid_from_events(db, year):
    return _core.rebuild_grid_from_events(_runner(db), year)
