"""Connecting to a farm whose set-up stopped half way adds what is missing.

No database: CreateFarm._complete_half_created_farm runs against a recorder.
21 farms on the server had no tables (2026-12-21): plugin 3.6.0 timed out
waiting for /create/ and never made them."""
from types import SimpleNamespace

from ..database_scripts.create_new_farm import CreateFarm
from ..core import farm_schema


class _Recorder:
    dbname = 'half_farm'

    def __init__(self, has_fields: bool):
        self.has_fields = has_fields
        self.executed = []

    def execute_and_return(self, sql, params=None, **kwargs):
        return [[self.has_fields]]

    def execute_sql(self, sql, params=None, **kwargs):
        self.executed.append(sql if isinstance(sql, str) else repr(sql))
        return [True, 'suc']


def test_a_farm_without_tables_gets_them_when_connecting():
    db = _Recorder(has_fields=False)
    assert CreateFarm._complete_half_created_farm(SimpleNamespace(db=db)) is True
    text = '\n'.join(db.executed)
    for schema in farm_schema.SCHEMAS:
        assert schema in text
    assert 'makegrid_2d' in text
    assert sum('CREATE TABLE' in s.upper() for s in db.executed) \
        == len(farm_schema.table_statements(2025))


def test_a_complete_farm_is_left_alone():
    db = _Recorder(has_fields=True)
    assert CreateFarm._complete_half_created_farm(SimpleNamespace(db=db)) is False
    assert db.executed == []
